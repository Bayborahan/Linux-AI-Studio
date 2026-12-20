import os
import re
import glob
import shutil
import platform
import subprocess
from pathlib import Path
from core.engine_installer import get_engines_root
import psutil


def get_drm_card_map() -> dict:
    """Linux /sys/class/drm/cardX arayüzünden her GPU'nun PCI slotu, VRAM ve GTT kapasitesini okur."""
    card_map = {}
    drm_base = "/sys/class/drm"
    if not os.path.isdir(drm_base):
        return card_map

    for c in sorted(os.listdir(drm_base)):
        if not re.match(r"^card\d+$", c):
            continue
        c_idx = int(c.replace("card", ""))
        dev_dir = f"{drm_base}/{c}/device"
        if not os.path.isdir(dev_dir):
            continue

        v_tot, g_tot = 0, 0
        try:
            with open(f"{dev_dir}/mem_info_vram_total", "r") as f:
                v_tot = int(f.read().strip())
        except Exception:
            pass
        try:
            with open(f"{dev_dir}/mem_info_gtt_total", "r") as f:
                g_tot = int(f.read().strip())
        except Exception:
            pass

        pci_slot = ""
        uevent_file = f"{dev_dir}/uevent"
        if os.path.exists(uevent_file):
            try:
                with open(uevent_file, "r") as f:
                    for line in f:
                        if line.startswith("PCI_SLOT_NAME="):
                            pci_slot = line.strip().split("=", 1)[1]
                            break
            except Exception:
                pass

        vendor_hex = ""
        try:
            with open(f"{dev_dir}/vendor", "r") as f:
                vendor_hex = f.read().strip().lower()
        except Exception:
            pass

        c_name = ""
        if pci_slot and shutil.which("lspci"):
            try:
                out = subprocess.check_output(["lspci", "-s", pci_slot], text=True, stderr=subprocess.DEVNULL, timeout=2).strip()
                c_name = out.split(": ", 1)[-1] if ": " in out else out
            except Exception:
                pass

        v_gb = round(v_tot / (1024 ** 3), 2)
        g_gb = round(g_tot / (1024 ** 3), 2)
        # 4 GB altındaki sabit UMA + büyük GTT havuzu = AMD APU / iGPU (örn. Radeon 780M)
        is_igpu = (v_tot > 0 and v_tot < 4 * (1024 ** 3) and g_tot >= 4 * (1024 ** 3)) or any(
            k in c_name.lower() for k in ("phoenix", "raphael", "cezanne", "renoir", "rembrandt", "780m", "760m", "680m", "uhd", "iris", "radeon graphics")
        )
        vendor = "amd" if vendor_hex == "0x1002" else ("nvidia" if vendor_hex == "0x10de" else ("intel" if vendor_hex == "0x8086" else "other"))

        if vendor in ("amd", "nvidia", "intel") or v_tot > 0:
            card_map[c_idx] = {
                "card_idx": c_idx,
                "pci_slot": pci_slot,
                "name": c_name or f"GPU (card{c_idx})",
                "vendor": vendor,
                "is_igpu": is_igpu,
                "vram_total_gb": v_gb,
                "gtt_total_gb": g_gb
            }
    return card_map


def _query_nvidia_smi_gpus() -> list:
    """NVIDIA sürücüsü yüklüyse nvidia-smi üzerinden GPU adı, toplam ve kullanılan VRAM (GB) bilgisini okur."""
    if not shutil.which("nvidia-smi"):
        return []
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,memory.used",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
        gpus = []
        for raw_ln in out.splitlines():
            parts = [p.strip() for p in raw_ln.split(",")]
            if len(parts) < 4:
                continue
            try:
                idx = int(parts[0])
                name = parts[1]
                tot_gb = round(float(parts[2]) / 1024.0, 2)
                used_gb = round(float(parts[3]) / 1024.0, 2)
                gpus.append({"nv_index": idx, "name": name, "vram_total_gb": tot_gb, "vram_used_gb": used_gb})
            except Exception:
                continue
        return gpus
    except Exception:
        return []


