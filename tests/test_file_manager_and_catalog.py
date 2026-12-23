"""
Kütüphane alt-klasör/çakışma düzeltmeleri, Diskler & Dosyalar kategorisi,
Güvenli AI Dosya Yöneticisi araçları (salt-okunur + onaylı düzenle/taşı/sil)
ve InlineFileActionCard / LibraryView birim testleri.
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from core.file_manager_tools import (
    FILE_MUTATING_TOOL_NAMES,
    FILE_READ_TOOL_NAMES,
    disk_usage_report,
    execute_file_action,
    find_files,
    is_protected_system_path,
    list_directory,
    plan_file_action,
    read_file_text,
)
from core.library.indexer import LibraryManager, list_mounted_disks
from core.web_tools import LIBRARY_WEB_TOOL_NAMES, parse_fallback_lib_web_requests


class _MemConfig:
    def __init__(self):
        self._d = {}

    def get(self, k, default=None):
        return self._d.get(k, default)

    def set(self, k, v):
        self._d[k] = v


class TestCatalogUpgradesAndDisks(unittest.TestCase):
    def test_same_file_in_multiple_categories_no_conflict_and_files_category(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            docs = root / "Archive"
            nested = docs / "build" / "deep_folder"
            nested.mkdir(parents=True)

            # Media/ebook klasörü içindeki "build" adlı alt klasör artık yanlışlıkla atlanmamalı!
            book_file = nested / "notes.txt"
            book_file.write_text("Kuantum notlari icerigi", encoding="utf-8")
            zip_file = nested / "backup.zip"
            zip_file.write_bytes(b"PK\x03\x04" + b"x" * 2048)
            empty_log = docs / "empty.log"
            empty_log.write_text("", encoding="utf-8")

            mgr = LibraryManager(db_path=root / "cat.db", config=_MemConfig())
            mgr.add_folder("ebooks", str(docs))
            mgr.add_folder("files", str(docs))

            s_eb = mgr.index_category("ebooks")
            s_fl = mgr.index_category("files")
            self.assertEqual(s_eb["added"], 1)  # notes.txt bulundu ('build' alt klasöründe olsa bile!)
            self.assertEqual(s_fl["added"], 1)  # 'files' kategorisi build/ atlar ama empty.log'u (0 bayt) görür!

            # Aynı dosya iki kategoride birden tutulabilmeli (UNIQUE(category, path))
            top_txt = docs / "readme.txt"
            top_txt.write_text("Merhaba genel disk", encoding="utf-8")
            mgr.index_category("ebooks")
            mgr.index_category("files")
            counts = mgr.get_counts()
            self.assertEqual(counts["ebooks"], 2)
            self.assertEqual(counts["files"], 2)

            # sort_by="size_desc" en büyük dosyayı üste getirmeli
            big = docs / "big.bin"
            big.write_bytes(b"0" * 8192)
            mgr.index_category("files")
            listed = mgr.list_items(category="files", sort_by="size_desc")
            self.assertEqual(listed[0]["name"], "big.bin")

    def test_legacy_unique_path_schema_migrates_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE library_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    root_dir TEXT NOT NULL,
                    name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    ext TEXT DEFAULT '',
                    size_bytes INTEGER DEFAULT 0,
                    mtime INTEGER DEFAULT 0,
                    author TEXT DEFAULT '',
                    album TEXT DEFAULT '',
                    series_name TEXT DEFAULT '',
                    season INTEGER DEFAULT 0,
                    episode INTEGER DEFAULT 0,
                    year TEXT DEFAULT '',
                    duration_sec REAL DEFAULT 0.0,
                    width INTEGER DEFAULT 0,
                    height INTEGER DEFAULT 0,
                    meta_json TEXT DEFAULT '{}',
                    excerpt TEXT DEFAULT '',
                    indexed_at INTEGER DEFAULT 0
                );
                INSERT INTO library_items (category, path, root_dir, name, title)
                VALUES ('ebooks', '/tmp/a.pdf', '/tmp', 'a.pdf', 'A');
                """
            )
            conn.commit()
            conn.close()

            # LibraryManager açılınca UNIQUE(category, path) şemasına otomatik geçmeli ve mevcut veriyi korumalı
            mgr = LibraryManager(db_path=db_path, config=_MemConfig())
            self.assertEqual(mgr.get_counts().get("ebooks"), 1)
            with mgr._connect() as c:
                c.execute(
                    "INSERT INTO library_items (category, path, root_dir, name, title) VALUES ('files', '/tmp/a.pdf', '/tmp', 'a.pdf', 'A')"
                )
            self.assertEqual(mgr.get_counts().get("files"), 1)

    def test_list_mounted_disks_returns_root_mount(self):
        disks = list_mounted_disks()
        self.assertIsInstance(disks, list)
        self.assertTrue(len(disks) >= 1)
        self.assertTrue(any(d["mount_point"] == "/" for d in disks))


