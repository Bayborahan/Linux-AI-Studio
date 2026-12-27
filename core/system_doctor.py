"""
Linux AI Studio — Tek Tıkla Linux Sistem Doktoru
Salt-okunur hızlı sistem teşhisi: CPU/RAM/Swap, Disk doluluğu, sıcaklık sensörleri (sensors/hwmon),
en çok kaynak tüketen süreçler, başarısız systemd servisleri ve son journalctl hata kayıtları.
"""
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import psutil
except Exception:
    psutil = None


def _run_ro(cmd: list, timeout: int = 4) -> str:
    if not cmd or not shutil.which(cmd[0]):
        return ""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _read_temperatures() -> dict:
    temps = {}
    if psutil is not None and hasattr(psutil, "sensors_temperatures"):
        try:
            raw = psutil.sensors_temperatures() or {}
            for chip, entries in raw.items():
                vals = []
                for e in entries[:6]:
                    lbl = e.label or chip
                    vals.append({"label": lbl, "current_c": round(float(e.current), 1), "high_c": e.high})
                if vals:
                    temps[chip] = vals
        except Exception:
            pass
    if not temps:
        s_out = _run_ro(["sensors"], timeout=3)
        if s_out:
            temps["sensors_raw"] = s_out[:1800]
    return temps


def _top_processes(limit: int = 8) -> dict:
    if psutil is None:
        return {"top_cpu": _run_ro(["ps", "-eo", "pid,comm,%cpu,%mem", "--sort=-%cpu"])[:1200]}
    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent", "memory_info"]):
        try:
            info = p.info
            rss_mb = round((info["memory_info"].rss / (1024 * 1024)), 1) if info.get("memory_info") else 0.0
            procs.append({
                "pid": info["pid"],
                "name": info["name"] or "",
                "cpu_pct": round(float(info.get("cpu_percent") or 0.0), 1),
                "mem_mb": rss_mb,
                "mem_pct": round(float(info.get("memory_percent") or 0.0), 1),
            })
        except Exception:
            continue
    return {
        "top_mem": sorted(procs, key=lambda x: -x["mem_mb"])[:limit],
        "top_cpu": sorted(procs, key=lambda x: -x["cpu_pct"])[:limit],
    }


def _disk_summary() -> list:
    out = []
    if psutil is not None:
        seen = set()
        for part in psutil.disk_partitions(all=False):
            if part.mountpoint in seen or part.fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay"):
                continue
            seen.add(part.mountpoint)
            try:
                u = psutil.disk_usage(part.mountpoint)
                out.append({
                    "mount": part.mountpoint,
                    "fstype": part.fstype,
                    "total_gb": round(u.total / (1024 ** 3), 1),
                    "used_gb": round(u.used / (1024 ** 3), 1),
                    "free_gb": round(u.free / (1024 ** 3), 1),
                    "percent": round(u.percent, 1),
                })
            except Exception:
                continue
    return out


def _runtime_summary() -> dict:
    """Aktif Python çalışma ortamının (dahili runtime / venv / sistem) sağlığını raporlar."""
    exe = sys.executable or ""
    proj_root = Path(__file__).resolve().parent.parent
    mode = "system"
    if str(proj_root / "runtime") in exe:
        mode = "bundled_runtime"
    elif sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        mode = "venv"
    return {
        "mode": mode,
        "python_version": platform.python_version(),
        "executable": exe,
        "prefix": sys.prefix,
    }


def _ai_engines_summary() -> dict:
    """Kurulu ve eksik C++/Rust çıkarım motorlarını hızlıca özetler."""
    try:
        from core.engine_installer import ENGINES_CATALOG, is_engine_installed, get_installed_version
        installed = {}
        missing = []
        for eng_id in ENGINES_CATALOG:
            if is_engine_installed(eng_id):
                installed[eng_id] = get_installed_version(eng_id) or "installed"
            else:
                missing.append(eng_id)
        return {"installed": installed, "missing": missing, "installed_count": len(installed), "total": len(ENGINES_CATALOG)}
    except Exception:
        return {}


def _gpu_summary() -> list:
    """Linux GPU / APU (VRAM+GTT) özetini döndürür."""
    try:
        from core.hardware_detector import HardwareDetector
        out = []
        for g in (HardwareDetector.get_gpu_details() or []):
            out.append({
                "index": g.get("index", 0),
                "name": g.get("name", "GPU"),
                "vendor": g.get("vendor", ""),
                "effective_vram_gb": round(float(g.get("effective_vram_gb") or 0.0), 1),
                "is_igpu": bool(g.get("is_igpu", False)),
            })
        return out
    except Exception:
        return []


