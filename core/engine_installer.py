import os
import sys
import json
import stat
import time
import shutil
import tarfile
import zipfile
import tempfile
import threading
import subprocess
from pathlib import Path
import requests
from core.i18n import i18n

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def get_engines_root() -> Path:
    """Yazılabilir motor kök dizini: geliştirme klasöründe ./engines, /opt kurulumunda ~/.local/share/linux-ai-studio/engines."""
    local_eng = PROJECT_ROOT / "engines"
    if os.access(PROJECT_ROOT, os.W_OK) or (local_eng.is_dir() and os.access(local_eng, os.W_OK)):
        return local_eng
    user_eng = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "linux-ai-studio" / "engines"
    user_eng.mkdir(parents=True, exist_ok=True)
    return user_eng


def get_versions_file() -> Path:
    """Yazılabilir motor sürüm kayıt dosyası."""
    if os.access(PROJECT_ROOT, os.W_OK):
        return PROJECT_ROOT / "config" / "engine_versions.json"
    cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "linux_ai_studio"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "engine_versions.json"


def get_music_repos_file() -> Path:
    """Müzik motoru depo şablon dosyası (önce paket içi şablon, sonra kullanıcı dizini)."""
    bundled = PROJECT_ROOT / "engines" / "Music_TTS" / "repos.json"
    if bundled.is_file():
        return bundled
    return get_engines_root() / "Music_TTS" / "repos.json"


ENGINES_ROOT = get_engines_root()
VERSIONS_FILE = get_versions_file()
MUSIC_REPOS_FILE = get_music_repos_file()

ALL_BACKENDS = ("cpu", "vulkan", "cuda")


def _sub_check_paths(base_rel: str, bins: tuple) -> list:
    paths = []
    for b in ("vulkan", "cuda", "cpu"):
        for bn in bins:
            paths.append(f"{base_rel}/{b}/{bn}")
    return paths


ENGINES_CATALOG = {
    "llama_cpp": {
        "name": "llama.cpp (LLM — CPU / Vulkan / CUDA)",
        "desc": "ggml-org/llama.cpp yerel C++ ikilileri (llama-server, llama-cli + libggml*.so).",
        "repo": "ggml-org/llama.cpp",
        "kind": "llama_release",
        "check_any": _sub_check_paths("engines/LLM", ("llama-server",))
    },
    "sd_cpp": {
        "name": "stable-diffusion.cpp (Görsel — CPU / Vulkan / CUDA)",
        "desc": "leejet/stable-diffusion.cpp yerel C++ ikilileri (Flux, Qwen-Image, Z-Image, SDXL).",
        "repo": "leejet/stable-diffusion.cpp",
        "kind": "sd_release",
        "check_any": _sub_check_paths("engines/Photo", ("sd-cli", "sd"))
    },
    "video_sd": {
        "name": "sd.cpp Video Engine (Wan 2.1/2.2, LTX-2.3/2.5, HunyuanVideo 1.5, MiniMax-H3)",
        "desc": "leejet/stable-diffusion.cpp çoklu backend video motoru (T2V, I2V, VACE, Upscale).",
        "repo": "leejet/stable-diffusion.cpp",
        "kind": "video_sd_release",
        "target_dir": "engines/Video/sd_video",
        "check_any": _sub_check_paths("engines/Video/sd_video", ("sd-cli", "sd"))
    },
    "video_ltx": {
        "name": "ltx.cpp Native (LTX-Video 2.3 GGML / Audio+Video)",
        "desc": "audiohacking/ltx.cpp — Saf C++17 LTX-2.3 T2V, I2V, Keyframe & AV motoru (CPU/Vulkan/CUDA).",
        "repo": "audiohacking/ltx.cpp",
        "kind": "video_ltx_cmake",
        "target_dir": "engines/Video/ltx_cpp",
        "check_any": _sub_check_paths("engines/Video/ltx_cpp", ("ltx-generate", "ltx-cli", "ltx"))
    },
    "cortiq": {
        "name": "Cortiq CMF Runtime (infosave2007/cmf — Tek Dosya Multimodal)",
        "desc": "Tek .cmf dosyasıyla LLM, Görsel ve Video çalıştıran bağımsız Rust ikilisi.",
        "repo": "infosave2007/cmf",
        "kind": "cortiq_release",
        "check_any": ["engines/Cortiq/cortiq"]
    },
    "ace_music": {
        "name": "ACE Music V1 Flash Native (CPU / Vulkan / CUDA)",
        "desc": "ServeurpersoCom/acemusic.cpp — Saf C++/GGML (am-server, am-synth, am-plan, am-transcribe).",
        "repo": "ServeurpersoCom/acemusic.cpp",
        "kind": "native_music",
        "target_dir": "engines/Music_TTS/ace_music",
        "check_any": _sub_check_paths("engines/Music_TTS/ace_music", ("am-server", "am-synth", "am-plan"))
    },
    "ace_step": {
        "name": "ACE-Step 1.5 Native (CPU / Vulkan / CUDA)",
        "desc": "ServeurpersoCom/acestep.cpp — Saf C++/GGML (ace-server, ace-synth, ace-lm).",
        "repo": "ServeurpersoCom/acestep.cpp",
        "kind": "native_music",
        "target_dir": "engines/Music_TTS/ace_step",
        "check_any": _sub_check_paths("engines/Music_TTS/ace_step", ("ace-server", "ace-synth", "ace-lm"))
    },
    "yue2": {
        "name": "YuE 2 Native (CPU / Vulkan / CUDA)",
        "desc": "ServeurpersoCom/yue2.cpp — Saf C++/GGML (yue-server, yue-synth, yue-plan).",
        "repo": "ServeurpersoCom/yue2.cpp",
        "kind": "native_music",
        "target_dir": "engines/Music_TTS/yue2",
        "check_any": _sub_check_paths("engines/Music_TTS/yue2", ("yue-server", "yue-synth", "yue-plan"))
    },
    "minimax_music": {
        "name": "MiniMax Music 3 Native (CPU / Vulkan / CUDA)",
        "desc": "ServeurpersoCom/minimaxmusic.cpp — Saf C++/GGML (mm-server, mm-synth).",
        "repo": "ServeurpersoCom/minimaxmusic.cpp",
        "kind": "native_music",
        "target_dir": "engines/Music_TTS/minimax_music",
        "check_any": _sub_check_paths("engines/Music_TTS/minimax_music", ("mm-server", "mm-synth"))
    },
    "levo2": {
        "name": "LeVo 2 Native (CPU / Vulkan / CUDA)",
        "desc": "ckadirt/LeVo2.cpp — Saf C++/GGML (levo-cantor, levo-cli, levo-render).",
        "repo": "ckadirt/LeVo2.cpp",
        "kind": "native_music",
        "target_dir": "engines/Music_TTS/levo2",
        "check_any": _sub_check_paths("engines/Music_TTS/levo2", ("levo-cantor", "levo-cli", "levo-render"))
    },
    "heartmula": {
        "name": "audio.cpp & HeartMuLa Native (CPU / Vulkan / CUDA)",
        "desc": "0xShug0/audio.cpp — HeartMuLa 3B + 100+ TTS/STT/Müzik C++/GGML motoru.",
        "repo": "0xShug0/audio.cpp",
        "kind": "native_music",
        "target_dir": "engines/Music_TTS/heartmula",
        "check_any": _sub_check_paths("engines/Music_TTS/heartmula", ("audiocpp_cli", "mula-cli"))
    },
    "whisper_cpp": {
        "name": "whisper.cpp (Jarvis Sesli Sohbet & Transkript — CPU / Vulkan / CUDA)",
        "desc": "ggml-org/whisper.cpp yerel C++ ses tanıma motoru (whisper-cli + ggml-small çok dilli TR/EN model).",
        "repo": "ggml-org/whisper.cpp",
        "kind": "whisper_cmake",
        "target_dir": "engines/Whisper",
        "check_any": _sub_check_paths("engines/Whisper", ("whisper-cli", "whisper-server"))
    },
}

MUSIC_ENGINE_IDS = ("ace_music", "ace_step", "yue2", "minimax_music", "levo2", "heartmula")
VIDEO_ENGINE_IDS = ("video_sd", "video_ltx")


_GH_CACHE_LOCK = threading.Lock()
_GH_RELEASES_CACHE = {}   # (repo, per_page) -> (monotonic_ts, list)
_GH_COMMIT_CACHE = {}     # repo -> (monotonic_ts, sha)
_GH_CACHE_TTL = 300.0

_PRIVILEGE_PROMPTER = None  # callable(packages: list, pkg_mgr: str, has_pkexec: bool) -> dict
_DEP_DECLINED_TS = 0.0      # Kullanıcı iptal ederse 90 sn boyunca tekrar sorma


def clear_github_cache():
    """GitHub API sürüm/commit önbelleğini temizler (ör. yeni token girildiğinde)."""
    with _GH_CACHE_LOCK:
        _GH_RELEASES_CACHE.clear()
        _GH_COMMIT_CACHE.clear()


def register_privilege_prompter(callback):
    """GUI (PyQt6) tarafının eksik sistem paketleri için şifre/yetkilendirme diyaloğu açmasını sağlar."""
    global _PRIVILEGE_PROMPTER
    _PRIVILEGE_PROMPTER = callback


def reset_dependency_prompt_state():
    """Yeni bir kullanıcı kurulum isteğinde önceki 'iptal edildi' soğumasını sıfırlar."""
    global _DEP_DECLINED_TS
    _DEP_DECLINED_TS = 0.0


def _get_configured_github_token() -> str:
    env_tok = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    try:
        from core.config_manager import ConfigManager
        return str(ConfigManager().get("github_token", "") or "").strip()
    except Exception:
        return ""


def _gh_headers():
    h = {"Accept": "application/vnd.github+json", "User-Agent": "Linux-AI-Studio"}
    tok = _get_configured_github_token()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


