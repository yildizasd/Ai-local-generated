import json
import logging

import gradio as gr
from PIL import Image

from auth import get_user_context
from config import DEFAULT_NEGATIVE, MODELS
from settings_store import get_allowed_aspect_ratios, get_allowed_models, is_model_allowed


_logger = logging.getLogger(__name__)


def load_recipe_from_image(session_token: str, file_path):
    """Baca metadata 'resep' tersembunyi dari PNG hasil generate sebelumnya."""
    user, tier_cfg, _ = get_user_context(session_token)

    if not tier_cfg.get("allow_recipe_load", False):
        raise gr.Error("Fitur Muat Resep PNG hanya tersedia untuk tier Ultra dan Admin.")

    if file_path is None:
        raise gr.Error("Upload dulu gambar PNG hasil generate sebelumnya!")

    try:
        with Image.open(file_path) as img:
            raw = img.info.get("celeste_recipe")
        if not raw:
            raise gr.Error(
                "Gambar ini tidak punya data resep tersembunyi — "
                "kemungkinan bukan hasil generate dari aplikasi ini, "
                "atau sudah pernah diedit/dikompres ulang (metadata PNG hilang)."
            )
        recipe = json.loads(raw)
    except gr.Error:
        raise
    except Exception:
        _logger.exception("Gagal membaca metadata resep PNG")
        raise gr.Error("Resep tidak dapat dibaca. Periksa file PNG dan coba lagi.") from None

    # Ultra hanya boleh memuat resep miliknya sendiri
    if tier_cfg.get("recipe_own_only", True):
        owner = str(recipe.get("owner", "")).strip().lower()
        if owner != user["username"]:
            raise gr.Error("Akun Ultra hanya dapat memuat resep dari gambar hasil miliknya sendiri.")

    tier = user["tier"]
    allowed_models = get_allowed_models(tier)
    fallback_model = allowed_models[0] if allowed_models else list(MODELS.keys())[0]

    notes = []
    model_name = recipe.get("model", fallback_model)
    if not is_model_allowed(tier, model_name):
        notes.append(f"model disesuaikan ke {fallback_model}")
        model_name = fallback_model

    model_info = MODELS[model_name]
    steps = int(recipe.get("steps", model_info["default_steps"]))
    max_steps = int(tier_cfg.get("max_steps", 50))
    if steps > max_steps:
        steps = max_steps
        notes.append(f"steps dibatasi ke {max_steps}")

    guidance = float(recipe.get("guidance_scale", model_info["default_guidance"]))
    width = int(recipe.get("width", model_info["default_width"]))
    height = int(recipe.get("height", model_info["default_height"]))

    max_area = tier_cfg.get("max_area")
    if max_area is not None and width * height > int(max_area):
        _, width, height = get_allowed_aspect_ratios(tier)[0]
        notes.append(f"ukuran disesuaikan ke {width}x{height}")

    negative = (
        recipe.get("negative_prompt", DEFAULT_NEGATIVE)
        if tier_cfg.get("allow_negative_edit", False)
        else DEFAULT_NEGATIVE
    )
    seed = int(recipe.get("seed", -1)) if tier_cfg.get("allow_seed_edit", False) else -1
    note_line = f"\nPenyesuaian tier: {', '.join(notes)}" if notes else ""

    info_msg = (
        f"Pengaturan berhasil dimuat dari gambar.{note_line}\n"
        f"Model: {model_name}\n"
        f"Prompt: {recipe.get('prompt', '-')}\n"
        f"Negative Prompt: {negative}\n"
        f"Steps: {steps} | Guidance: {guidance}\n"
        f"Ukuran: {width}x{height}\n"
        f"Seed: {seed}"
    )

    return (
        model_name,
        recipe.get("prompt", ""),
        negative,
        steps,
        guidance,
        width,
        height,
        seed,
        info_msg,
    )