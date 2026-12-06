import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication

from core.hf.auth import read_local_hf_cli_token, verify_hf_token
from core.hf.downloader import _headers_for_url
from core.hf.search import HFRepoDetailWorker
from core.hf.smart_helper import (
    check_disk_space_for_download,
    find_existing_local_companion,
    link_local_companion_to_bundle,
    parse_hf_direct_repo,
    parse_human_size_to_bytes,
    pick_ideal_quant_file,
    verify_downloaded_file_integrity,
)
from core.media_bundle_analyzer import (
    COMPANION_VARIATIONS,
    get_recommended_companions_for_repo,
    is_uncensored_name,
)
from ui.widgets.hf.drawer import _HFRecommendedCompanionCard


class TestHFCompanionsAndAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_headers_for_url_strips_auth_on_external_cdn(self):
        base = {"User-Agent": "Linux-AI-Studio/1.0", "Authorization": "Bearer hf_secret123"}
        h_hf = _headers_for_url("https://huggingface.co/black-forest-labs/FLUX.1-dev/resolve/main/flux.safetensors", base)
        self.assertEqual(h_hf.get("Authorization"), "Bearer hf_secret123")

        h_cdn = _headers_for_url("https://cas-bridge.xethub.hf.co/xet-bridge-us/abc?X-Amz-Signature=deadbeef", base)
        self.assertNotIn("Authorization", h_cdn)
        self.assertEqual(h_cdn.get("User-Agent"), "Linux-AI-Studio/1.0")

        h_s3 = _headers_for_url("https://cdn-lfs-us-1.hf.co/repos/xyz/file?Signature=123", base)
        self.assertNotIn("Authorization", h_s3)

    def test_gguf_subtab_preserves_companion_safetensors_in_media_repos(self):
        w = HFRepoDetailWorker("Org/Qwen-Image-2.1-GGUF", "photo", "gguf")
        tree = [
            {"type": "file", "path": "qwen-image-2.1-Q4_K_M.gguf", "size": 9_000_000_000},
            {"type": "file", "path": "vae/qwen_image_2.1_vae_bf16.safetensors", "size": 644_000_000},
            {"type": "file", "path": "loras/qwen-lightning-8steps-lora.safetensors", "size": 800_000_000},
            {"type": "file", "path": "text_encoders/clip_l.safetensors", "size": 246_000_000},
        ]
        files, _mm = w._process_tree(tree)
        names = {f["display_name"] for f in files}
        self.assertIn("qwen-image-2.1-Q4_K_M.gguf", names)
        self.assertIn("qwen_image_2.1_vae_bf16.safetensors", names)
        self.assertIn("qwen-lightning-8steps-lora.safetensors", names)
        self.assertIn("clip_l.safetensors", names)

    def test_recommended_companions_uncensored_and_flux3_klein(self):
        self.assertTrue(is_uncensored_name("Org/Qwen-Image-2.1-Turbo-Uncensored-GGUF"))
        self.assertFalse(is_uncensored_name("Comfy-Org/Qwen-Image-2.1"))

        # Uncensored Qwen-Image 2.1 -> Uncensored Qwen3-VL-8B variations sorted FIRST
        rec_unc = get_recommended_companions_for_repo(
            "Org/Qwen-Image-2.1-Turbo-Uncensored-GGUF", "photo",
            [{"display_name": "Qwen-Image-2.1-Turbo-Uncensored-Q4_K_M.gguf"}],
        )
        self.assertTrue(rec_unc["is_uncensored"])
        enc_grp = next(g for g in rec_unc["groups"] if g["key"] == "qwen3_vl_8b_enc")
        self.assertTrue(enc_grp["has_uncensored"])
        self.assertTrue(enc_grp["variations"][0]["uncensored"])
        self.assertTrue(any(not v.get("uncensored") for v in enc_grp["variations"]))
        self.assertTrue(any(g["role_group"] == "vae" for g in rec_unc["groups"]))
        self.assertTrue(any(g["role_group"] == "lora" for g in rec_unc["groups"]))

        # Standard Qwen-Image 2.1 -> Standard variations first, Uncensored still available
        rec_std = get_recommended_companions_for_repo("Org/Qwen-Image-2.1-GGUF", "photo")
        self.assertFalse(rec_std["is_uncensored"])
        enc_std = next(g for g in rec_std["groups"] if g["key"] == "qwen3_vl_8b_enc")
        self.assertFalse(enc_std["variations"][0]["uncensored"])

        # FLUX-3 Klein -> shared 32-ch VAE clearly labeled + Qwen3-4B standard/uncensored
        rec_f3 = get_recommended_companions_for_repo("Org/FLUX-3-Klein-GGUF", "photo")
        vae_f3 = next(g for g in rec_f3["groups"] if g["key"] == "flux3_klein_vae")
        self.assertIn("32-Ch", vae_f3["role_label"])
        self.assertIn("flux2-vae.safetensors", vae_f3["variations"][0]["rpath"])

    def test_auth_cli_cache_and_whoami_verify(self):
        with tempfile.TemporaryDirectory() as td:
            tok_file = Path(td) / "token"
            tok_file.write_text("hf_local_cli_token_xyz\n", encoding="utf-8")
            with patch.dict(os.environ, {"HF_HOME": td, "HF_TOKEN": "", "HUGGING_FACE_HUB_TOKEN": ""}):
                tok, src = read_local_hf_cli_token()
            self.assertEqual(tok, "hf_local_cli_token_xyz")
            self.assertIn(td, src)

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"{}"
        mock_resp.json.return_value = {
            "name": "orion_user",
            "fullname": "Orion User",
            "auth": {"accessToken": {"role": "read"}},
        }
        with patch("core.hf.auth.requests.get", return_value=mock_resp):
            res = verify_hf_token("hf_valid_token")
        self.assertTrue(res["ok"])
        self.assertEqual(res["username"], "orion_user")
        self.assertTrue(res["can_gated_read"])

    def test_companion_card_widget_filter_and_download_signal(self):
        with tempfile.TemporaryDirectory() as td:
            spec = dict(COMPANION_VARIATIONS["qwen3_vl_8b_enc"])
            spec["key"] = "qwen3_vl_8b_enc"
            spec["has_uncensored"] = True
            card = _HFRecommendedCompanionCard(spec, target_dir=Path(td), prefer_uncensored=True)
            # prefer_uncensored=True defaults mode to uncensored
            self.assertEqual(card._mode, "uncensored")
            cur = card.var_combo.currentData()
            self.assertTrue(cur["uncensored"])

            emitted = []
            card.download_variation.connect(emitted.append)
            card._on_download()
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0]["repo_id"], cur["repo_id"])

    def test_direct_repo_parser_and_ideal_quant_picker(self):
        self.assertEqual(parse_hf_direct_repo("https://huggingface.co/AtomicChat/Qwen-Image-2.1-Turbo-Uncensored-GGUF/tree/main"), "AtomicChat/Qwen-Image-2.1-Turbo-Uncensored-GGUF")
        self.assertEqual(parse_hf_direct_repo("hf.co/unsloth/Qwen3-VL-8B-Instruct-GGUF"), "unsloth/Qwen3-VL-8B-Instruct-GGUF")
        self.assertEqual(parse_hf_direct_repo("Comfy-Org/Flux-2-Dev"), "Comfy-Org/Flux-2-Dev")
        self.assertEqual(parse_hf_direct_repo("qwen image turbo"), "")
        self.assertEqual(parse_hf_direct_repo("https://huggingface.co/datasets/foo/bar"), "")

        files = [
            {"display_name": "model-Q2_K.gguf", "rpath": "model-Q2_K.gguf", "quant": "Q2_K", "format": "GGUF", "size_bytes": 4 * 1024**3},
            {"display_name": "model-Q4_K_M.gguf", "rpath": "model-Q4_K_M.gguf", "quant": "Q4_K_M", "format": "GGUF", "size_bytes": 6 * 1024**3},
            {"display_name": "model-Q8_0.gguf", "rpath": "model-Q8_0.gguf", "quant": "Q8_0", "format": "GGUF", "size_bytes": 11 * 1024**3},
            {"display_name": "vae.safetensors", "rpath": "vae/vae.safetensors", "quant": "BF16", "format": "SafeTensors", "size_bytes": 335 * 1024**2},
        ]
        # 48 GB iGPU -> picks Q8_0 (high quality fits comfortably)
        self.assertEqual(pick_ideal_quant_file(files, 48.0, 64.0, "photo"), "model-Q8_0.gguf")
        # 10 GB GPU -> picks Q4_K_M (fits in ~6.8GB photo GPU budget)
        self.assertEqual(pick_ideal_quant_file(files, 10.0, 32.0, "photo"), "model-Q4_K_M.gguf")

    def test_local_companion_symlink_dedup_and_disk_check(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            existing_dir = root / "Photo" / "OtherOrg" / "OldBundle"
            existing_dir.mkdir(parents=True)
            fname = "Qwen3-VL-8B-Instruct-Uncensored-V2.Q4_K_M.gguf"
            src_f = existing_dir / fname
            src_f.write_bytes(b"GGUF" + b"\x00" * 4096)

            target_bundle = root / "Photo" / "NewOrg" / "NewBundle"
            found = find_existing_local_companion(fname, [str(root / "Photo")], exclude_dir=target_bundle)
            self.assertEqual(found, src_f.resolve())

            spec = dict(COMPANION_VARIATIONS["qwen3_vl_8b_enc"])
            spec["key"] = "qwen3_vl_8b_enc"
            spec["has_uncensored"] = True
            card = _HFRecommendedCompanionCard(
                spec,
                target_dir=target_bundle,
                prefer_uncensored=True,
                search_roots=[str(root / "Photo")],
            )
            self.assertIsNotNone(card._existing_reuse_path)
            linked_paths = []
            card.linked_locally.connect(linked_paths.append)
            card._on_download()
            self.assertEqual(len(linked_paths), 1)
            dst = Path(linked_paths[0])
            self.assertTrue(dst.is_symlink())
            self.assertEqual(dst.resolve(), src_f.resolve())

            d_ok = check_disk_space_for_download(target_bundle, 1024)
            self.assertTrue(d_ok["ok"])
            d_huge = check_disk_space_for_download(target_bundle, 10**18)
            self.assertFalse(d_huge["ok"])
            self.assertEqual(parse_human_size_to_bytes("2.0 GB"), 2 * 1024**3)

    def test_file_integrity_gguf_safetensors_and_sha256(self):
        import hashlib, json, struct
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Valid GGUF + SHA256
            good_gguf = root / "good.gguf"
            payload = b"GGUF" + b"\x03\x00\x00\x00" + b"\x00" * 1024
            good_gguf.write_bytes(payload)
            sha = hashlib.sha256(payload).hexdigest()
            ok, code, _ = verify_downloaded_file_integrity(good_gguf, expected_sha256=sha, expected_size=len(payload))
            self.assertTrue(ok)
            self.assertEqual(code, "sha256_ok")

            # Mismatched SHA256
            ok_bad_sha, code_bad_sha, _ = verify_downloaded_file_integrity(good_gguf, expected_sha256="0" * 64)
            self.assertFalse(ok_bad_sha)
            self.assertEqual(code_bad_sha, "sha256_mismatch")

            # Corrupt GGUF magic
            bad_gguf = root / "corrupt.gguf"
            bad_gguf.write_bytes(b"NOPE" + b"\x00" * 2048)
            ok_cg, code_cg, _ = verify_downloaded_file_integrity(bad_gguf)
            self.assertFalse(ok_cg)
            self.assertEqual(code_cg, "corrupt_gguf")

            # Valid SafeTensors
            good_st = root / "vae.safetensors"
            hdr = json.dumps({"__metadata__": {"format": "pt"}}).encode("utf-8")
            good_st.write_bytes(struct.pack("<Q", len(hdr)) + hdr + b"\x00" * 32)
            ok_st, code_st, _ = verify_downloaded_file_integrity(good_st)
            self.assertTrue(ok_st)
            self.assertEqual(code_st, "header_ok")

            # Corrupt SafeTensors
            bad_st = root / "bad.safetensors"
            bad_st.write_bytes(struct.pack("<Q", 99999999) + b"{broken")
            ok_bst, code_bst, _ = verify_downloaded_file_integrity(bad_st)
            self.assertFalse(ok_bst)
            self.assertEqual(code_bst, "corrupt_safetensors")


if __name__ == "__main__":
    unittest.main()
