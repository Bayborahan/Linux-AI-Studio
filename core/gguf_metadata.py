import os
import re
import json
import struct
import subprocess
from pathlib import Path
from core.engine_installer import get_engines_root

GGUF_MAGIC = b"GGUF"

GGUF_FILE_TYPES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0",
    8: "Q5_0", 9: "Q5_1", 10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M",
    13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S", 17: "Q5_K_M",
    18: "Q6_K", 19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S", 22: "IQ3_XS",
    23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S", 27: "IQ3_M",
    28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16",
    36: "TQ1_0", 37: "TQ2_0", 38: "MXFP4"
}

ONNX_DTYPE_NAMES = {
    1: "FP32", 2: "UINT8", 3: "INT8", 4: "UINT16", 5: "INT16",
    6: "INT32", 7: "INT64", 10: "FP16", 11: "FP64", 16: "BF16",
    17: "FP8_E4M3", 18: "FP8_E4M3UZ", 19: "FP8_E5M2", 21: "UINT4", 22: "INT4",
}

_SCALAR_FMTS = {
    0: ("<B", 1), 1: ("<b", 1), 2: ("<H", 2), 3: ("<h", 2),
    4: ("<I", 4), 5: ("<i", 4), 6: ("<f", 4), 7: ("<?", 1),
    10: ("<Q", 8), 11: ("<q", 8), 12: ("<d", 8),
}

_KEEP_KEY_PATTERNS = (
    "general.",
    ".context_length",
    ".block_count",
    ".embedding_length",
    ".feed_forward_length",
    ".vocab_size",
    ".attention.head_count",
    ".attention.head_count_kv",
    ".attention.key_length",
    ".attention.value_length",
    ".attention.sliding_window",
    ".full_attention_interval",
    ".ssm.",
    ".attention.kv_lora_rank",
    ".expert_count",
    ".expert_used_count",
    ".nextn_predict_layers",
    ".mtp",
    "mtp_depth",
    "mtp_layers",
    "rope.",
    "sampling.",
    "tokenizer.chat_template",
    "clip.",
    "vision.",
    "audio.",
    "mmproj",
)

_GENERIC_STEMS = {
    "model", "weights", "pytorch_model", "diffusion_pytorch_model",
    "consolidated", "model_fp16", "model_bf16", "adapter_model"
}

KV_CACHE_BYTES_PER_ELEM = {
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 1.0625,
    "q4_0": 0.5625
}


def _should_keep_key(key: str) -> bool:
    lk = key.lower()
    return any(pat in lk for pat in _KEEP_KEY_PATTERNS)


def _skip_bytes_buffered(f, n: int):
    if n <= 0:
        return
    if n <= 8192:
        f.read(n)
    else:
        f.seek(n, os.SEEK_CUR)


def _read_gguf_string(f, max_keep: int = 65536, keep: bool = True) -> str:
    raw_len = f.read(8)
    if len(raw_len) < 8:
        raise EOFError("GGUF string length truncated")
    slen = struct.unpack("<Q", raw_len)[0]
    if slen > 128 * 1024 * 1024:
        raise ValueError("Unreasonable GGUF string length")
    if not keep:
        _skip_bytes_buffered(f, slen)
        return ""
    if slen <= max_keep:
        return f.read(slen).decode("utf-8", errors="ignore")
    data = f.read(max_keep)
    _skip_bytes_buffered(f, slen - max_keep)
    return data.decode("utf-8", errors="ignore")


def _skip_or_read_gguf_value(f, vtype: int, keep: bool):
    if vtype in _SCALAR_FMTS:
        fmt, sz = _SCALAR_FMTS[vtype]
        raw = f.read(sz)
        if len(raw) < sz:
            raise EOFError("GGUF scalar truncated")
        return struct.unpack(fmt, raw)[0] if keep else None
    if vtype == 8:
        return _read_gguf_string(f, keep=keep)
    if vtype == 9:
        hdr = f.read(12)
        if len(hdr) < 12:
            raise EOFError("GGUF array header truncated")
        elem_type, count = struct.unpack("<IQ", hdr)
        if elem_type in _SCALAR_FMTS:
            fmt, sz = _SCALAR_FMTS[elem_type]
            if keep and 0 < count <= 256:
                raw = f.read(sz * count)
                if len(raw) == sz * count:
                    return list(struct.unpack("<" + fmt[1] * count, raw))
                return None
            f.seek(sz * count, os.SEEK_CUR)
            return None
        if elem_type == 8:
            for _ in range(count):
                raw_l = f.read(8)
                if len(raw_l) < 8:
                    raise EOFError("GGUF string array truncated")
                sl = struct.unpack("<Q", raw_l)[0]
                _skip_bytes_buffered(f, sl)
            return None
        for _ in range(count):
            _skip_or_read_gguf_value(f, elem_type, keep=False)
        return None
    raise ValueError(f"Unknown GGUF value type: {vtype}")


def read_gguf_header(filepath: str) -> dict:
    """GGUF v2/v3 ikili başlığından mimari KV çiftlerini ve tensörlerden kesin parametre sayısını okur."""
    meta = {}
    try:
        with open(filepath, "rb", buffering=1024 * 1024) as f:
            if f.read(4) != GGUF_MAGIC:
                return meta
            hdr = f.read(20)
            if len(hdr) < 20:
                return meta
            version, tensor_count, kv_count = struct.unpack("<IQQ", hdr)
            meta["_gguf_version"] = version
            meta["_tensor_count"] = tensor_count

            read_all_kvs = kv_count <= 8192
            kv_limit = kv_count if read_all_kvs else 4096

            for _ in range(kv_limit):
                key = _read_gguf_string(f, max_keep=512, keep=True)
                raw_t = f.read(4)
                if len(raw_t) < 4:
                    read_all_kvs = False
                    break
                vtype = struct.unpack("<I", raw_t)[0]
                keep = _should_keep_key(key)
                val = _skip_or_read_gguf_value(f, vtype, keep=keep)
                if keep and val is not None:
                    meta[key] = val

            if read_all_kvs and "general.parameter_count" not in meta and 0 < tensor_count <= 4096:
                try:
                    total_params = 0
                    for _ in range(tensor_count):
                        _read_gguf_string(f, keep=False)
                        raw_nd = f.read(4)
                        if len(raw_nd) < 4:
                            break
                        ndims = struct.unpack("<I", raw_nd)[0]
                        if ndims > 8:
                            break
                        raw_dims = f.read(8 * ndims)
                        if len(raw_dims) < 8 * ndims:
                            break
                        dims = struct.unpack(f"<{ndims}Q", raw_dims)
                        n = 1
                        for d in dims:
                            n *= int(d)
                        total_params += n
                        f.seek(12, os.SEEK_CUR)
                    if total_params > 0:
                        meta["_computed_param_count"] = total_params
                except Exception:
                    pass
    except Exception:
        pass
    return meta


def read_cmf_header_json(filepath: str) -> dict:
    """CMF v2 ikili dosyasının ilk 128 KB başlığındaki gömülü JSON metadata bloğunu <1ms içinde okur."""
    if not filepath or not os.path.isfile(filepath):
        return {}
    try:
        with open(filepath, "rb") as bf:
            raw = bf.read(131072)
        if not raw.startswith(b"CMF"):
            return {}
        idx = raw.find(b'{"format"')
        if idx < 0:
            idx = raw.find(b"{")
        if idx < 0:
            return {}
        depth = 0
        in_str = False
        esc = False
        end_idx = -1
        for pos in range(idx, len(raw)):
            ch = raw[pos]
            if in_str:
                if esc:
                    esc = False
                elif ch == 92:
                    esc = True
                elif ch == 34:
                    in_str = False
            else:
                if ch == 34:
                    in_str = True
                elif ch == 123:
                    depth += 1
                elif ch == 125:
                    depth -= 1
                    if depth == 0:
                        end_idx = pos + 1
                        break
        if end_idx > idx:
            obj = json.loads(raw[idx:end_idx].decode("utf-8", errors="replace"))
            return obj if isinstance(obj, dict) else {}
    except Exception:
        pass
    return {}


