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
RELEASES_LIST_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=10"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
RELEASES_LATEST_WEB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _get_github_token() -> str:
    env_tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    try:
        from core.config_manager import ConfigManager
        return str(ConfigManager().get("github_token", "") or "").strip()
    except Exception:
        return ""


def _build_gh_headers(current_ver: str, use_token: bool = True, accept: str = "application/vnd.github+json") -> dict:
    h = {
        "Accept": accept,
        "User-Agent": f"Linux-AI-Studio/{current_ver}",
    }
    if use_token:
        tok = _get_github_token()
        if tok:
            h["Authorization"] = f"Bearer {tok}"
    return h


def _safe_verify_arg():
    """Gömülü Python çalışma zamanında bozuk SSL_CERT_FILE olsa bile certifi CA paketini güvenle kullanır."""
    try:
        import certifi
        ca = certifi.where()
        if ca and os.path.isfile(ca):
            return ca
    except Exception:
        pass
    return True


def _extract_release_assets(assets: list) -> tuple:
    deb_url = deb_name = rpm_url = rpm_name = ""
    for asset in assets or []:
        aname = (asset.get("name") or "").strip()
        aurl = (asset.get("browser_download_url") or "").strip()
        if aname.endswith(".deb") and not deb_url:
            deb_url, deb_name = aurl, aname
        elif aname.endswith(".rpm") and not rpm_url:
            rpm_url, rpm_name = aurl, aname
    return deb_url, deb_name, rpm_url, rpm_name


def _populate_release_from_api_dict(base: dict, data: dict, current: str) -> dict:
    tag = (data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current
    deb_url, deb_name, rpm_url, rpm_name = _extract_release_assets(data.get("assets") or [])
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
        "error": "",
    })
    return base


