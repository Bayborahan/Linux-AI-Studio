import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

import requests
from core.i18n import i18n

GITHUB_REPO = "Bayborahan/Linux-AI-Studio"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def parse_version(ver: str) -> tuple:
    """'v1.2.3' veya '1.2.3-beta' gibi sürüm metinlerini karşılaştırılabilir tamsayı demetine çevirir."""
    raw = (ver or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", raw.split("-", 1)[0])]
    return tuple(nums) if nums else (0, 0, 0)


def is_newer_version(latest: str, current: str) -> bool:
    a = list(parse_version(latest))
    b = list(parse_version(current))
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    return tuple(a) > tuple(b)


def get_current_version() -> str:
    """Kurulu uygulamanın sürümünü (git tag / VERSION dosyası -> dpkg/rpm) sırasıyla okur."""
    file_ver = ""
    ver_file = PROJECT_ROOT / "VERSION"
    if ver_file.is_file():
        try:
            file_ver = ver_file.read_text(encoding="utf-8").strip().lstrip("vV")
        except Exception:
            file_ver = ""

    git_ver = ""
    if os.access(PROJECT_ROOT, os.W_OK) and (PROJECT_ROOT / ".git").exists() and shutil.which("git"):
        try:
            r = subprocess.run(
                ["git", "-C", str(PROJECT_ROOT), "describe", "--tags", "--abbrev=0"],
                capture_output=True, text=True, timeout=3
            )
            if r.returncode == 0 and r.stdout.strip():
                git_ver = r.stdout.strip().lstrip("vV")
        except Exception:
            pass

    if git_ver and file_ver:
        return git_ver if is_newer_version(git_ver, file_ver) else file_ver
    if file_ver:
        return file_ver
    if git_ver:
        return git_ver

    if not os.access(PROJECT_ROOT, os.W_OK):
        if shutil.which("dpkg-query"):
            try:
                r = subprocess.run(
                    ["dpkg-query", "-W", "-f=${Version}", "linux-ai-studio"],
                    capture_output=True, text=True, timeout=3
                )
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip().split("-")[0].lstrip("vV")
            except Exception:
                pass
        if shutil.which("rpm"):
            try:
                r = subprocess.run(
                    ["rpm", "-q", "--qf", "%{VERSION}", "linux-ai-studio"],
                    capture_output=True, text=True, timeout=3
                )
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip().lstrip("vV")
            except Exception:
                pass

    return "1.0.0"


def detect_install_mode() -> str:
    """Kurulum türünü tespit eder: 'git', 'deb', 'rpm' veya 'manual'."""
    if os.access(PROJECT_ROOT, os.W_OK) and (PROJECT_ROOT / ".git").exists():
        return "git"

    if shutil.which("dpkg-query"):
        try:
            r = subprocess.run(
                ["dpkg-query", "-W", "-f=${Status}", "linux-ai-studio"],
                capture_output=True, text=True, timeout=3
            )
            if r.returncode == 0 and "installed" in r.stdout:
                return "deb"
        except Exception:
            pass

    if shutil.which("rpm"):
        try:
            r = subprocess.run(
                ["rpm", "-q", "linux-ai-studio"],
                capture_output=True, text=True, timeout=3
            )
            if r.returncode == 0:
                return "rpm"
        except Exception:
            pass

    return "manual"


def check_latest_release(timeout: int = 8) -> dict:
    """GitHub Releases API üzerinden en son sürümü kontrol eder."""
    current = get_current_version()
    mode = detect_install_mode()
    base = {
        "ok": False,
        "current_version": current,
        "latest_version": current,
        "tag_name": f"v{current}",
        "update_available": False,
        "install_mode": mode,
        "release_name": "",
        "release_notes": "",
        "html_url": RELEASES_PAGE_URL,
        "published_at": "",
        "deb_url": "",
        "deb_name": "",
        "rpm_url": "",
        "rpm_name": "",
        "error": "",
    }
    try:
        resp = requests.get(
            RELEASES_API_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"Linux-AI-Studio/{current}",
            },
            timeout=timeout,
        )
        if resp.status_code == 404:
            base["error"] = i18n.tr("logs.updater.no_release")
            return base
        resp.raise_for_status()
        data = resp.json()

        tag = (data.get("tag_name") or "").strip()
        latest = tag.lstrip("vV") or current

        deb_url = deb_name = rpm_url = rpm_name = ""
        for asset in data.get("assets") or []:
            aname = (asset.get("name") or "").strip()
            aurl = (asset.get("browser_download_url") or "").strip()
            if aname.endswith(".deb") and not deb_url:
                deb_url, deb_name = aurl, aname
            elif aname.endswith(".rpm") and not rpm_url:
                rpm_url, rpm_name = aurl, aname

        base.update({
            "ok": True,
            "latest_version": latest,
            "tag_name": tag or f"v{latest}",
            "update_available": is_newer_version(latest, current),
            "release_name": (data.get("name") or tag or f"v{latest}").strip(),
            "release_notes": (data.get("body") or "").strip(),
            "html_url": (data.get("html_url") or RELEASES_PAGE_URL).strip(),
            "published_at": (data.get("published_at") or "").strip(),
            "deb_url": deb_url,
            "deb_name": deb_name,
            "rpm_url": rpm_url,
            "rpm_name": rpm_name,
        })
        return base
    except Exception as e:
        base["error"] = str(e)
        return base