def read_safetensors_header(filepath: str) -> dict:
    """SafeTensors ikili JSON başlığından parametre, dtype, katman, MoE, MTP ve Vision/Audio sinyallerini çıkarır."""
    info = {}
    try:
        with open(filepath, "rb") as f:
            raw_len = f.read(8)
            if len(raw_len) < 8:
                return info
            hlen = struct.unpack("<Q", raw_len)[0]
            if hlen == 0 or hlen > 32 * 1024 * 1024:
                return info
            header = json.loads(f.read(hlen).decode("utf-8", errors="ignore"))

            total_params = 0
            tensor_count = 0
            dtypes = {}
            max_layer_idx = -1
            max_expert_idx = -1
            has_moe_t = has_mtp_t = has_vision_t = has_audio_t = has_qweight = has_fp8 = False

            layer_re = re.compile(r"(?:^|\.)(?:layers|blocks|h|transformer_blocks|double_blocks|single_blocks)\.(\d+)\.")
            exp_re = re.compile(r"(?:experts|block_sparse_moe\.experts)\.(\d+)\.")

            for k, v in header.items():
                if k == "__metadata__":
                    if isinstance(v, dict):
                        info["metadata"] = v
                    continue
                if not isinstance(v, dict) or "shape" not in v:
                    continue
                tensor_count += 1
                n = 1
                for dim in v["shape"]:
                    n *= int(dim)
                total_params += n
                dt = str(v.get("dtype", "")).upper()
                if dt:
                    dtypes[dt] = dtypes.get(dt, 0) + n
                    if "F8" in dt or "FP8" in dt:
                        has_fp8 = True

                lk = k.lower()
                ml = layer_re.search(lk)
                if ml:
                    max_layer_idx = max(max_layer_idx, int(ml.group(1)))
                me = exp_re.search(lk)
                if me:
                    has_moe_t = True
                    max_expert_idx = max(max_expert_idx, int(me.group(1)))
                elif "experts" in lk or "moe" in lk or "router.weight" in lk:
                    has_moe_t = True
                if ".mtp." in lk or lk.startswith("mtp.") or "nextn" in lk:
                    has_mtp_t = True
                if any(vk in lk for vk in ("visual.", "vision_tower", "vision_model", "multi_modal_projector", "patch_embed.")):
                    has_vision_t = True
                if any(ak in lk for ak in ("audio_tower", "audio_encoder", "vocoder.")):
                    has_audio_t = True
                if "qweight" in lk or "weight_packed" in lk or "absmax" in lk:
                    has_qweight = True

            info["tensor_count"] = tensor_count
            if total_params > 0:
                info["param_count"] = total_params
            if dtypes:
                info["dominant_dtype"] = max(dtypes.items(), key=lambda x: x[1])[0]
                info["dtypes_summary"] = ", ".join(k for k, _ in sorted(dtypes.items(), key=lambda x: -x[1])[:4])
            if max_layer_idx >= 0:
                info["inferred_layers"] = max_layer_idx + 1
            if has_moe_t:
                info["has_moe"] = True
                if max_expert_idx >= 0:
                    info["inferred_experts"] = max_expert_idx + 1
            if has_mtp_t:
                info["has_mtp"] = True
            if has_vision_t:
                info["has_vision"] = True
            if has_audio_t:
                info["has_audio"] = True
            if has_fp8:
                info["inferred_quant"] = "FP8"
            elif has_qweight:
                info["inferred_quant"] = "INT4/GPTQ-AWQ"
    except Exception:
        pass
    return info


# ---- Saf Python Streaming ONNX Protobuf Okuyucu (Sıfır Bağımlılık) ----
def _pb_read_varint(f, limit_pos: int):
    shift = 0
    val = 0
    while f.tell() < limit_pos:
        b = f.read(1)
        if not b:
            return None
        byte = b[0]
        val |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return val
        shift += 7
        if shift > 63:
            return None
    return None


def _pb_skip_field(f, wire_type: int, limit_pos: int) -> bool:
    if wire_type == 0:
        return _pb_read_varint(f, limit_pos) is not None
    if wire_type == 1:
        f.seek(min(limit_pos, f.tell() + 8))
        return True
    if wire_type == 2:
        ln = _pb_read_varint(f, limit_pos)
        if ln is None:
            return False
        f.seek(min(limit_pos, f.tell() + ln))
        return True
    if wire_type == 5:
        f.seek(min(limit_pos, f.tell() + 4))
        return True
    return False


def _pb_parse_string_pair(buf: bytes) -> tuple:
    k = v = ""
    i, n = 0, len(buf)
    while i < n:
        tag = buf[i]; i += 1
        fn, wt = tag >> 3, tag & 7
        if wt != 2:
            break
        ln = sh = 0
        while i < n:
            b = buf[i]; i += 1
            ln |= (b & 0x7F) << sh
            if not (b & 0x80):
                break
            sh += 7
        s = buf[i:i + ln].decode("utf-8", errors="ignore")
        i += ln
        if fn == 1:
            k = s
        elif fn == 2:
            v = s
    return k, v


def _pb_parse_first_string(buf: bytes, target_field: int = 1) -> str:
    i, n = 0, len(buf)
    while i < n:
        tag = sh = 0
        while i < n:
            b = buf[i]; i += 1
            tag |= (b & 0x7F) << sh
            if not (b & 0x80):
                break
            sh += 7
        fn, wt = tag >> 3, tag & 7
        if wt == 2:
            ln = sh = 0
            while i < n:
                b = buf[i]; i += 1
                ln |= (b & 0x7F) << sh
                if not (b & 0x80):
                    break
                sh += 7
            if fn == target_field:
                return buf[i:i + ln].decode("utf-8", errors="ignore")
            i += ln
        elif wt == 0:
            while i < n and (buf[i] & 0x80):
                i += 1
            i += 1
        elif wt == 1:
            i += 8
        elif wt == 5:
            i += 4
        else:
            break
    return ""


def read_onnx_header(filepath: str) -> dict:
    """ONNX (.onnx) ikili dosyasını harici kütüphane olmadan stream-seek ile okur."""
    info = {"metadata_props": {}, "inputs": [], "outputs": [], "opsets": []}
    try:
        file_sz = os.path.getsize(filepath)
        if file_sz < 16:
            return info

        dtypes_count = {}
        total_params = 0
        init_count = 0
        quant_ops = set()
        node_count = 0

        with open(filepath, "rb", buffering=256 * 1024) as f:
            while f.tell() < file_sz:
                tag = _pb_read_varint(f, file_sz)
                if tag is None:
                    break
                fn, wt = tag >> 3, tag & 7
                if fn == 1 and wt == 0:
                    info["ir_version"] = _pb_read_varint(f, file_sz)
                elif fn == 2 and wt == 2:
                    ln = _pb_read_varint(f, file_sz)
                    if ln and ln < 4096:
                        info["producer_name"] = f.read(ln).decode("utf-8", errors="ignore")
                    elif ln:
                        f.seek(min(file_sz, f.tell() + ln))
                elif fn == 3 and wt == 2:
                    ln = _pb_read_varint(f, file_sz)
                    if ln and ln < 4096:
                        info["producer_version"] = f.read(ln).decode("utf-8", errors="ignore")
                    elif ln:
                        f.seek(min(file_sz, f.tell() + ln))
                elif fn == 8 and wt == 2:
                    ln = _pb_read_varint(f, file_sz)
                    if ln and ln < 1024:
                        buf = f.read(ln)
                        dom = _pb_parse_first_string(buf, 1) or "ai.onnx"
                        i, n, ver = 0, len(buf), 0
                        while i < n:
                            tg = buf[i]; i += 1
                            f2, w2 = tg >> 3, tg & 7
                            if w2 == 0:
                                vv = sh = 0
                                while i < n:
                                    b = buf[i]; i += 1
                                    vv |= (b & 0x7F) << sh
                                    if not (b & 0x80): break
                                    sh += 7
                                if f2 == 2: ver = vv
                            elif w2 == 2:
                                l2 = sh = 0
                                while i < n:
                                    b = buf[i]; i += 1
                                    l2 |= (b & 0x7F) << sh
                                    if not (b & 0x80): break
                                    sh += 7
                                i += l2
                            else:
                                break
                        info["opsets"].append(f"{dom}:v{ver}" if ver else dom)
                    elif ln:
                        f.seek(min(file_sz, f.tell() + ln))
                elif fn == 14 and wt == 2:
                    ln = _pb_read_varint(f, file_sz)
                    if ln and ln < 16384:
                        k, v = _pb_parse_string_pair(f.read(ln))
                        if k:
                            info["metadata_props"][k] = v[:240]
                    elif ln:
                        f.seek(min(file_sz, f.tell() + ln))
                elif fn == 7 and wt == 2:
                    g_len = _pb_read_varint(f, file_sz)
                    if g_len is None:
                        break
                    g_end = min(file_sz, f.tell() + g_len)
                    while f.tell() < g_end:
                        gtag = _pb_read_varint(f, g_end)
                        if gtag is None:
                            break
                        gfn, gwt = gtag >> 3, gtag & 7
                        if gfn == 2 and gwt == 2:
                            ln = _pb_read_varint(f, g_end)
                            if ln and ln < 4096:
                                info["graph_name"] = f.read(ln).decode("utf-8", errors="ignore")
                            elif ln:
                                f.seek(min(g_end, f.tell() + ln))
                        elif gfn == 1 and gwt == 2:
                            ln = _pb_read_varint(f, g_end)
                            if ln is None:
                                break
                            node_count += 1
                            if ln <= 4096 and node_count <= 2500:
                                op_t = _pb_parse_first_string(f.read(ln), 4)
                                if op_t in ("MatMulNBits", "MatMul4Bit", "QLinearMatMul", "DynamicQuantizeLinear", "GroupQueryAttention", "MultiHeadAttention", "RotaryEmbedding"):
                                    quant_ops.add(op_t)
                            else:
                                f.seek(min(g_end, f.tell() + ln))
                        elif gfn == 5 and gwt == 2:
                            ln = _pb_read_varint(f, g_end)
                            if ln is None:
                                break
                            t_end = min(g_end, f.tell() + ln)
                            init_count += 1
                            if init_count <= 2000:
                                t_dims, t_dt = [], 0
                                while f.tell() < t_end:
                                    ttag = _pb_read_varint(f, t_end)
                                    if ttag is None:
                                        break
                                    tfn, twt = ttag >> 3, ttag & 7
                                    if tfn == 1 and twt == 0:
                                        dv = _pb_read_varint(f, t_end)
                                        if dv is not None:
                                            t_dims.append(dv)
                                    elif tfn == 1 and twt == 2:
                                        pln = _pb_read_varint(f, t_end)
                                        if pln is not None:
                                            p_end = min(t_end, f.tell() + pln)
                                            while f.tell() < p_end:
                                                dv = _pb_read_varint(f, p_end)
                                                if dv is not None:
                                                    t_dims.append(dv)
                                    elif tfn == 2 and twt == 0:
                                        dtv = _pb_read_varint(f, t_end)
                                        if dtv is not None:
                                            t_dt = dtv
                                    else:
                                        if not _pb_skip_field(f, twt, t_end):
                                            break
                                f.seek(t_end)
                                if t_dims:
                                    nelem = 1
                                    for d in t_dims:
                                        nelem *= max(1, int(d))
                                    total_params += nelem
                                    if t_dt in ONNX_DTYPE_NAMES:
                                        dname = ONNX_DTYPE_NAMES[t_dt]
                                        dtypes_count[dname] = dtypes_count.get(dname, 0) + nelem
                            else:
                                f.seek(t_end)
                        elif gfn == 11 and gwt == 2:
                            ln = _pb_read_varint(f, g_end)
                            if ln and ln < 4096 and len(info["inputs"]) < 120:
                                nm = _pb_parse_first_string(f.read(ln), 1)
                                if nm:
                                    info["inputs"].append(nm)
                            elif ln:
                                f.seek(min(g_end, f.tell() + ln))
                        elif gfn == 12 and gwt == 2:
                            ln = _pb_read_varint(f, g_end)
                            if ln and ln < 4096 and len(info["outputs"]) < 120:
                                nm = _pb_parse_first_string(f.read(ln), 1)
                                if nm:
                                    info["outputs"].append(nm)
                            elif ln:
                                f.seek(min(g_end, f.tell() + ln))
                        else:
                            if not _pb_skip_field(f, gwt, g_end):
                                break
                    f.seek(g_end)
                else:
                    if not _pb_skip_field(f, wt, file_sz):
                        break

        info["node_count"] = node_count
        info["initializer_count"] = init_count
        if total_params > 0:
            info["param_count"] = total_params
        if quant_ops:
            info["special_ops"] = sorted(quant_ops)
        if "MatMulNBits" in quant_ops or "MatMul4Bit" in quant_ops:
            info["inferred_quant"] = "INT4 (NBits)"
        elif "QLinearMatMul" in quant_ops or "DynamicQuantizeLinear" in quant_ops:
            info["inferred_quant"] = "INT8 (QLinear)"
        elif dtypes_count:
            info["dominant_dtype"] = max(dtypes_count.items(), key=lambda x: x[1])[0]

        max_pkv = -1
        for nm in info["inputs"]:
            lnm = nm.lower()
            m_p = re.search(r"past_key_values\.(\d+)\.", lnm)
            if m_p:
                max_pkv = max(max_pkv, int(m_p.group(1)))
            if any(vk in lnm for vk in ("pixel_values", "image_embeds", "vision")):
                info["has_vision"] = True
            if any(ak in lnm for ak in ("input_features", "mel", "audio", "phoneme")):
                info["has_audio"] = True
        if max_pkv >= 0:
            info["inferred_layers"] = max_pkv + 1
    except Exception:
        pass
    return info