# ---------------------------------------------------------------------------
# Otomatik Sistem Derleme Bağımlılık Kurucusu (cmake, g++, glslc, vulkan, cargo)
# ---------------------------------------------------------------------------
_DISTRO_PKG_MAP = {
    "apt": {
        "git": ["git"],
        "cmake": ["cmake"],
        "cxx": ["g++"],
        "glslc": ["glslc"],
        "vulkan_dev": ["libvulkan-dev"],
        "spirv_headers": ["spirv-headers"],
        "cuda_toolkit": ["nvidia-cuda-toolkit"],
        "cargo": ["cargo"],
    },
    "dnf": {
        "git": ["git"],
        "cmake": ["cmake"],
        "cxx": ["gcc-c++"],
        "glslc": ["glslc"],
        "vulkan_dev": ["vulkan-headers", "vulkan-loader-devel"],
        "spirv_headers": ["spirv-headers-devel"],
        "cargo": ["cargo"],
    },
    "pacman": {
        "git": ["git"],
        "cmake": ["cmake"],
        "cxx": ["gcc"],
        "glslc": ["shaderc"],
        "vulkan_dev": ["vulkan-headers"],
        "spirv_headers": ["spirv-headers"],
        "cuda_toolkit": ["cuda"],
        "cargo": ["rust"],
    },
    "zypper": {
        "git": ["git"],
        "cmake": ["cmake"],
        "cxx": ["gcc-c++"],
        "glslc": ["shaderc"],
        "vulkan_dev": ["vulkan-devel"],
        "spirv_headers": ["spirv-headers"],
        "cargo": ["cargo"],
    },
}


def _find_nvcc() -> str:
    """Sistemdeki CUDA derleyicisini (nvcc) PATH ve standart /usr/local/cuda / /opt/cuda yollarında arar."""
    hit = shutil.which("nvcc")
    if hit:
        return hit
    cands = []
    for env_k in ("CUDA_HOME", "CUDA_PATH"):
        v = (os.environ.get(env_k) or "").strip()
        if v:
            cands.append(Path(v) / "bin" / "nvcc")
    cands.extend([
        Path("/usr/local/cuda/bin/nvcc"),
        Path("/opt/cuda/bin/nvcc"),
    ])
    for ver_dir in sorted(Path("/usr/local").glob("cuda-*"), reverse=True):
        cands.append(ver_dir / "bin" / "nvcc")
    for p in cands:
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return ""


def _cuda_lib_dirs() -> list:
    """CUDA çalışma zamanı kütüphane (lib64) yollarını döndürür."""
    cands = []
    nvcc = _find_nvcc()
    if nvcc:
        root = Path(nvcc).resolve().parent.parent
        cands.extend([root / "lib64", root / "lib", root / "targets" / "x86_64-linux" / "lib"])
    for env_k in ("CUDA_HOME", "CUDA_PATH"):
        v = (os.environ.get(env_k) or "").strip()
        if v:
            cands.extend([Path(v) / "lib64", Path(v) / "lib"])
    cands.extend([Path("/usr/local/cuda/lib64"), Path("/opt/cuda/lib64")])
    for ver_dir in sorted(Path("/usr/local").glob("cuda-*"), reverse=True):
        cands.append(ver_dir / "lib64")
    out, seen = [], set()
    for p in cands:
        try:
            rp = str(p.resolve()) if p.exists() else ""
        except Exception:
            rp = ""
        if rp and os.path.isdir(rp) and rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def _find_spirv_headers_dir() -> str:
    """CMake find_package(SPIRV-Headers CONFIG) için SPIRV-HeadersConfig.cmake dizinini bulur."""
    cands = []
    vk_sdk = (os.environ.get("VULKAN_SDK") or "").strip()
    if vk_sdk:
        cands.append(Path(vk_sdk) / "share" / "cmake" / "SPIRV-Headers")
        cands.append(Path(vk_sdk) / "lib" / "cmake" / "SPIRV-Headers")
    local_dep = get_engines_root() / ".build_deps" / "spirv-headers"
    cands.extend([
        Path("/usr/share/cmake/SPIRV-Headers"),
        Path("/usr/lib/cmake/SPIRV-Headers"),
        Path("/usr/lib64/cmake/SPIRV-Headers"),
        Path("/usr/lib/x86_64-linux-gnu/cmake/SPIRV-Headers"),
        Path("/usr/local/share/cmake/SPIRV-Headers"),
        local_dep / "share" / "cmake" / "SPIRV-Headers",
        local_dep / "lib" / "cmake" / "SPIRV-Headers",
    ])
    for d in cands:
        if (d / "SPIRV-HeadersConfig.cmake").is_file() or (d / "spirv-headers-config.cmake").is_file():
            return str(d)
    return ""


def _has_spirv_headers() -> bool:
    return bool(_find_spirv_headers_dir())


