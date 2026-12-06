"""
Linux AI Studio — İzole Python Veri Laboratuvarı (Inline Data Lab)
Yerel dil modelinin CSV/Excel/JSON verileri üzerinde halüsinasyon yapmadan gerçek Python
hesaplamaları yapmasını ve matplotlib/PIL ile sohbet içine yüksek çözünürlüklü grafikler
(PNG/SVG) ile temizlenmiş veri çıktıları üretmesini sağlar.
"""
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_BLOCKED_PATTERNS = (
    r"\bsubprocess\b",
    r"\bos\.system\s*\(",
    r"\bos\.popen\s*\(",
    r"\bshutil\.rmtree\s*\(",
    r"\bos\.remove\s*\(",
    r"\bos\.unlink\s*\(",
    r"\brmdir\s*\(",
    r"\bsocket\b",
    r"\bctypes\b",
)


def _check_script_safety(code: str) -> tuple:
    for pat in _BLOCKED_PATTERNS:
        if re.search(pat, code or ""):
            return False, f"Veri Laboratuvarı güvenlik politikası nedeniyle engellenen ifade: {pat}"
    return True, ""


def run_python_data_lab(code: str, title: str = "Veri Analizi", timeout_sec: int = 25, out_root: str = "") -> dict:
    """
    Analitik Python kodunu izole bir geçici çıktı klasöründe (MPLBACKEND=Agg) çalıştırır.
    Üretilen tüm PNG/JPG/SVG grafikler ve CSV/JSON dosyaları yakalanır.
    """
    src = (code or "").strip()
    if not src:
        return {"ok": False, "title": title, "error": "Çalıştırılacak Python kodu boş.", "charts": [], "files": []}

    ok_s, err_s = _check_script_safety(src)
    if not ok_s:
        return {"ok": False, "title": title, "error": err_s, "charts": [], "files": []}

    base_dir = Path(out_root) if out_root else (Path(tempfile.gettempdir()) / "linux_ai_studio_datalab")
    run_dir = base_dir / f"run_{int(time.time() * 1000)}_{os.getpid()}"
    mpl_dir = base_dir / "mpl_cache"
    run_dir.mkdir(parents=True, exist_ok=True)
    mpl_dir.mkdir(parents=True, exist_ok=True)

    # Kullanıcı / model script'ini temiz ön yükleme ile sarmala (dark-friendly matplotlib + otomatik plt.show() yakalama!)
    prelude = f"""import os, sys, json, csv, math, statistics
OUTPUT_DIR = {str(run_dir)!r}
os.makedirs(OUTPUT_DIR, exist_ok=True)
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({{
        "figure.facecolor": "#161b22",
        "axes.facecolor": "#0d1117",
        "axes.edgecolor": "#30363d",
        "axes.labelcolor": "#e6edf3",
        "text.color": "#e6edf3",
        "xtick.color": "#8b949e",
        "ytick.color": "#8b949e",
        "grid.color": "#21262d",
        "savefig.facecolor": "#161b22",
        "figure.dpi": 140,
    }})
    _las_fig_seq = [0]
    def _las_auto_show(*args, **kwargs):
        for fnum in plt.get_fignums():
            fig = plt.figure(fnum)
            _las_fig_seq[0] += 1
            fig.savefig(os.path.join(OUTPUT_DIR, f"chart_{{_las_fig_seq[0]}}.png"), bbox_inches="tight")
        plt.close("all")
    plt.show = _las_auto_show
except Exception:
    plt = None
"""
    epilogue = """
try:
    if plt is not None and plt.get_fignums():
        _las_auto_show()
except Exception:
    pass
"""
    script_path = run_dir / "_datalab_script.py"
    script_path.write_text(prelude + "\n" + src + "\n" + epilogue, encoding="utf-8")

    env = dict(os.environ)
    env["MPLBACKEND"] = "Agg"
    env["MPLCONFIGDIR"] = str(mpl_dir)
    env["PYTHONIOENCODING"] = "utf-8"

    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, str(script_path)],
            cwd=str(run_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=max(5, min(60, int(timeout_sec or 25))),
        )
        elapsed = round(time.time() - t0, 2)
        charts = []
        artifacts = []
        for entry in sorted(run_dir.iterdir()):
            if not entry.is_file() or entry.name == "_datalab_script.py":
                continue
            ext = entry.suffix.lower()
            if ext in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
                charts.append(str(entry))
            else:
                artifacts.append(str(entry))
        return {
            "ok": proc.returncode == 0,
            "title": title or "Veri Analizi",
            "returncode": proc.returncode,
            "elapsed_sec": elapsed,
            "stdout": (proc.stdout or "")[-8000:],
            "stderr": (proc.stderr or "")[-4000:],
            "charts": charts[:8],
            "files": artifacts[:8],
            "output_dir": str(run_dir),
            "code": src,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "title": title or "Veri Analizi",
            "error": f"Python Veri Laboratuvarı zaman aşımına uğradı ({timeout_sec} sn).",
            "charts": [],
            "files": [],
            "code": src,
        }
    except Exception as e:
        return {
            "ok": False,
            "title": title or "Veri Analizi",
            "error": str(e),
            "charts": [],
            "files": [],
            "code": src,
        }