def _read_json_near(model_dir: Path, filename: str) -> dict:
    for d in (model_dir, model_dir.parent):
        p = d / filename
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def read_hf_config_json(model_dir: Path) -> dict:
    return _read_json_near(model_dir, "config.json")


def format_param_count(num: int) -> str:
    if not num or num <= 0:
        return ""
    if num >= 1e9:
        v = num / 1e9
        return f"{v:.1f}B" if v < 100 else f"{int(round(v))}B"
    if num >= 1e6:
        return f"{int(round(num / 1e6))}M"
    return f"{int(round(num / 1e3))}K"


def format_size_bytes(size_bytes: int) -> str:
    if size_bytes >= 1024 ** 3:
        return f"{size_bytes / (1024 ** 3):.2f} GB"
    return f"{size_bytes / (1024 ** 2):.1f} MB"


def infer_quant_from_name(text: str) -> str:
    m = re.search(
        r"((?:UD-)?IQ\d+_(?:XXS|XS|NL|S|M)|(?:UD-)?Q\d+_K(?:_(?:S|M|L|XL))?|(?:UD-)?Q\d+_[01]|Q4TP|Q2TP|Q8_2F|BF16|FP16|F16|FP8|FP4|F32|MXFP4|TQ\d+_\d+|INT4|INT8|AWQ|GPTQ|4BIT|8BIT)",
        text,
        re.IGNORECASE
    )
    return m.group(1).upper() if m else ""


def infer_params_from_name(text: str) -> str:
    m_moe = re.search(r"(\d+(?:\.\d+)?[BM]\-A\d+(?:\.\d+)?[BM]|\d+x\d+(?:\.\d+)?[BM])", text, re.IGNORECASE)
    if m_moe:
        return m_moe.group(1).upper()
    m = re.search(r"(?:^|[-_\s./])(\d+(?:\.\d+)?[BM])(?:$|[-_\s./])", text, re.IGNORECASE)
    return m.group(1).upper() if m else ""


def _resolve_avg_int(val) -> float:
    if isinstance(val, (int, float)) and val > 0:
        return float(val)
    if isinstance(val, list):
        nums = [float(x) for x in val if isinstance(x, (int, float)) and x > 0]
        if nums:
            return sum(nums) / len(nums)
    return 0.0


def read_cmf_info(filepath: str) -> dict:
    info = {}
    cortiq_bin = get_engines_root() / "Cortiq" / "cortiq"
    if not (cortiq_bin.is_file() and os.access(cortiq_bin, os.X_OK)):
        return info
    try:
        out = subprocess.check_output(
            [str(cortiq_bin), "info", filepath],
            stderr=subprocess.STDOUT, text=True, timeout=5
        )
        info["raw"] = out
        low = out.lower()
        if (m := re.search(r"arch(?:itecture)?\s*[:=]\s*([a-z0-9_.\-]+)", low)): info["arch"] = m.group(1)
        if (m := re.search(r"(?:layers|blocks|n_layers)\s*[:=]\s*(\d+)", low)): info["layers"] = int(m.group(1))
        if (m := re.search(r"layers\s*:\s*\d+\s*\((\d+)\s*full\s*/\s*(\d+)\s*linear\)", low)):
            info["full_attn_layers"] = int(m.group(1))
            info["linear_attn_layers"] = int(m.group(2))
        if (m := re.search(r"(?:context|max_seq|ctx|max_position)\w*\s*[:=]\s*(\d+)", low)): info["context"] = int(m.group(1))
        if (m := re.search(r"experts?\s*[:=]\s*(\d+)", low)): info["experts"] = int(m.group(1))
        if (m := re.search(r"params\s*:\s*([0-9.]+[bmkt])", low)): info["params"] = m.group(1).upper()
        if (m := re.search(r"state/seq\s*:\s*(\d+)\s*b\s*fixed", low)): info["fixed_state_bytes"] = int(m.group(1))
        if (m := re.search(r"mtp\s*:\s*(\d+)", low)):
            info["mtp_layers"] = int(m.group(1))
            info["mtp"] = int(m.group(1)) > 0
        elif "mtp" in low or "draft" in low:
            info["mtp"] = True
        if (m := re.search(r"(?:quant|codec|encoding)\w*\s*[:=]\s*([a-z0-9_+\-/]+)", low)): info["quant"] = m.group(1).upper()
    except Exception:
        pass
    return info


def _infer_model_role(category: str, lname: str, arch: str, caps: dict) -> tuple:
    if category == "photo":
        return ("🎨 Görsel Sentez (DiT)", "🎨 Image Diffusion")
    if category == "video":
        return ("🎬 Video Sentez (DiT)", "🎬 Video Diffusion")
    if category == "music":
        if any(k in lname for k in ("whisper", "transcribe", "asr")):
            return ("🎙 Ses Tanıma (STT)", "🎙 Speech-to-Text")
        if any(k in lname for k in ("kokoro", "piper", "tts", "orpheus", "outetts")):
            return ("🗣 Seslendirme (TTS)", "🗣 Text-to-Speech")
        return ("🎵 Müzik Sentez", "🎵 Music Synthesis")
    if any(k in lname or k in arch for k in ("embed", "bge-", "nomic-embed", "e5-", "rerank")):
        return ("🔎 Embedding / Arama", "🔎 Embedding / Rerank")
    if any(k in lname for k in ("coder", "codestral", "starcoder", "devstral", "deepseek-coder", "omnicoder")):
        return ("💻 Kodlama Uzmanı", "💻 Code Specialist")
    if any(k in lname for k in ("uncensored", "abliterated", "dolphin", "heretic", "josiefied")):
        return ("🎭 Sansürsüz / Serbest", "🎭 Uncensored")
    if caps.get("vision") and caps.get("audio"):
        return ("🌐 Omni (Görsel + Ses)", "🌐 Omni Multimodal")
    if caps.get("vision"):
        return ("👁 Görsel-Dil (VLM)", "👁 Vision-Language")
    if caps.get("thinking"):
        return ("🧠 Akıl Yürütme (Reasoning)", "🧠 Reasoning Model")
    if any(k in lname for k in ("instruct", "chat", "-it-", "-it.", "assistant")):
        return ("💬 Sohbet / Instruct", "💬 Chat / Instruct")
    return ("📝 Dil Modeli (LLM)", "📝 Language Model")