def _download_asset(
    url: str,
    dest_path: Path,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple:
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    try:
        if log_cb:
            log_cb(i18n.tr("logs.updater.downloading", url=url))
        with requests.get(
            url,
            stream=True,
            timeout=30,
            headers={"User-Agent": f"Linux-AI-Studio/{get_current_version()}"},
        ) as r:
            r.raise_for_status()
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            with open(tmp_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if cancel_check and cancel_check():
                        tmp_path.unlink(missing_ok=True)
                        return False, i18n.tr("logs.updater.cancelled")
                    if not chunk:
                        continue
                    f.write(chunk)
                    done += len(chunk)
                    if progress_cb and total > 0:
                        pct = min(65, max(5, int((done / total) * 65)))
                        mb_done = done / (1024 * 1024)
                        mb_tot = total / (1024 * 1024)
                        progress_cb(pct, i18n.tr("logs.updater.downloading_mb", done=f"{mb_done:.1f}", total=f"{mb_tot:.1f}"))
        tmp_path.replace(dest_path)
        return True, str(dest_path)
    except Exception as e:
        tmp_path.unlink(missing_ok=True)
        return False, i18n.tr("logs.updater.download_err", err=e)


def _run_stream_cmd(
    cmd: list,
    log_cb: Optional[Callable[[str], None]] = None,
    cwd: Optional[Path] = None,
) -> tuple:
    if log_cb:
        log_cb("$ " + " ".join(cmd))
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        out_lines = []
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.rstrip()
            if s:
                out_lines.append(s)
                if log_cb:
                    log_cb(s)
        rc = proc.wait()
        if rc == 0:
            return True, i18n.tr("logs.updater.done")
        tail = out_lines[-1] if out_lines else i18n.tr("logs.updater.exit_code", code=rc)
        return False, tail
    except Exception as e:
        return False, str(e)


def install_release_update(
    release_info: dict,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple:
    """Kurulum türüne göre yeni sürümü indirir ve kurar."""
    mode = release_info.get("install_mode") or detect_install_mode()

    if mode == "git":
        if progress_cb:
            progress_cb(25, i18n.tr("logs.updater.git_pulling"))
        ok, msg = _run_stream_cmd(["git", "-C", str(PROJECT_ROOT), "pull", "--ff-only"], log_cb=log_cb)
        if not ok:
            return False, i18n.tr("logs.updater.git_pull_err", msg=msg)
        req = PROJECT_ROOT / "requirements.txt"
        if req.is_file():
            if progress_cb:
                progress_cb(75, i18n.tr("logs.updater.pip_updating"))
            _run_stream_cmd([sys.executable, "-m", "pip", "install", "-r", str(req)], log_cb=log_cb)
        if progress_cb:
            progress_cb(100, i18n.tr("logs.updater.update_done"))
        return True, i18n.tr("logs.updater.source_updated")

    if mode == "deb":
        url = release_info.get("deb_url") or ""
        name = release_info.get("deb_name") or f"linux-ai-studio_{release_info.get('latest_version', 'latest')}_amd64.deb"
        if not url:
            return False, i18n.tr("logs.updater.no_deb")
        if not shutil.which("pkexec"):
            return False, i18n.tr("logs.updater.no_pkexec")

        pkg_path = Path(tempfile.gettempdir()) / name
        ok, res = _download_asset(url, pkg_path, progress_cb=progress_cb, log_cb=log_cb, cancel_check=cancel_check)
        if not ok:
            return False, res

        if progress_cb:
            progress_cb(75, i18n.tr("logs.updater.installing_deb"))
        if shutil.which("apt-get"):
            cmd = ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--allow-downgrades", str(pkg_path.resolve())]
        else:
            cmd = ["pkexec", "dpkg", "-i", str(pkg_path.resolve())]
        ok, msg = _run_stream_cmd(cmd, log_cb=log_cb)
        pkg_path.unlink(missing_ok=True)
        if not ok:
            return False, i18n.tr("logs.updater.deb_failed", msg=msg)
        if progress_cb:
            progress_cb(100, i18n.tr("logs.updater.new_version_installed"))
        return True, i18n.tr("logs.updater.version_installed_ok", ver=release_info.get("latest_version", ""))

    if mode == "rpm":
        url = release_info.get("rpm_url") or ""
        name = release_info.get("rpm_name") or f"linux-ai-studio-{release_info.get('latest_version', 'latest')}.x86_64.rpm"
        if not url:
            return False, i18n.tr("logs.updater.no_rpm")
        if not shutil.which("pkexec"):
            return False, i18n.tr("logs.updater.no_pkexec")

        pkg_path = Path(tempfile.gettempdir()) / name
        ok, res = _download_asset(url, pkg_path, progress_cb=progress_cb, log_cb=log_cb, cancel_check=cancel_check)
        if not ok:
            return False, res

        if progress_cb:
            progress_cb(75, i18n.tr("logs.updater.installing_rpm"))
        if shutil.which("dnf"):
            cmd = ["pkexec", "dnf", "install", "-y", str(pkg_path.resolve())]
        elif shutil.which("zypper"):
            cmd = ["pkexec", "zypper", "--non-interactive", "install", "--allow-unsigned-rpm", str(pkg_path.resolve())]
        else:
            cmd = ["pkexec", "rpm", "-Uvh", str(pkg_path.resolve())]
        ok, msg = _run_stream_cmd(cmd, log_cb=log_cb)
        pkg_path.unlink(missing_ok=True)
        if not ok:
            return False, i18n.tr("logs.updater.rpm_failed", msg=msg)
        if progress_cb:
            progress_cb(100, i18n.tr("logs.updater.new_version_installed"))
        return True, i18n.tr("logs.updater.version_installed_ok", ver=release_info.get("latest_version", ""))

    return False, i18n.tr("logs.updater.unsupported_type")


def relaunch_application():
    """Güncellenen uygulamayı yeni süreçte başlatır."""
    mode = detect_install_mode()
    if mode in ("deb", "rpm") and Path("/usr/bin/linux-ai-studio").exists():
        cmd = ["/usr/bin/linux-ai-studio"]
    else:
        cmd = [str(PROJECT_ROOT / "run.sh")]
    subprocess.Popen(cmd, start_new_session=True)
