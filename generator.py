import gc
import logging
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, List, Optional, Tuple

import gradio as gr
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from auth import ensure_user_output_dir, get_user_context
from config import DEFAULT_NEGATIVE, MODELS, RENDER_IDLE_UNLOAD_SECONDS
from credit_system import (
    charge_credits,
    estimate_cost,
    get_balances,
    record_gen_time,
    record_unlimited_usage,
    refund_credits,
)
from face_restore import release_cached_restorer, restore_face
from model_loader import load_img2img_pipeline, load_pipeline, release_cached_pipelines
from prompt_parser import LoRAApplier, get_parser
from render_lifecycle import RenderIdleLifecycle, render_idle_lifecycle
from settings_store import get_queue_settings, is_model_allowed

_logger = logging.getLogger(__name__)

_lora_applier = LoRAApplier()


# ═══════════════════════════════════════════════════════════════
# HYBRID PRIORITY RENDER QUEUE (Tier + FIFO + Aging)
# ═══════════════════════════════════════════════════════════════

@dataclass
class RenderTicket:
    ticket_id: int
    username: str
    tier: str
    mode: str
    model_name: str
    enqueued_mono: float
    turn_event: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False


class RenderQueueManager:
    """
    Antrean render global 1 proses aktif dalam satu waktu (non-preemptive),
    maksimal 1 tugas aktif/mengantre per akun, dengan urutan Hybrid Priority:
      1. Tier Priority (Admin > Ultra > Pro > Free)
      2. Aging (Anti-Starvation) untuk tier non-admin (parameter dapat dikonfigurasi)
      3. FIFO berdasarkan waktu masuk untuk skor/tier yang sama
    Resolusi gambar tidak memengaruhi urutan antrean.
    """

    def __init__(
        self,
        clock_fn: Callable[[], float] = time.monotonic,
        settings_fn: Callable[[], dict] = get_queue_settings,
        idle_lifecycle: Optional[RenderIdleLifecycle] = None,
        idle_timeout: float = 0,
    ):
        self._clock_fn = clock_fn
        self._settings_fn = settings_fn
        self._idle_lifecycle = idle_lifecycle
        self._idle_timeout = idle_timeout
        self._lock = idle_lifecycle.condition if idle_lifecycle is not None else threading.Lock()
        self._active_ticket: Optional[RenderTicket] = None
        self._waiting: List[RenderTicket] = []
        self._seq: int = 0

    def _sort_key(self, ticket: RenderTicket, now_mono: float, qcfg: dict) -> tuple:
        tier_base = qcfg.get("tier_base_priority", {})
        aging_per_min = max(0.0, float(qcfg.get("aging_points_per_minute", 25.0)))
        max_aging = max(0.0, float(qcfg.get("max_aging_bonus", 250.0)))
        admin_strict = bool(qcfg.get("admin_strict_priority", True))

        is_admin = (ticket.tier == "admin")
        admin_band = 0 if (admin_strict and is_admin) else 1
        base = float(tier_base.get(ticket.tier, tier_base.get("free", 100.0)))
        wait_minutes = max(0.0, (now_mono - ticket.enqueued_mono) / 60.0)
        aging_bonus = 0.0 if is_admin else min(max_aging, wait_minutes * aging_per_min)
        effective_score = base + aging_bonus

        return (admin_band, -effective_score, ticket.enqueued_mono, ticket.ticket_id)

    def enqueue(self, username: str, tier: str, mode: str, model_name: str) -> Tuple[RenderTicket, bool]:
        uname = str(username or "").strip().lower()
        clean_tier = str(tier or "free").strip().lower()
        with self._lock:
            if self._active_ticket is not None and self._active_ticket.username == uname:
                raise gr.Error(
                    "Akun Anda sudah memiliki tugas render yang sedang berjalan. "
                    "Tunggu hingga selesai terlebih dahulu."
                )
            if any(t.username == uname for t in self._waiting):
                raise gr.Error(
                    "Akun Anda sudah memiliki tugas render yang sedang mengantre. "
                    "Tunggu hingga selesai terlebih dahulu."
                )

            self._seq += 1
            ticket = RenderTicket(
                ticket_id=self._seq,
                username=uname,
                tier=clean_tier,
                mode=mode,
                model_name=model_name,
                enqueued_mono=self._clock_fn(),
            )
            if self._active_ticket is None:
                if self._idle_lifecycle is not None:
                    self._idle_lifecycle.cancel_idle()
                self._active_ticket = ticket
                ticket.turn_event.set()
                return ticket, True

            self._waiting.append(ticket)
            return ticket, False

    def get_position(self, ticket: RenderTicket) -> Tuple[int, int]:
        with self._lock:
            if self._active_ticket is ticket:
                return 0, len(self._waiting)
            if not self._waiting:
                return -1, 0
            now_mono = self._clock_fn()
            qcfg = self._settings_fn()
            ordered = sorted(self._waiting, key=lambda t: self._sort_key(t, now_mono, qcfg))
            for idx, item in enumerate(ordered, start=1):
                if item is ticket:
                    return idx, len(ordered)
            return -1, len(ordered)

    def release_or_cancel(self, ticket: RenderTicket) -> None:
        with self._lock:
            if ticket in self._waiting:
                self._waiting.remove(ticket)
                ticket.cancelled = True
                return

            if self._active_ticket is ticket:
                self._active_ticket = None
                if self._waiting:
                    now_mono = self._clock_fn()
                    qcfg = self._settings_fn()
                    self._waiting.sort(key=lambda t: self._sort_key(t, now_mono, qcfg))
                    next_ticket = self._waiting.pop(0)
                    self._active_ticket = next_ticket
                    next_ticket.turn_event.set()
                elif self._idle_lifecycle is not None:
                    self._idle_lifecycle.schedule_idle(self._idle_timeout, _release_idle_models)


