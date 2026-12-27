"""
Sohbet içi native YouTube akış & altyazı çözücü, web_deep_research video entegrasyonu,
InlineWebGalleryCard 'Sohbette İzle' sinyali ve InlineYouTubeVideoCard birim testleri.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QPushButton

from core.web_tools import (
    LIBRARY_WEB_TOOL_NAMES,
    parse_fallback_lib_web_requests,
    web_deep_research,
)
from core.youtube_player import (
    build_youtube_embed_url,
    canonical_youtube_url,
    extract_youtube_video_id,
    is_youtube_url,
    register_local_stream_proxy,
    resolve_youtube_stream,
    vtt_to_srt,
)


class TestYouTubeStreamResolver(unittest.TestCase):
    def test_extract_video_id_all_url_forms(self):
        vid = "dQw4w9WgXcQ"
        samples = [
            f"https://www.youtube.com/watch?v={vid}",
            f"https://youtu.be/{vid}?t=42",
            f"https://www.youtube.com/shorts/{vid}",
            f"https://www.youtube.com/embed/{vid}",
            f"https://youtube.com/live/{vid}",
            f"https://music.youtube.com/watch?v={vid}&list=PL123",
        ]
        for u in samples:
            self.assertEqual(extract_youtube_video_id(u), vid, f"Failed for {u}")
            self.assertTrue(is_youtube_url(u))
        self.assertEqual(extract_youtube_video_id("https://example.com/video"), "")
        self.assertFalse(is_youtube_url("https://example.com/video"))
        self.assertEqual(canonical_youtube_url(f"https://youtu.be/{vid}"), f"https://www.youtube.com/watch?v={vid}")

    def test_vtt_to_srt_converts_cleanly(self):
        vtt = (
            "WEBVTT\nKind: captions\nLanguage: tr\n\n"
            "00:00:01.000 --> 00:00:04.500\n<c>Merhaba Linux &amp; AI</c>\n\n"
            "00:00:05.000 --> 00:00:08.250\nİkinci satır\n"
        )
        srt = vtt_to_srt(vtt)
        self.assertIn("1\n00:00:01,000 --> 00:00:04,500\nMerhaba Linux & AI", srt)
        self.assertIn("2\n00:00:05,000 --> 00:00:08,250\nİkinci satır", srt)

    def test_resolve_youtube_stream_success_and_missing_ytdlp(self):
        vid = "abcdefghijk"
        url = f"https://www.youtube.com/watch?v={vid}"

        # 1) yt-dlp yoksa missing_ytdlp=True dönmeli
        with patch("core.youtube_player.is_safe_public_url", return_value=(True, "")), \
             patch("core.youtube_player.find_yt_dlp_binary", return_value=""):
            res_miss = resolve_youtube_stream(url)
        self.assertFalse(res_miss["ok"])
        self.assertTrue(res_miss.get("missing_ytdlp"))

        # 2) Mock yt-dlp JSON + altyazı indirme -> .srt önbelleği ve stream_url dönmeli
        fake_json = {
            "id": vid,
            "title": "Linux Kernel 6.12 Deep Dive",
            "channel": "Linux Channel",
            "duration": 612,
            "height": 720,
            "ext": "mp4",
            "url": "https://rr1---sn-demo.googlevideo.com/videoplayback?id=123",
            "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "subtitles": {
                "tr": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=tr"}]
            },
        }
        fake_proc = MagicMock(returncode=0, stdout=json.dumps(fake_json), stderr="")
        fake_sub_resp = MagicMock(
            status_code=200,
            text="WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nMerhaba çekirdek\n",
        )
        with tempfile.TemporaryDirectory() as td:
            with patch("core.youtube_player.YT_SUB_CACHE_DIR", Path(td)), \
                 patch("core.youtube_player.is_safe_public_url", return_value=(True, "")), \
                 patch("core.youtube_player.find_yt_dlp_binary", return_value="/usr/bin/yt-dlp"), \
                 patch("core.youtube_player.subprocess.run", return_value=fake_proc), \
                 patch("core.youtube_player._probe_stream_accessible", return_value=(True, 206)), \
                 patch("core.youtube_player.requests.get", return_value=fake_sub_resp):
                res = resolve_youtube_stream(url, preferred_lang="tr", quality="720p")

            self.assertTrue(res["ok"])
            self.assertEqual(res["title"], "Linux Kernel 6.12 Deep Dive")
            self.assertEqual(res["channel"], "Linux Channel")
            self.assertIn("googlevideo.com", res["stream_url"])
            self.assertTrue(res["playback_url"].startswith("http://127.0.0.1:"))
            self.assertTrue(os.path.isfile(res["subtitle_path"]))
            self.assertIn("Merhaba çekirdek", Path(res["subtitle_path"]).read_text(encoding="utf-8"))

        # 3) Eski sistem yt-dlp 403 verirse güncel yt-dlp otomatik indirilip tekrar denenmeli
        with patch("core.youtube_player.is_safe_public_url", return_value=(True, "")), \
             patch("core.youtube_player.find_yt_dlp_binary", return_value="/usr/bin/yt-dlp"), \
             patch("core.youtube_player.subprocess.run", return_value=fake_proc), \
             patch("core.youtube_player._probe_stream_accessible", side_effect=[(False, 403), (True, 206)]), \
             patch("core.youtube_player.install_yt_dlp_binary", return_value={"ok": True, "binary": "/tmp/fresh-yt-dlp"}) as m_upd:
            res_healed = resolve_youtube_stream(url, fetch_subtitle=False)
        self.assertTrue(res_healed["ok"])
        m_upd.assert_called_once()

    def test_local_stream_proxy_forwards_headers_and_range(self):
        import urllib.request

        seen_headers = {}

        def _fake_upstream(u, headers=None, **kwargs):
            seen_headers.update(headers or {})
            m = MagicMock()
            m.status_code = 206
            m.headers = {
                "Content-Type": "video/mp4",
                "Accept-Ranges": "bytes",
                "Content-Range": "bytes 0-11/12",
                "Content-Length": "12",
            }
            m.iter_content = lambda chunk_size=65536: iter([b"FAKE_MP4_OK!"])
            return m

        local_url = register_local_stream_proxy(
            "https://example.org/demo.mp4",
            headers={"User-Agent": "CustomYTAgent/1.0", "X-Test": "42"},
            ext="mp4",
        )
        self.assertTrue(local_url.startswith("http://127.0.0.1:"))
        req = urllib.request.Request(local_url, headers={"Range": "bytes=0-11"})
        with patch("core.youtube_player.requests.get", side_effect=_fake_upstream):
            with urllib.request.urlopen(req, timeout=5) as resp:
                status = resp.status
                body = resp.read()
        self.assertEqual(status, 206)
        self.assertEqual(body, b"FAKE_MP4_OK!")
        self.assertEqual(seen_headers.get("User-Agent"), "CustomYTAgent/1.0")
        self.assertEqual(seen_headers.get("Range"), "bytes=0-11")

    def test_youtube_local_embed_page_serves_iframe_with_referrer(self):
        import urllib.request

        embed_u = build_youtube_embed_url("https://youtu.be/dQw4w9WgXcQ", lang="tr", autoplay=True)
        self.assertTrue(embed_u.startswith("http://127.0.0.1:"))
        self.assertIn("/embed/dQw4w9WgXcQ", embed_u)
        with urllib.request.urlopen(embed_u, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
        self.assertIn("https://www.youtube.com/embed/dQw4w9WgXcQ", html)
        self.assertIn("strict-origin-when-cross-origin", html)
        self.assertIn("allowfullscreen", html)

    def test_deep_research_includes_youtube_videos_and_tool_registered(self):
        self.assertIn("play_youtube_video", LIBRARY_WEB_TOOL_NAMES)
        fb = parse_fallback_lib_web_requests(
            '```json\n{"tool_name": "play_youtube_video", "params": {"query": "Linux 6.12 inceleme"}}\n```'
        )
        self.assertEqual(len(fb), 1)
        self.assertEqual(fb[0]["tool_name"], "play_youtube_video")

        def _fake_ws(q, max_results=8, category="web", **kwargs):
            if category == "videos":
                return {
                    "ok": True,
                    "results": [
                        {
                            "title": "Linux 6.12 Video",
                            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                            "thumbnail_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                            "engine": "youtube-google",
                        }
                    ],
                }
            return {
                "ok": True,
                "results": [
                    {"title": "Linux 6.12 Article", "url": "https://example.org/linux612", "snippet": "Kernel news"}
                ],
            }

        with patch("core.web_tools.web_search", side_effect=_fake_ws), \
             patch("core.web_tools.fetch_webpage", return_value={"ok": True, "url": "https://example.org/linux612", "title": "Linux 6.12 Article", "content": "Detailed Linux 6.12 overview."}), \
             patch("core.youtube_player.search_youtube_with_ytdlp", return_value=[]):
            dr = web_deep_research("Linux 6.12", max_sources=2, include_videos=True)

        self.assertTrue(dr["ok"])
        self.assertEqual(len(dr["sources"]), 1)
        self.assertEqual(len(dr.get("videos") or []), 1)
        self.assertIn("youtube.com", dr["videos"][0]["url"])


class TestYouTubeInlineUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_web_gallery_video_card_emits_play_inline_signal(self):
        from ui.widgets.web_result_cards import InlineWebGalleryCard

        results = [
            {
                "title": "Python Async Tutorial",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "thumbnail_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                "snippet": "12:30 • Code Channel",
                "engine": "youtube",
            }
        ]
        card = InlineWebGalleryCard("videos", "python async", results, fetch_thumbs=False)
        played = []
        card.play_video_requested.connect(lambda u, t, th: played.append((u, t, th)))
        play_btns = [b for b in card.findChildren(QPushButton) if b.property("class") == "primary-btn"]
        self.assertEqual(len(play_btns), 1)
        play_btns[0].click()
        self.assertEqual(len(played), 1)
        self.assertIn("dQw4w9WgXcQ", played[0][0])

    def test_inline_youtube_video_card_states_and_signals(self):
        from ui.widgets.chat.youtube_card import InlineYouTubeVideoCard

        card = InlineYouTubeVideoCard(
            url="https://youtu.be/dQw4w9WgXcQ",
            title="Test Video",
            auto_resolve=False,
            autoplay=False,
        )
        self.assertEqual(card.url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        # 1) yt-dlp eksik durumu kurulum butonunu göstermeli
        card._on_resolved({"ok": False, "missing_ytdlp": True, "error": "yt-dlp missing"})
        self.assertFalse(card.install_ytdlp_btn.isHidden())

        # 2) Başarılı akış + altyazı çözümlemesi
        with tempfile.TemporaryDirectory() as td:
            sub = Path(td) / "test.tr.srt"
            sub.write_text("1\n00:00:01,000 --> 00:00:04,000\nSelam!\n", encoding="utf-8")
            card._on_resolved({
                "ok": True,
                "title": "Gerçek Başlık",
                "channel": "Demo Kanal",
                "height": 720,
                "stream_url": "https://example.com/stream.mp4",
                "subtitle_path": str(sub),
                "subtitle_lang": "tr",
            })
            self.assertIn("Gerçek Başlık", card.title_lbl.text())
            self.assertEqual(card.sub_badge.text(), "CC: TR")
            self.assertEqual(len(card._cues), 1)

        # 3) Özetle sinyali
        got_sum = []
        card.summarize_requested.connect(lambda u, t: got_sum.append((u, t)))
        card.summarize_btn.click()
        self.assertEqual(len(got_sum), 1)
        card.stop_media()

    def test_sidebar_fixed_width_and_tool_activity_no_jitter(self):
        from ui.sidebar import Sidebar
        from ui.widgets.chat.tool_activity_card import InlineToolActivityCard

        sb = Sidebar(llm_engine=None)
        self.assertEqual(sb.minimumWidth(), sb.maximumWidth())
        sb.set_compact(True, emit_signal=False)
        self.assertEqual(sb.minimumWidth(), 64)
        self.assertEqual(sb.maximumWidth(), 64)
        sb.set_compact(False, emit_signal=False)
        self.assertEqual(sb.minimumWidth(), sb.maximumWidth())

        act = InlineToolActivityCard([("tc1", "web_deep_research", {"topic": "very long query " * 10}, True)])
        w_before = act.elapsed_lbl.width()
        act._tick_running()
        self.assertEqual(act.elapsed_lbl.minimumWidth(), act.elapsed_lbl.maximumWidth())
        self.assertEqual(act.elapsed_lbl.width(), w_before)
        act.mark_done([{"name": "web_deep_research", "content": '{"ok": true, "count": 4}'}])


if __name__ == "__main__":
    unittest.main()
