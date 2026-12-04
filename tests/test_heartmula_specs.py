import tempfile
import unittest
from pathlib import Path
from core.engine_installer import (
    _cmake_flags_for_backend,
    _copy_audio_cpp_model_specs,
    find_audio_cpp_model_specs,
)


class TestHeartMuLaEngineSpecs(unittest.TestCase):
    def test_heartmula_cmake_enables_deployment_build(self):
        vk_flags = _cmake_flags_for_backend("vulkan", "heartmula")
        self.assertIn("-DAUDIOCPP_DEPLOYMENT_BUILD=ON", vk_flags)
        self.assertIn("-DENGINE_ENABLE_VULKAN=ON", vk_flags)

        cpu_flags = _cmake_flags_for_backend("cpu", "heartmula")
        self.assertIn("-DAUDIOCPP_DEPLOYMENT_BUILD=ON", cpu_flags)

    def test_copy_and_find_audio_cpp_model_specs(self):
        with tempfile.TemporaryDirectory() as td:
            src_root = Path(td) / "src"
            src_specs = src_root / "model_specs"
            src_specs.mkdir(parents=True)
            (src_specs / "heartmula.json").write_text('{"family":"heartmula"}', encoding="utf-8")
            (src_specs / "mulacover.json").write_text('{"family":"mulacover"}', encoding="utf-8")

            dst_dir = Path(td) / "engine" / "vulkan"
            dst_dir.mkdir(parents=True)
            copied = _copy_audio_cpp_model_specs(src_root, dst_dir)
            self.assertEqual(copied, 2)

            fake_bin = dst_dir / "audiocpp_cli"
            fake_bin.write_bytes(b"\x7fELF")
            found = find_audio_cpp_model_specs(fake_bin, family="heartmula")
            self.assertEqual(found, dst_dir / "model_specs")


if __name__ == "__main__":
    unittest.main()
