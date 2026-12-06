"""
Linux AI Studio — Sohbet Süper Güçleri & Gelişmiş İnternet Hakimiyeti Birim Testleri:
  - Derin Web Araştırması, Canlı RSS/Atom Haberler, YouTube Transkript, Hava/Kur/Kripto/GitHub, Güvenli İndirici
  - Kalıcı Uzun Süreli Kullanıcı Hafızası (SQLite)
  - Özel /komut Makro Zincirleri
  - İzole Python Veri Laboratuvarı (gerçek matplotlib grafik + güvenlik engeli)
  - Tek Tıkla Linux Sistem Doktoru
  - Jarvis Ses Kaydedici & Zaman Damgalı Medya Transkripti
  - Data Lab, AI Konsey, Zaman Damgası Atlama, Hafıza/Makro Diyalogları ve Canlı Artifact Yan Paneli
"""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.chat_macros import ChatMacroManager
from core.chat_memory import UserMemoryStore
from core.data_lab import run_python_data_lab
from core.system_doctor import run_system_doctor
from core.voice_transcriber import (
    LinuxMicRecorder,
    extract_clickable_timestamps,
    parse_timestamp_to_seconds,
    transcribe_media,
)
from core.web_tools import (
    LIBRARY_WEB_TOOL_NAMES,
    _vtt_or_srt_to_timestamped_lines,
    fetch_rss_news,
    fetch_youtube_transcript,
    get_weather_and_rates,
    parse_fallback_lib_web_requests,
    web_deep_research,
    web_download_file,
)


