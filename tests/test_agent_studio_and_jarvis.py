import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QGraphicsView

from core.agent_studio.graph_engine import (
    BUILTIN_FLOW_TEMPLATES,
    NODE_CATALOG,
    AgentFlowStore,
    FlowExecutionWorker,
    execute_single_node,
    fetch_tracked_web_sources,
    get_saved_tracked_sources,
    save_tracked_sources,
    topological_sort_flow,
)
from core.agent_studio.second_brain import SecondBrainManager, _char_trigram_vec
from core.agent_studio.telegram_bridge import (
    TelegramBridgeWorker,
    send_telegram_message,
    test_telegram_bot,
)
from core.i18n import i18n
from core.rag_manager import RAGManager
from ui.sidebar import PAGE_AGENTS, PAGE_HF, PAGE_MODELS, PAGE_SETTINGS, Sidebar
from ui.views.agent_studio_view import AgentStudioView
from ui.widgets.agent_studio.jarvis_overlay import JarvisFloatingBar
from ui.widgets.agent_studio.node_canvas import AgentFlowCanvasWidget


def _ensure_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestAgentStudioAndJarvis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _ensure_qapp()

    def test_topological_sort_valid_dag_and_cycle_detection(self):
        nodes = [
            {"id": "n1", "type": "manual_trigger"},
            {"id": "n2", "type": "system_doctor"},
            {"id": "n3", "type": "llm_prompt"},
            {"id": "n4", "type": "save_markdown"},
        ]
        edges = [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n3", "to": "n4"},
        ]
        ok, order, err = topological_sort_flow(nodes, edges)
        self.assertTrue(ok, err)
        self.assertEqual(order, ["n1", "n2", "n3", "n4"])

        # Cycle should be cleanly rejected
        cyclic_edges = edges + [{"from": "n4", "to": "n2"}]
        ok2, order2, err2 = topological_sort_flow(nodes, cyclic_edges)
        self.assertFalse(ok2)
        self.assertEqual(order2, [])
        self.assertTrue(len(err2) > 0)

    def test_flow_store_templates_upsert_reload_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "agent_flows.json"
            store = AgentFlowStore(db_path=db)
            self.assertEqual(len(store.flows), len(BUILTIN_FLOW_TEMPLATES))
            self.assertGreaterEqual(len(NODE_CATALOG), 16)

            custom = {
                "id": "custom_test_flow",
                "name": "Özel Test Akışı",
                "enabled": True,
                "nodes": [{"id": "n1", "type": "manual_trigger", "x": 10, "y": 20, "config": {"initial_input": "hello"}}],
                "edges": [],
            }
            store.upsert_flow(custom)
            reloaded = AgentFlowStore(db_path=db)
            found = reloaded.get_flow("custom_test_flow")
            self.assertIsNotNone(found)
            self.assertEqual(found["name"], "Özel Test Akışı")

            self.assertTrue(reloaded.delete_flow("custom_test_flow"))
            self.assertIsNone(reloaded.get_flow("custom_test_flow"))

    def test_execute_nodes_command_safety_and_markdown_export(self):
        with tempfile.TemporaryDirectory() as td:
            # Safe read-only shell command passes
            ok_s, out_s = execute_single_node(
                {"id": "n2", "type": "shell_readonly", "config": {"command": "uname -s"}},
                upstream_text="",
                all_outputs={},
            )
            self.assertTrue(ok_s, out_s)
            self.assertIn("Linux", out_s)

            # Destructive command MUST be blocked by command_safety
            ok_bad, out_bad = execute_single_node(
                {"id": "n_bad", "type": "shell_readonly", "config": {"command": "rm -rf /"}},
                upstream_text="",
                all_outputs={},
            )
            self.assertFalse(ok_bad)
            self.assertTrue("engel" in out_bad.lower() or "blocked" in out_bad.lower())

            # Full FlowExecutionWorker end-to-end: trigger -> shell_readonly -> save_markdown
            flow = {
                "id": "e2e_flow",
                "name": "E2E Safe Flow",
                "nodes": [
                    {"id": "n1", "type": "manual_trigger", "config": {"initial_input": "start"}},
                    {"id": "n2", "type": "shell_readonly", "config": {"command": "echo jarvis_ok"}},
                    {"id": "n3", "type": "save_markdown", "config": {"output_dir": td, "filename_prefix": "jarvis_test"}},
                ],
                "edges": [
                    {"from": "n1", "to": "n2"},
                    {"from": "n2", "to": "n3"},
                ],
            }
            worker = FlowExecutionWorker(flow=flow)
            results = []
            worker.flow_finished.connect(lambda ok, msg, outs: results.append((ok, msg, outs)))
            worker.run()  # Run synchronously in test thread for deterministic check
            self.assertEqual(len(results), 1)
            ok_all, _msg, outs = results[0]
            self.assertTrue(ok_all)
            self.assertIn("jarvis_ok", outs.get("n2", ""))
            md_files = list(Path(td).glob("jarvis_test_*.md"))
            self.assertEqual(len(md_files), 1)
            self.assertIn("jarvis_ok", md_files[0].read_text(encoding="utf-8"))

    def test_second_brain_incremental_sync_and_hybrid_search(self):
        with tempfile.TemporaryDirectory() as td:
            notes_dir = Path(td) / "obsidian_notes"
            notes_dir.mkdir()
            f1 = notes_dir / "gpu_notlari.md"
            f1.write_text("# Vulkan ve ROCm Ayarları\nAMD ekran kartlarında flash attention hız kazandırır.", encoding="utf-8")
            f2 = notes_dir / "muzik_fikri.txt"
            f2.write_text("Gece yağmuru altında synthwave ve lo-fi piyano bestesi.", encoding="utf-8")

            rag = RAGManager(db_path=str(Path(td) / "brain.db"))
            brain = SecondBrainManager(rag_manager=rag, cfg_path=Path(td) / "second_brain.json")

            res1 = brain.add_folder(str(notes_dir))
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["updated_files"], 2)

            # Second sync with no changes must skip unchanged files (incremental)
            res2 = brain.sync_watched_folders()
            self.assertEqual(res2["updated_files"], 0)

            # Modify file -> must detect change and re-index
            time.sleep(0.05)
            f1.write_text(
                "# Vulkan ve ROCm Ayarları\nAMD ekran kartlarında flash attention ve KV cache quantization hız kazandırır.",
                encoding="utf-8",
            )
            os.utime(f1, (time.time() + 2, time.time() + 2))
            res3 = brain.sync_watched_folders()
            self.assertEqual(res3["updated_files"], 1)

            # Hybrid search finds Turkish suffix/trigram match
            hits = brain.hybrid_query("flash attention vulkan", top_k=3)
            self.assertTrue(len(hits) >= 1)
            self.assertTrue(any("gpu_notlari.md" in h[0] for h in hits))
            self.assertGreater(float(_char_trigram_vec("vulkan").sum()), 0.0)

    def test_telegram_bridge_helpers_commands_and_allowlist(self):
        fake_get_me = MagicMock(status_code=200)
        fake_get_me.json.return_value = {"ok": True, "result": {"username": "jarvis_local_bot"}}
        fake_updates = MagicMock(status_code=200)
        fake_updates.json.return_value = {
            "ok": True,
            "result": [{"message": {"chat": {"id": 998877, "first_name": "Baybora"}}}],
        }
        with patch("core.agent_studio.telegram_bridge.requests.get", side_effect=[fake_get_me, fake_updates]):
            ok, msg, chats = test_telegram_bot("12345:FAKE_TOKEN")
            self.assertTrue(ok, msg)
            self.assertIn("@jarvis_local_bot", msg)
            self.assertEqual(len(chats), 1)
            self.assertEqual(chats[0]["chat_id"], "998877")

        fake_post = MagicMock(status_code=200, text="ok")
        with patch("core.agent_studio.telegram_bridge.requests.post", return_value=fake_post) as mock_post:
            ok_s, _ = send_telegram_message("12345:FAKE_TOKEN", "998877", "Merhaba Jarvis!")
            self.assertTrue(ok_s)
            self.assertEqual(mock_post.call_count, 1)

        worker = TelegramBridgeWorker("12345:FAKE_TOKEN", allowed_chat_ids=["998877"])
        self.assertIn("998877", worker.allowed_chat_ids)
        self.assertIn("Linux AI Studio", worker._handle_message("998877", "/yardim"))
        self.assertIn("CPU", worker._handle_message("998877", "/durum"))

        emitted = []
        worker.flow_run_requested.connect(lambda name, cid: emitted.append((name, cid)))
        rep_flow = worker._handle_message("998877", "/akis Sabah Özeti")
        self.assertIn("Sabah Özeti", rep_flow)
        self.assertEqual(emitted, [("Sabah Özeti", "998877")])

    def test_canvas_jarvis_bar_agent_view_and_sidebar_smoke(self):
        # 1) Node-graph canvas operations, pan mode, wheel zoom & hidden-viewport fit guard
        canvas = AgentFlowCanvasWidget()
        self.assertEqual(canvas.dragMode(), QGraphicsView.DragMode.ScrollHandDrag)
        canvas.load_flow(BUILTIN_FLOW_TEMPLATES[0])
        self.assertGreaterEqual(canvas.transform().m11(), 0.9)
        self.assertTrue(canvas._needs_fit)
        s0 = canvas.transform().m11()
        canvas.zoom_in()
        self.assertGreater(canvas.transform().m11(), s0)
        canvas.zoom_out()
        canvas.zoom_out()
        self.assertLess(canvas.transform().m11(), s0)
        canvas.reset_zoom()
        self.assertAlmostEqual(canvas.transform().m11(), 1.0, places=3)
        nodes, edges = canvas.export_graph()
        self.assertEqual(len(nodes), len(BUILTIN_FLOW_TEMPLATES[0]["nodes"]))
        self.assertEqual(len(edges), len(BUILTIN_FLOW_TEMPLATES[0]["edges"]))

        # Verify sidebar SVG icon is light-toned (not black currentColor)
        svg_txt = (Path(__file__).resolve().parent.parent / "assets" / "icons" / "agents.svg").read_text(encoding="utf-8")
        self.assertNotIn("currentColor", svg_txt)
        self.assertIn("#a0a0a0", svg_txt)

        new_nid = canvas.add_node("notify_output")
        self.assertTrue(bool(new_nid))
        src_nid = nodes[0]["id"]
        self.assertTrue(canvas.connect_nodes(src_nid, new_nid))
        canvas.set_node_status(new_nid, "running", "Test")
        canvas.set_node_status(new_nid, "done", "OK")
        canvas.remove_node(new_nid)
        nodes2, _ = canvas.export_graph()
        self.assertEqual(len(nodes2), len(nodes))

        # 2) Jarvis Floating Bar + AgentStudioView smoke + TR/EN retranslate
        prev_lang = i18n.current_lang
        try:
            view = AgentStudioView()
            self.assertEqual(view.tabs.count(), 4)
            bar = JarvisFloatingBar(voice_controller=view.voice_ctrl)
            self.assertIsNotNone(bar.input_edit)

            i18n.set_language("en")
            view.retranslate_ui()
            self.assertEqual(view.tabs.tabText(0), "Flow Studio")
            self.assertEqual(view.tabs.tabText(2), "Second Brain (RAG)")

            i18n.set_language("tr")
            view.retranslate_ui()
            self.assertEqual(view.tabs.tabText(0), "Akış Stüdyosu")
            view.shutdown()
        finally:
            i18n.set_language(prev_lang or "tr")

        # 3) Sidebar PAGE_AGENTS alignment
        sb = Sidebar()
        self.assertEqual(PAGE_AGENTS, 5)
        self.assertEqual(PAGE_MODELS, 6)
        self.assertEqual(PAGE_HF, 7)
        self.assertEqual(PAGE_SETTINGS, 9)
        self.assertEqual(len(sb.buttons), 10)
        self.assertFalse(sb.buttons[PAGE_AGENTS].icon().isNull())

    def test_global_custom_web_sources_rss_autodiscover_html_and_ssrf(self):
        # 1) Save & load user custom URLs via isolated ConfigManager
        from core.config_manager import ConfigManager
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigManager()
            cfg.config_file = Path(td) / "config.json"
            saved = save_tracked_sources(["example.org/rss.xml", "https://kernel.org", "example.org/rss.xml"], config=cfg)
            self.assertEqual(saved, ["https://example.org/rss.xml", "https://kernel.org"])
            self.assertEqual(get_saved_tracked_sources(config=cfg), saved)

        # 2) Direct RSS/Atom XML feed URL
        rss_xml = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Global Dev</title>
        <item><title>Linux 6.14 Released</title><link>https://kernel.org/614</link><description>New GPU drivers</description></item>
        </channel></rss>"""
        fake_rss_resp = MagicMock(
            status_code=200,
            url="https://kernel.org/rss.xml",
            headers={"Content-Type": "application/rss+xml"},
            content=rss_xml,
            text=rss_xml.decode("utf-8"),
        )
        with patch("core.agent_studio.graph_engine.requests.get", return_value=fake_rss_resp), \
             patch("core.web_tools._is_safe_public_url", return_value=(True, "")):
            ok_r, txt_r = fetch_tracked_web_sources(raw_urls="https://kernel.org/rss.xml", limit=5, lang="en")
            self.assertTrue(ok_r, txt_r)
            self.assertIn("Linux 6.14 Released", txt_r)

        # 3) Normal HTML page -> clean webpage extraction fallback
        fake_html = MagicMock(
            status_code=200,
            url="https://example.org/blog",
            headers={"Content-Type": "text/html"},
            content=b"<html><body><h1>Release Notes</h1><p>Global open source release.</p></body></html>",
            text="<html><body><h1>Release Notes</h1><p>Global open source release.</p></body></html>",
        )
        with patch("core.agent_studio.graph_engine.requests.get", return_value=fake_html), \
             patch("core.web_tools._is_safe_public_url", return_value=(True, "")), \
             patch("core.web_tools.fetch_webpage", return_value={"ok": True, "url": "https://example.org/blog", "title": "Release Notes", "content": "Global open source release."}):
            ok_h, txt_h = fetch_tracked_web_sources(raw_urls="https://example.org/blog", limit=5, lang="en")
            self.assertTrue(ok_h, txt_h)
            self.assertIn("Release Notes", txt_h)

        # 4) SSRF private localhost URL MUST be blocked
        ok_ssrf, txt_ssrf = fetch_tracked_web_sources(raw_urls="http://127.0.0.1:8080/secret", limit=5, lang="en")
        self.assertFalse(ok_ssrf)
        self.assertTrue("⛔" in txt_ssrf or "engellendi" in txt_ssrf.lower() or "private" in txt_ssrf.lower() or "local" in txt_ssrf.lower())

    def test_wayback_lookup_and_internet_archive_search_and_node(self):
        from core.internet_archive import internet_archive_search, wayback_lookup
        from core.web_tools import LIBRARY_WEB_TOOL_NAMES, parse_fallback_lib_web_requests

        # 1) Tool registration & fallback parser
        self.assertIn("wayback_lookup", LIBRARY_WEB_TOOL_NAMES)
        self.assertIn("internet_archive_search", LIBRARY_WEB_TOOL_NAMES)
        parsed = parse_fallback_lib_web_requests(
            '<tool_call>wayback_lookup{"url": "https://oldsite.example", "year_from": "2010", "year_to": "2014"}</tool_call>'
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["tool_name"], "wayback_lookup")

        # 2) Wayback Machine CDX + snapshot read + SSRF guard
        ok_priv = wayback_lookup("http://127.0.0.1/admin")
        self.assertFalse(ok_priv["ok"])

        fake_cdx = MagicMock(status_code=200)
        fake_cdx.json.return_value = [
            ["timestamp", "original", "statuscode", "mimetype"],
            ["20120514123000", "https://oldsite.example/post", "200", "text/html"],
            ["20140822180000", "https://oldsite.example/post", "200", "text/html"],
        ]
        fake_snap_html = MagicMock(
            status_code=200,
            text="<html><head><title>Old Archive Post</title></head><body><article><p>This defunct 2014 page was rescued from Wayback Machine.</p></article></body></html>",
        )
        with patch("core.internet_archive.requests.get", side_effect=[fake_cdx, fake_snap_html]), \
             patch("core.web_tools._is_safe_public_url", return_value=(True, "")):
            wb = wayback_lookup("https://oldsite.example/post", year_from="2010", year_to="2015", read_snapshot=True)
            self.assertTrue(wb["ok"], wb.get("error"))
            self.assertEqual(wb["snapshot_count"], 2)
            self.assertEqual(wb["selected_snapshot"]["date"], "2014-08-22 18:00")
            self.assertIn("rescued from Wayback Machine", wb["content"])

        # 3) Internet Archive collection search + direct files + official torrent URL
        fake_ia = MagicMock(status_code=200)
        fake_ia.json.return_value = {
            "response": {
                "numFound": 42,
                "docs": [
                    {
                        "identifier": "linux_history_1999",
                        "title": "Linux Kernel History 1999",
                        "creator": "Open Archive",
                        "date": "1999-03-01T00:00:00Z",
                        "mediatype": "texts",
                        "description": "Classic open-source book about Linux.",
                        "downloads": 12500,
                    }
                ],
            }
        }
        fake_files = MagicMock(status_code=200)
        fake_files.json.return_value = {
            "result": [
                {"name": "linux_history.pdf", "size": "2048000"},
                {"name": "linux_history_1999_archive.torrent", "size": "18200"},
            ]
        }
        with patch("core.internet_archive.requests.get", side_effect=[fake_ia, fake_files]):
            ia = internet_archive_search("Linux Kernel", mediatype="texts", year_from="1995", year_to="2005", include_files=True)
            self.assertTrue(ia["ok"], ia.get("error"))
            self.assertEqual(ia["total_found"], 42)
            self.assertEqual(ia["results"][0]["details_url"], "https://archive.org/details/linux_history_1999")
            self.assertTrue(ia["results"][0]["torrent_url"].endswith("linux_history_1999_archive.torrent"))
            self.assertEqual(len(ia["results"][0]["files"]), 2)

        # 4) Ajan Studio `internet_archive` node execution
        self.assertIn("internet_archive", NODE_CATALOG)
        with patch("core.internet_archive.requests.get", return_value=fake_ia):
            ok_nd, out_nd = execute_single_node(
                {"id": "n_ia", "type": "internet_archive", "config": {"mode": "archive_search", "query_or_url": "Linux Kernel", "year_from": "1995", "year_to": "2005", "limit": 5}},
                upstream_text="",
                all_outputs={},
            )
            self.assertTrue(ok_nd, out_nd)
            self.assertIn("Linux Kernel History 1999", out_nd)
            self.assertIn("_archive.torrent", out_nd)


if __name__ == "__main__":
    unittest.main()