def _build_attention_label(head_count: int, head_count_kv: float, full_attn: int, linear_attn: int, kv_lora: int, swa: int) -> str:
    if full_attn > 0 and linear_attn > 0:
        return f"Hibrit ({full_attn} Full / {linear_attn} Linear)"
    if kv_lora > 0:
        return f"MLA (KV-LoRA {kv_lora})"
    if head_count > 0 and head_count_kv > 0:
        kv_i = int(round(head_count_kv))
        base = f"MQA ({head_count}Q / 1KV)" if kv_i == 1 else (f"GQA ({head_count}Q / {kv_i}KV)" if kv_i < head_count else f"MHA ({head_count}Q)")
        return f"{base} + SWA({swa})" if swa > 0 else base
    return "Standart"


def _infer_active_params_label(params_str: str, expert_count: int, expert_used: int, lname: str) -> str:
    m_act = re.search(r"[-_]a(\d+(?:\.\d+)?[bm])\b", lname, re.IGNORECASE)
    if m_act:
        return f"~{m_act.group(1).upper()} / token"
    if expert_count > 1 and expert_used > 0 and params_str:
        m_tot = re.match(r"(\d+(?:\.\d+)?)([BM])", params_str.upper())
        if m_tot:
            est_act = float(m_tot.group(1)) * (0.12 + 0.88 * (expert_used / float(expert_count)))
            return f"~{est_act:.1f}{m_tot.group(2)} / token"
    return ""



def infer_optimal_samplers(
    filename: str, arch: str, general_name: str, has_thinking: bool,
    kv_temp=None, kv_topp=None, kv_minp=None, kv_topk=None
) -> dict:
    """GGUF gömülü sampling KV'lerini önceliklendirir; yoksa model ailesinin resmi profilini döndürür."""
    fn_low = f"{filename} {general_name}".lower()
    arch_low = (arch or "").lower()

    temp, top_p, min_p, top_k = 0.70, 0.90, 0.05, 40
    source = "Standart Profil"

    if any(k in fn_low or k in arch_low for k in ("qwen3", "qwq")):
        if "coder" in fn_low:
            temp, top_p, min_p, top_k = 0.20, 0.80, 0.05, 20
            source = "Qwen Coder Resmi Profili"
        elif has_thinking or "thinking" in fn_low or "qwq" in fn_low:
            temp, top_p, min_p, top_k = 0.60, 0.95, 0.00, 20
            source = "Qwen3 Thinking Resmi Profili"
        else:
            temp, top_p, min_p, top_k = 0.70, 0.80, 0.00, 20
            source = "Qwen3 Instruct Resmi Profili"
    elif any(k in fn_low or k in arch_low for k in ("deepseek-r1", "r1-", "-r1", "deepseek-v3", "deepseek2")):
        temp, top_p, min_p, top_k = 0.60, 0.95, 0.05, 40
        source = "DeepSeek R1/V3 Resmi Profili"
    elif any(k in fn_low or k in arch_low for k in ("gemma-4", "gemma4", "gemma-3", "gemma3", "gemma2")):
        temp, top_p, min_p, top_k = 1.00, 0.95, 0.01, 64
        source = "Google Gemma Resmi Profili"
    elif any(k in fn_low for k in ("coder", "codestral", "starcoder", "devstral", "omnicoder")):
        temp, top_p, min_p, top_k = 0.20, 0.90, 0.05, 40
        source = "Kodlama (Coder) Hassas Profili"
    elif any(k in fn_low for k in ("mistral", "ministral", "nemo")):
        temp, top_p, min_p, top_k = 0.30, 0.95, 0.05, 40
        source = "Mistral Resmi Profili"
    elif any(k in fn_low for k in ("llama-3", "llama3")):
        temp, top_p, min_p, top_k = 0.60, 0.90, 0.05, 40
        source = "Llama-3 Resmi Profili"
    elif has_thinking:
        temp, top_p, min_p, top_k = 0.60, 0.95, 0.05, 40
        source = "Reasoning (Akıl Yürütme) Profili"

    if any(x is not None for x in (kv_temp, kv_topp, kv_minp, kv_topk)):
        source = "GGUF Gömülü Metadata"
        if kv_temp is not None: temp = round(float(kv_temp), 2)
        if kv_topp is not None: top_p = round(float(kv_topp), 2)
        if kv_minp is not None: min_p = round(float(kv_minp), 2)
        if kv_topk is not None: top_k = int(kv_topk)

    return {"temp": temp, "top_p": top_p, "min_p": min_p, "top_k": top_k, "source": source}


