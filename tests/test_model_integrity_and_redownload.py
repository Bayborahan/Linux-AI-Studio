"""Birim testleri: 0-bayt/bozuk/kesilmiş model dosyası tespiti, eksik parça/bileşen ve tek tıkla yeniden indirme."""
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from core.hf.smart_helper import quick_check_model_file_integrity, resolve_file_redownload_source
from core.media_bundle_analyzer import analyze_media_bundle
from core.model_scanner import ModelScanner
from core.component_pool import build_slot_status_matrix


class TestModelIntegrityAndRedownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_zero_byte_broken_symlink_html_and_truncated_safetensors(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)

            # 1) 0-bayt dosya
            f_zero = d / "ae.safetensors"
            f_zero.write_bytes(b"")
            ok, code, _ = quick_check_model_file_integrity(f_zero)
            self.assertFalse(ok)
            self.assertEqual(code, "empty_zero")

            # 2) Kırık sembolik bağlantı
            f_broken = d / "broken_vae.safetensors"
            os.symlink(str(d / "does_not_exist.safetensors"), str(f_broken))
            ok_b, code_b, _ = quick_check_model_file_integrity(f_broken)
            self.assertFalse(ok_b)
            self.assertEqual(code_b, "broken_symlink")

            # 3) HTML hata sayfası
            f_html = d / "model.gguf"
            f_html.write_bytes(b"<!DOCTYPE html><html><body>401 Unauthorized</body></html>")
            ok_h, code_h, _ = quick_check_model_file_integrity(f_html)
            self.assertFalse(ok_h)
            self.assertEqual(code_h, "html_error_file")

            # 4) Kesilmiş SafeTensors (başlık 10 MB tensor bildiriyor ama dosya sadece 1 KB!)
            f_trunc = d / "truncated.safetensors"
            hdr = json.dumps({"w": {"dtype": "F16", "shape": [1024, 5120], "data_offsets": [0, 10_485_760]}}).encode("utf-8")
            f_trunc.write_bytes(struct.pack("<Q", len(hdr)) + hdr + (b"\x00" * 256))
            ok_t, code_t, _ = quick_check_model_file_integrity(f_trunc)
            self.assertFalse(ok_t)
            self.assertEqual(code_t, "truncated_safetensors")

    def test_corrupt_vae_not_counted_as_ready_and_broken_symlink_scanned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mod_dir = root / "Tongyi" / "Z-Image-Turbo-GGUF"
            mod_dir.mkdir(parents=True)
            main_f = mod_dir / "z-image-turbo-Q4_K_M.gguf"
            enc_f = mod_dir / "Qwen3-4B-Q4_K_M.gguf"
            vae_zero = mod_dir / "ae.safetensors"
            main_f.write_bytes(b"GGUF" + b"\x00" * 1024)
            enc_f.write_bytes(b"GGUF" + b"\x00" * 1024)
            vae_zero.write_bytes(b"")  # 0-bayt bozuk VAE!

            bundles = ModelScanner.scan_media_bundles(str(root), category="photo")
            self.assertEqual(len(bundles), 1)
            b = bundles[0]
            self.assertFalse(b["is_ready"])
            self.assertEqual(b["corrupt_count"], 1)
            self.assertEqual(b["corrupt_files"][0]["filename"], "ae.safetensors")
            # 0-bayt VAE geçerli sayılmadığı için flux_vae eksik olarak raporlanmalı!
            miss_keys = [m["key"] for m in b["missing_components"]]
            self.assertIn("flux_vae", miss_keys)

            # Slot matrisinde VAE slotu 'ready' OLMAMALI ('corrupt' olmalı)
            slots = build_slot_status_matrix(b, bundles)
            vae_slot = next(s for s in slots if s["role_key"] == "vae")
            self.assertEqual(vae_slot["state"], "corrupt")

            # Kırık sembolik bağlantı da sessizce atlanmamalı
            broken_lnk = mod_dir / "clip_l.safetensors"
            os.symlink(str(root / "moved_away.safetensors"), str(broken_lnk))
            bundles2 = ModelScanner.scan_media_bundles(str(root), category="photo")
            cor_names = {c["filename"] for c in bundles2[0]["corrupt_files"]}
            self.assertIn("clip_l.safetensors", cor_names)

    def test_missing_split_shards_and_music_codec_detected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1) LLM eksik bölünmüş parça tespiti (00001 ve 00003 var, 00002 eksik!)
            llm_dir = root / "LLM" / "Bartowski" / "BigModel-GGUF"
            llm_dir.mkdir(parents=True)
            (llm_dir / "BigModel-Q4_K_M-00001-of-00003.gguf").write_bytes(b"GGUF" + b"\x00" * 64)
            (llm_dir / "BigModel-Q4_K_M-00003-of-00003.gguf").write_bytes(b"GGUF" + b"\x00" * 64)
            ModelScanner.invalidate_cache()
            llms = ModelScanner.scan_directory(str(root / "LLM"), category="llm")
            self.assertEqual(len(llms), 1)
            self.assertEqual(llms[0]["missing_shards"], ["BigModel-Q4_K_M-00002-of-00003.gguf"])

            # 2) HeartMuLa 2 farklı quant varken ses codec'i eksikse yine de eksik uyarısı vermeli!
            m_dir = root / "Music" / "HeartMuLa-3B"
            m_dir.mkdir(parents=True)
            f1 = m_dir / "heartmula-3b-Q4_K_M.gguf"
            f2 = m_dir / "heartmula-3b-Q8_0.gguf"
            f1.write_bytes(b"GGUF" + b"\x00" * 64)
            f2.write_bytes(b"GGUF" + b"\x00" * 64)
            b_mus = analyze_media_bundle(
                str(m_dir),
                [(str(f1), 1_500_000_000), (str(f2), 2_800_000_000)],
                category="music",
                model_folder="HeartMuLa-3B",
            )
            self.assertFalse(b_mus["is_ready"])
            self.assertIn("music_codec", [m["key"] for m in b_mus["missing_components"]])

    def test_redownload_source_resolver_and_drawer_cleanup(self):
        # 1) Yerel indirme geçmişinden anında çözümleme
        fake_tasks = {
            "dl_1": {
                "repo_id": "Serveurperso/ACE-Step-1.5-GGUF",
                "format": "GGUF",
                "quant": "BF16",
                "parts": [{"rpath": "vae-BF16.gguf", "size": 338_000_000}],
            }
        }
        r1 = resolve_file_redownload_source("vae-BF16.gguf", download_tasks=fake_tasks)
        self.assertTrue(r1["found"])
        self.assertEqual(r1["source"], "history")
        self.assertEqual(r1["repo_id"], "Serveurperso/ACE-Step-1.5-GGUF")

        # 2) Yerleşik bileşen kataloğundan çözümleme
        r2 = resolve_file_redownload_source("ae.safetensors", download_tasks={})
        self.assertTrue(r2["found"])
        self.assertEqual(r2["source"], "catalog")
        self.assertEqual(r2["rpath"], "ae.safetensors")

        # 3) Drawer _on_redownload_resolved 0-bayt dosyayı temizleyip kuyruğa eklemeli
        from ui.widgets.models.cards import MediaBundleCard, ModelCard
        from ui.widgets.models.drawer import ModelSettingsDrawer

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            zero_f = d / "ae.safetensors"
            zero_f.write_bytes(b"")
            fake_dl = MagicMock()
            fake_dl.tasks = {}

            drawer = ModelSettingsDrawer(download_manager=fake_dl)
            drawer._on_redownload_resolved(
                [{"item": {"filename": "ae.safetensors", "path": str(zero_f)}, "res": r2}],
                btn=None,
                target_folder=str(d),
                category="photo",
            )
            self.assertFalse(zero_f.exists())
            fake_dl.enqueue_download.assert_called_once()
            args, kwargs = fake_dl.enqueue_download.call_args
            self.assertEqual(args[0], r2["repo_id"])
            self.assertEqual(kwargs.get("custom_target_dir"), str(d))

            # Kart smoke testleri (bozuk & eksik parçalı rozetler)
            MediaBundleCard(
                {
                    "name": "Test-ZImage",
                    "path": str(d / "z.gguf"),
                    "format": "GGUF",
                    "formats": ["GGUF"],
                    "is_ready": False,
                    "corrupt_count": 1,
                    "missing_count": 1,
                    "missing_shards": ["part-00002-of-00003.gguf"],
                    "missing_components": [{"role_label": "VAE"}],
                    "files": [],
                },
                lambda _x: None,
            )
            ModelCard(
                {
                    "name": "Broken-LLM",
                    "path": str(d / "broken.gguf"),
                    "format": "GGUF",
                    "corrupt": True,
                    "corrupt_reason": "Dosya 0 bayt",
                    "missing_shards": ["broken-00002-of-00002.gguf"],
                },
                lambda _x: None,
            )


if __name__ == "__main__":
    unittest.main()
