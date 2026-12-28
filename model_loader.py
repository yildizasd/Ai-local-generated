import os
import gc
import gradio as gr

from config import MODELS, _state

_img2img_state = {"pipe": None, "model_name": None}


def _report(progress, value, desc):
    """Kirim update progress ke Gradio jika callback progress tersedia."""
    if progress is not None:
        progress(value, desc=desc)


def release_cached_pipelines():
    """Lepas cache txt2img dan img2img yang sudah tidak digunakan."""
    had_pipeline = _state["pipe"] is not None or _img2img_state["pipe"] is not None
    _state["pipe"] = None
    _state["model_name"] = None
    _img2img_state["pipe"] = None
    _img2img_state["model_name"] = None
    return had_pipeline


def _deep_cleanup():
    """Bersihkan pipeline lama saat tiket aktif mengganti model atau mode."""
    import torch

    release_cached_pipelines()
    gc.collect()

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _validate_model(model_name):
    """Pastikan model terdaftar di config dan file lokal tersedia."""
    if not model_name or model_name not in MODELS:
        raise gr.Error(f"Model tidak ditemukan di konfigurasi: {model_name}")

    info = MODELS[model_name]
    if info["type"] in ("safetensors", "sdxl-safetensors") and not os.path.exists(info["path"]):
        raise gr.Error(f"File model tidak ditemukan: {info['path']}")

    return info


def _apply_cpu_optimizations(pipe):
    """Optimasi RAM untuk CPU Intel — tanpa GPU."""
    pipe.enable_attention_slicing()

    # Gunakan vae_slicing dan vae_tiling sebagai alternatif hemat RAM di CPU
    try:
        pipe.vae.enable_slicing()
    except Exception:
        pass

    try:
        pipe.vae.enable_tiling()
    except Exception:
        pass

    return pipe


def _apply_scheduler(pipe, scheduler_name):
    """Terapkan scheduler sesuai konfigurasi model di config.py."""
    if not scheduler_name:
        return pipe

    from diffusers import DEISMultistepScheduler, DPMSolverMultistepScheduler, LCMScheduler

    key = scheduler_name.strip().lower()
    if key == "dpm":
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            pipe.scheduler.config,
            algorithm_type="dpmsolver++",
            use_karras_sigmas=True,
        )
    elif key in ("dpm++ sde karras", "dpm-sde-karras"):
        # Memakai DPM++ 2M SDE Karras via DPMSolverMultistepScheduler yang sudah di-import.
        # Jika versi diffusers tidak mendukung sde-dpmsolver++, ganti ke DPMSolverSDEScheduler
        # atau ubah nilai scheduler di config.py menjadi "dpm".
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            pipe.scheduler.config,
            algorithm_type="sde-dpmsolver++",
            use_karras_sigmas=True,
        )
    elif key == "deis":
        pipe.scheduler = DEISMultistepScheduler.from_config(pipe.scheduler.config)
    elif key == "lcm":
        pipe.scheduler = LCMScheduler.from_config(pipe.scheduler.config)
    else:
        print(f"⚠️ Scheduler '{scheduler_name}' belum dikenal, memakai scheduler bawaan pipeline.")

    return pipe