def run_system_doctor(focus: str = "all") -> dict:
    """Kapsamlı, güvenli, salt-okunur Linux sistem sağlık teşhis raporu üretir."""
    f = (focus or "all").strip().lower()
    report = {
        "ok": True,
        "focus": f,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "system": {
            "os": platform.platform(),
            "kernel": platform.release(),
            "arch": platform.machine(),
            "cpu_cores": os.cpu_count() or 0,
        },
        "python_runtime": _runtime_summary(),
        "warnings": [],
    }

    try:
        la = os.getloadavg()
        report["system"]["load_avg"] = [round(x, 2) for x in la]
    except Exception:
        pass

    if psutil is not None:
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        report["memory"] = {
            "total_gb": round(vm.total / (1024 ** 3), 1),
            "used_gb": round(vm.used / (1024 ** 3), 1),
            "available_gb": round(vm.available / (1024 ** 3), 1),
            "percent": round(vm.percent, 1),
            "swap_used_gb": round(sw.used / (1024 ** 3), 1),
            "swap_total_gb": round(sw.total / (1024 ** 3), 1),
        }
        if vm.percent >= 88.0:
            report["warnings"].append(f"Yüksek RAM kullanımı: %{vm.percent:.1f}")
        report["cpu_percent"] = round(psutil.cpu_percent(interval=0.15), 1)

    if f in ("all", "disk"):
        disks = _disk_summary()
        report["disks"] = disks
        for d in disks:
            if d["percent"] >= 90.0:
                report["warnings"].append(f"Disk kritik dolulukta: {d['mount']} (%{d['percent']})")

    if f in ("all", "thermals", "performance"):
        temps = _read_temperatures()
        report["temperatures"] = temps
        for chip, entries in temps.items():
            if isinstance(entries, list):
                for e in entries:
                    if e.get("current_c", 0) >= 85.0:
                        report["warnings"].append(f"Yüksek sıcaklık ({chip}/{e['label']}): {e['current_c']}°C")

    if f in ("all", "performance"):
        report["processes"] = _top_processes(limit=8)

    if f in ("all", "errors"):
        j_err = _run_ro(["journalctl", "-p", "err", "-n", "20", "--no-pager", "-q"], timeout=4)
        failed_u = _run_ro(["systemctl", "--failed", "--no-pager", "--plain"], timeout=3)
        report["journal_errors"] = j_err[-3000:] if j_err else "(Hata kaydı yok veya erişim kısıtlı)"
        report["failed_units"] = failed_u[:1200] if failed_u else "(Başarısız servis yok)"
        if failed_u and "failed" in failed_u.lower() and "0 loaded units" not in failed_u.lower():
            report["warnings"].append("Başarısız systemd servis(ler)i tespit edildi.")

    if f in ("all", "network"):
        net_brief = _run_ro(["ip", "-brief", "addr"], timeout=3)
        report["network_interfaces"] = net_brief[:1200]

    if f in ("all", "performance", "thermals", "ai"):
        gpus = _gpu_summary()
        if gpus:
            report["gpus"] = gpus

    if f in ("all", "engines", "ai"):
        eng = _ai_engines_summary()
        if eng:
            report["engines"] = eng

    return report


def collect_system_doctor_snapshot() -> dict:
    """Ajan Studio ve Telegram köprüsü için standartlaştırılmış sistem sağlık özeti döndürür."""
    snap = run_system_doctor("all")
    snap["ram"] = dict(snap.get("memory") or {})
    temps = snap.get("temperatures") or {}
    gpu_temp = 0.0
    for chip, entries in temps.items():
        if isinstance(entries, list) and any(k in chip.lower() for k in ("amdgpu", "nvidia", "radeon", "nouveau", "gpu")):
            for e in entries:
                gpu_temp = max(gpu_temp, float(e.get("current_c") or 0.0))
    for g in (snap.get("gpus") or []):
        if "temp_c" not in g:
            g["temp_c"] = round(gpu_temp, 1)
    return snap


def format_system_doctor_markdown(snap: dict) -> str:
    """Sistem Doktoru raporunu okunabilir Markdown özetine dönüştürür."""
    if not isinstance(snap, dict):
        return "Sistem verisi alınamadı."
    sys_i = snap.get("system") or {}
    mem = snap.get("memory") or snap.get("ram") or {}
    lines = [
        f"## 🩺 Linux Sistem Doktoru ({snap.get('timestamp', '')})",
        f"- **Sistem:** {sys_i.get('os', '')} ({sys_i.get('cpu_cores', 0)} çekirdek)",
        f"- **CPU Kullanımı:** %{snap.get('cpu_percent', 0)}",
    ]
    if mem:
        lines.append(
            f"- **RAM:** {mem.get('used_gb', 0)} / {mem.get('total_gb', 0)} GB (%{mem.get('percent', 0)}) • "
            f"Swap: {mem.get('swap_used_gb', 0)} / {mem.get('swap_total_gb', 0)} GB"
        )
    gpus = snap.get("gpus") or []
    if gpus:
        for g in gpus:
            t_str = f" • {g['temp_c']}°C" if g.get("temp_c") else ""
            lines.append(f"- **GPU:** {g.get('name', 'GPU')} ({g.get('effective_vram_gb', 0)} GB{t_str})")
    disks = snap.get("disks") or []
    if disks:
        lines.append("\n### Diskler")
        for d in disks[:6]:
            lines.append(f"- `{d.get('mount', '/')}`: {d.get('used_gb', 0)} / {d.get('total_gb', 0)} GB (%{d.get('percent', 0)})")
    warns = snap.get("warnings") or []
    if warns:
        lines.append("\n### ⚠ Uyarılar")
        for w in warns:
            lines.append(f"- {w}")
    else:
        lines.append("\n✅ Kritik sistem uyarısı tespit edilmedi.")
    return "\n".join(lines)
