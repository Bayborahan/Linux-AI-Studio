"""
Linux AI Studio — Kütüphane İndeksleyici, Dosya Ayrıştırıcıları, 3 Kademeli Altyazı Motoru,
Canlı Web Araçları, Kalıcı Mini Müzik Çalar ve Sohbet İçi Medya/Font Kartları Birim Testleri.
"""
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from PIL import Image

from core.library.parsers import (
    clean_media_title,
    extract_ebook_text,
    extract_office_text,
    find_external_subtitles,
    inspect_project_dir,
    parse_series_episode,
    parse_torrent_file,
)
from core.library.indexer import LibraryManager, detect_mount_filesystem
from core.library.subtitles import (
    lookup_cue_at,
    parse_srt_cues,
    prepare_subtitle_for_video,
    translate_srt_file,
    write_srt_cues,
)
from core.web_tools import (
    _is_safe_public_url,
    fetch_webpage,
    parse_fallback_lib_web_requests,
    web_search,
)


def _bencode(obj) -> bytes:
    if isinstance(obj, int):
        return f"i{obj}e".encode("ascii")
    if isinstance(obj, bytes):
        return f"{len(obj)}:".encode("ascii") + obj
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        return f"{len(b)}:".encode("ascii") + b
    if isinstance(obj, list):
        return b"l" + b"".join(_bencode(x) for x in obj) + b"e"
    if isinstance(obj, dict):
        items = sorted(obj.items(), key=lambda kv: kv[0].encode("utf-8") if isinstance(kv[0], str) else kv[0])
        return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in items) + b"e"
    raise TypeError(type(obj))


class _MemConfig:
    def __init__(self):
        self._data = {}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value