def _check_latest_release_via_web(base: dict, current: str, timeout: int = 8) -> Optional[dict]:
    """
    GitHub API hız sınırına (403) takıldığında API kotasından tamamen bağımsız olarak
    github.com/<repo>/releases/latest yönlendirmesini ve expanded_assets sayfasını okur.
    """
    verify = _safe_verify_arg()
    ua_headers = {"User-Agent": f"Linux-AI-Studio/{current}"}
    try:
        r = requests.get(
            RELEASES_LATEST_WEB_URL,
            headers=ua_headers,
            allow_redirects=False,
            timeout=timeout,
            verify=verify,
        )
        loc = (r.headers.get("Location") or "").strip()
        if r.status_code in (301, 302, 303, 307, 308) and "/releases/tag/" in loc:
            tag = loc.rsplit("/releases/tag/", 1)[-1].split("?", 1)[0].strip()
            if not tag:
                return None
            latest = tag.lstrip("vV") or current
            deb_url = deb_name = rpm_url = rpm_name = ""
            release_notes = ""
            tag_page_url = loc if loc.startswith("http") else f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}"

            def _scan_asset_links(html_text: str):
                nonlocal deb_url, deb_name, rpm_url, rpm_name
                for m in re.finditer(
                    r'href="((?:https://github\.com)?/[^"\s]+/releases/download/[^"\s]+)"',
                    html_text or "",
                ):
                    raw_href = m.group(1)
                    full_u = raw_href if raw_href.startswith("http") else ("https://github.com" + raw_href)
                    fname = full_u.rsplit("/", 1)[-1].split("?", 1)[0]
                    if fname.endswith(".deb") and not deb_url:
                        deb_url, deb_name = full_u, fname
                    elif fname.endswith(".rpm") and not rpm_url:
                        rpm_url, rpm_name = full_u, fname

            for asset_page in (
                f"https://github.com/{GITHUB_REPO}/releases/expanded_assets/{tag}",
                tag_page_url,
            ):
                try:
                    r_p = requests.get(asset_page, headers=ua_headers, timeout=timeout, verify=verify)
                    if r_p.status_code == 200:
                        _scan_asset_links(r_p.text)
                        if not release_notes and asset_page == tag_page_url:
                            m_body = re.search(
                                r'<div[^>]+class="[^"]*markdown-body[^"]*"[^>]*>(.*?)</div>',
                                r_p.text,
                                flags=re.DOTALL,
                            )
                            if m_body:
                                clean_txt = re.sub(r"<[^>]+>", " ", m_body.group(1))
                                release_notes = re.sub(r"\s+", " ", clean_txt).strip()[:2000]
                except Exception:
                    pass
                if deb_url and rpm_url:
                    break

            # HTML kazıma bulamazsa standart paket adlarını HEAD ile doğrula
            dl_base = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}"
            if not deb_url:
                cand_deb_name = f"linux-ai-studio_{latest}_amd64.deb"
                cand_deb_url = f"{dl_base}/{cand_deb_name}"
                try:
                    rh = requests.head(cand_deb_url, headers=ua_headers, allow_redirects=True, timeout=timeout, verify=verify)
                    if rh.status_code == 200:
                        deb_url, deb_name = cand_deb_url, cand_deb_name
                except Exception:
                    pass
            if not rpm_url:
                for cand_rpm_name in (
                    f"linux-ai-studio-{latest}-1.x86_64.rpm",
                    f"linux-ai-studio-{latest}.x86_64.rpm",
                ):
                    cand_rpm_url = f"{dl_base}/{cand_rpm_name}"
                    try:
                        rh = requests.head(cand_rpm_url, headers=ua_headers, allow_redirects=True, timeout=timeout, verify=verify)
                        if rh.status_code == 200:
                            rpm_url, rpm_name = cand_rpm_url, cand_rpm_name
                            break
                    except Exception:
                        pass

            base.update({
                "ok": True,
                "latest_version": latest,
                "tag_name": tag,
                "update_available": is_newer_version(latest, current),
                "release_name": tag,
                "release_notes": release_notes,
                "html_url": tag_page_url,
                "published_at": "",
                "deb_url": deb_url,
                "deb_name": deb_name,
                "rpm_url": rpm_url,
                "rpm_name": rpm_name,
                "error": "",
            })
            return base
    except Exception:
        return None
    return None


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
    """
    Kurulu uygulamanın sürümünü dinamik olarak okur (sabit depo VERSION dosyası gerekmez):
      1) Git deposunda en güncel git etiketi (vX.Y.Z)
      2) CI tarafından .deb/.rpm paketine gömülen çalışma zamanı VERSION dosyası
      3) Sistem paket yöneticisi (dpkg / rpm)
    """
    git_ver = ""
    if (PROJECT_ROOT / ".git").exists() and shutil.which("git"):
        try:
            r = subprocess.run(
                ["git", "-C", str(PROJECT_ROOT), "describe", "--tags", "--match", "v[0-9]*", "--abbrev=0"],
                capture_output=True, text=True, timeout=3
            )
            if r.returncode == 0 and r.stdout.strip():
                git_ver = r.stdout.strip().lstrip("vV")
        except Exception:
            pass
        if not git_ver:
            try:
                r2 = subprocess.run(
                    ["git", "-C", str(PROJECT_ROOT), "tag", "--list", "--sort=-v:refname"],
                    capture_output=True, text=True, timeout=3
                )
                if r2.returncode == 0 and r2.stdout.strip():
                    for line in r2.stdout.splitlines():
                        cand = line.strip()
                        if re.match(r"^[vV]?\d+\.\d+", cand):
                            git_ver = cand.lstrip("vV")
                            break
            except Exception:
                pass
    if not git_ver:
        ref_name = (os.environ.get("GITHUB_REF_NAME") or "").strip()
        if re.match(r"^[vV]?\d+\.\d+", ref_name):
            git_ver = ref_name.lstrip("vV")

    file_ver = ""
    ver_file = PROJECT_ROOT / "VERSION"
    if ver_file.is_file():
        try:
            file_ver = ver_file.read_text(encoding="utf-8").strip().lstrip("vV")
        except Exception:
            file_ver = ""

    if git_ver and file_ver:
        return git_ver if is_newer_version(git_ver, file_ver) else file_ver
    if git_ver:
        return git_ver
    if file_ver:
        return file_ver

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

    return "0.0.0"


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
    """
    GitHub Releases üzerinden en son sürümü 4 katmanlı yedekli olarak kontrol eder:
      1) /releases/latest (varsa GitHub Token ile; 401 ise tokensiz tekrar dener)
      2) /releases?per_page=10 (Pre-release veya latest işaretsiz sürümler için)
      3) github.com/.../releases/latest web yönlendirmesi + expanded_assets (403 rate-limit bağışık!)
    """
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
    verify = _safe_verify_arg()

    def _gh_get(url: str):
        headers = _build_gh_headers(current, use_token=True)
        r = requests.get(url, headers=headers, timeout=timeout, verify=verify)
        # Geçersiz/süresi dolmuş kayıtlı GitHub token varsa tokensiz yeniden dene
        if r.status_code == 401 and "Authorization" in headers:
            r = requests.get(url, headers=_build_gh_headers(current, use_token=False), timeout=timeout, verify=verify)
        return r

    try:
        # 1) Standart /releases/latest
        resp = _gh_get(RELEASES_API_URL)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and data.get("tag_name"):
                return _populate_release_from_api_dict(base, data, current)

        # 2) 404 ise (örn. en son sürüm Pre-release ise) tüm yayınlanmış sürümleri tara
        if resp.status_code == 404:
            resp_list = _gh_get(RELEASES_LIST_API_URL)
            if resp_list.status_code == 200:
                items = [
                    it for it in (resp_list.json() or [])
                    if isinstance(it, dict) and not it.get("draft") and (it.get("tag_name") or "").strip()
                ]
                if items:
                    best = max(items, key=lambda it: parse_version(it.get("tag_name") or ""))
                    return _populate_release_from_api_dict(base, best, current)

            # Gizli depo veya API 404 durumunda web yönlendirmesini de dene
            web_res = _check_latest_release_via_web(base, current, timeout=timeout)
            if web_res is not None:
                return web_res
            base["error"] = i18n.tr("logs.updater.no_release")
            return base

        # 3) 403 / 429 GitHub API hız sınırı -> API kotasız web yönlendirmesi!
        if resp.status_code in (403, 429):
            web_res = _check_latest_release_via_web(base, current, timeout=timeout)
            if web_res is not None:
                return web_res
            base["error"] = i18n.pick(
                "GitHub API istek sınırı aşıldı (HTTP 403). Ayarlar -> Motor Yönetimi'nden ücretsiz GitHub Token ekleyebilir veya biraz sonra tekrar deneyebilirsiniz.",
                "GitHub API rate limit exceeded (HTTP 403). Add a free GitHub Token in Settings -> Engine Management or try again later.",
            )
            return base

        resp.raise_for_status()
        return _populate_release_from_api_dict(base, resp.json(), current)
    except Exception as e:
        web_res = _check_latest_release_via_web(base, current, timeout=timeout)
        if web_res is not None:
            return web_res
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
            headers=_build_gh_headers(get_current_version(), use_token=True, accept="application/octet-stream"),
            verify=_safe_verify_arg(),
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
