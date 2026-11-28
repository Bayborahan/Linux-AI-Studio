import os
import re
import concurrent.futures
from pathlib import Path
import requests
from PyQt6.QtCore import QThread, pyqtSignal
from core.gguf_metadata import infer_quant_from_name, format_size_bytes
from core.hf.catalog import (
    HF_BASE, HF_API, _MODEL_FILE_EXTS, _IGNORE_FILES,
    get_hf_headers, matches_category_and_subtab, _build_api_queries
)


class HFSearchWorker(QThread):
    """Belirli (kategori, alt_sekme, arama, sıralama) için paralel Hugging Face API araması + sıkı izolasyon."""
    results_ready = pyqtSignal(str, str, str, list, str)  # (category, subtab, req_key, items, err)

    def __init__(self, category: str, subtab: str, query: str, sort_by: str, req_key: str, parent=None):
        super().__init__(parent)
        self.category = category
        self.subtab = subtab
        self.query = query
        self.sort_by = sort_by
        self.req_key = req_key

    def run(self):
        headers = get_hf_headers()
        q_list = _build_api_queries(self.category, self.subtab, self.query, self.sort_by)
        raw_by_id = {}
        last_err = ""

        def _fetch(params):
            sess = requests.Session()
            r = sess.get(f"{HF_API}/models", params=params, headers=headers, timeout=18)
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, list) else []

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, len(q_list)))) as pool:
                futs = [pool.submit(_fetch, p) for p in q_list]
                for f in concurrent.futures.as_completed(futs):
                    try:
                        for item in f.result():
                            rid = item.get("id") or item.get("modelId")
                            if rid and rid not in raw_by_id:
                                raw_by_id[rid] = item
                    except Exception as e:
                        last_err = str(e)

            filtered = []
            for rid, item in raw_by_id.items():
                ok, fmts = matches_category_and_subtab(item, self.category, self.subtab)
                if not ok:
                    continue
                author = item.get("author") or (rid.split("/", 1)[0] if "/" in rid else "")
                name = rid.split("/", 1)[1] if "/" in rid else rid
                filtered.append({
                    "id": rid,
                    "author": author,
                    "name": name,
                    "category": self.category,
                    "subtab": self.subtab,
                    "pipeline_tag": str(item.get("pipeline_tag") or ""),
                    "downloads": int(item.get("downloads") or 0),
                    "likes": int(item.get("likes") or 0),
                    "trending": float(item.get("trendingScore") or 0.0),
                    "last_modified": str(item.get("lastModified") or "")[:10],
                    "gated": bool(item.get("gated")),
                    "tags": list(item.get("tags") or [])[:12],
                    "formats": fmts,
                })

            # Seçili sıralama kriterine göre kesin sırala
            if self.sort_by == "downloads":
                filtered.sort(key=lambda x: x["downloads"], reverse=True)
            elif self.sort_by == "likes":
                filtered.sort(key=lambda x: x["likes"], reverse=True)
            elif self.sort_by == "lastModified":
                filtered.sort(key=lambda x: x["last_modified"], reverse=True)
            else:
                filtered.sort(key=lambda x: (x["trending"], x["likes"], x["downloads"]), reverse=True)

            err_out = "" if filtered else (last_err if not raw_by_id else "")
            self.results_ready.emit(self.category, self.subtab, self.req_key, filtered[:60], err_out)
        except Exception as e:
            self.results_ready.emit(self.category, self.subtab, self.req_key, [], str(e))


