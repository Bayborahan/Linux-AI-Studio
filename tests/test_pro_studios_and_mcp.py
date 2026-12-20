import http.server
import json
import os
import shutil
import socketserver
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

from core.api_gateway import APIGatewayServer
from core.director_pipeline import (
    assemble_short_film_mp4,
    build_subtitles_srt,
    plan_short_film_scenes,
)
from core.engine_installer import ENGINES_CATALOG
from core.llm_benchmark import BenchmarkStore, run_llm_benchmark
from core.lora_dataset_prep import prepare_lora_dataset
from core.mcp_client import MCPClientManager, MCPConfigStore
from core.mobile_remote import generate_qr_matrix, generate_qr_svg, render_mobile_remote_html
from core.photo.xy_grid import build_xy_comparison_grid, build_xy_jobs, parse_axis_values
from core.render_queue import RenderQueueWorker, StudioRenderQueue
from core.shared_pool_dedup import apply_symlink_deduplication, scan_duplicate_model_files
from core.voice_transcriber import find_whisper_backend


class _DummyLLM:
    def __init__(self):
        self.internal_port = 11435
        self.current_model_name = "test-llm"
        self.current_model_path = "/tmp/test.gguf"

    def is_running(self):
        return False


class _DummyLibrary:
    def search(self, query, category="", limit=12):
        return [
            {
                "category": "movies",
                "title": f"The Matrix ({query})",
                "path": "/mnt/media/matrix.mkv",
                "author": "Wachowskis",
                "year": "1999",
            }
        ]


