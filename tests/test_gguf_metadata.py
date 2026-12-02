import os
import struct
import tempfile
import unittest
from core.gguf_metadata import (
    GGUF_MAGIC,
    read_gguf_header,
    estimate_llm_memory,
    format_param_count,
    infer_quant_from_name,
)


def _pack_gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _write_synthetic_gguf(path: str):
    """Test amaçlı geçerli GGUF v3 ikili başlığı ve 2 tensör tanımı oluşturur."""
    kvs = [
        ("general.architecture", 8, _pack_gguf_str("llama")),
        ("general.name", 8, _pack_gguf_str("Synthetic-Test-8B")),
        ("llama.block_count", 4, struct.pack("<I", 32)),
        ("llama.context_length", 4, struct.pack("<I", 8192)),
        ("llama.embedding_length", 4, struct.pack("<I", 4096)),
        ("llama.attention.head_count", 4, struct.pack("<I", 32)),
        ("llama.attention.head_count_kv", 4, struct.pack("<I", 8)),
    ]
    tensors = [
        ("token_embd.weight", (4096, 1000)),
        ("blk.0.attn_q.weight", (4096, 4096)),
    ]
    with open(path, "wb") as f:
        f.write(GGUF_MAGIC)
        f.write(struct.pack("<IQQ", 3, len(tensors), len(kvs)))
        for k, vtype, raw_val in kvs:
            f.write(_pack_gguf_str(k))
            f.write(struct.pack("<I", vtype))
            f.write(raw_val)
        for tname, dims in tensors:
            f.write(_pack_gguf_str(tname))
            f.write(struct.pack("<I", len(dims)))
            f.write(struct.pack(f"<{len(dims)}Q", *dims))
            f.write(struct.pack("<IQ", 0, 0))  # ggml_type + offset (12 bytes)


class TestGGUFMetadata(unittest.TestCase):
    def test_read_synthetic_gguf_header(self):
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "test_model.gguf")
            _write_synthetic_gguf(fp)
            meta = read_gguf_header(fp)
            self.assertEqual(meta["_gguf_version"], 3)
            self.assertEqual(meta["_tensor_count"], 2)
            self.assertEqual(meta["general.architecture"], "llama")
            self.assertEqual(meta["llama.block_count"], 32)
            self.assertEqual(meta["llama.context_length"], 8192)
            self.assertEqual(meta["llama.attention.head_count_kv"], 8)
            expected_params = 4096 * 1000 + 4096 * 4096
            self.assertEqual(meta["_computed_param_count"], expected_params)

    def test_corrupt_and_truncated_gguf_handled_safely(self):
        with tempfile.TemporaryDirectory() as td:
            bad = os.path.join(td, "bad.gguf")
            with open(bad, "wb") as f:
                f.write(b"NOTG123456")
            self.assertEqual(read_gguf_header(bad), {})

            trunc = os.path.join(td, "trunc.gguf")
            with open(trunc, "wb") as f:
                f.write(GGUF_MAGIC + b"\x03\x00\x00\x00")
            self.assertEqual(read_gguf_header(trunc), {})

    def test_estimate_llm_memory_scales_with_ctx_and_kv_quant(self):
        model_info = {
            "size_bytes": 5 * (1024 ** 3),
            "block_count": 32,
            "head_count_kv": 8,
            "head_dim_k": 128,
            "head_dim_v": 128,
            "embedding_length": 4096,
            "arch": "llama",
            "capabilities": {},
        }
        hw = {
            "primary": {"name": "GPU 0", "effective_vram_gb": 16.0, "vram_total_gb": 16.0, "is_cpu": False},
            "ram_total_gb": 32.0,
        }
        est_f16_4k = estimate_llm_memory(model_info, ctx_size=4096, gpu_layers=33, cache_type_k="f16", cache_type_v="f16", hw_alloc=hw)
        est_f16_16k = estimate_llm_memory(model_info, ctx_size=16384, gpu_layers=33, cache_type_k="f16", cache_type_v="f16", hw_alloc=hw)
        est_q4_16k = estimate_llm_memory(model_info, ctx_size=16384, gpu_layers=33, cache_type_k="q4_0", cache_type_v="q4_0", hw_alloc=hw)

        self.assertGreater(est_f16_16k["kv_total_gb"], est_f16_4k["kv_total_gb"])
        self.assertLess(est_q4_16k["kv_total_gb"], est_f16_16k["kv_total_gb"])

    def test_format_and_quant_helpers(self):
        self.assertIn("B", format_param_count(8_030_000_000))
        self.assertEqual(infer_quant_from_name("Qwen3-8B-Q4_K_M.gguf"), "Q4_K_M")


if __name__ == "__main__":
    unittest.main()
