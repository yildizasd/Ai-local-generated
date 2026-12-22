import glob
import json
import os
from pathlib import Path

import gradio as gr
from PIL import Image

from auth import get_user_context, get_user_output_dir
from config import DEFAULT_NEGATIVE, MODELS, OUTPUT_FOLDER, USERS_FOLDER
from settings_store import get_allowed_aspect_ratios, get_allowed_models, is_model_allowed


def _detect_owner(path: str, recipe: dict) -> str:
    owner = recipe.get("owner")
    if owner:
        return str(owner).strip().lower()
    try:
        parent = Path(path).resolve().parent
        users_root = Path(USERS_FOLDER).resolve()
        if parent.parent == users_root:
            return parent.name.lower()
    except Exception:
        pass
    return "legacy"


def _extract_recipe_from_png(path: str):
    """Baca metadata celeste_recipe dari satu file PNG. Return dict atau None."""
    try:
        with Image.open(path) as img:
            raw = img.info.get("celeste_recipe")
        if not raw:
            return None
        recipe = json.loads(raw)
        recipe["_file_path"] = path
        recipe["_filename"] = os.path.basename(path)
        recipe["_owner"] = _detect_owner(path, recipe)
        return recipe
    except Exception:
        return None


def _collect_png_files(username: str, can_view_all: bool = False) -> list:
    files = []
    if can_view_all:
        files.extend(glob.glob(os.path.join(OUTPUT_FOLDER, "*.png")))
        files.extend(glob.glob(os.path.join(USERS_FOLDER, "*", "*.png")))
    else:
        user_dir = get_user_output_dir(username)
        if os.path.isdir(user_dir):
            files.extend(glob.glob(os.path.join(user_dir, "*.png")))

    unique_files = list(dict.fromkeys(files))
    return sorted(unique_files, key=os.path.getmtime, reverse=True)


def scan_history_folder(username: str, can_view_all: bool = False) -> list:
    """Scan folder output sesuai hak akses user, terbaru di atas."""
    png_files = _collect_png_files(username, can_view_all=can_view_all)
    recipes = []
    for f in png_files:
        r = _extract_recipe_from_png(f)
        if r:
            recipes.append(r)
    return recipes


def _filter_recipes(recipes: list, keyword: str) -> list:
    if not keyword or not keyword.strip():
        return recipes
    kw = keyword.strip().lower()
    return [
        r for r in recipes
        if kw in r.get("prompt", "").lower()
        or kw in r.get("model", "").lower()
        or kw in r.get("negative_prompt", "").lower()
        or kw in r.get("_owner", "").lower()
    ]


def build_history_gallery(session_token: str, keyword: str = ""):
    """Bangun data Gradio Gallery dari riwayat milik user (atau semua user untuk Admin)."""
    user, tier_cfg, _ = get_user_context(session_token)
    can_view_all = bool(tier_cfg.get("can_view_all_history", False))

    recipes = _filter_recipes(
        scan_history_folder(user["username"], can_view_all=can_view_all),
        keyword,
    )

    gallery_data = []
    for r in recipes:
        owner_tag = f" | {r.get('_owner', '-')}" if can_view_all else ""
        caption = (
            f"{r.get('_filename', '')}{owner_tag}\n"
            f"{r.get('model', '?')} | Seed {r.get('seed', '?')}\n"
            f"{r.get('prompt', '')[:60]}..."
        )
        gallery_data.append((r["_file_path"], caption))

    scope_label = "semua folder akun" if can_view_all else f"folder akun {user['username']}"
    info_text = f"Menampilkan {len(gallery_data)} gambar"
    if keyword and keyword.strip():
        info_text += f' untuk kata kunci "{keyword.strip()}"'
    info_text += f" ({scope_label})."

    return gallery_data, info_text


def on_history_select(evt: gr.SelectData, session_token: str, keyword: str):
    """Saat user klik gambar di gallery riwayat, ekstrak detail lengkapnya."""
    user, tier_cfg, _ = get_user_context(session_token)
    can_view_all = bool(tier_cfg.get("can_view_all_history", False))

    recipes = _filter_recipes(
        scan_history_folder(user["username"], can_view_all=can_view_all),
        keyword,
    )

    index = evt.index if evt is not None else -1
    if index < 0 or index >= len(recipes):
        return None, "Gagal memuat data gambar."

    r = recipes[index]
    model_name = r.get("model", "-")
    owner_line = f"Pemilik: {r.get('_owner', '-')}\n" if can_view_all else ""
    neg_line = (
        f"Negative Prompt: {r.get('negative_prompt', '-')}\n"
        if tier_cfg.get("allow_negative_edit", False)
        else ""
    )

    detail_text = (
        f"{owner_line}"
        f"Model: {model_name}\n"
        f"Prompt: {r.get('prompt', '-')}\n"
        f"{neg_line}"
        f"Steps: {r.get('steps', '-')}\n"
        f"Guidance: {r.get('guidance_scale', '-')}\n"
        f"Ukuran: {r.get('width', '-')}x{r.get('height', '-')}\n"
        f"Seed: {r.get('seed', '-')}\n"
        f"Nama File: {r.get('_filename', '-')}"
    )

    return r, detail_text


def load_recipe_to_form(session_token: str, recipe_dict):
    """Konversi dict resep menjadi tuple output untuk mengisi form generate (tervalidasi tier)."""
    user, tier_cfg, _ = get_user_context(session_token)

    if not tier_cfg.get("allow_recipe_load", False):
        raise gr.Error("Fitur Muat Resep hanya tersedia untuk tier Ultra dan Admin.")

    if recipe_dict is None:
        raise gr.Error("Pilih gambar di riwayat terlebih dahulu!")

    if tier_cfg.get("recipe_own_only", True) and recipe_dict.get("_owner") != user["username"]:
        raise gr.Error("Anda hanya dapat memuat resep dari gambar milik akun Anda sendiri.")

    tier = user["tier"]
    allowed_models = get_allowed_models(tier)
    fallback_model = allowed_models[0] if allowed_models else list(MODELS.keys())[0]

    notes = []
    model_name = recipe_dict.get("model", fallback_model)
    if not is_model_allowed(tier, model_name):
        notes.append(f"model disesuaikan ke {fallback_model}")
        model_name = fallback_model

    model_info = MODELS[model_name]
    steps = int(recipe_dict.get("steps", model_info["default_steps"]))
    max_steps = int(tier_cfg.get("max_steps", 50))
    if steps > max_steps:
        steps = max_steps
        notes.append(f"steps dibatasi ke {max_steps}")

    guidance = float(recipe_dict.get("guidance_scale", model_info["default_guidance"]))
    width = int(recipe_dict.get("width", model_info["default_width"]))
    height = int(recipe_dict.get("height", model_info["default_height"]))

    max_area = tier_cfg.get("max_area")
    if max_area is not None and width * height > int(max_area):
        _, width, height = get_allowed_aspect_ratios(tier)[0]
        notes.append(f"ukuran disesuaikan ke {width}x{height}")

    negative = (
        recipe_dict.get("negative_prompt", DEFAULT_NEGATIVE)
        if tier_cfg.get("allow_negative_edit", False)
        else DEFAULT_NEGATIVE
    )
    seed = int(recipe_dict.get("seed", -1)) if tier_cfg.get("allow_seed_edit", False) else -1
    note_str = f" ({', '.join(notes)})" if notes else ""

    return (
        model_name,
        recipe_dict.get("prompt", ""),
        negative,
        steps,
        guidance,
        width,
        height,
        seed,
        f"Pengaturan berhasil dimuat ke tab Studio Generate.{note_str}",
    )