class HFRepoDetailWorker(QThread):
    """Seçilen deponun tüm dosya ağacını (quant'lar, parçalı dosyalar, mmproj) ve README model kartını çeker."""
    detail_ready = pyqtSignal(str, dict, str)  # (repo_id, detail_dict, err)

    def __init__(self, repo_id: str, category: str, subtab: str, parent=None):
        super().__init__(parent)
        self.repo_id = repo_id
        self.category = category
        self.subtab = subtab

    def run(self):
        headers = get_hf_headers()
        sess = requests.Session()
        try:
            # 1) Depo dosya ağacı (recursive)
            tree_url = f"{HF_API}/models/{self.repo_id}/tree/main"
            r_tree = sess.get(tree_url, params={"recursive": "true"}, headers=headers, timeout=20)
            tree_items = r_tree.json() if r_tree.status_code == 200 and isinstance(r_tree.json(), list) else []

            # 2) README.md model kartı (YAML frontmatter dahil tam metin — 65 KB)
            readme_txt = ""
            try:
                r_md = sess.get(f"{HF_BASE}/{self.repo_id}/raw/main/README.md", headers=headers, timeout=14)
                if r_md.status_code == 200:
                    readme_txt = r_md.text[:65000]
            except Exception:
                pass

            files_grouped, mmproj_files = self._process_tree(tree_items)
            self.detail_ready.emit(
                self.repo_id,
                {
                    "repo_id": self.repo_id,
                    "category": self.category,
                    "subtab": self.subtab,
                    "files": files_grouped,
                    "mmproj_files": mmproj_files,
                    "readme": readme_txt,
                    "web_url": f"{HF_BASE}/{self.repo_id}"
                },
                ""
            )
        except Exception as e:
            self.detail_ready.emit(self.repo_id, {}, str(e))

    def _process_tree(self, tree_items: list) -> tuple:
        raw_model_files = []
        mmproj_files = []

        for entry in tree_items:
            if not isinstance(entry, dict) or entry.get("type") != "file":
                continue
            rpath = str(entry.get("path") or "")
            if not rpath:
                continue
            fname = os.path.basename(rpath)
            low = fname.lower()
            if low in _IGNORE_FILES or not any(low.endswith(ext) for ext in _MODEL_FILE_EXTS):
                continue

            lfs = entry.get("lfs") if isinstance(entry.get("lfs"), dict) else {}
            size = int(lfs.get("size") or entry.get("size") or 0)
            if low.endswith((".bin", ".pt", ".pth")) and size < 256 * 1024:
                continue

            if "mmproj" in low and low.endswith(".gguf"):
                mmproj_files.append({
                    "rpath": rpath,
                    "filename": fname,
                    "size_bytes": size,
                    "size_str": format_size_bytes(size),
                    "quant": infer_quant_from_name(fname) or "MMPROJ",
                    "parts": [{"rpath": rpath, "size": size}],
                    "parts_count": 1,
                    "format": "GGUF",
                })
            else:
                raw_model_files.append((rpath, fname, size))

        # Alt sekmeye göre gereksiz formatları filtrele (ör. GGUF sekmesinde .gguf, Cortiq sekmesinde .cmf öncelikli)
        if self.subtab == "gguf":
            only_gguf = [x for x in raw_model_files if x[1].lower().endswith(".gguf")]
            if only_gguf:
                raw_model_files = only_gguf
        elif self.subtab == "cortiq":
            only_cmf = [x for x in raw_model_files if x[1].lower().endswith(".cmf")]
            if only_cmf:
                raw_model_files = only_cmf
        elif self.subtab == "onnx_st":
            only_os = [x for x in raw_model_files if x[1].lower().endswith((".onnx", ".onnx_data", ".safetensors"))]
            if only_os:
                raw_model_files = only_os

        # Parçalı dosyaları (-00001-of-00004.gguf / .safetensors) tek indirilebilir pakette grupla
        split_pat = re.compile(r"^(.*)-(\d{4,5})-of-(\d{4,5})\.(gguf|safetensors)$", re.IGNORECASE)
        groups = {}
        standalone = []
        for rpath, fname, size in raw_model_files:
            m = split_pat.match(fname)
            if m:
                gkey = (os.path.dirname(rpath), m.group(1).lower(), m.group(4).lower())
                groups.setdefault(gkey, []).append((int(m.group(2)), rpath, fname, size))
            else:
                standalone.append((rpath, fname, size))

        out = []
        for rpath, fname, size in standalone:
            ext = Path(fname).suffix.lower().lstrip(".")
            fmt = {"gguf": "GGUF", "cmf": "CMF", "safetensors": "SafeTensors", "onnx": "ONNX", "onnx_data": "ONNX-Data"}.get(ext, ext.upper())
            q = infer_quant_from_name(fname) or infer_quant_from_name(os.path.dirname(rpath)) or fmt
            out.append({
                "display_name": fname,
                "rpath": rpath,
                "subdir": os.path.dirname(rpath),
                "format": fmt,
                "quant": q,
                "size_bytes": size,
                "size_str": format_size_bytes(size),
                "parts": [{"rpath": rpath, "size": size}],
                "parts_count": 1,
            })

        for (sdir, stem_low, ext_low), plist in groups.items():
            plist.sort(key=lambda x: x[0])
            tot_sz = sum(x[3] for x in plist)
            first_fname = plist[0][2]
            clean_name = re.sub(r"-\d{4,5}-of-\d{4,5}", "", first_fname, flags=re.IGNORECASE)
            fmt = "GGUF" if ext_low == "gguf" else "SafeTensors"
            q = infer_quant_from_name(clean_name) or infer_quant_from_name(sdir) or fmt
            out.append({
                "display_name": clean_name,
                "rpath": plist[0][1],
                "subdir": sdir,
                "format": fmt,
                "quant": q,
                "size_bytes": tot_sz,
                "size_str": format_size_bytes(tot_sz),
                "parts": [{"rpath": x[1], "size": x[3]} for x in plist],
                "parts_count": len(plist),
            })

        out.sort(key=lambda x: (x["size_bytes"] == 0, x["size_bytes"], x["display_name"].lower()))
        return out, mmproj_files

