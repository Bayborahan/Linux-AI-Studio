import os
import json
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from core.photo.engine import (
    PhotoEngineManager,
    normalize_lora_stack,
    prepare_outpaint_canvas,
    _embed_png_recipe,
)
from core.photo.prompt_enhancer import (
    build_enhancer_system_prompt,
    expand_prompt_offline,
    resolve_local_llm_endpoints,
)


class TestPhotoEnhancements(unittest.TestCase):
    def test_multi_lora_stack_and_prompt_composition(self):
        with tempfile.TemporaryDirectory() as td:
            l1 = os.path.join(td, "style_cinematic.safetensors")
            l2 = os.path.join(td, "char_hero.safetensors")
            Path(l1).write_bytes(b"1234")
            Path(l2).write_bytes(b"5678")

            stack = normalize_lora_stack(loras=[
                {"path": l1, "weight": 0.75},
                {"path": l2, "weight": 0.90},
                {"path": l1, "weight": 0.50},  # duplicate ignored
            ])
            self.assertEqual(len(stack), 2)

            composed = PhotoEngineManager._compose_prompt(
                "portrait in neon city",
                styles=[],
                loras=stack,
            )
            self.assertIn("<lora:style_cinematic:0.75>", composed)
            self.assertIn("<lora:char_hero:0.90>", composed)

    def test_prepare_outpaint_canvas_dimensions_and_mask(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "orig.png")
            Image.new("RGB", (512, 512), (40, 120, 200)).save(src)

            init_p, mask_p, ow, oh = prepare_outpaint_canvas(
                src, pad_left=192, pad_right=192, pad_top=0, pad_bottom=0, out_dir=Path(td)
            )
            self.assertTrue(os.path.isfile(init_p))
            self.assertTrue(os.path.isfile(mask_p))
            self.assertEqual(ow % 64, 0)
            self.assertEqual(oh % 64, 0)
            self.assertGreater(ow, oh)

            with Image.open(mask_p) as m_im:
                self.assertEqual(m_im.size, (ow, oh))
                # Center must be black (0 = preserve original), far left edge must be white (255 = outpaint)
                self.assertEqual(m_im.getpixel((ow // 2, oh // 2)), 0)
                self.assertEqual(m_im.getpixel((2, oh // 2)), 255)
                self.assertEqual(m_im.getpixel((ow - 3, oh // 2)), 255)

    def test_png_recipe_embed_and_read_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            img_p = Path(td) / "gen.png"
            Image.new("RGB", (64, 64), (10, 20, 30)).save(img_p, format="PNG")
            ok = _embed_png_recipe(img_p, {
                "prompt": "alpine lake at dawn",
                "negative_prompt": "blurry",
                "model": "flux-dev.gguf",
                "steps": 24,
                "cfg": "1.00",
                "guidance": "3.50",
                "seed": 424242,
                "sampler": "euler",
                "scheduler": "flux",
                "loras": [{"name": "film.safetensors", "weight": 0.7}],
            })
            self.assertTrue(ok)
            with Image.open(img_p) as im:
                txt = getattr(im, "text", {}) or {}
                self.assertEqual(txt.get("prompt"), "alpine lake at dawn")
                self.assertEqual(txt.get("seed"), "424242")
                self.assertEqual(txt.get("scheduler"), "flux")
                self.assertEqual(txt.get("guidance"), "3.50")
                parsed_loras = json.loads(txt.get("loras", "[]"))
                self.assertEqual(parsed_loras[0]["name"], "film.safetensors")

    def test_prompt_enhancer_model_awareness_and_endpoints(self):
        sys_edit = build_enhancer_system_prompt("qwen_image_edit")
        sys_sdxl = build_enhancer_system_prompt("sdxl")
        self.assertIn("editing", sys_edit.lower())
        self.assertIn("sdxl", sys_sdxl.lower())

        urls, headers = resolve_local_llm_endpoints(port=9091, api_key="abc123")
        self.assertEqual(urls[0], "http://127.0.0.1:9091/v1/chat/completions")
        self.assertEqual(headers.get("Authorization"), "Bearer abc123")

        exp = expand_prompt_offline("gece yağmur altında sinematik portre", model_family="sdxl")
        self.assertIn("masterpiece", exp.lower())
        self.assertIn("rainy atmosphere", exp.lower())

    def test_flux2_klein_9b_vs_4b_encoder_recommendation_and_preflight(self):
        from unittest.mock import patch
        from core.media_bundle_analyzer import (
            detect_flux_klein_tier,
            get_recommended_companions_for_repo,
            validate_companion_compatibility,
        )
        from core.photo.engine import preflight_check_photo_components

        # 1) Klein 9B (PornMaster-flux2-klein-9b) -> Qwen3-8B + Uncensored ilk sırada!
        rec_9b = get_recommended_companions_for_repo("VenerableRolliPolli/PornMaster-flux2-klein-9b", "photo")
        self.assertTrue(rec_9b["is_uncensored"])
        keys_9b = [g["key"] for g in rec_9b["groups"]]
        self.assertIn("qwen3_8b_enc", keys_9b)
        self.assertNotIn("qwen3_vl_4b_enc", keys_9b)
        enc_group = next(g for g in rec_9b["groups"] if g["key"] == "qwen3_8b_enc")
        self.assertTrue(enc_group["variations"][0]["uncensored"])

        # 2) Klein 4B -> Qwen3-4B!
        rec_4b = get_recommended_companions_for_repo("black-forest-labs/FLUX.2-klein-4B", "photo")
        self.assertIn("qwen3_vl_4b_enc", [g["key"] for g in rec_4b["groups"]])
        self.assertEqual(detect_flux_klein_tier("demo", {"txt_in_dim": 12288}), "9b")
        self.assertEqual(detect_flux_klein_tier("demo", {"txt_in_dim": 7680}), "4b")

        # 3) validate_companion_compatibility Klein 9B'de Qwen3-4B (2560d)'yi REDDETMELI, Qwen3-8B (4096d)'yi KABUL ETMELI!
        f_4b = {"role_key": "vlm_encoder", "filename": "mlabonne_Qwen3-4B-abliterated-Q8_0.gguf", "header_dna": {"ok": True, "arch": "qwen3", "embed_dim": 2560}}
        f_8b = {"role_key": "vlm_encoder", "filename": "mlabonne_Qwen3-8B-abliterated-Q8_0.gguf", "header_dna": {"ok": True, "arch": "qwen3", "embed_dim": 4096}}
        ok_bad, reason_bad = validate_companion_compatibility("flux3_klein", "photo", f_4b, folder_name="PornMaster-flux2-klein-9b", primary_dna={"txt_in_dim": 12288})
        self.assertFalse(ok_bad)
        self.assertIn("Qwen3-8B", reason_bad)
        ok_good, _ = validate_companion_compatibility("flux3_klein", "photo", f_8b, folder_name="PornMaster-flux2-klein-9b", primary_dna={"txt_in_dim": 12288})
        self.assertTrue(ok_good)

        # 4) preflight_check_photo_components sd-cli çökmeden önce yakalamalı!
        with tempfile.TemporaryDirectory() as td:
            m_p = Path(td) / "klein9b.gguf"
            e_p = Path(td) / "qwen3_4b.gguf"
            m_p.write_bytes(b"GGUF")
            e_p.write_bytes(b"GGUF")

            def _fake_hdr(p):
                if p == str(m_p):
                    return {"ok": True, "kind": "diffusion", "arch": "flux3_klein", "txt_in_dim": 12288, "img_in_dim": 128}
                return {"ok": True, "kind": "llm", "arch": "qwen3", "embed_dim": 2560}

            with patch("core.photo.engine.inspect_media_header", side_effect=_fake_hdr):
                ok_pre, msg_pre = preflight_check_photo_components(str(m_p), llm_enc_path=str(e_p))
            self.assertFalse(ok_pre)
            self.assertIn("Qwen3-8B", msg_pre)


if __name__ == "__main__":
    unittest.main()