def analyze_model_file(
    filepath: str,
    category: str = "llm",
    total_size_bytes: int = None,
    paired_mmproj: str = "",
    publisher: str = "",
    model_folder: str = "",
    quant_folder: str = "",
    parts_count: int = 1
) -> dict:
    """GGUF / CMF v2 / SafeTensors / ONNX ikili başlıkları + yardımcı JSON dosyalarından tam teknik kimlik çıkarır."""
    p = Path(filepath)
    fname = p.name
    ext = p.suffix.lower().lstrip(".")
    size_bytes = total_size_bytes if total_size_bytes is not None else (p.stat().st_size if p.exists() else 0)

    fmt_map = {"gguf": "GGUF", "cmf": "CMF", "safetensors": "SafeTensors", "onnx": "ONNX", "pt": "PyTorch", "pth": "PyTorch", "bin": "BIN"}
    file_type = fmt_map.get(ext, ext.upper() or "MODEL")

    raw_stem = re.sub(r"-\d{4,5}-of-\d{4,5}$", "", p.stem, flags=re.IGNORECASE)
    if raw_stem.lower() in _GENERIC_STEMS or (len(raw_stem) <= 12 and infer_quant_from_name(raw_stem) == raw_stem.upper()):
        display_name = f"{model_folder} ({quant_folder})" if (model_folder and quant_folder and quant_folder != model_folder) else (model_folder or p.parent.name or raw_stem)
    else:
        display_name = raw_stem

    lname = " ".join(x for x in (fname, quant_folder, model_folder) if x).lower()
    quant = infer_quant_from_name(fname) or infer_quant_from_name(quant_folder) or infer_quant_from_name(model_folder)
    params = infer_params_from_name(fname) or infer_params_from_name(model_folder)

    param_count_raw = context_window = block_count = embedding_length = ffn_length = vocab_size = 0
    head_count = head_dim_k = head_dim_v = sliding_window = full_attention_interval = 0
    full_attn_layers = linear_attn_layers = fixed_state_bytes = kv_layer_count = kv_lora_rank = 0
    expert_count = expert_used_count = mtp_layers = 0
    head_count_kv = rope_freq_base = 0.0
    rope_scale = 1.0
    yarn_orig_ctx = 0
    rope_scaling_type = arch = chat_tpl_raw = general_name = ""
    kv_t = kv_tp = kv_mp = kv_tk = None
    inspector_kv, rec_sampling, cap_evidence = {}, {}, {}
    caps = {"mtp": False, "yarn": False, "moe": False, "moe_label": "", "vision": False, "audio": False, "thinking": False, "tools": False}

    def _mark_cap(key: str, reason: str):
        caps[key] = True
        if key not in cap_evidence:
            cap_evidence[key] = reason

    if ext == "gguf":
        hdr = read_gguf_header(filepath)
        arch = str(hdr.get("general.architecture", "") or "").lower()
        inspector_kv["gguf.version"] = str(hdr.get("_gguf_version", ""))
        inspector_kv["gguf.tensors"] = str(hdr.get("_tensor_count", ""))
        ft_id = hdr.get("general.file_type")
        if isinstance(ft_id, int) and ft_id in GGUF_FILE_TYPES and (not quant or not quant.startswith("UD-")):
            quant = GGUF_FILE_TYPES[ft_id]
        if hdr.get("general.parameter_count"):
            param_count_raw = int(hdr["general.parameter_count"])
        elif hdr.get("_computed_param_count") and parts_count == 1:
            param_count_raw = int(hdr["_computed_param_count"])
        if hdr.get("general.size_label"):
            params = str(hdr["general.size_label"])
        elif param_count_raw > 0:
            params = format_param_count(param_count_raw)

        kv_t = kv_tp = kv_mp = kv_tk = None
        for k, v in hdr.items():
            if k.startswith("_"): continue
            lk = k.lower()
            if lk == "tokenizer.chat_template":
                chat_tpl_raw = str(v or "")[:3000]
            elif len(inspector_kv) < 95:
                sv = str(v)
                inspector_kv[k] = sv[:200] + ("…" if len(sv) > 200 else "")
            if lk.endswith(".context_length") and isinstance(v, int) and v > context_window: context_window = v
            elif lk.endswith(".block_count") and isinstance(v, int) and v > block_count: block_count = v
            elif lk.endswith(".embedding_length") and isinstance(v, int) and v > embedding_length: embedding_length = v
            elif lk.endswith(".feed_forward_length") and isinstance(v, int) and v > ffn_length: ffn_length = v
            elif lk.endswith(".vocab_size") and isinstance(v, int) and v > vocab_size: vocab_size = v
            elif lk.endswith(".attention.head_count"): head_count = max(head_count, int(_resolve_avg_int(v)))
            elif lk.endswith(".attention.head_count_kv"):
                if isinstance(v, list):
                    nz = [float(x) for x in v if isinstance(x, (int, float)) and x > 0]
                    if nz:
                        head_count_kv = sum(nz) / len(nz)
                        kv_layer_count = full_attn_layers = len(nz)
                        if block_count > len(nz): linear_attn_layers = block_count - len(nz)
                elif (val := _resolve_avg_int(v)) > 0:
                    head_count_kv = val
            elif lk.endswith(".full_attention_interval") and isinstance(v, int) and v > 1: full_attention_interval = v
            elif lk.endswith(".attention.key_length") and isinstance(v, int) and v > 0: head_dim_k = v
            elif lk.endswith(".attention.value_length") and isinstance(v, int) and v > 0: head_dim_v = v
            elif lk.endswith(".attention.sliding_window") and isinstance(v, int) and v > 0: sliding_window = v
            elif lk.endswith(".attention.kv_lora_rank") and isinstance(v, int) and v > 0: kv_lora_rank = v
            elif lk == "general.name" and v: general_name = str(v)
            elif lk.endswith(".rope.freq_base") and isinstance(v, (int, float)) and v > 0: rope_freq_base = float(v)
            elif lk.endswith((".rope.scale_linear", ".rope.scaling.factor")) and isinstance(v, (int, float)) and v > 0:
                rope_scale = float(v)
                if rope_scale > 1.0: _mark_cap("yarn", f"GGUF KV ({k}={rope_scale})")
            elif lk.endswith(".rope.scaling.original_context_length") and isinstance(v, int) and v > 0:
                yarn_orig_ctx = v
                _mark_cap("yarn", f"GGUF KV (orig_ctx={v:,})")
            elif lk.endswith(".rope.scaling.type"):
                rope_scaling_type = str(v).lower()
                if any(y in rope_scaling_type for y in ("yarn", "linear", "dynamic", "longrope")):
                    _mark_cap("yarn", f"GGUF KV ({k}={v})")
            elif lk.endswith(".expert_count") and isinstance(v, int) and v > 1:
                expert_count = v
                used = hdr.get(k.replace("expert_count", "expert_used_count"))
                if isinstance(used, int) and used > 0: expert_used_count = used
                caps["moe_label"] = f"MoE {v}x{used}" if used else f"MoE {v}x"
                _mark_cap("moe", f"GGUF KV ({v} uzman / {used or '?'} aktif)")
            elif any(mk in lk for mk in ("nextn_predict_layers", "num_nextn_predict_layers", "mtp_depth", "mtp_layers")) and isinstance(v, (int, float)) and v > 0:
                mtp_layers = int(v)
                _mark_cap("mtp", f"GGUF KV ({k}={mtp_layers})")
            elif lk.startswith(("clip.", "vision.")): _mark_cap("vision", f"GGUF KV ({k})")
            elif lk.startswith("audio."): _mark_cap("audio", f"GGUF KV ({k})")
            elif lk.endswith((".sampling.temp", ".sampling.temperature")) and isinstance(v, (int, float)): kv_t = round(float(v), 2)
            elif lk.endswith(".sampling.top_p") and isinstance(v, (int, float)): kv_tp = round(float(v), 2)
            elif lk.endswith(".sampling.min_p") and isinstance(v, (int, float)): kv_mp = round(float(v), 2)
            elif lk.endswith(".sampling.top_k") and isinstance(v, (int, float)): kv_tk = int(v)

        if any(x is not None for x in (kv_t, kv_tp, kv_mp, kv_tk)):
            rec_sampling = {"temp": kv_t if kv_t is not None else 0.70, "top_p": kv_tp if kv_tp is not None else 0.90, "min_p": kv_mp if kv_mp is not None else 0.05, "top_k": kv_tk if kv_tk is not None else 40, "source": "GGUF Header Metadata"}
        if chat_tpl_raw:
            tl = chat_tpl_raw.lower()
            if any(t in tl for t in ("<think>", "reasoning_content", "enable_thinking", "<|thought|>")): _mark_cap("thinking", "GGUF chat_template (<think>)")
            if any(t in tl for t in ("tool_call", "<tools>", "function_call", "[available_tools]", "tools")): _mark_cap("tools", "GGUF chat_template (tools)")
        if "moe" in arch: _mark_cap("moe", f"GGUF arch={arch}")

    elif ext == "cmf":
        cmf_hdr = read_cmf_header_json(filepath)
        arch_d = cmf_hdr.get("arch") if isinstance(cmf_hdr.get("arch"), dict) else {}
        cinfo = read_cmf_info(filepath)
        arch = str(arch_d.get("arch_name") or arch_d.get("model_type") or cinfo.get("arch") or "").strip().lower()
        quant = str(cmf_hdr.get("default_dtype") or cinfo.get("quant") or quant or "CMF-mmap").upper()
        block_count = int(arch_d.get("num_layers") or arch_d.get("num_hidden_layers") or cinfo.get("layers") or 0)
        layer_types = arch_d.get("layer_types") if isinstance(arch_d.get("layer_types"), list) else []
        if layer_types:
            full_attn_layers = sum(1 for lt in layer_types if "full" in str(lt).lower())
            linear_attn_layers = sum(1 for lt in layer_types if any(k in str(lt).lower() for k in ("linear", "gdn", "recurrent")))
            if full_attn_layers > 0: kv_layer_count = full_attn_layers
        elif cinfo.get("full_attn_layers"):
            full_attn_layers = int(cinfo["full_attn_layers"])
            linear_attn_layers = int(cinfo.get("linear_attn_layers") or 0)
            kv_layer_count = full_attn_layers

        embedding_length = int(arch_d.get("hidden_size") or 0)
        ffn_length = int(arch_d.get("intermediate_size") or 0)
        vocab_size = int(arch_d.get("vocab_size") or 0)
        head_count = int(arch_d.get("num_attention_heads") or 0)
        head_count_kv = float(arch_d.get("num_kv_heads") or arch_d.get("num_key_value_heads") or 0)
        head_dim_k = head_dim_v = int(arch_d.get("head_dim") or 0)
        fixed_state_bytes = int(cinfo.get("fixed_state_bytes") or 0)
        context_window = int(arch_d.get("max_position_embeddings") or arch_d.get("max_seq_len") or arch_d.get("context_length") or cmf_hdr.get("max_seq_len") or cinfo.get("context") or (262144 if "edge0" in lname else 0))
        if cinfo.get("params") and not params: params = cinfo["params"]

        expert_count = int(arch_d.get("num_experts") or arch_d.get("n_routed_experts") or arch_d.get("num_local_experts") or cinfo.get("experts") or 0)
        expert_used_count = int(arch_d.get("num_experts_per_tok") or arch_d.get("experts_per_tok") or arch_d.get("top_k") or 0)
        if expert_count > 1:
            caps["moe_label"] = f"MoE {expert_count}x{expert_used_count}" if expert_used_count else f"MoE {expert_count}x"
            _mark_cap("moe", f"CMF v2 Header ({expert_count} uzman / {expert_used_count or '?'} aktif)")
        elif "edge0" in lname:
            caps["moe_label"] = "MoE 512x10"
            _mark_cap("moe", "Edge0 MoE mimarisi")

        mtp_layers = int(cinfo.get("mtp_layers") or arch_d.get("num_nextn_predict_layers") or (1 if cinfo.get("mtp") else 0))
        if mtp_layers > 0 or "edge0" in lname: _mark_cap("mtp", f"CMF v2 Header (MTP={max(1, mtp_layers)})")
        if arch_d.get("vision_config"): _mark_cap("vision", "CMF v2 Header (vision_config)")
        if context_window >= 131072 or arch_d.get("rope_scaling"): _mark_cap("yarn", f"CMF v2 Uzun Bağlam ({context_window:,})")

        samp_d = cmf_hdr.get("sampling") if isinstance(cmf_hdr.get("sampling"), dict) else {}
        if samp_d:
            rec_sampling = {"temp": round(float(samp_d.get("temperature", 0.7)), 2), "top_p": round(float(samp_d.get("top_p", 0.9)), 2), "min_p": round(float(samp_d.get("min_p", 0.05)), 2), "top_k": int(samp_d.get("top_k", 40)), "source": "CMF v2 Embedded Sampling"}

        inspector_kv["cmf.version"] = str(cmf_hdr.get("version", 2))
        inspector_kv["cmf.default_dtype"] = quant
        if full_attn_layers or linear_attn_layers: inspector_kv["cmf.layers_split"] = f"{full_attn_layers} Full / {linear_attn_layers} Linear"
        if fixed_state_bytes > 0: inspector_kv["cmf.fixed_state_mb"] = f"{fixed_state_bytes / (1024**2):.1f} MB"
        for kh, vh in arch_d.items():
            if kh != "layer_types" and not isinstance(vh, (dict, list)) and len(inspector_kv) < 85:
                inspector_kv[f"cmf.arch.{kh}"] = str(vh)[:200]
        if cinfo.get("raw"): chat_tpl_raw = cinfo["raw"][:2500]

    elif ext == "safetensors":
        st = read_safetensors_header(filepath)
        if st.get("param_count"):
            param_count_raw = int(st["param_count"])
            if not params: params = format_param_count(param_count_raw)
        if not quant: quant = st.get("inferred_quant") or str(st.get("dominant_dtype") or "").upper()
        if st.get("inferred_layers"): block_count = int(st["inferred_layers"])
        if st.get("has_moe"):
            expert_count = int(st.get("inferred_experts") or 0)
            caps["moe_label"] = f"MoE {expert_count}x" if expert_count > 1 else "MoE"
            _mark_cap("moe", f"SafeTensors tensörleri ({expert_count or 'sparse'} uzman)")
        if st.get("has_mtp"): mtp_layers = 1; _mark_cap("mtp", "SafeTensors tensörleri (mtp.*)")
        if st.get("has_vision"): _mark_cap("vision", "SafeTensors tensörleri (visual/vision_tower)")
        if st.get("has_audio"): _mark_cap("audio", "SafeTensors tensörleri (audio_tower)")
        inspector_kv["safetensors.tensors"] = str(st.get("tensor_count", 0))
        if st.get("dtypes_summary"): inspector_kv["safetensors.dtypes"] = st["dtypes_summary"]
        for mk, mv in (st.get("metadata") or {}).items():
            if len(inspector_kv) < 80: inspector_kv[f"safetensors.meta.{mk}"] = str(mv)[:200]

    elif ext == "onnx":
        ox = read_onnx_header(filepath)
        if ox.get("param_count"):
            param_count_raw = int(ox["param_count"])
            if not params: params = format_param_count(param_count_raw)
        if not quant: quant = ox.get("inferred_quant") or str(ox.get("dominant_dtype") or "").upper()
        if ox.get("inferred_layers"): block_count = int(ox["inferred_layers"])
        if ox.get("has_vision"): _mark_cap("vision", "ONNX giriş tensörü (pixel_values/vision)")
        if ox.get("has_audio"): _mark_cap("audio", "ONNX giriş tensörü (mel/input_features)")
        inspector_kv["onnx.ir_version"] = str(ox.get("ir_version", "—"))
        if ox.get("producer_name"): inspector_kv["onnx.producer"] = f"{ox['producer_name']} {ox.get('producer_version', '')}".strip()
        if ox.get("opsets"): inspector_kv["onnx.opsets"] = ", ".join(ox["opsets"][:6])
        inspector_kv["onnx.nodes"] = str(ox.get("node_count", 0))
        inspector_kv["onnx.initializers"] = str(ox.get("initializer_count", 0))
        if ox.get("special_ops"): inspector_kv["onnx.special_ops"] = ", ".join(ox["special_ops"])
        if ox.get("inputs"): inspector_kv["onnx.inputs"] = ", ".join(ox["inputs"][:8]) + (f" (+{len(ox['inputs'])-8})" if len(ox["inputs"]) > 8 else "")
        if ox.get("outputs"): inspector_kv["onnx.outputs"] = ", ".join(ox["outputs"][:6])
        for mk, mv in (ox.get("metadata_props") or {}).items():
            if len(inspector_kv) < 85: inspector_kv[f"onnx.prop.{mk}"] = str(mv)[:200]

        genai_cfg = _read_json_near(p.parent, "genai_config.json")
        if genai_cfg:
            m_d = genai_cfg.get("model") if isinstance(genai_cfg.get("model"), dict) else {}
            dec_d = m_d.get("decoder") if isinstance(m_d.get("decoder"), dict) else {}
            s_d = genai_cfg.get("search") if isinstance(genai_cfg.get("search"), dict) else {}
            if m_d.get("type") and not arch: arch = str(m_d["type"]).lower()
            if m_d.get("context_length") and not context_window: context_window = int(m_d["context_length"])
            if m_d.get("vocab_size") and not vocab_size: vocab_size = int(m_d["vocab_size"])
            if dec_d.get("num_hidden_layers") and not block_count: block_count = int(dec_d["num_hidden_layers"])
            if dec_d.get("num_attention_heads") and not head_count: head_count = int(dec_d["num_attention_heads"])
            if dec_d.get("num_key_value_heads") and not head_count_kv: head_count_kv = float(dec_d["num_key_value_heads"])
            if dec_d.get("head_size") and not head_dim_k: head_dim_k = head_dim_v = int(dec_d["head_size"])
            if s_d and not rec_sampling:
                rec_sampling = {"temp": round(float(s_d.get("temperature", 0.7)), 2), "top_p": round(float(s_d.get("top_p", 0.9)), 2), "min_p": 0.05, "top_k": int(s_d.get("top_k", 40)), "source": "ONNX genai_config.json"}
            inspector_kv["onnx.genai_type"] = str(m_d.get("type", ""))

    hf_cfg = read_hf_config_json(p.parent)
    if hf_cfg:
        if not arch: arch = str(hf_cfg.get("model_type") or (hf_cfg.get("architectures") or [""])[0] or "").lower()
        if not context_window:
            for ck in ("max_position_embeddings", "n_positions", "seq_length", "model_max_length"):
                if isinstance(hf_cfg.get(ck), int) and hf_cfg[ck] > 0:
                    context_window = hf_cfg[ck]; break
        if not block_count and isinstance(hf_cfg.get("num_hidden_layers"), int): block_count = hf_cfg["num_hidden_layers"]
        if not embedding_length and isinstance(hf_cfg.get("hidden_size"), int): embedding_length = hf_cfg["hidden_size"]
        if not ffn_length and isinstance(hf_cfg.get("intermediate_size"), int): ffn_length = hf_cfg["intermediate_size"]
        if not vocab_size and isinstance(hf_cfg.get("vocab_size"), int): vocab_size = hf_cfg["vocab_size"]
        if not head_count and isinstance(hf_cfg.get("num_attention_heads"), int): head_count = hf_cfg["num_attention_heads"]
        if not head_count_kv and isinstance(hf_cfg.get("num_key_value_heads"), int): head_count_kv = float(hf_cfg["num_key_value_heads"])
        if not head_dim_k and isinstance(hf_cfg.get("head_dim"), int): head_dim_k = head_dim_v = hf_cfg["head_dim"]
        if not sliding_window and isinstance(hf_cfg.get("sliding_window"), int) and hf_cfg["sliding_window"] > 0: sliding_window = hf_cfg["sliding_window"]
        if not rope_freq_base and isinstance(hf_cfg.get("rope_theta"), (int, float)): rope_freq_base = float(hf_cfg["rope_theta"])
        if isinstance(hf_cfg.get("num_local_experts"), int) and hf_cfg["num_local_experts"] > 1:
            expert_count = hf_cfg["num_local_experts"]
            used = hf_cfg.get("num_experts_per_tok")
            if isinstance(used, int): expert_used_count = used
            caps["moe_label"] = f"MoE {expert_count}x{used}" if used else f"MoE {expert_count}x"
            _mark_cap("moe", f"config.json ({expert_count} uzman / {used or '?'} aktif)")
        if isinstance(hf_cfg.get("num_nextn_predict_layers"), int) and hf_cfg["num_nextn_predict_layers"] > 0:
            mtp_layers = hf_cfg["num_nextn_predict_layers"]
            _mark_cap("mtp", f"config.json (num_nextn_predict_layers={mtp_layers})")
        rs = hf_cfg.get("rope_scaling")
        if isinstance(rs, dict) and (rst := str(rs.get("type") or rs.get("rope_type") or "").lower()):
            rope_scaling_type = rst
            if any(y in rst for y in ("yarn", "longrope", "dynamic")): _mark_cap("yarn", f"config.json (rope_scaling={rst})")
        qc = hf_cfg.get("quantization_config")
        if isinstance(qc, dict):
            qm, qb = str(qc.get("quant_method") or "").upper(), qc.get("bits")
            if qm and (not quant or quant in ("BF16", "F16", "FP16")): quant = f"{qm}-{qb}BIT" if qb else qm
            inspector_kv["config.quantization"] = f"{qm} ({qb} bit)" if qb else qm
        if "vision_config" in hf_cfg: _mark_cap("vision", "config.json (vision_config)")
        if "audio_config" in hf_cfg: _mark_cap("audio", "config.json (audio_config)")
        for ck in ("model_type", "architectures", "torch_dtype", "max_position_embeddings", "num_hidden_layers", "hidden_size"):
            if ck in hf_cfg and f"config.{ck}" not in inspector_kv and len(inspector_kv) < 95:
                inspector_kv[f"config.{ck}"] = str(hf_cfg[ck])[:160]

    tok_cfg = _read_json_near(p.parent, "tokenizer_config.json")
    if tok_cfg and not chat_tpl_raw and tok_cfg.get("chat_template"):
        chat_tpl_raw = str(tok_cfg["chat_template"])[:3000]
        tl = chat_tpl_raw.lower()
        if any(t in tl for t in ("<think>", "reasoning_content", "enable_thinking", "<|thought|>")): _mark_cap("thinking", "tokenizer_config.json")
        if any(t in tl for t in ("tool_call", "<tools>", "function_call", "[available_tools]", "tools")): _mark_cap("tools", "tokenizer_config.json")

    if not rec_sampling:
        gen_cfg = _read_json_near(p.parent, "generation_config.json")
        if gen_cfg and any(k in gen_cfg for k in ("temperature", "top_p", "top_k")):
            rec_sampling = {"temp": round(float(gen_cfg.get("temperature", 0.7)), 2), "top_p": round(float(gen_cfg.get("top_p", 0.9)), 2), "min_p": round(float(gen_cfg.get("min_p", 0.05)), 2), "top_k": int(gen_cfg.get("top_k", 40)), "source": "generation_config.json"}

    if head_count > 0:
        if head_count_kv <= 0: head_count_kv = float(head_count)
        if head_dim_k <= 0 and embedding_length > 0: head_dim_k = max(32, embedding_length // head_count)
        if head_dim_v <= 0: head_dim_v = head_dim_k

    if paired_mmproj:
        _mark_cap("vision", f"Eşleşen mmproj ({os.path.basename(paired_mmproj)})")
        if "audio" in paired_mmproj.lower() or "omni" in lname: _mark_cap("audio", f"Eşleşen mmproj ({os.path.basename(paired_mmproj)})")
    if any(k in lname for k in ("-vl", "_vl", "vision", "llava", "pixtral", "minicpm-v", "internvl", "gemma-3", "gemma3", "gemma-4", "qwen2.5-vl", "qwen3-vl", "omni")): _mark_cap("vision", "Model ailesi / dosya adı")
    if any(k in lname for k in ("audio", "omni", "whisper", "ultravox", "speech", "heartmula", "ace-step", "yue", "levo", "minimax")): _mark_cap("audio", "Model ailesi / dosya adı")
    if any(k in lname for k in ("-r1", "deepseek-r1", "qwq", "thinking", "think", "reason", "qwen3", "qwen-3", "gpt-oss", "glm-4.5", "glm-4.7")): _mark_cap("thinking", "Model ailesi / dosya adı")
    if category == "llm" and any(k in lname for k in ("tool", "instruct", "qwen2.5", "qwen3", "llama-3.1", "llama-3.2", "llama-3.3", "mistral", "deepseek", "glm-4", "hermes", "command-r", "gemma-3", "gemma-4", "gpt-oss")): _mark_cap("tools", "Model ailesi / Instruct")
    if "yarn" in lname or (rope_freq_base >= 100000.0 and context_window >= 32768): _mark_cap("yarn", f"Yüksek RoPE Base ({int(rope_freq_base):,})" if rope_freq_base >= 100000.0 else "Dosya adı")
    if any(k in lname for k in ("moe", "mixtral", "-a3b", "-a4b", "-a22b", "-a14b", "8x7b", "8x22b")): _mark_cap("moe", "MoE model ailesi")

    if category == "llm" and not rec_sampling:
        rec_sampling = infer_optimal_samplers(
            fname, arch, general_name or model_folder, bool(caps.get("thinking")),
            kv_temp=kv_t, kv_topp=kv_tp, kv_minp=kv_mp, kv_topk=kv_tk
        )
    role_tr, role_en = _infer_model_role(category, lname, arch, caps)
    attn_label = _build_attention_label(head_count, head_count_kv, full_attn_layers, linear_attn_layers, kv_lora_rank, sliding_window)
    active_params_est = _infer_active_params_label(params, expert_count, expert_used_count, lname)

    return {
        "name": display_name, "filename": fname, "publisher": publisher,
        "model_folder": model_folder, "quant_folder": quant_folder, "path": str(p),
        "category": category, "format": file_type, "quant": quant or "Standart",
        "params": params or "—", "param_count_raw": param_count_raw, "active_params_est": active_params_est,
        "size": format_size_bytes(size_bytes), "size_bytes": size_bytes,
        "context_window": context_window, "block_count": block_count,
        "embedding_length": embedding_length, "ffn_length": ffn_length, "vocab_size": vocab_size,
        "head_count": head_count, "head_count_kv": head_count_kv, "head_dim_k": head_dim_k, "head_dim_v": head_dim_v,
        "sliding_window": sliding_window, "full_attention_interval": full_attention_interval,
        "full_attn_layers": full_attn_layers, "linear_attn_layers": linear_attn_layers, "fixed_state_bytes": fixed_state_bytes,
        "kv_layer_count": kv_layer_count, "kv_lora_rank": kv_lora_rank,
        "base_context": context_window, "rope_freq_base": rope_freq_base, "rope_scale": rope_scale, "yarn_orig_ctx": yarn_orig_ctx, "rope_scaling_type": rope_scaling_type,
        "expert_count": expert_count, "expert_used_count": expert_used_count, "mtp_layers": mtp_layers,
        "arch": arch, "role_tr": role_tr, "role_en": role_en, "attention_label": attn_label,
        "mmproj_path": paired_mmproj, "parts_count": parts_count,
        "capabilities": caps, "cap_evidence": cap_evidence,
        "recommended_sampling": rec_sampling, "inspector_kv": inspector_kv, "chat_template_preview": chat_tpl_raw[:2500],
    }


def estimate_llm_memory(
    model_info: dict, ctx_size: int, gpu_layers: int,
    cache_type_k: str = "f16", cache_type_v: str = "f16",
    parallel_slots: int = 1, batch_size: int = 2048,
    mmproj_path: str = "", hw_alloc: dict = None,
    ram_spillover: bool = True, vram_headroom_mb: int = 512, cpu_moe: bool = False
) -> dict:
    gib = 1024 ** 3
    weights_bytes = int(model_info.get("size_bytes") or 0)
    mmproj_bytes = os.path.getsize(mmproj_path) if (mmproj_path and os.path.isfile(mmproj_path)) else 0

    block_count = int(model_info.get("block_count") or 0)
    total_layers = (block_count + 1) if block_count > 0 else 40
    requested_layers = max(0, min(int(gpu_layers), total_layers))

    hw = hw_alloc or {}
    prim = hw.get("primary") or {"name": "GPU 0", "effective_vram_gb": 0.0, "vram_total_gb": 0.0, "is_cpu": True}
    sec = hw.get("secondary")
    is_multi = bool(hw.get("is_multi_gpu", False))
    active_gpus = hw.get("active_gpus") or ([] if prim.get("is_cpu") else [prim])
    ram_total_gb = max(float(hw.get("ram_total_gb") or 16.0), 1.0)
    is_cpu_only = bool(prim.get("is_cpu", False))

    eff_vram_gb = float(prim.get("effective_vram_gb") or prim.get("vram_total_gb") or 0.0)
    usable_vram_gb = max(0.0, eff_vram_gb - max(0.0, float(vram_headroom_mb) / 1024.0)) if eff_vram_gb > 0 else 0.0

    bk = KV_CACHE_BYTES_PER_ELEM.get(str(cache_type_k).lower(), 2.0)
    bv = KV_CACHE_BYTES_PER_ELEM.get(str(cache_type_v).lower(), 2.0)
    slots = max(1, int(parallel_slots))
    ctx = max(512, int(ctx_size))

    kv_lc = int(model_info.get("kv_layer_count") or model_info.get("full_attn_layers") or 0)
    fai = int(model_info.get("full_attention_interval") or 0)
    arch_low = str(model_info.get("arch") or "").lower()
    if kv_lc > 0: n_layers_kv = kv_lc
    elif fai > 1 and block_count > 0: n_layers_kv = max(1, block_count // fai)
    elif arch_low in ("qwen35", "qwen35moe", "qwen3next") and block_count >= 8: n_layers_kv = max(1, block_count // 4)
    else: n_layers_kv = block_count if block_count > 0 else 32

    n_kv_heads = float(model_info.get("head_count_kv") or 0.0)
    dk = int(model_info.get("head_dim_k") or 0)
    dv = int(model_info.get("head_dim_v") or 0)
    kv_lora = int(model_info.get("kv_lora_rank") or 0)
    swa = int(model_info.get("sliding_window") or 0)
    fixed_state_b = int(model_info.get("fixed_state_bytes") or 0)

    if kv_lora > 0:
        kv_bytes = fixed_state_b + n_layers_kv * ctx * ((kv_lora + 64) * bk) * slots
    elif n_kv_heads > 0 and dk > 0:
        eff_ctx = int(ctx * 0.35 + swa * 0.65) if (0 < swa < ctx) else ctx
        kv_bytes = fixed_state_b + n_layers_kv * eff_ctx * n_kv_heads * (dk * bk + (dv or dk) * bv) * slots
    else:
        kv_bytes = fixed_state_b + n_layers_kv * ctx * 8 * 128 * (bk + bv) * slots

    kv_total_gb = kv_bytes / gib
    kv_per_1k_mb = round((kv_total_gb * 1024.0) / max(0.5, ctx / 1024.0), 1)
    emb = int(model_info.get("embedding_length") or 4096)
    compute_gb = ((320 * 1024 * 1024) + (int(batch_size) * emb * 12)) / gib

    is_moe_model = bool(model_info.get("capabilities", {}).get("moe", False))
    moe_ram_gb = 0.0
    is_cmf_model = str(model_info.get("format", "")).upper() == "CMF"
    offloadable_weights_gb = weights_bytes / gib
    if is_cmf_model and offloadable_weights_gb > 12.0:
        offloadable_weights_gb = min(offloadable_weights_gb, max(8.0, usable_vram_gb * 0.72 if usable_vram_gb > 0 else 12.0))
    if cpu_moe and is_moe_model:
        moe_ram_gb = offloadable_weights_gb * 0.72
        offloadable_weights_gb = offloadable_weights_gb * 0.28

    mmproj_gb = mmproj_bytes / gib
    kv_on_sec_gpu = False
    kv_forced_cpu = bool(sec and sec.get("mode") == "cpu")

    def _calc_for_layers(n_gpu_layers: int, force_kv_ram: bool):
        ratio = 0.0 if (is_cpu_only or total_layers <= 0) else (n_gpu_layers / float(total_layers))
        w_gpu = (offloadable_weights_gb * ratio) + (mmproj_gb if ratio > 0 else 0.0)
        w_ram = moe_ram_gb + (offloadable_weights_gb * (1.0 - ratio)) + (mmproj_gb if ratio == 0 else 0.0)
        if is_cpu_only or ratio == 0.0 or kv_forced_cpu or force_kv_ram:
            k_gpu, k_sec, k_ram = 0.0, 0.0, kv_total_gb
        elif kv_on_sec_gpu:
            k_gpu, k_sec, k_ram = 0.0, kv_total_gb, 0.0
        else:
            k_gpu, k_sec, k_ram = kv_total_gb * ratio, 0.0, kv_total_gb * (1.0 - ratio)
        c_gpu = compute_gb if (not is_cpu_only and ratio > 0) else 0.0
        c_ram = 0.0 if c_gpu > 0 else compute_gb
        return w_gpu, w_ram, k_gpu, k_sec, k_ram, c_gpu, c_ram

    effective_layers, auto_kv_to_ram, spillover_active = requested_layers, False, False
    w_gpu, w_ram, k_gpu, k_sec, k_ram, c_gpu, c_ram = _calc_for_layers(effective_layers, False)
    vram_needed = w_gpu + k_gpu + c_gpu

    if ram_spillover and not is_cpu_only and usable_vram_gb > 0 and vram_needed > usable_vram_gb:
        spillover_active = True
        if k_gpu > 0 and (w_gpu + c_gpu) <= usable_vram_gb:
            auto_kv_to_ram = True
            w_gpu, w_ram, k_gpu, k_sec, k_ram, c_gpu, c_ram = _calc_for_layers(effective_layers, True)
            vram_needed = w_gpu + k_gpu + c_gpu
        if vram_needed > usable_vram_gb:
            try_kv_ram = (not kv_on_sec_gpu) and (kv_total_gb > usable_vram_gb * 0.45)
            lo, hi, best_n = 0, requested_layers, 0
            while lo <= hi:
                mid = (lo + hi) // 2
                wg, _, kg, _, _, cg, _ = _calc_for_layers(mid, try_kv_ram)
                if (wg + kg + cg) <= usable_vram_gb:
                    best_n = mid; lo = mid + 1
                else:
                    hi = mid - 1
            effective_layers = best_n
            auto_kv_to_ram = try_kv_ram and (best_n > 0)
            w_gpu, w_ram, k_gpu, k_sec, k_ram, c_gpu, c_ram = _calc_for_layers(effective_layers, auto_kv_to_ram)
            vram_needed = w_gpu + k_gpu + c_gpu

    ram_needed = w_ram + k_ram + c_ram
    total_mem = vram_needed + ram_needed + k_sec
    device_bars = []
    from core.i18n import i18n

    def _bar_status(used: float, cap: float, is_ram: bool = False) -> tuple:
        if cap <= 0: return 0, "ok", "—"
        raw_pct = (used / cap) * 100.0
        pct, rp = int(min(100, round(raw_pct))), int(round(raw_pct))
        if is_ram:
            if raw_pct <= 75: return pct, "ram", i18n.pick(f"RAM %{rp}", f"RAM {rp}%")
            if raw_pct <= 92: return pct, "warn", i18n.pick(f"⚠ RAM %{rp}", f"⚠ RAM {rp}%")
            return pct, "over", i18n.pick(f"✖ +{used - cap:.1f}G RAM aşımı", f"✖ +{used - cap:.1f}G RAM over")
        if raw_pct <= 85: return pct, "ok", i18n.pick(f"✓ %{rp}", f"✓ {rp}%")
        if raw_pct <= 99: return pct, "warn", i18n.pick(f"⚠ Sınırda (%{rp})", f"⚠ Near limit ({rp}%)")
        return pct, "over", i18n.pick(f"✖ +{used - cap:.1f} GB taşma", f"✖ +{used - cap:.1f} GB overflow")

    if is_cpu_only or eff_vram_gb <= 0:
        pct, kind, st_txt = _bar_status(total_mem, ram_total_gb, is_ram=True)
        device_bars.append({"label": i18n.pick("Sistem RAM (CPU Modu)", "System RAM (CPU Mode)"), "used_gb": round(total_mem, 2), "total_gb": round(ram_total_gb, 1), "pct": pct, "kind": kind, "status": st_txt})
    else:
        if is_multi and len(active_gpus) >= 2:
            sum_cap = sum(max(0.5, float(g.get("effective_vram_gb") or 0.5)) for g in active_gpus)
            for g in active_gpus:
                g_cap = float(g.get("effective_vram_gb") or g.get("vram_total_gb") or 0.0)
                share = vram_needed * (max(0.5, g_cap) / sum_cap)
                tag = " (iGPU+GTT)" if g.get("is_igpu") else ""
                pct, kind, st_txt = _bar_status(share, g_cap, is_ram=False)
                device_bars.append({"label": f"GPU {g.get('index', 0)} • {g.get('name', 'GPU')}{tag}", "used_gb": round(share, 2), "total_gb": round(g_cap, 1), "pct": pct, "kind": kind, "status": st_txt})
        else:
            tag = " (iGPU+GTT)" if prim.get("is_igpu") else ""
            pct, kind, st_txt = _bar_status(vram_needed, eff_vram_gb, is_ram=False)
            if spillover_active and kind != "over":
                st_txt = i18n.pick(f"✓ Taşma Aktif ({effective_layers}/{total_layers} katman)", f"✓ Spillover ({effective_layers}/{total_layers} layers)")
            device_bars.append({"label": f"GPU {prim.get('index', 0)} • {prim.get('name', 'GPU')}{tag}", "used_gb": round(vram_needed, 2), "total_gb": round(eff_vram_gb, 1), "pct": pct, "kind": kind, "status": st_txt})
        if ram_needed > 0.05:
            pct, kind, st_txt = _bar_status(ram_needed, ram_total_gb, is_ram=True)
            role_note = i18n.pick("Taşma + KV", "Spillover + KV") if auto_kv_to_ram else (i18n.pick("MoE + Taşma", "MoE + Spillover") if (cpu_moe and is_moe_model) else i18n.pick("Taşma / Offload", "Spillover / Offload"))
            device_bars.append({"label": f"{i18n.pick('Sistem RAM', 'System RAM')} ({role_note})", "used_gb": round(ram_needed, 2), "total_gb": round(ram_total_gb, 1), "pct": pct, "kind": kind, "status": st_txt})

    return {
        "weights_gpu_gb": round(w_gpu, 2), "weights_ram_gb": round(w_ram, 2),
        "kv_total_gb": round(kv_total_gb, 2), "kv_per_1k_mb": kv_per_1k_mb,
        "kv_gpu_gb": round(k_gpu, 2), "kv_sec_gb": round(k_sec, 2), "kv_ram_gb": round(k_ram, 2),
        "compute_gb": round(compute_gb, 2), "vram_needed_gb": round(vram_needed, 2),
        "ram_needed_gb": round(ram_needed, 2), "total_mem_gb": round(total_mem, 2),
        "total_layers": total_layers, "requested_layers": requested_layers,
        "effective_gpu_layers": effective_layers, "auto_kv_to_ram": auto_kv_to_ram,
        "spillover_active": spillover_active, "device_bars": device_bars
    }