def get_cuda_lib_dirs() -> list:
    """Sistemde kurulu CUDA çalışma zamanı kütüphane dizinlerini (lib64) bulur."""
    cands = []
    for env_k in ("CUDA_HOME", "CUDA_PATH"):
        v = (os.environ.get(env_k) or "").strip()
        if v:
            cands.append(Path(v) / "lib64")
            cands.append(Path(v) / "lib")
    cands.extend([
        Path("/usr/local/cuda/lib64"),
        Path("/opt/cuda/lib64"),
        Path("/opt/cuda/targets/x86_64-linux/lib"),
    ])
    for ver_dir in sorted(Path("/usr/local").glob("cuda-*"), reverse=True):
        cands.append(ver_dir / "lib64")
    found = []
    seen = set()
    for p in cands:
        try:
            rp = str(p.resolve()) if p.exists() else ""
        except Exception:
            rp = ""
        if rp and os.path.isdir(rp) and rp not in seen:
            seen.add(rp)
            found.append(rp)
    return found


def build_ld_library_path(primary_dir, backend: str = "", base_env: dict = None) -> str:
    """Motor dizini + (CUDA ise) sistem CUDA lib64 yollarını mevcut LD_LIBRARY_PATH önüne ekler."""
    parts = []
    if primary_dir:
        parts.append(str(primary_dir))
    if str(backend or "").lower() == "cuda":
        for d in get_cuda_lib_dirs():
            if d not in parts:
                parts.append(d)
    existing = ((base_env if base_env is not None else os.environ).get("LD_LIBRARY_PATH") or "").strip()
    if existing:
        parts.append(existing)
    return ":".join(p for p in parts if p)


def read_drm_vram_used_gb(card_idx: int = 0, is_igpu: bool = None) -> float:
    """Tray-AI yöntemi: iGPU'da VRAM+GTT (paylaşımlı UMA), ayrık AMD/NVIDIA GPU'da fiziksel VRAM kullanımını GB olarak okur."""
    dev_dir = f"/sys/class/drm/card{card_idx}/device"
    vram_used_b = 0
    gtt_used_b = 0
    vram_tot_b = 0
    has_sysfs_mem = False

    for fname, target in (
        ("mem_info_vram_used", "vu"),
        ("mem_info_gtt_used", "gu"),
        ("mem_info_vram_total", "vt"),
    ):
        p = f"{dev_dir}/{fname}"
        if os.path.exists(p):
            has_sysfs_mem = True
            try:
                val = int(Path(p).read_text().strip())
                if target == "vu":
                    vram_used_b = val
                elif target == "gu":
                    gtt_used_b = val
                else:
                    vram_tot_b = val
            except Exception:
                pass

    if not has_sysfs_mem and not is_igpu:
        nv_list = _query_nvidia_smi_gpus()
        if nv_list:
            try:
                ci = int(card_idx)
            except Exception:
                ci = 0
            pick = next((x for x in nv_list if x["nv_index"] == ci), nv_list[0])
            return round(float(pick.get("vram_used_gb") or 0.0), 2)

    if is_igpu is None:
        is_igpu = (vram_tot_b > 0 and vram_tot_b < 4 * (1024 ** 3))

    if is_igpu:
        return round((vram_used_b + gtt_used_b) / (1024 ** 3), 2)
    return round(vram_used_b / (1024 ** 3), 2)


