import importlib.util
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.app_updater import get_current_version, is_newer_version
from core.config_manager import ConfigManager
from core.music.runners.acemusic import AceMusicRunnerMixin
from core.system_doctor import run_system_doctor

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_bump_version_module():
    spec = importlib.util.spec_from_file_location(
        "las_bump_version", PROJECT_ROOT / "packaging" / "bump_version.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestHardeningAndPackaging(unittest.TestCase):
    def test_config_manager_atomic_save_and_permissions(self):
        with tempfile.TemporaryDirectory(prefix="las_cfg_test_") as tmp:
            cfg_path = Path(tmp) / "sub" / "config.json"
            cfg = ConfigManager.__new__(ConfigManager)
            cfg._lock = __import__("threading").RLock()
            cfg.config_file = cfg_path
            cfg.default_models_base = tmp
            cfg.data = {"language": "tr", "server_api_key": "secret-token"}

            cfg.save()
            self.assertTrue(cfg_path.is_file())
            mode = stat.S_IMODE(cfg_path.stat().st_mode)
            self.assertEqual(mode, 0o600)
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["server_api_key"], "secret-token")
            leftovers = list(cfg_path.parent.glob(".config_*.tmp"))
            self.assertEqual(leftovers, [])

    def test_no_static_version_file_and_dynamic_version_resolution(self):
        self.assertFalse((PROJECT_ROOT / "VERSION").exists())
        ver = get_current_version()
        self.assertRegex(ver, r"^\d+\.\d+\.\d+")
        bv = _load_bump_version_module()
        self.assertEqual(bv.next_patch_version("1.1.4"), "1.1.5")
        self.assertTrue(is_newer_version("1.1.5", "1.1.4"))

    def test_package_workflow_has_self_contained_runtime_and_no_host_python_dep(self):
        wf = (PROJECT_ROOT / ".github" / "workflows" / "package.yml").read_text(encoding="utf-8")
        self.assertIn("dist/bundled_runtime", wf)
        self.assertIn("/opt/linux-ai-studio/runtime", wf)
        self.assertNotIn("Depends: python3", wf)
        self.assertNotIn("Requires:       python3", wf)
        run_sh = (PROJECT_ROOT / "run.sh").read_text(encoding="utf-8")
        self.assertIn("runtime/bin/python3", run_sh)
        self.assertIn("is_venv_healthy", run_sh)

    def test_acemusic_companion_finder_handles_none_and_empty_safely(self):
        self.assertEqual(AceMusicRunnerMixin._find_acemusic_companion(None, ("-lm-",)), "")
        with tempfile.TemporaryDirectory(prefix="las_am_test_") as tmp:
            root = Path(tmp)
            lm_q8 = root / "ACE-Music-V1-Flash-lm-Q8_0.gguf"
            lm_q4 = root / "ACE-Music-V1-Flash-lm-Q4_K_M.gguf"
            lm_q8.write_bytes(b"GGUF")
            lm_q4.write_bytes(b"GGUF")
            picked = AceMusicRunnerMixin._find_acemusic_companion(root, ("-lm-",))
            self.assertEqual(Path(picked).name, "ACE-Music-V1-Flash-lm-Q8_0.gguf")

    def test_system_doctor_reports_runtime_and_engines(self):
        rep = run_system_doctor(focus="ai")
        self.assertTrue(rep["ok"])
        self.assertIn("python_runtime", rep)
        self.assertIn("python_version", rep["python_runtime"])
        self.assertIn("engines", rep)
        self.assertIn("total", rep["engines"])
        self.assertGreaterEqual(rep["engines"]["total"], 8)

    def test_chat_paint_parser_accessible_from_modular_package(self):
        from ui.widgets.chat.paint_canvas import parse_paint_commands, split_unfenced_paint_segments
        ops = parse_paint_commands('[{"op": "circle", "x": 100, "y": 100, "r": 25, "color": "#38bdf8"}]')
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]["op"], "circle")
        segs = split_unfenced_paint_segments('Here is a drawing:\npaint [{"op":"rect","x":10,"y":10,"w":40,"h":20}]')
        self.assertTrue(any(s[0] == "paint" for s in segs))

    def test_app_updater_403_rate_limit_and_404_prerelease_fallbacks(self):
        from unittest.mock import MagicMock, patch
        import core.app_updater as au

        # 1) API 403 rate-limit -> web redirect + expanded_assets ile .deb/.rpm bulur
        def _fake_get_403(url, **kwargs):
            r = MagicMock()
            if "api.github.com" in url:
                r.status_code = 403
                r.headers = {}
                return r
            if url.endswith("/releases/latest"):
                r.status_code = 302
                r.headers = {"Location": f"https://github.com/{au.GITHUB_REPO}/releases/tag/v9.9.9"}
                return r
            if "expanded_assets/v9.9.9" in url:
                r.status_code = 200
                r.text = (
                    f'<a href="/{au.GITHUB_REPO}/releases/download/v9.9.9/linux-ai-studio_9.9.9_amd64.deb">deb</a>'
                    f'<a href="/{au.GITHUB_REPO}/releases/download/v9.9.9/linux-ai-studio-9.9.9-1.x86_64.rpm">rpm</a>'
                )
                return r
            r.status_code = 404
            r.headers = {}
            return r

        with patch.object(au.requests, "get", side_effect=_fake_get_403), \
             patch.object(au, "get_current_version", return_value="1.1.4"):
            res = au.check_latest_release()
        self.assertTrue(res["ok"])
        self.assertEqual(res["latest_version"], "9.9.9")
        self.assertTrue(res["update_available"])
        self.assertTrue(res["deb_url"].endswith("linux-ai-studio_9.9.9_amd64.deb"))
        self.assertTrue(res["rpm_url"].endswith("linux-ai-studio-9.9.9-1.x86_64.rpm"))

        # 2) /releases/latest 404 (Pre-release) -> /releases?per_page=10 yedek listesi
        def _fake_get_404_pre(url, **kwargs):
            r = MagicMock()
            if url.endswith("/releases/latest"):
                r.status_code = 404
                r.headers = {}
                return r
            if "/releases?per_page=" in url:
                r.status_code = 200
                r.json.return_value = [
                    {"tag_name": "v2.0.0-rc1", "draft": False, "prerelease": True, "name": "v2.0.0 RC1", "assets": []}
                ]
                return r
            r.status_code = 404
            r.headers = {}
            return r

        with patch.object(au.requests, "get", side_effect=_fake_get_404_pre), \
             patch.object(au, "get_current_version", return_value="1.1.4"):
            res2 = au.check_latest_release()
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["latest_version"], "2.0.0-rc1")
        self.assertTrue(res2["update_available"])


if __name__ == "__main__":
    unittest.main()
