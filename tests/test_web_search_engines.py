"""
Çok-Motorlu İnternet Arama, Google News Gerçek Kaynak Çözücü, Temiz Makale Okuyucu,
Dikey Uzman Aramaları (Forum / Görsel / Video / Kitap / Açık Torrent) ve Photo<->Video Çapraz Havuz Testleri.
"""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.web_search_engines import (
    decode_google_news_base64_url,
    extract_clean_article,
    multi_engine_web_search,
    parse_rss_feed_xml,
    search_books,
    search_forums,
    search_images,
    search_open_torrents,
    search_searxng,
    search_videos,
)
from core.web_tools import fetch_rss_news, fetch_webpage, web_search


class TestMultiEngineWebSearchAndNews(unittest.TestCase):
    def test_google_news_base64_decode_and_rss_source_extraction(self):
        real_url = "https://www.webtekno.com/linux-yapay-zeka-haberi-h123456.html"
        raw_proto = b"\x08\x13\x22" + bytes([len(real_url)]) + real_url.encode("ascii") + b"\xd2\x01\x00"
        tok = base64.urlsafe_b64encode(raw_proto).decode("ascii").rstrip("=")
        gn_url = f"https://news.google.com/rss/articles/{tok}?oc=5"

        self.assertEqual(decode_google_news_base64_url(gn_url), real_url)

        rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Google News</title>
          <item>
            <title>Linux Yapay Zeka Haberi - Webtekno</title>
            <link>{gn_url}</link>
            <pubDate>Sun, 13 Dec 2026 00:10:00 GMT</pubDate>
            <source url="https://www.webtekno.com">Webtekno</source>
            <description><![CDATA[<a href="{gn_url}">Haber özeti</a>]]></description>
          </item>
        </channel></rss>""".encode("utf-8")

        items = parse_rss_feed_xml(rss_xml, limit=5)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], real_url)
        self.assertEqual(items[0]["source"], "Webtekno")
        self.assertEqual(items[0]["source_url"], "https://www.webtekno.com")

    def test_fetch_webpage_resolves_encrypted_google_news_and_reads_jsonld_article(self):
        encrypted_gn = "https://news.google.com/rss/articles/AU_yqL_encrypted_opaque_token_xyz"
        real_pub_url = "https://www.technopat.net/2026/12/yeni-vulkan-surucusu/"
        article_body = (
            "AMD RADV Vulkan sürücüsü için yeni performans güncellemesi yayınlandı. "
            "Yeni sürüm özellikle yerel yapay zeka çıkarım iş yüklerinde ve video sentez motorlarında "
            "yüzde 25'e varan bellek verimliliği ve daha kararlı FP16 hesaplama performansı sunuyor."
        )
        article_html = f"""<html><head>
            <title>Yeni Vulkan Sürücüsü Yayınlandı - Technopat</title>
            <script type="application/ld+json">{json.dumps({"@type": "NewsArticle", "headline": "Yeni Vulkan Sürücüsü", "articleBody": article_body})}</script>
        </head><body><nav>Menü</nav><article><p>Kısa özet</p></article></body></html>"""

        fake_resp = MagicMock(status_code=200, text=article_html, url=real_pub_url)
        fake_resp.raise_for_status = MagicMock()

        with patch("core.web_search_engines.resolve_google_news_url", return_value=real_pub_url) as mock_res, \
             patch("core.web_tools.requests.get", return_value=fake_resp):
            pg = fetch_webpage(
                encrypted_gn,
                title_hint="Yeni Vulkan Sürücüsü Yayınlandı - Technopat",
                source_domain="https://www.technopat.net",
            )
        mock_res.assert_called_once()
        self.assertTrue(pg["ok"])
        self.assertTrue(pg["resolved_from_google_news"])
        self.assertEqual(pg["url"], real_pub_url)
        self.assertIn("RADV Vulkan", pg["content"])
        self.assertNotIn("Menü", pg["content"])

    def test_extract_clean_article_prefers_article_block_over_nav(self):
        raw_html = (
            "<html><head><title>Örnek Makale</title></head><body>"
            "<header>Üst Menü Çerez Politikası</header>"
            "<article><h1>Başlık</h1><p>" + ("Temiz makale paragrafı. " * 25) + "</p></article>"
            "<footer>Alt Bilgi Telif</footer></body></html>"
        )
        title, content = extract_clean_article(raw_html, "https://example.org/post")
        self.assertEqual(title, "Örnek Makale")
        self.assertIn("Temiz makale paragrafı", content)
        self.assertNotIn("Üst Menü", content)
        self.assertNotIn("Alt Bilgi", content)

    def test_multi_engine_search_merges_google_brave_ddg_and_searxng_deduped(self):
        google_html = (
            '<html><body>'
            '<a href="/url?q=https://example.org/google-hit&amp;sa=U"><h3>Google Sonucu</h3></a>'
            '<div>Google arama ozeti burada yer aliyor.</div>'
            '<a href="/url?q=https://example.org/shared&amp;sa=U"><h3>Ortak Sonuc</h3></a>'
            '<div>Duplicate consensus test ozeti.</div>'
            '</body></html>'
        )
        brave_html = (
            '<div data-type="web">'
            '<a href="https://example.org/brave-hit"><span class="title">Brave Sonucu</span></a>'
            '<div class="snippet-description">Brave arama ozeti cok detayli.</div>'
            '</div>'
        )
        ddg_html = (
            '<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fshared">Ortak Sonuc</a>'
            '<a class="result__snippet">DDG ozeti</a>'
        )
        sx_json = {
            "results": [
                {"title": "SearXNG Sonucu", "url": "https://example.org/searx-hit", "content": "SearXNG metni", "engine": "duckduckgo"}
            ]
        }

        def _fake_get(url, **kw):
            m = MagicMock(status_code=200, url=url)
            if "google.com/search" in url:
                m.text = google_html
            elif "search.brave.com/search" in url:
                m.text = brave_html
            elif "/search" in url:
                m.json.return_value = sx_json
            else:
                m.status_code = 404
                m.text = ""
            return m

        with patch("core.web_search_engines.requests.post", return_value=MagicMock(status_code=200, text=ddg_html)), \
             patch("core.web_search_engines.requests.get", side_effect=_fake_get), \
             patch("core.web_search_engines.get_configured_searxng_urls", return_value=["https://searx.local"]):
            res = multi_engine_web_search("linux vulkan", max_results=6, engine="auto")
            sx_only = search_searxng("linux vulkan", custom_instances=["https://searx.local"])

        self.assertTrue(res["ok"])
        urls = [r["url"] for r in res["results"]]
        self.assertIn("https://example.org/shared", urls)
        self.assertIn("https://example.org/google-hit", urls)
        self.assertIn("https://example.org/brave-hit", urls)
        # Birden fazla motorda çıkan ortak sonuç tekilleştirilip ilk sıraya çıkmalı
        self.assertEqual(urls.count("https://example.org/shared"), 1)
        self.assertEqual(urls[0], "https://example.org/shared")
        self.assertEqual(len(sx_only), 1)
        self.assertEqual(sx_only[0]["url"], "https://example.org/searx-hit")

    def test_vertical_searches_forums_images_videos_books_and_torrents(self):
        def _fake_get(url, **kw):
            m = MagicMock(status_code=200)
            if "reddit.com/search.json" in url:
                m.json.return_value = {"data": {"children": [{"data": {"subreddit": "linux", "title": "Vulkan fix", "permalink": "/r/linux/comments/1/vulkan", "selftext": "Works great", "score": 99, "num_comments": 12}}]}}
            elif "hn.algolia.com" in url:
                m.json.return_value = {"hits": [{"title": "llama.cpp release", "objectID": "42", "url": "https://github.com/ggml-org/llama.cpp", "points": 420, "num_comments": 88}]}
            elif "api.stackexchange.com" in url:
                m.json.return_value = {"items": [{"title": "How to fix RADV", "link": "https://stackoverflow.com/q/1", "answer_count": 3, "is_answered": True, "score": 15}]}
            elif "api.openverse.org" in url:
                m.json.return_value = {"results": [{"title": "Tux Penguin", "url": "https://img.example.org/tux.png", "thumbnail": "https://img.example.org/tux_s.png", "foreign_landing_url": "https://example.org/tux", "width": 1024, "height": 768}]}
            elif "commons.wikimedia.org" in url:
                m.json.return_value = {"query": {"pages": {"1": {"title": "File:Linux.png", "imageinfo": [{"url": "https://upload.wikimedia.org/linux.png", "thumburl": "https://upload.wikimedia.org/t.png", "descriptionurl": "https://commons.wikimedia.org/wiki/File:Linux.png", "mime": "image/png", "width": 800, "height": 600}]}}}}
            elif "openlibrary.org" in url:
                m.json.return_value = {"docs": [{"key": "/works/OL1W", "title": "The Linux Programming Interface", "author_name": ["Michael Kerrisk"], "first_publish_year": 2010}]}
            elif "gutendex.com" in url:
                m.json.return_value = {"results": [{"id": 1342, "title": "Pride and Prejudice", "authors": [{"name": "Jane Austen"}], "download_count": 50000, "formats": {"application/epub+zip": "https://gutenberg.org/1342.epub"}}]}
            elif "archive.org/advancedsearch.php" in url:
                m.json.return_value = {"response": {"docs": [{"identifier": "ubuntu-linux-guide", "title": "Ubuntu Linux Guide", "mediatype": "texts", "item_size": 52428800, "downloads": 1200, "year": "2024"}]}}
            elif "academictorrents.com" in url:
                m.json.return_value = [{"name": "OpenML Dataset", "infohash": "a" * 40, "size": "2.4 GB", "seeders": 42}]
            elif "export.arxiv.org" in url:
                m.content = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://arxiv.org/abs/2601.00001</id><title>Fast Local LLM</title><summary>Efficient inference.</summary><published>2026-01-01</published></entry></feed>'
            elif "google.com/search" in url:
                m.url = url
                m.text = (
                    '<html><body>'
                    '<a href="/url?q=https://www.youtube.com/watch?v=dQw4w9WgXcQ&amp;sa=U"><h3>Linux Tutorial</h3></a>'
                    '<div>Full video guide on Linux</div>'
                    '<a href="/url?q=https://turkcealtyazi.org/sub/123/matrix.html&amp;sa=U"><h3>Matrix Türkçe Altyazı</h3></a>'
                    '<div>Matrix 1999 TR SRT altyazi</div>'
                    '</body></html>'
                )
            else:
                m.status_code = 404
            return m

        with patch("core.web_search_engines.requests.get", side_effect=_fake_get), \
             patch("core.web_search_engines.requests.post", return_value=MagicMock(status_code=500, text="")), \
             patch("core.web_search_engines.get_configured_searxng_urls", return_value=[]):
            r_forums = web_search("vulkan linux", category="forums", max_results=6)
            r_images = web_search("tux penguin", category="images", max_results=6)
            r_videos = web_search("linux tutorial", category="videos", max_results=6)
            r_books = web_search("linux programming", category="books", max_results=6)
            r_torrents = web_search("ubuntu dataset", category="torrents", max_results=6)
            r_subs = web_search("Matrix 1999", category="subtitles", max_results=6, enrich_top=0)

        self.assertTrue(r_forums["ok"] and r_forums["count"] >= 3)
        self.assertTrue(any(it["engine"] == "reddit" for it in r_forums["results"]))
        self.assertTrue(any(it["engine"] == "hackernews" for it in r_forums["results"]))
        self.assertTrue(any(it["engine"] == "stackoverflow" for it in r_forums["results"]))

        self.assertTrue(r_images["ok"] and r_images["count"] >= 2)
        self.assertTrue(any(it["engine"] == "openverse" for it in r_images["results"]))

        self.assertTrue(r_videos["ok"] and r_videos["count"] >= 1)
        self.assertEqual(r_videos["results"][0].get("video_id"), "dQw4w9WgXcQ")

        self.assertTrue(r_books["ok"] and r_books["count"] >= 3)
        self.assertTrue(any(it["engine"] == "openlibrary" for it in r_books["results"]))
        self.assertTrue(any(it["engine"] == "gutenberg" for it in r_books["results"]))

        self.assertTrue(r_torrents["ok"] and r_torrents["count"] >= 2)
        self.assertTrue(any(str(it.get("torrent_url") or "").endswith("_archive.torrent") for it in r_torrents["results"]))
        self.assertTrue(any(str(it.get("magnet") or "").startswith("magnet:?xt=urn:btih:") for it in r_torrents["results"]))

        self.assertTrue(r_subs["ok"] and r_subs["count"] >= 1)
        self.assertTrue(any("turkcealtyazi.org" in it["url"] for it in r_subs["results"]))

    def test_photo_video_cross_category_shared_pool_in_drawer(self):
        from PyQt6.QtWidgets import QApplication
        import core.config_manager as cm_mod
        from core.config_manager import ConfigManager
        from core.media_bundle_analyzer import analyze_media_bundle
        from ui.widgets.photo.model_drawer import PhotoModelDrawerPanel
        from tests.test_component_pool import _write_fake_gguf, _write_fake_safetensors

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Photo klasöründe sadece ana Qwen-Image 2.1 DiT var (Encoder yok!)
            p_dir = root / "Photo" / "Qwen-Image-2.1-GGUF"
            p_dit = p_dir / "qwen-image-2.1-Q6_K.safetensors"
            _write_fake_safetensors(p_dit, {"img_in.weight": ("BF16", [3072, 64]), "txt_in.weight": ("BF16", [3072, 4096])})
            b_photo = analyze_media_bundle(str(p_dir), [(p_dit, p_dit.stat().st_size)], "photo", model_folder=p_dir.name)

            # Video klasöründe ortak Qwen3-VL-8B Encoder var!
            v_dir = root / "Video" / "Shared-Qwen-Encoders"
            v_enc = v_dir / "Qwen3-VL-8B-Instruct-Q4_K_M.gguf"
            _write_fake_gguf(v_enc, {"general.architecture": "qwen3vl", "qwen3vl.embedding_length": 4096})
            b_video = analyze_media_bundle(str(v_dir), [(v_enc, v_enc.stat().st_size)], "video", model_folder=v_dir.name)

            prev = ConfigManager._instance
            ConfigManager._instance = None
            try:
                with patch.dict(os.environ, {"HOME": td}), patch.object(
                    cm_mod, "DEFAULT_CONFIG_PATH", str(root / ".config" / "config.json")
                ):
                    drawer = PhotoModelDrawerPanel()
                    drawer.set_bundles([b_photo], extra_pool_bundles=[b_video])
                    # Video paketi Görsel model listesine KARIŞMAZ, ama ortak encoder havuzda otomatik seçilir!
                    self.assertEqual(drawer.bundle_combo.count(), 1)
                    self.assertEqual(drawer.llm_enc_combo.currentData(), str(v_enc))
                    self.assertTrue(drawer.llm_enc_combo.currentText().startswith("🌐"))
                    drawer.deleteLater()
                    app.processEvents()
            finally:
                ConfigManager._instance = prev

    def test_web_session_cache_and_wayback_fallback(self):
        from core.web_search_engines import clear_web_cache
        clear_web_cache()
        url_ok = "https://example.org/cached-article"
        html_ok = "<html><head><title>Önbellek Test</title></head><body><article><p>" + ("Temiz içerik satırı. " * 20) + "</p></article></body></html>"
        fake_r = MagicMock(status_code=200, text=html_ok, url=url_ok)
        fake_r.raise_for_status = MagicMock()

        with patch("core.web_tools.requests.get", return_value=fake_r) as m_get, \
             patch("core.web_search_engines.polite_domain_wait"):
            r1 = fetch_webpage(url_ok)
            r2 = fetch_webpage(url_ok)
        self.assertTrue(r1["ok"] and not r1.get("from_cache"))
        self.assertTrue(r2["ok"] and r2.get("from_cache"))
        self.assertEqual(m_get.call_count, 1)

        # HTTP 403 alan bir sayfa için Wayback Machine açık arşiv yedeği devreye girmeli!
        url_403 = "https://example.org/rate-limited-news"
        snap_url = "https://web.archive.org/web/20261212/https://example.org/rate-limited-news"
        snap_html = "<html><head><title>Arşiv Haber</title></head><body><article><p>" + ("Internet Archive yedek metni. " * 20) + "</p></article></body></html>"

        def _fake_get_wb(u, **kw):
            if u == url_403:
                resp = MagicMock(status_code=403)
                resp.raise_for_status.side_effect = RuntimeError("403 Forbidden")
                return resp
            if u == snap_url:
                resp = MagicMock(status_code=200, text=snap_html, url=snap_url)
                resp.raise_for_status = MagicMock()
                return resp
            raise RuntimeError("unexpected")

        with patch("core.web_tools.requests.get", side_effect=_fake_get_wb), \
             patch("core.web_search_engines.fetch_wayback_snapshot_url", return_value=snap_url), \
             patch("core.web_search_engines.polite_domain_wait"):
            r_wb = fetch_webpage(url_403)
        self.assertTrue(r_wb["ok"])
        self.assertTrue(r_wb.get("via_wayback"))
        self.assertEqual(r_wb.get("archive_url"), snap_url)
        self.assertIn("Internet Archive yedek metni", r_wb["content"])
        clear_web_cache()

    def test_chat_typography_scaling_and_inline_web_gallery_card(self):
        from PyQt6.QtWidgets import QApplication
        from ui.styles import get_stylesheet
        from ui.widgets.web_result_cards import InlineWebGalleryCard

        qss = get_stylesheet(theme="dark", font_sizes={"chat": 20}, chat_font_family="JetBrains Mono")
        self.assertIn('QLabel[role="user-chat-body"]', qss)
        self.assertIn("font-size: 20px;", qss)
        self.assertIn("font-size: 18px;", qss)  # code-card proportional scaling (20 - 2)
        self.assertIn("font-size: 23px;", qss)  # math-body proportional scaling (20 + 3)
        self.assertIn('font-family: "JetBrains Mono"', qss)

        app = QApplication.instance() or QApplication([])
        vid_card = InlineWebGalleryCard(
            category="videos",
            query="linux vulkan",
            results=[{
                "title": "Linux Vulkan Guide",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "engine": "youtube-bing",
            }],
            fetch_thumbs=False,
        )
        emitted = []
        vid_card.summarize_video_requested.connect(lambda u, t: emitted.append((u, t)))
        vid_card.summarize_video_requested.emit("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Linux Vulkan Guide")
        self.assertEqual(len(emitted), 1)
        vid_card.deleteLater()

        tor_card = InlineWebGalleryCard(
            category="torrents",
            query="ubuntu",
            results=[{
                "title": "[AcademicTorrents] Open Dataset",
                "url": "https://academictorrents.com/details/abc",
                "torrent_url": "https://academictorrents.com/download/abc.torrent",
                "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
                "size": "1.2 GB",
                "seeders": 25,
                "engine": "academictorrents",
            }],
            fetch_thumbs=False,
        )
        tor_card.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