class HardwareDetector:
    _gpu_cache = None
    _cpu_name_cache = None
    _backends_cache = None

    @staticmethod
    def _short_gpu_name(raw_name: str) -> str:
        clean = re.sub(r"\s*\(rev\s+[0-9a-f]+\)", "", raw_name or "", flags=re.IGNORECASE)
        clean = clean.replace("Advanced Micro Devices, Inc. [AMD/ATI] ", "AMD ")
        clean = clean.replace("NVIDIA Corporation ", "NVIDIA ")
        clean = clean.replace("Intel Corporation ", "Intel ")
        return clean.strip()

    @classmethod
    def _find_llama_server_bin(cls) -> Path:
        root = get_engines_root() / "LLM"
        for backend in ("vulkan", "cuda", "cpu"):
            cand = root / backend / "llama-server"
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand
        return None

    @classmethod
    def get_gpu_details(cls, force: bool = False) -> list:
        """
        Tray-AI kanıtlanmış algoritması:
        1) Önce kurulu llama-server --list-devices çıktısından gerçek Vulkan/ROCm/CUDA ID'lerini ve
           sürücünün bildirdiği kesin toplam VRAM/UMA (MiB -> GB) kapasitesini okur.
        2) Her cihazı /sys/class/drm/cardX ile eşleştirerek canlı DRM VRAM okuması (drm_card, is_igpu) sağlar.
        3) llama-server henüz yoksa doğrudan DRM sysfs + nvidia-smi verisine düşer.
        """
        if cls._gpu_cache is not None and not force:
            return [dict(g) for g in cls._gpu_cache]

        drm_cards = get_drm_card_map()
        gpus = []
        seen_keys = set()

        bin_path = cls._find_llama_server_bin()
        if bin_path is not None:
            try:
                eng_dir = str(bin_path.parent)
                env = os.environ.copy()
                env["LD_LIBRARY_PATH"] = f"{eng_dir}:{env.get('LD_LIBRARY_PATH', '')}"
                out = subprocess.check_output(
                    [str(bin_path), "--list-devices"],
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=5,
                    cwd=eng_dir,
                    env=env
                )
                for line in out.splitlines():
                    m = re.match(
                        r"^\s*((?:Vulkan|ROCm|HIP|CUDA|Metal|SYCL)\d+)\s*:\s*(.+?)\s*\((\d+)\s*MiB(?:,\s*(\d+)\s*MiB\s*free)?",
                        line,
                        re.IGNORECASE
                    )
                    if not m:
                        continue
                    dev_id_str = m.group(1).strip()
                    dev_name = m.group(2).strip()
                    vram_mib = int(m.group(3))
                    if "llvmpipe" in dev_name.lower():
                        continue

                    idx_m = re.search(r"(\d+)$", dev_id_str)
                    dev_idx = int(idx_m.group(1)) if idx_m else len(gpus)
                    backend = re.sub(r"\d+$", "", dev_id_str)
                    dedup_key = dev_id_str.lower()
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    d_low = dev_name.lower()
                    is_vk_igpu = any(
                        k in d_low for k in (
                            "radeon(tm) graphics", "780m", "760m", "680m", "phoenix",
                            "raphael", "cezanne", "renoir", "rembrandt", "vega", "uhd", "iris", "integrated", "apu"
                        )
                    )

                    # DRM kart eşleştirme (iGPU <-> iGPU, dGPU <-> dGPU)
                    matched_drm = dev_idx
                    matched_is_igpu = is_vk_igpu
                    matched_gtt = 0.0
                    matched_vendor = "amd" if ("amd" in d_low or "radeon" in d_low or "radv" in d_low) else ("nvidia" if "nvidia" in d_low else "other")

                    for c_idx, c_info in drm_cards.items():
                        if is_vk_igpu and c_info["is_igpu"]:
                            matched_drm = c_idx
                            matched_is_igpu = True
                            matched_gtt = c_info["gtt_total_gb"]
                            matched_vendor = c_info["vendor"]
                            break
                        elif (not is_vk_igpu) and (not c_info["is_igpu"]):
                            matched_drm = c_idx
                            matched_is_igpu = False
                            matched_gtt = c_info["gtt_total_gb"]
                            matched_vendor = c_info["vendor"]
                            break

                    vram_gb = round(vram_mib / 1024.0, 2)
                    # iGPU UMA Auto'da sürücü bazen küçük UMA yerine tam GTT havuzunu verir; hangisi büyükse gerçek kapasite odur
                    eff_gb = max(vram_gb, matched_gtt) if matched_is_igpu else vram_gb

                    gpus.append({
                        "index": len(gpus),
                        "vk_index": dev_idx,
                        "drm_card": matched_drm,
                        "is_igpu": matched_is_igpu,
                        "vendor": matched_vendor,
                        "backend": backend,
                        "vulkan_device": dev_id_str,
                        "name": cls._short_gpu_name(dev_name),
                        "vram_total_gb": vram_gb,
                        "gtt_total_gb": matched_gtt,
                        "effective_vram_gb": round(eff_gb, 2)
                    })
            except Exception:
                pass

        # Fallback: llama-server henüz kurulmadıysa DRM sysfs + nvidia-smi kullan
        if not gpus:
            nv_gpus = _query_nvidia_smi_gpus()
            nv_cursor = 0
            for c_idx, c_info in drm_cards.items():
                v_tot = c_info["vram_total_gb"]
                g_name = c_info["name"]
                if c_info["vendor"] == "nvidia" and v_tot <= 0.0 and nv_cursor < len(nv_gpus):
                    v_tot = nv_gpus[nv_cursor]["vram_total_gb"]
                    if nv_gpus[nv_cursor].get("name"):
                        g_name = nv_gpus[nv_cursor]["name"]
                    nv_cursor += 1
                eff_gb = c_info["gtt_total_gb"] if (c_info["is_igpu"] and c_info["gtt_total_gb"] > 0) else v_tot
                gpus.append({
                    "index": len(gpus),
                    "vk_index": c_idx,
                    "drm_card": c_idx,
                    "is_igpu": c_info["is_igpu"],
                    "vendor": c_info["vendor"],
                    "backend": "CUDA" if c_info["vendor"] == "nvidia" and shutil.which("nvidia-smi") else "GPU",
                    "vulkan_device": "",
                    "name": cls._short_gpu_name(g_name),
                    "vram_total_gb": v_tot,
                    "gtt_total_gb": c_info["gtt_total_gb"],
                    "effective_vram_gb": round(eff_gb, 2)
                })
            # DRM kartı görünmeyen headless/konteyner NVIDIA GPU'ları da ekle
            while nv_cursor < len(nv_gpus):
                nv = nv_gpus[nv_cursor]
                nv_cursor += 1
                gpus.append({
                    "index": len(gpus),
                    "vk_index": nv["nv_index"],
                    "drm_card": nv["nv_index"],
                    "is_igpu": False,
                    "vendor": "nvidia",
                    "backend": "CUDA",
                    "vulkan_device": f"CUDA{nv['nv_index']}",
                    "name": cls._short_gpu_name(nv["name"]),
                    "vram_total_gb": nv["vram_total_gb"],
                    "gtt_total_gb": 0.0,
                    "effective_vram_gb": nv["vram_total_gb"],
                })

        for i, g in enumerate(gpus):
            g["index"] = i

        cls._gpu_cache = [dict(g) for g in gpus]
        return gpus

    @classmethod
    def get_system_summary(cls) -> dict:
        vm = psutil.virtual_memory()
        if cls._cpu_name_cache is None:
            cpu_name = platform.processor() or "x86_64 CPU"
            try:
                with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                    for line in f:
                        if line.lower().startswith("model name"):
                            cpu_name = line.split(":", 1)[1].strip()
                            break
            except Exception:
                pass
            cls._cpu_name_cache = cpu_name
        cpu_name = cls._cpu_name_cache

        gpu_details = cls.get_gpu_details()
        gpu_strings = []
        for g in gpu_details:
            dev_tag = f" [{g['vulkan_device']}]" if g.get("vulkan_device") else ""
            if g["is_igpu"]:
                gpu_strings.append(f"{g['name']} ({g['effective_vram_gb']:.1f} GB UMA/GTT){dev_tag}")
            elif g["effective_vram_gb"] > 0:
                gpu_strings.append(f"{g['name']} ({g['effective_vram_gb']:.1f} GB VRAM){dev_tag}")
            else:
                gpu_strings.append(f"{g['name']}{dev_tag}")

        if cls._backends_cache is None:
            bks = ["CPU"]
            if shutil.which("vulkaninfo") or Path("/usr/lib/x86_64-linux-gnu/libvulkan.so.1").exists() or Path("/usr/lib/libvulkan.so.1").exists():
                bks.append("Vulkan")
            if shutil.which("nvidia-smi") or any(g["vendor"] == "nvidia" for g in gpu_details):
                bks.append("CUDA")
            cls._backends_cache = bks
        backends = list(cls._backends_cache)

        return {
            "cpu": cpu_name,
            "ram_total_gb": round(vm.total / (1024 ** 3), 1),
            "ram_available_gb": round(vm.available / (1024 ** 3), 1),
            "gpus": gpu_strings,
            "gpu_details": gpu_details,
            "backends_available": backends
        }

    @classmethod
    def resolve_allocated_gpu(cls, alloc_cfg: dict) -> dict:
        summary = cls.get_system_summary()
        details = summary.get("gpu_details", [])
        engine = (alloc_cfg or {}).get("engine") or "Vulkan"
        p_key = (alloc_cfg or {}).get("primary_gpu") or "auto"
        s_key = (alloc_cfg or {}).get("secondary_gpu") or "none"

        is_multi = False
        active_gpus = []
        primary = None

        if p_key == "cpu" or engine.lower().startswith("cpu"):
            primary = {
                "index": -1, "vk_index": -1, "drm_card": -1,
                "name": f"CPU ({summary['cpu']})", "vendor": "cpu",
                "vram_total_gb": 0.0, "gtt_total_gb": 0.0, "effective_vram_gb": 0.0,
                "is_cpu": True, "is_igpu": False, "vulkan_device": ""
            }
        elif p_key == "multi_gpu" and len(details) >= 2:
            is_multi = True
            active_gpus = list(details)
            tot_vram = round(sum(g["effective_vram_gb"] for g in details), 2)
            names = " + ".join(f"GPU {g['index']} ({g['effective_vram_gb']:.1f}G)" for g in details)
            primary = {
                "index": 0, "vk_index": 0, "drm_card": details[0]["drm_card"],
                "name": f"Multi-GPU: {names}", "vendor": details[0]["vendor"],
                "vram_total_gb": round(sum(g["vram_total_gb"] for g in details), 2),
                "gtt_total_gb": round(sum(g["gtt_total_gb"] for g in details), 2),
                "effective_vram_gb": tot_vram,
                "is_cpu": False, "is_igpu": False, "is_multi": True, "vulkan_device": ""
            }
        elif p_key.startswith("gpu_"):
            try:
                idx = int(p_key.split("_", 1)[1])
                if 0 <= idx < len(details):
                    primary = dict(details[idx])
                    primary["is_cpu"] = False
                    active_gpus = [primary]
            except Exception:
                pass

        if primary is None:
            if details:
                primary = dict(details[0])
                primary["is_cpu"] = False
                active_gpus = [primary]
            else:
                primary = {
                    "index": -1, "vk_index": -1, "drm_card": -1,
                    "name": "CPU (GPU algılanmadı)", "vendor": "cpu",
                    "vram_total_gb": 0.0, "gtt_total_gb": 0.0, "effective_vram_gb": 0.0,
                    "is_cpu": True, "is_igpu": False, "vulkan_device": ""
                }

        effective_p_key = f"gpu_{primary['index']}" if (not primary.get("is_cpu") and not is_multi) else p_key
        secondary = None
        if s_key == "cpu":
            secondary = {"mode": "cpu", "name": "Sistem RAM / CPU", "effective_vram_gb": summary["ram_total_gb"]}
        elif s_key.startswith("gpu_") and s_key != effective_p_key and not is_multi:
            try:
                sidx = int(s_key.split("_", 1)[1])
                if 0 <= sidx < len(details):
                    sd = details[sidx]
                    secondary = {
                        "mode": f"gpu_{sidx}", "index": sidx,
                        "name": f"GPU {sidx}: {sd['name']}",
                        "vram_total_gb": sd["vram_total_gb"],
                        "effective_vram_gb": sd["effective_vram_gb"]
                    }
            except Exception:
                pass

        return {
            "engine": engine,
            "primary_key": effective_p_key,
            "secondary_key": "none" if secondary is None else s_key,
            "is_multi_gpu": is_multi,
            "active_gpus": active_gpus,
            "primary": primary,
            "secondary": secondary,
            "ram_total_gb": summary["ram_total_gb"],
            "ram_available_gb": summary["ram_available_gb"]
        }

    @classmethod
    def _vendor_local_index(cls, target_gpu: dict, all_gpus: list, vendor: str) -> str:
        """CUDA (nvidia) veya ROCm (amd) için Vulkan sırasından bağımsız, üretici içi gerçek cihaz indeksini döndürür."""
        same_vendor = [g for g in all_gpus if g.get("vendor") == vendor]
        for local_i, g in enumerate(same_vendor):
            if g.get("index") == target_gpu.get("index"):
                return str(local_i)
        return str(target_gpu.get("vk_index", target_gpu.get("index", 0)))

    @classmethod
    def build_runtime_profile(cls, category: str, alloc_cfg: dict) -> dict:
        """
        Vulkan, ROCm ve CUDA için birbirini ezmeden izole ortam değişkeni ve CLI bayrakları üretir.
        """
        resolved = cls.resolve_allocated_gpu(alloc_cfg)
        all_gpus = cls.get_gpu_details()
        engine_raw = str(resolved["engine"] or "vulkan").lower()
        backend = "cpu" if resolved["primary"].get("is_cpu") else engine_raw.split()[0]
        if backend not in ("vulkan", "cuda", "cpu", "cortiq"):
            backend = "vulkan"

        env = {}
        extra_args = []
        p_key = resolved["primary_key"]
        s_key = resolved["secondary_key"]
        prim = resolved["primary"]

        def _set_backend_visible(gpu_list: list):
            if backend == "vulkan":
                env["GGML_VK_VISIBLE_DEVICES"] = ",".join(str(g.get("vk_index", g["index"])) for g in gpu_list)
            elif backend == "cuda":
                env["CUDA_VISIBLE_DEVICES"] = ",".join(cls._vendor_local_index(g, all_gpus, "nvidia") for g in gpu_list)
            elif backend == "rocm":
                csv_ids = ",".join(cls._vendor_local_index(g, all_gpus, "amd") for g in gpu_list)
                env["HIP_VISIBLE_DEVICES"] = csv_ids
                env["ROCR_VISIBLE_DEVICES"] = csv_ids

        if category == "llm" and backend != "cpu":
            if resolved["is_multi_gpu"] and len(resolved["active_gpus"]) >= 2:
                _set_backend_visible(resolved["active_gpus"])
                props = []
                for g in resolved["active_gpus"]:
                    hr = 4.0 if g.get("is_igpu") else 1.5
                    props.append(f"{max(0.5, float(g.get('effective_vram_gb', 4.0)) - hr):.1f}")
                extra_args.extend(["--split-mode", "layer", "--main-gpu", "0", "-ts", ",".join(props)])
            else:
                _set_backend_visible([prim])
                extra_args.extend(["--split-mode", "none", "--main-gpu", "0"])

            if s_key == "cpu":
                extra_args.append("-nkvo")
            elif (not resolved["is_multi_gpu"]) and s_key.startswith("gpu_") and s_key != p_key:
                extra_args.append("-nkvo")

        elif category in ("photo", "video") and backend != "cpu":
            if not resolved["is_multi_gpu"] and p_key.startswith("gpu_"):
                _set_backend_visible([prim])
            if s_key == "cpu":
                extra_args.extend(["--clip-on-cpu", "--vae-on-cpu"])

        elif category == "music" and backend != "cpu":
            if not resolved["is_multi_gpu"] and p_key.startswith("gpu_"):
                _set_backend_visible([prim])

        return {
            "backend": backend,
            "env": env,
            "extra_args": extra_args,
            "resolved": resolved
        }

    @classmethod
    def build_cortiq_env(cls, hw_profile: dict, preferred_backend: str = "") -> dict:
        """
        Herhangi bir sistem (ayrık GPU, iGPU/APU, çoklu GPU, CPU) için Cortiq CMF ortam değişkenlerini üretir.
        cortiq ikilisi adaptör seçimini CMF_GPU_ADAPTER ve UMA/VRAM bütçesini CMF_GPU_VRAM_MB üzerinden okur.
        """
        resolved = (hw_profile or {}).get("resolved") or {}
        prim = resolved.get("primary") or {}
        backend = (preferred_backend or (hw_profile or {}).get("backend") or "vulkan").lower().split()[0]
        c_env = {}

        if backend == "cpu" or prim.get("is_cpu"):
            c_env["CMF_GPU"] = "0"
            return c_env

        if backend == "cuda":
            c_env["CMF_GPU"] = "cuda"
            c_env["CMF_ZIMAGE_GPU"] = "1"
            c_env["CMF_QI21_GPU"] = "1"
            cuda_vis = ((hw_profile or {}).get("env") or {}).get("CUDA_VISIBLE_DEVICES")
            if cuda_vis:
                c_env["CUDA_VISIBLE_DEVICES"] = str(cuda_vis)
            return c_env

        c_env["CMF_GPU"] = "wgpu"
        c_env["WGPU_BACKEND"] = "vulkan"
        c_env["CMF_ZI_WGPU"] = "1"
        c_env["CMF_ZIMAGE_GPU"] = "1"
        c_env["CMF_ZI_ANY_SUBGROUP"] = "1"
        c_env["CMF_ZI_VAE"] = "1"
        c_env["CMF_QI21_GPU"] = "1"
        if not resolved.get("is_multi_gpu"):
            pname = re.sub(r"\s*\([^)]*\)", "", str(prim.get("name") or "")).strip()
            if pname:
                c_env["CMF_GPU_ADAPTER"] = pname

        # Paylaşımlı UMA/iGPU sistemlerde gerçek bellek havuzunu %80 güvenli tavanla Cortiq'e bildir
        eff_gb = float(prim.get("effective_vram_gb") or 0.0)
        if prim.get("is_igpu") and eff_gb >= 12.0:
            c_env["CMF_GPU_VRAM_MB"] = str(int(eff_gb * 1024 * 0.80))

        return c_env