class TestSuperchargedWebMastery(unittest.TestCase):
    def test_all_new_superpower_tools_registered_and_fallback_parsed(self):
        expected = {
            "web_deep_research", "fetch_rss_news", "fetch_youtube_transcript",
            "web_download_file", "get_weather_and_rates", "save_user_memory",
            "recall_user_memory", "run_python_data_lab", "run_system_doctor",
            "transcribe_media", "open_live_artifact",
        }
        self.assertTrue(expected.issubset(LIBRARY_WEB_TOOL_NAMES))

        fb = parse_fallback_lib_web_requests(
            '```json\n{"tool_name": "run_python_data_lab", "params": {"title": "Satışlar", "code": "print(42)"}}\n```'
        )
        self.assertEqual(len(fb), 1)
        self.assertEqual(fb[0]["tool_name"], "run_python_data_lab")
        self.assertEqual(fb[0]["args"]["title"], "Satışlar")

    def test_web_deep_research_crawls_sources_in_parallel(self):
        fake_search = {
            "ok": True,
            "results": [
                {"title": "Kaynak 1", "url": "https://example.org/a", "snippet": "Özet A"},
                {"title": "Kaynak 2", "url": "https://example.org/b", "snippet": "Özet B"},
            ],
        }
        with patch("core.web_tools.web_search", return_value=fake_search), \
             patch("core.web_tools.fetch_webpage", side_effect=lambda u, **kw: {"ok": True, "url": u, "title": "Page", "content": f"İçerik {u}"}):
            res = web_deep_research("Linux GPU Vulkan", max_sources=2)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source_count"], 2)
        self.assertIn("https://example.org/a", res["sources"][0]["excerpt"])

    def test_fetch_rss_news_parses_rss_xml_and_blocks_private_ssrf(self):
        rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Tech</title>
          <item>
            <title>Linux 6.14 Yayinlandi</title>
            <link>https://example.org/linux-614</link>
            <pubDate>Mon, 07 Dec 2026 08:00:00 GMT</pubDate>
            <description><![CDATA[<p>Yeni GPU suruculeri eklendi.</p>]]></description>
          </item>
        </channel></rss>"""
        fake_r = MagicMock(content=rss_xml)
        fake_r.raise_for_status = MagicMock()
        with patch("core.web_tools.requests.get", return_value=fake_r):
            res = fetch_rss_news("linux", lang="tr", limit=5)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["items"][0]["title"], "Linux 6.14 Yayinlandi")

        blocked = fetch_rss_news("http://127.0.0.1:9999/feed.xml")
        self.assertFalse(blocked["ok"])

    def test_vtt_parser_and_youtube_transcript_mocked(self):
        vtt = (
            "WEBVTT\n\n"
            "00:00:05.000 --> 00:00:09.000\nMerhaba arkadaslar.\n\n"
            "00:02:15.500 --> 00:02:20.000\nSimdi kernel optimizasyonuna gecelim.\n"
        )
        out = _vtt_or_srt_to_timestamped_lines(vtt)
        self.assertIn("[00:05] Merhaba arkadaslar.", out)
        self.assertIn("[02:15] Simdi kernel optimizasyonuna gecelim.", out)

        def _fake_yt_run(cmd, **kw):
            out_idx = cmd.index("-o") + 1
            out_dir = Path(cmd[out_idx]).parent
            (out_dir / "vid.tr.vtt").write_text(vtt, encoding="utf-8")
            return MagicMock(returncode=0, stdout="Linux Dersleri|||OpenSourceTR|||620\n", stderr="")

        with patch("core.web_tools._is_safe_public_url", return_value=(True, "")), \
             patch("core.web_tools.shutil.which", return_value="/usr/bin/yt-dlp"), \
             patch("core.web_tools.subprocess.run", side_effect=_fake_yt_run):
            yt = fetch_youtube_transcript("https://www.youtube.com/watch?v=demo123", lang="tr")
        self.assertTrue(yt["ok"])
        self.assertEqual(yt["title"], "Linux Dersleri")
        self.assertIn("[02:15]", yt["transcript"])

    def test_web_download_file_and_live_weather_currency_github(self):
        with tempfile.TemporaryDirectory() as td:
            payload = b"hello-linux-ai-studio-file"
            fake_ctx = MagicMock()
            fake_ctx.__enter__.return_value = MagicMock(
                url="https://example.org/readme.txt",
                raise_for_status=MagicMock(),
                iter_content=lambda chunk_size=65536: [payload],
            )
            with patch("core.web_tools._is_safe_public_url", return_value=(True, "")), \
                 patch("core.web_tools.requests.get", return_value=fake_ctx):
                dl = web_download_file("https://example.org/readme.txt", save_dir=td)
            self.assertTrue(dl["ok"])
            self.assertEqual(dl["sha256"], hashlib.sha256(payload).hexdigest())
            self.assertTrue(Path(dl["saved_path"]).is_file())

        # Weather & Currency mocked
        w_resp = MagicMock(json=lambda: {"current_condition": [{"temp_C": "18", "FeelsLikeC": "17", "humidity": "60", "windspeedKmph": "12", "weatherDesc": [{"value": "Partly cloudy"}]}]})
        w_resp.raise_for_status = MagicMock()
        with patch("core.web_tools.requests.get", return_value=w_resp):
            w = get_weather_and_rates("weather", "Istanbul")
        self.assertTrue(w["ok"])
        self.assertEqual(w["temp_c"], "18")

        c_resp = MagicMock(json=lambda: {"rates": {"TRY": 36.5, "EUR": 0.92}, "time_last_update_utc": "now"})
        c_resp.raise_for_status = MagicMock()
        with patch("core.web_tools.requests.get", return_value=c_resp):
            c = get_weather_and_rates("currency", "USD")
        self.assertTrue(c["ok"])
        self.assertEqual(c["rates"]["TRY"], 36.5)


class TestMemoryMacrosDataLabAndDoctor(unittest.TestCase):
    def test_persistent_user_memory_crud_and_prompt_block(self):
        with tempfile.TemporaryDirectory() as td:
            st = UserMemoryStore(db_path=Path(td) / "mem.db")
            r1 = st.add_memory("Arch Linux ve Hyprland kullanıyorum", category="tech_stack")
            self.assertTrue(r1["ok"])
            self.assertFalse(r1["duplicate"])
            r2 = st.add_memory("Arch Linux ve Hyprland kullanıyorum", category="tech_stack")
            self.assertTrue(r2["duplicate"])
            self.assertEqual(st.count(), 1)

            blk = st.build_system_prompt_block()
            self.assertIn("Arch Linux", blk)
            self.assertTrue(st.update_memory(r1["id"], "Fedora Linux kullanıyorum"))
            self.assertEqual(len(st.list_memories(query="fedora")), 1)
            self.assertTrue(st.delete_memory(r1["id"]))
            self.assertEqual(st.count(), 0)

    def test_chat_macros_builtin_and_custom(self):
        with tempfile.TemporaryDirectory() as td:
            mm = ChatMacroManager(db_path=Path(td) / "macros.json")
            m1 = mm.expand_input("/derin-arastir RISC-V 2026")
            self.assertIsNotNone(m1)
            self.assertIn("RISC-V 2026", m1["prompt"])

            m2 = mm.expand_input("/konsey Mikroservis mi Monolit mi?")
            self.assertEqual(m2["mode"], "council")
            self.assertEqual(m2["arg"], "Mikroservis mi Monolit mi?")

            mm.save_custom_macro("/ozet-gun", "Gün Sonu", "Bugünün {arg} özetini çıkar")
            m3 = mm.expand_input("/ozet-gun kod")
            self.assertIn("Bugünün kod özetini çıkar", m3["prompt"])
            self.assertTrue(mm.delete_custom_macro("/ozet-gun"))

    def test_python_data_lab_real_chart_and_safety_guard(self):
        with tempfile.TemporaryDirectory() as td:
            # Güvenlik engeli
            bad = run_python_data_lab("import subprocess\nsubprocess.run(['ls'])", out_root=td)
            self.assertFalse(bad["ok"])
            self.assertIn("güvenlik", bad["error"].lower())

            # Gerçek numpy + matplotlib grafiği
            code = (
                "import numpy as np\n"
                "vals = np.array([10, 25, 40, 35])\n"
                "print('MEAN:', float(vals.mean()))\n"
                "plt.figure(figsize=(5, 3))\n"
                "plt.bar(['Q1', 'Q2', 'Q3', 'Q4'], vals, color='#38bdf8')\n"
                "plt.title('Ceyrek Satislar')\n"
                "plt.show()\n"
            )
            res = run_python_data_lab(code, title="Çeyrek Satış Analizi", out_root=td)
            self.assertTrue(res["ok"], res.get("stderr") or res.get("error"))
            self.assertIn("MEAN: 27.5", res["stdout"])
            self.assertEqual(len(res["charts"]), 1)
            self.assertTrue(Path(res["charts"][0]).is_file())

            # matplotlib olmayan temiz ortamda (CI / minimal kurulum) Pillow yedeğinin çalıştığını doğrula!
            with patch.dict(os.environ, {"_LAS_DISABLE_MPL": "1"}):
                res_fb = run_python_data_lab(
                    "import matplotlib.pyplot as plt\n" + code,
                    title="Pillow Yedek Grafik",
                    out_root=td,
                )
            self.assertTrue(res_fb["ok"], res_fb.get("stderr") or res_fb.get("error"))
            self.assertEqual(len(res_fb["charts"]), 1)
            self.assertTrue(Path(res_fb["charts"][0]).is_file())

    def test_linux_system_doctor_snapshot(self):
        rep = run_system_doctor(focus="all")
        self.assertTrue(rep["ok"])
        self.assertIn("system", rep)
        self.assertIn("memory", rep)
        self.assertGreater(rep["memory"]["total_gb"], 0.0)


class TestVoiceTranscriberAndSuperpowerUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_timestamps_and_local_media_transcribe_via_srt(self):
        self.assertEqual(parse_timestamp_to_seconds("[04:12]"), 252)
        self.assertEqual(parse_timestamp_to_seconds("1:02:05"), 3725)
        ts = extract_clickable_timestamps("[01:20] Giriş bölümü\n[12:45] Bellek analizi\n")
        self.assertEqual(len(ts), 2)
        self.assertEqual(ts[1]["seconds"], 765)

        cmd = LinuxMicRecorder.detect_recorder_cmd("/tmp/test.wav")
        self.assertTrue(isinstance(cmd, list))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vid = root / "lecture.mkv"
            vid.write_bytes(b"fake")
            (root / "lecture.tr.srt").write_text(
                "1\n00:01:05,000 --> 00:01:10,000\nBugun yapay zeka konusuyoruz.\n",
                encoding="utf-8",
            )
            res = transcribe_media(str(vid), lang="tr")
            self.assertTrue(res["ok"])
            self.assertEqual(res["method"], "external_subtitle")
            self.assertIn("[01:05]", res["transcript"])

    def test_superpower_widgets_and_live_artifact_drawer_smoke(self):
        from ui.widgets.artifact_drawer import LiveArtifactDrawer
        from ui.widgets.chat_superpowers_ui import (
            InlineCouncilCard,
            InlineDataLabCard,
            InlineTimestampJumpBar,
            MacroManagerDialog,
            MemoryManagerDialog,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Data Lab Card
            dl_res = run_python_data_lab(
                "plt.plot([1,2,3],[2,4,6]); plt.show(); print('OK')",
                title="Test Grafiği",
                out_root=str(root),
            )
            dcard = InlineDataLabCard(dl_res)
            self.assertEqual(len(dl_res["charts"]), 1)

            # Council Card
            ccard = InlineCouncilCard("En iyi Linux dosya sistemi?")
            ccard.set_role_text("architect", "Btrfs snapshot avantajı")
            ccard.set_role_text("critic", "EXT4 kararlılığı")
            ccard.set_role_text("judge", "Nihai öneri: Btrfs + düzenli snapshot", select_tab=True)
            self.assertIn("Btrfs", ccard.get_synthesis())

            # Timestamp Jump Bar
            jumped = []
            tbar = InlineTimestampJumpBar([{"ts": "02:30", "seconds": 150, "label": "Bölüm 1"}])
            tbar.jump_requested.connect(jumped.append)

            # Live Artifact Drawer (v1 HTML + v2 SVG)
            drawer = LiveArtifactDrawer()
            drawer.load_artifact("Pomodoro", "<html><body><h1>25:00</h1></body></html>", kind="html", show_panel=False)
            drawer.load_artifact("Logo", "<svg xmlns='http://www.w3.org/2000/svg' width='64' height='64'><circle cx='32' cy='32' r='20'/></svg>", kind="svg", show_panel=False)
            self.assertEqual(drawer.ver_combo.count(), 2)

            # Dialogs instantiate cleanly
            ms = UserMemoryStore(db_path=root / "m.db")
            ms.add_memory("Karanlık tema seviyorum", category="preferences")
            mdlg = MemoryManagerDialog(ms)
            self.assertEqual(mdlg.list_w.count(), 1)

            mm = ChatMacroManager(db_path=root / "mc.json")
            mcdlg = MacroManagerDialog(mm)
            self.assertGreaterEqual(mcdlg.list_w.count(), 8)


if __name__ == "__main__":
    unittest.main()
