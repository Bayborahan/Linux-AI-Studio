import os
import re
from pathlib import Path
from core.media_header_inspector import inspect_media_header, flush_header_cache
from core.model_detective import (
    check_tensor_math_compatibility,
    extract_companions_from_readme,
    infer_missing_from_tensor_dna,
)
import requests
from PyQt6.QtCore import QThread, pyqtSignal
from core.gguf_metadata import format_size_bytes, infer_quant_from_name
from core.hf_hub_manager import HF_API, HF_BASE, get_hf_headers
from core.hf.smart_helper import quick_check_model_file_integrity

# Format rozeti haritası
FORMAT_MAP = {
    ".gguf": "GGUF",
    ".cmf": "CMF",
    ".safetensors": "SafeTensors",
    ".onnx": "ONNX",
    ".onnx_data": "ONNX",
    ".pt": "PyTorch",
    ".pth": "PyTorch",
    ".bin": "BIN",
    ".ckpt": "CKPT",
}

# Eksik ve önerilen bileşenler için doğrulanmış Hugging Face varyasyon kataloğu
COMPANION_VARIATIONS = {
    "flux_vae": {
        "role_group": "vae",
        "role_label": "VAE (Autoencoder)",
        "desc_en": "Required 16-channel Variational Autoencoder (ae.safetensors) for FLUX.1 / Chroma / Z-Image decoding.",
        "variations": [
            {"label": "ae.safetensors (BF16 / Official)", "quant": "BF16", "format": "SafeTensors", "size": "335 MB", "repo_id": "ffxvs/vae-flux", "rpath": "ae.safetensors"},
            {"label": "ae.safetensors (Comfy Mirror)", "quant": "BF16", "format": "SafeTensors", "size": "335 MB", "repo_id": "Comfy-Org/Lumina_Image_2.0_Repackaged", "rpath": "split_files/vae/ae.safetensors"},
        ]
    },
    "clip_l": {
        "role_group": "encoder",
        "role_label": "CLIP-L Text Encoder",
        "desc_en": "Required CLIP ViT-L/14 text encoder for pooled semantic prompt guidance.",
        "variations": [
            {"label": "clip_l.safetensors (FP16)", "quant": "FP16", "format": "SafeTensors", "size": "246 MB", "repo_id": "comfyanonymous/flux_text_encoders", "rpath": "clip_l.safetensors"},
        ]
    },
    "clip_g": {
        "role_group": "encoder",
        "role_label": "CLIP-G Text Encoder",
        "desc_en": "OpenCLIP ViT-bigG text encoder required by SD 3.5 for detailed visual semantics.",
        "variations": [
            {"label": "clip_g.safetensors (FP16)", "quant": "FP16", "format": "SafeTensors", "size": "1.39 GB", "repo_id": "Comfy-Org/stable-diffusion-3.5-fp8", "rpath": "text_encoders/clip_g.safetensors"},
        ]
    },
    "t5_xxl": {
        "role_group": "encoder",
        "role_label": "T5-XXL Text Encoder",
        "desc_en": "Required T5-XXL encoder for complex prompt comprehension (choose quantization based on your VRAM/RAM).",
        "variations": [
            {"label": "t5-v1_1-xxl-encoder-Q4_K_M.gguf (Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "2.90 GB", "repo_id": "city96/t5-v1_1-xxl-encoder-gguf", "rpath": "t5-v1_1-xxl-encoder-Q4_K_M.gguf"},
            {"label": "t5-v1_1-xxl-encoder-Q5_K_M.gguf (Balanced)", "quant": "Q5_K_M", "format": "GGUF", "size": "3.45 GB", "repo_id": "city96/t5-v1_1-xxl-encoder-gguf", "rpath": "t5-v1_1-xxl-encoder-Q5_K_M.gguf"},
            {"label": "t5-v1_1-xxl-encoder-Q8_0.gguf (High Quality)", "quant": "Q8_0", "format": "GGUF", "size": "5.06 GB", "repo_id": "city96/t5-v1_1-xxl-encoder-gguf", "rpath": "t5-v1_1-xxl-encoder-Q8_0.gguf"},
            {"label": "t5xxl_fp8_e4m3fn.safetensors (FP8)", "quant": "FP8", "format": "SafeTensors", "size": "4.89 GB", "repo_id": "comfyanonymous/flux_text_encoders", "rpath": "t5xxl_fp8_e4m3fn.safetensors"},
            {"label": "t5xxl_fp16.safetensors (Full FP16)", "quant": "FP16", "format": "SafeTensors", "size": "9.79 GB", "repo_id": "comfyanonymous/flux_text_encoders", "rpath": "t5xxl_fp16.safetensors"},
        ]
    },
    "qwen_image_vae": {
        "role_group": "vae",
        "role_label": "Qwen-Image VAE",
        "desc_en": "Required 3D VAE to decode Qwen-Image diffusion latents into final pixels.",
        "variations": [
            {"label": "qwen_image_vae.safetensors (BF16)", "quant": "BF16", "format": "SafeTensors", "size": "254 MB", "repo_id": "Comfy-Org/Qwen-Image_ComfyUI", "rpath": "split_files/vae/qwen_image_vae.safetensors"},
        ]
    },
    "qwen_vl_enc": {
        "role_group": "encoder",
        "role_label": "Qwen2.5-VL-7B Text Encoder (Standard / Uncensored)",
        "desc_en": "Required multimodal LLM text encoder for Qwen-Image 1.0 / Edit. Choose Standard or Uncensored (Abliterated) quant.",
        "variations": [
            {"label": "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf (Standard • Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "4.68 GB", "repo_id": "unsloth/Qwen2.5-VL-7B-Instruct-GGUF", "rpath": "Qwen2.5-VL-7B-Instruct-Q4_K_M.gguf", "uncensored": False},
            {"label": "Qwen2.5-VL-7B-Instruct-Q8_0.gguf (Standard • High Quality)", "quant": "Q8_0", "format": "GGUF", "size": "8.10 GB", "repo_id": "unsloth/Qwen2.5-VL-7B-Instruct-GGUF", "rpath": "Qwen2.5-VL-7B-Instruct-Q8_0.gguf", "uncensored": False},
            {"label": "qwen_2.5_vl_7b_fp8_scaled.safetensors (Standard • FP8)", "quant": "FP8", "format": "SafeTensors", "size": "9.38 GB", "repo_id": "Comfy-Org/Qwen-Image_ComfyUI", "rpath": "split_files/text_encoders/qwen_2.5_vl_7b_fp8_scaled.safetensors", "uncensored": False},
            {"label": "Qwen2.5-VL-7B-Instruct-abliterated.Q4_K_M.gguf (Uncensored • Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "4.68 GB", "repo_id": "mradermacher/Qwen2.5-VL-7B-Instruct-abliterated-GGUF", "rpath": "Qwen2.5-VL-7B-Instruct-abliterated.Q4_K_M.gguf", "uncensored": True},
            {"label": "Qwen2.5-VL-7B-Instruct-abliterated.Q6_K.gguf (Uncensored • Balanced)", "quant": "Q6_K", "format": "GGUF", "size": "6.25 GB", "repo_id": "mradermacher/Qwen2.5-VL-7B-Instruct-abliterated-GGUF", "rpath": "Qwen2.5-VL-7B-Instruct-abliterated.Q6_K.gguf", "uncensored": True},
            {"label": "Qwen2.5-VL-7B-Instruct-abliterated.Q8_0.gguf (Uncensored • Max)", "quant": "Q8_0", "format": "GGUF", "size": "8.10 GB", "repo_id": "mradermacher/Qwen2.5-VL-7B-Instruct-abliterated-GGUF", "rpath": "Qwen2.5-VL-7B-Instruct-abliterated.Q8_0.gguf", "uncensored": True},
        ]
    },
    "qwen3_4b_enc": {
        "role_group": "encoder",
        "role_label": "Qwen3-4B Text Encoder (Standard / Uncensored)",
        "desc_en": "Required Qwen3-4B language encoder used by Z-Image. Choose Standard or Uncensored (Abliterated) quant.",
        "variations": [
            {"label": "Qwen3-4B-Q4_K_M.gguf (Standard • Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "2.50 GB", "repo_id": "unsloth/Qwen3-4B-GGUF", "rpath": "Qwen3-4B-Q4_K_M.gguf", "uncensored": False},
            {"label": "Qwen3-4B-Q8_0.gguf (Standard • High Quality)", "quant": "Q8_0", "format": "GGUF", "size": "4.28 GB", "repo_id": "unsloth/Qwen3-4B-GGUF", "rpath": "Qwen3-4B-Q8_0.gguf", "uncensored": False},
            {"label": "mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf (Uncensored • Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "2.50 GB", "repo_id": "bartowski/mlabonne_Qwen3-4B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf", "uncensored": True},
            {"label": "mlabonne_Qwen3-4B-abliterated-Q6_K.gguf (Uncensored • Balanced)", "quant": "Q6_K", "format": "GGUF", "size": "3.31 GB", "repo_id": "bartowski/mlabonne_Qwen3-4B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-4B-abliterated-Q6_K.gguf", "uncensored": True},
            {"label": "mlabonne_Qwen3-4B-abliterated-Q8_0.gguf (Uncensored • Max)", "quant": "Q8_0", "format": "GGUF", "size": "4.28 GB", "repo_id": "bartowski/mlabonne_Qwen3-4B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-4B-abliterated-Q8_0.gguf", "uncensored": True},
        ]
    },
    "wan_vae": {
        "role_group": "vae",
        "role_label": "Wan 2.1 / 2.2 Video VAE",
        "desc_en": "Required 3D causal video VAE to decode spatio-temporal latents into video frames.",
        "variations": [
            {"label": "wan_2.1_vae.safetensors (Wan 2.1 / 2.2-14B)", "quant": "BF16", "format": "SafeTensors", "size": "254 MB", "repo_id": "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "rpath": "split_files/vae/wan_2.1_vae.safetensors"},
            {"label": "wan2.2_vae.safetensors (Wan 2.2-5B)", "quant": "BF16", "format": "SafeTensors", "size": "1.41 GB", "repo_id": "Comfy-Org/Wan_2.2_ComfyUI_Repackaged", "rpath": "split_files/vae/wan2.2_vae.safetensors"},
        ]
    },
    "umt5_xxl": {
        "role_group": "encoder",
        "role_label": "UMT5-XXL Text Encoder",
        "desc_en": "Required multilingual UMT5-XXL text encoder for Wan 2.1 / Wan 2.2 video generation.",
        "variations": [
            {"label": "umt5-xxl-encoder-Q4_K_M.gguf (Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "3.16 GB", "repo_id": "city96/umt5-xxl-encoder-gguf", "rpath": "umt5-xxl-encoder-Q4_K_M.gguf"},
            {"label": "umt5-xxl-encoder-Q5_K_M.gguf (Balanced)", "quant": "Q5_K_M", "format": "GGUF", "size": "3.85 GB", "repo_id": "city96/umt5-xxl-encoder-gguf", "rpath": "umt5-xxl-encoder-Q5_K_M.gguf"},
            {"label": "umt5-xxl-encoder-Q8_0.gguf (High Quality)", "quant": "Q8_0", "format": "GGUF", "size": "5.97 GB", "repo_id": "city96/umt5-xxl-encoder-gguf", "rpath": "umt5-xxl-encoder-Q8_0.gguf"},
            {"label": "umt5_xxl_fp8_e4m3fn_scaled.safetensors (FP8)", "quant": "FP8", "format": "SafeTensors", "size": "6.74 GB", "repo_id": "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "rpath": "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors"},
        ]
    },
    "clip_vision_h": {
        "role_group": "encoder",
        "role_label": "CLIP Vision H (I2V)",
        "desc_en": "Required visual encoder for Image-to-Video (I2V) conditioning in Wan 2.1/2.2.",
        "variations": [
            {"label": "clip_vision_h.safetensors (FP16)", "quant": "FP16", "format": "SafeTensors", "size": "1.26 GB", "repo_id": "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "rpath": "split_files/clip_vision/clip_vision_h.safetensors"},
        ]
    },
    "hunyuan_vae": {
        "role_group": "vae",
        "role_label": "HunyuanVideo VAE",
        "desc_en": "Required 3D video VAE for decoding HunyuanVideo latents into video frames.",
        "variations": [
            {"label": "hunyuan_video_vae_bf16.safetensors (BF16)", "quant": "BF16", "format": "SafeTensors", "size": "493 MB", "repo_id": "Comfy-Org/HunyuanVideo_repackaged", "rpath": "split_files/vae/hunyuan_video_vae_bf16.safetensors"},
        ]
    },
    "hunyuan_llm_enc": {
        "role_group": "encoder",
        "role_label": "LLaVA-Llama-3 Text Encoder",
        "desc_en": "Required Llama-3 based text encoder for HunyuanVideo prompt conditioning.",
        "variations": [
            {"label": "llava_llama3_fp8_scaled.safetensors (FP8)", "quant": "FP8", "format": "SafeTensors", "size": "9.09 GB", "repo_id": "Comfy-Org/HunyuanVideo_repackaged", "rpath": "split_files/text_encoders/llava_llama3_fp8_scaled.safetensors"},
        ]
    },
    "sdxl_vae": {
        "role_group": "vae",
        "role_label": "SDXL Fix VAE (Optional)",
        "desc_en": "Recommended FP16-fixed VAE to prevent NaN/black-image artifacts on SDXL checkpoints.",
        "variations": [
            {"label": "sdxl_vae.safetensors (FP16 Fix)", "quant": "FP16", "format": "SafeTensors", "size": "335 MB", "repo_id": "madebyollin/sdxl-vae-fp16-fix", "rpath": "sdxl_vae.safetensors"},
        ]
    },
    "flux3_klein_vae": {
        "role_group": "vae",
        "role_label": "FLUX-3 Klein / FLUX.2 Shared 32-Ch VAE",
        "desc_en": "FLUX-3 Klein natively shares the 32-channel FLUX.2 Autoencoder architecture (official filename: flux2-vae.safetensors).",
        "variations": [
            {"label": "flux2-vae.safetensors (FLUX.3 Klein & FLUX.2 Shared 32-Ch • Comfy Mirror)", "quant": "BF16", "format": "SafeTensors", "size": "336 MB", "repo_id": "Comfy-Org/Flux-2-Dev", "rpath": "split_files/vae/flux2-vae.safetensors"},
            {"label": "flux2-vae.safetensors (FLUX.3 Klein Official BFL • Gated)", "quant": "BF16", "format": "SafeTensors", "size": "336 MB", "repo_id": "black-forest-labs/flux-3-image-klein-comfy", "rpath": "vae/flux2-vae.safetensors"},
        ]
    },
    "qwen_image_21_vae": {
        "role_group": "vae",
        "role_label": "Qwen-Image 2.1 VAE (64-ch)",
        "desc_en": "Required 64-channel Qwen-Image 2.1 VAE (qwen_image_2.1_vae_bf16.safetensors). Older 16-channel qwen_image_vae.safetensors is NOT compatible with v2.1!",
        "variations": [
            {"label": "qwen_image_2.1_vae_bf16.safetensors (BF16 • 64-ch • Qwen-Image 2.1)", "quant": "BF16", "format": "SafeTensors", "size": "644 MB", "repo_id": "Comfy-Org/Qwen-Image-2.1", "rpath": "vae/qwen_image_2.1_vae_bf16.safetensors"},
        ]
    },
    "qwen3_vl_8b_enc": {
        "role_group": "encoder",
        "role_label": "Qwen3-VL-8B Text Encoder (Standard / Uncensored)",
        "desc_en": "Required Qwen3-VL-8B multimodal text encoder for Qwen-Image 2.1. Choose Standard or Uncensored (Abliterated) quant.",
        "variations": [
            {"label": "Qwen3-VL-8B-Instruct-Q4_K_M.gguf (Standard • Balanced)", "quant": "Q4_K_M", "format": "GGUF", "size": "5.03 GB", "repo_id": "unsloth/Qwen3-VL-8B-Instruct-GGUF", "rpath": "Qwen3-VL-8B-Instruct-Q4_K_M.gguf", "uncensored": False},
            {"label": "Qwen3-VL-8B-Instruct-Q6_K.gguf (Standard • High Quality)", "quant": "Q6_K", "format": "GGUF", "size": "6.73 GB", "repo_id": "unsloth/Qwen3-VL-8B-Instruct-GGUF", "rpath": "Qwen3-VL-8B-Instruct-Q6_K.gguf", "uncensored": False},
            {"label": "Qwen3-VL-8B-Instruct-Q8_0.gguf (Standard • Max Precision)", "quant": "Q8_0", "format": "GGUF", "size": "8.71 GB", "repo_id": "unsloth/Qwen3-VL-8B-Instruct-GGUF", "rpath": "Qwen3-VL-8B-Instruct-Q8_0.gguf", "uncensored": False},
            {"label": "Qwen3-VL-8B-Instruct-Uncensored-V2.Q4_K_M.gguf (Uncensored • Balanced)", "quant": "Q4_K_M", "format": "GGUF", "size": "5.03 GB", "repo_id": "mradermacher/Qwen3-VL-8B-Instruct-Uncensored-V2-GGUF", "rpath": "Qwen3-VL-8B-Instruct-Uncensored-V2.Q4_K_M.gguf", "uncensored": True},
            {"label": "Qwen3-VL-8B-Instruct-Uncensored-V2.Q6_K.gguf (Uncensored • High Quality)", "quant": "Q6_K", "format": "GGUF", "size": "6.73 GB", "repo_id": "mradermacher/Qwen3-VL-8B-Instruct-Uncensored-V2-GGUF", "rpath": "Qwen3-VL-8B-Instruct-Uncensored-V2.Q6_K.gguf", "uncensored": True},
            {"label": "Qwen3-VL-8B-Instruct-Uncensored-V2.Q8_0.gguf (Uncensored • Max Precision)", "quant": "Q8_0", "format": "GGUF", "size": "8.71 GB", "repo_id": "mradermacher/Qwen3-VL-8B-Instruct-Uncensored-V2-GGUF", "rpath": "Qwen3-VL-8B-Instruct-Uncensored-V2.Q8_0.gguf", "uncensored": True},
        ]
    },
    "qwen3_vl_4b_enc": {
        "role_group": "encoder",
        "role_label": "Qwen3-4B Text Encoder (FLUX.2 Klein 4B • Standard / Uncensored)",
        "desc_en": "Required Qwen3 4B (2560d) language encoder used by FLUX.2 / FLUX-3 Klein 4B. Choose Standard or Uncensored (Abliterated) quant.",
        "variations": [
            {"label": "Qwen3-4B-Q4_K_M.gguf (Standard • Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "2.50 GB", "repo_id": "unsloth/Qwen3-4B-GGUF", "rpath": "Qwen3-4B-Q4_K_M.gguf", "uncensored": False},
            {"label": "Qwen3-4B-Q8_0.gguf (Standard • High Quality)", "quant": "Q8_0", "format": "GGUF", "size": "4.28 GB", "repo_id": "unsloth/Qwen3-4B-GGUF", "rpath": "Qwen3-4B-Q8_0.gguf", "uncensored": False},
            {"label": "mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf (Uncensored • Light)", "quant": "Q4_K_M", "format": "GGUF", "size": "2.50 GB", "repo_id": "bartowski/mlabonne_Qwen3-4B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-4B-abliterated-Q4_K_M.gguf", "uncensored": True},
            {"label": "mlabonne_Qwen3-4B-abliterated-Q6_K.gguf (Uncensored • Balanced)", "quant": "Q6_K", "format": "GGUF", "size": "3.31 GB", "repo_id": "bartowski/mlabonne_Qwen3-4B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-4B-abliterated-Q6_K.gguf", "uncensored": True},
            {"label": "mlabonne_Qwen3-4B-abliterated-Q8_0.gguf (Uncensored • Max)", "quant": "Q8_0", "format": "GGUF", "size": "4.28 GB", "repo_id": "bartowski/mlabonne_Qwen3-4B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-4B-abliterated-Q8_0.gguf", "uncensored": True},
        ]
    },
    "qwen3_8b_enc": {
        "role_group": "encoder",
        "role_label": "Qwen3-8B Text Encoder (FLUX.2 Klein 9B • Standard / Uncensored)",
        "desc_en": "Required Qwen3-8B (4096d -> 12288 txt_in) language encoder for FLUX.2 Klein 9B models. Qwen3-4B will crash with ggml_can_mul_mat on 9B!",
        "variations": [
            {"label": "Qwen3-8B-Q4_K_M.gguf (Standard • Balanced)", "quant": "Q4_K_M", "format": "GGUF", "size": "5.03 GB", "repo_id": "unsloth/Qwen3-8B-GGUF", "rpath": "Qwen3-8B-Q4_K_M.gguf", "uncensored": False},
            {"label": "Qwen3-8B-Q6_K.gguf (Standard • High Quality)", "quant": "Q6_K", "format": "GGUF", "size": "6.73 GB", "repo_id": "unsloth/Qwen3-8B-GGUF", "rpath": "Qwen3-8B-Q6_K.gguf", "uncensored": False},
            {"label": "Qwen3-8B-Q8_0.gguf (Standard • Max Precision)", "quant": "Q8_0", "format": "GGUF", "size": "8.71 GB", "repo_id": "unsloth/Qwen3-8B-GGUF", "rpath": "Qwen3-8B-Q8_0.gguf", "uncensored": False},
            {"label": "mlabonne_Qwen3-8B-abliterated-Q4_K_M.gguf (Uncensored • Balanced)", "quant": "Q4_K_M", "format": "GGUF", "size": "5.03 GB", "repo_id": "bartowski/mlabonne_Qwen3-8B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-8B-abliterated-Q4_K_M.gguf", "uncensored": True},
            {"label": "mlabonne_Qwen3-8B-abliterated-Q6_K.gguf (Uncensored • High Quality)", "quant": "Q6_K", "format": "GGUF", "size": "6.73 GB", "repo_id": "bartowski/mlabonne_Qwen3-8B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-8B-abliterated-Q6_K.gguf", "uncensored": True},
            {"label": "mlabonne_Qwen3-8B-abliterated-Q8_0.gguf (Uncensored • Max Precision)", "quant": "Q8_0", "format": "GGUF", "size": "8.71 GB", "repo_id": "bartowski/mlabonne_Qwen3-8B-abliterated-GGUF", "rpath": "mlabonne_Qwen3-8B-abliterated-Q8_0.gguf", "uncensored": True},
        ]
    },
    "qwen_image_lightning_lora": {
        "role_group": "lora",
        "optional": True,
        "role_label": "Qwen-Image Lightning Speed LoRA (Optional)",
        "desc_en": "Optional 4-step / 8-step distillation LoRA to accelerate Qwen-Image generation.",
        "variations": [
            {"label": "Qwen-Image-Lightning-8steps-V1.0.safetensors (8-Step Fast)", "quant": "BF16", "format": "SafeTensors", "size": "1.60 GB", "repo_id": "lightx2v/Qwen-Image-Lightning", "rpath": "Qwen-Image-Lightning-8steps-V1.0.safetensors"},
            {"label": "Qwen-Image-Lightning-4steps-V1.0.safetensors (4-Step Turbo)", "quant": "BF16", "format": "SafeTensors", "size": "1.60 GB", "repo_id": "lightx2v/Qwen-Image-Lightning", "rpath": "Qwen-Image-Lightning-4steps-V1.0.safetensors"},
        ]
    },
    "flux_turbo_lora": {
        "role_group": "lora",
        "optional": True,
        "role_label": "FLUX.1 Hyper / Turbo Speed LoRA (Optional)",
        "desc_en": "Optional 8-step distillation LoRA for faster FLUX.1-dev image synthesis.",
        "variations": [
            {"label": "Hyper-FLUX.1-dev-8steps-lora.safetensors (8-Step Turbo)", "quant": "FP16", "format": "SafeTensors", "size": "1.37 GB", "repo_id": "ByteDance/Hyper-SD", "rpath": "Hyper-FLUX.1-dev-8steps-lora.safetensors"},
        ]
    },
    "ace_music_dit": {
        "role_group": "main",
        "role_label": "ACE Music V1 Flash DiT (Ana Sentez)",
        "desc_en": "Required 2B Flow-Matching Diffusion Transformer (DiT) for ACE Music V1 Flash (acemusic.cpp).",
        "variations": [
            {"label": "ACE-Music-V1-Flash-dit-Q8_0.gguf (Official Recommended)", "quant": "Q8_0", "format": "GGUF", "size": "3.20 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-dit-Q8_0.gguf"},
            {"label": "ACE-Music-V1-Flash-dit-Q6_K.gguf (Balanced)", "quant": "Q6_K", "format": "GGUF", "size": "2.48 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-dit-Q6_K.gguf"},
            {"label": "ACE-Music-V1-Flash-dit-Q5_K_M.gguf (Light)", "quant": "Q5_K_M", "format": "GGUF", "size": "2.15 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-dit-Q5_K_M.gguf"},
            {"label": "ACE-Music-V1-Flash-dit-BF16.gguf (Full BF16)", "quant": "BF16", "format": "GGUF", "size": "6.01 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-dit-BF16.gguf"},
        ]
    },
    "ace_music_lm": {
        "role_group": "encoder",
        "role_label": "ACE Music V1 Flash Planner LM (Looped Qwen3.5-2B)",
        "desc_en": "Required Looped Language Model for ACE Music V1 Flash song planning, ABC score, and token generation.",
        "variations": [
            {"label": "ACE-Music-V1-Flash-lm-Q8_0.gguf (Official Recommended)", "quant": "Q8_0", "format": "GGUF", "size": "2.09 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-lm-Q8_0.gguf"},
            {"label": "ACE-Music-V1-Flash-lm-Q6_K.gguf (Balanced)", "quant": "Q6_K", "format": "GGUF", "size": "1.64 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-lm-Q6_K.gguf"},
            {"label": "ACE-Music-V1-Flash-lm-Q5_K_M.gguf (Light)", "quant": "Q5_K_M", "format": "GGUF", "size": "1.42 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-lm-Q5_K_M.gguf"},
            {"label": "ACE-Music-V1-Flash-lm-BF16.gguf (Full BF16)", "quant": "BF16", "format": "GGUF", "size": "3.92 GB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-lm-BF16.gguf"},
        ]
    },
    "ace_music_decoder": {
        "role_group": "vae",
        "role_label": "ACE Music V1 Flash Audio Decoder (48 kHz Stereo)",
        "desc_en": "Required 48 kHz convolutional audio waveform decoder (ACE-Music-V1-Flash-decoder-F32.gguf) for acemusic.cpp.",
        "variations": [
            {"label": "ACE-Music-V1-Flash-decoder-F32.gguf (Official F32)", "quant": "F32", "format": "GGUF", "size": "724 MB", "repo_id": "Serveurperso/ACE-Music-V1-Flash-GGUF", "rpath": "ACE-Music-V1-Flash-decoder-F32.gguf"},
        ]
    },
    "ace_step_dit": {
        "role_group": "main",
        "role_label": "ACE-Step 1.5 DiT (Ana Müzik Sentezi)",
        "desc_en": "Required ACE-Step 1.5 Diffusion Transformer (acestep-v15-turbo) to synthesize music audio.",
        "variations": [
            {"label": "acestep-v15-turbo-Q8_0.gguf (Official Recommended)", "quant": "Q8_0", "format": "GGUF", "size": "2.35 GB", "repo_id": "Serveurperso/ACE-Step-1.5-GGUF", "rpath": "acestep-v15-turbo-Q8_0.gguf"},
            {"label": "acestep-v15-turbo-Q6_K.gguf (Balanced)", "quant": "Q6_K", "format": "GGUF", "size": "1.82 GB", "repo_id": "Serveurperso/ACE-Step-1.5-GGUF", "rpath": "acestep-v15-turbo-Q6_K.gguf"},
        ]
    },
    "ace_step_vae": {
        "role_group": "vae",
        "role_label": "ACE-Step 1.5 Audio VAE",
        "desc_en": "Required Audio VAE (vae-BF16.gguf) to decode ACE-Step 1.5 music latents into 48 kHz stereo audio.",
        "variations": [
            {"label": "vae-BF16.gguf (Official Serveurperso)", "quant": "BF16", "format": "GGUF", "size": "322 MB", "repo_id": "Serveurperso/ACE-Step-1.5-GGUF", "rpath": "vae-BF16.gguf"},
        ]
    },
    "ace_step_emb": {
        "role_group": "encoder",
        "role_label": "ACE-Step Text Embedding (Qwen3-0.6B)",
        "desc_en": "Required Qwen3-Embedding-0.6B text encoder used by ACE-Step 1.5 to understand your style prompt.",
        "variations": [
            {"label": "Qwen3-Embedding-0.6B-BF16.gguf (Official)", "quant": "BF16", "format": "GGUF", "size": "1.11 GB", "repo_id": "Serveurperso/ACE-Step-1.5-GGUF", "rpath": "Qwen3-Embedding-0.6B-BF16.gguf"},
            {"label": "Qwen3-Embedding-0.6B-Q8_0.gguf (Light)", "quant": "Q8_0", "format": "GGUF", "size": "640 MB", "repo_id": "Serveurperso/ACE-Step-1.5-GGUF", "rpath": "Qwen3-Embedding-0.6B-Q8_0.gguf"},
        ]
    },
    "yue2_vae": {
        "role_group": "vae",
        "role_label": "YuE 2 Audio VAE",
        "desc_en": "Required Audio VAE to reconstruct YuE 2 discrete tokens into playable audio.",
        "variations": [
            {"label": "YuE2-Vae-F32.gguf (Official)", "quant": "F32", "format": "GGUF", "size": "506 MB", "repo_id": "Serveurperso/YuE2-3B-GGUF", "rpath": "YuE2-Vae-F32.gguf"},
        ]
    },
    "ltx_vae": {
        "role_group": "vae",
        "role_label": "LTX-Video / LTX-2 Video VAE",
        "desc_en": "Required 3D Video VAE for split/GGUF LTX-Video models when VAE is not bundled in a single checkpoint.",
        "variations": []
    },
    "music_codec": {
        "role_group": "vae",
        "role_label": "Audio Codec / Vocoder",
        "desc_en": "Required neural audio codec / vocoder to synthesize discrete audio tokens into playable WAV waveforms. Use 'Scan HF Repo' to fetch the exact matching codec for this music architecture.",
        "variations": []
    },
    "music_lm": {
        "role_group": "encoder",
        "role_label": "Music Planner / Lyrics LM",
        "desc_en": "Companion language / planning model for song structure and lyrics alignment. Use 'Scan HF Repo' to fetch the matching file from Hugging Face.",
        "variations": []
    },
}

_UNCENSORED_KEYWORDS = (
    "uncensored", "abliterated", "heretic", "nsfw", "unleashed",
    "dealigned", "unfiltered", "erotica", "horny", "lewd", "xrated", "porn",
)


def is_uncensored_name(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in _UNCENSORED_KEYWORDS)


def detect_flux_klein_tier(blob: str, primary_dna: dict = None) -> str:
    """
    FLUX.2 / FLUX-3 Klein modelinin hangi alt boyutta olduğunu kesin tespit eder:
      - '9b'  : txt_in == 12288 (3 * 4096) -> Qwen3-8B (4096d) ZORUNLU!
      - '4b'  : txt_in == 7680  (3 * 2560) -> Qwen3-4B (2560d) ZORUNLU!
      - 'dev' : txt_in == 15360 (3 * 5120) -> Mistral-Small-24B (5120d) ZORUNLU!
    Önce ikili GGUF/SafeTensors başlığına (txt_in_dim), yoksa klasör/dosya adına bakar.
    """
    txt_in = int((primary_dna or {}).get("txt_in_dim") or 0)
    if txt_in == 12288:
        return "9b"
    if txt_in == 7680:
        return "4b"
    if txt_in == 15360:
        return "dev"
    low = (blob or "").lower()
    if re.search(r"(?:^|[-_.\s])9b(?:[-_.\s]|$)|klein[-_.]?9", low):
        return "9b"
    if re.search(r"(?:^|[-_.\s])4b(?:[-_.\s]|$)|klein[-_.]?4", low):
        return "4b"
    if "flux2-dev" in low or "flux.2-dev" in low or "flux_2_dev" in low:
        return "dev"
    return "4b"


def _sort_variations_for_model(variations: list, prefer_uncensored: bool) -> list:
    items = [dict(v) for v in (variations or [])]
    if prefer_uncensored and any(v.get("uncensored") for v in items):
        items.sort(key=lambda v: (not bool(v.get("uncensored")),))
    return items


def get_recommended_companions_for_repo(
    repo_id: str,
    category: str,
    existing_files: list = None,
    readme_text: str = "",
    base_model: str = "",
) -> dict:
    """
    Bir Hugging Face deposu için mimari ailesini, base_model ipucunu, sansürsüzlük (uncensored/abliterated)
    durumunu ve README.md içindeki gerçek bileşen bağlantılarını tarayıp uyumlu Encoder, VAE ve LoRA önerilerini döndürür.
    Hiç bilinmeyen yepyeni modellerde bile README linklerinden otomatik öneri üretir!
    """
    cat = (category or "").lower()
    if cat not in ("photo", "music", "video"):
        return {"family_id": "", "family_name": "", "is_uncensored": False, "groups": []}

    fnames = [str(f.get("display_name") or f.get("rpath") or "") for f in (existing_files or []) if isinstance(f, dict)]
    blob = f"{repo_id} {base_model} {' '.join(fnames)}".lower()
    # Tek dosya Cortiq CMF ise harici bileşen gerekmez
    if fnames and all(fn.lower().endswith(".cmf") for fn in fnames):
        return {"family_id": "cortiq_cmf", "family_name": "Cortiq CMF", "is_uncensored": False, "groups": []}
    # Saf LoRA / VAE reposunda tekrar aynı bileşenleri önerme
    repo_low = (repo_id or "").lower()
    if any(k in repo_low for k in ("-lora", "_lora", "/lora", "vae-only", "text_encoders", "text-encoder")):
        return {"family_id": "", "family_name": "", "is_uncensored": is_uncensored_name(blob), "groups": []}

    family_name, _eng, family_id = detect_media_family(f"{repo_id} {base_model}".strip(), fnames, cat)
    prefer_unc = is_uncensored_name(blob)

    comp_keys = []
    if family_id == "flux3_klein":
        tier = detect_flux_klein_tier(blob)
        comp_keys = ["qwen3_8b_enc", "flux3_klein_vae"] if tier == "9b" else ["qwen3_vl_4b_enc", "flux3_klein_vae"]
    elif family_id == "flux":
        comp_keys = ["t5_xxl", "clip_l", "flux_vae", "flux_turbo_lora"]
    elif family_id == "chroma":
        comp_keys = ["t5_xxl", "flux_vae"]
    elif family_id == "qwen_image":
        is_q21 = ("2.1" in blob or "2_1" in blob)
        if is_q21:
            comp_keys = ["qwen3_vl_8b_enc", "qwen_image_21_vae", "qwen_image_lightning_lora"]
        else:
            comp_keys = ["qwen_vl_enc", "qwen_image_vae", "qwen_image_lightning_lora"]
    elif family_id == "z_image":
        comp_keys = ["qwen3_4b_enc", "flux_vae"]
    elif family_id == "sd35":
        comp_keys = ["t5_xxl", "clip_l", "clip_g"]
    elif family_id == "sdxl":
        comp_keys = ["sdxl_vae"]
    elif family_id in ("wan21", "wan22"):
        comp_keys = ["umt5_xxl", "wan_vae", "clip_vision_h"]
    elif family_id == "hunyuan_video":
        comp_keys = ["hunyuan_llm_enc", "clip_l", "hunyuan_vae"]
    elif family_id == "ltx":
        comp_keys = ["t5_xxl"]
    elif family_id == "ace_music":
        comp_keys = ["ace_music_lm", "ace_music_decoder"]
    elif family_id == "ace_step":
        comp_keys = ["ace_step_emb", "ace_step_vae"]
    elif family_id == "yue2":
        comp_keys = ["yue2_vae"]

    groups = []
    for k in comp_keys:
        spec = COMPANION_VARIATIONS.get(k)
        if not spec or not spec.get("variations"):
            continue
        sorted_vars = _sort_variations_for_model(spec["variations"], prefer_uncensored=prefer_unc)
        groups.append({
            "key": k,
            "role_group": spec.get("role_group", "encoder"),
            "role_label": spec["role_label"],
            "desc_en": spec["desc_en"],
            "optional": bool(spec.get("optional", False)),
            "has_uncensored": any(v.get("uncensored") for v in sorted_vars),
            "variations": sorted_vars,
        })

    # README.md içindeki doğrudan HF VAE / Encoder / LoRA linklerini dinamik olarak birleştir
    # (Özellikle bilinmeyen / yeni çıkan modeller için sıfır sabit kodlu otomatik keşif!)
    readme_groups = extract_companions_from_readme(readme_text, repo_id, cat)
    if readme_groups:
        existing_role_groups = {g["role_group"] for g in groups}
        for rg in readme_groups:
            if not groups or rg["role_group"] not in existing_role_groups:
                groups.append(rg)
            else:
                # Mevcut grubun sonuna README'den keşfedilen benzersiz dosyaları ekle
                for g in groups:
                    if g["role_group"] == rg["role_group"]:
                        seen_rp = {(v.get("repo_id", "").lower(), v.get("rpath", "").lower()) for v in g["variations"]}
                        for rv in rg["variations"]:
                            sig = (rv.get("repo_id", "").lower(), rv.get("rpath", "").lower())
                            if sig not in seen_rp:
                                g["variations"].append(rv)
                                seen_rp.add(sig)
                        break

    return {
        "family_id": family_id,
        "family_name": family_name,
        "is_uncensored": prefer_unc,
        "groups": groups,
    }


def classify_cortiq_cmf_category(filepath: str) -> str:
    """Cortiq klasöründeki bir .cmf dosyasını adına göre otomatik kategoriye (llm/photo/music/video) yönlendirir."""
    low = str(filepath).lower()
    if any(k in low for k in ("wan2", "wan-", "ltx", "hunyuanvideo", "animate", "video", "t2v", "i2v", "cogvideo")):
        return "video"
    if any(k in low for k in ("flux", "sdxl", "sd3", "qwen-image", "qwen_image", "z-image", "z_image", "chroma", "imagine", "image", "photo")):
        return "photo"
    if any(k in low for k in ("ace-music", "acemusic", "v1-flash", "ace-step", "acestep", "yue", "heartmula", "levo", "music", "audio", "tts", "whisper", "kokoro")):
        return "music"
    return "llm"


def classify_media_file(filepath: str, size_bytes: int, category: str) -> dict:
    """Bir model klasöründeki tekil dosyanın rolünü, formatını, quant'ını ve İngilizce açıklamasını belirler."""
    p = Path(filepath)
    fname = p.name
    low = fname.lower()
    rel_parent = p.parent.name.lower()
    ext = p.suffix.lower()
    fmt = FORMAT_MAP.get(ext, ext.lstrip(".").upper() or "FILE")
    quant = infer_quant_from_name(fname) or infer_quant_from_name(rel_parent)

    role_key = "main"
    role_label = "Main Weights"
    desc_en = "Primary model weights file."
    is_primary = False

    is_pup = bool(re.search(r"(^|[-_.\s])pup([-_.\s.]|$)|prompt[-_]?upsampl", low))
    is_named_image_dit = (not is_pup) and any(m in low for m in ("qwen-image", "qwen_image", "z-image", "z_image", "flux", "sdxl", "sd3", "chroma", "wan2", "wan-2", "wan_2", "ltx", "hunyuan", "cogvideo"))

    if ext == ".cmf":
        role_key = "cmf_all"
        role_label = "All-in-One CMF"
        desc_en = "Self-contained Cortiq CMF bundle (weights, encoder, VAE, and tokenizer in a single mmap-ready file)."
        is_primary = True
    elif is_pup and ext not in (".json", ".txt", ".model", ".tiktoken"):
        role_key = "prompt_upsampler"
        role_label = "Prompt Upsampler (LLM)"
        desc_en = "Optional LLM helper for expanding prompts (not a diffusion model or sd.cpp text encoder)."
        is_primary = False
    elif ext in (".json", ".txt", ".model", ".tiktoken"):
        role_key = "config"
        role_label = "Config / Tokenizer"
        desc_en = "Architecture configuration or tokenizer vocabulary metadata."
    elif any(k in low for k in ("lora", "lycoris", "dora", "adapter")) or rel_parent in ("lora", "loras", "adapters"):
        role_key = "lora"
        role_label = "LoRA / Adapter"
        desc_en = "Low-Rank Adaptation weights that inject custom styles, subjects, or motion dynamics without replacing base weights."
    elif any(k in low for k in ("controlnet", "ip-adapter", "ip_adapter", "redux", "depth", "canny")) or rel_parent == "controlnet":
        role_key = "controlnet"
        role_label = "ControlNet / Guide"
        desc_en = "Structural conditioning module (pose, depth, edge, or reference control) for guided generation."
    elif any(k in low for k in ("upscale", "esrgan", "realesrgan", "refiner")) or rel_parent in ("upscale", "upscaler"):
        role_key = "upscaler"
        role_label = "Upscaler / Refiner"
        desc_en = "Super-resolution or latent refinement weights to enhance final visual sharpness."
    elif "clip_vision" in low or "clip-vision" in low or "siglip" in low or rel_parent == "clip_vision":
        role_key = "clip_vision"
        role_label = "CLIP Vision"
        desc_en = "Visual feature encoder required for Image-to-Video (I2V) or reference-image conditioning."
    elif any(k in low for k in ("umt5", "t5xxl", "t5-xxl", "t5_xxl", "t5-v1", "flan-t5", "pile-t5")) or ("t5" in low and "enc" in low) or rel_parent in ("t5", "umt5"):
        role_key = "t5"
        role_label = "Text Encoder (T5 / UMT5)"
        desc_en = "T5 / UMT5 text encoder that converts long natural-language prompts into rich conditioning embeddings."
    elif "clip_g" in low or "clip-g" in low or "open_clip" in low or rel_parent == "clip_g":
        role_key = "clip_g"
        role_label = "Text Encoder (CLIP-G)"
        desc_en = "OpenCLIP ViT-bigG text encoder providing secondary style and composition embeddings."
    elif "clip_l" in low or "clip-l" in low or "clip-vit" in low or low.startswith("clip") or rel_parent in ("clip", "clip_l"):
        role_key = "clip_l"
        role_label = "Text Encoder (CLIP)"
        desc_en = "CLIP text encoder that maps prompt keywords into pooled semantic conditioning vectors."
    elif "vae" in low or re.match(r"^ae([._-]|$)", low) or "dcae" in low or rel_parent in ("vae", "ae", "audio_vae"):
        role_key = "vae"
        role_label = "VAE (Autoencoder)"
        if category == "video":
            desc_en = "3D causal Video VAE that decodes spatio-temporal latent tensors into playable video frames."
        elif category == "music":
            desc_en = "Audio Autoencoder (DCAE / VAE) that transforms latent spectrograms into audio waveforms."
        else:
            desc_en = "Variational Autoencoder (VAE) that decodes diffusion latents into final RGB pixels."
    elif (category in ("photo", "video") and (not is_named_image_dit) and (
        any(k in low for k in ("llava", "llama3", "llama-3", "qwen2.5", "qwen_2.5", "qwen2vl", "qwen3", "qwen_3", "qwen3vl", "gemma-3", "gemma_3", "gemma3", "gemma-2", "gemma_2", "text_encoder", "text-encoder"))
        or rel_parent.startswith("text_encoder")
    )):
        role_key = "vlm_encoder"
        role_label = "LLM / VLM Text Encoder"
        desc_en = "LLM / VLM text encoder responsible for parsing complex prompts, spatial layout, and rendered text."
    elif category == "music" and (any(k in low for k in ("codec", "vocoder", "decoder", "xcodec", "encodec", "mimi", "dac", "bigvgan", "hifigan", "mp3-codec", "neural-codec")) or rel_parent in ("codec", "vocoder", "decoder", "neural_codec")):
        role_key = "audio_codec"
        role_label = "Audio Decoder / Codec"
        desc_en = "Neural audio decoder / codec / vocoder that reconstructs acoustic latents or tokens into high-fidelity 48 kHz stereo audio."
    elif category == "music" and any(k in low for k in ("embedding", "qwen3-emb", "condition_encoder", "mert", "sheetsage", "tokenizer")):
        role_key = "text_embedding"
        role_label = "Text / Audio Encoder"
        desc_en = "Companion text or audio feature encoder required for prompt / melody conditioning."
    elif category == "music" and any(k in low for k in ("lm", "planner", "plan", "stage1", "stage-1", "lyrics", "cantor", "understand")):
        role_key = "music_lm"
        role_label = "Music Planner / LM"
        desc_en = "Language / planning model that generates song structure, lyric timing, and semantic music tokens."
        is_primary = True
    else:
        is_primary = True
        if category == "photo":
            role_key = "main_dit"
            role_label = "Main Model (DiT / UNet)"
            desc_en = "Core image diffusion weights (DiT / UNet) responsible for denoising latents into the target image."
        elif category == "video":
            role_key = "main_dit"
            role_label = "Main Video DiT"
            desc_en = "Core spatio-temporal video diffusion transformer weights responsible for motion and scene synthesis."
        elif category == "music":
            role_key = "main_music"
            role_label = "Main Synthesizer"
            desc_en = "Primary music / audio synthesis weights responsible for generating melodies, instruments, or vocals."
        else:
            role_key = "main"
            role_label = "Main Model"
            desc_en = "Primary model weights file."

    # Dosya bütünlüğü denetimi (0 bayt, kırık symlink, kesilmiş SafeTensors, HTML hata sayfası)
    if size_bytes <= 0:
        ok_int = False
        c_code = "broken_symlink" if (os.path.islink(filepath) and not os.path.exists(filepath)) else "empty_zero"
        c_reason = (
            "Kırık sembolik bağlantı (hedef dosya taşınmış veya silinmiş)"
            if c_code == "broken_symlink"
            else "Dosya 0 bayt (taşınırken veya indirilirken bozulmuş)"
        )
    elif os.path.lexists(filepath):
        ok_int, c_code, c_reason = quick_check_model_file_integrity(filepath)
    else:
        ok_int, c_code, c_reason = True, "ok", ""

    # İkili Başlık (Binary Header DNA) ile kesin rol doğrulaması (GGUF / SafeTensors)
    header_dna = inspect_media_header(filepath) if (ok_int and ext in (".gguf", ".safetensors")) else {"ok": False}
    if header_dna.get("ok") and category in ("photo", "video"):
        dk = header_dna.get("kind", "unknown")
        da = header_dna.get("arch", "")
        if dk == "mmproj":
            role_key = "mmproj"
            role_label = "Vision Projector (mmproj)"
            desc_en = "Multimodal vision projector (--llm_vision) verified from GGUF header."
            is_primary = False
        elif dk == "lora":
            role_key = "lora"
            role_label = "LoRA / Adapter"
            is_primary = False
        elif dk == "controlnet":
            role_key = "controlnet"
            role_label = "ControlNet / Guide"
            is_primary = False
        elif dk == "upscaler":
            role_key = "upscaler"
            role_label = "Upscaler / Refiner"
            is_primary = False
        elif dk == "clip_vision":
            role_key = "clip_vision"
            role_label = "CLIP Vision"
            is_primary = False
        elif dk == "clip_g":
            role_key = "clip_g"
            role_label = "Text Encoder (CLIP-G 1280d)"
            is_primary = False
        elif dk == "clip_l":
            role_key = "clip_l"
            role_label = "Text Encoder (CLIP-L 768d)"
            is_primary = False
        elif dk == "t5":
            role_key = "t5"
            role_label = "Text Encoder (UMT5-XXL)" if da == "umt5" else "Text Encoder (T5-XXL)"
            is_primary = False
        elif dk == "vae":
            role_key = "vae"
            ch = header_dna.get("vae_channels") or 0
            if header_dna.get("is_3d_vae"):
                role_label = f"VAE (3D {ch}ch)" if ch else "VAE (3D Causal)"
            elif ch:
                role_label = f"VAE ({ch}-ch)"
            else:
                role_label = "VAE (Autoencoder)"
            is_primary = False
        elif dk == "llm":
            if is_pup:
                role_key = "prompt_upsampler"
                role_label = "Prompt Upsampler (LLM)"
                desc_en = "Optional LLM helper for expanding prompts (verified LLM weights via GGUF header)."
                is_primary = False
            else:
                role_key = "vlm_encoder"
                ed = header_dna.get("embed_dim") or 0
                role_label = f"LLM / VLM Encoder ({da.upper()} {ed}d)" if (da and ed) else "LLM / VLM Text Encoder"
                desc_en = f"Verified LLM/VLM text encoder via binary header ({header_dna.get('summary') or da})."
                is_primary = False
        elif dk == "diffusion":
            is_primary = True
            role_key = "main_dit"
            role_label = "Main Video DiT" if category == "video" else (f"Main Model ({da})" if da and da != "diffusion" else "Main Model (DiT / UNet)")
            desc_en = f"Verified diffusion weights via binary header ({header_dna.get('summary') or da})."

    return {
        "filename": fname,
        "path": str(p),
        "format": fmt,
        "quant": quant or fmt,
        "size_bytes": size_bytes,
        "size_str": format_size_bytes(size_bytes),
        "role_key": role_key,
        "role_label": role_label,
        "desc_en": desc_en,
        "is_primary": is_primary,
        "header_dna": header_dna if header_dna.get("ok") else {},
        "corrupt": not ok_int,
        "corrupt_code": "" if ok_int else c_code,
        "corrupt_reason": "" if ok_int else c_reason,
    }


def detect_media_family(folder_name: str, filenames: list, category: str) -> tuple:
    """Dizin adı ve dosya adlarından (family_name, engine_hint, family_id) üçlüsünü çıkarır."""
    blob = (folder_name + " " + " ".join(filenames)).lower()
    if any(f.lower().endswith(".cmf") for f in filenames):
        return "Cortiq CMF", "Cortiq Runtime", "cortiq_cmf"

    if category == "photo":
        if any(k in blob for k in ("z-image", "z_image", "zimage")):
            return "Z-Image", "sd.cpp", "z_image"
        if any(k in blob for k in ("qwen-image", "qwen_image", "qwenimage")):
            return "Qwen-Image", "sd.cpp", "qwen_image"
        if any(k in blob for k in ("flux-3", "flux3", "flux_3", "flux-2", "flux2", "flux_2", "klein")):
            return "FLUX-3 Klein", "sd.cpp", "flux3_klein"
        if "chroma" in blob:
            return "Chroma", "sd.cpp", "chroma"
        if "flux" in blob:
            return "Flux Diffusion", "sd.cpp", "flux"
        if "sd3.5" in blob or "sd-3.5" in blob or "sd3_5" in blob or "stable-diffusion-3" in blob:
            return "SD 3.5", "sd.cpp", "sd35"
        if "sdxl" in blob or "pony" in blob or "illustrious" in blob:
            return "SDXL", "sd.cpp", "sdxl"
        if "sd1.5" in blob or "sd-1.5" in blob or "v1-5" in blob:
            return "SD 1.5", "sd.cpp", "sd15"
        return "Image Diffusion", "sd.cpp", "generic_photo"

    if category == "video":
        if "wan2.2" in blob or "wan-2.2" in blob or "wan_2.2" in blob:
            return "Wan 2.2", "sd.cpp Video", "wan22"
        if "wan2.1" in blob or "wan-2.1" in blob or "wan_2.1" in blob or "wan2" in blob:
            return "Wan 2.1", "sd.cpp Video", "wan21"
        if "ltx" in blob:
            return "LTX-Video / LTX-2", "ltx.cpp / sd.cpp", "ltx"
        if "hunyuan" in blob:
            return "HunyuanVideo", "sd.cpp Video", "hunyuan_video"
        if "cogvideo" in blob:
            return "CogVideoX", "sd.cpp Video", "cogvideo"
        return "Video Diffusion", "sd.cpp Video", "generic_video"

    if category == "music":
        if any(k in blob for k in ("ace-music", "acemusic", "ace_music", "v1-flash", "v1_flash")):
            return "ACE Music V1 Flash", "acemusic.cpp", "ace_music"
        if "ace-step" in blob or "acestep" in blob or "ace_step" in blob:
            return "ACE-Step 1.5", "acestep.cpp", "ace_step"
        if "yue" in blob:
            return "YuE 2", "yue2.cpp", "yue2"
        if "heartmula" in blob or "mula" in blob:
            return "HeartMuLa", "audio.cpp", "heartmula"
        if "levo" in blob or "songgeneration" in blob:
            return "LeVo 2", "LeVo2.cpp", "levo2"
        if "minimax" in blob:
            return "MiniMax Music 3", "minimaxmusic.cpp", "minimax_music"
        if "kokoro" in blob or "tts" in blob or "whisper" in blob:
            return "Audio / TTS", "audio.cpp", "audio_tts"
        return "Music / Audio", "Native Audio", "generic_music"

    return "Model", "Native", "generic"



def validate_companion_compatibility(family_id: str, category: str, file_info: dict, folder_name: str = "", primary_dna: dict = None) -> tuple:
    """
    Herhangi bir görsel, video veya müzik model klasöründeki ek bileşenin (VAE, Text Encoder,
    CLIP, Audio Codec, Beste LLM vb.) o model mimarisiyle uyumlu olup olmadığını denetler.
    Dönüş: (is_compatible: bool, reason_msg: str)
    """
    rk = file_info.get("role_key", "")
    fn = str(file_info.get("filename") or "").lower()
    fld = (folder_name or "").lower()

    # Ana model, CMF, config, upscaler, controlnet her zaman uyumlu kabul edilir
    if file_info.get("is_primary") or rk in ("cmf_all", "main_dit", "main_music", "main", "config", "upscaler", "controlnet", "lora", "prompt_upsampler"):
        return True, ""

    # EVRENSEL MATEMATİKSEL TENSÖR DNA DENETİMİ (bilinmeyen / gelecek yeni modeller dahil!)
    dna = file_info.get("header_dna") or {}
    if primary_dna and primary_dna.get("ok") and dna.get("ok"):
        ok_math, math_reason = check_tensor_math_compatibility(
            primary_dna,
            dna,
            rk,
            comp_name=str(file_info.get("filename") or ""),
            model_name=folder_name,
        )
        if not ok_math:
            return False, math_reason

    if family_id in ("cortiq_cmf", "generic", "generic_photo", "generic_video", "generic_music", "audio_tts"):
        return True, ""

    def _msg(tr_s: str, en_s: str) -> str:
        try:
            from core.i18n import i18n
            return i18n.pick(tr_s, en_s)
        except Exception:
            return tr_s

    dna = file_info.get("header_dna") or {}
    dna_arch = str(dna.get("arch") or "").lower()
    dna_dim = int(dna.get("embed_dim") or 0)
    dna_vch = int(dna.get("vae_channels") or 0)
    dna_3d = bool(dna.get("is_3d_vae", False))
    dna_vl = bool(dna.get("is_vl", False))

    if rk == "mmproj":
        return True, ""

    # ---- GÖRSEL (PHOTO) AİLELERİ (Önce İkili Başlık DNA, yoksa dosya adı) ----
    if family_id == "z_image":
        if rk == "vae":
            if dna_3d or (dna_vch and dna_vch != 16):
                return False, _msg(
                    f"Z-Image bu VAE ile uyumsuz ({'3D ' if dna_3d else ''}{dna_vch}ch) — 16-kanal 2D FLUX VAE (ae.safetensors) gerektirir.",
                    f"Incompatible VAE ({'3D ' if dna_3d else ''}{dna_vch}ch) — Z-Image requires 16-channel 2D FLUX VAE."
                )
            if not dna_vch and any(bad in fn for bad in ("qwen", "sdxl", "sd3", "sd15", "wan", "hunyuan", "ltx", "klein", "flux2", "flux3", "32ch")):
                return False, _msg(
                    "Z-Image bu VAE ile uyumsuz — FLUX 16-kanal VAE (ae.safetensors) gerektirir.",
                    "Incompatible with Z-Image — requires FLUX 16-channel VAE (ae.safetensors)."
                )
        elif rk in ("vlm_encoder", "t5", "clip_l", "clip_g"):
            if rk != "vlm_encoder":
                return False, _msg(
                    "Z-Image bu metin kodlayıcıyla uyumsuz — Qwen3-4B (2560d) gerektirir.",
                    "Incompatible with Z-Image — requires Qwen3-4B (2560d) text encoder."
                )
            if dna_arch and dna_dim:
                ok_q3_4b = ("qwen3" in dna_arch) and (dna_dim == 2560) and (not dna_vl) and ("vl" not in fn)
                if not ok_q3_4b:
                    return False, _msg(
                        f"Z-Image bu kodlayıcıyla uyumsuz ({dna_arch.upper()} {dna_dim}d) — VL olmayan Qwen3-4B (2560d) gerektirir.",
                        f"Incompatible encoder ({dna_arch.upper()} {dna_dim}d) — Z-Image requires non-VL Qwen3-4B (2560d)."
                    )
            else:
                is_qwen3_4b = any(k in fn for k in ("qwen3", "qwen_3", "qwen-3")) and "4b" in fn and "vl" not in fn
                if not is_qwen3_4b:
                    return False, _msg(
                        "Z-Image bu metin kodlayıcıyla uyumsuz — Qwen3-4B (VL olmayan 4B) gerektirir.",
                        "Incompatible with Z-Image — requires Qwen3-4B (non-VL 4B) text encoder."
                    )

    elif family_id == "flux3_klein":
        if rk == "vae":
            if dna_3d or (dna_vch and dna_vch != 32):
                return False, _msg(
                    f"FLUX-3 Klein bu VAE ile uyumsuz ({dna_vch}-kanal) — 32-kanal Klein VAE gerektirir.",
                    f"Incompatible VAE ({dna_vch}-ch) — FLUX-3 Klein requires 32-channel Klein VAE."
                )
            if not dna_vch and (any(bad in fn for bad in ("qwen", "sdxl", "sd3", "sd15", "wan", "hunyuan", "ltx")) or fn in ("ae.safetensors", "ae.gguf")):
                return False, _msg(
                    "FLUX-3 Klein bu VAE ile uyumsuz — 32-kanal Klein VAE (flux2-vae / flux3_klein_vae) gerektirir.",
                    "Incompatible with FLUX-3 Klein — requires 32-channel Klein VAE (flux2-vae / flux3_klein_vae)."
                )
        elif rk in ("t5", "vlm_encoder", "clip_g"):
            tier = detect_flux_klein_tier(fld, primary_dna)
            req_dim = 4096 if tier == "9b" else (5120 if tier == "dev" else 2560)
            req_label = "Qwen3-8B (4096d)" if tier == "9b" else ("Mistral-Small-24B (5120d)" if tier == "dev" else "Qwen3-4B (2560d)")
            if rk != "vlm_encoder":
                return False, _msg(
                    f"FLUX.2/3 Klein {tier.upper()} bu kodlayıcıyla uyumsuz — {req_label} gerektirir.",
                    f"Incompatible with FLUX.2/3 Klein {tier.upper()} — requires {req_label}."
                )
            if dna_arch and dna_dim:
                if tier == "dev":
                    if dna_dim != 5120:
                        return False, _msg(
                            f"FLUX.2 Dev bu kodlayıcıyla uyumsuz ({dna_arch.upper()} {dna_dim}d) — Mistral-Small-24B (5120d) gerektirir.",
                            f"Incompatible encoder ({dna_arch.upper()} {dna_dim}d) — FLUX.2 Dev requires Mistral-Small-24B (5120d)."
                        )
                elif not ("qwen3" in dna_arch and dna_dim == req_dim):
                    return False, _msg(
                        f"FLUX.2/3 Klein {tier.upper()} bu kodlayıcıyla uyumsuz ({dna_arch.upper()} {dna_dim}d) — {req_label} gerektirir (aksi halde ggml_can_mul_mat hatası verir).",
                        f"Incompatible encoder ({dna_arch.upper()} {dna_dim}d) — FLUX.2/3 Klein {tier.upper()} requires {req_label} (otherwise crashes with ggml_can_mul_mat)."
                    )
            else:
                if any(bad in fn for bad in ("t5", "umt5", "qwen2.5", "qwen_2.5", "7b", "14b", "llava", "llama", "gemma")):
                    return False, _msg(
                        f"FLUX.2/3 Klein {tier.upper()} bu kodlayıcıyla uyumsuz — {req_label} gerektirir.",
                        f"Incompatible with FLUX.2/3 Klein {tier.upper()} — requires {req_label}."
                    )
                if tier == "9b" and ("4b" in fn and "8b" not in fn):
                    return False, _msg(
                        "FLUX.2 Klein 9B modeli Qwen3-4B ile çalışmaz — Qwen3-8B (4096d) gerektirir.",
                        "FLUX.2 Klein 9B cannot use Qwen3-4B — requires Qwen3-8B (4096d)."
                    )
                if tier == "4b" and ("8b" in fn and "4b" not in fn):
                    return False, _msg(
                        "FLUX.2 Klein 4B modeli Qwen3-8B ile çalışmaz — Qwen3-4B (2560d) gerektirir.",
                        "FLUX.2 Klein 4B cannot use Qwen3-8B — requires Qwen3-4B (2560d)."
                    )

    elif family_id in ("flux", "chroma"):
        if rk == "vae":
            if dna_3d or (dna_vch and dna_vch != 16):
                return False, _msg(
                    f"FLUX.1 / Chroma bu VAE ile uyumsuz ({dna_vch}-kanal) — 16-kanal ae.safetensors gerektirir.",
                    f"Incompatible VAE ({dna_vch}-ch) — FLUX.1 / Chroma requires 16-channel ae.safetensors."
                )
            if not dna_vch and any(bad in fn for bad in ("qwen", "sdxl", "sd3", "sd15", "wan", "hunyuan", "ltx", "klein", "flux2", "flux3")):
                return False, _msg(
                    "FLUX.1 / Chroma bu VAE ile uyumsuz — ae.safetensors (16-kanal FLUX VAE) gerektirir.",
                    "Incompatible with FLUX.1 / Chroma — requires ae.safetensors (16-channel FLUX VAE)."
                )
        elif rk in ("vlm_encoder", "t5", "clip_g"):
            if rk in ("vlm_encoder", "clip_g") or dna_arch == "umt5" or (not dna_arch and "umt5" in fn):
                return False, _msg(
                    "FLUX.1 / Chroma bu kodlayıcıyla uyumsuz — T5-XXL + CLIP-L gerektirir.",
                    "Incompatible with FLUX.1 / Chroma — requires T5-XXL + CLIP-L."
                )

    elif family_id == "qwen_image":
        is_v21 = ("2.1" in fld or "2_1" in fld or "2.1" in fn or int((primary_dna or {}).get("img_in_dim") or 0) == 256)
        if rk == "vae":
            if dna.get("ok") and not dna_3d:
                return False, _msg(
                    f"Qwen-Image 2D VAE ({dna_vch}ch) ile uyumsuz — 3D Qwen-Image VAE gerektirir.",
                    f"Qwen-Image is incompatible with 2D VAE ({dna_vch}ch) — requires 3D Qwen-Image VAE."
                )
            if is_v21:
                if (dna_vch and dna_vch != 64) or (not dna_vch and "2.1" not in fn and "2_1" not in fn):
                    return False, _msg(
                        f"Qwen-Image 2.1 bu VAE ile uyumsuz ({dna_vch or 16}-kanal) — 64-kanallı qwen_image_2.1_vae_bf16.safetensors gerektirir (eski qwen_image_vae.safetensors v1.0 içindir).",
                        f"Incompatible VAE ({dna_vch or 16}-ch) for Qwen-Image 2.1 — requires 64-channel qwen_image_2.1_vae_bf16.safetensors (qwen_image_vae.safetensors is for v1.0)."
                    )
            else:
                if (dna_vch and dna_vch != 16) or ("2.1" in fn or "2_1" in fn):
                    return False, _msg(
                        f"Qwen-Image 1.0 / Edit bu VAE ile uyumsuz ({dna_vch or 64}-kanal) — 16-kanallı qwen_image_vae.safetensors gerektirir.",
                        f"Incompatible VAE ({dna_vch or 64}-ch) for Qwen-Image 1.0 / Edit — requires 16-channel qwen_image_vae.safetensors."
                    )
            if not dna.get("ok") and "qwen" not in fn:
                return False, _msg(
                    "Qwen-Image bu VAE ile uyumsuz — qwen_image_vae / qwen_image_2.1_vae gerektirir.",
                    "Incompatible with Qwen-Image — requires qwen_image_vae / qwen_image_2.1_vae."
                )
        elif rk in ("t5", "vlm_encoder", "clip_l", "clip_g"):
            if rk in ("t5", "clip_l", "clip_g"):
                return False, _msg(
                    "Qwen-Image bu kodlayıcıyla uyumsuz — Qwen3-VL-8B (v2.1) veya Qwen2.5-VL-7B (v1.0) gerektirir.",
                    "Incompatible with Qwen-Image — requires Qwen3-VL-8B (v2.1) or Qwen2.5-VL-7B (v1.0)."
                )
            if dna_arch and dna_dim:
                if "qwen" not in dna_arch or dna_dim < 3072:
                    return False, _msg(
                        f"Qwen-Image bu kodlayıcıyla uyumsuz ({dna_arch.upper()} {dna_dim}d) — Qwen3-VL-8B (4096d) veya Qwen2.5-VL-7B (3584d) gerektirir.",
                        f"Incompatible encoder ({dna_arch.upper()} {dna_dim}d) — requires Qwen3-VL-8B (4096d) or Qwen2.5-VL-7B (3584d)."
                    )
                if is_v21 and ("qwen2" in dna_arch and "qwen3" not in dna_arch):
                    return False, _msg(
                        "Qwen-Image 2.1 için Qwen2.5-VL eski kalır — Qwen3-VL-8B (4096d) gerektirir.",
                        "Qwen-Image 2.1 requires Qwen3-VL-8B (4096d) instead of Qwen2.5-VL."
                    )
            else:
                if any(bad in fn for bad in ("t5", "umt5", "llava", "llama", "gemma", "4b")):
                    return False, _msg(
                        "Qwen-Image bu kodlayıcıyla uyumsuz — Qwen3-VL-8B (v2.1) veya Qwen2.5-VL-7B (v1.0) gerektirir.",
                        "Incompatible with Qwen-Image — requires Qwen3-VL-8B (v2.1) or Qwen2.5-VL-7B (v1.0)."
                    )
                if is_v21 and ("qwen2.5" in fn or "qwen_2.5" in fn or "qwen2vl" in fn):
                    return False, _msg(
                        "Qwen-Image 2.1 için Qwen2.5-VL-7B eski kalır — Qwen3-VL-8B gerektirir.",
                        "Qwen-Image 2.1 requires Qwen3-VL-8B instead of Qwen2.5-VL-7B."
                    )

    elif family_id == "sd35":
        if rk == "vae" and any(bad in fn for bad in ("qwen", "wan", "hunyuan", "ltx", "klein", "flux2", "flux3")):
            return False, _msg("SD 3.5 bu VAE ile uyumsuz.", "Incompatible VAE for SD 3.5.")
        if rk in ("vlm_encoder", "t5") and (rk == "vlm_encoder" or "umt5" in fn):
            return False, _msg("SD 3.5 için T5-XXL + CLIP-L + CLIP-G gerekir.", "SD 3.5 requires T5-XXL + CLIP-L + CLIP-G.")

    elif family_id in ("sdxl", "sd15"):
        if rk == "vae" and any(bad in fn for bad in ("ae.", "flux", "qwen", "wan", "hunyuan", "ltx", "klein")):
            return False, _msg("SDXL / SD 1.5 bu VAE ile uyumsuz (sdxl_vae veya dahili VAE kullanın).", "Incompatible VAE for SDXL / SD 1.5.")
        if rk in ("t5", "vlm_encoder"):
            return False, _msg("SDXL / SD 1.5 harici T5 veya LLM metin kodlayıcı kullanmaz.", "SDXL / SD 1.5 does not use external T5 or LLM text encoders.")

    # ---- VIDEO AİLELERİ ----
    elif family_id in ("wan21", "wan22"):
        if rk == "vae" and "wan" not in fn:
            return False, _msg("Wan 2.1/2.2 bu VAE ile uyumsuz — wan_2.1_vae / wan2.2_vae gerektirir.", "Incompatible with Wan 2.1/2.2 — requires Wan Video VAE.")
        if rk in ("t5", "vlm_encoder", "clip_l", "clip_g") and "umt5" not in fn:
            return False, _msg("Wan 2.1/2.2 bu kodlayıcıyla uyumsuz — UMT5-XXL gerektirir.", "Incompatible with Wan 2.1/2.2 — requires UMT5-XXL.")

    elif family_id == "hunyuan_video":
        if rk == "vae" and "hunyuan" not in fn:
            return False, _msg("HunyuanVideo bu VAE ile uyumsuz — hunyuan_video_vae gerektirir.", "Incompatible with HunyuanVideo — requires HunyuanVideo VAE.")
        if rk in ("t5", "vlm_encoder") and not any(ok in fn for ok in ("llava", "llama")):
            return False, _msg("HunyuanVideo bu kodlayıcıyla uyumsuz — LLaVA-Llama-3 gerektirir.", "Incompatible with HunyuanVideo — requires LLaVA-Llama-3.")

    elif family_id == "ltx":
        if rk == "vae" and any(bad in fn for bad in ("wan", "hunyuan", "qwen", "sdxl", "ae.")):
            return False, _msg("LTX-Video bu VAE ile uyumsuz.", "Incompatible VAE for LTX-Video.")
        if rk in ("t5", "vlm_encoder") and any(bad in fn for bad in ("umt5", "qwen", "llava", "llama")):
            return False, _msg("LTX-Video bu kodlayıcıyla uyumsuz — T5-XXL veya Gemma gerektirir.", "Incompatible encoder for LTX-Video — requires T5-XXL or Gemma.")

    # ---- MÜZİK AİLELERİ ----
    elif family_id == "ace_music":
        if any(bad in fn for bad in ("acestep", "ace-step", "ace_step", "5hz-lm", "qwen3-emb", "vae-bf16", "yue", "levo", "minimax", "heartmula", "qwen_image", "sdxl", "flux", "wan")):
            return False, _msg(
                "ACE Music V1 Flash başka bir model ailesinin (örn. ACE-Step 1.5) dosyasını kullanamaz.",
                "File belongs to a different model family (e.g. ACE-Step 1.5) and is incompatible with ACE Music V1 Flash.",
            )
    elif family_id == "ace_step":
        if any(bad in fn for bad in ("acemusic", "ace-music", "ace_music", "v1-flash", "v1_flash", "yue", "levo", "minimax", "heartmula", "qwen_image", "sdxl", "flux", "wan")):
            return False, _msg("ACE-Step 1.5 başka bir model ailesinin ek dosyasını kullanamaz.", "File belongs to a different model family (incompatible with ACE-Step 1.5).")
    elif family_id == "yue2":
        if any(bad in fn for bad in ("acemusic", "ace-music", "ace_music", "v1-flash", "acestep", "ace-step", "levo", "minimax", "heartmula", "qwen")):
            return False, _msg("YuE 2 başka bir model ailesinin ek dosyasını kullanamaz.", "File belongs to a different model family (incompatible with YuE 2).")
    elif family_id == "minimax_music":
        if any(bad in fn for bad in ("acemusic", "ace-music", "ace_music", "v1-flash", "acestep", "ace-step", "yue", "levo", "heartmula", "qwen")):
            return False, _msg("MiniMax Music 3 başka bir model ailesinin ek dosyasını kullanamaz.", "File belongs to a different model family (incompatible with MiniMax Music 3).")
    elif family_id == "levo2":
        if any(bad in fn for bad in ("acemusic", "ace-music", "ace_music", "v1-flash", "acestep", "ace-step", "yue", "minimax", "heartmula", "qwen")):
            return False, _msg("LeVo 2 başka bir model ailesinin ek dosyasını kullanamaz.", "File belongs to a different model family (incompatible with LeVo 2).")
    elif family_id == "heartmula":
        if any(bad in fn for bad in ("acemusic", "ace-music", "ace_music", "v1-flash", "acestep", "ace-step", "yue", "levo", "minimax", "qwen")):
            return False, _msg("HeartMuLa başka bir model ailesinin ek dosyasını kullanamaz.", "File belongs to a different model family (incompatible with HeartMuLa).")

    return True, ""


def _compute_missing_components(family_id: str, category: str, classified_files: list, folder_name: str, primary_dna: dict = None) -> list:
    """Mimariye göre klasörde eksik kalan zorunlu bileşenleri ve indirme varyasyonlarını döndürür."""
    # Yalnızca uyumlu VE bütünlüğü sağlam (bozuk/0-bayt olmayan) dosyalar zorunlu slotu doldurabilir!
    valid_files = [f for f in classified_files if f.get("compatible", True) and not f.get("corrupt", False)]
    roles = {f["role_key"] for f in valid_files}
    formats = {f["format"] for f in valid_files}
    blob = (folder_name + " " + " ".join(f["filename"] for f in classified_files)).lower()

    # Tek dosya Cortiq CMF her şeyi içinde barındırır -> eksik yok!
    if "cmf_all" in roles or family_id == "cortiq_cmf":
        return []

    # Saf LoRA / VAE eklenti klasörü ise ana model bileşeni zorunlu sayılmaz
    non_cfg = [f for f in classified_files if f["role_key"] != "config"]
    if non_cfg and all(f["role_key"] in ("lora", "vae", "controlnet", "upscaler") for f in non_cfg):
        return []

    missing_keys = []

    if family_id == "flux3_klein":
        # FLUX.2/3 Klein: 9B -> Qwen3-8B (4096d), 4B -> Qwen3-4B (2560d) + 32-ch Klein VAE
        tier = detect_flux_klein_tier(blob, primary_dna)
        if "vae" not in roles:
            missing_keys.append("flux3_klein_vae")
        if "vlm_encoder" not in roles and "t5" not in roles:
            missing_keys.append("qwen3_8b_enc" if tier == "9b" else "qwen3_vl_4b_enc")

    elif family_id == "flux":
        # Flux.1 tekil paket değilse (GGUF veya split safetensors): VAE + CLIP-L + T5-XXL gerekir
        is_all_in_one = ("SafeTensors" in formats) and any(f["size_bytes"] > 20 * (1024 ** 3) for f in classified_files)
        if not is_all_in_one:
            if "vae" not in roles:
                missing_keys.append("flux_vae")
            if "clip_l" not in roles:
                missing_keys.append("clip_l")
            if "t5" not in roles and "vlm_encoder" not in roles:
                missing_keys.append("t5_xxl")

    elif family_id == "chroma":
        if "vae" not in roles:
            missing_keys.append("flux_vae")
        if "t5" not in roles:
            missing_keys.append("t5_xxl")

    elif family_id == "qwen_image":
        is_q21 = ("2.1" in blob or "2_1" in blob)
        if "vae" not in roles:
            missing_keys.append("qwen_image_21_vae" if is_q21 else "qwen_image_vae")
        if "vlm_encoder" not in roles:
            missing_keys.append("qwen3_vl_8b_enc" if is_q21 else "qwen_vl_enc")

    elif family_id == "z_image":
        if "vae" not in roles:
            missing_keys.append("flux_vae")
        if "vlm_encoder" not in roles and "clip_l" not in roles:
            missing_keys.append("qwen3_4b_enc")

    elif family_id == "sd35":
        if "clip_l" not in roles:
            missing_keys.append("clip_l")
        if "clip_g" not in roles:
            missing_keys.append("clip_g")
        if "t5" not in roles:
            missing_keys.append("t5_xxl")

    elif family_id in ("wan21", "wan22"):
        if "vae" not in roles:
            missing_keys.append("wan_vae")
        if "t5" not in roles:
            missing_keys.append("umt5_xxl")
        if ("i2v" in blob or "flf2v" in blob) and "clip_vision" not in roles:
            missing_keys.append("clip_vision_h")

    elif family_id == "ltx":
        if "t5" not in roles and "vlm_encoder" not in roles:
            missing_keys.append("t5_xxl")
        valid_prim = [f for f in valid_files if f.get("is_primary")]
        if "vae" not in roles and valid_prim and all(f["format"] == "GGUF" for f in valid_prim):
            missing_keys.append("ltx_vae")

    elif family_id == "hunyuan_video":
        if "vae" not in roles:
            missing_keys.append("hunyuan_vae")
        if "vlm_encoder" not in roles:
            missing_keys.append("hunyuan_llm_enc")
        if "clip_l" not in roles:
            missing_keys.append("clip_l")

    elif family_id == "ace_music":
        if "main_music" not in roles:
            missing_keys.append("ace_music_dit")
        if "music_lm" not in roles:
            missing_keys.append("ace_music_lm")
        if "audio_codec" not in roles and "vae" not in roles:
            missing_keys.append("ace_music_decoder")

    elif family_id == "ace_step":
        if "main_music" not in roles:
            missing_keys.append("ace_step_dit")
        if "vae" not in roles and "audio_codec" not in roles:
            missing_keys.append("ace_step_vae")
        if "text_embedding" not in roles and "vlm_encoder" not in roles and "t5" not in roles:
            missing_keys.append("ace_step_emb")

    elif family_id == "yue2":
        if "vae" not in roles and "audio_codec" not in roles:
            missing_keys.append("yue2_vae")

    elif family_id in ("heartmula", "levo2", "minimax_music"):
        if "audio_codec" not in roles and "vae" not in roles:
            missing_keys.append("music_codec")

    custom_dna_specs = []
    if family_id in ("generic_photo", "generic_video"):
        # Sabit listede olmayan yepyeni modellerde ikili tensör DNA'sından eksik bileşen çıkar!
        dna_keys, custom_dna_specs = infer_missing_from_tensor_dna(primary_dna or {}, roles, category)
        for dk in dna_keys:
            if dk not in missing_keys:
                missing_keys.append(dk)

    prefer_unc = is_uncensored_name(blob)
    out = []
    for key in missing_keys:
        spec = COMPANION_VARIATIONS.get(key)
        if spec:
            out.append({
                "key": key,
                "role_label": spec["role_label"],
                "desc_en": spec["desc_en"],
                "variations": _sort_variations_for_model(spec["variations"], prefer_uncensored=prefer_unc),
            })
    out.extend(custom_dna_specs)
    return out


def analyze_media_bundle(
    folder_path: str,
    files_with_sizes: list,
    category: str,
    publisher: str = "",
    model_folder: str = "",
    is_single_root_file: bool = False
) -> dict:
    """
    Müzik, Görsel veya Video kategorisindeki bir model klasörünü tek bir paket (bundle) olarak analiz eder.
    """
    classified = [classify_media_file(str(fp), sz, category) for fp, sz in files_with_sizes]

    # Parçalı dosyaları (-00001-of-00004) temiz grupla ama hepsini boyuta dahil et
    total_bytes = sum(f["size_bytes"] for f in classified)

    # Öncelikli ana dosyayı bul — ASLA VAE / Encoder / mmproj / LoRA dosyasını sahte ana model yapma!
    prim_cands = [f for f in classified if f["is_primary"] and f["role_key"] in ("cmf_all", "main_dit", "main_music", "main", "music_lm")]
    has_main_model = bool(prim_cands)
    if prim_cands:
        prim_cands.sort(key=lambda x: (x["format"] != "CMF", x["role_key"] == "music_lm", -x["size_bytes"]))
        primary_file = prim_cands[0]
    else:
        classified.sort(key=lambda x: -x["size_bytes"])
        primary_file = classified[0]

    non_cfg_roles = {f["role_key"] for f in classified if f["role_key"] != "config"}
    is_companion_pack = (not has_main_model) and bool(non_cfg_roles)
    companion_pack_label = ""
    if is_companion_pack:
        if non_cfg_roles <= {"lora"}:
            companion_pack_label = "LoRA / Eklenti Paketi"
        elif non_cfg_roles <= {"vae", "audio_codec"}:
            companion_pack_label = "Tekil VAE / Codec Paketi"
        elif non_cfg_roles <= {"vlm_encoder", "t5", "clip_l", "clip_g", "text_embedding", "mmproj", "prompt_upsampler"}:
            companion_pack_label = "Tekil Dil Kodlayıcı Paketi"
        elif non_cfg_roles <= {"upscaler"}:
            companion_pack_label = "Upscaler Paketi"
        elif non_cfg_roles <= {"controlnet"}:
            companion_pack_label = "ControlNet Paketi"
        else:
            companion_pack_label = "Tekil Bileşen Paketi (Ana Model Yok)"

    # Format listesi (belirgin ve tekil, öncelik sırasıyla)
    fmt_order = ("CMF", "GGUF", "SafeTensors", "ONNX", "PyTorch", "BIN", "CKPT")
    found_fmts = {f["format"] for f in classified if f["role_key"] != "config"}
    formats = [x for x in fmt_order if x in found_fmts] or [primary_file["format"]]

    generic_dirs = {"photo", "video", "music", "music_tts", "models", "diffusion_models", "checkpoints", "unet", "gguf", "safetensors", "weights"}
    raw_folder_name = model_folder or Path(folder_path).name
    clean_primary_stem = re.sub(r"-\d{4,5}-of-\d{4,5}$", "", Path(primary_file["path"]).stem, flags=re.IGNORECASE)
    if is_single_root_file or not raw_folder_name or raw_folder_name.lower() in generic_dirs:
        display_name = clean_primary_stem
    else:
        display_name = raw_folder_name
    main_fnames = [
        f["filename"] for f in classified
        if f.get("is_primary") or f.get("role_key") in ("cmf_all", "main_dit", "main_music", "main")
    ] or [primary_file["filename"]]
    # Ana difüzyon dosyasının ikili başlık mimarisini aile tespitine dahil et (dosya adı belirsizse kurtarır)
    dna_hints = [
        (f.get("header_dna") or {}).get("arch", "")
        for f in classified
        if (f.get("header_dna") or {}).get("kind") == "diffusion"
    ]
    family_name, engine_hint, family_id = detect_media_family(
        display_name, main_fnames + [h for h in dna_hints if h], category
    )
    flush_header_cache()

    primary_dna = (primary_file.get("header_dna") or {}) if has_main_model else {}
    incompatible_files = []
    if has_main_model:
        for fi in classified:
            ok_c, reason_c = validate_companion_compatibility(family_id, category, fi, folder_name=display_name, primary_dna=primary_dna)
            fi["compatible"] = ok_c
            fi["compat_reason"] = reason_c
            if not ok_c:
                incompatible_files.append(fi)
        missing = _compute_missing_components(family_id, category, classified, display_name, primary_dna=primary_dna)
    else:
        # Tekil bileşen paketinde (ana model yok) bileşenler kendi başına geçerlidir; sahte "eksik VAE" üretme!
        for fi in classified:
            fi["compatible"] = True
            fi["compat_reason"] = ""
        missing = []

    # Parçalı dosya (-00001-of-00004) eksik parça kontrolü
    split_pat = re.compile(r"^(.*)-(\d{4,5})-of-(\d{4,5})\.(gguf|safetensors)$", re.IGNORECASE)
    shard_groups = {}
    for fi in classified:
        m_sh = split_pat.match(fi["filename"])
        if m_sh:
            skey = (m_sh.group(1), len(m_sh.group(2)), int(m_sh.group(3)), m_sh.group(4))
            shard_groups.setdefault(skey, set()).add(int(m_sh.group(2)))
    missing_shards = []
    for (s_stem, pad_l, tot_n, s_ext), found_set in shard_groups.items():
        if 1 < tot_n <= 128:
            for idx_i in range(1, tot_n + 1):
                if idx_i not in found_set:
                    missing_shards.append(f"{s_stem}-{idx_i:0{pad_l}d}-of-{tot_n:0{pad_l}d}.{s_ext}")

    corrupt_files = [f for f in classified if f.get("corrupt")]
    has_valid_main = any(
        f.get("is_primary") and not f.get("corrupt")
        and f["role_key"] in ("cmf_all", "main_dit", "main_music", "main", "music_lm")
        for f in classified
    )

    # Dosyaları role göre düzenli sırala: Bozuk / Uyumsuz üste, sonra Ana -> VAE -> Text Encoder -> Codec -> LoRA -> Config
    role_rank = {
        "cmf_all": 0, "main_dit": 1, "main_music": 1, "main": 1,
        "music_lm": 2, "vae": 3, "audio_codec": 3, "t5": 4, "vlm_encoder": 4,
        "mmproj": 4, "clip_l": 5, "clip_g": 5, "clip_vision": 6, "controlnet": 7, "lora": 8, "upscaler": 9, "prompt_upsampler": 9, "config": 10
    }
    classified.sort(key=lambda x: (not x.get("corrupt", False), not x.get("compatible", True), role_rank.get(x["role_key"], 99), -x["size_bytes"], x["filename"].lower()))

    # Muhtemel HF repo tahmini (publisher/model_folder)
    guessed_repo = f"{publisher}/{model_folder}" if (publisher and model_folder) else ""

    return {
        "is_bundle": True,
        "has_main_model": has_main_model,
        "has_valid_main": has_valid_main,
        "is_companion_pack": is_companion_pack,
        "companion_pack_label": companion_pack_label,
        "name": display_name,
        "publisher": publisher,
        "model_folder": model_folder,
        "guessed_repo": guessed_repo,
        "folder_path": str(folder_path),
        "path": primary_file["path"],
        "primary_filename": primary_file["filename"] if has_main_model else "",
        "category": category,
        "format": primary_file["format"],
        "formats": formats,
        "quant": primary_file.get("quant") or primary_file["format"],
        "family": companion_pack_label if is_companion_pack else family_name,
        "family_id": family_id,
        "engine_hint": engine_hint,
        "size": format_size_bytes(total_bytes),
        "size_bytes": total_bytes,
        "file_count": len(classified),
        "files": classified,
        "missing_components": missing,
        "missing_count": len(missing),
        "incompatible_files": incompatible_files,
        "incompatible_count": len(incompatible_files),
        "corrupt_files": corrupt_files,
        "corrupt_count": len(corrupt_files),
        "missing_shards": missing_shards,
        "is_ready": has_main_model and has_valid_main and len(missing) == 0 and len(corrupt_files) == 0 and len(missing_shards) == 0,
    }


class HFBundleCompanionWorker(QThread):
    """Klasörün olası HF deposunu veya bileşen aramasını canlı tarayıp indirilebilir ek dosyaları getirir."""
    companions_ready = pyqtSignal(str, list, str)  # (folder_path, list_of_variations, err)

    def __init__(self, folder_path: str, guessed_repo: str, search_hint: str, existing_names: set, parent=None):
        super().__init__(parent)
        self.folder_path = folder_path
        self.guessed_repo = guessed_repo
        self.search_hint = search_hint
        self.existing_names = {n.lower() for n in existing_names}

    def run(self):
        headers = get_hf_headers()
        sess = requests.Session()
        results = []
        target_repos = []

        try:
            # 1) Önce klasör publisher/model_folder olarak HF'de birebir var mı kontrol et
            if self.guessed_repo and "/" in self.guessed_repo:
                r = sess.get(f"{HF_API}/models/{self.guessed_repo}/tree/main", params={"recursive": "true"}, headers=headers, timeout=14)
                if r.status_code == 200 and isinstance(r.json(), list):
                    target_repos.append((self.guessed_repo, r.json()))

            # 2) Birebir depo bulunamadıysa model adıyla en alakalı ilk 2 HF deposunu bul
            if not target_repos and self.search_hint:
                r_s = sess.get(
                    f"{HF_API}/models",
                    params={"search": self.search_hint, "sort": "downloads", "direction": "-1", "limit": "4"},
                    headers=headers,
                    timeout=14
                )
                if r_s.status_code == 200 and isinstance(r_s.json(), list):
                    for item in r_s.json()[:2]:
                        rid = item.get("id") or item.get("modelId")
                        if not rid:
                            continue
                        rt = sess.get(f"{HF_API}/models/{rid}/tree/main", params={"recursive": "true"}, headers=headers, timeout=14)
                        if rt.status_code == 200 and isinstance(rt.json(), list):
                            target_repos.append((rid, rt.json()))

            valid_exts = (".gguf", ".safetensors", ".onnx", ".cmf", ".pt", ".pth")
            seen_pairs = set()
            for rid, tree in target_repos:
                # Depo README.md içindeki doğrudan harici VAE / Encoder linklerini de tara!
                try:
                    rmd = sess.get(f"{HF_BASE}/{rid}/raw/main/README.md", headers=headers, timeout=10)
                    if rmd.status_code == 200 and rmd.text:
                        for rg in extract_companions_from_readme(rmd.text[:65000], rid, "photo"):
                            for rv in rg.get("variations") or []:
                                rfn = os.path.basename(rv.get("rpath", ""))
                                sig = (rv.get("repo_id", "").lower(), rv.get("rpath", "").lower())
                                if rfn.lower() not in self.existing_names and sig not in seen_pairs:
                                    seen_pairs.add(sig)
                                    results.append({
                                        "label": f"{rfn}  ({rv['repo_id']} • README)",
                                        "quant": rv.get("quant", ""),
                                        "format": rv.get("format", ""),
                                        "size": "HF README",
                                        "size_bytes": 1,
                                        "repo_id": rv["repo_id"],
                                        "rpath": rv["rpath"],
                                    })
                except Exception:
                    pass
                for entry in tree:
                    if not isinstance(entry, dict) or entry.get("type") != "file":
                        continue
                    rpath = str(entry.get("path") or "")
                    fname = os.path.basename(rpath)
                    low = fname.lower()
                    if not any(low.endswith(e) for e in valid_exts):
                        continue
                    if low in self.existing_names:
                        continue
                    sig = (rid.lower(), rpath.lower())
                    if sig in seen_pairs:
                        continue
                    seen_pairs.add(sig)
                    lfs = entry.get("lfs") if isinstance(entry.get("lfs"), dict) else {}
                    sz = int(lfs.get("size") or entry.get("size") or 0)
                    ext = Path(fname).suffix.lower()
                    fmt = FORMAT_MAP.get(ext, ext.lstrip(".").upper())
                    q = infer_quant_from_name(fname) or fmt
                    results.append({
                        "label": f"{fname}  ({rid})",
                        "quant": q,
                        "format": fmt,
                        "size": format_size_bytes(sz) if sz > 0 else "—",
                        "size_bytes": sz,
                        "repo_id": rid,
                        "rpath": rpath,
                    })

            results.sort(key=lambda x: (x["size_bytes"] == 0, x["size_bytes"]))
            self.companions_ready.emit(self.folder_path, results[:25], "")
        except Exception as e:
            self.companions_ready.emit(self.folder_path, [], str(e))