def _release_idle_models() -> list[str]:
    released = []
    for label, release in (
        ("pipeline diffusion", release_cached_pipelines),
        ("GFPGAN", release_cached_restorer),
    ):
        try:
            if release():
                released.append(label)
        except Exception as exc:
            _logger.warning("Idle-unload %s gagal (%s)", label, type(exc).__name__)

    return released


_render_queue = RenderQueueManager(
    idle_lifecycle=render_idle_lifecycle,
    idle_timeout=RENDER_IDLE_UNLOAD_SECONDS,
)


def _safe_filename_part(name: str) -> str:
    """Bersihkan karakter yang tidak valid untuk nama file Windows."""
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", str(name)).strip(" .")
    return cleaned or "model"


def _parse_seed(seed):
    """Kembalikan seed integer non-negatif, atau None untuk mode acak."""
    if seed is None or seed == "":
        return None
    try:
        seed_int = int(seed)
    except (TypeError, ValueError):
        raise gr.Error("Seed harus berupa angka bulat.")
    return None if seed_int < 0 else (seed_int % (2**32))


def _sync_loras(pipe, loras):
    """Lepas LoRA lama terlebih dahulu, lalu terapkan LoRA baru jika ada."""
    if hasattr(pipe, "unload_lora_weights"):
        try:
            pipe.unload_lora_weights()
        except Exception:
            pass

    if loras:
        _lora_applier.apply(pipe, loras)


