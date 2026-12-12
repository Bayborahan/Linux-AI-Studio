"""
Evrensel Bileşen Havuzu, Katı Rol Ayrımı ve Çift Yönlü Tensör DNA Eşleştirici Testleri
(Görsel / Video / Müzik Stüdyoları + Modeller Çekmecesi).
"""
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from core.media_bundle_analyzer import analyze_media_bundle
from core.component_pool import (
    build_slot_status_matrix,
    find_compatible_disk_components,
    find_compatible_models_for_component,
    link_component_to_bundle,
)
from core.photo.library import inspect_photo_bundle
from core.video.library import inspect_video_bundle
from core.music.library import inspect_music_bundle


def _write_fake_safetensors(path: Path, tensors: dict):
    """Gerçek safetensors ikili başlığı üretir (Tensör DNA okuyucusunun doğrudan incelediği format)."""
    header = {}
    offset = 0
    for name, (dtype, shape) in tensors.items():
        header[name] = {"dtype": dtype, "shape": list(shape), "data_offsets": [offset, offset + 16]}
        offset += 16
    hb = json.dumps(header).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(struct.pack("<Q", len(hb)))
        f.write(hb)
        f.write(b"\x00" * max(64, offset))


def _write_fake_gguf(path: Path, kv_pairs: dict):
    """Minimal geçerli GGUF v3 ikili başlığı üretir (arch, embedding_length, vb.)."""
    # GGUF_TYPE: 4 = UINT32, 8 = STRING
    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<I", 3)       # version
    buf += struct.pack("<Q", 0)       # tensor_count
    buf += struct.pack("<Q", len(kv_pairs))  # metadata_kv_count
    for k, v in kv_pairs.items():
        kb = k.encode("utf-8")
        buf += struct.pack("<Q", len(kb)) + kb
        if isinstance(v, str):
            vb = v.encode("utf-8")
            buf += struct.pack("<I", 8)
            buf += struct.pack("<Q", len(vb)) + vb
        else:
            buf += struct.pack("<I", 4)
            buf += struct.pack("<I", int(v))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(bytes(buf))