class TestProStudiosAndMCP(unittest.TestCase):
    def test_shared_pool_dedup_scan_and_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d1 = root / "bundle_a"
            d2 = root / "bundle_b"
            d1.mkdir()
            d2.mkdir()
            blob = (b"FLUX2_VAE_SHARED_WEIGHTS_" * 5000)
            f1 = d1 / "flux2-vae.safetensors"
            f2 = d2 / "flux2-vae.safetensors"
            uniq = d1 / "unique.gguf"
            f1.write_bytes(blob)
            f2.write_bytes(blob)
            uniq.write_bytes(b"UNIQUE_MODEL_DATA_" * 4000)

            scan = scan_duplicate_model_files([str(root)], min_size_bytes=1024)
            self.assertEqual(len(scan["groups"]), 1)
            self.assertEqual(scan["reclaimable_bytes"], len(blob))

            applied = apply_symlink_deduplication(scan["groups"])
            self.assertEqual(applied["linked_count"], 1)
            self.assertEqual(applied["freed_bytes"], len(blob))
            self.assertEqual(applied["errors"], [])

            canon = Path(scan["groups"][0]["canonical"])
            dup = Path(scan["groups"][0]["duplicates"][0])
            self.assertFalse(canon.is_symlink())
            self.assertTrue(dup.is_symlink())
            self.assertEqual(dup.read_bytes(), blob)

            # İkinci taramada symlink atlandığı için 0 kopya dönmeli
            scan2 = scan_duplicate_model_files([str(root)], min_size_bytes=1024)
            self.assertEqual(len(scan2["groups"]), 0)

    def test_whisper_cpp_catalog_and_autodetect(self):
        self.assertIn("whisper_cpp", ENGINES_CATALOG)
        self.assertEqual(ENGINES_CATALOG["whisper_cpp"]["kind"], "whisper_cmake")
        from ui.widgets.engine_setup_dialog import ENGINE_GROUPS
        all_ids = [eid for _, _, _, ids in ENGINE_GROUPS for eid in ids]
        self.assertIn("whisper_cpp", all_ids)

        with tempfile.TemporaryDirectory() as td:
            eng_root = Path(td)
            wbin = eng_root / "Whisper" / "vulkan" / "whisper-cli"
            wbin.parent.mkdir(parents=True)
            wbin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            wbin.chmod(wbin.stat().st_mode | stat.S_IEXEC)
            with mock.patch("core.engine_installer.get_engines_root", return_value=eng_root), \
                 mock.patch("shutil.which", return_value=None):
                info = find_whisper_backend()
                self.assertEqual(Path(info["binary"]), wbin)

    def test_mobile_remote_qr_svg_and_gateway_endpoints(self):
        url = "http://192.168.1.42:8080/app"
        mat = generate_qr_matrix(url)
        self.assertGreaterEqual(len(mat), 21)
        self.assertEqual(len(mat), len(mat[0]))
        # Sol-üst finder pattern köşesi siyah (True) olmalı
        self.assertTrue(mat[0][0])
        self.assertTrue(mat[6][6])

        svg = generate_qr_svg(url, module_px=5)
        self.assertIn("<svg", svg)
        self.assertIn("</svg>", svg)

        html = render_mobile_remote_html("Gemma-4", requires_key=True)
        self.assertIn("Linux AI Studio", html)
        self.assertIn("/v1/chat/completions", html)

        # Canlı APIGatewayServer üstünde /app ve /api/remote/library uç noktalarını doğrula
        gw = APIGatewayServer(_DummyLLM(), port=0, api_key="secret123", expose_lan=False)
        gw.library_manager = _DummyLibrary()
        gw.start()
        sess = requests.Session()
        sess.trust_env = False
        try:
            real_port = gw.port
            r_app = sess.get(f"http://127.0.0.1:{real_port}/app", timeout=5)
            self.assertEqual(r_app.status_code, 200)
            self.assertIn("Linux AI Studio", r_app.text)

            r_unauth = sess.get(f"http://127.0.0.1:{real_port}/api/remote/library?q=matrix", timeout=5)
            self.assertEqual(r_unauth.status_code, 401)

            r_lib = sess.get(
                f"http://127.0.0.1:{real_port}/api/remote/library?q=matrix",
                headers={"Authorization": "Bearer secret123"},
                timeout=5,
            )
            self.assertEqual(r_lib.status_code, 200)
            data = r_lib.json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["count"], 1)
            self.assertIn("Matrix", data["items"][0]["title"])
        finally:
            sess.close()
            gw.stop()

    def test_batch_render_queue_persist_and_worker(self):
        with tempfile.TemporaryDirectory() as td:
            qpath = Path(td) / "queue.json"
            q = StudioRenderQueue(store_path=str(qpath))
            j1 = q.enqueue("photo", "Sunset", {"prompt": "Sunset over Bosphorus"})
            j2 = q.enqueue("video", "Ocean", {"prompt": "Crashing waves"})
            self.assertEqual(len(q.list_jobs()), 2)

            # Yeniden yükleme kalıcılığını doğrula
            q2 = StudioRenderQueue(store_path=str(qpath))
            self.assertEqual(len(q2.list_jobs()), 2)

            ran = []

            def _fake_exec(job, prog_cb):
                prog_cb(50, "rendering")
                ran.append(job["id"])
                return True, f"/tmp/{job['id']}.out", "ok"

            worker = RenderQueueWorker(q2, executor=_fake_exec, notify_on_complete=False)
            worker.run()
            self.assertEqual(ran, [j1["id"], j2["id"]])
            self.assertEqual(q2.get_job(j1["id"])["status"], "done")
            self.assertEqual(q2.get_job(j2["id"])["status"], "done")
            self.assertEqual(q2.clear_finished(), 2)
            self.assertEqual(len(q2.list_jobs()), 0)

    def test_xy_comparison_grid_pillow_output(self):
        xvals = parse_axis_values("cfg_scale", "1.0, 2.5")
        yvals = parse_axis_values("steps", "8, 16")
        jobs, xl, yl = build_xy_jobs({"prompt": "cat", "seed": -1}, "cfg_scale", xvals, "steps", yvals)
        self.assertEqual(len(jobs), 4)
        seeds = {j["params"]["seed"] for j in jobs}
        self.assertEqual(len(seeds), 1)  # Tüm hücreler aynı seed'i paylaşmalı

        with tempfile.TemporaryDirectory() as td:
            cells = {}
            colors = [(220, 60, 60), (60, 200, 90), (60, 120, 230), (220, 180, 50)]
            for idx, j in enumerate(jobs):
                p = Path(td) / f"c_{idx}.png"
                Image.new("RGB", (256, 256), colors[idx]).save(p)
                cells[(j["row"], j["col"])] = str(p)

            out_png = str(Path(td) / "grid.png")
            saved = build_xy_comparison_grid(cells, xl, yl, title="Test X/Y Grid", out_path=out_png)
            self.assertTrue(os.path.isfile(saved))
            with Image.open(saved) as im:
                self.assertGreater(im.width, 500)
                self.assertGreater(im.height, 500)

    def test_director_pipeline_plan_srt_and_ffmpeg_mp4(self):
        plan = plan_short_film_scenes("A robot walks through rainy neon Istanbul", num_scenes=2, style="Cyberpunk")
        self.assertEqual(len(plan["scenes"]), 2)
        srt = build_subtitles_srt(plan["scenes"])
        self.assertIn("00:00:00,000 -->", srt)

        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed in test environment")

        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "s1.png"
            p2 = Path(td) / "s2.png"
            Image.new("RGB", (320, 180), (20, 40, 90)).save(p1)
            Image.new("RGB", (320, 180), (90, 30, 60)).save(p2)
            out_mp4 = str(Path(td) / "film.mp4")
            ok, mp4_path, srt_path, err = assemble_short_film_mp4(
                [
                    {"image_path": str(p1), "duration_sec": 1.2},
                    {"image_path": str(p2), "duration_sec": 1.2},
                ],
                out_mp4=out_mp4,
                subtitles_srt=srt,
                width=320,
                height=180,
                fps=12,
            )
            self.assertTrue(ok, err)
            self.assertTrue(os.path.isfile(mp4_path))
            self.assertGreater(os.path.getsize(mp4_path), 1024)
            self.assertTrue(os.path.isfile(srt_path))

    def test_llm_benchmark_streaming_and_store(self):
        class _MockBenchHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"choices": [{"delta": {"content": "GPU bandwidth "}}]},
                    {"choices": [{"delta": {"content": "scales with Q4_K_M."}}]},
                    {
                        "choices": [{"delta": {}}],
                        "timings": {
                            "prompt_n": 40,
                            "predicted_n": 64,
                            "prompt_per_second": 412.5,
                            "predicted_per_second": 58.3,
                        },
                    },
                ]
                for c in chunks:
                    self.wfile.write(("data: " + json.dumps(c) + "\n\n").encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *args):
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), _MockBenchHandler) as srv:
            port = srv.server_address[1]
            t = threading.Thread(target=srv.handle_request, daemon=True)
            t.start()
            with tempfile.TemporaryDirectory() as td:
                store = BenchmarkStore(store_path=str(Path(td) / "bench.json"))
                res = run_llm_benchmark(
                    f"http://127.0.0.1:{port}",
                    model_name="qwen3-8b",
                    model_path="/models/qwen3-8b-q4.gguf",
                    store=store,
                )
                self.assertTrue(res["ok"], res.get("error"))
                self.assertEqual(res["pp_tps"], 412.5)
                self.assertEqual(res["tg_tps"], 58.3)
                cached = store.get("/models/qwen3-8b-q4.gguf")
                self.assertIsNotNone(cached)
                self.assertEqual(cached["tg_tps"], 58.3)
            t.join(timeout=3)

    def test_lora_dataset_prep_resize_and_captions(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "raw"
            dst = Path(td) / "dataset"
            src.mkdir()
            Image.new("RGB", (800, 500), (200, 120, 40)).save(src / "cyber_portrait_01.jpg")
            Image.new("RGB", (400, 900), (30, 50, 130)).save(src / "neon_street_02.png")

            res = prepare_lora_dataset(
                src_dir=str(src),
                dst_dir=str(dst),
                target_size=512,
                trigger_word="ohwx_hero",
                use_vision_llm=False,
            )
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual(res["count"], 2)
            with Image.open(dst / "0001.png") as im1:
                self.assertEqual(im1.size, (512, 512))
            cap1 = (dst / "0001.txt").read_text(encoding="utf-8")
            self.assertIn("ohwx_hero", cap1)
            self.assertTrue((dst / "dataset_manifest.json").is_file())

    def test_universal_mcp_client_real_stdio_jsonrpc(self):
        mock_server_code = (
            "import sys, json\n"
            "for line in sys.stdin:\n"
            "    line = line.strip()\n"
            "    if not line:\n"
            "        continue\n"
            "    msg = json.loads(line)\n"
            "    mid = msg.get('id')\n"
            "    method = msg.get('method')\n"
            "    if method == 'initialize':\n"
            "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': '2024-11-05', 'serverInfo': {'name': 'mock'}} }\n"
            "    elif method == 'tools/list':\n"
            "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': [{'name': 'add_numbers', 'description': 'Adds two integers', 'inputSchema': {'type': 'object', 'properties': {'a': {'type': 'integer'}, 'b': {'type': 'integer'}}}}]}}\n"
            "    elif method == 'tools/call':\n"
            "        args = (msg.get('params') or {}).get('arguments') or {}\n"
            "        s = int(args.get('a', 0)) + int(args.get('b', 0))\n"
            "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'content': [{'type': 'text', 'text': f'sum={s}'}], 'isError': False}}\n"
            "    else:\n"
            "        continue\n"
            "    sys.stdout.write(json.dumps(resp) + '\\n')\n"
            "    sys.stdout.flush()\n"
        )
        with tempfile.TemporaryDirectory() as td:
            srv_py = Path(td) / "mock_mcp.py"
            srv_py.write_text(mock_server_code, encoding="utf-8")
            cfg_path = Path(td) / "mcp_servers.json"

            store = MCPConfigStore(config_path=str(cfg_path))
            store.upsert_server("mock_srv", "Mock Calc", sys.executable, [str(srv_py)], enabled=True)
            mgr = MCPClientManager(store=store, timeout=8.0)
            try:
                status = mgr.connect_enabled_servers()
                self.assertTrue(status["mock_srv"]["ok"], status["mock_srv"].get("error"))
                tools = mgr.get_openai_tools()
                self.assertEqual(len(tools), 1)
                fn_name = tools[0]["function"]["name"]
                self.assertEqual(fn_name, "mcp__mock_srv__add_numbers")
                self.assertTrue(mgr.is_mcp_tool(fn_name))

                call_res = mgr.call_tool(fn_name, {"a": 19, "b": 23})
                self.assertTrue(call_res["ok"], call_res.get("error"))
                self.assertIn("sum=42", call_res["output"])
            finally:
                mgr.shutdown_all()

    def test_pro_dialogs_smoke_instantiation(self):
        from PyQt6.QtWidgets import QApplication
        from ui.widgets.studio_pro_dialogs import (
            DirectorStudioDialog,
            LoRADatasetDialog,
            MCPManagerDialog,
            RenderQueueDialog,
            SharedPoolDedupDialog,
            XYGridDialog,
        )

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            d1 = SharedPoolDedupDialog([td])
            d2 = RenderQueueDialog(queue=StudioRenderQueue(str(Path(td) / "q.json")), current_params={"prompt": "hi"})
            d3 = XYGridDialog(base_params={"prompt": "hi"})
            d4 = DirectorStudioDialog()
            d5 = LoRADatasetDialog()
            d6 = MCPManagerDialog(MCPClientManager(MCPConfigStore(str(Path(td) / "mcp.json"))))
            for d in (d1, d2, d3, d4, d5, d6):
                self.assertIsNotNone(d)
                d.close()
        app.processEvents()

    def test_chat_multi_image_and_multi_file_attachments(self):
        from PyQt6.QtCore import QObject, pyqtSignal
        from PyQt6.QtWidgets import QApplication
        from ui.views.chat_view import ChatView
        from ui.widgets.chat_artifacts import UserTurnWidget

        class _FakeLLM(QObject):
            state_changed = pyqtSignal(str)
            log_received = pyqtSignal(str)
            metrics_updated = pyqtSignal(dict)
            current_model_path = ""
            current_model_name = "gemma-4"
            current_backend = "vulkan"
            ctx_size = 8192
            internal_port = 18080
            slots_poller = mock.MagicMock(_active=False)

            def is_running(self):
                return False

            def is_loading(self):
                return False

            def get_process_memory_gb(self):
                return 0.0

            def set_tool_active(self, _a, _b=""):
                pass

        class _FakeCfg:
            def get(self, _k, default=None):
                return default

            def set(self, _k, _v):
                pass

        class _FakeStore:
            def get_model_config(self, _p, _m=None):
                return {}

        class _FakeRAG:
            def get_summary(self):
                return ([], 0)

            def get_stats(self):
                return (0, 0)

            def build_augmented_prompt(self, t, top_k=4):
                return (t, [])

        from core.library.indexer import LibraryManager
        from core.chat_memory import UserMemoryStore
        from core.chat_macros import ChatMacroManager
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            chats_json = Path(td) / "chats.json"
            fake_cfg = _FakeCfg()
            with mock.patch("ui.views.chat_view.ConfigManager", return_value=fake_cfg), \
                 mock.patch("ui.views.chat_view.ModelConfigStore", return_value=_FakeStore()), \
                 mock.patch("ui.views.chat_view.RAGManager", return_value=_FakeRAG()), \
                 mock.patch("ui.views.chat_view.CHATS_DB_PATH", chats_json):
                eng = _FakeLLM()
                view = ChatView(
                    eng,
                    library_manager=LibraryManager(db_path=str(Path(td) / "lib.db"), config=fake_cfg),
                    memory_store=UserMemoryStore(db_path=str(Path(td) / "mem.json")),
                    macro_manager=ChatMacroManager(db_path=str(Path(td) / "mac.json")),
                    mcp_manager=MCPClientManager(MCPConfigStore(str(Path(td) / "mcp.json"))),
                )
                try:
                    i1 = Path(td) / "a.png"
                    i2 = Path(td) / "b.png"
                    f1 = Path(td) / "notes.txt"
                    f2 = Path(td) / "code.py"
                    Image.new("RGB", (64, 64), (200, 50, 50)).save(i1)
                    Image.new("RGB", (64, 64), (50, 180, 90)).save(i2)
                    f1.write_text("Alpha notes content", encoding="utf-8")
                    f2.write_text("def hello(): return 42", encoding="utf-8")

                    view._attach_multiple_paths([str(i1), str(i2), str(f1), str(f2)])
                    self.assertEqual(len(view._attached_images), 2)
                    self.assertEqual(len(view._attached_files), 2)

                    view._remove_attached_image(str(i1))
                    self.assertEqual(len(view._attached_images), 1)
                    view._attach_image(str(i1))
                    self.assertEqual(len(view._attached_images), 2)

                    view.input_field.setPlainText("Compare both images and files")
                    view._handle_send()
                    self.assertEqual(len(view._attached_images), 0)
                    self.assertEqual(len(view._attached_files), 0)

                    user_msgs = [m for m in view._messages if m.get("role") == "user"]
                    self.assertEqual(len(user_msgs), 1)
                    um = user_msgs[0]
                    self.assertEqual(len(um.get("img_paths", [])), 2)
                    self.assertEqual(len(um.get("attachments", [])), 2)
                    content = um["content"]
                    self.assertIsInstance(content, list)
                    img_blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "image_url"]
                    txt_blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "text"]
                    self.assertEqual(len(img_blocks), 2)
                    self.assertIn("Alpha notes content", txt_blocks[0]["text"])
                    self.assertIn("def hello(): return 42", txt_blocks[0]["text"])

                    ut = UserTurnWidget("u1", "hi", img_paths=[str(i1), str(i2)], attachments=["notes.txt", "code.py"])
                    self.assertIsNotNone(ut)
                    ut.close()
                finally:
                    view.close()
        app.processEvents()

    def test_vulkan_hybrid_kv_guard_and_smart_tool_selection(self):
        from core.llama_engine import resolve_safe_kv_cache_types
        from ui.views.chat_view import ChatView

        # 1) Qwen3.8 Vulkan + q8_0/q4_0 -> zorunlu f16/f16 koruma
        k, v, warn = resolve_safe_kv_cache_types(
            "vulkan", "on", "q8_0", "q4_0", meta={"arch": "qwen35"}, model_path="/m/Qwen3.8-27B-Uncensored-Q4_K_M.gguf"
        )
        self.assertEqual((k, v), ("f16", "f16"))
        self.assertTrue(bool(warn))

        # 2) CUDA standart model q8_0/q8_0 -> korunur
        k2, v2, warn2 = resolve_safe_kv_cache_types(
            "cuda", "on", "q8_0", "q8_0", meta={"arch": "llama"}, model_path="/m/Llama-3.3-8B.gguf"
        )
        self.assertEqual((k2, v2), ("q8_0", "q8_0"))
        self.assertEqual(warn2, "")

        # 3) Basit 'merhaba' selamında 0 araç gönderilmeli (5500 token şişmesini önler)
        t_hi = ChatView._select_relevant_tools([{"role": "user", "content": "merhaba"}])
        self.assertEqual(t_hi, [])

        # 4) Görsel / Web / Kütüphane niyetinde doğru araçlar seçilmeli
        t_img = ChatView._select_relevant_tools([{"role": "user", "content": "bana 16:9 kedi resmi çiz"}])
        self.assertIn("generate_image", [t["function"]["name"] for t in t_img])

        t_web = ChatView._select_relevant_tools([{"role": "user", "content": "bugün dolar kuru ve hava durumu nedir"}])
        self.assertIn("get_weather_and_rates", [t["function"]["name"] for t in t_web])

        t_lib = ChatView._select_relevant_tools([{"role": "user", "content": "kütüphaneden matrix filmini altyazılı aç"}])
        self.assertIn("play_library_media", [t["function"]["name"] for t in t_lib])

    def test_qwen_image_21_vae_64ch_vs_16ch_compat_and_priority(self):
        import struct
        from core.media_bundle_analyzer import COMPANION_VARIATIONS, analyze_media_bundle
        from core.photo.engine import preflight_check_photo_components
        from core.photo.library import inspect_photo_bundle

        # qwen_image_21_vae kataloğunda eski 16-kanal fallback olmamalı
        v21_rpaths = [v["rpath"] for v in COMPANION_VARIATIONS["qwen_image_21_vae"]["variations"]]
        self.assertTrue(all("2.1" in rp for rp in v21_rpaths))

        def _write_st(path: Path, tensors: dict):
            raw = json.dumps(tensors).encode("utf-8")
            path.write_bytes(struct.pack("<Q", len(raw)) + raw + b"\x00" * 64)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "Qwen-Image-2.1-GGUF"
            d.mkdir()
            main_m = d / "qwen-image-2.1-Q6_K.safetensors"
            old_vae = d / "qwen_image_vae.safetensors"
            new_vae = d / "qwen_image_2.1_vae_bf16.safetensors"

            _write_st(main_m, {
                "transformer_blocks.0.img_mod.1.weight": {"dtype": "BF16", "shape": [3072, 3072], "data_offsets": [0, 4]},
                "img_in.weight": {"dtype": "BF16", "shape": [3072, 256], "data_offsets": [4, 8]},
            })
            _write_st(old_vae, {
                "decoder.conv1.weight": {"dtype": "BF16", "shape": [384, 16, 3, 3, 3], "data_offsets": [0, 4]},
                "conv2.bias": {"dtype": "BF16", "shape": [16], "data_offsets": [4, 8]},
            })
            _write_st(new_vae, {
                "decoder.conv1.weight": {"dtype": "BF16", "shape": [1152, 64, 3, 3, 3], "data_offsets": [0, 4]},
                "conv2.bias": {"dtype": "BF16", "shape": [64], "data_offsets": [4, 8]},
            })

            # 1) Preflight: eski 16ch VAE engellenmeli, yeni 64ch VAE geçmeli
            ok_old, err_old = preflight_check_photo_components(str(main_m), vae_path=str(old_vae))
            self.assertFalse(ok_old)
            self.assertIn("64", err_old)
            ok_new, err_new = preflight_check_photo_components(str(main_m), vae_path=str(new_vae))
            self.assertTrue(ok_new, err_new)

            # 2) Bundle analizi: old_vae uyumsuz, new_vae uyumlu ve inspect_photo_bundle'da 1. sırada!
            bundle = analyze_media_bundle(
                str(d),
                [(str(main_m), 5_000_000_000), (str(old_vae), 254_000_000), (str(new_vae), 644_000_000)],
                category="photo",
                model_folder="Qwen-Image-2.1-GGUF",
            )
            by_name = {f["filename"]: f for f in bundle["files"]}
            self.assertFalse(by_name["qwen_image_vae.safetensors"]["compatible"])
            self.assertTrue(by_name["qwen_image_2.1_vae_bf16.safetensors"]["compatible"])

            inspected = inspect_photo_bundle(bundle)
            self.assertEqual(inspected["vae_files"][0]["filename"], "qwen_image_2.1_vae_bf16.safetensors")

            # 3) Qwen-Image 2.1 img_in=64 (1x1 patchify 16x-sıkıştırma) ile 64-kanal VAE UYUMLU, 16-kanal UYUMSUZ!
            main_m64 = d / "qwen-image-2.1-1x1-Q6_K.safetensors"
            _write_st(main_m64, {
                "transformer_blocks.0.img_mod.1.weight": {"dtype": "BF16", "shape": [3072, 3072], "data_offsets": [0, 4]},
                "img_in.weight": {"dtype": "BF16", "shape": [3072, 64], "data_offsets": [4, 8]},
            })
            ok64_new, err64_new = preflight_check_photo_components(str(main_m64), vae_path=str(new_vae))
            self.assertTrue(ok64_new, err64_new)
            ok64_old, _ = preflight_check_photo_components(str(main_m64), vae_path=str(old_vae))
            self.assertFalse(ok64_old)

    def test_video_sd_installer_reuses_photo_sd_cli_fallback(self):
        from core import engine_installer as ei

        with tempfile.TemporaryDirectory() as td:
            eng_root = Path(td)
            photo_bin = eng_root / "Photo" / "vulkan" / "sd-cli"
            photo_bin.parent.mkdir(parents=True)
            photo_bin.write_bytes(b"\x7fELF_FAKE_SD_CLI")
            photo_bin.chmod(photo_bin.stat().st_mode | stat.S_IEXEC)

            with mock.patch.object(ei, "ENGINES_ROOT", eng_root), \
                 mock.patch.object(ei, "VERSIONS_FILE", eng_root / "versions.json"), \
                 mock.patch.object(ei, "fetch_latest_remote_version", return_value="b9999"), \
                 mock.patch.object(ei, "_find_release_assets_by_backend", return_value={}), \
                 mock.patch.object(ei, "_can_compile_backend", return_value=(False, "no cmake")):
                ok, msg = ei.install_engine("video_sd", backends=("vulkan",), log_cb=lambda _s: None)
                self.assertTrue(ok, msg)
                vid_bin = eng_root / "Video" / "sd_video" / "vulkan" / "sd-cli"
                self.assertTrue(vid_bin.is_file())
                self.assertEqual(vid_bin.read_bytes(), b"\x7fELF_FAKE_SD_CLI")

    def test_cortiq_asset_filter_direct_fallback_and_ltx_cmake_flags(self):
        from core import engine_installer as ei

        self.assertTrue(ei._is_cortiq_linux_asset("cortiq-x86_64-unknown-linux-gnu.tar.gz"))
        self.assertFalse(ei._is_cortiq_linux_asset("cortiq-x86_64-unknown-linux-gnu.tar.gz.sha256"))
        self.assertFalse(ei._is_cortiq_linux_asset("cortiq-x86_64-unknown-linux-gnu.tar.gz.asc"))
        self.assertFalse(ei._is_cortiq_linux_asset("cortiq-aarch64-linux-android.tar.gz"))

        # ltx.cpp GPU bayrakları (LTX_VULKAN / LTX_CUDA) dahil olmalı
        self.assertIn("-DLTX_VULKAN=ON", ei._cmake_flags_for_backend("vulkan", "video_ltx"))
        self.assertIn("-DLTX_CUDA=ON", ei._cmake_flags_for_backend("cuda", "video_ltx"))

        # API boş dönse bile install_cortiq doğrudan URL / kaynak yedeğine düşmeli (çökmemeli)
        with tempfile.TemporaryDirectory() as td:
            eng_root = Path(td)
            with mock.patch.object(ei, "ENGINES_ROOT", eng_root), \
                 mock.patch.object(ei, "_fetch_github_releases", return_value=[]), \
                 mock.patch.object(ei, "_fetch_latest_release_tag_via_redirect", return_value="v0.9.10"), \
                 mock.patch.object(ei, "_download_file", side_effect=RuntimeError("offline")), \
                 mock.patch.object(ei, "_build_cortiq_from_source", return_value=(True, "built")) as m_src:
                ok, msg = ei.install_cortiq(log_cb=lambda _s: None)
                self.assertTrue(ok, msg)
                m_src.assert_called_once()

    def test_mobile_remote_html_english_and_server_view_retranslate(self):
        from core.i18n import i18n
        from PyQt6.QtWidgets import QApplication
        from ui.views.server_view import ServerView

        html_en = render_mobile_remote_html(model_name="Qwen-Test", requires_key=True, lang="en")
        self.assertIn('<html lang="en">', html_en)
        self.assertIn("Local Chat", html_en)
        self.assertIn("Search Library", html_en)
        self.assertNotIn("innerHTML", html_en)

        app = QApplication.instance() or QApplication([])
        prev_lang = i18n.current_lang
        sv = None
        try:
            i18n.set_language("tr")
            llm = _DummyLLM()
            llm.server_log = mock.MagicMock()
            llm.state_changed = mock.MagicMock()
            llm.is_loading = lambda: False
            gw = APIGatewayServer(llm_engine=llm, port=0)
            sv = ServerView(llm_engine=llm, gateway=gw)
            self.assertIn("Telefon / Tablet", sv.remote_title.text())

            i18n.set_language("en")
            self.assertIn("Mobile Web Remote", sv.remote_title.text())
            self.assertIn("Scan the QR code", sv.remote_desc.text())
            self.assertIn("Open in Browser", sv.open_remote_btn.text())
        finally:
            if sv is not None:
                try:
                    i18n.language_changed.disconnect(sv.retranslate_ui)
                except Exception:
                    pass
                sv.close()
                sv.deleteLater()
            i18n.set_language(prev_lang)

    def test_app_updater_version_and_engine_updater_english_unreachable(self):
        from core.app_updater import get_current_version, parse_version
        from core.engine_updater import EngineUpdater
        from core.i18n import i18n

        self.assertGreaterEqual(parse_version(get_current_version()), (1, 1, 2))

        prev_lang = i18n.current_lang
        try:
            i18n.set_language("en")
            eu = EngineUpdater()
            captured = {}
            eu.version_checked.connect(lambda d: captured.update(d))
            with mock.patch("core.engine_updater.is_engine_installed", return_value=True), \
                 mock.patch("core.engine_updater.get_installed_version", return_value="b1234"), \
                 mock.patch("core.engine_updater.get_raw_installed_version", return_value="b1234"), \
                 mock.patch("core.engine_updater.fetch_latest_remote_version", return_value="Unreachable"):
                eu.fetch_all_versions()
            self.assertFalse(captured["llama_cpp"]["has_update"])
        finally:
            i18n.set_language(prev_lang)

    def test_auto_build_dependency_mapping_prompt_and_sudo_flow(self):
        from core import engine_installer as ei
        from PyQt6.QtWidgets import QApplication
        from ui.widgets.engine_setup_dialog import SystemDepsAuthDialog

        self.assertEqual(
            ei.map_tools_to_distro_packages(["cmake", "cxx", "glslc", "vulkan_dev", "cargo"], "apt"),
            ["cmake", "g++", "glslc", "libvulkan-dev", "cargo"],
        )
        self.assertEqual(
            ei.map_tools_to_distro_packages(["cmake", "cxx", "glslc", "vulkan_dev", "cargo"], "pacman"),
            ["cmake", "gcc", "shaderc", "vulkan-headers", "rust"],
        )
        self.assertEqual(
            ei.map_tools_to_distro_packages(["cmake", "cxx", "vulkan_dev"], "dnf"),
            ["cmake", "gcc-c++", "vulkan-headers", "vulkan-loader-devel"],
        )
        self.assertEqual(
            ei.build_pkg_install_command("apt", ["cmake", "g++"]),
            ["apt-get", "install", "-y", "cmake", "g++"],
        )

        # Kullanıcı onaylarsa tek yetkili komut çalışıp başarılı dönmeli
        ei.reset_dependency_prompt_state()
        prev_prompter = ei._PRIVILEGE_PROMPTER
        try:
            ei.register_privilege_prompter(lambda pkgs, pm, has_pk: {"approved": True, "mode": "sudo", "password": "secret"})
            missing_seq = [["cmake", "cxx"], []]
            with mock.patch.object(ei, "get_missing_build_tools", side_effect=missing_seq), \
                 mock.patch.object(ei, "detect_package_manager", return_value="apt"), \
                 mock.patch.object(ei.os, "geteuid", return_value=1000), \
                 mock.patch.object(ei, "_run_privileged_cmd", return_value=(True, "ok")) as m_priv:
                ok, msg = ei.ensure_build_dependencies(backends=("cpu",), log_cb=lambda _s: None)
                self.assertTrue(ok, msg)
                m_priv.assert_called_once()
                self.assertEqual(m_priv.call_args.kwargs["mode"], "sudo")

            # Kullanıcı iptal ederse hata dönmeli ve soğuma süresinde tekrar sormamalı
            ei.reset_dependency_prompt_state()
            calls = []
            ei.register_privilege_prompter(lambda pkgs, pm, has_pk: (calls.append(pkgs), {"approved": False})[1])
            with mock.patch.object(ei, "get_missing_build_tools", return_value=["cmake"]), \
                 mock.patch.object(ei, "detect_package_manager", return_value="apt"), \
                 mock.patch.object(ei.os, "geteuid", return_value=1000):
                ok1, _ = ei.ensure_build_dependencies(backends=("cpu",), log_cb=lambda _s: None)
                ok2, _ = ei.ensure_build_dependencies(backends=("cpu",), log_cb=lambda _s: None)
                self.assertFalse(ok1)
                self.assertFalse(ok2)
                self.assertEqual(len(calls), 1)
        finally:
            ei.register_privilege_prompter(prev_prompter)
            ei.reset_dependency_prompt_state()

        # GUI yetkilendirme diyaloğu duman testi
        _app = QApplication.instance() or QApplication([])
        dlg = SystemDepsAuthDialog(["cmake", "g++"], "apt", has_pkexec=True)
        dlg.pw_edit.setText("testpw")
        dlg._accept_sudo_or_pkexec()
        self.assertTrue(dlg.auth_result["approved"])
        self.assertEqual(dlg.auth_result["mode"], "sudo")
        self.assertEqual(dlg.auth_result["password"], "testpw")
        dlg.close()

    def test_github_token_header_and_bump_version_validation(self):
        from core import engine_installer as ei
        from core.config_manager import ConfigManager
        import importlib.util

        cfg = ConfigManager()
        prev_tok = cfg.get("github_token", "")
        try:
            cfg.data["github_token"] = "ghp_test_token_123"
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GITHUB_TOKEN", None)
                hdrs = ei._gh_headers()
                self.assertEqual(hdrs.get("Authorization"), "Bearer ghp_test_token_123")
        finally:
            cfg.data["github_token"] = prev_tok

        spec = importlib.util.spec_from_file_location("bump_version", Path(__file__).resolve().parent.parent / "packaging" / "bump_version.py")
        bv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bv)
        with self.assertRaises(ValueError):
            bv.bump_version("not-a-version")

    def test_spirv_headers_and_cuda_installer_support(self):
        from core import engine_installer as ei
        from core import hardware_detector as hd

        self.assertEqual(ei.map_tools_to_distro_packages(["spirv_headers"], "apt"), ["spirv-headers"])
        self.assertEqual(ei.map_tools_to_distro_packages(["spirv_headers"], "dnf"), ["spirv-headers-devel"])
        self.assertEqual(ei.map_tools_to_distro_packages(["spirv_headers"], "pacman"), ["spirv-headers"])
        self.assertEqual(ei.map_tools_to_distro_packages(["cuda_toolkit"], "apt"), ["nvidia-cuda-toolkit"])
        self.assertEqual(ei.map_tools_to_distro_packages(["cuda_toolkit"], "pacman"), ["cuda"])
        self.assertEqual(ei.map_tools_to_distro_packages(["cuda_toolkit"], "dnf"), [])

        self.assertTrue(ei._is_linux_x64_cudart_archive("cudart-llama-b5000-bin-ubuntu-cuda-12.8-x64.tar.gz"))
        self.assertFalse(ei._is_linux_x64_cudart_archive("cudart-llama-b5000-bin-win-cuda-12.8-x64.zip"))
        self.assertFalse(ei._is_linux_x64_archive("cudart-llama-b5000-bin-ubuntu-cuda-12.8-x64.tar.gz"))

        fake_releases = [{
            "tag_name": "b5000",
            "assets": [
                {"name": "llama-b5000-bin-ubuntu-x64.tar.gz", "browser_download_url": "https://ex/cpu.tar.gz"},
                {"name": "llama-b5000-bin-ubuntu-vulkan-x64.tar.gz", "browser_download_url": "https://ex/vk.tar.gz"},
                {"name": "llama-b5000-bin-ubuntu-cuda-12.8-x64.tar.gz", "browser_download_url": "https://ex/cu.tar.gz"},
                {"name": "cudart-llama-b5000-bin-ubuntu-cuda-12.8-x64.tar.gz", "browser_download_url": "https://ex/cudart.tar.gz"},
            ],
        }]
        with mock.patch.object(ei, "_fetch_github_releases", return_value=fake_releases):
            found = ei._find_release_assets_by_backend("ggml-org/llama.cpp")
            self.assertIn("cpu", found)
            self.assertIn("vulkan", found)
            self.assertIn("cuda", found)
            self.assertIn("cuda_cudart", found)

        with mock.patch.object(ei, "_find_spirv_headers_dir", return_value="/tmp/spirv/cmake"):
            vflags = ei._cmake_flags_for_backend("vulkan", "ace_music")
            self.assertIn("-DGGML_VULKAN=ON", vflags)
            self.assertIn("-DSPIRV-Headers_DIR=/tmp/spirv/cmake", vflags)

        with mock.patch.object(ei, "_find_nvcc", return_value="/usr/local/cuda/bin/nvcc"), \
             mock.patch.object(ei.shutil, "which", return_value="/usr/bin/nvidia-smi"):
            cflags = ei._cmake_flags_for_backend("cuda", "ace_music")
            self.assertIn("-DGGML_CUDA=ON", cflags)
            self.assertIn("-DCMAKE_CUDA_COMPILER=/usr/local/cuda/bin/nvcc", cflags)
            self.assertIn("-DCMAKE_CUDA_ARCHITECTURES=native", cflags)

        with mock.patch.object(hd, "get_cuda_lib_dirs", return_value=["/usr/local/cuda/lib64"]):
            ldp = hd.build_ld_library_path("/opt/eng/cuda", "cuda", {"LD_LIBRARY_PATH": "/usr/lib"})
            self.assertEqual(ldp, "/opt/eng/cuda:/usr/local/cuda/lib64:/usr/lib")


if __name__ == "__main__":
    unittest.main()
