import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication
from PIL import Image

from core.i18n import i18n
from core.studio_orchestrator import (
    StudioOrchestrator,
    STUDIO_AGENT_TOOLS,
    parse_fallback_studio_requests,
)
from ui.widgets.chat_media_cards import InlineStudioTaskCard


class TestStudioOrchestratorAndCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _make_fake_models(self, root: Path) -> dict:
        photo_dir = root / "Photo"
        # Bundle 1: Z-Image Turbo (T2I)
        z_dir = photo_dir / "Tongyi" / "Z-Image-Turbo-GGUF"
        z_dir.mkdir(parents=True)
        (z_dir / "z-image-turbo-Q4_K_M.gguf").write_bytes(b"0" * 2048)
        (z_dir / "ae.safetensors").write_bytes(b"0" * 512)
        (z_dir / "Qwen3-4B-Q4_K_M.gguf").write_bytes(b"0" * 1024)

        # Bundle 2: Qwen-Image-Edit (Edit/Ref)
        qe_dir = photo_dir / "Comfy" / "Qwen-Image-Edit-2511-GGUF"
        qe_dir.mkdir(parents=True)
        (qe_dir / "qwen-image-edit-2511-Q5_K_M.gguf").write_bytes(b"0" * 4096)
        (qe_dir / "qwen_image_vae.safetensors").write_bytes(b"0" * 512)
        (qe_dir / "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf").write_bytes(b"0" * 1024)

        # Music Bundle: ACE-Step 1.5
        music_dir = root / "Music"
        ace_dir = music_dir / "Serveurperso" / "ACE-Step-1.5-GGUF"
        ace_dir.mkdir(parents=True)
        (ace_dir / "acestep-v1.5-turbo-Q8_0.gguf").write_bytes(b"0" * 2048)
        (ace_dir / "acestep-5Hz-lm-1.7B-Q8_0.gguf").write_bytes(b"0" * 1024)
        (ace_dir / "vae-BF16.gguf").write_bytes(b"0" * 512)
        (ace_dir / "Qwen3-Embedding-0.6B-BF16.gguf").write_bytes(b"0" * 512)

        # Video Bundle: Wan 2.2
        video_dir = root / "Video"
        wan_dir = video_dir / "QuantStack" / "Wan2.2-14B-GGUF"
        wan_dir.mkdir(parents=True)
        (wan_dir / "wan2.2-low-noise-Q4_K_M.gguf").write_bytes(b"0" * 4096)
        (wan_dir / "wan2.2-high_noise-Q4_K_M.gguf").write_bytes(b"0" * 4096)
        (wan_dir / "wan_2.1_vae.safetensors").write_bytes(b"0" * 512)
        (wan_dir / "umt5-xxl-encoder-Q4_K_M.gguf").write_bytes(b"0" * 1024)
        (wan_dir / "clip_vision_h.safetensors").write_bytes(b"0" * 512)

        return {"photo": str(photo_dir), "music": str(music_dir), "video": str(video_dir)}

    def test_tool_schema_and_fallback_parser(self):
        names = [t["function"]["name"] for t in STUDIO_AGENT_TOOLS]
        self.assertEqual(names, ["list_studio_models", "generate_image", "generate_music", "generate_video"])

        txt = (
            'Here you go:\n'
            '[GEN_PHOTO]{"prompt": "neon cyberpunk cat", "aspect_ratio": "16:9", "style": "Cyberpunk"}[/GEN_PHOTO]\n'
            '[GEN_MUSIC]synthwave 120 bpm instrumental[/GEN_MUSIC]'
        )
        reqs = parse_fallback_studio_requests(txt)
        self.assertEqual(len(reqs), 2)
        self.assertEqual(reqs[0]["category"], "photo")
        self.assertEqual(reqs[0]["args"]["aspect_ratio"], "16:9")
        self.assertEqual(reqs[1]["category"], "music")
        self.assertEqual(reqs[1]["args"]["prompt"], "synthwave 120 bpm instrumental")

        # Gemma-4 markdown ```json {"tool_name": "generate_image", "params": {...}}``` çıktısı
        gemma_txt = (
            "İşte çağrım:\n```json\n"
            '{\n  "tool_name": "generate_image",\n  "params": {\n'
            '    "prompt": "beautiful domestic cat, 8k",\n'
            '    "aspect_ratio": "16:9",\n'
            '    "style": "Photorealistic"\n  }\n}\n```\n'
        )
        g_reqs = parse_fallback_studio_requests(gemma_txt)
        self.assertEqual(len(g_reqs), 1)
        self.assertEqual(g_reqs[0]["tool_name"], "generate_image")
        self.assertEqual(g_reqs[0]["category"], "photo")
        self.assertEqual(g_reqs[0]["args"]["aspect_ratio"], "16:9")
        self.assertEqual(g_reqs[0]["args"]["style"], "Photorealistic")

        # <tool_call> + list_studio_models + Gemma call:generate_video{...}
        mixed_txt = (
            '<tool_call>{"name": "list_studio_models", "arguments": {"category": "photo"}}</tool_call>\n'
            'call:generate_video{prompt:"drone flying over snow mountains",duration:4}'
        )
        m_reqs = parse_fallback_studio_requests(mixed_txt)
        self.assertEqual([r["tool_name"] for r in m_reqs], ["list_studio_models", "generate_video"])
        self.assertEqual(m_reqs[1]["args"]["duration"], 4)

        # Gemma-4 ozel <|"> string token'li <tool_call>generate_image{...}</tool_call> ciktisi
        gemma4_tok_txt = (
            'İşte istediğiniz görseli oluşturacak araç çağrısı:\n'
            '<tool_call>generate_image{aspect_ratio:<|">16:9<|">,prompt:<|">A majestic, photorealistic Maine Coon cat, 8k: ultra detailed.<|">,style:<|">Photorealistic<|">}</tool_call>'
        )
        gt_reqs = parse_fallback_studio_requests(gemma4_tok_txt)
        self.assertEqual(len(gt_reqs), 1)
        self.assertEqual(gt_reqs[0]["tool_name"], "generate_image")
        self.assertEqual(gt_reqs[0]["category"], "photo")
        self.assertEqual(gt_reqs[0]["args"]["aspect_ratio"], "16:9")
        self.assertEqual(gt_reqs[0]["args"]["style"], "Photorealistic")
        self.assertIn("Maine Coon", gt_reqs[0]["args"]["prompt"])

    def test_smart_model_selection_and_vram_assessment(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = self._make_fake_models(root)
            ref_png = root / "portrait.png"
            Image.new("RGB", (128, 128), (40, 80, 120)).save(ref_png)

            # ConfigManager'in gerçek 'paths' anahtarından doğrudan (override olmadan) okuma testi
            class _FakeCfg:
                def __init__(self, d):
                    self._d = d

                def get(self, k, default=None):
                    return self._d.get(k, default)

            orch = StudioOrchestrator(config=_FakeCfg({"paths": paths}))
            catalog = orch.list_installed_models("all")
            self.assertEqual(len(catalog["photo"]), 2)
            self.assertEqual(len(catalog["music"]), 1)
            self.assertEqual(len(catalog["video"]), 1)

            # 1) Reference edit -> must auto-pick Qwen-Image-Edit over Z-Image!
            low_vram_probe = {
                "backend": "vulkan", "gpu_name": "Test 8GB GPU", "total_gb": 8.0,
                "used_gb": 5.5, "free_gb": 2.5, "gpu_index": 0, "is_cpu_only": False,
            }
            with patch("core.studio_orchestrator._probe_gpu_vram", return_value=low_vram_probe):
                plan_edit = orch.plan_generation(
                    "photo",
                    {"prompt": "change jacket to red leather", "ref_image": str(ref_png), "aspect_ratio": "16:9", "style": "Cinematic"},
                    llm_loaded=True,
                    llm_vram_gb=5.0,
                    llm_gpu_index=0,
                    model_paths=paths,
                )
            self.assertTrue(plan_edit["ok"])
            self.assertIn("edit", plan_edit["params"]["preset_key"])
            self.assertEqual(plan_edit["params"]["width"], 1280)
            self.assertEqual(plan_edit["params"]["height"], 704)
            self.assertEqual(plan_edit["params"]["styles"], ["Cinematic"])
            self.assertTrue(plan_edit["vram"]["vram_tight"])
            self.assertTrue(plan_edit["vram"]["suggest_temp_unload_llm"])

            # 2) 48 GB unified iGPU -> VRAM should NOT be tight!
            big_vram_probe = {
                "backend": "vulkan", "gpu_name": "Radeon 780M 48GB", "total_gb": 48.0,
                "used_gb": 20.0, "free_gb": 28.0, "gpu_index": 0, "is_cpu_only": False,
            }
            with patch("core.studio_orchestrator._probe_gpu_vram", return_value=big_vram_probe):
                plan_music = orch.plan_generation(
                    "music",
                    {"prompt": "uplifting trance 138 bpm", "duration": 90, "bpm": 138, "vocal_mode": "instrumental"},
                    llm_loaded=True,
                    llm_vram_gb=20.0,
                    llm_gpu_index=0,
                    model_paths=paths,
                )
                plan_video = orch.plan_generation(
                    "video",
                    {"prompt": "drone flyover rainy cyberpunk city", "mode": "i2v", "init_image": str(ref_png), "duration": 3},
                    llm_loaded=True,
                    llm_vram_gb=20.0,
                    llm_gpu_index=0,
                    model_paths=paths,
                )

            self.assertTrue(plan_music["ok"])
            self.assertEqual(plan_music["params"]["engine_type"], "ace_step")
            self.assertEqual(plan_music["params"]["duration"], 90)
            self.assertFalse(plan_music["vram"]["vram_tight"])

            self.assertTrue(plan_video["ok"])
            self.assertEqual(plan_video["params"]["mode"], "i2v")
            self.assertEqual(plan_video["params"]["init_img"], str(ref_png))
            self.assertFalse(plan_video["vram"]["vram_tight"])

    def test_inline_studio_task_card_approval_and_replay(self):
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "out.png"
            Image.new("RGB", (256, 256), (90, 140, 200)).save(img_p)

            plan = {
                "ok": True,
                "category": "photo",
                "summary": "FLUX.1 Dev • 1024×1024 • 20 steps",
                "params": {"prompt": "rainy neon street"},
                "vram": {
                    "gpu_name": "Test GPU", "est_gb": 9.5, "free_gb": 3.0, "total_gb": 12.0,
                    "vram_tight": True, "suggest_temp_unload_llm": True, "warning": "VRAM tight",
                },
            }
            card = InlineStudioTaskCard(plan=plan, tool_call_id="tc_1", llm_loaded=True)
            self.assertTrue(card.chk_temp_unload.isChecked())

            approved_calls = []
            card.approved.connect(lambda c, unload: approved_calls.append(unload))
            card._on_approve()
            self.assertEqual(approved_calls, [True])

            card.add_result_record({
                "path": str(img_p), "width": 256, "height": 256,
                "elapsed_sec": 3.4, "model_name": "flux.gguf",
            })
            card.mark_finished(True, "Done")
            self.assertEqual(len(card.get_result_records()), 1)

            # Replay card from saved chat history
            replay = InlineStudioTaskCard(
                plan=plan,
                replay_record={"path": str(img_p), "width": 256, "height": 256, "model_name": "flux.gguf"},
            )
            self.assertFalse(replay.approval_row_w.isVisible())
            self.assertEqual(len(replay.get_result_records()), 1)
            card.stop_all_media()
            replay.stop_all_media()

    def test_chat_view_studio_approval_runs_engine_and_updates_card(self):
        """ChatView._on_studio_card_approved gercek thread + sinyal + sonuc akisini uctan uca dogrular."""
        from unittest.mock import MagicMock
        from PyQt6.QtCore import QObject, pyqtSignal, QTimer
        import ui.views.chat_view as chat_view_mod

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = self._make_fake_models(root)
            out_img = root / "gen_cat.png"
            Image.new("RGB", (256, 144), (110, 160, 210)).save(out_img)

            class _FakeCfg:
                def get(self, k, d=None):
                    if k == "paths":
                        return paths
                    if k == "hardware_allocation":
                        return {"photo": {}, "llm": {}}
                    return d
                def set(self, k, v):
                    pass

            class _FakeStore:
                def get_model_config(self, _p):
                    return {}

            class _FakeLLM(QObject):
                state_changed = pyqtSignal(str)
                log_received = pyqtSignal(str)
                metrics_updated = pyqtSignal(dict)
                current_model_path = ""
                current_model_name = "gemma-4"
                current_backend = "vulkan"
                ctx_size = 8192
                internal_port = 18080
                slots_poller = MagicMock(_active=False)
                def is_running(self): return True
                def is_loading(self): return False
                def get_process_memory_gb(self): return 4.0
                def set_tool_active(self, _a, _b=""): pass

            class _FakePhotoEng(QObject):
                generation_progress = pyqtSignal(int, str)
                log_received = pyqtSignal(str)
                preview_updated = pyqtSignal(str)
                image_generated = pyqtSignal(dict)
                generation_finished = pyqtSignal(bool, str)
                stopped = False
                def stop_generation(self):
                    self.stopped = True
                def generate_image(self, params):
                    self.generation_progress.emit(25, "Adim 2/8")
                    self.log_received.emit("[sd-cli] Generating cat...")
                    self.image_generated.emit({
                        "path": str(out_img),
                        "width": 1280,
                        "height": 704,
                        "elapsed_sec": 2.1,
                        "model_name": os.path.basename(params["model_path"]),
                    })
                    self.generation_finished.emit(True, "Tamamlandi")

            started_events = []
            prog_events = []
            media_events = []
            with patch.object(chat_view_mod, "ConfigManager", return_value=_FakeCfg()), \
                 patch.object(chat_view_mod, "ModelConfigStore", return_value=_FakeStore()), \
                 patch.object(chat_view_mod, "RAGManager", return_value=MagicMock(get_summary=lambda: ([], 0))), \
                 patch.object(chat_view_mod, "PhotoEngineManager", _FakePhotoEng), \
                 patch.object(chat_view_mod, "CHATS_DB_PATH", root / "chats.json"):
                from core.library.indexer import LibraryManager
                tmp_lib = LibraryManager(db_path=root / "library.db", config=_FakeCfg())
                cv = chat_view_mod.ChatView(_FakeLLM(), gateway=None, library_manager=tmp_lib)
                cv.studio_job_started.connect(lambda cat, pl: started_events.append((cat, pl.get("summary"))))
                cv.studio_progress_updated.connect(lambda cat, pct, msg, pp: prog_events.append((cat, pct, msg)))
                cv.studio_media_generated.connect(lambda cat, rec: media_events.append((cat, rec.get("path"))))

                cv._present_studio_generation_requests([
                    ("fb_cat", "generate_image", "photo", {"prompt": "beautiful cat", "aspect_ratio": "16:9"}, False)
                ])
                cards = cv.findChildren(InlineStudioTaskCard)
                self.assertEqual(len(cards), 1)
                card = cards[0]
                card.chk_temp_unload.setChecked(False)
                card._on_approve()

                QTimer.singleShot(350, self._app.quit)
                self._app.exec()

                self.assertEqual(len(started_events), 1)
                self.assertTrue(any(p[1] == 25 for p in prog_events))
                self.assertEqual(len(media_events), 1)
                self.assertEqual(media_events[0][1], str(out_img))
                self.assertEqual(len(card.get_result_records()), 1)
                self.assertIn("Generating cat", card.log_box.toPlainText())
                card.stop_all_media()


if __name__ == "__main__":
    unittest.main()
