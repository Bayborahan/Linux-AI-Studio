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

    # Kullanıcı / model script'ini temiz ön yükleme ile sarmala:
    # 1) matplotlib kuruluysa karanlık tema + otomatik plt.show() yakalama
    # 2) matplotlib yoksa (temiz Linux kurulumu / CI) Pillow tabanlı yerleşik plt uyumluluk katmanı!
    prelude = f"""import os, sys, json, csv, math, statistics, types
OUTPUT_DIR = {str(run_dir)!r}
os.makedirs(OUTPUT_DIR, exist_ok=True)
_las_fig_seq = [0]

class _LasPillowPlotter:
    \"\"\"matplotlib kurulu olmayan ortamlarda Pillow ile karanlık temalı PNG grafik üreten hafif plt yedeği.\"\"\"
    def __init__(self):
        self._reset()

    def _reset(self):
        self._has_data = False
        self._size = (760, 440)
        self._title = ""
        self._xlabel = ""
        self._ylabel = ""
        self._ops = []

    def figure(self, figsize=(6, 4), **kwargs):
        w = max(360, min(1400, int(float(figsize[0]) * 120)))
        h = max(240, min(900, int(float(figsize[1]) * 110)))
        self._size = (w, h)
        return self

    def title(self, text, **kwargs):
        self._title = str(text or "")

    def xlabel(self, text, **kwargs):
        self._xlabel = str(text or "")

    def ylabel(self, text, **kwargs):
        self._ylabel = str(text or "")

    def grid(self, *args, **kwargs):
        pass

    def legend(self, *args, **kwargs):
        pass

    def tight_layout(self, *args, **kwargs):
        pass

    def xticks(self, *args, **kwargs):
        pass

    def yticks(self, *args, **kwargs):
        pass

    def bar(self, x, height, color="#38bdf8", **kwargs):
        self._has_data = True
        self._ops.append(("bar", list(x), [float(v) for v in height], str(color or "#38bdf8")))

    def plot(self, *args, color="#38bdf8", **kwargs):
        self._has_data = True
        if len(args) == 1:
            ys = [float(v) for v in args[0]]
            xs = list(range(len(ys)))
        else:
            xs = list(args[0])
            ys = [float(v) for v in args[1]]
        self._ops.append(("plot", xs, ys, str(color or "#38bdf8")))

    def scatter(self, x, y, color="#a78bfa", **kwargs):
        self._has_data = True
        self._ops.append(("scatter", list(x), [float(v) for v in y], str(color or "#a78bfa")))

    def hist(self, data, bins=10, color="#34d399", **kwargs):
        vals = [float(v) for v in data]
        if not vals:
            return
        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1.0
        nb = max(2, int(bins or 10))
        counts = [0] * nb
        for v in vals:
            idx = min(nb - 1, int(((v - lo) / span) * nb))
            counts[idx] += 1
        labels = [f"{{lo + (i + 0.5) * (span / nb):.1f}}" for i in range(nb)]
        self.bar(labels, counts, color=color)

    def get_fignums(self):
        return [1] if self._has_data else []

    def close(self, *args, **kwargs):
        self._reset()

    def savefig(self, path, **kwargs):
        from PIL import Image, ImageDraw
        w, h = self._size
        img = Image.new("RGB", (w, h), "#161b22")
        draw = ImageDraw.Draw(img)
        pad_l, pad_r, pad_t, pad_b = 64, 28, 48, 56
        plot_w = max(80, w - pad_l - pad_r)
        plot_h = max(80, h - pad_t - pad_b)
        draw.rectangle([pad_l, pad_t, w - pad_r, h - pad_b], fill="#0d1117", outline="#30363d", width=1)
        if self._title:
            draw.text((pad_l, 14), self._title[:80], fill="#e6edf3")
        all_y = [v for _, _, ys, _ in self._ops for v in ys] or [0.0, 1.0]
        y_min = min(0.0, min(all_y))
        y_max = max(all_y)
        if y_max <= y_min:
            y_max = y_min + 1.0
        for g in range(5):
            gy = pad_t + int(plot_h * (g / 4.0))
            draw.line([(pad_l, gy), (w - pad_r, gy)], fill="#21262d", width=1)
            val = y_max - (y_max - y_min) * (g / 4.0)
            draw.text((8, gy - 6), f"{{val:.1f}}", fill="#8b949e")
        for kind, xs, ys, col in self._ops:
            n = len(ys)
            if n == 0:
                continue
            if kind == "bar":
                step = plot_w / float(n)
                bw = max(6, int(step * 0.62))
                for i, yv in enumerate(ys):
                    cx = pad_l + int((i + 0.5) * step)
                    x0, x1 = cx - bw // 2, cx + bw // 2
                    y_top = pad_t + int(plot_h * (1.0 - (yv - y_min) / (y_max - y_min)))
                    y_base = pad_t + int(plot_h * (1.0 - (0.0 - y_min) / (y_max - y_min)))
                    draw.rectangle([x0, min(y_top, y_base), x1, max(y_top, y_base)], fill=col)
                    draw.text((max(pad_l, x0), h - pad_b + 8), str(xs[i])[:10], fill="#8b949e")
            else:
                pts = []
                for i, yv in enumerate(ys):
                    px = pad_l + int(plot_w * (i / float(max(1, n - 1)))) if n > 1 else pad_l + plot_w // 2
                    py = pad_t + int(plot_h * (1.0 - (yv - y_min) / (y_max - y_min)))
                    pts.append((px, py))
                if kind == "plot" and len(pts) >= 2:
                    draw.line(pts, fill=col, width=3)
                for px, py in pts:
                    draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=col)
        if self._xlabel:
            draw.text((pad_l + plot_w // 2 - 40, h - 22), self._xlabel[:50], fill="#e6edf3")
        img.save(path, "PNG")

    def show(self, *args, **kwargs):
        if self._has_data:
            _las_fig_seq[0] += 1
            self.savefig(os.path.join(OUTPUT_DIR, f"chart_{{_las_fig_seq[0]}}.png"))
            self._reset()

try:
    if os.environ.get("_LAS_DISABLE_MPL") == "1":
        raise ImportError("forced pillow fallback")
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
    def _las_auto_show(*args, **kwargs):
        for fnum in plt.get_fignums():
            fig = plt.figure(fnum)
            _las_fig_seq[0] += 1
            fig.savefig(os.path.join(OUTPUT_DIR, f"chart_{{_las_fig_seq[0]}}.png"), bbox_inches="tight")
        plt.close("all")
    plt.show = _las_auto_show
except Exception:
    plt = _LasPillowPlotter()
    _las_auto_show = plt.show
    _mpl_mod = types.ModuleType("matplotlib")
    _mpl_mod.use = lambda *a, **k: None
    _mpl_mod.pyplot = plt
    sys.modules.setdefault("matplotlib", _mpl_mod)
    sys.modules.setdefault("matplotlib.pyplot", plt)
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