def _resize_for_img2img(image: Image.Image, model_info: dict, max_area=None) -> Image.Image:
    """Resize gambar input proporsional sesuai batas model & tier (kelipatan 8)."""
    max_side = 1024 if model_info["type"] == "sdxl-safetensors" else 512
    w, h = image.size
    if w <= 0 or h <= 0:
        raise gr.Error("Ukuran gambar sumber tidak valid.")

    scale = max_side / max(w, h)
    new_w = max(64, round((w * scale) / 8) * 8)
    new_h = max(64, round((h * scale) / 8) * 8)

    if max_area is not None and (new_w * new_h) > int(max_area):
        area_scale = (int(max_area) / (new_w * new_h)) ** 0.5
        new_w = max(64, int((new_w * area_scale) // 8) * 8)
        new_h = max(64, int((new_h * area_scale) // 8) * 8)

    resampling = getattr(Image, "Resampling", Image).LANCZOS
    return image.resize((new_w, new_h), resampling)


def _prepare_prompt(prompt: str, negative_prompt: str, allow_lora: bool = False):
    """Parse prompt sekali (agar wildcard tidak teracak ulang) dan terapkan emphasis."""
    neg_input = negative_prompt or DEFAULT_NEGATIVE
    parser = get_parser()
    parsed = parser.parse(prompt, neg_input)
    if parsed.truncated:
        print(f"⚠️ Prompt dipotong dari {parsed.token_count} token → 77 token max")
    if not allow_lora:
        parsed.loras = []
    final_prompt = parser._apply_emphasis(parsed.main_prompt, parsed.emphasis)
    return parsed, final_prompt


def _format_cost_line(username: str, tier: str, cost: int, charge_res: dict, is_unlimited: bool) -> str:
    if is_unlimited:
        return "Biaya: 0 kredit (Mode Unlimited)"
    rem = get_balances(username, tier=tier)
    deduct_parts = []
    if charge_res and charge_res.get("charged_daily", 0) > 0:
        deduct_parts.append(f"Harian: {charge_res['charged_daily']}")
    if charge_res and charge_res.get("charged_bonus", 0) > 0:
        deduct_parts.append(f"Bonus: {charge_res['charged_bonus']}")
    deduct_note = f" ({', '.join(deduct_parts)})" if deduct_parts else ""
    return (
        f"Biaya: {cost} kredit{deduct_note} | "
        f"Sisa saldo: {rem['balance']} (Harian: {rem['daily_balance']}/{rem['daily_quota']}, Bonus: {rem['bonus_balance']})"
    )


def _validate_and_compute_txt2img_count(
    tier: str,
    tier_cfg: dict,
    is_unlimited: bool,
    username: str,
    model_name: str,
    steps: int,
    width: int,
    height: int,
    requested: int,
) -> Tuple[int, int, str]:
    per_image_cost = estimate_cost(model_name, steps, width, height, mode="txt2img")
    max_per_run = int(tier_cfg.get("max_per_run", 40))

    if is_unlimited:
        return per_image_cost, requested, ""

    if per_image_cost > max_per_run:
        raise gr.Error(
            f"Biaya 1 gambar ({per_image_cost}) melebihi batas per klik tier {tier.upper()} ({max_per_run})."
        )
    bal_info = get_balances(username, tier=tier)
    balance = bal_info["balance"]
    affordable = min(
        balance // per_image_cost,
        max_per_run // per_image_cost,
    )
    if affordable < 1:
        raise gr.Error(
            f"Saldo kredit tidak cukup. Butuh {per_image_cost}, "
            f"saldo Anda {balance} (Harian: {bal_info['daily_balance']}, Bonus: {bal_info['bonus_balance']})."
        )

    count = min(requested, affordable)
    cut_note = (
        f"\nCatatan: Jumlah dikurangi dari {requested} ke {count} menyesuaikan saldo/batas."
        if count < requested
        else ""
    )
    return per_image_cost, count, cut_note


def generate(
    session_token,
    model_name,
    prompt,
    negative_prompt,
    steps,
    guidance,
    width,
    height,
    seed,
    count,
    fix_faces,
    progress=gr.Progress(),
):
    user, tier_cfg, is_unlimited = get_user_context(session_token)
    username = user["username"]
    tier = user["tier"]
    is_admin = (user["role"] == "admin")

    if not model_name or model_name not in MODELS:
        raise gr.Error(f"Model tidak ditemukan di konfigurasi: {model_name}")

    if not is_model_allowed(tier, model_name, for_img2img=False):
        raise gr.Error(f"Model '{model_name}' tidak tersedia untuk tier {tier.upper()}.")

    if not prompt or not prompt.strip():
        raise gr.Error("Prompt tidak boleh kosong!")

    if width is None or height is None:
        raise gr.Error("Width dan Height harus diisi!")

    model_info = MODELS[model_name]

    # Paksa/validasi parameter sesuai hak akses tier di backend
    if not tier_cfg.get("allow_negative_edit", False):
        negative_prompt = DEFAULT_NEGATIVE

    if tier_cfg.get("allow_steps_edit", False):
        if steps is None:
            raise gr.Error("Steps harus diisi!")
        steps = max(1, int(steps))
        max_steps = int(tier_cfg.get("max_steps", 50))
        if steps > max_steps:
            raise gr.Error(f"Maksimal steps untuk tier {tier.upper()} adalah {max_steps}.")
    else:
        steps = int(model_info["default_steps"])

    if tier_cfg.get("allow_guidance_edit", False):
        if guidance is None:
            raise gr.Error("Guidance harus diisi!")
        guidance = float(guidance)
    else:
        guidance = float(model_info["default_guidance"])

    width = max(64, round(float(width) / 8) * 8)
    height = max(64, round(float(height) / 8) * 8)
    size_str = f"{int(width)}x{int(height)}"
    max_area = tier_cfg.get("max_area")
    if max_area is not None and (width * height) > int(max_area):
        raise gr.Error(f"Resolusi {width}×{height} melebihi batas tier {tier.upper()}.")

    base_seed = _parse_seed(seed) if tier_cfg.get("allow_seed_edit", False) else None
    fix_faces = bool(fix_faces and tier_cfg.get("allow_face_restore", False))

    requested = max(1, int(count)) if count is not None else 1
    max_count = int(tier_cfg.get("max_count", 1))
    if not is_unlimited and requested > max_count:
        raise gr.Error(f"Maksimal {max_count} gambar per klik untuk tier {tier.upper()}.")

    allow_lora = bool(tier_cfg.get("allow_lora", False))
    parsed, final_prompt = _prepare_prompt(prompt, negative_prompt, allow_lora=allow_lora)

    # Pra-cek saldo sebelum masuk antrean
    per_image_cost, count, cut_note = _validate_and_compute_txt2img_count(
        tier, tier_cfg, is_unlimited, username, model_name, steps, width, height, requested
    )

    ticket, started_immediately = _render_queue.enqueue(username, tier, "txt2img", model_name)
    try:
        if not started_immediately:
            while not ticket.turn_event.wait(timeout=1.0):
                pos, total = _render_queue.get_position(ticket)
                pos_label = f"#{pos}" if pos > 0 else "berikutnya"
                progress(0.0, desc=f"Menunggu antrean render (posisi {pos_label}/{total})...")
                yield [], (
                    f"Menunggu antrean render (posisi {pos_label} dari {total} antrean)...\n"
                    "Proses dimulai otomatis begitu giliran tiba. Kredit belum dipotong."
                )

            # Re-validasi sesi, tier, dan saldo terbaru saat giliran render tiba
            user, tier_cfg, is_unlimited = get_user_context(session_token)
            username = user["username"]
            tier = user["tier"]
            is_admin = (user["role"] == "admin")
            if not is_model_allowed(tier, model_name, for_img2img=False):
                raise gr.Error(f"Model '{model_name}' tidak lagi tersedia untuk tier {tier.upper()}.")
            if not is_unlimited and requested > int(tier_cfg.get("max_count", 1)):
                raise gr.Error(
                    f"Maksimal {int(tier_cfg.get('max_count', 1))} gambar per klik untuk tier {tier.upper()}."
                )
            per_image_cost, count, cut_note = _validate_and_compute_txt2img_count(
                tier, tier_cfg, is_unlimited, username, model_name, steps, width, height, requested
            )
            allow_lora = bool(tier_cfg.get("allow_lora", False))
            if not allow_lora:
                parsed.loras = []
            fix_faces = bool(fix_faces and tier_cfg.get("allow_face_restore", False))

        progress(0.05, desc="Menyiapkan model...")
        try:
            import torch

            pipe = load_pipeline(model_name, progress)
        except Exception:
            _logger.exception("Gagal memuat model untuk load_pipeline")
            raise gr.Error("Model belum dapat dimuat. Silakan coba lagi atau pilih model lain.") from None
        _sync_loras(pipe, parsed.loras)

        safe_model_name = _safe_filename_part(model_name)
        user_output_dir = ensure_user_output_dir(username)
        gallery_images = []
        MAX_GALLERY = 4

        lora_info = (
            f"\nLoRA: {', '.join(f'{n}:{w}' for n, w in parsed.loras)}"
            if (parsed.loras and allow_lora)
            else ""
        )
        wildcard_info = (
            f"\nWildcards: {', '.join(f'{n} -> {v}' for n, v in parsed.wildcards)}"
            if (parsed.wildcards and is_admin)
            else ""
        )
        truncate_warn = " [Prompt dipotong]" if parsed.truncated else ""
        last_info = ""

        for i in range(count):
            current_seed = (
                (base_seed + i) % (2**32)
                if base_seed is not None
                else torch.randint(0, 2**32, (1,)).item()
            )
            generator = torch.Generator(device="cpu").manual_seed(current_seed)

            progress((i + 0.1) / count, desc=f"Generating {i+1}/{count}...")

            charge_res = None
            if not is_unlimited:
                charge_res = charge_credits(
                    username,
                    per_image_cost,
                    tier=tier,
                    model=model_name,
                    size=size_str,
                    gen_time=0.0,
                )
                if not charge_res["ok"]:
                    yield gallery_images, "Saldo kredit habis, proses dihentikan."
                    return

            start = time.time()

            try:
                with torch.inference_mode():
                    image = pipe(
                        prompt=final_prompt,
                        negative_prompt=parsed.negative_prompt or DEFAULT_NEGATIVE,
                        num_inference_steps=steps,
                        guidance_scale=guidance,
                        width=width,
                        height=height,
                        generator=generator,
                    ).images[0]
            except Exception:
                _logger.exception("Gagal merender gambar")
                if not is_unlimited and charge_res is not None:
                    refund_credits(
                        username,
                        charge_res["charged_daily"],
                        charge_res["charged_bonus"],
                        tier=tier,
                        model=model_name,
                        size=size_str,
                        gen_time=0.0,
                    )
                gc.collect()
                raise gr.Error("Gambar gagal dibuat. Silakan coba lagi.") from None

            face_warn = ""
            if fix_faces:
                progress((i + 0.7) / count, desc=f"Memperbaiki wajah {i+1}/{count}...")
                try:
                    image = restore_face(image)
                except Exception:
                    _logger.exception("Gagal memulihkan wajah")
                    face_warn = "\nCatatan: Pemulihan wajah gagal."

            gen_time = time.time() - start

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{timestamp}_seed{current_seed}_{safe_model_name}.png"
            output_path = os.path.join(user_output_dir, filename)

            recipe = {
                "owner": username,
                "tier": tier,
                "mode": "txt2img",
                "model": model_name,
                "prompt": prompt,
                "prompt_parsed": parsed.main_prompt,
                "prompt_final": final_prompt,
                "negative_prompt": negative_prompt or DEFAULT_NEGATIVE,
                "negative_parsed": parsed.negative_prompt,
                "loras": parsed.loras,
                "wildcards": parsed.wildcards,
                "emphasis": parsed.emphasis,
                "token_count": parsed.token_count,
                "truncated": parsed.truncated,
                "steps": steps,
                "guidance_scale": guidance,
                "width": width,
                "height": height,
                "seed": current_seed,
            }
            png_meta = PngInfo()
            png_meta.add_text("celeste_recipe", json.dumps(recipe, ensure_ascii=False))

            try:
                image.save(output_path, pnginfo=png_meta)
            except Exception:
                _logger.exception("Gagal menyimpan hasil render")
                if not is_unlimited and charge_res is not None:
                    refund_credits(
                        username,
                        charge_res["charged_daily"],
                        charge_res["charged_bonus"],
                        tier=tier,
                        model=model_name,
                        size=size_str,
                        gen_time=0.0,
                    )
                gc.collect()
                raise gr.Error("Gambar berhasil dibuat, tetapi gagal disimpan. Silakan coba lagi.") from None

            if is_unlimited:
                record_unlimited_usage(username, tier=tier, gen_time=gen_time, size=size_str)
            else:
                record_gen_time(username, gen_time, tier=tier)

            gallery_images.append(image)
            if len(gallery_images) > MAX_GALLERY:
                gallery_images.pop(0)

            cost_line = _format_cost_line(username, tier, per_image_cost, charge_res, is_unlimited)
            location_line = f"Lokasi: {output_path}" if is_admin else f"Tersimpan di Riwayat Anda ({filename})"

            last_info = (
                f"Gambar {i+1}/{count} selesai dalam {gen_time:.1f} detik{truncate_warn}\n"
                f"Seed: {current_seed}\n"
                f"{cost_line}{lora_info}{wildcard_info}{face_warn}\n"
                f"{location_line}"
            )
            yield gallery_images, last_info
            gc.collect()

        if count == 1:
            yield gallery_images, f"{last_info}{cut_note}"
        else:
            if is_unlimited:
                summary_cost = "Mode Unlimited"
            else:
                rem = get_balances(username, tier=tier)
                summary_cost = (
                    f"Sisa saldo: {rem['balance']} "
                    f"(Harian: {rem['daily_balance']}/{rem['daily_quota']}, Bonus: {rem['bonus_balance']})"
                )
            summary_loc = f"Folder: {user_output_dir}" if is_admin else "Semua hasil tersimpan di tab Riwayat Karya."
            yield gallery_images, (
                f"Semua {count} gambar selesai dibuat. {summary_cost}{truncate_warn}\n"
                f"{summary_loc}{lora_info}{wildcard_info}{cut_note}"
            )
    finally:
        # Lepas referensi lokal sebelum tiket berikutnya atau worker idle bisa berjalan.
        pipe = None
        _render_queue.release_or_cancel(ticket)
        gc.collect()


def generate_img2img(
    session_token,
    model_name,
    input_image_path,
    prompt,
    negative_prompt,
    strength,
    steps,
    guidance,
    seed,
    progress=gr.Progress(),
):
    user, tier_cfg, is_unlimited = get_user_context(session_token)
    username = user["username"]
    tier = user["tier"]
    is_admin = (user["role"] == "admin")

    if not tier_cfg.get("allow_img2img", False):
        raise gr.Error("Fitur Image to Image hanya tersedia untuk tier Ultra dan Admin.")

    if not model_name or model_name not in MODELS:
        raise gr.Error(f"Model tidak ditemukan di konfigurasi: {model_name}")

    if not is_model_allowed(tier, model_name, for_img2img=True):
        raise gr.Error(f"Model '{model_name}' tidak tersedia untuk Image to Image di tier {tier.upper()}.")

    if input_image_path is None:
        raise gr.Error("Upload gambar dulu!")

    if not prompt or not prompt.strip():
        raise gr.Error("Prompt tidak boleh kosong!")

    if strength is None:
        raise gr.Error("Strength harus diisi!")

    strength = float(strength)
    if not (0.0 < strength <= 1.0):
        raise gr.Error("Strength harus berada di antara 0.01 dan 1.0!")

    model_info = MODELS[model_name]

    if not tier_cfg.get("allow_negative_edit", False):
        negative_prompt = DEFAULT_NEGATIVE

    if tier_cfg.get("allow_steps_edit", False):
        if steps is None:
            raise gr.Error("Steps harus diisi!")
        steps = max(1, int(steps))
        max_steps = int(tier_cfg.get("max_steps", 50))
        if steps > max_steps:
            raise gr.Error(f"Maksimal steps untuk tier {tier.upper()} adalah {max_steps}.")
    else:
        steps = int(model_info["default_steps"])

    if tier_cfg.get("allow_guidance_edit", False):
        if guidance is None:
            raise gr.Error("Guidance harus diisi!")
        guidance = float(guidance)
    else:
        guidance = float(model_info["default_guidance"])

    used_seed = _parse_seed(seed) if tier_cfg.get("allow_seed_edit", False) else None
    try:
        import torch

        if used_seed is None:
            used_seed = torch.randint(0, 2**32, (1,)).item()
    except Exception:
        _logger.exception("Gagal menyiapkan runtime img2img")
        raise gr.Error("Model belum dapat dimuat. Silakan coba lagi atau pilih model lain.") from None

    try:
        with Image.open(input_image_path) as img:
            init_image = img.convert("RGB")
    except Exception:
        _logger.exception("Gagal membuka gambar sumber")
        raise gr.Error("Gambar tidak dapat dibuka. Periksa file dan coba lagi.") from None

    init_image = _resize_for_img2img(init_image, model_info, max_area=tier_cfg.get("max_area"))
    target_w, target_h = init_image.size
    size_str = f"{int(target_w)}x{int(target_h)}"

    allow_lora = bool(tier_cfg.get("allow_lora", False))
    parsed, final_prompt = _prepare_prompt(prompt, negative_prompt, allow_lora=allow_lora)

    effective_steps = max(1, int(steps * strength))
    cost = estimate_cost(model_name, effective_steps, target_w, target_h, mode="img2img")
    max_per_run = int(tier_cfg.get("max_per_run", 40))

    if not is_unlimited:
        if cost > max_per_run:
            raise gr.Error(f"Biaya ({cost}) melebihi batas per klik tier {tier.upper()} ({max_per_run}).")
        bal_info = get_balances(username, tier=tier)
        if bal_info["balance"] < cost:
            raise gr.Error(
                f"Saldo kredit tidak cukup. Butuh {cost}, "
                f"saldo Anda {bal_info['balance']} (Harian: {bal_info['daily_balance']}, Bonus: {bal_info['bonus_balance']})."
            )

    ticket, started_immediately = _render_queue.enqueue(username, tier, "img2img", model_name)
    try:
        if not started_immediately:
            while not ticket.turn_event.wait(timeout=1.0):
                pos, total = _render_queue.get_position(ticket)
                pos_label = f"#{pos}" if pos > 0 else "berikutnya"
                progress(0.0, desc=f"Menunggu antrean render (posisi {pos_label}/{total})...")

            user, tier_cfg, is_unlimited = get_user_context(session_token)
            username = user["username"]
            tier = user["tier"]
            is_admin = (user["role"] == "admin")
            if not tier_cfg.get("allow_img2img", False):
                raise gr.Error("Fitur Image to Image tidak lagi tersedia untuk tier Anda.")
            if not is_model_allowed(tier, model_name, for_img2img=True):
                raise gr.Error(f"Model '{model_name}' tidak lagi tersedia untuk Image to Image di tier {tier.upper()}.")
            allow_lora = bool(tier_cfg.get("allow_lora", False))
            if not allow_lora:
                parsed.loras = []
            max_per_run = int(tier_cfg.get("max_per_run", 40))
            if not is_unlimited:
                if cost > max_per_run:
                    raise gr.Error(f"Biaya ({cost}) melebihi batas per klik tier {tier.upper()} ({max_per_run}).")
                bal_info = get_balances(username, tier=tier)
                if bal_info["balance"] < cost:
                    raise gr.Error(
                        f"Saldo kredit tidak cukup. Butuh {cost}, "
                        f"saldo Anda {bal_info['balance']} (Harian: {bal_info['daily_balance']}, Bonus: {bal_info['bonus_balance']})."
                    )

        progress(0.05, desc="Menyiapkan model img2img...")
        try:
            pipe = load_img2img_pipeline(model_name, progress)
        except Exception:
            _logger.exception("Gagal memuat model untuk load_img2img_pipeline")
            raise gr.Error("Model belum dapat dimuat. Silakan coba lagi atau pilih model lain.") from None
        _sync_loras(pipe, parsed.loras)

        generator = torch.Generator(device="cpu").manual_seed(used_seed)
        progress(0.30, desc="Mengubah gambar...")

        charge_res = None
        if not is_unlimited:
            charge_res = charge_credits(
                username,
                cost,
                tier=tier,
                model=model_name,
                size=size_str,
                gen_time=0.0,
            )
            if not charge_res["ok"]:
                raise gr.Error(
                    f"Saldo kredit tidak cukup. Butuh {cost}, saldo Anda {charge_res['balance']}."
                )

        start = time.time()

        try:
            with torch.inference_mode():
                result = pipe(
                    prompt=final_prompt,
                    negative_prompt=parsed.negative_prompt or DEFAULT_NEGATIVE,
                    image=init_image,
                    strength=strength,
                    num_inference_steps=steps,
                    guidance_scale=guidance,
                    generator=generator,
                ).images[0]
        except Exception:
            _logger.exception("Gagal menjalankan img2img")
            if not is_unlimited and charge_res is not None:
                refund_credits(
                    username,
                    charge_res["charged_daily"],
                    charge_res["charged_bonus"],
                    tier=tier,
                    model=model_name,
                    size=size_str,
                    gen_time=0.0,
                )
            gc.collect()
            raise gr.Error("Transformasi gambar gagal. Silakan coba lagi.") from None

        gen_time = time.time() - start

        progress(0.85, desc="Menyimpan hasil...")
        user_output_dir = ensure_user_output_dir(username)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_model_name = _safe_filename_part(model_name)
        filename = f"{timestamp}_img2img_seed{used_seed}_{safe_model_name}.png"
        output_path = os.path.join(user_output_dir, filename)

        recipe = {
            "owner": username,
            "tier": tier,
            "mode": "img2img",
            "model": model_name,
            "prompt": prompt,
            "prompt_parsed": parsed.main_prompt,
            "prompt_final": final_prompt,
            "negative_prompt": negative_prompt or DEFAULT_NEGATIVE,
            "negative_parsed": parsed.negative_prompt,
            "loras": parsed.loras,
            "wildcards": parsed.wildcards,
            "emphasis": parsed.emphasis,
            "token_count": parsed.token_count,
            "truncated": parsed.truncated,
            "strength": strength,
            "steps": steps,
            "guidance_scale": guidance,
            "width": result.width,
            "height": result.height,
            "seed": used_seed,
        }

        png_meta = PngInfo()
        png_meta.add_text("celeste_recipe", json.dumps(recipe, ensure_ascii=False))

        try:
            result.save(output_path, pnginfo=png_meta)
        except Exception:
            _logger.exception("Gagal menyimpan hasil img2img")
            if not is_unlimited and charge_res is not None:
                refund_credits(
                    username,
                    charge_res["charged_daily"],
                    charge_res["charged_bonus"],
                    tier=tier,
                    model=model_name,
                    size=size_str,
                    gen_time=0.0,
                )
            gc.collect()
            raise gr.Error("Gambar berhasil dibuat, tetapi gagal disimpan. Silakan coba lagi.") from None

        if is_unlimited:
            record_unlimited_usage(username, tier=tier, gen_time=gen_time, size=f"{int(result.width)}x{int(result.height)}")
        else:
            record_gen_time(username, gen_time, tier=tier)

        progress(1.0, desc="Selesai!")

        lora_info = (
            f"\nLoRA: {', '.join(f'{n}:{w}' for n, w in parsed.loras)}"
            if (parsed.loras and allow_lora)
            else ""
        )
        wildcard_info = (
            f"\nWildcards: {', '.join(f'{n} -> {v}' for n, v in parsed.wildcards)}"
            if (parsed.wildcards and is_admin)
            else ""
        )
        truncate_warn = " [Prompt dipotong]" if parsed.truncated else ""
        cost_line = _format_cost_line(username, tier, cost, charge_res, is_unlimited)
        location_line = f"Lokasi: {output_path}" if is_admin else f"Tersimpan di Riwayat Anda ({filename})"

        info_text = (
            f"Transformasi Image to Image selesai{truncate_warn}\n"
            f"Durasi: {gen_time:.1f} detik\n"
            f"Seed: {used_seed}\n"
            f"Model: {model_name}\n"
            f"Dimensi: {result.width}x{result.height}\n"
            f"{cost_line}{lora_info}{wildcard_info}\n"
            f"{location_line}"
        )

        return result, info_text
    finally:
        # Lepas referensi lokal sebelum tiket berikutnya atau worker idle bisa berjalan.
        pipe = None
        _render_queue.release_or_cancel(ticket)
        gc.collect()