def _ensure_spirv_headers_prefix(log_cb=print) -> str:
    """
    Sistemde spirv-headers paketi yoksa (ör. kullanıcı sudo adımını atladıysa veya dağıtımda paket eskiyse)
    KhronosGroup/SPIRV-Headers başlıklarını sudo gerektirmeden engines/.build_deps/spirv-headers altına kurar.
    """
    existing = _find_spirv_headers_dir()
    if existing:
        return existing
    if not (shutil.which("git") and shutil.which("cmake")):
        return ""
    prefix = get_engines_root() / ".build_deps" / "spirv-headers"
    try:
        prefix.mkdir(parents=True, exist_ok=True)
        if callable(log_cb):
            log_cb(i18n.pick(
                ">>> [Vulkan] SPIRV-Headers sistemde bulunamadı; başlık dosyaları yerel önbelleğe kuruluyor (sudo gerekmez)...",
                ">>> [Vulkan] SPIRV-Headers not found on system; installing header-only package to local cache (no sudo needed)...",
            ))
        with tempfile.TemporaryDirectory(prefix="spirv_hdrs_") as tmp:
            src = Path(tmp) / "src"
            bld = Path(tmp) / "bld"
            subprocess.run(
                ["git", "clone", "--depth", "1", "https://github.com/KhronosGroup/SPIRV-Headers.git", str(src)],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            subprocess.run(
                ["cmake", "-S", str(src), "-B", str(bld), f"-DCMAKE_INSTALL_PREFIX={prefix}"],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            subprocess.run(
                ["cmake", "--install", str(bld)],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        found = _find_spirv_headers_dir()
        if found and callable(log_cb):
            log_cb(i18n.pick(
                f"[✓] SPIRV-Headers yerel önbelleğe kuruldu: {found}",
                f"[✓] SPIRV-Headers installed to local cache: {found}",
            ))
        return found
    except Exception as e:
        if callable(log_cb):
            log_cb(f"[!] SPIRV-Headers yerel kurulumu başarısız: {e}")
        return ""


def _build_env_for_backend(backend: str) -> dict:
    """Derleme (CMake / Cargo) sırasında CUDA veya Vulkan araçlarının PATH ve LD_LIBRARY_PATH içinde görünmesini sağlar."""
    env = os.environ.copy()
    b = (backend or "").lower()
    if b == "cuda":
        nvcc = _find_nvcc()
        if nvcc:
            nv_bin = str(Path(nvcc).resolve().parent)
            nv_root = str(Path(nvcc).resolve().parent.parent)
            env["PATH"] = f"{nv_bin}:{env.get('PATH', '')}"
            env.setdefault("CUDA_HOME", nv_root)
            env.setdefault("CUDAToolkit_ROOT", nv_root)
        c_libs = _cuda_lib_dirs()
        if c_libs:
            existing = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = ":".join(c_libs + ([existing] if existing else []))
    return env


def _run_build_cmd(cmd: list, log_cb=print, cwd=None, env=None, label: str = ""):
    """CMake/Cargo derleme komutunu çalıştırır; hata durumunda son anlamlı hata satırlarını log_cb'ye yazar."""
    res = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if res.returncode != 0:
        out = res.stdout or ""
        lines = [ln.rstrip() for ln in out.splitlines() if ln.strip()]
        err_lines = [
            ln for ln in lines
            if any(k in ln.lower() for k in ("cmake error", "error:", "fatal error", "could not find", "undefined reference", "nvcc fatal", "failed:"))
        ]
        excerpt = (err_lines[-10:] if err_lines else lines[-12:])
        if callable(log_cb) and excerpt:
            hdr = f"[!] {label} hata detayı:" if label else "[!] Derleme hata detayı:"
            log_cb(hdr)
            for ln in excerpt:
                log_cb(f"    {ln[:220]}")
        raise subprocess.CalledProcessError(res.returncode, cmd, output=out)
    return res


def detect_package_manager() -> str:
    """Sistemdeki Linux paket yöneticisini (apt / dnf / pacman / zypper) tespit eder."""
    for name, binary in (("apt", "apt-get"), ("dnf", "dnf"), ("pacman", "pacman"), ("zypper", "zypper")):
        if shutil.which(binary):
            return name
    return ""


def get_missing_build_tools(backends=ALL_BACKENDS, need_cargo: bool = False) -> list:
    """Seçilen backend'ler ve motor türü için sistemde eksik derleme araçlarını listeler."""
    bset = {str(b).lower() for b in (backends or ())}
    missing = []
    if not shutil.which("git"):
        missing.append("git")
    if bset & {"cpu", "vulkan", "cuda", "rocm"}:
        if not shutil.which("cmake"):
            missing.append("cmake")
        if not (shutil.which("g++") or shutil.which("clang++")):
            missing.append("cxx")
    if "vulkan" in bset:
        if not (shutil.which("glslc") or Path("/usr/bin/glslc").exists()):
            missing.append("glslc")
        if not Path("/usr/include/vulkan/vulkan.h").exists():
            missing.append("vulkan_dev")
        if not _has_spirv_headers():
            missing.append("spirv_headers")
    if "cuda" in bset and shutil.which("nvidia-smi") and not _find_nvcc():
        missing.append("cuda_toolkit")
    if need_cargo:
        cargo_bin = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
        if not Path(cargo_bin).is_file():
            missing.append("cargo")
    return missing


def map_tools_to_distro_packages(missing_tools: list, pkg_mgr: str) -> list:
    """Eksik araç anahtarlarını hedef Linux dağıtımının paket adlarına çevirir."""
    table = _DISTRO_PKG_MAP.get(pkg_mgr or "", {})
    pkgs = []
    for t in (missing_tools or []):
        for p in table.get(t, []):
            if p not in pkgs:
                pkgs.append(p)
    return pkgs


def build_pkg_install_command(pkg_mgr: str, packages: list) -> list:
    """Paket yöneticisi için güvenli, shell=False kurulum komut listesini üretir."""
    pkgs = [str(p).strip() for p in (packages or []) if str(p).strip()]
    if not pkgs:
        return []
    if pkg_mgr == "apt":
        return ["apt-get", "install", "-y", *pkgs]
    if pkg_mgr == "dnf":
        return ["dnf", "install", "-y", *pkgs]
    if pkg_mgr == "pacman":
        return ["pacman", "-Sy", "--noconfirm", "--needed", *pkgs]
    if pkg_mgr == "zypper":
        return ["zypper", "--non-interactive", "install", *pkgs]
    return []


def _run_privileged_cmd(cmd: list, mode: str, password: str, log_cb, env_extra: dict = None) -> tuple:
    """Yetkili komutu pkexec, sudo -S veya doğrudan root olarak çalıştırır (parola asla loglanmaz)."""
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    if os.geteuid() == 0:
        full_cmd = list(cmd)
        stdin_data = None
    elif mode == "pkexec" and shutil.which("pkexec"):
        full_cmd = ["pkexec", *cmd]
        stdin_data = None
    elif shutil.which("sudo"):
        full_cmd = ["sudo", "-S", "-k", "-p", "", *cmd]
        stdin_data = (password or "") + "\n"
    else:
        return False, i18n.pick("Sistemde sudo veya pkexec bulunamadı.", "Neither sudo nor pkexec was found on this system.")

    try:
        proc = subprocess.Popen(
            full_cmd,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        if stdin_data is not None and proc.stdin:
            try:
                proc.stdin.write(stdin_data)
                proc.stdin.flush()
                proc.stdin.close()
            except Exception:
                pass
        lines = []
        if proc.stdout:
            for raw_ln in proc.stdout:
                ln = raw_ln.rstrip("\r\n")
                if ln:
                    lines.append(ln)
                    if callable(log_cb):
                        log_cb(f"  [pkg] {ln}")
        rc = proc.wait(timeout=600)
        tail = "\n".join(lines[-5:]) if lines else ""
        return (rc == 0), tail
    except Exception as e:
        return False, str(e)


def ensure_build_dependencies(backends=ALL_BACKENDS, need_cargo: bool = False, log_cb=print) -> tuple:
    """
    Derleme için eksik sistem araçlarını (cmake, g++, glslc, libvulkan-dev, cargo) algılar;
    GUI yetkilendirme diyaloğu (sudo parolası veya pkexec) aracılığıyla kullanıcı onayı alıp otomatik kurar.
    """
    global _DEP_DECLINED_TS
    missing_tools = get_missing_build_tools(backends=backends, need_cargo=need_cargo)
    if not missing_tools:
        return True, "OK"

    pkg_mgr = detect_package_manager()
    packages = map_tools_to_distro_packages(missing_tools, pkg_mgr)
    if not pkg_mgr or not packages:
        return False, i18n.pick(
            f"Eksik derleme araçları ({', '.join(missing_tools)}) otomatik kurulamadı: desteklenen paket yöneticisi bulunamadı.",
            f"Missing build tools ({', '.join(missing_tools)}) could not be auto-installed: unsupported package manager.",
        )

    # Kullanıcı aynı kurulum oturumunda iptal ettiyse üst üste tekrar sorma
    if (time.monotonic() - _DEP_DECLINED_TS) < 90.0:
        return False, i18n.pick("Kullanıcı sistem paketi kurulumunu iptal etti.", "System package installation cancelled by user.")

    if os.geteuid() == 0:
        auth = {"approved": True, "mode": "root", "password": ""}
    elif callable(_PRIVILEGE_PROMPTER):
        has_pkexec = bool(shutil.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))
        try:
            auth = _PRIVILEGE_PROMPTER(packages, pkg_mgr, has_pkexec) or {}
        except Exception as e:
            return False, str(e)
        if not auth.get("approved"):
            _DEP_DECLINED_TS = time.monotonic()
            if callable(log_cb):
                log_cb(i18n.pick(
                    f"[!] Eksik sistem paketleri ({', '.join(packages)}) kurulumu kullanıcı tarafından iptal edildi.",
                    f"[!] Auto-install of missing system packages ({', '.join(packages)}) was cancelled by user.",
                ))
            return False, i18n.pick("İptal edildi.", "Cancelled.")
    else:
        return False, i18n.pick(
            f"Eksik sistem paketleri: {', '.join(packages)} (kurmak için: sudo {' '.join(build_pkg_install_command(pkg_mgr, packages))})",
            f"Missing system packages: {', '.join(packages)} (install via: sudo {' '.join(build_pkg_install_command(pkg_mgr, packages))})",
        )

    mode = str(auth.get("mode") or "pkexec")
    password = str(auth.get("password") or "")
    install_cmd = build_pkg_install_command(pkg_mgr, packages)
    if callable(log_cb):
        log_cb(i18n.pick(
            f">>> Eksik derleme paketleri otomatik kuruluyor ({pkg_mgr}): {', '.join(packages)}",
            f">>> Auto-installing missing build packages ({pkg_mgr}): {', '.join(packages)}",
        ))

    env_extra = {"DEBIAN_FRONTEND": "noninteractive"} if pkg_mgr == "apt" else None
    if pkg_mgr == "apt":
        # apt önbelleği boş/eski olabileceği için tek yetkili kabuk çağrısıyla update + install yap (pkexec iki kez şifre sormasın!)
        ok, tail = _run_privileged_cmd(
            ["sh", "-c", "DEBIAN_FRONTEND=noninteractive apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -- \"$@\"", "las-pkg", *packages],
            mode=mode,
            password=password,
            log_cb=log_cb,
            env_extra=env_extra,
        )
    else:
        ok, tail = _run_privileged_cmd(install_cmd, mode=mode, password=password, log_cb=log_cb, env_extra=env_extra)

    if not ok:
        if callable(log_cb):
            log_cb(i18n.pick(
                f"[!] Sistem paketi kurulumu başarısız oldu: {tail[-180:] if tail else 'yetkilendirme/paket hatası'}",
                f"[!] System package installation failed: {tail[-180:] if tail else 'auth/package error'}",
            ))
        return False, tail or "Package install failed"

    still_missing = get_missing_build_tools(backends=backends, need_cargo=need_cargo)
    if still_missing:
        return False, i18n.pick(
            f"Paket kurulumu sonrası hâlâ eksik araçlar var: {', '.join(still_missing)}",
            f"Tools still missing after package install: {', '.join(still_missing)}",
        )
    if callable(log_cb):
        log_cb(i18n.pick(
            f"[✓] Eksik sistem paketleri kuruldu ({', '.join(packages)}), motor kurulumuna devam ediliyor!",
            f"[✓] Missing system packages installed ({', '.join(packages)}), resuming engine setup!",
        ))
    return True, "OK"


def _fetch_github_releases(repo: str, per_page: int = 12, timeout: int = 15) -> list:
    """GitHub Releases API sonucunu 5 dk bellekte önbellekleyerek 60 istek/saat hız sınırını korur."""
    if not repo:
        return []
    key = (repo.strip(), int(per_page))
    now = time.monotonic()
    with _GH_CACHE_LOCK:
        hit = _GH_RELEASES_CACHE.get(key)
        if hit and (now - hit[0]) < _GH_CACHE_TTL:
            return hit[1]
    try:
        r = requests.get(
            f"https://api.github.com/repos/{repo}/releases?per_page={int(per_page)}",
            headers=_gh_headers(),
            timeout=timeout,
        )
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list):
                with _GH_CACHE_LOCK:
                    _GH_RELEASES_CACHE[key] = (now, data)
                return data
    except Exception:
        pass
    return []


def _fetch_latest_release_tag_via_redirect(repo: str, timeout: int = 8) -> str:
    """GitHub API kotası dolduğunda (HTTP 403) sıfır kotalı /releases/latest yönlendirmesinden son etiketi okur."""
    if not repo:
        return ""
    try:
        r = requests.head(
            f"https://github.com/{repo}/releases/latest",
            headers={"User-Agent": "Linux-AI-Studio"},
            allow_redirects=False,
            timeout=timeout,
        )
        loc = r.headers.get("Location") or ""
        if "/releases/tag/" in loc:
            return loc.rsplit("/releases/tag/", 1)[-1].split("?", 1)[0].strip()
    except Exception:
        pass
    return ""


def _is_cortiq_linux_asset(name: str) -> bool:
    low = (name or "").lower()
    bad_tokens = (
        "win", "macos", "osx", "darwin", "apple", "android", "ios",
        "arm64", "aarch64", "armv", "s390x", "ppc64",
        ".sha256", ".sha512", ".sig", ".asc", ".minisig", ".sbom",
        ".deb", ".rpm", ".appimage", ".txt", ".json", ".pub", ".msi", ".dmg",
    )
    if any(b in low for b in bad_tokens):
        return False
    return ("linux" in low) and any(a in low for a in ("x86_64", "x64", "amd64"))


def load_saved_versions() -> dict:
    if VERSIONS_FILE.exists():
        try:
            return json.loads(VERSIONS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_engine_version(eng_id: str, tag: str, extra: dict = None):
    VERSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = load_saved_versions()
    entry = {"version": tag}
    if extra:
        entry.update(extra)
    data[eng_id] = entry
    VERSIONS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def is_engine_installed(eng_id: str) -> bool:
    meta = ENGINES_CATALOG.get(eng_id)
    if not meta:
        return False
    eng_root = get_engines_root()
    for rel in meta.get("check_any", []):
        sub = rel[8:] if rel.startswith("engines/") else rel
        if (eng_root / sub).is_file() or (PROJECT_ROOT / rel).is_file():
            return True
    return False


def has_any_engine_installed() -> bool:
    return any(is_engine_installed(eid) for eid in ENGINES_CATALOG)


def infer_required_engines_for_model(category: str, repo_id: str = "", file_name: str = "", file_format: str = "") -> list:
    """İndirilen veya seçilen bir model dosyasının çalışması için gereken yerel motor kimliklerini döndürür."""
    fmt = (file_format or "").strip().upper()
    fn = (file_name or "").strip().lower()
    cat = (category or "").strip().lower()
    blob = f"{repo_id} {file_name}".lower()

    if fmt == "CMF" or fn.endswith(".cmf"):
        return ["cortiq"]
    if cat == "llm":
        return ["llama_cpp"]
    if cat == "photo":
        return ["sd_cpp"]
    if cat == "video":
        return ["video_sd"]
    if cat == "music":
        if any(k in blob for k in ("ace-music", "acemusic", "ace_music", "v1-flash", "v1_flash")):
            return ["ace_music"]
        if any(k in blob for k in ("ace-step", "acestep", "ace_step")):
            return ["ace_step"]
        if any(k in blob for k in ("yue2", "yue-", "yue_", "sheetsage")):
            return ["yue2"]
        if any(k in blob for k in ("minimax-music", "minimaxmusic", "minimax_music")):
            return ["minimax_music"]
        if any(k in blob for k in ("levo2", "levo-", "levo_", "songgeneration")):
            return ["levo2"]
        if any(k in blob for k in ("heartmula", "mulacover", "mula-", "kokoro", "whisper", "tts")):
            return ["heartmula"]
        return []
    return []


def get_missing_engines_for_task(task: dict) -> list:
    """Tamamlanan bir HF indirme görevi için sistemde eksik olan motorları listeler."""
    if not isinstance(task, dict):
        return []
    req = infer_required_engines_for_model(
        category=task.get("category", ""),
        repo_id=task.get("repo_id", ""),
        file_name=task.get("display_name", ""),
        file_format=task.get("format", ""),
    )
    return [eid for eid in req if not is_engine_installed(eid)]


def get_installed_version(eng_id: str) -> str:
    if not is_engine_installed(eng_id):
        return ""
    entry = load_saved_versions().get(eng_id, {})
    ver = entry.get("version") or "Native Bin ✓"
    backends = entry.get("backends")
    if backends:
        return f"{ver} [{', '.join(backends)}]"
    return ver


def get_raw_installed_version(eng_id: str) -> str:
    if not is_engine_installed(eng_id):
        return ""
    return load_saved_versions().get(eng_id, {}).get("version", "")


def _fetch_latest_commit_sha(repo: str) -> str:
    now = time.monotonic()
    with _GH_CACHE_LOCK:
        hit = _GH_COMMIT_CACHE.get(repo)
        if hit and (now - hit[0]) < _GH_CACHE_TTL:
            return hit[1]
    for branch in ("main", "master"):
        try:
            r2 = requests.get(f"https://api.github.com/repos/{repo}/commits/{branch}", headers=_gh_headers(), timeout=6)
            if r2.status_code == 200:
                sha = (r2.json().get("sha") or "")[:7]
                if sha:
                    with _GH_CACHE_LOCK:
                        _GH_COMMIT_CACHE[repo] = (now, sha)
                    return sha
        except Exception:
            pass
    return ""


def fetch_latest_remote_version(repo: str, eng_id: str = "") -> str:
    """Her motor icin gercekten kurulabilir en son Linux x64 surumunu (veya kaynak derlenenlerde son commit SHA'yi) dondurur."""
    if not repo:
        return i18n.tr("logs.installer.local")
    try:
        # 1) Cortiq: Linux x64 cortiq arsivi iceren en son surum etiketi
        if eng_id == "cortiq":
            releases = _fetch_github_releases(repo, per_page=15, timeout=8)
            for rel in releases:
                for a in rel.get("assets", []):
                    if _is_cortiq_linux_asset(a.get("name", "")):
                        return rel.get("tag_name") or "latest"
            redir_tag = _fetch_latest_release_tag_via_redirect(repo, timeout=8)
            if redir_tag:
                return redir_tag

        # 2) Linux x64 hazir arsivi olan surumler (llama_cpp, sd_cpp, video_sd, heartmula vb.)
        assets = _find_release_assets_by_backend(repo, per_page=10)
        if assets:
            for pref_b in ("vulkan", "cpu", "cuda"):
                if pref_b in assets:
                    return assets[pref_b][0]
            return next(iter(assets.values()))[0]

        # 3) Hazir Linux x64 arsivi olmayan (kaynaktan derlenen: levo2, ace_step, yue2, minimax_music, video_ltx) motorlarda son commit SHA
        sha = _fetch_latest_commit_sha(repo)
        if sha:
            return sha

        redir_tag = _fetch_latest_release_tag_via_redirect(repo, timeout=6)
        if redir_tag:
            return redir_tag

        r = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", headers=_gh_headers(), timeout=6)
        if r.status_code == 200:
            return r.json().get("tag_name") or "latest"
    except Exception:
        pass
    return i18n.tr("logs.installer.unreachable")


def _download_file(url: str, dest: Path, log_cb):
    log_cb(i18n.tr("logs.installer.downloading", url=url))
    with requests.get(url, headers=_gh_headers(), stream=True, timeout=120) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        done = 0
        last_pct = -1
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
                    done += len(chunk)
                    if total > 0:
                        pct = int(done * 100 / total)
                        if pct >= last_pct + 20 or pct == 100:
                            log_cb(i18n.tr("logs.installer.download_pct", pct=pct, done=done // (1024 * 1024), total=total // (1024 * 1024)))
                            last_pct = pct


def _extract_archive(archive_path: Path, out_dir: Path):
    name = archive_path.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(out_dir)
    elif name.endswith((".tar.gz", ".tgz", ".tar.xz")):
        with tarfile.open(archive_path, "r:*") as tf:
            tf.extractall(out_dir)
    else:
        shutil.copy2(archive_path, out_dir / archive_path.name)


def _is_linux_x64_archive(name: str) -> bool:
    n = name.lower()
    if any(bad in n for bad in ("win", "macos", "osx", "darwin", "android", "arm64", "aarch64", "armv", "s390x", "ppc64", "sha256", "sha512", "sig", "asc", "minisig", "sbom", "xcframework", "cudart")):
        return False
    if not any(ok in n for ok in ("ubuntu", "linux", "debian")):
        return False
    if not (any(arch in n for arch in ("x64", "x86_64", "amd64")) or any(b in n for b in ("vulkan", "cuda", "avx", "ubuntu"))):
        return False
    return n.endswith((".tar.gz", ".tgz", ".zip", ".tar.xz"))


def _is_elf_or_script(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
        return magic == b"\x7fELF" or magic.startswith(b"#!")
    except Exception:
        return False


def _flatten_binaries(extracted_dir: Path, target_dir: Path, keep_names: tuple):
    target_dir.mkdir(parents=True, exist_ok=True)
    for old in target_dir.iterdir():
        if old.is_file() or old.is_symlink():
            old.unlink()
        elif old.is_dir():
            shutil.rmtree(old)

    copied = 0
    for root, _, files in os.walk(extracted_dir):
        if "CMakeFiles" in Path(root).parts:
            continue
        for fname in files:
            src = Path(root) / fname
            low = fname.lower()
            is_so = ".so" in low and not low.endswith((".o", ".a", ".cmake"))
            is_target_bin = (
                any(low == k or low.startswith(k) for k in keep_names)
                and not low.endswith((".c", ".cc", ".cpp", ".h", ".hpp", ".o", ".a", ".cmake", ".txt", ".md", ".json", ".py"))
                and _is_elf_or_script(src)
            )
            if is_so or is_target_bin:
                dst = target_dir / fname
                if src.is_symlink():
                    linkto = os.readlink(src)
                    if dst.exists() or dst.is_symlink():
                        dst.unlink()
                    os.symlink(linkto, dst)
                else:
                    shutil.copy2(src, dst)
                    if is_target_bin:
                        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                copied += 1
    return copied


def _check_dir_abi_compatible(target_dir: Path, keep_prefixes: tuple, backend: str = "") -> tuple:
    """İndirilen hazır ikilinin mevcut Linux sisteminin GLIBC/libstdc++/CUDA sürümüyle çalışıp çalışmadığını test eder."""
    cand = None
    for k in keep_prefixes:
        p = target_dir / k
        if p.is_file() and os.access(p, os.X_OK):
            cand = p
            break
    if cand is None:
        return False, i18n.tr("logs.installer.target_bin_missing")
    try:
        env = os.environ.copy()
        ld_parts = [str(target_dir)]
        if str(backend or "").lower() == "cuda" or target_dir.name.lower() == "cuda":
            ld_parts.extend(_cuda_lib_dirs())
        if env.get("LD_LIBRARY_PATH"):
            ld_parts.append(env["LD_LIBRARY_PATH"])
        env["LD_LIBRARY_PATH"] = ":".join(ld_parts)
        res = subprocess.run([str(cand), "--help"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=6)
        out = res.stdout or ""
        for marker in ("GLIBC_", "GLIBCXX_", "CXXABI_", "cannot open shared object", "not found (required by"):
            if marker in out:
                first_err = next((ln.strip() for ln in out.splitlines() if marker in ln), out[:160])
                return False, first_err
        return True, "OK"
    except Exception as e:
        return False, str(e)


def _can_compile_backend(backend: str) -> tuple:
    b = backend.lower()
    if not shutil.which("cmake"):
        return False, i18n.tr("logs.installer.cmake_missing")
    if b == "cpu":
        if shutil.which("g++") or shutil.which("clang++"):
            return True, "OK"
        return False, i18n.tr("logs.installer.cxx_missing")
    if b == "vulkan":
        has_glslc = bool(shutil.which("glslc") or Path("/usr/bin/glslc").exists())
        has_hdr = Path("/usr/include/vulkan/vulkan.h").exists()
        if has_glslc and has_hdr:
            return True, "OK"
        return False, i18n.tr("logs.installer.vulkan_dev_missing")
    if b == "rocm":
        if Path("/opt/rocm/bin/hipcc").exists() or shutil.which("hipcc"):
            return True, "OK"
        return False, i18n.tr("logs.installer.rocm_missing")
    if b == "cuda":
        if _find_nvcc():
            return True, "OK"
        return False, i18n.tr("logs.installer.cuda_missing")
    return False, i18n.tr("logs.installer.unknown_backend", backend=b)


def _is_linux_x64_cudart_archive(name: str) -> bool:
    n = name.lower()
    if "cudart" not in n:
        return False
    if any(bad in n for bad in ("win", "macos", "osx", "darwin", "android", "arm64", "aarch64", "sha256", "sig")):
        return False
    return any(ok in n for ok in ("ubuntu", "linux", "debian")) and n.endswith((".tar.gz", ".tgz", ".zip", ".tar.xz"))


def _extract_cudart_companion(found_assets: dict, target_dir: Path, log_cb=print) -> int:
    """CUDA release arşivi ayrı cudart paketi (libcudart/libcublas) sunuyorsa .so dosyalarını hedef dizine ekler."""
    comp = (found_assets or {}).get("cuda_cudart")
    if not comp:
        return 0
    tag, name, url = comp
    try:
        if callable(log_cb):
            log_cb(f">>> [CUDA Runtime] {tag} -> {name}")
        with tempfile.TemporaryDirectory(prefix="cudart_") as tmp:
            arch = Path(tmp) / name
            _download_file(url, arch, log_cb)
            ext_dir = Path(tmp) / "ext"
            ext_dir.mkdir()
            _extract_archive(arch, ext_dir)
            added = 0
            for root, _, files in os.walk(ext_dir):
                for fname in files:
                    low = fname.lower()
                    if ".so" in low and not low.endswith((".o", ".a")):
                        src = Path(root) / fname
                        dst = target_dir / fname
                        if src.is_symlink():
                            if dst.exists() or dst.is_symlink():
                                dst.unlink()
                            os.symlink(os.readlink(src), dst)
                        else:
                            shutil.copy2(src, dst)
                        added += 1
            return added
    except Exception as e:
        if callable(log_cb):
            log_cb(f"[!] [CUDA Runtime] {name} eklenemedi: {e}")
        return 0


def _find_release_assets_by_backend(repo: str, per_page: int = 12) -> dict:
    found = {}
    if not repo:
        return found
    releases = _fetch_github_releases(repo, per_page=per_page, timeout=15)

    for rel in releases:
        tag = rel.get("tag_name", "")
        for a in rel.get("assets", []):
            name = a.get("name", "")
            url = a.get("browser_download_url", "")
            if _is_linux_x64_cudart_archive(name):
                if "cuda_cudart" not in found:
                    found["cuda_cudart"] = (tag, name, url)
                continue
            if not _is_linux_x64_archive(name):
                continue
            low = name.lower()
            if "vulkan" in low and "vulkan" not in found:
                found["vulkan"] = (tag, name, url)
            elif any(k in low for k in ("cuda", "cu12", "cu13", "cu11", "cublas")) and "cuda" not in found:
                found["cuda"] = (tag, name, url)
            elif not any(x in low for x in ("vulkan", "rocm", "hip", "cuda", "cu11", "cu12", "cu13", "cublas", "sycl", "opencl", "openvino", "musa", "kompute", "rpc")) and "cpu" not in found:
                found["cpu"] = (tag, name, url)
        if all(k in found for k in ("cpu", "vulkan", "cuda")):
            break
    return found


def _cmake_flags_for_backend(backend: str, eng_id: str = "") -> list:
    b = backend.lower()
    flags = ["-DCMAKE_BUILD_TYPE=Release"]
    if eng_id == "heartmula":
        # model_specs/*.json dosyalarını doğrudan ikiliye göm (harici model_specs eksikliği hatasını önler)
        flags.append("-DAUDIOCPP_DEPLOYMENT_BUILD=ON")
    if b == "vulkan":
        flags.append("-DGGML_VULKAN=ON")
        spirv_dir = _find_spirv_headers_dir()
        if spirv_dir:
            flags.append(f"-DSPIRV-Headers_DIR={spirv_dir}")
        if eng_id == "heartmula":
            flags.append("-DENGINE_ENABLE_VULKAN=ON")
        elif eng_id == "video_ltx":
            flags.append("-DLTX_VULKAN=ON")
    elif b == "cuda":
        flags.append("-DGGML_CUDA=ON")
        nvcc = _find_nvcc()
        if nvcc:
            flags.append(f"-DCMAKE_CUDA_COMPILER={nvcc}")
            flags.append(f"-DCUDAToolkit_ROOT={Path(nvcc).resolve().parent.parent}")
        if shutil.which("nvidia-smi"):
            flags.append("-DCMAKE_CUDA_ARCHITECTURES=native")
        if eng_id == "heartmula":
            flags.append("-DENGINE_ENABLE_CUDA=ON")
        elif eng_id == "video_ltx":
            flags.append("-DLTX_CUDA=ON")
    elif b == "rocm":
        flags.extend(["-DGGML_HIP=ON", "-DAMDGPU_TARGETS=gfx1030;gfx1032;gfx1100;gfx1103"])
        rocm_clang = Path("/opt/rocm/llvm/bin/clang")
        rocm_clangxx = Path("/opt/rocm/llvm/bin/clang++")
        if rocm_clang.exists() and rocm_clangxx.exists():
            flags.extend([f"-DCMAKE_C_COMPILER={rocm_clang}", f"-DCMAKE_CXX_COMPILER={rocm_clangxx}"])
    else:
        flags.append("-DGGML_NATIVE=ON")
    return flags


def _copy_audio_cpp_model_specs(search_root: Path, target_dir: Path) -> int:
    """audio.cpp (HeartMuLa / MuLaCover) model_specs/*.json sözleşme dosyalarını hedef dizine kopyalar."""
    if not search_root or not search_root.is_dir():
        return 0
    dst_specs = target_dir / "model_specs"
    copied = 0
    for root, dirs, files in os.walk(search_root):
        if ".git" in Path(root).parts:
            continue
        if Path(root).name == "model_specs":
            dst_specs.mkdir(parents=True, exist_ok=True)
            for fn in files:
                if fn.lower().endswith(".json"):
                    shutil.copy2(Path(root) / fn, dst_specs / fn)
                    copied += 1
    return copied


def find_audio_cpp_model_specs(bin_path: Path, family: str = "heartmula"):
    """Kurulu audio.cpp ikilisi için geçerli model_specs dizinini (veya .json yolunu) arar."""
    bp = Path(bin_path)
    spec_name = f"{(family or 'heartmula').lower()}.json"
    candidates = [
        bp.parent / "model_specs",
        bp.parent.parent / "model_specs",
        get_engines_root() / "Music_TTS" / "heartmula" / "model_specs",
        PROJECT_ROOT / "engines" / "Music_TTS" / "heartmula" / "model_specs",
    ]
    for cdir in candidates:
        if cdir.is_dir() and (cdir / spec_name).is_file():
            return cdir
    return None


def ensure_heartmula_model_specs(bin_path: Path, family: str = "heartmula", log_cb=None):
    """
    model_specs/{family}.json yerelde yoksa 0xShug0/audio.cpp deposundan indirip
    engines/Music_TTS/heartmula/model_specs/ altına kaydeder.
    """
    existing = find_audio_cpp_model_specs(bin_path, family=family)
    if existing is not None:
        return existing

    dst_dir = Path(bin_path).parent.parent / "model_specs"
    if not os.access(Path(bin_path).parent.parent, os.W_OK):
        dst_dir = get_engines_root() / "Music_TTS" / "heartmula" / "model_specs"

    wanted = list(dict.fromkeys([f"{(family or 'heartmula').lower()}.json", "heartmula.json", "mulacover.json"]))
    fetched = 0
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fn in wanted:
            raw_url = f"https://raw.githubusercontent.com/0xShug0/audio.cpp/main/model_specs/{fn}"
            r = requests.get(raw_url, headers=_gh_headers(), timeout=12)
            if r.status_code == 200 and r.text.strip().startswith("{"):
                (dst_dir / fn).write_text(r.text, encoding="utf-8")
                fetched += 1
        if fetched > 0 and (dst_dir / f"{(family or 'heartmula').lower()}.json").is_file():
            if callable(log_cb):
                log_cb(i18n.tr("logs.installer.specs_downloaded", count=fetched, dst=dst_dir))
            return dst_dir
    except Exception as e:
        if callable(log_cb):
            log_cb(i18n.tr("logs.installer.specs_download_err", err=e))
    return None


def _write_mula_wrapper(backend_dir: Path):
    if (backend_dir / "audiocpp_cli").is_file():
        w = backend_dir / "mula-cli"
        w.write_text(
            '#!/usr/bin/env bash\n'
            'DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'export LD_LIBRARY_PATH="$DIR:${LD_LIBRARY_PATH:-}"\n'
            'exec "$DIR/audiocpp_cli" "$@"\n',
            encoding="utf-8"
        )
        w.chmod(w.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _copy_or_link_sd_backend(src_b: Path, dst_b: Path) -> int:
    dst_b.mkdir(parents=True, exist_ok=True)
    for old in dst_b.iterdir():
        if old.is_file() or old.is_symlink():
            old.unlink()
    cnt = 0
    for item in src_b.iterdir():
        dst_item = dst_b / item.name
        if item.is_symlink():
            os.symlink(os.readlink(item), dst_item)
        elif item.is_file():
            try:
                os.link(item, dst_item)
            except OSError:
                shutil.copy2(item, dst_item)
        cnt += 1
    return cnt


def _compile_sd_cpp_backend(backend: str, target_dir: Path, ver_key: str, log_cb) -> int:
    """leejet/stable-diffusion.cpp kaynağını istenen backend (vulkan / cuda / cpu) için yerel CMake ile derler."""
    if backend == "vulkan" and not _has_spirv_headers():
        _ensure_spirv_headers_prefix(log_cb)
    with tempfile.TemporaryDirectory(prefix=f"sd_{backend}_native_") as btmp:
        ssrc, sbld = Path(btmp) / "src", Path(btmp) / "build"
        log_cb(f">>> [{ver_key} / {backend.upper()}] stable-diffusion.cpp kaynaktan derleniyor (CMake)...")
        _run_build_cmd(
            ["git", "clone", "--depth", "1", "--recursive", "https://github.com/leejet/stable-diffusion.cpp.git", str(ssrc)],
            log_cb=log_cb,
            label=f"{ver_key} git clone",
        )
        sflags = ["-DCMAKE_BUILD_TYPE=Release"]
        if backend == "vulkan":
            sflags.append("-DSD_VULKAN=ON")
            spirv_dir = _find_spirv_headers_dir()
            if spirv_dir:
                sflags.append(f"-DSPIRV-Headers_DIR={spirv_dir}")
        elif backend == "cuda":
            sflags.append("-DSD_CUDA=ON")
            nvcc = _find_nvcc()
            if nvcc:
                sflags.append(f"-DCMAKE_CUDA_COMPILER={nvcc}")
                sflags.append(f"-DCUDAToolkit_ROOT={Path(nvcc).resolve().parent.parent}")
            if shutil.which("nvidia-smi"):
                sflags.append("-DCMAKE_CUDA_ARCHITECTURES=native")
        else:
            sflags.append("-DGGML_NATIVE=ON")
        b_env = _build_env_for_backend(backend)
        _run_build_cmd(["cmake", "-S", str(ssrc), "-B", str(sbld), *sflags], log_cb=log_cb, env=b_env, label=f"{ver_key}/{backend} cmake")
        _run_build_cmd(["cmake", "--build", str(sbld), "--config", "Release", "-j", str(os.cpu_count() or 4)], log_cb=log_cb, env=b_env, label=f"{ver_key}/{backend} build")
        return _flatten_binaries(sbld, target_dir, ("sd-cli", "sd-server", "sd"))


def _install_sd_to_base(base_dir: Path, ver_key: str, backends=ALL_BACKENDS, reuse_from: Path = None, fallback_reuse_from: Path = None, log_cb=print):
    """stable-diffusion.cpp motorlarını hedef klasöre (Photo veya Video/sd_video) kurar."""
    installed_list = []
    chosen_tag = load_saved_versions().get("sd_cpp", {}).get("version") if reuse_from else None
    missing_backends = []

    # Eğer engines/Photo altında zaten kurulu ve güncel ise hardlink/kopyala ile anında çoğalt (0 saniye, 0 ekstra indirme)
    if reuse_from and reuse_from.is_dir():
        for b in backends:
            src_b = reuse_from / b
            dst_b = base_dir / b
            if src_b.is_dir() and any((src_b / n).is_file() for n in ("sd-cli", "sd")):
                cnt = _copy_or_link_sd_backend(src_b, dst_b)
                log_cb(i18n.tr("logs.installer.sd_reused", key=ver_key, backend=b.upper(), count=cnt, dst=dst_b))
                installed_list.append(b)
            else:
                missing_backends.append(b)
    else:
        missing_backends = list(backends)

    if missing_backends:
        log_cb(i18n.tr("logs.installer.sd_scanning", backends=", ".join(missing_backends)))
        found_assets = _find_release_assets_by_backend("leejet/stable-diffusion.cpp", per_page=15)
        if "cuda" in missing_backends and "cuda" not in found_assets:
            log_cb(i18n.tr("logs.installer.sd_scanning_cuda"))
            unsloth_assets = _find_release_assets_by_backend("unslothai/stable-diffusion.cpp", per_page=8)
            if "cuda" in unsloth_assets:
                found_assets["cuda"] = unsloth_assets["cuda"]
                if "cuda_cudart" in unsloth_assets and "cuda_cudart" not in found_assets:
                    found_assets["cuda_cudart"] = unsloth_assets["cuda_cudart"]
        for b in missing_backends:
            target_dir = base_dir / b
            done_b = False
            if b in found_assets:
                tag, name, url = found_assets[b]
                chosen_tag = chosen_tag or tag
                log_cb(f">>> [{ver_key} / {b.upper()}] {tag} -> {name}")
                try:
                    with tempfile.TemporaryDirectory(prefix=f"sd_{b}_") as tmp:
                        arch = Path(tmp) / name
                        _download_file(url, arch, log_cb)
                        ext_dir = Path(tmp) / "ext"
                        ext_dir.mkdir()
                        _extract_archive(arch, ext_dir)
                        count = _flatten_binaries(ext_dir, target_dir, ("sd-cli", "sd-server", "sd"))
                        if b == "cuda" and "cuda_cudart" in found_assets:
                            count += _extract_cudart_companion(found_assets, target_dir, log_cb)
                        abi_ok, abi_msg = _check_dir_abi_compatible(target_dir, ("sd-cli", "sd"), backend=b)
                        if abi_ok:
                            log_cb(i18n.tr("logs.installer.installed_files", key=ver_key, backend=b.upper(), count=count, dst=target_dir))
                            installed_list.append(b)
                            done_b = True
                        else:
                            log_cb(i18n.tr("logs.installer.abi_mismatch_compile", key=ver_key, backend=b.upper(), msg=abi_msg))
                except Exception as dl_err:
                    log_cb(f"[!] [{ver_key} / {b.upper()}] Hazır paket indirilemedi: {dl_err}")

            if not done_b:
                ok_build, reason = _can_compile_backend(b)
                if not ok_build and get_missing_build_tools(backends=(b,)):
                    dep_ok, _ = ensure_build_dependencies(backends=(b,), log_cb=log_cb)
                    if dep_ok:
                        ok_build, reason = _can_compile_backend(b)
                if ok_build:
                    try:
                        cnt2 = _compile_sd_cpp_backend(b, target_dir, ver_key, log_cb)
                        if cnt2 > 0:
                            log_cb(i18n.tr("logs.installer.compiled_files", key=ver_key, backend=b.upper(), count=cnt2, dst=target_dir))
                            installed_list.append(b)
                            done_b = True
                    except Exception as cmp_err:
                        log_cb(f"[!] [{ver_key} / {b.upper()}] Kaynak derleme başarısız: {cmp_err}")
                else:
                    log_cb(i18n.tr("logs.installer.backend_skipped", key=ver_key, backend=b.upper(), reason=reason))

            # Son çare yedeği: Photo altında zaten çalışan sd-cli varsa Video/sd_video için paylaş!
            if not done_b and fallback_reuse_from and fallback_reuse_from.is_dir():
                src_b = fallback_reuse_from / b
                if src_b.is_dir() and any((src_b / n).is_file() for n in ("sd-cli", "sd")):
                    cnt_fb = _copy_or_link_sd_backend(src_b, target_dir)
                    log_cb(i18n.tr("logs.installer.sd_reused", key=ver_key, backend=b.upper(), count=cnt_fb, dst=target_dir))
                    installed_list.append(b)

    if installed_list:
        save_engine_version(ver_key, chosen_tag or "installed", {"backends": installed_list})
        return True, i18n.tr("logs.installer.installed_summary", name=ver_key, backends=", ".join(installed_list))
    return False, i18n.tr("logs.installer.no_package_found", key=ver_key)


def _compile_llama_cpp_backend(backend: str, target_dir: Path, log_cb) -> int:
    """ggml-org/llama.cpp kaynağını istenen backend için yerel CMake ile derler."""
    if backend == "vulkan" and not _has_spirv_headers():
        _ensure_spirv_headers_prefix(log_cb)
    with tempfile.TemporaryDirectory(prefix=f"llama_{backend}_native_") as btmp:
        lsrc, lbld = Path(btmp) / "src", Path(btmp) / "build"
        log_cb(f">>> [LLM / {backend.upper()}] llama.cpp kaynaktan derleniyor (CMake)...")
        _run_build_cmd(
            ["git", "clone", "--depth", "1", "https://github.com/ggml-org/llama.cpp.git", str(lsrc)],
            log_cb=log_cb,
            label=f"llama.cpp/{backend} clone",
        )
        lflags = _cmake_flags_for_backend(backend, "llama_cpp")
        b_env = _build_env_for_backend(backend)
        _run_build_cmd(["cmake", "-S", str(lsrc), "-B", str(lbld), *lflags], log_cb=log_cb, env=b_env, label=f"llama.cpp/{backend} cmake")
        _run_build_cmd(
            ["cmake", "--build", str(lbld), "--config", "Release", "--target", "llama-server", "llama-cli", "-j", str(os.cpu_count() or 4)],
            log_cb=log_cb,
            env=b_env,
            label=f"llama.cpp/{backend} build",
        )
        return _flatten_binaries(lbld, target_dir, ("llama-server", "llama-cli", "llama-mtmd-cli"))


def install_llama_cpp(log_cb=print, backends=ALL_BACKENDS):
    log_cb(i18n.tr("logs.installer.llama_scanning"))
    found_assets = _find_release_assets_by_backend("ggml-org/llama.cpp", per_page=10)
    installed_list = []
    chosen_tag = None

    for b in backends:
        target_dir = ENGINES_ROOT / "LLM" / b
        done_b = False
        if b in found_assets:
            tag, name, url = found_assets[b]
            chosen_tag = chosen_tag or tag
            log_cb(f">>> [LLM / {b.upper()}] {tag} -> {name}")
            try:
                with tempfile.TemporaryDirectory(prefix=f"llama_{b}_") as tmp:
                    arch = Path(tmp) / name
                    _download_file(url, arch, log_cb)
                    ext_dir = Path(tmp) / "ext"
                    ext_dir.mkdir()
                    _extract_archive(arch, ext_dir)
                    count = _flatten_binaries(ext_dir, target_dir, ("llama-server", "llama-cli", "llama-mtmd-cli"))
                    if b == "cuda" and "cuda_cudart" in found_assets:
                        count += _extract_cudart_companion(found_assets, target_dir, log_cb)
                    abi_ok, abi_msg = _check_dir_abi_compatible(target_dir, ("llama-server", "llama-cli"), backend=b)
                    if abi_ok:
                        log_cb(i18n.tr("logs.installer.installed_files", key="LLM", backend=b.upper(), count=count, dst=target_dir))
                        installed_list.append(b)
                        done_b = True
                    else:
                        log_cb(i18n.tr("logs.installer.abi_mismatch_compile", key="LLM", backend=b.upper(), msg=abi_msg))
            except Exception as dl_err:
                log_cb(f"[!] [LLM / {b.upper()}] Hazır paket indirilemedi: {dl_err}")

        if not done_b:
            ok_build, reason = _can_compile_backend(b)
            if not ok_build and get_missing_build_tools(backends=(b,)):
                dep_ok, _ = ensure_build_dependencies(backends=(b,), log_cb=log_cb)
                if dep_ok:
                    ok_build, reason = _can_compile_backend(b)
            if ok_build:
                try:
                    cnt2 = _compile_llama_cpp_backend(b, target_dir, log_cb)
                    if cnt2 > 0:
                        log_cb(i18n.tr("logs.installer.compiled_files", key="LLM", backend=b.upper(), count=cnt2, dst=target_dir))
                        installed_list.append(b)
                        done_b = True
                except Exception as cmp_err:
                    log_cb(f"[!] [LLM / {b.upper()}] Kaynak derleme başarısız: {cmp_err}")
            else:
                log_cb(i18n.tr("logs.installer.llama_skipped", backend=b.upper()))

    if installed_list:
        save_engine_version("llama_cpp", chosen_tag or "installed", {"backends": installed_list})
        return True, i18n.tr("logs.installer.installed_summary", name="llama.cpp", backends=", ".join(installed_list))
    return False, i18n.tr("logs.installer.llama_no_pkg")


def _build_cortiq_from_source(dst: Path, tag: str, log_cb) -> tuple:
    """infosave2007/cmf kaynağını yerel Rust/Cargo ile derleyerek cortiq ikilisini üretir."""
    cargo_bin = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
    if (not Path(cargo_bin).is_file()) or (not shutil.which("git")):
        dep_ok, _ = ensure_build_dependencies(backends=(), need_cargo=True, log_cb=log_cb)
        if dep_ok:
            cargo_bin = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
    if not Path(cargo_bin).is_file():
        return False, i18n.tr("logs.installer.cortiq_no_cargo")

    log_cb(i18n.tr("logs.installer.cortiq_cargo_build"))
    with tempfile.TemporaryDirectory(prefix="build_cortiq_") as btmp:
        src = Path(btmp) / "src"
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/infosave2007/cmf.git", str(src)], check=True)
        sha = subprocess.check_output(["git", "-C", str(src), "rev-parse", "--short", "HEAD"], text=True).strip()
        ver_tag = tag or sha or "native-build"
        build_cmd = [cargo_bin, "build", "--release", "-p", "cortiq-cli"]
        c_env = _build_env_for_backend("cuda") if _find_nvcc() else None
        if _find_nvcc():
            build_cmd.extend(["--features", "cuda"])
        res = subprocess.run(build_cmd, cwd=str(src), env=c_env)
        if res.returncode != 0:
            # GPU/varsayılan özellikler eksik başlık yüzünden derlenemediyse yalnızca CPU profilini dene
            subprocess.run(
                [cargo_bin, "build", "--release", "-p", "cortiq-cli", "--no-default-features"],
                cwd=str(src),
                check=True,
            )
        built = None
        for cand_name in ("cortiq", "cortiq-cli"):
            c = src / "target" / "release" / cand_name
            if c.is_file():
                built = c
                break
        if built is None:
            return False, i18n.tr("logs.installer.cortiq_no_bin")
        shutil.copy2(built, dst)
        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        save_engine_version("cortiq", ver_tag, {"native_build": True})
        log_cb(i18n.tr("logs.installer.cortiq_native_ok", tag=ver_tag, dst=dst))
        return True, i18n.tr("logs.installer.cortiq_native_summary", tag=ver_tag)


def install_cortiq(log_cb=print):
    log_cb(i18n.tr("logs.installer.cortiq_scanning"))
    releases = _fetch_github_releases("infosave2007/cmf", per_page=15, timeout=15)

    # 1) API yanıtından Linux x86_64 arşivini (önce .tar.gz/.zip, yoksa çıplak ikili) seç
    chosen = None
    fallback_raw = None
    for rel in releases:
        tag = rel.get("tag_name", "")
        for a in rel.get("assets", []):
            name = a.get("name", "")
            url = a.get("browser_download_url", "")
            if not _is_cortiq_linux_asset(name):
                continue
            low = name.lower()
            if low.endswith((".tar.gz", ".tgz", ".tar.xz", ".zip")):
                chosen = (tag, name, url)
                break
            if fallback_raw is None:
                fallback_raw = (tag, name, url)
        if chosen:
            break
    if not chosen and fallback_raw:
        chosen = fallback_raw

    # 2) GitHub API 403/hız sınırı veya boş liste durumunda doğrudan /releases/latest/download adreslerini dene
    candidates = []
    if chosen:
        candidates.append(chosen)
    redir_tag = _fetch_latest_release_tag_via_redirect("infosave2007/cmf", timeout=8) or "latest"
    for direct_name in (
        "cortiq-x86_64-unknown-linux-gnu.tar.gz",
        "cortiq-linux-x86_64.tar.gz",
        "cortiq-x86_64-unknown-linux-musl.tar.gz",
    ):
        direct_url = f"https://github.com/infosave2007/cmf/releases/latest/download/{direct_name}"
        if not any(c[2] == direct_url for c in candidates):
            candidates.append((redir_tag, direct_name, direct_url))

    target_dir = ENGINES_ROOT / "Cortiq"
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / "cortiq"

    last_tag = ""
    for tag, name, url in candidates:
        last_tag = tag or last_tag
        log_cb(f">>> [CORTIQ CMF] {tag} -> {name}")
        try:
            with tempfile.TemporaryDirectory(prefix="cortiq_") as tmp:
                dl = Path(tmp) / name
                _download_file(url, dl, log_cb)
                ext_dir = Path(tmp) / "ext"
                ext_dir.mkdir()
                _extract_archive(dl, ext_dir)

                found_bin = None
                for root, _, files in os.walk(ext_dir):
                    for fname in files:
                        sp = Path(root) / fname
                        low = fname.lower()
                        if low in ("cortiq", "cortiq-cli") or (
                            low.startswith("cortiq")
                            and not low.endswith((".tar.gz", ".tgz", ".zip", ".tar.xz", ".sha256", ".sig", ".txt", ".md", ".json"))
                            and _is_elf_or_script(sp)
                        ):
                            found_bin = sp
                            break
                    if found_bin:
                        break

                if not found_bin:
                    log_cb(i18n.tr("logs.installer.cortiq_no_bin"))
                    continue

                shutil.copy2(found_bin, dst)
                dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

                # GLIBC uyumluluk testi: Hazır ikili bu Linux dağıtımında çalışıyor mu?
                test_ok = False
                try:
                    res = subprocess.run([str(dst), "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=5)
                    test_ok = (res.returncode == 0)
                    if not test_ok:
                        log_cb(i18n.tr("logs.installer.cortiq_abi_mismatch", msg=(res.stdout or "").strip()[:160]))
                except Exception as e:
                    log_cb(i18n.tr("logs.installer.cortiq_verify_err", err=e))

                if test_ok:
                    save_engine_version("cortiq", tag or "latest")
                    log_cb(i18n.tr("logs.installer.cortiq_ok", tag=tag or "latest", dst=dst))
                    return True, i18n.tr("logs.installer.cortiq_summary", tag=tag or "latest")
        except Exception as dl_err:
            log_cb(f"[!] [CORTIQ CMF] {name}: {dl_err}")
            continue

    # 3) Hazır Linux x86_64 paketi indirilemediyse veya ABI uyuşmadıysa Cargo ile kaynaktan derle
    ok_src, msg_src = _build_cortiq_from_source(dst, last_tag, log_cb)
    if ok_src:
        return True, msg_src
    return False, msg_src or i18n.tr("logs.installer.cortiq_no_linux")


def install_native_cmake_multi(eng_id: str, repo_slug: str, repo_url: str, base_target: Path, keep_prefixes: tuple, backends=ALL_BACKENDS, log_cb=print):
    """Çoklu backend (cpu/vulkan/rocm/cuda) için önce release indirir, eksikleri tek klonla /tmp'te derler."""
    meta = ENGINES_CATALOG[eng_id]
    log_cb(i18n.tr("logs.installer.checking_releases", name=meta["name"], backends=", ".join(backends)))
    release_assets = _find_release_assets_by_backend(repo_slug, per_page=10)

    installed_backends = []
    chosen_version = None
    to_compile = []

    for b in backends:
        b_dir = base_target / b
        if b in release_assets:
            tag, name, url = release_assets[b]
            chosen_version = chosen_version or tag
            log_cb(i18n.tr("logs.installer.downloading_release", eng_id=eng_id, backend=b.upper(), tag=tag, name=name))
            try:
                with tempfile.TemporaryDirectory(prefix=f"{eng_id}_{b}_") as tmp:
                    arch = Path(tmp) / name
                    _download_file(url, arch, log_cb)
                    ext_dir = Path(tmp) / "ext"
                    ext_dir.mkdir()
                    _extract_archive(arch, ext_dir)
                    count = _flatten_binaries(ext_dir, b_dir, keep_prefixes)
                    if b == "cuda" and "cuda_cudart" in release_assets:
                        count += _extract_cudart_companion(release_assets, b_dir, log_cb)
                    if eng_id == "heartmula":
                        _copy_audio_cpp_model_specs(ext_dir, b_dir)
                        _write_mula_wrapper(b_dir)
                    abi_ok, abi_msg = _check_dir_abi_compatible(b_dir, keep_prefixes, backend=b)
                    if abi_ok:
                        log_cb(i18n.tr("logs.installer.installed_files", key=eng_id, backend=b.upper(), count=count, dst=b_dir))
                        installed_backends.append(b)
                    else:
                        log_cb(i18n.tr("logs.installer.abi_mismatch_native", eng_id=eng_id, backend=b.upper(), msg=abi_msg))
                        to_compile.append(b)
            except Exception as e:
                log_cb(i18n.tr("logs.installer.download_err", eng_id=eng_id, backend=b.upper(), err=e))
                to_compile.append(b)
        else:
            to_compile.append(b)

    if to_compile:
        # Eksik derleme araçları (cmake, g++, git, glslc, libvulkan-dev, spirv-headers, cuda) varsa tek şifre onayıyla kur
        need_deps = (
            any(not _can_compile_backend(b)[0] for b in to_compile)
            or (not shutil.which("git"))
            or ("vulkan" in to_compile and not _has_spirv_headers())
        )
        if need_deps and get_missing_build_tools(backends=to_compile):
            ensure_build_dependencies(backends=to_compile, log_cb=log_cb)
        if "vulkan" in to_compile and not _has_spirv_headers():
            _ensure_spirv_headers_prefix(log_cb)

    buildable = []
    for b in to_compile:
        ok, reason = _can_compile_backend(b)
        if ok:
            buildable.append(b)
        else:
            log_cb(i18n.tr("logs.installer.no_pkg_skip_build", eng_id=eng_id, backend=b.upper(), reason=reason))

    if buildable:
        jobs = str(os.cpu_count() or 4)
        with tempfile.TemporaryDirectory(prefix=f"build_{eng_id}_") as tmp:
            src = Path(tmp) / "src"
            log_cb(i18n.tr("logs.installer.cloning_src", eng_id=eng_id, backends=", ".join(buildable), url=repo_url))
            _run_build_cmd(
                ["git", "clone", "--depth", "1", "--recurse-submodules", "--shallow-submodules", repo_url, str(src)],
                log_cb=log_cb,
                label=f"{eng_id} git clone",
            )
            commit_sha = subprocess.check_output(["git", "-C", str(src), "rev-parse", "--short", "HEAD"], text=True).strip()
            chosen_version = chosen_version or commit_sha

            for b in buildable:
                bld = Path(tmp) / f"build-{b}"
                b_dir = base_target / b
                flags = _cmake_flags_for_backend(b, eng_id)
                b_env = _build_env_for_backend(b)
                log_cb(i18n.tr("logs.installer.cmake_building", eng_id=eng_id, backend=b.upper(), jobs=jobs))
                try:
                    _run_build_cmd(["cmake", "-S", str(src), "-B", str(bld), *flags], log_cb=log_cb, env=b_env, label=f"{eng_id}/{b} cmake")
                    build_cmd = ["cmake", "--build", str(bld), "--config", "Release", "-j", jobs]
                    if eng_id == "heartmula":
                        build_cmd.extend(["--target", "audiocpp_cli"])
                    _run_build_cmd(build_cmd, log_cb=log_cb, env=b_env, label=f"{eng_id}/{b} build")
                    count = _flatten_binaries(bld, b_dir, keep_prefixes)

                    for root, _, files in os.walk(src):
                        if ".git" in Path(root).parts:
                            continue
                        for fname in files:
                            low = fname.lower()
                            if any(low == k for k in keep_prefixes):
                                sp = Path(root) / fname
                                if _is_elf_or_script(sp) and not (b_dir / fname).exists():
                                    dst = b_dir / fname
                                    shutil.copy2(sp, dst)
                                    dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                                    count += 1

                    if eng_id == "heartmula":
                        _copy_audio_cpp_model_specs(src, b_dir)
                        _write_mula_wrapper(b_dir)

                    if count > 0:
                        log_cb(i18n.tr("logs.installer.compiled_files", key=eng_id, backend=b.upper(), count=count, dst=b_dir))
                        installed_backends.append(b)
                    else:
                        log_cb(i18n.tr("logs.installer.compiled_no_bin", eng_id=eng_id, backend=b.upper()))
                except subprocess.CalledProcessError as e:
                    log_cb(i18n.tr("logs.installer.compile_err_continue", eng_id=eng_id, backend=b.upper(), code=e.returncode))
                finally:
                    if bld.exists():
                        shutil.rmtree(bld, ignore_errors=True)

            log_cb(i18n.tr("logs.installer.tmp_cleaned", eng_id=eng_id))

    if installed_backends:
        all_present = [b for b in ALL_BACKENDS if (base_target / b).is_dir() and any((base_target / b).iterdir())]
        save_engine_version(eng_id, chosen_version or "native", {"backends": all_present or installed_backends})
        return True, i18n.tr("logs.installer.installed_summary", name=meta["name"], backends=", ".join(installed_backends))
    return False, i18n.tr("logs.installer.no_backend_installed", name=meta["name"])


def install_engine(eng_id: str, log_cb=print, backends=ALL_BACKENDS):
    meta = ENGINES_CATALOG.get(eng_id)
    if not meta:
        return False, i18n.tr("logs.installer.unknown_engine", eng_id=eng_id)
    kind = meta["kind"]
    try:
        if kind == "llama_release":
            return install_llama_cpp(log_cb=log_cb, backends=backends)
        elif kind == "sd_release":
            ok_sd, msg_sd = _install_sd_to_base(ENGINES_ROOT / "Photo", "sd_cpp", backends=backends, log_cb=log_cb)
            if ok_sd and (ENGINES_ROOT / "Video" / "sd_video").is_dir():
                _install_sd_to_base(
                    ENGINES_ROOT / "Video" / "sd_video",
                    "video_sd",
                    backends=backends,
                    reuse_from=ENGINES_ROOT / "Photo",
                    log_cb=log_cb,
                )
            return ok_sd, msg_sd
        elif kind == "video_sd_release":
            photo_dir = ENGINES_ROOT / "Photo"
            photo_has_sd = photo_dir.is_dir() and any(
                (photo_dir / b / n).is_file() for b in backends for n in ("sd-cli", "sd")
            )
            photo_ver = get_raw_installed_version("sd_cpp")
            latest_sd = fetch_latest_remote_version("leejet/stable-diffusion.cpp", eng_id="sd_cpp")
            can_reuse = bool(
                photo_has_sd
                and (
                    (photo_ver and latest_sd not in ("Erişilemedi", "Unreachable", "") and photo_ver == latest_sd)
                    or latest_sd in ("Erişilemedi", "Unreachable", "")
                )
            )
            return _install_sd_to_base(
                ENGINES_ROOT / "Video" / "sd_video",
                "video_sd",
                backends=backends,
                reuse_from=(photo_dir if can_reuse else None),
                fallback_reuse_from=(photo_dir if photo_has_sd else None),
                log_cb=log_cb
            )
        elif kind == "video_ltx_cmake":
            return install_native_cmake_multi(
                "video_ltx",
                "audiohacking/ltx.cpp",
                "https://github.com/audiohacking/ltx.cpp.git",
                ENGINES_ROOT / "Video" / "ltx_cpp",
                ("ltx-generate", "ltx-cli", "ltx"),
                backends=backends,
                log_cb=log_cb
            )
        elif kind == "cortiq_release":
            return install_cortiq(log_cb=log_cb)
        elif kind == "whisper_cmake":
            ok_w, msg_w = install_native_cmake_multi(
                "whisper_cpp",
                "ggml-org/whisper.cpp",
                "https://github.com/ggml-org/whisper.cpp.git",
                ENGINES_ROOT / "Whisper",
                ("whisper-cli", "whisper-server"),
                backends=backends,
                log_cb=log_cb,
            )
            if ok_w:
                # Çok dilli TR/EN hızlı ggml-small.bin modeli yoksa otomatik indir
                w_dir = Path(os.path.expanduser("~/.local/share/whisper"))
                w_dir.mkdir(parents=True, exist_ok=True)
                if not list(w_dir.glob("ggml-*.bin")):
                    mdl_dst = w_dir / "ggml-small.bin"
                    log_cb(">>> [whisper.cpp] Çok dilli ggml-small.bin (TR/EN) indiriliyor...")
                    try:
                        _download_file(
                            "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin",
                            mdl_dst,
                            log_cb,
                        )
                    except Exception as me:
                        log_cb(f"[!] Whisper modeli indirilemedi (elle ekleyebilirsiniz): {me}")
            return ok_w, msg_w
        elif kind == "native_music":
            repos_cfg = json.loads(MUSIC_REPOS_FILE.read_text(encoding="utf-8")) if MUSIC_REPOS_FILE.is_file() else {}
            entry = repos_cfg.get(eng_id, {})
            repo_slug = entry.get("repo") or meta.get("repo", "")
            repo_url = entry.get("repo_url") or f"https://github.com/{repo_slug}.git"
            keep_prefixes = tuple(p.lower() for p in (entry.get("keep_prefixes") or (eng_id,)))
            return install_native_cmake_multi(
                eng_id, repo_slug, repo_url, ENGINES_ROOT / meta["target_dir"].removeprefix("engines/"), keep_prefixes, backends=backends, log_cb=log_cb
            )
    except Exception as e:
        log_cb(i18n.tr("logs.installer.install_err", eng_id=eng_id, err=e))
        return False, str(e)


if __name__ == "__main__":
    args = sys.argv[1:]
    backends = ALL_BACKENDS
    targets = []

    for a in args:
        if a == "--core":
            targets.extend(["llama_cpp", "sd_cpp", "cortiq"])
        elif a == "--music":
            targets.extend(MUSIC_ENGINE_IDS)
        elif a == "--video":
            targets.extend(VIDEO_ENGINE_IDS)
        elif a == "--all":
            targets.extend(ENGINES_CATALOG.keys())
        elif a.startswith("--backends="):
            val = a.split("=", 1)[1].lower()
            backends = ALL_BACKENDS if val == "all" else tuple(x.strip() for x in val.split(",") if x.strip())
        elif a.startswith("--backend="):
            val = a.split("=", 1)[1].lower()
            backends = ALL_BACKENDS if val == "all" else (val,)
        elif a in ENGINES_CATALOG:
            targets.append(a)

    if not targets:
        targets = ["llama_cpp", "sd_cpp", "cortiq"]

    for t in list(dict.fromkeys(targets)):
        print(f"\n================ {t} ({', '.join(backends)}) ================")
        ok, msg = install_engine(t, log_cb=print, backends=backends)
        print(f"=> {'OK' if ok else 'HATA'}: {msg}")