class TestUniversalComponentPool(unittest.TestCase):
    def test_strict_role_separation_no_fake_main_model_across_all_categories(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1) PHOTO: Klasörde sadece VAE + mmproj + Text Encoder var (ANA MODEL YOK!)
            p_dir = root / "Photo" / "Only-Companions-Qwen"
            vae_p = p_dir / "qwen_image_2.1_vae_bf16.safetensors"
            enc_p = p_dir / "Qwen3-VL-8B-Instruct-Uncensored-Q4_K_M.gguf"
            mm_p = p_dir / "mmproj-Qwen3-VL-8B-f16.gguf"
            _write_fake_safetensors(vae_p, {"decoder.conv_in.weight": ("BF16", [512, 64, 3, 3])})
            _write_fake_gguf(enc_p, {"general.architecture": "qwen3vl", "qwen3vl.embedding_length": 4096})
            _write_fake_gguf(mm_p, {"general.architecture": "clip", "clip.has_vision_encoder": 1})

            b_photo = analyze_media_bundle(
                folder_path=str(p_dir),
                files_with_sizes=[(vae_p, vae_p.stat().st_size), (enc_p, enc_p.stat().st_size), (mm_p, mm_p.stat().st_size)],
                category="photo",
                model_folder="Only-Companions-Qwen",
            )
            self.assertFalse(b_photo["has_main_model"])
            self.assertTrue(b_photo["is_companion_pack"])
            self.assertFalse(b_photo["is_ready"])
            self.assertEqual(b_photo["primary_filename"], "")
            self.assertEqual(b_photo["missing_count"], 0)  # Tekil pakette sahte eksik hatası üretmez

            ins_photo = inspect_photo_bundle(b_photo)
            self.assertFalse(ins_photo["has_main_model"])
            self.assertEqual(ins_photo["main_files"], [])
            self.assertEqual(len(ins_photo["mmproj_files"]), 1)
            self.assertEqual(len(ins_photo["vae_files"]), 1)
            self.assertEqual(len(ins_photo["llm_enc_files"]), 1)

            # 2) VIDEO: Sadece Wan VAE + UMT5 var (ANA VIDEO MODELİ YOK!)
            v_dir = root / "Video" / "Only-Wan-Companions"
            v_vae = v_dir / "wan_2.1_vae.safetensors"
            v_t5 = v_dir / "umt5_xxl_fp8.gguf"
            _write_fake_safetensors(v_vae, {"decoder.conv1.weight": ("BF16", [384, 16, 3, 3, 3])})
            _write_fake_gguf(v_t5, {"general.architecture": "t5encoder", "t5encoder.embedding_length": 4096})

            b_vid = analyze_media_bundle(
                folder_path=str(v_dir),
                files_with_sizes=[(v_vae, v_vae.stat().st_size), (v_t5, v_t5.stat().st_size)],
                category="video",
                model_folder="Only-Wan-Companions",
            )
            self.assertFalse(b_vid["has_main_model"])
            self.assertTrue(b_vid["is_companion_pack"])
            ins_vid = inspect_video_bundle(b_vid)
            self.assertEqual(ins_vid["main_files"], [])
            self.assertEqual(len(ins_vid["vae_files"]), 1)
            self.assertEqual(len(ins_vid["text_enc_files"]), 1)

            # 3) MUSIC: Sadece Audio Codec VAE var (ANA MÜZİK MODELİ YOK!)
            m_dir = root / "Music" / "Only-ACE-VAE"
            m_vae = m_dir / "vae-BF16.gguf"
            _write_fake_gguf(m_vae, {"general.architecture": "acestep_vae"})
            b_mus = analyze_media_bundle(
                folder_path=str(m_dir),
                files_with_sizes=[(m_vae, m_vae.stat().st_size)],
                category="music",
                model_folder="Only-ACE-VAE",
            )
            self.assertFalse(b_mus["has_main_model"])
            self.assertTrue(b_mus["is_companion_pack"])
            ins_mus = inspect_music_bundle(b_mus)
            self.assertEqual(ins_mus["main_files"], [])
            self.assertEqual(len(ins_mus["codec_files"]), 1)

    def test_bidirectional_dna_matchmaking_symlink_and_4state_slots(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # A) Ana model paketi: Qwen-Image 2.1 (64-ch 1x1-patchify DiT, txt_in=4096) — VAE ve Encoder EKSİK!
            main_dir = root / "Photo" / "Qwen-Image-2.1-GGUF"
            main_dit = main_dir / "qwen-image-2.1-Q6_K.safetensors"
            _write_fake_safetensors(
                main_dit,
                {
                    "img_in.weight": ("BF16", [3072, 64]),
                    "txt_in.weight": ("BF16", [3072, 4096]),
                },
            )
            b_main = analyze_media_bundle(
                folder_path=str(main_dir),
                files_with_sizes=[(main_dit, main_dit.stat().st_size)],
                category="photo",
                model_folder="Qwen-Image-2.1-GGUF",
            )
            self.assertTrue(b_main["has_main_model"])
            self.assertFalse(b_main["is_ready"])

            # B) Ayrı klasör 1: Tekil sansürsüz Qwen3-VL-8B Dil Kodlayıcı (emb=4096 — UYUMLU!)
            enc_dir = root / "Photo" / "Qwen3-VL-8B-Uncensored"
            enc_file = enc_dir / "Qwen3-VL-8B-Instruct-Uncensored-Q4_K_M.gguf"
            _write_fake_gguf(enc_file, {"general.architecture": "qwen3vl", "qwen3vl.embedding_length": 4096})
            b_enc = analyze_media_bundle(
                folder_path=str(enc_dir),
                files_with_sizes=[(enc_file, enc_file.stat().st_size)],
                category="photo",
                model_folder="Qwen3-VL-8B-Uncensored",
            )

            # C) Ayrı klasör 2: Doğru 64-kanal Qwen-Image 2.1 VAE (UYUMLU!)
            vae64_dir = root / "Photo" / "Qwen-Image-2.1-VAE-64ch"
            vae64_file = vae64_dir / "qwen_image_2.1_vae_bf16.safetensors"
            _write_fake_safetensors(vae64_file, {"decoder.conv1.weight": ("BF16", [1152, 64, 3, 3, 3])})
            b_vae64 = analyze_media_bundle(
                folder_path=str(vae64_dir),
                files_with_sizes=[(vae64_file, vae64_file.stat().st_size)],
                category="photo",
                model_folder="Qwen-Image-2.1-VAE-64ch",
            )

            # D) Ayrı klasör 3: Eski 16-kanal Qwen-Image 1.0 VAE (UYUMSUZ — REDDEDİLMELİ!)
            vae16_dir = root / "Photo" / "Qwen-Image-1.0-VAE-16ch"
            vae16_file = vae16_dir / "qwen_image_vae.safetensors"
            _write_fake_safetensors(vae16_file, {"decoder.conv1.weight": ("BF16", [384, 16, 3, 3, 3])})
            b_vae16 = analyze_media_bundle(
                folder_path=str(vae16_dir),
                files_with_sizes=[(vae16_file, vae16_file.stat().st_size)],
                category="photo",
                model_folder="Qwen-Image-1.0-VAE-16ch",
            )

            all_bundles = [b_main, b_enc, b_vae64, b_vae16]

            # 1) İleri Eşleştirme (Ana model -> diskteki uyumlu bileşenler)
            matched_vaes = find_compatible_disk_components(b_main, "vae", all_bundles)
            matched_vae_names = [m["filename"] for m in matched_vaes]
            self.assertIn("qwen_image_2.1_vae_bf16.safetensors", matched_vae_names)
            self.assertNotIn("qwen_image_vae.safetensors", matched_vae_names)

            matched_encs = find_compatible_disk_components(b_main, "vlm_encoder", all_bundles)
            self.assertEqual([m["filename"] for m in matched_encs], ["Qwen3-VL-8B-Instruct-Uncensored-Q4_K_M.gguf"])

            # 2) Ters Eşleştirme (Tekil sansürsüz encoder -> diskteki uyumlu ana modeller)
            targets = find_compatible_models_for_component(b_enc["files"][0], all_bundles, category="photo")
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0]["bundle_name"], "Qwen-Image-2.1-GGUF")
            self.assertTrue(targets[0]["missing_this_role"])
            self.assertFalse(targets[0]["already_linked"])

            # 3) 4-Durumlu Slot Matrisi: eksik slotlar 'disk_match' görünmeli!
            slots = build_slot_status_matrix(b_main, all_bundles)
            by_role = {s["role_key"]: s for s in slots}
            self.assertEqual(by_role["main_model"]["state"], "ready")
            self.assertEqual(by_role["vae"]["state"], "disk_match")
            self.assertEqual(by_role["vlm_encoder"]["state"], "disk_match")

            # 4) 0 MB Symlink ile bağla -> yeniden analizde model 100% HAZIR olmalı!
            ok1, dst1, _ = link_component_to_bundle(str(enc_file), str(main_dir))
            ok2, dst2, _ = link_component_to_bundle(str(vae64_file), str(main_dir))
            self.assertTrue(ok1 and os.path.islink(dst1))
            self.assertTrue(ok2 and os.path.islink(dst2))

            linked_files = [(p, p.stat().st_size) for p in main_dir.iterdir() if p.is_file()]
            b_main_after = analyze_media_bundle(
                folder_path=str(main_dir),
                files_with_sizes=linked_files,
                category="photo",
                model_folder="Qwen-Image-2.1-GGUF",
            )
            self.assertTrue(b_main_after["has_main_model"])
            self.assertTrue(b_main_after["is_ready"])
            self.assertEqual(b_main_after["incompatible_count"], 0)

    def test_photo_studio_drawer_hides_companion_packs_and_exposes_shared_pool(self):
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from core.config_manager import ConfigManager
        from core.studio_orchestrator import StudioOrchestrator
        from ui.widgets.photo.model_drawer import PhotoModelDrawerPanel

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            photo_root = root / "Photo"
            main_dir = photo_root / "Qwen-Image-2.1-GGUF"
            main_dit = main_dir / "qwen-image-2.1-Q6_K.safetensors"
            _write_fake_safetensors(
                main_dit,
                {"img_in.weight": ("BF16", [3072, 64]), "txt_in.weight": ("BF16", [3072, 4096])},
            )
            enc_dir = photo_root / "Standalone-Qwen3-VL-Uncensored"
            enc_file = enc_dir / "Qwen3-VL-8B-Uncensored-Q4_K_M.gguf"
            _write_fake_gguf(enc_file, {"general.architecture": "qwen3vl", "qwen3vl.embedding_length": 4096})
            vae_dir = photo_root / "Standalone-Qwen21-VAE"
            vae_file = vae_dir / "qwen_image_2.1_vae_bf16.safetensors"
            _write_fake_safetensors(vae_file, {"decoder.conv1.weight": ("BF16", [1152, 64, 3, 3, 3])})

            b_main = analyze_media_bundle(str(main_dir), [(main_dit, main_dit.stat().st_size)], "photo", model_folder=main_dir.name)
            b_enc = analyze_media_bundle(str(enc_dir), [(enc_file, enc_file.stat().st_size)], "photo", model_folder=enc_dir.name)
            b_vae = analyze_media_bundle(str(vae_dir), [(vae_file, vae_file.stat().st_size)], "photo", model_folder=vae_dir.name)

            # ConfigManager tekil örneğini güvenli geçici dizine yönlendir
            import core.config_manager as cm_mod
            prev_inst = ConfigManager._instance
            ConfigManager._instance = None
            try:
                with patch.dict(os.environ, {"HOME": td}), patch.object(
                    cm_mod, "DEFAULT_CONFIG_PATH", str(root / ".config" / "config.json")
                ):
                    drawer = PhotoModelDrawerPanel()
                    drawer.set_bundles([b_enc, b_vae, b_main])

                    # Sadece gerçek ana model paketi bundle_combo'da yer almalı (tekil bileşen paketleri asla sahte model olmamalı!)
                    self.assertEqual(drawer.bundle_combo.count(), 1)
                    self.assertIn("Qwen-Image-2.1-GGUF", drawer.bundle_combo.itemText(0))

                    # Ortak havuzdaki uyumlu encoder ve VAE otomatik seçili gelmeli!
                    self.assertEqual(drawer.llm_enc_combo.currentData(), str(enc_file))
                    self.assertTrue(drawer.llm_enc_combo.currentText().startswith("🌐"))
                    self.assertEqual(drawer.vae_combo.currentData(), str(vae_file))
                    self.assertTrue(drawer.vae_combo.currentText().startswith("🌐"))

                    cfg = drawer.collect_config()
                    self.assertEqual(cfg["model_path"], str(main_dit))
                    self.assertEqual(cfg["llm_enc_path"], str(enc_file))
                    self.assertEqual(cfg["vae_path"], str(vae_file))
                    drawer.deleteLater()
                    app.processEvents()

                    # StudioOrchestrator da tekil bileşen paketlerini çalıştırılabilir model sanmamalı
                    # ve eksik VAE/Encoder'ı otomatik olarak ortak havuzdan doldurmalı!
                    orch = StudioOrchestrator()
                    scanned = orch.scan_category_bundles("photo", model_paths={"photo": str(photo_root)})
                    self.assertEqual(len(scanned), 1)
                    self.assertEqual(scanned[0]["bundle_name"], "Qwen-Image-2.1-GGUF")

                    plan = orch.plan_generation("photo", {"prompt": "a cat"}, model_paths={"photo": str(photo_root)})
                    self.assertTrue(plan["ok"])
                    self.assertEqual(plan["params"]["model_path"], str(main_dit))
                    self.assertEqual(plan["params"]["llm_enc_path"], str(enc_file))
                    self.assertEqual(plan["params"]["vae_path"], str(vae_file))
            finally:
                ConfigManager._instance = prev_inst


if __name__ == "__main__":
    unittest.main()