class TestLibraryParsersAndIndexer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _make_epub(self, path: Path):
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "OEBPS/content.opf",
                """<?xml version="1.0"?>
                <package xmlns:dc="http://purl.org/dc/elements/1.1/">
                  <metadata>
                    <dc:title>Çalıkuşu</dc:title>
                    <dc:creator>Reşat Nuri Güntekin</dc:creator>
                  </metadata>
                </package>""",
            )
            zf.writestr(
                "OEBPS/ch1.xhtml",
                "<html><body><h1>Bölüm 1</h1><p>Feride küçük yaşta annesini kaybetti ve yatılı okula gitti.</p></body></html>",
            )

    def _make_docx(self, path: Path):
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "word/document.xml",
                """<?xml version="1.0"?>
                <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                  <w:body>
                    <w:p><w:r><w:t>2026 Q3 Finans Raporu: Gelir yüzde 42 arttı.</w:t></w:r></w:p>
                  </w:body>
                </w:document>""",
            )

    def _make_xlsx(self, path: Path):
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                """<?xml version="1.0"?>
                <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                  <si><t>Ürün</t></si>
                  <si><t>Adet</t></si>
                  <si><t>GPU Sunucu</t></si>
                </sst>""",
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                """<?xml version="1.0"?>
                <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
                  <sheetData>
                    <row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>
                    <row><c t="s"><v>2</v></c><c><v>12</v></c></row>
                  </sheetData>
                </worksheet>""",
            )

    def _make_torrent(self, path: Path):
        meta = {
            "announce": "https://tracker.ubuntu.example/announce",
            "comment": "Ubuntu LTS Official ISO",
            "info": {
                "name": "ubuntu-24.04-desktop",
                "piece length": 262144,
                "pieces": b"\x00" * 20,
                "files": [
                    {"length": 4_500_000_000, "path": ["ubuntu-24.04.iso"]},
                    {"length": 1024, "path": ["SHA256SUMS"]},
                ],
            },
        }
        path.write_bytes(_bencode(meta))

    def test_parsers_epub_docx_xlsx_torrent_series_and_project(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # EPUB
            ep = root / "calikusu.epub"
            self._make_epub(ep)
            ep_res = extract_ebook_text(str(ep))
            self.assertEqual(ep_res["title"], "Çalıkuşu")
            self.assertEqual(ep_res["author"], "Reşat Nuri Güntekin")
            self.assertIn("Feride", ep_res["text"])

            # DOCX
            dx = root / "rapor.docx"
            self._make_docx(dx)
            dx_res = extract_office_text(str(dx))
            self.assertIn("Finans Raporu", dx_res["text"])

            # XLSX
            xl = root / "stok.xlsx"
            self._make_xlsx(xl)
            xl_res = extract_office_text(str(xl))
            self.assertIn("GPU Sunucu", xl_res["text"])
            self.assertIn("12", xl_res["text"])

            # Torrent
            tor = root / "ubuntu.torrent"
            self._make_torrent(tor)
            tor_res = parse_torrent_file(str(tor))
            self.assertEqual(tor_res["name"], "ubuntu-24.04-desktop")
            self.assertEqual(tor_res["file_count"], 2)
            self.assertEqual(tor_res["total_bytes"], 4_500_001_024)
            self.assertEqual(len(tor_res["infohash"]), 40)

            # Series episode parser
            sp = parse_series_episode("Severance.S02E05.1080p.WEB-DL.mkv")
            self.assertEqual(sp["series_name"], "Severance")
            self.assertEqual(sp["season"], 2)
            self.assertEqual(sp["episode"], 5)
            sp2 = parse_series_episode("Dark 1x03 Past and Present.mp4")
            self.assertEqual((sp2["season"], sp2["episode"]), (1, 3))
            title_clean, yr = clean_media_title("Dune.Part.Two.2024.2160p.BluRay.x265.mkv")
            self.assertIn("Dune Part Two", title_clean)
            self.assertEqual(yr, "2024")

            # Project dir
            proj = root / "my_rust_app"
            proj.mkdir()
            (proj / "Cargo.toml").write_text("[package]\nname = 'my_rust_app'\n", encoding="utf-8")
            (proj / "README.md").write_text("# My Rust App\nHızlı CLI aracı.", encoding="utf-8")
            pr = inspect_project_dir(str(proj))
            self.assertIn("Rust", pr["languages"])
            self.assertIn("Hızlı CLI aracı", pr["readme_excerpt"])

    def test_library_manager_fts5_search_duplicates_and_watch_progress(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _MemConfig()
            mgr = LibraryManager(db_path=root / "lib.db", config=cfg)

            books_dir = root / "Books"
            series_dir = root / "Series"
            imgs_dir = root / "Images"
            books_dir.mkdir()
            series_dir.mkdir()
            imgs_dir.mkdir()

            self._make_epub(books_dir / "calikusu.epub")
            (books_dir / "notlar.md").write_text("# Kuantum Fizigi\nSchrodinger denklemi ozeti.", encoding="utf-8")

            # İki birebir aynı görsel (> 4 KB, çift dosya tespiti için)
            img_a = imgs_dir / "manzara.bmp"
            img_b = imgs_dir / "manzara_kopya.bmp"
            Image.new("RGB", (128, 128), (40, 120, 200)).save(img_a)
            img_b.write_bytes(img_a.read_bytes())

            # Dizi bölümleri
            ep1 = series_dir / "Fallout.S01E01.mkv"
            ep2 = series_dir / "Fallout.S01E02.mkv"
            ep1.write_bytes(b"fake-video-ep1")
            ep2.write_bytes(b"fake-video-ep2")

            self.assertTrue(mgr.add_folder("ebooks", str(books_dir)))
            self.assertTrue(mgr.add_folder("series", str(series_dir)))
            self.assertTrue(mgr.add_folder("images", str(imgs_dir)))

            s1 = mgr.index_all()
            self.assertEqual(s1["ebooks"]["added"], 2)
            self.assertEqual(s1["series"]["added"], 2)
            self.assertEqual(s1["images"]["added"], 2)

            # Artımlı ikinci tarama değişmeyen dosyaları atlamalı
            s2 = mgr.index_category("ebooks")
            self.assertEqual(s2["added"], 0)
            self.assertEqual(s2["updated"], 0)
            self.assertEqual(s2["total"], 2)

            # Türkçe karakter duyarsız FTS5 arama ("calikusu" -> "Çalıkuşu")
            hits = mgr.search("calikusu", category="ebooks")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["title"], "Çalıkuşu")

            # İçerik okuma
            read_res = mgr.read_item_content(str(books_dir / "calikusu.epub"))
            self.assertTrue(read_res["ok"])
            self.assertIn("Feride", read_res["content"])

            # Çift dosya tespiti (SHA256)
            dups = mgr.find_duplicates(category="images")
            self.assertEqual(len(dups), 1)
            self.assertEqual(len(dups[0]["files"]), 2)

            # Dizi izleme ilerlemesi -> S01E01 tamamlanınca sıradaki bölüm S01E02 olmalı
            mgr.save_watch_progress(str(ep1), "series", position_sec=2800.0, duration_sec=3000.0)
            nxt = mgr.get_next_episode("Fallout")
            self.assertIsNotNone(nxt)
            self.assertEqual(nxt["episode"], 2)

            # Dosya sistemi tespiti boş dönmemeli
            self.assertTrue(len(detect_mount_filesystem(str(root))) >= 2)

            # Klasör istatistikleri ve güvenilir klasör kaldırma (trailing slash dahil)
            fstats = mgr.get_folder_stats("ebooks")
            self.assertEqual(fstats[str(books_dir)]["count"], 2)
            self.assertTrue(mgr.remove_folder("ebooks", str(books_dir) + "/"))
            self.assertEqual(mgr.get_folders()["ebooks"], [])
            self.assertEqual(mgr.get_counts()["ebooks"], 0)

    def test_index_pause_resume_and_cancel_and_clean_library_view(self):
        from ui.views.library_view import LibraryView

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            music_dir = root / "Music"
            music_dir.mkdir()
            for i in range(6):
                (music_dir / f"track_{i:02d}.mp3").write_bytes(b"ID3-fake-mp3-data-" + str(i).encode())

            mgr = LibraryManager(db_path=root / "p_lib.db", config=_MemConfig())
            self.assertTrue(mgr.add_folder("music", str(music_dir)))

            # Durdurma (cancel) testi: ilk dosyadan sonra durdurunca kısmi ilerleme kaydedilmeli
            seen_calls = [0]
            def _cancel_after_one():
                return seen_calls[0] >= 1
            def _prog(_cat, cnt, _p):
                seen_calls[0] = cnt
            r_stop = mgr.index_category("music", progress_cb=_prog, cancel_check=_cancel_after_one)
            self.assertTrue(r_stop["cancelled"])
            self.assertEqual(r_stop["total"], 1)

            # Ardından kaldığı yerden devam edince tüm 6 parça indekslenmeli
            r_full = mgr.index_category("music")
            self.assertFalse(r_full["cancelled"])
            self.assertEqual(r_full["total"], 6)

            # LibraryView varsayılan olarak 6 şarkıyı aşağıya dökmemeli (sadece 1 temiz özet kartı)
            view = LibraryView(library_manager=mgr)
            view._select_category("music")
            self.assertEqual(view.items_layout.count(), 1)
            self.assertTrue(hasattr(view, "pause_resume_btn"))
            self.assertTrue(hasattr(view, "stop_scan_btn"))

            # Yalnızca arama kutusuna yazılınca eşleşen sonuçları göstermeli
            view.search_edit.setText("track_03")
            self.assertGreaterEqual(view.items_layout.count(), 2)  # başlık + 1 eşleşen kart

            # Klasörü kaldırınca hem klasör hem indekslenmiş şarkılar temizlenmeli
            view._remove_folder(str(music_dir))
            self.assertEqual(mgr.get_folders()["music"], [])
            self.assertEqual(mgr.get_counts()["music"], 0)


class TestSubtitleEngine(unittest.TestCase):
    def test_srt_parse_lookup_and_3tier_translate(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Interstellar.2014.mkv"
            video.write_bytes(b"fake-mkv")
            en_srt = root / "Interstellar.2014.en.srt"
            en_srt.write_text(
                "1\n00:00:01,000 --> 00:00:04,500\nDo not go gentle into that good night.\n\n"
                "2\n00:00:06,000 --> 00:00:09,250\nMankind was born on Earth.\n",
                encoding="utf-8",
            )

            cues = parse_srt_cues(str(en_srt))
            self.assertEqual(len(cues), 2)
            self.assertIn("gentle", lookup_cue_at(cues, 2500))
            self.assertEqual(lookup_cue_at(cues, 5200), "")
            self.assertIn("Earth", lookup_cue_at(cues, 7000))

            # Harici altyazı keşfi
            subs = find_external_subtitles(str(video))
            self.assertEqual(len(subs), 1)
            self.assertEqual(subs[0]["lang"], "en")

            # Kademe 3: İngilizce altyazıdan Türkçeye zaman damgalarını koruyarak çeviri (mock)
            with patch(
                "core.library.subtitles._translate_batch_google",
                side_effect=lambda texts, target_lang="tr": ["ÇEVİRİ: " + t for t in texts],
            ):
                res = prepare_subtitle_for_video(str(video), target_lang="tr")

            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "translated_external")
            tr_path = Path(res["subtitle_path"])
            self.assertTrue(tr_path.is_file())
            self.assertTrue(tr_path.name.endswith(".tr.srt"))

            tr_cues = parse_srt_cues(str(tr_path))
            self.assertEqual(len(tr_cues), 2)
            self.assertEqual(tr_cues[0][0], 1000)
            self.assertEqual(tr_cues[0][1], 4500)
            self.assertIn("ÇEVİRİ:", tr_cues[0][2])

            # Kademe 1: Artık yerel TR altyazı var — tekrar çağırınca direkt onu döndürmeli
            res2 = prepare_subtitle_for_video(str(video), target_lang="tr")
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["status"], "found_local")
            self.assertEqual(res2["subtitle_path"], str(tr_path))

    def test_nested_movie_search_fake_tr_detection_and_zip_subtitle_install(self):
        from core.web_tools import web_download_file

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            movies_root = root / "Filmler"
            nested_dir = movies_root / "Yüzüklerin Efendisi Serisi" / "Yüzüklerin Efendisi 1 (2001)"
            nested_dir.mkdir(parents=True)
            video = nested_dir / "cd1_remux.mkv"
            video.write_bytes(b"fake-video-content")
            # Tek video klasöründe adı farklı İngilizce altyazı
            en_srt = nested_dir / "English.srt"
            en_blocks = [
                f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\nYou know that this is not what they have done with the ring.\n"
                for i in range(1, 10)
            ]
            en_srt.write_text("\n".join(en_blocks), encoding="utf-8")

            # 1) Alt klasördeki film tek seferde Türkçe/aksansız/gürültü kelimeli sorguyla bulunmalı
            cfg = _MemConfig()
            mgr = LibraryManager(db_path=root / "m_lib.db", config=cfg)
            self.assertTrue(mgr.add_folder("movies", str(movies_root)))
            mgr.index_category("movies")

            hits1 = mgr.search("yuzuklerin efendisi filmi", category="movies")
            self.assertEqual(len(hits1), 1)
            self.assertEqual(hits1[0]["path"], str(video))

            # Tek video klasöründe adı 'English.srt' olsa bile harici altyazı bulunmalı
            subs = find_external_subtitles(str(video))
            self.assertTrue(any(s["filename"] == "English.srt" and s["lang"] == "en" for s in subs))

            # 2) Çeviri başarısızsa ASLA sahte İngilizce .tr.srt oluşturmamalı!
            with patch("core.library.subtitles._translate_batch_google", return_value=None), \
                 patch("core.library.subtitles._discover_local_llm_endpoint", return_value=("", {})), \
                 patch("core.library.subtitles._translate_single_mymemory", return_value=None):
                res_fail = prepare_subtitle_for_video(str(video), target_lang="tr")
            self.assertFalse(res_fail["ok"])
            fake_tr = nested_dir / "cd1_remux.tr.srt"
            self.assertFalse(fake_tr.exists())

            # 3) Önceden bozuk/İngilizce içerikli '.tr.srt' varsa algılayıp yerel LLM yedeğiyle gerçek Türkçeye çevirmeli
            fake_tr.write_text("\n".join(en_blocks), encoding="utf-8")
            with patch("core.library.subtitles._translate_batch_google", return_value=None), \
                 patch("core.library.subtitles._discover_local_llm_endpoint", return_value=("http://127.0.0.1:18080/v1/chat/completions", {})), \
                 patch("core.library.subtitles._translate_batch_local_llm", side_effect=lambda lines, target_lang="tr", **kw: [f"Yüzükle ne yaptıklarını biliyorsun {i}." for i in range(len(lines))]):
                res_fixed = prepare_subtitle_for_video(str(video), target_lang="tr")
            self.assertTrue(res_fixed["ok"])
            self.assertEqual(res_fixed["status"], "translated_external")
            fixed_cues = parse_srt_cues(str(fake_tr))
            self.assertIn("Yüzükle", fixed_cues[0][2])

            # 4) web_download_file .zip altyazıyı doğrudan film klasörüne indirip .tr.srt çıkarabilmeli (ve /etc'yi engellemeli)
            zpath = root / "sub_pkg.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("lotr_tr.srt", "1\n00:00:01,000 --> 00:00:03,000\nHoş geldin Frodo.\n")
            zip_bytes = zpath.read_bytes()

            class _FakeStreamResp:
                url = "https://example.org/lotr_tr.zip"
                headers = {"Content-Disposition": 'attachment; filename="lotr_tr.zip"'}
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def raise_for_status(self): pass
                def iter_content(self, chunk_size=65536):
                    yield zip_bytes

            with patch("core.web_tools.requests.get", return_value=_FakeStreamResp()):
                dl = web_download_file("https://example.org/lotr_tr.zip", target_video_path=str(video), target_lang="tr")
            self.assertTrue(dl["ok"])
            self.assertTrue(dl.get("extracted_subtitles"))
            self.assertEqual(dl.get("installed_subtitle_path"), str(nested_dir / "cd1_remux.tr.srt"))
            self.assertIn("Frodo", (nested_dir / "cd1_remux.tr.srt").read_text(encoding="utf-8"))

            blocked = web_download_file("https://example.org/lotr_tr.zip", save_dir="/etc")
            self.assertFalse(blocked["ok"])


