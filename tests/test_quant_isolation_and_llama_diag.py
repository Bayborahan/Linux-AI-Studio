import tempfile
import unittest
from pathlib import Path
from core.model_scanner import build_model_target_dir
from core.hf.downloader import _MultiSegmentDownloadWorker
from core.llama_engine import diagnose_llama_error
from ui.views.models_view import ModelsView


class TestQuantIsolationAndLlamaDiagnostics(unittest.TestCase):
    def test_build_model_target_dir_does_not_create_when_browsing(self):
        with tempfile.TemporaryDirectory() as td:
            p_browse = build_model_target_dir(td, "unsloth", "Qwen4-35B-A3B-GGUF", quant_subdir="UD-Q4_K_XL", create=False)
            self.assertFalse(p_browse.exists(), "Göz atma sırasında boş quant klasörü oluşturulmamalı!")

            p_dl = build_model_target_dir(td, "unsloth", "Qwen4-35B-A3B-GGUF", quant_subdir="UD-Q4_K_XL", create=True)
            self.assertTrue(p_dl.is_dir())

    def test_cleanup_partials_preserves_siblings_and_protected_parts(self):
        with tempfile.TemporaryDirectory() as td:
            repo_dir = Path(td) / "unsloth" / "Qwen4-GGUF"
            repo_dir.mkdir(parents=True)
            done_q4 = repo_dir / "Qwen4-Q4_K_M.gguf"
            done_q4.write_bytes(b"VALID_GGUF")
            cancel_part = repo_dir / "Qwen4-Q8_0.gguf.part"
            cancel_part.write_bytes(b"PARTIAL")
            shared_mm_part = repo_dir / "mmproj-BF16.gguf.part"
            shared_mm_part.write_bytes(b"SHARED_MMPROJ_PART")

            _MultiSegmentDownloadWorker._cleanup_partials(
                repo_dir,
                parts=[{"rpath": "Qwen4-Q8_0.gguf"}, {"rpath": "mmproj-BF16.gguf"}],
                protected_paths={str(shared_mm_part)},
            )
            self.assertFalse(cancel_part.exists())
            self.assertTrue(done_q4.is_file(), "Tamamlanmış diğer quant bozulmamalı!")
            self.assertTrue(shared_mm_part.is_file(), "Başka görevin kullandığı paylaşılan .part silinmemeli!")

            # Tamamen boş kalan alt quant klasörü ise temizlenmeli
            empty_q = repo_dir / "Q2_K"
            empty_q.mkdir()
            p_q2 = empty_q / "Qwen4-Q2_K.gguf.part"
            p_q2.write_bytes(b"x")
            _MultiSegmentDownloadWorker._cleanup_partials(empty_q, parts=[{"rpath": "Q2_K/Qwen4-Q2_K.gguf"}])
            self.assertFalse(empty_q.exists())
            self.assertTrue(repo_dir.is_dir())

    def test_models_view_sibling_detection_and_split_collection(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "unsloth" / "Qwen4-35B-A3B-GGUF"
            q4_dir = repo / "UD-Q4_K_XL"
            q4_dir.mkdir(parents=True)
            s1 = q4_dir / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
            s2 = q4_dir / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf"
            mm = q4_dir / "mmproj-BF16.gguf"
            q2 = repo / "Qwen4-35B-A3B-Q2_K.gguf"
            for f in (s1, s2, mm, q2):
                f.write_bytes(b"0" * 16)

            sibs = ModelsView._collect_split_siblings(s1)
            self.assertEqual(sibs, [s1, s2])

            # q4_dir içinde başka quant yok (mmproj hariç tutulur) -> klasör güvenle silinebilir
            self.assertEqual(ModelsView._find_other_models_in_dir(q4_dir, sibs), [])

            # repo içinde UD-Q4_K_XL parçaları var -> q2 silinirken repo klasörü SİLİNEMEZ!
            others_in_repo = ModelsView._find_other_models_in_dir(repo, [q2])
            self.assertEqual(len(others_in_repo), 2)

    def test_diagnose_llama_error_patterns(self):
        msg_pre = diagnose_llama_error([
            "llama_model_load: error loading model: error loading model vocabulary: unknown pre-tokenizer type: 'qwen4'"
        ])
        self.assertIn("qwen4", msg_pre)
        self.assertIn("güncelleyin", msg_pre.lower())

        msg_arch = diagnose_llama_error(["llama_model_load: unknown model architecture: 'future_arch'"])
        self.assertIn("future_arch", msg_arch)

        msg_oom = diagnose_llama_error(["ggml_vulkan: VK_ERROR_OUT_OF_DEVICE_MEMORY failed to allocate"])
        self.assertIn("VRAM", msg_oom)


if __name__ == "__main__":
    unittest.main()
