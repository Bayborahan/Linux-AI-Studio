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


if __name__ == "__main__":
    unittest.main()