class TestWebToolsAndFallbackParser(unittest.TestCase):
    def test_ssrf_guard_blocks_private_and_local_urls(self):
        for bad in (
            "http://127.0.0.1:8080/secret",
            "http://localhost/admin",
            "http://192.168.1.1/",
            "file:///etc/passwd",
            "ftp://example.com/file",
        ):
            ok, err = _is_safe_public_url(bad)
            self.assertFalse(ok, f"Should block {bad}")
            self.assertTrue(bool(err))

    def test_web_search_and_fetch_webpage_mocked(self):
        from core.web_search_engines import clear_web_cache
        clear_web_cache()
        ddg_html = (
            '<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Flinux">Linux AI Guide</a>'
            '<a class="result__snippet">Open source local AI tooling on Linux.</a>'
        )
        fake_post = MagicMock(status_code=200, text=ddg_html)
        fake_no_net = MagicMock(status_code=503, content=b"", text="")
        with patch("core.web_tools.requests.post", return_value=fake_post), \
             patch("core.web_search_engines.requests.get", return_value=fake_no_net), \
             patch("core.web_search_engines.get_configured_searxng_urls", return_value=[]):
            sr = web_search("linux local ai", max_results=3, use_cache=False)
        self.assertTrue(sr["ok"])
        self.assertEqual(sr["count"], 1)
        self.assertEqual(sr["results"][0]["url"], "https://example.org/linux")

        fake_get = MagicMock(
            status_code=200,
            url="https://example.org/linux",
            text=(
                "<html><head><title>Linux AI</title><style>body{}</style></head><body>"
                "<h1>Merhaba</h1><p>" + ("Temiz metin satırı. " * 12) + "</p>"
                '<a href="/files/matrix.tr.srt">Türkçe Altyazı İndir</a>'
                "</body></html>"
            ),
        )
        fake_get.raise_for_status = MagicMock()
        with patch("core.web_tools._is_safe_public_url", return_value=(True, "")), \
             patch("core.web_tools.requests.get", return_value=fake_get), \
             patch("core.web_search_engines.fetch_wayback_snapshot_url", return_value=""), \
             patch("core.web_search_engines.polite_domain_wait"):
            pg = fetch_webpage("https://example.org/linux", use_cache=False)
        self.assertTrue(pg["ok"])
        self.assertEqual(pg["title"], "Linux AI")
        self.assertIn("Temiz metin", pg["content"])
        self.assertTrue(any(lk["url"] == "https://example.org/files/matrix.tr.srt" and lk["is_download"] for lk in (pg.get("links") or [])))

    def test_fallback_lib_web_tool_parser_gemma_and_json(self):
        txt1 = '```json\n{"tool_name": "search_library", "params": {"query": "Dune", "category": "movies"}}\n```'
        r1 = parse_fallback_lib_web_requests(txt1)
        self.assertEqual(len(r1), 1)
        self.assertEqual(r1[0]["tool_name"], "search_library")
        self.assertEqual(r1[0]["args"]["query"], "Dune")

        txt2 = '<tool_call>web_search{query:<|"Linux kernel 6.12"|>, max_results: 4}</tool_call>'
        r2 = parse_fallback_lib_web_requests(txt2)
        self.assertEqual(len(r2), 1)
        self.assertEqual(r2[0]["tool_name"], "web_search")
        self.assertEqual(r2[0]["args"]["query"], "Linux kernel 6.12")


class TestLibraryWidgetsSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_library_view_mini_player_and_inline_cards_instantiate(self):
        from ui.views.library_view import LibraryView
        from ui.widgets.mini_player_bar import PersistentMiniPlayerBar
        from ui.widgets.chat_library_cards import (
            InlineLibraryFontCard,
            InlineLibraryMusicCard,
            InlineLibraryVideoCard,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mgr = LibraryManager(db_path=root / "ui_lib.db", config=_MemConfig())
            view = LibraryView(library_manager=mgr)
            view.retranslate_ui()
            self.assertEqual(len(view._cat_btns), 10)

            bar = PersistentMiniPlayerBar()
            self.assertFalse(bar.isVisible())
            bar.stop_and_hide()

            from PyQt6.QtWidgets import QLabel

            fcard = InlineLibraryFontCard(str(root / "demo.ttf"))
            self.assertTrue(any("demo.ttf" in lbl.text() for lbl in fcard.findChildren(QLabel)))

            mcard = InlineLibraryMusicCard([{"path": str(root / "song.mp3"), "title": "Song 1"}])
            self.assertTrue(any("Song 1" in lbl.text() for lbl in mcard.findChildren(QLabel)))

            vcard = InlineLibraryVideoCard(str(root / "movie.mkv"), target_lang="tr", auto_prepare_subtitle=False)
            self.assertTrue(any("movie.mkv" in lbl.text() for lbl in vcard.findChildren(QLabel)))
            vcard.stop_media()


if __name__ == "__main__":
    unittest.main()