class TestFileManagerToolsSafetyAndExecution(unittest.TestCase):
    def test_system_path_protection_blocks_critical_linux_paths(self):
        for bad in ("/", "/etc/passwd", "/usr/bin/ls", "/boot/vmlinuz", "/sys/class", "/proc/cpuinfo", "/var/log/syslog"):
            blocked, msg = is_protected_system_path(bad, for_delete_or_move=False)
            self.assertTrue(blocked, f"{bad} korumalı olmalıydı")
            self.assertTrue(bool(msg))

        # $HOME kökü silinemez/taşınamaz
        blocked_home, _ = is_protected_system_path(os.path.expanduser("~"), for_delete_or_move=True)
        self.assertTrue(blocked_home)

        # /tmp içi güvenli çalışma alanı engellenmemeli
        blocked_tmp, _ = is_protected_system_path("/tmp/linux_ai_studio_safe_test.txt", for_delete_or_move=True)
        self.assertFalse(blocked_tmp)

        # plan_file_action kritik sistem yolunu anında reddetmeli
        p_err = plan_file_action("delete_files", {"paths": ["/etc/hosts"], "mode": "permanent"})
        self.assertFalse(p_err["ok"])
        p_edit = plan_file_action("edit_or_create_file", {"file_path": "/etc/hosts", "content": "hack"})
        self.assertFalse(p_edit["ok"])

    def test_readonly_and_approved_mutating_file_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sub = root / "work"
            sub.mkdir()
            f1 = sub / "hello.txt"
            f1.write_text("line1\nhello world\nline3\n", encoding="utf-8")
            bin_f = sub / "blob.bin"
            bin_f.write_bytes(b"\x00\x01\x02\x03binary")

            # 1) Salt-okunur araçlar
            ls_res = list_directory(str(sub))
            self.assertTrue(ls_res["ok"])
            self.assertEqual(ls_res["count"], 2)

            find_res = find_files(query="hello", root_dir=str(root))
            self.assertTrue(find_res["ok"])
            self.assertEqual(find_res["count"], 1)

            rd_res = read_file_text(str(f1), start_line=1, end_line=10)
            self.assertTrue(rd_res["ok"])
            self.assertIn("2: hello world", rd_res["content"])

            rd_bin = read_file_text(str(bin_f))
            self.assertFalse(rd_bin["ok"])

            du_res = disk_usage_report(str(root))
            self.assertTrue(du_res["ok"])
            self.assertEqual(du_res["mode"], "directory_usage")

            # 2) Onaylı düzenleme (find_text + replace_text + unified diff + .bak yedeği)
            edit_plan = plan_file_action(
                "edit_or_create_file",
                {"file_path": str(f1), "find_text": "hello world", "replace_text": "merhaba linux"},
            )
            self.assertTrue(edit_plan["ok"])
            self.assertIn("-hello world", edit_plan["diff_preview"])
            self.assertIn("+merhaba linux", edit_plan["diff_preview"])
            # Plan aşamasında disk henüz değişmemiş olmalı!
            self.assertIn("hello world", f1.read_text(encoding="utf-8"))

            exec_edit = execute_file_action(edit_plan, create_backup=True)
            self.assertTrue(exec_edit["ok"])
            self.assertIn("merhaba linux", f1.read_text(encoding="utf-8"))
            self.assertTrue(Path(exec_edit["backup_path"]).is_file())

            # 3) Onaylı klasör oluşturma ve taşıma/yeniden adlandırma
            new_dir = root / "organized"
            mk_plan = plan_file_action("create_directory", {"path": str(new_dir)})
            self.assertTrue(mk_plan["ok"])
            self.assertTrue(execute_file_action(mk_plan)["ok"])
            self.assertTrue(new_dir.is_dir())

            dst_file = new_dir / "renamed.txt"
            mv_plan = plan_file_action(
                "move_or_rename_files",
                {"operations": [{"source": str(f1), "destination": str(dst_file)}]},
            )
            self.assertTrue(mv_plan["ok"])
            self.assertTrue(execute_file_action(mv_plan)["ok"])
            self.assertFalse(f1.exists())
            self.assertTrue(dst_file.is_file())

            # 4) Onaylı Çöp Kutusuna taşıma (pure-Python Trash fallback ile izole test)
            fake_home = root / "fake_home"
            fake_home.mkdir()
            del_plan = plan_file_action("delete_files", {"paths": [str(dst_file)], "mode": "trash"})
            self.assertTrue(del_plan["ok"])
            self.assertEqual(del_plan["delete_mode"], "trash")
            with patch("core.file_manager_tools.shutil.which", return_value=None), \
                 patch.dict(os.environ, {"HOME": str(fake_home)}):
                del_res = execute_file_action(del_plan, delete_mode="trash")
            self.assertTrue(del_res["ok"])
            self.assertFalse(dst_file.exists())
            self.assertTrue((fake_home / ".local" / "share" / "Trash" / "files" / "renamed.txt").is_file())
            self.assertTrue((fake_home / ".local" / "share" / "Trash" / "info" / "renamed.txt.trashinfo").is_file())

            # 5) Onaylı kalıcı silme
            perm_target = root / "temp_delete_me.txt"
            perm_target.write_text("bye", encoding="utf-8")
            perm_plan = plan_file_action("delete_files", {"paths": [str(perm_target)], "mode": "permanent"})
            self.assertTrue(perm_plan["ok"])
            self.assertEqual(perm_plan["risk"], "danger")
            self.assertTrue(execute_file_action(perm_plan, delete_mode="permanent")["ok"])
            self.assertFalse(perm_target.exists())

    def test_file_tools_registered_and_fallback_parsed(self):
        self.assertTrue(FILE_READ_TOOL_NAMES.issubset(LIBRARY_WEB_TOOL_NAMES))
        self.assertTrue(FILE_MUTATING_TOOL_NAMES.issubset(LIBRARY_WEB_TOOL_NAMES))

        txt = '```json\n{"tool_name": "delete_files", "params": {"paths": ["/tmp/demo.txt"], "mode": "trash"}}\n```'
        parsed = parse_fallback_lib_web_requests(txt)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["tool_name"], "delete_files")
        self.assertEqual(parsed[0]["args"]["paths"], ["/tmp/demo.txt"])


class TestFileActionCardAndLibraryViewUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_inline_file_action_card_approve_and_reject(self):
        from ui.widgets.chat.file_action_card import InlineFileActionCard

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "demo.txt"
            f.write_text("old line\n", encoding="utf-8")

            # Düzenleme kartı onay sinyali
            plan = plan_file_action("edit_or_create_file", {"file_path": str(f), "find_text": "old", "replace_text": "new"})
            card = InlineFileActionCard(plan=plan, tool_call_id="tc_1")
            got = []
            card.approved.connect(lambda c, bak, dm: got.append((c, bak, dm)))
            card.approve_btn.click()
            self.assertEqual(len(got), 1)
            self.assertTrue(got[0][1])  # create_backup varsayılan True

            # Silme kartı: kalıcı silme anahtarı & reddet sinyali
            del_plan = plan_file_action("delete_files", {"paths": [str(f)], "mode": "trash"})
            dcard = InlineFileActionCard(plan=del_plan, tool_call_id="tc_2")
            self.assertEqual(dcard.property("class"), "file-action-card")
            dcard.chk_permanent.setChecked(True)
            self.assertEqual(dcard.property("class"), "file-action-card-danger")
            rej = []
            dcard.rejected.connect(lambda c: rej.append(c))
            dcard.reject_btn.click()
            self.assertEqual(len(rej), 1)

    def test_library_view_disks_panel_and_browse_mode(self):
        from ui.views.library_view import LibraryView

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "alpha.txt").write_text("abc", encoding="utf-8")
            (root / "zeta.bin").write_bytes(b"1" * 4096)

            mgr = LibraryManager(db_path=root / "lv.db", config=_MemConfig())
            mgr.add_folder("files", str(root))
            mgr.index_category("files")

            view = LibraryView(library_manager=mgr)
            self.assertEqual(len(view._cat_btns), 10)
            self.assertFalse(view.disks_box.isVisible())

            # Diskler & Dosyalar kategorisine geçince bağlı diskler paneli açılmalı
            view._select_category("files")
            self.assertFalse(view.disks_box.isHidden())
            self.assertEqual(view.items_layout.count(), 1)  # Varsayılan temiz özet

            # "Dosyalara Göz At" açılınca sıralama kutusu ve dosya kartları görünmeli
            view.browse_toggle_btn.setChecked(True)
            self.assertFalse(view.sort_combo.isHidden())
            self.assertGreaterEqual(view.items_layout.count(), 3)  # başlık + 2 dosya kartı


if __name__ == "__main__":
    unittest.main()
