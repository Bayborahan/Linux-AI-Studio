"""Sohbet içi tam ekran video oynatıcı, sözdizimi renklendirme, canlı araç kartı ve yeni UI/UX testleri."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication


class _MemConfig:
    def __init__(self):
        self.data = {
            "paths": {"llm": "", "music": "", "photo": "", "video": ""},
            "hardware_allocation": {"llm": {}},
            "custom_personas": [],
        }

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value

    def get_font_sizes(self):
        return {"ui": 13, "sidebar": 13, "chat": 14, "models": 13, "terminal": 12}


class TestChatUIUpgrades(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_inline_video_card_controls_and_fullscreen(self):
        from ui.widgets.chat_library_cards import InlineLibraryVideoCard

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srt = root / "movie.tr.srt"
            srt.write_text(
                "1\n00:00:01,000 --> 00:00:04,000\nMerhaba dünya!\n\n"
                "2\n00:00:05,000 --> 00:00:08,000\nİkinci satır.\n",
                encoding="utf-8",
            )
            card = InlineLibraryVideoCard(
                str(root / "movie.mkv"),
                subtitle_path=str(srt),
                target_lang="tr",
                auto_prepare_subtitle=False,
            )
            # Kontroller mevcut
            self.assertEqual(len(card._cues), 2)
            card.set_playback_rate(1.5)
            self.assertAlmostEqual(card._playback_rate, 1.5)
            self.assertEqual(card.speed_combo.currentText(), "1.5×")

            card.set_volume_percent(40)
            self.assertEqual(card._volume_pct, 40)
            self.assertFalse(card.mute_btn.icon().isNull())

            card.toggle_mute()
            self.assertTrue(card._muted)
            self.assertFalse(card.mute_btn.icon().isNull())

            card.adjust_subtitle_offset(500)
            self.assertEqual(card._sub_offset_ms, 500)
            self.assertEqual(card.sync_lbl.text(), "+0.5s")

            # Pozisyon +500ms offset ile 1500ms cue'sunu yakalar
            card._on_pos(1000)
            self.assertEqual(card.cc_lbl.text(), "Merhaba dünya!")

            old_fs = card._cc_font_size
            card.adjust_cc_font_size(4)
            self.assertEqual(card._cc_font_size, old_fs + 4)

            # Tam ekran aç/kapat
            card.toggle_fullscreen()
            self.assertIsNotNone(card._fs_dialog)
            self.assertEqual(card._fs_dialog.fs_cc_lbl.text(), "Merhaba dünya!")
            card.toggle_fullscreen()
            self.assertIsNone(card._fs_dialog)
            card.stop_media()

    def test_code_syntax_highlighter_and_code_block_card(self):
        from ui.widgets.chat.code_and_svg_cards import CodeBlockCard
        from ui.widgets.chat.syntax_highlighter import CodeSyntaxHighlighter

        card = CodeBlockCard("python", "def hello(x=42):\n    # yorum\n    return 'merhaba'\n")
        self.assertIsInstance(card._highlighter, CodeSyntaxHighlighter)
        self.assertEqual(card._highlighter.language, "python")

        # Diğer diller de hatasız renklendirilir
        for lang, sample in [
            ("json", '{"ok": true, "count": 3}'),
            ("bash", 'echo "$HOME" --verbose # test'),
            ("sql", "SELECT id, name FROM users WHERE active = 1 -- filtre"),
            ("html", '<div class="box">Merhaba</div>'),
            ("rust", "fn main() { let x = 10; // rust }"),
        ]:
            c = CodeBlockCard(lang, sample)
            self.assertIn(sample.strip(), c.code_view.toPlainText())

    def test_tool_activity_card_lifecycle(self):
        from ui.widgets.chat.tool_activity_card import InlineToolActivityCard

        card = InlineToolActivityCard([("tc1", "web_search", {"query": "linux 6.14"}, True)])
        self.assertEqual(card.status_badge.text(), "⏳")
        self.assertFalse(card.toggle_btn.isVisible())

        card.mark_done([
            {
                "name": "web_search",
                "content": json.dumps({"ok": True, "results": [{"title": "A"}], "engines_used": ["google"]}),
            }
        ])
        self.assertEqual(card.status_badge.text(), "✓")
        self.assertFalse(card.toggle_btn.isHidden())
        self.assertIn("web_search", card.details_lbl.text())

    def test_chat_view_welcome_slash_personas_history_and_scroll(self):
        from core.chat_macros import ChatMacroManager
        from core.chat_memory import UserMemoryStore
        from core.library.indexer import LibraryManager
        from ui.widgets.chat.persona_dialog import get_custom_personas, save_custom_personas
        import ui.views.chat_view as cv_mod

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _MemConfig()
            fake_engine = MagicMock()
            fake_engine.is_running.return_value = False
            fake_engine.is_loading.return_value = False
            fake_engine.current_model_name = ""
            fake_engine.current_model_path = ""
            fake_engine.current_backend = "vulkan"
            fake_engine.ctx_size = 8192
            fake_engine.state_changed = MagicMock()

            lib_mgr = LibraryManager(db_path=root / "lib.db", config=cfg)
            mem_store = UserMemoryStore(db_path=root / "mem.json")
            macro_mgr = ChatMacroManager(db_path=root / "macros.json")
            chats_db = root / "chats.json"

            fake_model_store = MagicMock()
            fake_model_store.get_model_config.return_value = {}
            fake_rag = MagicMock()
            fake_rag.get_summary.return_value = ([], 0)
            fake_mcp = MagicMock()
            fake_mcp.get_openai_tools.return_value = []

            with patch.object(cv_mod, "ConfigManager", return_value=cfg), \
                 patch.object(cv_mod, "ModelConfigStore", return_value=fake_model_store), \
                 patch.object(cv_mod, "RAGManager", return_value=fake_rag), \
                 patch.object(cv_mod, "CHATS_DB_PATH", chats_db):
                view = cv_mod.ChatView(
                    llm_engine=fake_engine,
                    library_manager=lib_mgr,
                    memory_store=mem_store,
                    macro_manager=macro_mgr,
                    mcp_manager=fake_mcp,
                )

                # 1) Boş sohbet karşılama ekranı aktif
                self.assertFalse(view.welcome_widget.isHidden())

                # 2) `/` otomatik tamamlama
                view.input_field.setPlainText("/der")
                self.assertFalse(view.slash_popup.isHidden())
                self.assertGreaterEqual(view.slash_popup.count(), 1)
                self.assertIn("tok", view.input_tok_lbl.text())
                view.input_field.clear()
                self.assertTrue(view.slash_popup.isHidden())

                # 3) Özel Asistan Kişiliği kaydetme & sistem promptu çözümleme
                save_custom_personas(cfg, [{"name": "Film Çevirmeni", "prompt": "Doğal Türkçe çeviri yap."}])
                self.assertEqual(len(get_custom_personas(cfg)), 1)
                view._reload_template_combo()
                idx_custom = view.template_combo.count() - 1
                view.template_combo.setCurrentIndex(idx_custom)
                resolved = view._resolve_active_system_prompt("")
                self.assertIn("Doğal Türkçe çeviri yap.", resolved)

                # 4) Mesaj eklenince welcome gizlenir; sabitleme ve tam metin arama çalışır
                view._messages = [
                    {"id": "m1", "role": "user", "display": "Başlık dışı gizli kelime: kuasar_99", "content": "kuasar_99"}
                ]
                view._sessions[view._current_session_id] = {
                    "title": "İlk Sohbet",
                    "updated": int(time.time()),
                    "pinned": False,
                    "messages": view._messages,
                }
                view._rebuild_all_message_widgets()
                self.assertTrue(view.welcome_widget.isHidden())

                sid = view._current_session_id
                view._toggle_pin_session(sid)
                self.assertTrue(view._sessions[sid]["pinned"])
                self.assertEqual(view._history_date_bucket(int(time.time()), True), "pinned")
                self.assertTrue(view._session_matches_query(view._sessions[sid], "kuasar_99"))
                self.assertFalse(view._session_matches_query(view._sessions[sid], "olmayan_kelime"))

                # 5) Akıllı kaydırma durumu
                view._user_scrolled_up = True
                view._jump_to_bottom()
                self.assertFalse(view._user_scrolled_up)
                self.assertTrue(view.jump_bottom_btn.isHidden())

    def test_compact_sidebar_and_command_palette(self):
        from ui.sidebar import Sidebar
        from ui.widgets.command_palette import CommandPaletteDialog

        sb = Sidebar(llm_engine=None)
        self.assertFalse(sb.is_compact())
        sb.set_compact(True)
        self.assertTrue(sb.is_compact())
        self.assertEqual(sb.maximumWidth(), 64)
        self.assertEqual(sb.buttons[0].text(), "")
        sb.set_compact(False)
        self.assertFalse(sb.is_compact())
        self.assertTrue(bool(sb.buttons[0].text().strip()))

        called = []
        actions = [
            {"id": "a1", "category": "Sekme", "title": "Sohbet", "subtitle": "Sohbete geç", "callback": lambda: called.append("chat")},
            {"id": "a2", "category": "Aksiyon", "title": "Sistem Doktoru", "subtitle": "RAM ve CPU tara", "callback": lambda: called.append("doc")},
        ]
        dlg = CommandPaletteDialog(actions)
        dlg.search_input.setText("doktor cpu")
        self.assertEqual(dlg.results_list.count(), 1)
        dlg._run_item(dlg.results_list.item(0))
        self.assertEqual(called, ["doc"])

    def test_english_mode_has_no_turkish_leaks_and_svg_icons_present(self):
        import re
        from core.chat_macros import ChatMacroManager
        from core.chat_memory import UserMemoryStore
        from core.i18n import i18n
        from core.library.indexer import LibraryManager
        from ui.sidebar import Sidebar
        from ui.widgets.chat_library_cards import InlineLibraryVideoCard
        import ui.views.chat_view as cv_mod

        prev_lang = i18n.current_lang
        try:
            i18n.set_language("en")
            tr_re = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
            emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")

            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cfg = _MemConfig()
                fake_engine = MagicMock()
                fake_engine.is_running.return_value = False
                fake_engine.is_loading.return_value = False
                fake_engine.current_model_name = ""
                fake_engine.current_model_path = ""
                fake_engine.current_backend = "vulkan"
                fake_engine.ctx_size = 8192
                fake_engine.state_changed = MagicMock()

                fake_model_store = MagicMock()
                fake_model_store.get_model_config.return_value = {}
                fake_rag = MagicMock()
                fake_rag.get_summary.return_value = ([], 0)
                fake_mcp = MagicMock()
                fake_mcp.get_openai_tools.return_value = []

                lib_mgr = LibraryManager(db_path=root / "lib_en.db", config=cfg)
                mem_store = UserMemoryStore(db_path=root / "mem_en.json")
                macro_mgr = ChatMacroManager(db_path=root / "macros_en.json")

                with patch.object(cv_mod, "ConfigManager", return_value=cfg), \
                     patch.object(cv_mod, "ModelConfigStore", return_value=fake_model_store), \
                     patch.object(cv_mod, "RAGManager", return_value=fake_rag), \
                     patch.object(cv_mod, "CHATS_DB_PATH", root / "chats_en.json"):
                    view = cv_mod.ChatView(
                        llm_engine=fake_engine,
                        library_manager=lib_mgr,
                        memory_store=mem_store,
                        macro_manager=macro_mgr,
                        mcp_manager=fake_mcp,
                    )
                    # Üst çubuk + alt araç butonları SVG ikonlu ve emojisiz
                    for btn in (
                        view.persona_edit_btn, view.memory_btn, view.macros_btn,
                        view.doctor_btn, view.council_btn, view.artifact_btn,
                        view.mcp_btn, view.voice_btn, view.jump_bottom_btn,
                    ):
                        self.assertFalse(btn.icon().isNull(), f"Missing SVG icon on {btn}")
                        self.assertIsNone(emoji_re.search(btn.text()), f"Emoji leaked in button text: {btn.text()}")
                        self.assertIsNone(tr_re.search(btn.text()), f"Turkish text in EN mode: {btn.text()}")
                        self.assertIsNone(tr_re.search(btn.toolTip()), f"Turkish tooltip in EN mode: {btn.toolTip()}")

                    self.assertIsNone(tr_re.search(view.welcome_widget.subtitle_lbl.text()))
                    self.assertIsNone(tr_re.search(view.welcome_widget.hint_lbl.text()))
                    self.assertIsNone(tr_re.search(view.lbl_rag_stat.text()))

                    sb = Sidebar(llm_engine=None)
                    self.assertFalse(sb.collapse_btn.icon().isNull())
                    self.assertIsNone(tr_re.search(sb.collapse_btn.toolTip()))

                    vc = InlineLibraryVideoCard(str(root / "clip.mp4"), target_lang="en", auto_prepare_subtitle=False)
                    for vbtn in (vc.fullscreen_btn, vc.play_btn, vc.skip_back_btn, vc.skip_fwd_btn, vc.mute_btn, vc.load_sub_btn, vc.auto_sub_btn, vc.llm_sub_btn, vc.ext_btn):
                        self.assertFalse(vbtn.icon().isNull())
                        self.assertIsNone(tr_re.search(vbtn.text()), f"Turkish video btn in EN mode: {vbtn.text()}")
                    vc.stop_media()
        finally:
            i18n.set_language(prev_lang or "tr")

    def test_redesigned_mini_player_bar_and_interactive_music_card(self):
        from ui.widgets.mini_player_bar import PersistentMiniPlayerBar
        from ui.widgets.chat_library_cards import InlineLibraryMusicCard

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tracks = []
            for i in range(1, 9):
                fp = root / f"0{i}_track.mp3"
                fp.write_bytes(b"ID3")
                tracks.append({
                    "path": str(fp),
                    "title": f"Track {i}",
                    "artist": "Moby",
                    "album": "Long Ambients",
                })

            bar = PersistentMiniPlayerBar()
            self.assertEqual(bar.bar_widget.height(), 66)
            for b in (bar.shuffle_btn, bar.prev_btn, bar.play_btn, bar.next_btn, bar.repeat_btn, bar.queue_btn, bar.folder_btn, bar.mute_btn, bar.close_btn):
                self.assertFalse(b.icon().isNull())

            changed = []
            bar.track_changed.connect(lambda p, i: changed.append((p, i)))
            bar.play_tracks(tracks, 0)
            self.assertEqual(len(changed), 1)
            self.assertEqual(bar.queue_lbl.text(), "1/8")

            # Repeat cycle: ALL -> ONE -> OFF -> ALL
            self.assertEqual(bar._repeat_mode, bar.REPEAT_ALL)
            bar.cycle_repeat_mode()
            self.assertEqual(bar._repeat_mode, bar.REPEAT_ONE)
            self.assertEqual(bar.repeat_btn.text(), "1")
            bar.cycle_repeat_mode()
            self.assertEqual(bar._repeat_mode, bar.REPEAT_OFF)

            # Queue drawer aç/kapat & mute
            bar._toggle_queue_panel(True)
            self.assertFalse(bar.queue_panel.isHidden())
            self.assertEqual(bar.queue_list.count(), 8)
            bar.toggle_mute()
            self.assertTrue(bar._muted)
            bar.stop_and_hide()

            # Etkileşimli sohbet içi müzik kartı
            card = InlineLibraryMusicCard(tracks)
            self.assertEqual(len(card._row_buttons), 8)
            self.assertFalse(card._row_buttons[0].isHidden())
            self.assertTrue(card._row_buttons[7].isHidden())
            card._toggle_expand()
            self.assertFalse(card._row_buttons[7].isHidden())

            emitted = []
            card.play_requested.connect(lambda lst, idx: emitted.append((len(lst), idx)))
            card._row_buttons[3].click()
            self.assertEqual(emitted[-1], (8, 3))
            card.set_active_track_path(tracks[5]["path"])
            self.assertEqual(card._active_idx, 5)


if __name__ == "__main__":
    unittest.main()
