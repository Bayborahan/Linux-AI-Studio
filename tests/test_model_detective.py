"""
Linux AI Studio — Evrensel Model Dedektifi (Zero-Hardcode Tensör DNA + HF README + Kategori Etiketleri)
Birim Testleri.
"""
import json
import struct
import tempfile
import unittest
from pathlib import Path

from core.hf.file_roles import describe_hf_file
from core.media_bundle_analyzer import (
    classify_media_file,
    get_recommended_companions_for_repo,
    validate_companion_compatibility,
)
from core.media_header_inspector import inspect_media_header
from core.model_detective import (
    check_tensor_math_compatibility,
    extract_companions_from_readme,
    infer_missing_from_tensor_dna,
)


def _write_fake_safetensors(path: Path, tensors: dict):
    """Minimal geçerli SafeTensors başlığı yazar (shape/dtype doğrulaması için)."""
    hdr = {}
    offset = 0
    for name, shape in tensors.items():
        # 4 bayt sahte veri
        hdr[name] = {"dtype": "F16", "shape": list(shape), "data_offsets": [offset, offset + 4]}
        offset += 4
    raw_hdr = json.dumps(hdr).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(raw_hdr)) + raw_hdr + (b"\x00" * offset))


class TestUniversalModelDetective(unittest.TestCase):
    def test_photo_vae_and_encoder_never_labeled_as_audio_codec(self):
        # Görsel VAE -> "Ses Codec / Audio Codec" ASLA yazmamalı!
        r_photo_vae = describe_hf_file("flux2-vae.safetensors", rpath="vae/flux2-vae.safetensors", category="photo")
        self.assertEqual(r_photo_vae["role_group"], "vae")
        self.assertNotIn("ses", r_photo_vae["role_label"].lower())
        self.assertNotIn("audio", r_photo_vae["role_label"].lower())

        # Görsel Dil Kodlayıcı -> "Ses Kodlayıcı / Audio Encoder" ASLA yazmamalı!
        r_photo_enc = describe_hf_file("Qwen3-8B-Q8_0.gguf", rpath="text_encoders/Qwen3-8B-Q8_0.gguf", category="photo")
        self.assertEqual(r_photo_enc["role_group"], "encoder")
        self.assertNotIn("ses", r_photo_enc["role_label"].lower())
        self.assertNotIn("audio", r_photo_enc["role_label"].lower())

        # Müzik VAE/Codec -> "Ses / Audio" etiketi yalnızca müzikte görünmeli!
        r_music_vae = describe_hf_file("vae-BF16.gguf", rpath="vae-BF16.gguf", category="music")
        self.assertEqual(r_music_vae["role_group"], "vae")
        self.assertTrue("ses" in r_music_vae["role_label"].lower() or "audio" in r_music_vae["role_label"].lower())

        # "dac" harfleri geçen görsel dosyası yanlışlıkla audio_codec olmamalı!
        info = classify_media_file("/tmp/kodac_film_v1_Q8_0.gguf", 5_000_000_000, "photo")
        self.assertNotEqual(info["role_key"], "audio_codec")

    def test_safetensors_binary_dna_extracts_txt_img_and_vector_dims(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "NovaDiffusion_X1.safetensors"
            _write_fake_safetensors(p, {
                "double_blocks.0.img_attn.qkv.weight": [3072, 3072],
                "img_in.weight": [3072, 128],
                "txt_in.weight": [3072, 12288],
                "vector_in.in_layer.weight": [3072, 768],
            })
            dna = inspect_media_header(str(p))
            self.assertTrue(dna["ok"])
            self.assertEqual(dna["kind"], "diffusion")
            self.assertEqual(dna["img_in_dim"], 128)
            self.assertEqual(dna["txt_in_dim"], 12288)
            self.assertEqual(dna["vector_in_dim"], 768)

    def test_unknown_future_model_math_validation_and_missing_dna_inference(self):
        # Sabit listede OLMAYAN yepyeni "NovaDiffusion-X1" modeli (generic_photo):
        primary_9b = {"ok": True, "kind": "diffusion", "arch": "diffusion", "txt_in_dim": 12288, "img_in_dim": 128, "vector_in_dim": 0, "is_3d_dit": False}
        enc_4b = {"role_key": "vlm_encoder", "filename": "qwen3_4b.gguf", "header_dna": {"ok": True, "kind": "llm", "arch": "qwen3", "embed_dim": 2560}}
        enc_8b = {"role_key": "vlm_encoder", "filename": "qwen3_8b.gguf", "header_dna": {"ok": True, "kind": "llm", "arch": "qwen3", "embed_dim": 4096}}
        vae_16 = {"role_key": "vae", "filename": "ae.safetensors", "header_dna": {"ok": True, "kind": "vae", "vae_channels": 16, "is_3d_vae": False}}
        vae_32 = {"role_key": "vae", "filename": "flux2-vae.safetensors", "header_dna": {"ok": True, "kind": "vae", "vae_channels": 32, "is_3d_vae": False}}

        # Bilinmeyen mimaride bile yanlış encoder/VAE matematiksel olarak reddedilmeli!
        ok1, r1 = validate_companion_compatibility("generic_photo", "photo", enc_4b, folder_name="NovaDiffusion-X1", primary_dna=primary_9b)
        self.assertFalse(ok1)
        self.assertIn("12288", r1)

        ok2, _ = validate_companion_compatibility("generic_photo", "photo", enc_8b, folder_name="NovaDiffusion-X1", primary_dna=primary_9b)
        self.assertTrue(ok2)

        ok3, r3 = validate_companion_compatibility("generic_photo", "photo", vae_16, folder_name="NovaDiffusion-X1", primary_dna=primary_9b)
        self.assertFalse(ok3)
        self.assertIn("32", r3)

        ok4, _ = validate_companion_compatibility("generic_photo", "photo", vae_32, folder_name="NovaDiffusion-X1", primary_dna=primary_9b)
        self.assertTrue(ok4)

        # Eksik bileşen çıkarımı (hiç duymadığımız 3072d × 3 = 9216 & 64-ch gelecek modeli dahil!)
        keys, specs = infer_missing_from_tensor_dna(primary_9b, set(), "photo")
        self.assertIn("flux3_klein_vae", keys)
        self.assertIn("qwen3_8b_enc", keys)

        future_dna = {"ok": True, "kind": "diffusion", "txt_in_dim": 9216, "img_in_dim": 256, "vector_in_dim": 0, "is_3d_dit": False}
        ok_f, _ = check_tensor_math_compatibility(future_dna, {"ok": True, "embed_dim": 3072}, "vlm_encoder")
        self.assertTrue(ok_f)
        ok_bad_f, _ = check_tensor_math_compatibility(future_dna, {"ok": True, "embed_dim": 4096}, "vlm_encoder")
        self.assertFalse(ok_bad_f)
        _, f_specs = infer_missing_from_tensor_dna(future_dna, set(), "photo")
        self.assertTrue(any("64-ch" in s["role_label"] for s in f_specs))
        self.assertTrue(any("3072d" in s["role_label"] for s in f_specs))

    def test_readme_companion_extractor_and_base_model_hint(self):
        readme = """
        # NovaDiffusion-X1
        Required files:
        - VAE: https://huggingface.co/FutureLabs/Nova-Assets/resolve/main/vae/nova_vae_bf16.safetensors
        - Encoder: https://huggingface.co/FutureLabs/Nova-Assets/blob/main/text_encoders/nova_llm_q8.gguf
        - Fast LoRA: https://huggingface.co/FutureLabs/Nova-Assets/resolve/main/loras/nova_turbo_lora.safetensors
        """
        groups = extract_companions_from_readme(readme, "FutureLabs/NovaDiffusion-X1-GGUF", "photo")
        rgs = {g["role_group"]: g for g in groups}
        self.assertIn("vae", rgs)
        self.assertIn("encoder", rgs)
        self.assertIn("lora", rgs)
        self.assertEqual(rgs["vae"]["variations"][0]["rpath"], "vae/nova_vae_bf16.safetensors")
        self.assertNotIn("Audio", rgs["vae"]["role_label"])

        # Hiç tanımadığımız model için get_recommended_companions_for_repo README linklerini döndürmeli
        rec = get_recommended_companions_for_repo("FutureLabs/NovaDiffusion-X1-GGUF", "photo", readme_text=readme)
        self.assertGreaterEqual(len(rec["groups"]), 3)

        # Genel isimli topluluk quant'ı base_model ipucuyla FLUX.2 Klein 9B'yi otomatik tanımalı!
        rec_bm = get_recommended_companions_for_repo(
            "CommunityUser/MyArtMasterpiece-GGUF",
            "photo",
            base_model="black-forest-labs/FLUX.2-klein-9B",
        )
        self.assertEqual(rec_bm["family_id"], "flux3_klein")
        self.assertIn("qwen3_8b_enc", [g["key"] for g in rec_bm["groups"]])

    def test_models_drawer_shows_alternate_quants_and_deletes_unwanted_files(self):
        import os
        import sys
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QPushButton
        from unittest.mock import patch
        from ui.widgets.models.drawer import ModelSettingsDrawer

        _app = QApplication.instance() or QApplication(sys.argv)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            main_f = root / "PornMaster_Flux2Klein_v4_Turbo_Q5_K.gguf"
            good_enc = root / "mlabonne_Qwen3-8B-abliterated-Q8_0.gguf"
            bad_enc = root / "mlabonne_Qwen3-4B-abliterated-Q8_0.gguf"
            vae_f = root / "flux2-vae.safetensors"
            target_orig = root / "orig_shared.gguf"
            sym_f = root / "linked_enc.gguf"
            for f in (main_f, good_enc, bad_enc, vae_f, target_orig):
                f.write_bytes(b"GGUF" + b"\x00" * 32)
            os.symlink(target_orig, sym_f)

            bundle = {
                "is_bundle": True,
                "name": "PornMaster-flux2-klein-9b",
                "guessed_repo": "VenerableRolliPolli/PornMaster-flux2-klein-9b",
                "folder_path": str(root),
                "path": str(main_f),
                "category": "photo",
                "format": "GGUF",
                "formats": ["GGUF", "SafeTensors"],
                "family": "FLUX-3 Klein",
                "family_id": "flux3_klein",
                "engine_hint": "sd.cpp",
                "size": "12 GB",
                "file_count": 4,
                "is_ready": True,
                "missing_count": 0,
                "missing_components": [],
                "files": [
                    {"filename": main_f.name, "path": str(main_f), "format": "GGUF", "quant": "Q5_K", "size_str": "6 GB", "role_key": "main_dit", "role_label": "Main Model", "desc_en": "", "is_primary": True, "compatible": True},
                    {"filename": good_enc.name, "path": str(good_enc), "format": "GGUF", "quant": "Q8_0", "size_str": "8 GB", "role_key": "vlm_encoder", "role_label": "LLM Encoder", "desc_en": "", "is_primary": False, "compatible": True},
                    {"filename": bad_enc.name, "path": str(bad_enc), "format": "GGUF", "quant": "Q8_0", "size_str": "4 GB", "role_key": "vlm_encoder", "role_label": "LLM Encoder", "desc_en": "", "is_primary": False, "compatible": False, "compat_reason": "Requires Qwen3-8B"},
                    {"filename": vae_f.name, "path": str(vae_f), "format": "SafeTensors", "quant": "BF16", "size_str": "336 MB", "role_key": "vae", "role_label": "VAE", "desc_en": "", "is_primary": False, "compatible": True},
                ],
            }

            class _FakeCfg:
                def get(self, _k, d=None): return d
                def set(self, _k, _v): pass

            class _FakeStore:
                def save_model_config(self, *_a, **_kw): pass

            with patch("ui.widgets.models.drawer.ConfigManager", return_value=_FakeCfg()), \
                 patch("ui.widgets.models.drawer.ModelConfigStore", return_value=_FakeStore()):
                drawer = ModelSettingsDrawer()
                changed_hits = []
                drawer.bundle_files_changed.connect(lambda: changed_hits.append(True))
                drawer.load_model(bundle)

                btn_texts = [b.text() for b in drawer.findChildren(QPushButton)]
                # Dosyalar tam olmasına rağmen farklı quant/encoder seçenekleri ve Sil butonları mevcut olmalı
                self.assertTrue(any("Sil" in t or "Delete" in t for t in btn_texts))
                self.assertTrue(any("Uyumsuz" in t or "Incompatible" in t for t in btn_texts))
                self.assertTrue(any("Yüklü" in t or "Installed" in t for t in btn_texts))
                self.assertTrue(any("İndir" in t or "Download" in t for t in btn_texts))

                # Uyumsuz dosyayı silme testi
                cnt = drawer._delete_bundle_files([bundle["files"][2]], confirm=False)
                self.assertEqual(cnt, 1)
                self.assertFalse(bad_enc.exists())
                self.assertEqual(len(changed_hits), 1)

                # Sembolik bağlantıyı silerken hedef orijinal dosya korunmalı!
                cnt2 = drawer._delete_bundle_files([{"filename": sym_f.name, "path": str(sym_f)}], confirm=False)
                self.assertEqual(cnt2, 1)
                self.assertFalse(sym_f.exists())
                self.assertTrue(target_orig.exists())


if __name__ == "__main__":
    unittest.main()