def load_pipeline(model_name, progress=None):
    """Load model txt2img, pakai cache kalau model sama dengan sebelumnya."""
    info = _validate_model(model_name)

    if _state["model_name"] == model_name and _state["pipe"] is not None:
        return _state["pipe"]

    if info["type"] not in ("safetensors", "sdxl-safetensors", "diffusers", "openvino-sdxl"):
        raise gr.Error(f"Tipe model tidak dikenal: {info['type']}")

    if _state["pipe"] is not None or _img2img_state["pipe"] is not None:
        active_name = _state["model_name"] or _img2img_state["model_name"]
        _report(progress, 0, f"Melepas model {active_name} dari memori...")
        _deep_cleanup()
        _report(progress, 0.05, "Memori dibersihkan")

    _report(progress, 0.1, f"Memuat model {model_name}...")

    if info["type"] != "openvino-sdxl":
        import torch
    if info["type"] in ("safetensors", "diffusers"):
        from diffusers import StableDiffusionPipeline

    if info["type"] == "safetensors":
        pipe = StableDiffusionPipeline.from_single_file(
            info["path"],
            torch_dtype=torch.float32,
            safety_checker=None,
            requires_safety_checker=False,
            use_safetensors=True,
        )
        pipe.to("cpu")
        pipe = _apply_cpu_optimizations(pipe)

    elif info["type"] == "sdxl-safetensors":
        from diffusers import StableDiffusionXLPipeline

        pipe = StableDiffusionXLPipeline.from_single_file(
            info["path"],
            torch_dtype=torch.float32,
            use_safetensors=True,
        )
        pipe.to("cpu")
        pipe = _apply_cpu_optimizations(pipe)

    elif info["type"] == "openvino-sdxl":
        from optimum.intel import OVStableDiffusionXLPipeline

        pipe = OVStableDiffusionXLPipeline.from_pretrained(
            info["path"],
            device="CPU",
        )

    else:  # diffusers
        pipe = StableDiffusionPipeline.from_pretrained(
            info["path"],
            torch_dtype=torch.float32,
            safety_checker=None,
            requires_safety_checker=False,
            use_safetensors=True,
        )
        pipe.to("cpu")
        pipe = _apply_cpu_optimizations(pipe)

    pipe = _apply_scheduler(pipe, info.get("scheduler"))

    _state["pipe"] = pipe
    _state["model_name"] = model_name

    _report(progress, 0.3, f"Model {model_name} siap digunakan")
    return pipe


def on_model_change(model_name):
    """Update default steps, guidance, width & height saat model diganti di dropdown."""
    if not model_name or model_name not in MODELS:
        return gr.update(), gr.update(), gr.update(), gr.update()

    info = MODELS[model_name]
    return (
        gr.update(value=info["default_steps"]),
        gr.update(value=info["default_guidance"]),
        gr.update(value=info["default_width"]),
        gr.update(value=info["default_height"]),
    )


# ═══════════════════════════════════════════════════════════════
# IMG2IMG PIPELINE
# ═══════════════════════════════════════════════════════════════

def load_img2img_pipeline(model_name, progress=None):
    """Load model dengan class Img2Img, pastikan pipeline sebelumnya sudah dibersihkan."""
    info = _validate_model(model_name)

    if info["type"] == "openvino-sdxl":
        raise gr.Error("Model OpenVINO SDXL belum didukung untuk img2img di kode ini.")

    if info["type"] not in ("safetensors", "sdxl-safetensors", "diffusers"):
        raise gr.Error(f"Tipe model tidak dikenal: {info['type']}")

    if _img2img_state["model_name"] == model_name and _img2img_state["pipe"] is not None:
        return _img2img_state["pipe"]

    if _state["pipe"] is not None or _img2img_state["pipe"] is not None:
        active_name = _img2img_state["model_name"] or _state["model_name"]
        _report(progress, 0, f"Melepas model {active_name} dari memori...")
        _deep_cleanup()
        _report(progress, 0.05, "Memori dibersihkan")

    _report(progress, 0.1, f"Memuat model {model_name} (Image to Image)...")

    import torch

    if info["type"] in ("safetensors", "diffusers"):
        from diffusers import StableDiffusionImg2ImgPipeline

    if info["type"] == "safetensors":
        pipe = StableDiffusionImg2ImgPipeline.from_single_file(
            info["path"],
            torch_dtype=torch.float32,
            safety_checker=None,
            requires_safety_checker=False,
            use_safetensors=True,
        )
    elif info["type"] == "sdxl-safetensors":
        from diffusers import StableDiffusionXLImg2ImgPipeline

        pipe = StableDiffusionXLImg2ImgPipeline.from_single_file(
            info["path"],
            torch_dtype=torch.float32,
            use_safetensors=True,
        )
    else:  # diffusers
        pipe = StableDiffusionImg2ImgPipeline.from_pretrained(
            info["path"],
            torch_dtype=torch.float32,
            safety_checker=None,
            requires_safety_checker=False,
            use_safetensors=True,
        )

    pipe.to("cpu")
    pipe = _apply_cpu_optimizations(pipe)
    pipe = _apply_scheduler(pipe, info.get("scheduler"))

    _img2img_state["pipe"] = pipe
    _img2img_state["model_name"] = model_name

    _report(progress, 0.3, f"Model {model_name} (Image to Image) siap digunakan")
    return pipe