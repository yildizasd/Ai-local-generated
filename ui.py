import html
import inspect
import logging
from datetime import datetime
import gradio as gr

from auth import (
    attach_session_to_vault,
    can_purchase_plan,
    get_browser_state_secret,
    get_session_user,
    get_user_context,
    get_user_record,
    has_admin,
    list_users_for_admin,
    list_vault_accounts,
    login_user,
    logout_all_vault_accounts,
    logout_user,
    logout_vault_account,
    register_user,
    register_user_and_login,
    require_admin as _require_admin,
    require_session,
    resolve_vault_boot,
    set_unlimited_mode,
    setup_first_admin,
    switch_vault_account,
    update_user_tier,
)
from billing import (
    cancel_subscription_checkout,
    confirm_subscription_checkout,
    format_rupiah,
    get_merchant_gateway_status,
    get_pending_checkout,
    get_trial_quote,
    initiate_subscription_checkout,
    list_all_invoices_for_admin,
    list_user_invoices,
    validate_merchant_bank_account,
)
from config import ASPECT_RATIOS, DEFAULT_NEGATIVE, DEFAULT_SETTINGS, MODELS
from discount_engine import (
    DISCOUNT_SLOTS,
    DISCOUNT_SLOT_META,
    DISCOUNT_TARGET_CHOICES,
    evaluate_discount,
    expand_target_slots,
    format_discount_value_short,
)
from credit_system import (
    adjust_daily_for_tier_change,
    all_users_usage_summary,
    MAX_ADMIN_TOPUP,
    deduct_credits_admin,
    estimate_cost,
    reset_balance,
    status_markdown,
    top_up,
    usage_summary,
)
from generator import generate, generate_img2img
from history import build_history_gallery, load_recipe_to_form, on_history_select
from numeric_input import parse_finite_number, parse_whole_number
from prompt_parser import get_token_html, parse_prompt
from recipe_io import load_recipe_from_image
from settings_store import (
    get_allowed_aspect_ratios,
    get_allowed_models,
    get_plan_quote,
    get_settings,
    get_subscription_discounts,
    get_subscription_plans,
    get_tier_config,
    get_trial_settings,
    is_checkout_otp_required,
    reset_settings_to_default,
    update_pricing_settings,
    update_registration_settings,
    update_subscription_discount,
    update_subscription_settings,
    update_tier_rules,
    update_trial_settings,
)
from account_dropdown import AccountDropdown, account_choices_update
from ui_theme import APP_CSS, APP_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS, format_status_html, render_empty_state_html, render_status_html

MODEL_NAMES = list(MODELS.keys())
SIZE_TIER_COUNT = 4
DEFAULT_SIZE_SLOT_LABELS = [
    "Tier 1 (default ≤ 512×512)",
    "Tier 2 (default ≤ 768×512)",
    "Tier 3 (default ≤ 768×768)",
    "Tier 4 (default ≤ 1024×1024)",
]
RESOLUTION_CAP_OPTIONS = [
    ("512×512 (maks. 262.144 px)", 512 * 512),
    ("512×768 / 768×512 (maks. 393.216 px)", 512 * 768),
    ("768×768 (maks. 589.824 px)", 768 * 768),
    ("832×832 (maks. 692.224 px)", 832 * 832),
    ("1024×1024 (maks. 1.048.576 px)", 1024 * 1024),
    ("Tanpa Batas", None),
]


# ═══════════════════════════════════════════════════════════════
# HELPER UI & AUTH
# ═══════════════════════════════════════════════════════════════

_logger = logging.getLogger(__name__)

def _area_to_label(max_area) -> str:
    if max_area in (None, 0, ""):
        return "Tanpa Batas"
    target = int(max_area)
    for label, area in RESOLUTION_CAP_OPTIONS:
        if area == target:
            return label
    finite = [(label, area) for label, area in RESOLUTION_CAP_OPTIONS if area is not None]
    return min(finite, key=lambda item: abs(item[1] - target))[0]


def _label_to_area(selected_label: str):
    for label, area in RESOLUTION_CAP_OPTIONS:
        if label == selected_label:
            return area
    return 512 * 512


def _format_iso_short(ts) -> str:
    if not ts:
        return "Permanen"
    try:
        return datetime.fromisoformat(str(ts)).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(ts)


def _format_users_table(users: list) -> list:
    rows = []
    for u in users:
        role = u.get("role", "user")
        tier = str(u.get("tier", "free")).upper()
        if role == "admin":
            exp_text = "Tanpa Batas"
        elif tier == "FREE":
            exp_text = "-"
        else:
            exp_text = _format_iso_short(u.get("tier_expires_at"))
        rows.append([
            u["username"],
            role,
            tier,
            exp_text,
            u.get("created_at", ""),
        ])
    return rows


def _get_non_admin_usernames(users: list) -> list:
    return [u["username"] for u in users if u.get("role") != "admin"]


def _extract_pricing_values(settings: dict) -> list:
    above_max = int(settings.get("above_max_cost", DEFAULT_SETTINGS["above_max_cost"]))
    i2i_mult = float(settings.get("img2img_cost_multiplier", DEFAULT_SETTINGS["img2img_cost_multiplier"]))

    default_tiers = DEFAULT_SETTINGS["size_tiers"]
    raw_tiers = settings.get("size_tiers", default_tiers)
    flat_tiers = []
    for i in range(SIZE_TIER_COUNT):
        pair = raw_tiers[i] if i < len(raw_tiers) else default_tiers[i]
        flat_tiers.extend([int(pair[0]), int(pair[1])])

    mult_map = settings.get("model_multipliers", {})
    mults = [float(mult_map.get(name, 1.0)) for name in MODEL_NAMES]
    return [above_max, i2i_mult] + flat_tiers + mults


def _default_pricing_values() -> list:
    return _extract_pricing_values(DEFAULT_SETTINGS)


def _extract_tier_rule_values(tier_name: str) -> list:
    cfg = get_tier_config(tier_name)
    valid_allowed = [m for m in cfg.get("allowed_models", []) if m in MODELS]
    return [
        int(cfg.get("daily_quota", 30)),
        int(cfg.get("max_per_run", 10)),
        _area_to_label(cfg.get("max_area")),
        int(cfg.get("max_steps", 25)),
        int(cfg.get("max_count", 1)),
        valid_allowed,
        bool(cfg.get("allow_face_restore", False)),
        bool(cfg.get("allow_img2img", False)),
        bool(cfg.get("allow_recipe_load", False)),
        bool(cfg.get("recipe_own_only", True)),
        bool(cfg.get("allow_negative_edit", False)),
        bool(cfg.get("allow_steps_edit", False)),
        bool(cfg.get("allow_guidance_edit", False)),
        bool(cfg.get("allow_seed_edit", False)),
        bool(cfg.get("allow_lora", False)),
        bool(cfg.get("allow_advanced_stats", False)),
    ]


def _blank_tier_rule_values() -> list:
    return [1, 1, RESOLUTION_CAP_OPTIONS[0][0], 1, 1, []] + [False] * 10


def _pick_default_size(model_name: str, allowed_aspects: list):
    info = MODELS[model_name]
    dw, dh = int(info["default_width"]), int(info["default_height"])
    for label, w, h in allowed_aspects:
        if w == dw and h == dh:
            return label, w, h
    return allowed_aspects[0]


def check_auth_boot():
    """Tentukan apakah layar awal menampilkan Setup Admin Pertama atau Login/Daftar."""
    if not has_admin():
        return (
            gr.update(visible=True),
            gr.update(visible=False),
            "**Konfigurasi Awal Diperlukan** — Belum terdapat akun Administrator. Buat akun Admin pertama Anda di bawah ini.",
            "",
        )

    settings = get_settings()
    reg_open = settings.get("allow_registration", True)
    default_tier = str(settings.get("default_user_tier", "free")).upper()
    reg_msg = (
        f"Pendaftaran akun baru dibuka. Akun baru otomatis memperoleh paket **{default_tier}**."
        if reg_open
        else "Pendaftaran akun baru saat ini **ditutup** oleh Administrator."
    )
    return (
        gr.update(visible=False),
        gr.update(visible=True),
        "Masuk menggunakan akun Anda untuk mengakses ruang kerja AI Studio.",
        reg_msg,
    )


def on_aspect_change(selected_label):
    for label, w, h in ASPECT_RATIOS:
        if label == selected_label:
            return w, h, f'<span class="ci-res-meta">Resolusi aktif: {w} &times; {h} px</span>'
    return 512, 512, '<span class="ci-res-meta">Resolusi aktif: 512 &times; 512 px</span>'


def update_parsed_preview(session_token, prompt, negative):
    if not session_token:
        return {}, ""
    try:
        parsed = parse_prompt(prompt, negative)
        return parsed.to_dict(), parsed.main_prompt
    except Exception:
        _logger.exception("Gagal memproses pratinjau prompt")
        return {"error": "Pratinjau prompt gagal dimuat. Silakan coba lagi."}, prompt


def update_model_info(session_token, model_name):
    if not session_token or not model_name or model_name not in MODELS:
        return ""
    info = MODELS[model_name]
    return (
        f"Type: {info['type']} | Scheduler: {info['scheduler']} | "
        f"Default: {info['default_steps']} steps, {info['default_guidance']} guidance"
    )


def on_model_change_for_user(session_token, model_name):
    if not session_token or not model_name or model_name not in MODELS:
        return (gr.update(),) * 6

    user, _, _ = get_user_context(session_token)
    info = MODELS[model_name]
    allowed_aspects = get_allowed_aspect_ratios(user["tier"])
    aspect_label, w, h = _pick_default_size(model_name, allowed_aspects)

    return (
        gr.update(value=info["default_steps"]),
        gr.update(value=info["default_guidance"]),
        gr.update(value=w),
        gr.update(value=h),
        gr.update(value=aspect_label),
        f'<span class="ci-res-meta">Resolusi aktif: {w} &times; {h} px</span>',
    )


def update_cost_preview(session_token, model_name, steps, width, height):
    if not session_token or not model_name or steps is None or width is None or height is None:
        return ""
    try:
        _, _, is_unlimited = get_user_context(session_token)
    except gr.Error:
        return ""
    if is_unlimited:
        return "Estimasi biaya: **0 kredit** (Mode Unlimited Admin)"
    try:
        steps, width, height = map(parse_whole_number, (steps, width, height))
    except ValueError:
        return ""
    c = estimate_cost(model_name, steps, width, height, mode="txt2img")
    return f"Estimasi biaya render: **{c} kredit** per gambar"


def update_img2img_cost_preview(session_token, model_name, steps, strength):
    if not session_token or not model_name or steps is None or strength is None:
        return ""
    try:
        _, _, is_unlimited = get_user_context(session_token)
    except gr.Error:
        return ""
    if is_unlimited:
        return "Estimasi biaya transformasi: **0 kredit** (Mode Unlimited Admin)"
    try:
        scaled_steps = parse_whole_number(steps) * parse_finite_number(strength)
        eff_steps = max(1, int(parse_finite_number(scaled_steps)))
    except ValueError:
        return ""
    c = estimate_cost(model_name, eff_steps, 512, 512, mode="img2img")
    return f"Estimasi biaya transformasi (basis 512×512): **~{c} kredit** (menyesuaikan dimensi gambar)"


def refresh_balance(session_token):
    if not session_token:
        return ""
    try:
        user, _, is_unlimited = get_user_context(session_token)
        return status_markdown(user["username"], tier=user["tier"], unlimited=is_unlimited)
    except gr.Error:
        return ""


def do_toggle_unlimited(session_token, enabled, model_name, steps, width, height, img2img_model, img2img_steps, strength):
    user = require_session(session_token)
    actual = set_unlimited_mode(session_token, bool(enabled))
    header = _format_header(user["username"], user["role"], user["tier"], actual, user.get("tier_expires_at"))
    balance = status_markdown(user["username"], tier=user["tier"], unlimited=actual)
    cost = update_cost_preview(session_token, model_name, steps, width, height)
    i2i_cost = update_img2img_cost_preview(session_token, img2img_model, img2img_steps, strength)
    return header, balance, cost, i2i_cost


def _resolve_target_user(session_token, target_username):
    admin = _require_admin(session_token)
    target = (target_username or "").strip().lower()
    record = get_user_record(target)
    if not record:
        raise gr.Error("Pilih akun yang tersedia terlebih dahulu.", print_exception=False)
    tier = "admin" if record["role"] == "admin" else record["tier"]
    return admin, target, tier


def do_admin_topup(session_token, target_username, amount):
    admin, target, tier = _resolve_target_user(session_token, target_username)
    try:
        amt = parse_whole_number(amount)
        if not 1 <= amt <= MAX_ADMIN_TOPUP:
            raise ValueError(f"Jumlah top-up harus di antara 1 dan {MAX_ADMIN_TOPUP:,} kredit.")
    except ValueError as e:
        gr.Warning(str(e))
        return (
            status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]),
            render_status_html("warn", str(e)),
        )
    new_bal = top_up(target, amt, tier=tier, session_token=session_token)
    msg = f"**Berhasil:** Kredit akun **{target}** ditambah +{amt} (total saldo: **{new_bal}**)."
    gr.Info(f"Kredit {target} ditambah +{amt}.")
    return status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]), format_status_html(msg)


def do_admin_deduct(session_token, target_username, amount):
    admin, target, tier = _resolve_target_user(session_token, target_username)
    if amount is None or str(amount).strip() == "":
        gr.Warning("Jumlah kredit harus lebih dari 0.")
        return (
            status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]),
            format_status_html("**Gagal:** Jumlah pengurangan kredit harus lebih dari 0."),
        )
    try:
        amt = parse_whole_number(amount)
    except ValueError:
        gr.Warning("Jumlah kredit harus berupa angka bulat.")
        return (
            status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]),
            format_status_html("**Gagal:** Jumlah pengurangan kredit harus berupa angka bulat."),
        )
    if amt <= 0:
        gr.Warning("Jumlah kredit harus lebih dari 0.")
        return (
            status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]),
            format_status_html("**Gagal:** Jumlah pengurangan kredit harus lebih dari 0."),
        )
    res = deduct_credits_admin(target, amt, tier=tier, session_token=session_token)
    if not res.get("ok"):
        gr.Warning(res["reason"])
        return (
            status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]),
            format_status_html(f"**Gagal:** {res['reason']}"),
        )
    msg = (
        f"**Berhasil:** Kredit akun **{target}** dikurangi -{res['total_deducted']} "
        f"(Bonus: -{res['deducted_bonus']}, Harian: -{res['deducted_daily']}) "
        f"→ total saldo: **{res['balance']}**."
    )
    gr.Info(f"Kredit {target} dikurangi -{res['total_deducted']}.")
    return status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]), format_status_html(msg)


def do_admin_reset(session_token, target_username):
    admin, target, tier = _resolve_target_user(session_token, target_username)
    new_bal = reset_balance(target, tier=tier, session_token=session_token)
    msg = f"**Berhasil:** Kuota harian akun **{target}** telah direset (total saldo: **{new_bal}**)."
    gr.Info(f"Kuota harian {target} direset.")
    return status_markdown(admin["username"], tier=admin["tier"], unlimited=admin["unlimited_mode"]), format_status_html(msg)


def do_admin_stats(session_token):
    admin = require_session(session_token)
    if admin["role"] != "admin":
        raise gr.Error("Akses ditolak: khusus Admin.")

    users = list_users_for_admin(session_token)
    tier_map = {u["username"]: u["tier"] for u in users}
    summaries = all_users_usage_summary(tier_map)
    if not summaries:
        return render_status_html("info", "Belum ada data pengguna.")

    lines = ["**Ringkasan Penggunaan Seluruh Akun**"]
    for s in summaries:
        lines.append(
            f"\n**{s['username']}** (`{s['tier'].upper()}`) — "
            f"Total: **{s['balance']}** (Harian: **{s['daily_balance']}/{s['daily_quota']}**, "
            f"Bonus: **{s['bonus_balance']}**) | Hari ini: {s['used_today']}/{s['daily_quota']} | "
            f"Total terpakai: {s['total_spent']} | Gambar: {s['images']} "
            f"(unlimited: {s['unlimited_images']}) | Rata-rata: {s['avg_time']:.0f} dtk"
        )
        if s["by_model"]:
            model_str = ", ".join(f"{m}: {c} kr" for m, c in s["by_model"].items())
            lines.append(f"- Per model: {model_str}")
        if s["by_size"]:
            size_str = ", ".join(f"{sz}: {n}" for sz, n in s["by_size"].items())
            lines.append(f"- Per ukuran: {size_str}")
    return render_status_html("info", "\n".join(lines))


def do_user_stats(session_token):
    user, tier_cfg, _ = get_user_context(session_token)
    s = usage_summary(user["username"], tier=user["tier"])
    lines = [
        f"**Tier aktif:** {s['tier'].upper()}",
        f"**Total kredit tersisa:** {s['balance']}",
        f"**Kantong harian:** {s['daily_balance']}/{s['daily_quota']}",
        f"**Kantong bonus:** {s['bonus_balance']}",
        f"**Terpakai hari ini:** {s['used_today']}/{s['daily_quota']}",
        f"**Total gambar dibuat:** {s['images']}",
    ]
    if tier_cfg.get("allow_advanced_stats", False) and s["by_model"]:
        lines.append("")
        lines.append("**Penggunaan kredit per model (akun Anda):**")
        for m, c in s["by_model"].items():
            lines.append(f"- {m}: {c} kredit")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════
# HANDLER PANEL ADMIN (TAHAP 2)
# ═══════════════════════════════════════════════════════════════

def do_refresh_admin_users(session_token, current_topup_target):
    _require_admin(session_token)
    users = list_users_for_admin(session_token)
    all_usernames = [u["username"] for u in users]
    non_admin_users = _get_non_admin_usernames(users)

    next_tier_target = non_admin_users[0] if non_admin_users else None
    msg = f"Daftar akun diperbarui: {len(users)} total akun ({len(non_admin_users)} akun non-admin)."
    if not non_admin_users:
        msg += " Belum ada akun pengguna non-admin yang dapat diubah paketnya."
    return (
        _format_users_table(users),
        gr.update(choices=non_admin_users, value=next_tier_target),
        account_choices_update(all_usernames, current_topup_target),
        render_status_html("info", msg),
    )


def _parse_admin_duration(duration_label) -> int | None:
    text = str(duration_label or "Permanen").strip().lower()
    if "7" in text:
        return 7
    if "30" in text:
        return 30
    return None


def do_update_user_tier(session_token, target_username, new_tier, adjust_bal_flag, duration_label="Permanen"):
    _require_admin(session_token)
    if not target_username:
        gr.Warning("Pilih akun pengguna terlebih dahulu.")
        return format_status_html("**Perhatian:** Pilih akun pengguna terlebih dahulu (atau belum ada akun selain Admin)."), gr.update(), gr.update()

    old_rec = get_user_record(target_username)
    if not old_rec:
        message = "Pilihan akun sudah tidak tersedia. Silakan pilih kembali."
        gr.Warning(message)
        return format_status_html(f"**Gagal:** {message}"), gr.update(), gr.update(value=None)
    old_tier = "admin" if old_rec["role"] == "admin" else old_rec["tier"]

    days = _parse_admin_duration(duration_label)
    ok, msg = update_user_tier(session_token, target_username, new_tier, duration_days=days)
    if not ok:
        gr.Warning(msg)
        return format_status_html(f"**Gagal:** {msg}"), gr.update(), gr.update()

    if adjust_bal_flag:
        res = adjust_daily_for_tier_change(target_username, old_tier, new_tier)
        if res["mode"] == "rollover":
            msg += f" Kuota harian disinkronkan (**{res['daily_balance']}**, bonus: **{res['bonus_balance']}**)."
        elif res["delta"] != 0:
            sign = "+" if res["delta"] > 0 else ""
            msg += (
                f" Kuota harian disesuaikan ({sign}{res['delta']}) menjadi "
                f"**{res['daily_balance']}** (saldo bonus tetap: **{res['bonus_balance']}**)."
            )
        else:
            msg += f" Kuota harian tetap (**{res['daily_balance']}**, bonus: **{res['bonus_balance']}**)."

    users = list_users_for_admin(session_token)
    non_admin_users = _get_non_admin_usernames(users)
    keep_target = target_username if target_username in non_admin_users else None
    gr.Info(f"Tier akun {target_username} diperbarui.")
    return (
        format_status_html(f"**Berhasil:** {msg}"),
        _format_users_table(users),
        gr.update(choices=non_admin_users, value=keep_target),
    )


def do_save_registration_settings(session_token, allow_reg, default_tier):
    _require_admin(session_token)
    try:
        saved = update_registration_settings(bool(allow_reg), default_tier)
    except ValueError as e:
        gr.Warning(str(e))
        return format_status_html(f"**Gagal:** {e}")
    status_str = "DIBUKA" if saved["allow_registration"] else "DITUTUP"
    gr.Info("Pengaturan pendaftaran berhasil disimpan.")
    return format_status_html(
        f"**Berhasil disimpan** — Status pendaftaran: **{status_str}** | "
        f"Tier awal akun baru: **{saved['default_user_tier'].upper()}**."
    )


def do_save_pricing_settings(session_token, above_max_cost, img2img_mult, *rest):
    _require_admin(session_token)
    n_tier_vals = SIZE_TIER_COUNT * 2
    n_models = len(MODEL_NAMES)

    raw_tiers = rest[:n_tier_vals]
    raw_mults = rest[n_tier_vals:n_tier_vals + n_models]
    m_name, m_steps, m_w, m_h, i_name, i_steps, i_strength = rest[n_tier_vals + n_models:]

    noop_len = 2 + n_tier_vals + n_models
    try:
        size_tiers = [
            [raw_tiers[i * 2], raw_tiers[i * 2 + 1]]
            for i in range(SIZE_TIER_COUNT)
        ]
        model_multipliers = {
            MODEL_NAMES[i]: raw_mults[i]
            for i in range(n_models)
        }
        saved = update_pricing_settings(
            size_tiers=size_tiers,
            above_max_cost=above_max_cost,
            img2img_cost_multiplier=img2img_mult,
            model_multipliers=model_multipliers,
            session_token=session_token,
        )
    except (TypeError, ValueError):
        _logger.exception("Validasi pengaturan harga kredit gagal")
        gr.Warning("Periksa luas resolusi, biaya kredit, dan multiplier.")
        return [format_status_html("**Gagal:** Periksa luas resolusi, biaya kredit, dan multiplier."), gr.update(), gr.update()] + [gr.update()] * noop_len

    cost_md = update_cost_preview(session_token, m_name, m_steps, m_w, m_h)
    i2i_cost_md = update_img2img_cost_preview(session_token, i_name, i_steps, i_strength)
    gr.Info("Konfigurasi harga kredit disimpan.")
    return [
        format_status_html("**Berhasil:** Konfigurasi harga kredit, tier ukuran, dan multiplier model disimpan."),
        cost_md,
        i2i_cost_md,
    ] + _extract_pricing_values(saved)


def do_load_tier_rules(session_token, tier_name):
    _require_admin(session_token)
    tier = str(tier_name or "free").strip().lower()
    if tier not in ("free", "pro", "ultra"):
        gr.Warning("Tier tidak valid.")
        return _extract_tier_rule_values("free") + [format_status_html("**Gagal:** Tier tidak valid.")]
    return _extract_tier_rule_values(tier) + [format_status_html(f"Memuat konfigurasi aturan untuk tier **{tier.upper()}**.")]


def do_save_tier_rules(
    session_token,
    tier_name,
    daily_quota,
    max_per_run,
    max_area_label,
    max_steps,
    max_count,
    allowed_models,
    allow_face_restore,
    allow_img2img,
    allow_recipe_load,
    recipe_own_only,
    allow_negative_edit,
    allow_steps_edit,
    allow_guidance_edit,
    allow_seed_edit,
    allow_lora,
    allow_advanced_stats,
):
    _require_admin(session_token)
    tier = str(tier_name or "free").strip().lower()
    try:
        update_tier_rules(
            tier,
            {
                "daily_quota": daily_quota,
                "max_per_run": max_per_run,
                "max_area": _label_to_area(max_area_label),
                "max_steps": max_steps,
                "max_count": max_count,
                "allowed_models": allowed_models or [],
                "allow_face_restore": allow_face_restore,
                "allow_img2img": allow_img2img,
                "allow_recipe_load": allow_recipe_load,
                "recipe_own_only": recipe_own_only,
                "allow_negative_edit": allow_negative_edit,
                "allow_steps_edit": allow_steps_edit,
                "allow_guidance_edit": allow_guidance_edit,
                "allow_seed_edit": allow_seed_edit,
                "allow_lora": allow_lora,
                "allow_advanced_stats": allow_advanced_stats,
            },
            session_token=session_token,
        )
    except (TypeError, ValueError):
        _logger.exception("Validasi pengaturan aturan tier gagal")
        gr.Warning("Periksa kuota, batas penggunaan, dan model yang dipilih.")
        return format_status_html("**Gagal:** Periksa kuota, batas penggunaan, dan model yang dipilih.")
    gr.Info(f"Aturan tier {tier.upper()} berhasil disimpan.")
    return format_status_html(f"**Berhasil:** Aturan tier **{tier.upper()}** disimpan dan langsung berlaku pada permintaan berikutnya.")


def do_reset_all_settings(
    session_token,
    m_name, m_steps, m_w, m_h,
    i_name, i_steps, i_strength,
    selected_tier,
):
    _require_admin(session_token)
    settings = reset_settings_to_default(session_token=session_token)
    tier = str(selected_tier or "free").lower()
    if tier not in ("free", "pro", "ultra"):
        tier = "free"

    cost_md = update_cost_preview(session_token, m_name, m_steps, m_w, m_h)
    i2i_cost_md = update_img2img_cost_preview(session_token, i_name, i_steps, i_strength)
    done_html = render_status_html("success", "Seluruh pengaturan aplikasi telah dikembalikan ke nilai default.")
    gr.Info("Seluruh pengaturan aplikasi telah dikembalikan ke nilai default.")
    return (
        [
            done_html,
            "",
            "",
            "",
            cost_md,
            i2i_cost_md,
            bool(settings.get("allow_registration", True)),
            str(settings.get("default_user_tier", "free")),
            _render_plans_html(),
        ]
        + _extract_pricing_values(settings)
        + _extract_tier_rule_values(tier)
        + _extract_sub_plan_values(settings)
        + [
            _format_admin_tax_info_md(),
            gr.update(value=_checkout_btn_label()),
            _format_discount_table_rows(),
            done_html,
            False,
            gr.update(interactive=False, value="Kembalikan Seluruh Pengaturan ke Default"),
        ]
        + _extract_trial_values(settings) + [""]
    )


def _history_empty_html(gallery_data, keyword: str = "") -> str:
    if gallery_data:
        return ""
    if str(keyword or "").strip():
        return render_empty_state_html(
            "Tidak ada gambar yang cocok dengan filter",
            "Ubah atau kosongkan kata kunci pencarian untuk menampilkan seluruh riwayat karya Anda.",
        )
    return render_empty_state_html(
        "Belum ada gambar pada riwayat",
        "Buat gambar pertama Anda di tab Studio Generate — hasilnya akan muncul otomatis di sini.",
    )


def _invoices_empty_html(rows, is_admin: bool = False) -> str:
    if rows:
        return ""
    if is_admin:
        return render_empty_state_html(
            "Belum ada transaksi langganan tercatat",
            "Seluruh invoice pembelian paket PRO atau ULTRA dari pengguna akan muncul di sini.",
        )
    return render_empty_state_html(
        "Belum ada riwayat transaksi langganan",
        "Transaksi pembelian paket PRO atau ULTRA Anda akan tampil di tabel ini.",
    )


def _sync_app_empty_states(session_token: str, history_kw: str = ""):
    if not session_token:
        return "", "", ""
    try:
        user = require_session(session_token)
    except Exception:
        return "", "", ""
    gallery_data, _ = build_history_gallery(session_token, history_kw)
    hist_e = _history_empty_html(gallery_data, history_kw)
    is_admin = (user.get("role") == "admin")
    if is_admin:
        rep = list_all_invoices_for_admin(session_token)
        return hist_e, "", _invoices_empty_html(rep.get("invoices", []), is_admin=True)
    invs = list_user_invoices(session_token)
    return hist_e, _invoices_empty_html(invs, is_admin=False), ""


def do_refresh_history(session_token, keyword):
    gallery_data, status_txt = build_history_gallery(session_token, keyword)
    return gallery_data, status_txt, _history_empty_html(gallery_data, keyword)


def do_fill_form_from_history(session_token, recipe_dict):
    if recipe_dict is None:
        gr.Warning("Pilih salah satu gambar pada galeri riwayat terlebih dahulu.")
        return [gr.update() for _ in range(8)] + ["Pilih salah satu gambar pada galeri riwayat terlebih dahulu.", gr.update()]
    vals = load_recipe_to_form(session_token, recipe_dict)
    gr.Info("Pengaturan gambar dimuat ke tab Studio Generate.")
    return [
        gr.update(value=vals[0]),
        gr.update(value=vals[1]),
        gr.update(value=vals[2]),
        gr.update(value=vals[3]),
        gr.update(value=vals[4]),
        gr.update(value=vals[5]),
        gr.update(value=vals[6]),
        gr.update(value=vals[7]),
        vals[8],
        gr.update(selected="tab_generate"),
    ]


def _format_header(username: str, role: str, tier: str, unlimited: bool, tier_expires_at=None) -> str:
    badge = "ADMIN" if role == "admin" else tier.upper()
    extra = ""
    if unlimited:
        extra = " &bull; Mode Unlimited"
    elif role != "admin" and tier.lower() != "free" and tier_expires_at:
        extra = f" &bull; Aktif s/d {str(tier_expires_at)[:10]}"
    return f"Akun: **{username}** &bull; Paket: `{badge}`{extra}"


LOAD_TAB_USER_APP_JS = (
    "(vid, _pref) => [vid, (function(){"
    "try { return sessionStorage.getItem('ci_tab_user_app') || ''; }"
    "catch(e) { return ''; }"
    "})()]"
)
SAVE_TAB_USER_APP_JS = (
    "(uname) => {"
    "try { if (uname) sessionStorage.setItem('ci_tab_user_app', uname);"
    "else sessionStorage.removeItem('ci_tab_user_app'); } catch(e) {}"
    "}"
)


def _build_switcher_updates(vault_id: str, active_username: str):
    accounts = list_vault_accounts(vault_id)
    choices = [(a["label"], a["username"]) for a in accounts]
    selected = active_username if any(a["username"] == active_username for a in accounts) else None
    return (
        gr.update(choices=choices, value=selected),
        gr.update(visible=(len(accounts) > 1)),
    )


def _build_enter_app_updates(vault_id: str, session_token: str) -> tuple:
    user, tier_cfg, is_unlimited = get_user_context(session_token)
    username = user["username"]
    role = user["role"]
    tier = user["tier"]
    is_admin = (role == "admin")

    allowed_models = get_allowed_models(tier, for_img2img=False)
    default_model = allowed_models[0]
    allowed_aspects = get_allowed_aspect_ratios(tier)
    aspect_label, def_w, def_h = _pick_default_size(default_model, allowed_aspects)

    info = MODELS[default_model]
    max_steps = int(tier_cfg.get("max_steps", 50))
    def_steps = min(int(info["default_steps"]), max_steps)
    def_guidance = float(info["default_guidance"])
    max_count = int(tier_cfg.get("max_count", 1))

    allowed_img2img = get_allowed_models(tier, for_img2img=True)
    def_i2i_model = allowed_img2img[0] if allowed_img2img else None
    def_i2i_steps = min(int(MODELS[def_i2i_model]["default_steps"]), max_steps) if def_i2i_model else 25
    def_i2i_guidance = float(MODELS[def_i2i_model]["default_guidance"]) if def_i2i_model else 7.0

    gallery_data, hist_status = build_history_gallery(session_token, "")
    header = _format_header(username, role, tier, is_unlimited, user.get("tier_expires_at"))
    bal_md = status_markdown(username, tier=tier, unlimited=is_unlimited)
    cost_md = update_cost_preview(session_token, default_model, def_steps, def_w, def_h)
    i2i_cost_md = (
        update_img2img_cost_preview(session_token, def_i2i_model, def_i2i_steps, 0.7)
        if def_i2i_model
        else ""
    )
    model_info_text = update_model_info(session_token, default_model) if tier_cfg.get("allow_model_info", False) else ""

    if is_admin:
        settings = get_settings()
        admin_users = list_users_for_admin(session_token)
        all_users = [u["username"] for u in admin_users]
        non_admin_users = _get_non_admin_usernames(admin_users)
        admin_panel_vals = (
            _format_users_table(admin_users),
            gr.update(choices=non_admin_users, value=(non_admin_users[0] if non_admin_users else None)),
            "",
            bool(settings.get("allow_registration", True)),
            str(settings.get("default_user_tier", "free")),
            "",
            "",
            "",
            "free",
            *_extract_pricing_values(settings),
            *_extract_tier_rule_values("free"),
        )
    else:
        all_users = []
        admin_panel_vals = (
            [],
            gr.update(choices=[], value=None),
            "",
            False,
            "free",
            "",
            "",
            "",
            "free",
            *_default_pricing_values(),
            *_blank_tier_rule_values(),
        )

    base_vals = (
        session_token,                                                              # 0  session_token_state
        gr.update(visible=False),                                                   # 1  auth_view
        gr.update(visible=True),                                                    # 2  app_view
        header,                                                                     # 3  user_header_md
        gr.update(visible=is_admin, value=is_unlimited),                            # 4  admin_unlimited_toggle
        gr.update(choices=allowed_models, value=default_model),                     # 5  model_dropdown
        gr.update(visible=bool(tier_cfg.get("allow_model_info")), value=model_info_text),  # 6 model_info
        bal_md,                                                                     # 7  balance_display
        cost_md,                                                                    # 8  cost_preview
        gr.update(visible=is_admin),                                                # 9  admin_credit_accordion
        account_choices_update(all_users, username if is_admin else None),       # 10 topup_target_user
        gr.update(visible=not is_admin),                                            # 11 user_stats_accordion
        "",                                                                         # 12 user_stats_md
        gr.update(visible=bool(tier_cfg.get("allow_recipe_load"))),                 # 13 recipe_accordion
        gr.update(visible=bool(tier_cfg.get("allow_negative_edit"))),               # 14 negative_group
        gr.update(value=DEFAULT_NEGATIVE),                                          # 15 negative_box
        gr.update(visible=bool(tier_cfg.get("allow_parsed_preview"))),              # 16 parsed_accordion
        gr.update(visible=bool(tier_cfg.get("allow_steps_edit")), maximum=max_steps, value=def_steps),  # 17 steps_slider
        gr.update(visible=bool(tier_cfg.get("allow_guidance_edit")), value=def_guidance),               # 18 guidance_slider
        gr.update(choices=[lbl for lbl, _, _ in allowed_aspects], value=aspect_label),                  # 19 aspect_dropdown
        f'<span class="ci-res-meta">Resolusi aktif: {def_w} &times; {def_h} px</span>',                 # 20 resolution_preview
        gr.update(visible=is_admin, value=def_w),                                   # 21 width_slider
        gr.update(visible=is_admin, value=def_h),                                   # 22 height_slider
        gr.update(visible=bool(tier_cfg.get("allow_seed_edit")), value=-1),         # 23 seed_box
        gr.update(visible=(max_count > 1), maximum=max(2, max_count), value=1),     # 24 count_slider
        gr.update(visible=bool(tier_cfg.get("allow_face_restore")), value=False),   # 25 fix_faces_checkbox
        get_token_html(""),                                                         # 26 prompt_token_display
        get_token_html(DEFAULT_NEGATIVE),                                           # 27 negative_token_display
        gallery_data,                                                               # 28 history_gallery
        hist_status,                                                                # 29 history_status
        gr.update(visible=bool(tier_cfg.get("allow_recipe_load"))),                 # 30 load_to_form_btn
        gr.update(visible=bool(tier_cfg.get("allow_img2img"))),                     # 31 tab_img2img
        gr.update(choices=allowed_img2img, value=def_i2i_model),                    # 32 img2img_model
        gr.update(maximum=max_steps, value=def_i2i_steps),                          # 33 img2img_steps
        gr.update(interactive=bool(tier_cfg.get("allow_guidance_edit")), value=def_i2i_guidance),  # 34 img2img_guidance
        i2i_cost_md,                                                                # 35 img2img_cost_preview
        None,                                                                       # 36 output_gallery
        "",                                                                         # 37 output_info
        None,                                                                       # 38 img2img_output
        "",                                                                         # 39 img2img_info
        None,                                                                       # 40 selected_recipe_state
        "",                                                                         # 41 history_info
        gr.update(selected="tab_generate"),                                         # 42 main_tabs
        gr.update(visible=is_admin),                                                # 43 tab_admin
    )
    switcher_dd_upd, logout_all_upd = _build_switcher_updates(vault_id, username)
    multi_acc_vals = (
        vault_id,                    # vault_id_state
        switcher_dd_upd,             # account_switcher_dd
        logout_all_upd,              # logout_all_btn
        gr.update(visible=False),    # add_account_panel
        False,                       # add_acc_open_state
        username,                    # tab_active_user_box
        "",                          # usage_md
    )
    return base_vals + admin_panel_vals + multi_acc_vals


def _build_logout_updates(vault_id: str = "") -> tuple:
    base_vals = (
        "",                                     # 0  session_token_state
        gr.update(visible=True),                # 1  auth_view
        gr.update(visible=False),               # 2  app_view
        "",                                     # 3  user_header_md
        gr.update(visible=False, value=False),  # 4  admin_unlimited_toggle
        gr.update(),                            # 5  model_dropdown
        gr.update(visible=False, value=""),     # 6  model_info
        "",                                     # 7  balance_display
        "",                                     # 8  cost_preview
        gr.update(visible=False),               # 9  admin_credit_accordion
        gr.update(choices=[], value=None),      # 10 topup_target_user
        gr.update(visible=False),               # 11 user_stats_accordion
        "",                                     # 12 user_stats_md
        gr.update(visible=False),               # 13 recipe_accordion
        gr.update(visible=False),               # 14 negative_group
        gr.update(value=DEFAULT_NEGATIVE),      # 15 negative_box
        gr.update(visible=False),               # 16 parsed_accordion
        gr.update(visible=False),               # 17 steps_slider
        gr.update(visible=False),               # 18 guidance_slider
        gr.update(),                            # 19 aspect_dropdown
        "",                                     # 20 resolution_preview
        gr.update(visible=False),               # 21 width_slider
        gr.update(visible=False),               # 22 height_slider
        gr.update(visible=False),               # 23 seed_box
        gr.update(visible=False),               # 24 count_slider
        gr.update(visible=False, value=False),  # 25 fix_faces_checkbox
        "",                                     # 26 prompt_token_display
        "",                                     # 27 negative_token_display
        [],                                     # 28 history_gallery
        "",                                     # 29 history_status
        gr.update(visible=False),               # 30 load_to_form_btn
        gr.update(visible=False),               # 31 tab_img2img
        gr.update(),                            # 32 img2img_model
        gr.update(),                            # 33 img2img_steps
        gr.update(),                            # 34 img2img_guidance
        "",                                     # 35 img2img_cost_preview
        None,                                   # 36 output_gallery
        "",                                     # 37 output_info
        None,                                   # 38 img2img_output
        "",                                     # 39 img2img_info
        None,                                   # 40 selected_recipe_state
        "",                                     # 41 history_info
        gr.update(selected="tab_generate"),     # 42 main_tabs
        gr.update(visible=False),               # 43 tab_admin
    )
    blank_admin = (
        [],
        gr.update(choices=[], value=None),
        "",
        False,
        "free",
        "",
        "",
        "",
        "free",
        *_default_pricing_values(),
        *_blank_tier_rule_values(),
    )
    blank_multi_acc = (
        vault_id,
        gr.update(choices=[], value=None),
        gr.update(visible=False),
        gr.update(visible=False),
        False,
        "",
        "",
    )
    return base_vals + blank_admin + blank_multi_acc


def _no_change_view() -> tuple:
    return (gr.update(),) * len(session_outputs)


def handle_setup(vault_id, username, password, confirm):
    ok, msg, token = setup_first_admin(username, password, confirm)
    if not ok:
        gr.Warning(msg)
        return _no_change_view() + (format_status_html(f"**Gagal:** {msg}"), gr.update(), gr.update())
    try:
        new_vid = attach_session_to_vault(vault_id, token, portal="app")
        gr.Info("Akun Administrator berhasil dibuat.")
        return _build_enter_app_updates(new_vid, token) + ("", "", "")
    except Exception:
        _logger.exception("Gagal membuka tampilan setelah membuat admin")
        logout_user(token)
        gr.Warning("Tampilan gagal dimuat. Silakan coba lagi.")
        return _no_change_view() + (
            format_status_html("**Gagal memuat tampilan.** Silakan coba lagi."),
            gr.update(),
            gr.update(),
        )


def handle_login(vault_id, username, password):
    ok, msg, token = login_user(username, password)
    if not ok:
        gr.Warning(msg)
        return _no_change_view() + (format_status_html(f"**Gagal:** {msg}"), "")
    try:
        new_vid = attach_session_to_vault(vault_id, token, portal="app")
        return _build_enter_app_updates(new_vid, token) + ("", "")
    except Exception:
        _logger.exception("Gagal membuka tampilan setelah login")
        logout_user(token)
        gr.Warning("Tampilan gagal dimuat. Silakan coba lagi.")
        return _no_change_view() + (
            format_status_html("**Gagal memuat tampilan.** Silakan coba lagi."),
            "",
        )


def handle_register(username, password, confirm):
    ok, msg = register_user(username, password, confirm)
    if not ok:
        gr.Warning(msg)
        return format_status_html(f"**Gagal:** {msg}"), gr.update(), gr.update(), gr.update()
    gr.Info("Akun baru berhasil dibuat.")
    return format_status_html(f"**Berhasil:** {msg}"), "", "", ""


def _format_add_reg_info_md(session_token: str) -> str:
    settings = get_settings()
    allow_reg = bool(settings.get("allow_registration", True))
    default_tier = str(settings.get("default_user_tier", "free")).upper()
    actor = get_session_user(session_token)
    if allow_reg:
        return (
            f"Pendaftaran akun baru **terbuka** (paket awal: `{default_tier}`). "
            "Akun baru otomatis ditambahkan ke dropdown **Akun Aktif** tanpa mengeluarkan sesi saat ini."
        )
    if actor and actor.get("role") == "admin":
        return (
            f"Pendaftaran publik sedang **ditutup**, namun sebagai **Administrator** "
            f"Anda tetap dapat mendaftarkan akun baru secara privat (paket awal: `{default_tier}`)."
        )
    return "Pendaftaran akun baru sedang **ditutup** oleh Administrator."


def handle_toggle_add_account(vault_id, session_token, is_open):
    next_open = not bool(is_open)
    active_user = get_session_user(session_token)
    active_uname = active_user["username"] if active_user else ""
    switcher_upd, logout_all_upd = _build_switcher_updates(vault_id, active_uname)
    return (
        gr.update(visible=next_open),
        next_open,
        switcher_upd,
        logout_all_upd,
        "",
        "",
        _format_add_reg_info_md(session_token),
        "",
        "",
        "",
    )


def handle_register_in_app(
    vault_id, current_token, username, password, confirm, switch_immediately, topup_target=None, tier_target=None,
):
    ok, msg, new_token = register_user_and_login(
        username, password, confirm, actor_session_token=current_token
    )
    if not ok:
        return _no_change_view() + (f"**Gagal:** {msg}", gr.update(), "", "", False)
    try:
        if bool(switch_immediately):
            new_vid = attach_session_to_vault(vault_id, new_token, portal="app", set_active=True)
            return _build_enter_app_updates(new_vid, new_token) + ("", "", "", "", True)

        new_vid = attach_session_to_vault(vault_id, new_token, portal="app", set_active=False)
        cur_user = get_session_user(current_token)
        active_uname = cur_user["username"] if cur_user else ""
        switcher_upd, logout_all_upd = _build_switcher_updates(new_vid, active_uname)
        res = list(_no_change_view())
        res[-7] = new_vid
        res[-6] = switcher_upd
        res[-5] = logout_all_upd
        if cur_user and cur_user.get("role") == "admin":
            users = list_users_for_admin(current_token)
            all_users = [u["username"] for u in users]
            non_admin_users = _get_non_admin_usernames(users)
            res[10] = account_choices_update(all_users, topup_target)
            res[44] = _format_users_table(users)
            res[45] = account_choices_update(non_admin_users, tier_target)
        return tuple(res) + (
            f"**Berhasil:** {msg} Akun baru sudah masuk ke dropdown **Akun Aktif**.",
            "",
            "",
            "",
            False,
        )
    except Exception:
        _logger.exception("Gagal menampilkan akun baru")
        logout_user(new_token)
        return _no_change_view() + (
            "**Gagal menambahkan akun.** Silakan coba lagi.",
            gr.update(),
            "",
            "",
            False,
        )


def handle_add_account(vault_id, username, password):
    ok, msg, token = login_user(username, password)
    if not ok:
        return _no_change_view() + (f"**Gagal:** {msg}", gr.update(), "")
    try:
        new_vid = attach_session_to_vault(vault_id, token, portal="app")
        return _build_enter_app_updates(new_vid, token) + ("", "", "")
    except Exception:
        _logger.exception("Gagal memuat akun tambahan")
        logout_user(token)
        return _no_change_view() + ("**Gagal memuat akun.** Silakan coba lagi.", gr.update(), "")


def handle_switch_account(vault_id, current_token, target_username):
    target_token, _ = switch_vault_account(vault_id, target_username, portal="app")
    if target_token:
        try:
            return _build_enter_app_updates(vault_id, target_token)
        except Exception:
            _logger.exception("Gagal beralih akun")
            gr.Warning("Gagal beralih akun. Silakan coba lagi.")

    cur_user = get_session_user(current_token)
    if cur_user:
        switcher_upd, logout_all_upd = _build_switcher_updates(vault_id, cur_user["username"])
        res = list(_no_change_view())
        res[-6] = switcher_upd
        res[-5] = logout_all_upd
        return tuple(res)
    gr.Warning("Sesi akun telah berakhir. Silakan login kembali.")
    return _build_logout_updates("")


def handle_logout(vault_id, session_token):
    next_token, _ = logout_vault_account(vault_id, session_token, portal="app")
    if next_token:
        try:
            return _build_enter_app_updates(vault_id, next_token) + check_auth_boot()
        except Exception:
            _logger.exception("Gagal membuka sesi berikutnya saat logout")
    return _build_logout_updates("") + check_auth_boot()


def handle_logout_all(vault_id, session_token):
    logout_all_vault_accounts(vault_id, current_token=session_token)
    return _build_logout_updates("") + check_auth_boot()


def handle_app_boot(vault_id, preferred_username=""):
    """Pulihkan sesi tab saat halaman di-reload menggunakan vault bersama + preferensi tab."""
    vid, token, _ = resolve_vault_boot(vault_id, portal="app", preferred_username=preferred_username)
    if token:
        try:
            return _build_enter_app_updates(vid, token) + check_auth_boot()
        except Exception:
            _logger.exception("Gagal memulihkan sesi saat memuat portal")
    return _build_logout_updates(vid) + check_auth_boot()


# ═══════════════════════════════════════════════════════════════
# HELPER & HANDLER PAKET LANGGANAN, CHECKOUT OTP & INVOICE (3B)
# ═══════════════════════════════════════════════════════════════

DURATION_CHOICES = ["7 Hari", "30 Hari"]
TRIAL_DURATION_CHOICE = "pro_trial"


def _checkout_option_update(session_token, plan_tier, duration_label):
    choices = list(DURATION_CHOICES)
    trial = get_trial_quote(session_token) if session_token and plan_tier == "pro" else None
    if trial:
        label = (f"{trial['discount_label']} ({trial['duration_days']} Hari)"
                 f" - {format_rupiah(trial['price_rp'])}")
        choices.append((label, TRIAL_DURATION_CHOICE))
    if duration_label not in DURATION_CHOICES and not (trial and duration_label == TRIAL_DURATION_CHOICE):
        duration_label = "30 Hari"
    return duration_label, gr.update(choices=choices, value=duration_label)


def do_change_checkout_plan(session_token, plan_tier, duration_label):
    duration_label, options = _checkout_option_update(session_token, plan_tier, duration_label)
    return do_preview_checkout(session_token, plan_tier, duration_label), options


def _parse_duration_days(duration_label) -> int:
    return 30 if "30" in str(duration_label or "") else 7


def _format_sub_status_md(user: dict) -> str:
    if user.get("role") == "admin":
        return "Status Akses: **ADMINISTRATOR** — Akses penuh ke seluruh fitur tanpa batas masa aktif."
    tier = str(user.get("tier", "free")).upper()
    if tier == "FREE":
        return "Paket Aktif: **FREE** (tanpa batas waktu). Tingkatkan ke paket **PRO** atau **ULTRA** untuk kapasitas kuota dan fitur studio lebih lengkap."
    exp = user.get("tier_expires_at")
    if exp:
        return f"Paket Aktif: **{tier}** &bull; Berlaku hingga **{_format_iso_short(exp)}** (otomatis kembali ke FREE saat masa aktif berakhir)."
    return f"Paket Aktif: **{tier}** (permanen / ditetapkan Administrator)."


def _format_gateway_status_md() -> str:
    gw = get_merchant_gateway_status()
    tax_pct = float(gw.get("subscription_tax_pct", 11.0))
    if gw.get("ready"):
        return (
            f"**Payment Gateway Celeste Bank:** **Siap** &bull; "
            f"Rekening Merchant: `{gw['merchant_account_number']}` (`{gw['merchant_username']}`) &bull; "
            f"Tarif Pajak Bank: **{tax_pct:g}%** *(ditanggung pembeli di luar harga paket; Admin /app menerima harga paket penuh)*"
        )
    reason = gw.get("reason") or "Rekening tujuan merchant belum siap."
    return f"**Payment Gateway Celeste Bank:** **Belum Siap** &mdash; {reason}"


def _format_admin_tax_info_md() -> str:
    gw = get_merchant_gateway_status()
    tax_pct = float(gw.get("subscription_tax_pct", 11.0))
    trf_fee = format_rupiah(gw.get("transfer_fee_rp", 0))
    trf_tax = float(gw.get("transfer_tax_pct", 0.0))
    if gw.get("ready"):
        merchant_status = f"Terhubung ke **{gw['merchant_username']}** (`{gw['merchant_account_number']}`)"
    elif gw.get("merchant_identifier"):
        merchant_status = f"**Bermasalah** — {gw.get('reason')}"
    else:
        merchant_status = "*Belum ditautkan* (pembayaran langganan dinonaktifkan sementara hingga ditautkan)"
    return (
        f"**Status Gateway Celeste Bank:** {merchant_status}\n\n"
        f"- Pajak Langganan (diatur Admin Bank): **{tax_pct:g}%** *(ditanggung pembeli di luar harga paket; Admin /app menerima 100% harga paket)*\n"
        f"- Biaya / Pajak Transfer P2P (diatur Admin Bank): **{trf_fee}** + **{trf_tax:g}%**\n"
        f"- Catatan: Gunakan akun **nasabah biasa** di `/bank/` sebagai rekening merchant (akun Admin Bank tidak dapat ditautkan)."
    )


def _render_plans_html() -> str:
    settings = get_settings()
    tiers_cfg = settings.get("tiers", {})
    plans = get_subscription_plans()
    cards = []

    tier_specs = (
        ("free", "FREE", "", "Dasar", "ci-pill-neutral"),
        ("pro", "PRO", " ci-plan-card-featured", "Populer", "ci-pill-primary"),
        ("ultra", "ULTRA", " ci-plan-card-ultra", "Lengkap", "ci-pill-purple"),
    )

    def _avail_val(flag: bool) -> str:
        if flag:
            return '<span class="ci-plan-feature-val">Tersedia</span>'
        return '<span class="ci-plan-feature-val ci-plan-feature-muted">Tidak tersedia</span>'

    for tier_key, title, card_mod, pill_text, pill_cls in tier_specs:
        cfg = tiers_cfg.get(tier_key, {})
        daily = int(cfg.get("daily_quota", 0))
        max_run = int(cfg.get("max_per_run", 0))
        max_count = int(cfg.get("max_count", 1))
        max_steps = int(cfg.get("max_steps", 25))
        res_label = html.escape(_area_to_label(cfg.get("max_area")))
        model_count = len(cfg.get("allowed_models", []))

        if tier_key == "free":
            price_block = (
                '<div class="ci-plan-price-main">Gratis</div>'
                '<div class="ci-plan-price-sub">Paket dasar tanpa biaya langganan</div>'
            )
        else:
            p = plans[tier_key]
            d30 = p.get("discount_30d") or {}
            d7 = p.get("discount_7d") or {}
            if d30.get("active"):
                orig30_row = (
                    f'<div class="ci-plan-price-row">'
                    f'<span class="ci-price-strike">{html.escape(format_rupiah(p["original_price_30d"]))}</span>'
                    f'<span class="ci-discount-badge">{html.escape(str(d30.get("badge_text", "")))}</span>'
                    f'</div>'
                )
            else:
                orig30_row = ""
            if d7.get("active"):
                p7_html = (
                    f'<div class="ci-plan-price-sub">Paket 7 Hari: '
                    f'<span class="ci-price-strike">{html.escape(format_rupiah(p["original_price_7d"]))}</span> '
                    f'<strong>{html.escape(format_rupiah(p["price_7d"]))}</strong> '
                    f'<span class="ci-discount-badge">{html.escape(str(d7.get("badge_text", "")))}</span></div>'
                )
            else:
                p7_html = f'<div class="ci-plan-price-sub">Paket 7 Hari: <strong>{html.escape(format_rupiah(p["price_7d"]))}</strong></div>'
            price_block = (
                f'{orig30_row}'
                f'<div class="ci-plan-price-main">{html.escape(format_rupiah(p["price_30d"]))} '
                f'<span class="ci-plan-price-period">/ 30 hari</span></div>'
                f'{p7_html}'
                f'<div class="ci-plan-bonus">Bonus 30 Hari: +{p["bonus_30d_credits"]} kredit (+{p["bonus_30d_pct"]}%)</div>'
            )

        rows = [
            ("Kuota Harian", f'<span class="ci-plan-feature-val">{daily} kredit</span>'),
            ("Batas per Proses", f'<span class="ci-plan-feature-val">{max_run} kr ({max_count} gambar)</span>'),
            ("Resolusi Maksimal", f'<span class="ci-plan-feature-val">{res_label}</span>'),
            ("Batas Steps", f'<span class="ci-plan-feature-val">Maks. {max_steps}</span>'),
            ("Katalog Model AI", f'<span class="ci-plan-feature-val">{model_count} model</span>'),
            ("Pemulihan Wajah (GFPGAN)", _avail_val(bool(cfg.get("allow_face_restore")))),
            ("Studio Image to Image", _avail_val(bool(cfg.get("allow_img2img")))),
            ("Impor Metadata PNG", _avail_val(bool(cfg.get("allow_recipe_load")))),
        ]
        feat_li = "".join(
            f'<li class="ci-plan-feature-row"><span>{label}</span>{val_html}</li>'
            for label, val_html in rows
        )

        cards.append(
            f'<div class="ci-plan-card{card_mod}">'
            f'<div>'
            f'<div class="ci-plan-head">'
            f'<span class="ci-plan-name">{title}</span>'
            f'<span class="ci-pill {pill_cls}">{pill_text}</span>'
            f'</div>'
            f'{price_block}'
            f'<div class="ci-plan-divider"></div>'
            f'<ul class="ci-plan-features">{feat_li}</ul>'
            f'</div>'
            f'</div>'
        )

    return f'<div class="ci-plans-grid">{"".join(cards)}</div>'


def _checkout_btn_label() -> str:
    return (
        "Verifikasi Kartu & Kirim OTP"
        if is_checkout_otp_required()
        else "Konfirmasi & Bayar Langsung"
    )


def _render_checkout_summary_md(session_token: str, plan_tier: str, duration_label: str) -> str:
    if not session_token:
        return ""
    user = require_session(session_token)
    if user["role"] == "admin":
        return (
            '<div class="ci-order-notice">'
            "Akun Administrator telah memiliki hak akses penuh dan tidak memerlukan pembelian langganan."
            "</div>"
        )

    tier = str(plan_tier or "pro").lower()
    is_trial = duration_label == TRIAL_DURATION_CHOICE
    try:
        if is_trial:
            quote = get_trial_quote(session_token) if tier == "pro" else None
            if quote is None:
                return '<div class="ci-order-alert">Trial tidak tersedia untuk akun ini.</div>'
        else:
            quote = get_plan_quote(tier, _parse_duration_days(duration_label))
    except (TypeError, ValueError):
        _logger.exception("Gagal membaca penawaran langganan")
        return '<div class="ci-order-alert"><strong>Gagal:</strong> Penawaran paket tidak dapat dimuat.</div>'

    days = quote["duration_days"]
    ok, action_or_err, info = can_purchase_plan(user["username"], tier, days, trial=is_trial)
    gw = get_merchant_gateway_status()
    tax_pct = float(gw.get("subscription_tax_pct", 11.0))
    base_rp = int(quote["price_rp"])
    orig_rp = int(quote.get("original_price_rp", base_rp))
    disc_amt = int(quote.get("discount_amount_rp", 0))
    disc_active = bool(quote.get("discount_active", False)) and disc_amt > 0
    disc_badge = str(quote.get("discount_badge", ""))
    tax_rp = max(0, int(round(base_rp * tax_pct / 100.0)))
    total_pay = base_rp + tax_rp
    cb_map = gw.get("cashback_rate_pct") if isinstance(gw.get("cashback_rate_pct"), dict) else {}
    prem_cb_pct = float(cb_map.get("premium", 1.0))
    prio_cb_pct = float(cb_map.get("priority", 2.0))
    prem_cb = int(round(base_rp * prem_cb_pct / 100.0))
    prio_cb = int(round(base_rp * prio_cb_pct / 100.0))

    header_disc_pill = (
        f'<span class="ci-discount-badge">{html.escape(disc_badge)}</span>'
        if disc_active or is_trial
        else ""
    )
    if disc_active:
        price_rows_html = (
            f'<div class="ci-order-price-row">'
            f'<span>Harga Asli</span>'
            f'<span class="ci-price-strike">{html.escape(format_rupiah(orig_rp))}</span>'
            f'</div>'
            f'<div class="ci-order-price-row ci-order-discount-row">'
            f'<span>Diskon ({html.escape(disc_badge)})</span>'
            f'<strong>-{html.escape(format_rupiah(disc_amt))}</strong>'
            f'</div>'
            f'<div class="ci-order-price-row">'
            f'<span>Harga Setelah Diskon</span>'
            f'<strong>{html.escape(format_rupiah(base_rp))}</strong>'
            f'</div>'
        )
    else:
        price_rows_html = (
            f'<div class="ci-order-price-row">'
            f'<span>Harga Paket</span>'
            f'<strong>{html.escape(format_rupiah(base_rp))}</strong>'
            f'</div>'
        )

    card_mod = " ci-order-card-ultra" if tier == "ultra" else ""
    badge_mod = "ci-order-badge-ultra" if tier == "ultra" else "ci-order-badge-pro"
    tier_upper = html.escape(tier.upper())

    if ok:
        action_label = {
            "subscribe": "Aktivasi Langganan Baru",
            "extend": "Perpanjangan Masa Aktif",
            "upgrade": "Peningkatan Paket",
        }.get(action_or_err, action_or_err)
        status_pill_html = f'<span class="ci-order-status-pill">{html.escape(str(action_label))}</span>'
        est_row_html = (
            f'<div class="ci-order-meta-row">'
            f'<span class="ci-order-meta-lbl">Estimasi Berlaku s/d</span>'
            f'<span class="ci-order-meta-val">{html.escape(_format_iso_short(info.get("estimated_expires_at")))}</span>'
            f"</div>"
        )
        elig_alert_html = ""
    else:
        status_pill_html = '<span class="ci-order-status-pill ci-order-status-warn">Tidak Dapat Diproses</span>'
        est_row_html = ""
        elig_alert_html = (
            f'<div class="ci-order-alert"><strong>Status Kelayakan:</strong> {html.escape(str(action_or_err))}</div>'
        )

    bonus_credits = int(quote.get("bonus_credits", 0))
    if bonus_credits > 0:
        bonus_box_html = (
            f'<div class="ci-order-benefit-box">'
            f'<div class="ci-order-benefit-lbl">Bonus Kredit</div>'
            f'<div class="ci-order-benefit-val">+{bonus_credits} kredit</div>'
            f'<div class="ci-order-benefit-sub">{int(quote["bonus_pct"])}% kuota harian (kantong bonus)</div>'
            f"</div>"
        )
    else:
        bonus_box_html = (
            '<div class="ci-order-benefit-box">'
            '<div class="ci-order-benefit-lbl">Bonus Kredit</div>'
            '<div class="ci-order-benefit-val ci-order-benefit-muted">Tidak tersedia</div>'
            '<div class="ci-order-benefit-sub">Khusus paket reguler 30 hari</div>'
            "</div>"
        )

    auth_mode_line = (
        "Kartu Debit + OTP 6 digit"
        if is_checkout_otp_required()
        else "Kartu Debit Langsung (tanpa OTP)"
    )

    if not gw.get("ready"):
        gw_reason = html.escape(str(gw.get("reason") or "Pembayaran sementara tidak tersedia."))
        foot_html = f'<div class="ci-order-alert" style="margin-top:12px;"><strong>Perhatian Gateway:</strong> {gw_reason}</div>'
    else:
        foot_html = (
            '<div class="ci-order-foot">'
            "Gunakan kartu debit virtual 16 digit (awalan <code>9999</code>), masa berlaku (<code>MM/YY</code>), "
            "dan CVV dari akun Celeste Bank (<code>/bank/</code>) Anda."
            "</div>"
        )

    return f"""
    <div class="ci-order-card{card_mod}">
        <div class="ci-order-head">
            <div class="ci-order-title-group">
                <span class="ci-order-badge {badge_mod}">{tier_upper}</span>
                <span class="ci-order-title">Ringkasan Pesanan &bull; {days} Hari</span>
                {header_disc_pill}
            </div>
            {status_pill_html}
        </div>
        <div class="ci-order-grid">
            <div class="ci-order-panel">
                <div class="ci-order-panel-title">Paket &amp; Benefit Utama</div>
                <div class="ci-order-benefit-grid">
                    <div class="ci-order-benefit-box">
                        <div class="ci-order-benefit-lbl">Kuota Harian</div>
                        <div class="ci-order-benefit-val">{int(quote['daily_quota'])} kredit</div>
                        <div class="ci-order-benefit-sub">Reset setiap hari</div>
                    </div>
                    {bonus_box_html}
                </div>
                <div class="ci-order-meta-list">
                    <div class="ci-order-meta-row">
                        <span class="ci-order-meta-lbl">Otorisasi</span>
                        <span class="ci-order-meta-val">{html.escape(auth_mode_line)}</span>
                    </div>
                    {est_row_html}
                </div>
                {elig_alert_html}
            </div>
            <div class="ci-order-panel">
                <div class="ci-order-panel-title">Rincian Pembayaran</div>
                <div class="ci-order-price-rows">
                    {price_rows_html}
                    <div class="ci-order-price-row">
                        <span>Pajak Transaksi Bank ({tax_pct:g}%)</span>
                        <strong>{html.escape(format_rupiah(tax_rp))}</strong>
                    </div>
                </div>
                <div class="ci-order-total-row">
                    <span class="ci-order-total-lbl">Total Pembayaran</span>
                    <span class="ci-order-total-val">{html.escape(format_rupiah(total_pay))}</span>
                </div>
                <div class="ci-order-cashback-strip">
                    <strong>Cashback Tier Celeste Bank:</strong>
                    Premium <strong>{prem_cb_pct:g}%</strong> (+{html.escape(format_rupiah(prem_cb))}) &bull;
                    Priority <strong>{prio_cb_pct:g}%</strong> (+{html.escape(format_rupiah(prio_cb))})
                    <span class="ci-order-cashback-sub">Dari harga pokok sebelum pajak; otomatis masuk saat lunas.</span>
                </div>
            </div>
        </div>
        {foot_html}
    </div>
    """


def _render_pending_md(pending: dict | None) -> str:
    if not pending:
        return ""
    base_rp = int(pending.get("price_rp", 0))
    tax_rp = int(pending.get("tax_rp", 0))
    total_paid = int(pending.get("total_paid_rp", base_rp + tax_rp))
    bonus_text = f" &bull; Bonus: **+{pending['bonus_credits']} kredit**" if pending.get("bonus_credits", 0) > 0 else ""
    est_cb_rp = int(pending.get("estimated_cashback_rp", 0))
    cb_text = (
        f" &bull; **Cashback {pending.get('payer_tier_label', 'Tier')} {float(pending.get('estimated_cashback_rate_pct', 0.0)):g}%: +{format_rupiah(est_cb_rp)}**"
        if est_cb_rp > 0
        else ""
    )
    return (
        f"**Menunggu Otorisasi OTP** — ID Checkout `{pending['checkout_id']}`\n\n"
        f"Paket **{str(pending['plan_tier']).upper()} ({pending['duration_days']} Hari)** &bull; "
        f"Total Tagihan **{format_rupiah(total_paid)}** (Harga {format_rupiah(base_rp)} + Pajak {format_rupiah(tax_rp)})"
        f"{bonus_text}{cb_text} &bull; Kartu `•••• {pending['card_last4']}`\n\n"
        f"Buka **Celeste Bank (`/bank/`) > Kotak Masuk OTP** untuk melihat kode verifikasi 6 digit Anda "
        f"(berlaku hingga **{_format_iso_short(pending.get('expires_at'))}**, "
        f"sisa kesempatan: **{pending.get('attempts_left', 0)}**)."
    )


def _render_invoice_html(invoice: dict | None) -> str:
    if not invoice:
        return ""
    inv_id = html.escape(str(invoice.get("invoice_id", "")))
    bank_pid = html.escape(str(invoice.get("bank_payment_id", "") or "-"))
    tier = html.escape(str(invoice.get("plan_tier", "")).upper())
    days = int(invoice.get("duration_days", 0))
    base_rp = int(invoice.get("base_amount_rp", invoice.get("net_merchant_rp", invoice.get("amount_rp", 0))))
    tax_rp = int(invoice.get("tax_rp", 0))
    tax_pct = float(invoice.get("tax_pct", 0.0))
    total_paid = int(invoice.get("total_paid_rp", invoice.get("amount_rp", base_rp + tax_rp)))
    base_str = html.escape(format_rupiah(base_rp))
    total_str = html.escape(format_rupiah(total_paid))
    bonus = int(invoice.get("bonus_credits", 0))
    last4 = html.escape(str(invoice.get("card_last4", "0000")))
    ts = html.escape(_format_iso_short(invoice.get("time")))
    exp = html.escape(_format_iso_short(invoice.get("expires_at")))
    uname = html.escape(str(invoice.get("username", "")))
    status = html.escape(str(invoice.get("status", "LUNAS")))
    action_map = {"subscribe": "Aktivasi Baru", "extend": "Perpanjangan", "upgrade": "Peningkatan Paket"}
    action_str = html.escape(action_map.get(invoice.get("action", ""), "Pembelian"))
    bonus_row = (
        f'<div class="ci-invoice-row"><span class="ci-invoice-label">Bonus Kredit 30 Hari</span>'
        f'<span class="ci-invoice-val">+{bonus} kredit</span></div>'
        if bonus > 0
        else ""
    )
    tax_row = (
        f'<div class="ci-invoice-row"><span class="ci-invoice-label">Pajak Transaksi Bank ({tax_pct:g}%)</span>'
        f'<span class="ci-invoice-val">{html.escape(format_rupiah(tax_rp))}</span></div>'
        if tax_rp > 0
        else ""
    )
    cb_rp = int(invoice.get("cashback_rp", 0))
    cb_pct = float(invoice.get("cashback_rate_pct", 0.0))
    cb_tier = html.escape(str(invoice.get("payer_tier", "")).title() or "Tier")
    cashback_row = (
        f'<div class="ci-invoice-row ci-invoice-cashback">'
        f'<span class="ci-invoice-label">Cashback Tier ({cb_tier} {cb_pct:g}%)</span>'
        f'<span class="ci-invoice-val">+{html.escape(format_rupiah(cb_rp))}</span></div>'
        if cb_rp > 0
        else ""
    )
    cb_row_orig_amt = int(invoice.get("original_price_rp", base_rp))
    inv_disc_amt = int(invoice.get("discount_amount_rp", 0))
    inv_disc_badge = html.escape(str(invoice.get("discount_badge", "")))
    disc_rows_html = (
        f'<div class="ci-invoice-row"><span class="ci-invoice-label">Harga Asli</span>'
        f'<span class="ci-invoice-val ci-price-strike">{html.escape(format_rupiah(cb_row_orig_amt))}</span></div>'
        f'<div class="ci-invoice-row ci-order-discount-row"><span class="ci-invoice-label">Diskon ({inv_disc_badge or "Promo"})</span>'
        f'<span class="ci-invoice-val">-{html.escape(format_rupiah(inv_disc_amt))}</span></div>'
        if inv_disc_amt > 0
        else ""
    )
    return f"""
    <div class="ci-invoice-card">
        <div class="ci-invoice-head">
            <span class="ci-invoice-title">Bukti Pembayaran Digital</span>
            <span class="ci-pill ci-pill-success">{status}</span>
        </div>
        <div class="ci-invoice-rows">
            <div class="ci-invoice-row"><span class="ci-invoice-label">Nomor Invoice</span><span class="ci-invoice-val">{inv_id}</span></div>
            <div class="ci-invoice-row"><span class="ci-invoice-label">ID Transaksi Celeste Bank</span><span class="ci-invoice-val">{bank_pid}</span></div>
            <div class="ci-invoice-row"><span class="ci-invoice-label">Akun Pengguna</span><span class="ci-invoice-val">{uname}</span></div>
            <div class="ci-invoice-row"><span class="ci-invoice-label">Waktu Transaksi</span><span class="ci-invoice-val">{ts}</span></div>
            <div class="ci-invoice-row"><span class="ci-invoice-label">Paket &amp; Layanan</span><span class="ci-invoice-val">{tier} ({days} Hari) &mdash; {action_str}</span></div>
            <div class="ci-invoice-row"><span class="ci-invoice-label">Metode Pembayaran</span><span class="ci-invoice-val">Kartu Virtual &bull;&bull;&bull;&bull; {last4}</span></div>
            {disc_rows_html}
            <div class="ci-invoice-row"><span class="ci-invoice-label">Harga Paket</span><span class="ci-invoice-val">{base_str}</span></div>
            {bonus_row}
            {tax_row}
            <div class="ci-invoice-row"><span class="ci-invoice-label">Berlaku Hingga</span><span class="ci-invoice-val">{exp}</span></div>
            <div class="ci-invoice-row ci-invoice-total"><span class="ci-invoice-label"><strong>Total Dibayar</strong></span><span class="ci-invoice-val"><strong>{total_str}</strong></span></div>
            {cashback_row}
        </div>
    </div>
    """


def _format_invoices_rows(invoices: list, include_user: bool = False) -> list:
    rows = []
    for inv in invoices:
        base_amt = int(inv.get("base_amount_rp", inv.get("net_merchant_rp", inv.get("amount_rp", 0))))
        tax = int(inv.get("tax_rp", 0))
        total_paid = int(inv.get("total_paid_rp", inv.get("amount_rp", base_amt + tax)))
        base = [
            _format_iso_short(inv.get("time")),
            str(inv.get("invoice_id", "")),
        ]
        if include_user:
            base.append(str(inv.get("username", "")))
        base.extend([
            str(inv.get("plan_tier", "")).upper(),
            f"{int(inv.get('duration_days', 0))} Hari",
            format_rupiah(base_amt),
            format_rupiah(tax),
            format_rupiah(total_paid),
            f"+{int(inv.get('bonus_credits', 0))}" if int(inv.get("bonus_credits", 0)) > 0 else "-",
            _format_iso_short(inv.get("expires_at")),
            str(inv.get("status", "")),
        ])
        rows.append(base)
    return rows


def _extract_sub_plan_values(settings: dict) -> list:
    plans = settings.get("subscription_plans", {})
    pro = plans.get("pro", {})
    ultra = plans.get("ultra", {})
    return [
        int(pro["price_7d"]),
        int(pro.get("price_30d", 49000)),
        int(ultra["price_7d"]),
        int(ultra.get("price_30d", 99000)),
        int(settings.get("subscription_30d_bonus_pct", 20)),
        bool(settings.get("checkout_require_otp", True)),
        str(settings.get("merchant_bank_account") or ""),
    ]


def _extract_trial_values(settings):
    offer = settings["trial_offer"]
    plans = settings["subscription_plans"]
    return [
        offer["enabled"], str(offer["trial_price"]), str(offer["duration_days"]), offer["label"],
        str(plans["pro"]["price_7d"]), str(plans["ultra"]["price_7d"]),
    ]


def do_load_trial_settings(session_token):
    return _extract_trial_values(get_trial_settings(session_token=session_token)) + [""]


def do_save_trial_settings(session_token, enabled, price, days, label, pro_price, ultra_price):
    try:
        saved = update_trial_settings(
            enabled, price, days, label, pro_price, ultra_price, session_token=session_token,
        )
    except gr.Error:
        raise
    except (OSError, TypeError, ValueError, AttributeError):
        _logger.exception("Gagal menyimpan pengaturan Trial")
        return [gr.update()] * 6 + [
            render_status_html("warn", "Pengaturan Trial gagal disimpan. Periksa harga, durasi, dan label.")
        ] + [gr.update()] * 4
    p7, _, u7, *_ = _extract_sub_plan_values(saved)
    return _extract_trial_values(saved) + [
        render_status_html("success", "Pengaturan Trial disimpan."),
        p7, u7, _render_plans_html(), _format_discount_table_rows(),
    ]


def _build_admin_invoices_report(session_token: str):
    report = list_all_invoices_for_admin(session_token)
    by_tier = report.get("by_tier", {})
    tier_parts = " | ".join(f"{k}: **{format_rupiah(v)}**" for k, v in sorted(by_tier.items()))
    tier_line = f"\nRincian pendapatan paket per tier: {tier_parts}" if tier_parts else ""
    summary = (
        f"Total Transaksi: **{report['total_invoices']}** &bull; "
        f"Pendapatan Penuh Admin /app: **{format_rupiah(report['total_revenue_rp'])}** &bull; "
        f"Pajak Masuk Kas Bank: **{format_rupiah(report.get('total_tax_rp', 0))}** &bull; "
        f"Total Dibayar Pembeli: **{format_rupiah(report.get('total_buyer_paid_rp', report['total_revenue_rp'] + report.get('total_tax_rp', 0)))}**"
        f"{tier_line}"
    )
    return summary, _format_invoices_rows(report["invoices"], include_user=True)


def do_preview_checkout(session_token, plan_tier, duration_label):
    if not session_token:
        return ""
    try:
        return _render_checkout_summary_md(session_token, plan_tier, duration_label)
    except gr.Error as e:
        gr.Warning(str(e))
        return render_status_html("warn", f"**Peringatan:** {e}")


def do_refresh_billing_tab(session_token, plan_tier, duration_label):
    user, _, is_unlimited = get_user_context(session_token)
    is_admin = (user["role"] == "admin")
    pending = None if is_admin else get_pending_checkout(user["username"])
    user_invs = [] if is_admin else list_user_invoices(session_token)
    duration_label, options = _checkout_option_update(session_token, plan_tier, duration_label)
    wallet_md = (
        _format_gateway_status_md()
    )
    return (
        _format_sub_status_md(user),
        status_markdown(user["username"], tier=user["tier"], unlimited=is_unlimited),
        _render_plans_html(),
        wallet_md,
        gr.update(visible=not is_admin),
        _render_checkout_summary_md(session_token, plan_tier, duration_label),
        pending,
        gr.update(visible=(not is_admin and bool(pending))),
        _render_pending_md(pending),
        _format_invoices_rows(user_invs, include_user=False),
        gr.update(value=_checkout_btn_label()),
        options,
    )


def do_initiate_checkout(session_token, plan_tier, duration_label, card_number, expiry, cvv_input):
    days = _parse_duration_days(duration_label)
    ok, msg, pending, direct_invoice = initiate_subscription_checkout(
        session_token, plan_tier, days, card_number, expiry, cvv_input,
        trial=duration_label == TRIAL_DURATION_CHOICE,
    )
    if not ok:
        gr.Warning(msg)
        return (
            format_status_html(f"**Gagal:** {msg}"),        # checkout_status_md
            gr.update(),                  # checkout_invoice_html
            gr.update(),                  # pending_checkout_state
            gr.update(),                  # checkout_otp_group
            gr.update(),                  # checkout_pending_md
            gr.update(),                  # checkout_card_number_input
            gr.update(),                  # checkout_card_expiry_input
            "",                           # checkout_cvv_input
            gr.update(),                  # checkout_otp_input
            gr.update(),                  # user_invoices_table
            gr.update(),                  # sub_status_md
            gr.update(),                  # wallet_status_md
            gr.update(),                  # checkout_summary_md
            gr.update(),                  # user_header_md
            gr.update(),                  # balance_display
            False,                        # checkout_completed_flag
            gr.update(),                  # checkout_duration
        )

    if direct_invoice is not None:
        user, _, is_unlimited = get_user_context(session_token)
        user_invs = list_user_invoices(session_token)
        header = _format_header(user["username"], user["role"], user["tier"], is_unlimited, user.get("tier_expires_at"))
        bal_md = status_markdown(user["username"], tier=user["tier"], unlimited=is_unlimited)
        duration_label, options = _checkout_option_update(session_token, plan_tier, duration_label)
        gr.Info("Pembayaran berhasil dan paket langganan aktif!")
        return (
            format_status_html(f"**Berhasil:** {msg}"),
            _render_invoice_html(direct_invoice),
            None,
            gr.update(visible=False),
            "",
            "",
            "",
            "",
            "",
            _format_invoices_rows(user_invs, include_user=False),
            _format_sub_status_md(user),
            _format_gateway_status_md(),
            _render_checkout_summary_md(session_token, plan_tier, duration_label),
            header,
            bal_md,
            True,
            options,
        )

    gr.Info("Kode OTP terkirim ke Kotak Masuk OTP di /bank/.")
    return (
        render_status_html("info", f"**Kode OTP Terkirim:** {msg}"),
        gr.update(),
        pending,
        gr.update(visible=True),
        _render_pending_md(pending),
        "",
        "",
        "",
        "",
        gr.update(),
        gr.update(),
        gr.update(),
        gr.update(),
        gr.update(),
        gr.update(),
        False,
        gr.update(),
    )


def do_cancel_checkout(session_token, pending_state):
    cid = pending_state.get("checkout_id", "") if isinstance(pending_state, dict) else ""
    ok, msg = cancel_subscription_checkout(session_token, cid)
    if ok:
        gr.Info(msg)
    else:
        gr.Warning(msg)
    prefix = "**Informasi:**" if ok else "**Gagal:**"
    return (
        render_status_html("info" if ok else "danger", f"{prefix} {msg}"),
        None,
        gr.update(visible=False),
        "",
        "",
    )


def do_confirm_checkout(session_token, pending_state, otp_input, plan_tier, duration_label):
    cid = pending_state.get("checkout_id", "") if isinstance(pending_state, dict) else ""
    ok, msg, invoice = confirm_subscription_checkout(session_token, cid, otp_input)

    if not ok:
        gr.Warning(msg)
        latest_pending = None
        try:
            user = require_session(session_token)
            latest_pending = get_pending_checkout(user["username"])
        except gr.Error:
            pass
        return (
            format_status_html(f"**Gagal:** {msg}"),
            gr.update(),
            latest_pending,
            gr.update(visible=bool(latest_pending)),
            _render_pending_md(latest_pending),
            "",
            gr.update(),
            gr.update(),
            gr.update(),
            gr.update(),
            gr.update(),
            gr.update(),
            gr.update(),
        )

    user, _, is_unlimited = get_user_context(session_token)
    user_invs = list_user_invoices(session_token)
    header = _format_header(user["username"], user["role"], user["tier"], is_unlimited, user.get("tier_expires_at"))
    bal_md = status_markdown(user["username"], tier=user["tier"], unlimited=is_unlimited)
    duration_label, options = _checkout_option_update(session_token, plan_tier, duration_label)
    gr.Info("Pembayaran berhasil dikonfirmasi!")
    return (
        format_status_html(f"**Berhasil:** {msg}"),
        _render_invoice_html(invoice),
        None,
        gr.update(visible=False),
        "",
        "",
        _format_invoices_rows(user_invs, include_user=False),
        _format_sub_status_md(user),
        _format_gateway_status_md(),
        _render_checkout_summary_md(session_token, plan_tier, duration_label),
        header,
        bal_md,
        options,
    )


def do_save_subscription_settings(session_token, p7, p30, u7, u30, bonus_pct, require_otp, merchant_bank_account):
    _require_admin(session_token)
    clean_merchant = str(merchant_bank_account or "").strip()
    if clean_merchant:
        check = validate_merchant_bank_account(clean_merchant)
        if not check.get("valid"):
            gr.Warning(str(check.get("reason")))
            return [format_status_html(f"**Gagal:** {check.get('reason')}"), gr.update()] + [gr.update()] * 16
        clean_merchant = check.get("account_number") or check.get("username") or clean_merchant

    try:
        saved = update_subscription_settings(
            p7, p30, u7, u30, bonus_pct,
            checkout_require_otp=require_otp,
            merchant_bank_account=clean_merchant,
        )
    except (TypeError, ValueError):
        _logger.exception("Validasi pengaturan paket langganan gagal")
        gr.Warning("Periksa harga paket dan persentase bonus.")
        return [format_status_html("**Gagal:** Periksa harga paket dan persentase bonus."), gr.update()] + [gr.update()] * 16
    otp_note = "AKTIF (2 langkah)" if saved.get("checkout_require_otp", True) else "NONAKTIF (pembayaran langsung)"
    merchant_note = f"`{clean_merchant}`" if clean_merchant else "belum ditautkan"
    gr.Info("Pengaturan paket langganan disimpan.")
    return (
        [
            format_status_html(f"**Berhasil:** Pengaturan paket disimpan. OTP: **{otp_note}** • Rekening Merchant: {merchant_note}."),
            _render_plans_html(),
        ]
        + _extract_sub_plan_values(saved)
        + [_format_admin_tax_info_md(), gr.update(value=_checkout_btn_label())]
        + _extract_trial_values(saved)
        + [""]
    )


def do_refresh_admin_invoices(session_token):
    _require_admin(session_token)
    return _build_admin_invoices_report(session_token)


# ═══════════════════════════════════════════════════════════════
# ADMIN /app: SISTEM DISKON SUBSCRIPTION DINAMIS
# ═══════════════════════════════════════════════════════════════

_DISC_STATUS_LABELS = {
    "ACTIVE": "AKTIF",
    "SCHEDULED": "TERJADWAL",
    "EXPIRED": "KEDALUWARSA",
    "INACTIVE": "NONAKTIF",
}


def _format_discount_table_rows() -> list:
    settings = get_settings()
    plans_cfg = settings.get("subscription_plans", {})
    discounts = get_subscription_discounts()
    rows = []
    for slot in DISCOUNT_SLOTS:
        tier_k, dur_days, slot_lbl = DISCOUNT_SLOT_META[slot]
        raw_price = int(plans_cfg.get(tier_k, {}).get(f"price_{dur_days}d", 0))
        rule = discounts.get(slot, {})
        ev = evaluate_discount(raw_price, rule)
        disc_str = format_discount_value_short(rule)
        if rule.get("label") and disc_str != "-":
            disc_str = f"{disc_str} ({rule['label']})"
        s_dt = ev.get("start_date") or "-"
        e_dt = ev.get("end_date") or "-"
        window_str = "Tanpa batas" if s_dt == "-" and e_dt == "-" else f"{s_dt} s/d {e_dt}"
        status_str = _DISC_STATUS_LABELS.get(ev["status"], ev["status"])
        if ev.get("clamped_to_zero"):
            status_str += " (clamp Rp 0)"
        rows.append([
            slot_lbl,
            format_rupiah(raw_price),
            disc_str,
            window_str,
            status_str,
            format_rupiah(ev["final_price_rp"]),
        ])
    return rows


def _disc_form_tuple(target_key: str) -> tuple:
    discounts = get_subscription_discounts()
    try:
        sample_slot = expand_target_slots(target_key)[0]
    except ValueError:
        sample_slot = "pro_30d"
    rule = discounts.get(sample_slot, {})
    return (
        bool(rule.get("enabled", False)),
        str(rule.get("type", "percent")),
        float(rule.get("value", 0)) if rule.get("type") == "percent" else int(rule.get("value", 0)),
        str(rule.get("start_date", "")),
        str(rule.get("end_date", "")),
        str(rule.get("label", "")),
    )


def handle_admin_disc_load(session_token, target_key):
    _require_admin(session_token)
    return (_format_discount_table_rows(),) + _disc_form_tuple(target_key) + ("",)


def handle_admin_disc_save(
    session_token,
    target_key,
    enabled,
    disc_type,
    value,
    start_date,
    end_date,
    label,
    cur_plan_tier,
    cur_dur_label,
):
    _require_admin(session_token)
    ok, msg, _ = update_subscription_discount(
        session_token=session_token,
        target_key=target_key,
        enabled=bool(enabled),
        disc_type=disc_type,
        value=value,
        start_date=start_date,
        end_date=end_date,
        label=label,
    )
    if ok:
        gr.Info("Pengaturan diskon berhasil disimpan.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    summary_html = _render_checkout_summary_md(session_token, cur_plan_tier, cur_dur_label) if ok else gr.update()
    plans_out = _render_plans_html() if ok else gr.update()
    return (_format_discount_table_rows(), format_status_html(f"{prefix} {msg}"), plans_out, summary_html)


def handle_admin_disc_disable(session_token, target_key, cur_plan_tier, cur_dur_label):
    _require_admin(session_token)
    try:
        sample_slot = expand_target_slots(target_key)[0]
    except ValueError:
        gr.Warning("Target paket diskon tidak valid.")
        return (_format_discount_table_rows(), format_status_html("**Gagal:** Target paket diskon tidak valid."), gr.update(), gr.update(), False)
    cur_rule = get_subscription_discounts().get(sample_slot, {})
    ok, msg, _ = update_subscription_discount(
        session_token=session_token,
        target_key=target_key,
        enabled=False,
        disc_type=cur_rule.get("type", "percent"),
        value=cur_rule.get("value", 0),
        start_date=cur_rule.get("start_date", ""),
        end_date=cur_rule.get("end_date", ""),
        label=cur_rule.get("label", ""),
    )
    if ok:
        gr.Info("Diskon berhasil dinonaktifkan.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    summary_html = _render_checkout_summary_md(session_token, cur_plan_tier, cur_dur_label) if ok else gr.update()
    plans_out = _render_plans_html() if ok else gr.update()
    return (_format_discount_table_rows(), format_status_html(f"{prefix} {msg}"), plans_out, summary_html, False)


def do_sync_billing_on_session(session_token, plan_tier, duration_label):
    """Sinkronkan Tab Paket & Pembayaran saat login/setup/logout tanpa menyentuh session_outputs lama."""
    btn_upd = gr.update(value=_checkout_btn_label())
    empty = (
        "",                         # sub_status_md
        "",                         # wallet_status_md
        "",                         # plans_html
        gr.update(visible=False),   # checkout_accordion
        "",                         # checkout_summary_md
        None,                       # pending_checkout_state
        gr.update(visible=False),   # checkout_otp_group
        "",                         # checkout_pending_md
        "",                         # checkout_status_md
        "",                         # checkout_invoice_html
        [],                         # user_invoices_table
        "",                         # checkout_card_number_input
        "",                         # checkout_card_expiry_input
        "",                         # checkout_cvv_input
        "",                         # checkout_otp_input
        btn_upd,                    # checkout_start_btn
        gr.update(choices=DURATION_CHOICES, value="30 Hari"),
    )
    if not session_token:
        return empty
    try:
        user = require_session(session_token)
    except gr.Error:
        return empty

    is_admin = (user["role"] == "admin")
    pending = None if is_admin else get_pending_checkout(user["username"])
    user_invs = [] if is_admin else list_user_invoices(session_token)
    duration_label, options = _checkout_option_update(session_token, plan_tier, duration_label)
    wallet_md = (
        _format_gateway_status_md()
    )
    return (
        _format_sub_status_md(user),
        wallet_md,
        _render_plans_html(),
        gr.update(visible=not is_admin),
        _render_checkout_summary_md(session_token, plan_tier, duration_label),
        pending,
        gr.update(visible=(not is_admin and bool(pending))),
        _render_pending_md(pending),
        "",
        "",
        _format_invoices_rows(user_invs, include_user=False),
        "",
        "",
        "",
        "",
        btn_upd,
        options,
    )


def do_sync_admin_billing_on_session(session_token):
    """Isi harga paket, tabel diskon & laporan invoice di Panel Admin ketika Admin login."""
    btn_upd = gr.update(value=_checkout_btn_label())
    empty = _extract_sub_plan_values(DEFAULT_SETTINGS) + ["", "", "", [], btn_upd, []]
    empty += [False, "", "", "", "", "", ""]
    if not session_token:
        return empty
    try:
        user = require_session(session_token)
    except gr.Error:
        return empty
    if user["role"] != "admin":
        return empty

    settings = get_settings()
    vals = _extract_sub_plan_values(settings)
    summary, rows = _build_admin_invoices_report(session_token)
    return (vals + [_format_admin_tax_info_md(), "", summary, rows, btn_upd, _format_discount_table_rows()]
            + _extract_trial_values(settings) + [""])


def do_sync_tier_ui(session_token):
    """Sinkronkan kontrol & batas fitur sesuai tier terbaru (setelah upgrade / refresh / auto-downgrade)."""
    noop = (gr.update(),) * 23
    if not session_token:
        return noop
    try:
        user, tier_cfg, is_unlimited = get_user_context(session_token)
    except gr.Error:
        return noop

    username = user["username"]
    role = user["role"]
    tier = user["tier"]
    is_admin = (role == "admin")

    allowed_models = get_allowed_models(tier, for_img2img=False)
    default_model = allowed_models[0]
    allowed_aspects = get_allowed_aspect_ratios(tier)
    aspect_label, def_w, def_h = _pick_default_size(default_model, allowed_aspects)

    info = MODELS[default_model]
    max_steps = int(tier_cfg.get("max_steps", 50))
    def_steps = min(int(info["default_steps"]), max_steps)
    def_guidance = float(info["default_guidance"])
    max_count = int(tier_cfg.get("max_count", 1))

    allowed_img2img = get_allowed_models(tier, for_img2img=True)
    def_i2i_model = allowed_img2img[0] if allowed_img2img else None
    def_i2i_steps = min(int(MODELS[def_i2i_model]["default_steps"]), max_steps) if def_i2i_model else 25
    def_i2i_guidance = float(MODELS[def_i2i_model]["default_guidance"]) if def_i2i_model else 7.0

    header = _format_header(username, role, tier, is_unlimited, user.get("tier_expires_at"))
    bal_md = status_markdown(username, tier=tier, unlimited=is_unlimited)
    cost_md = update_cost_preview(session_token, default_model, def_steps, def_w, def_h)
    i2i_cost_md = (
        update_img2img_cost_preview(session_token, def_i2i_model, def_i2i_steps, 0.7)
        if def_i2i_model
        else ""
    )
    model_info_text = update_model_info(session_token, default_model) if tier_cfg.get("allow_model_info", False) else ""

    return (
        header,                                                                                     # 0  user_header_md
        bal_md,                                                                                     # 1  balance_display
        gr.update(choices=allowed_models, value=default_model),                                     # 2  model_dropdown
        gr.update(visible=bool(tier_cfg.get("allow_model_info")), value=model_info_text),           # 3  model_info
        cost_md,                                                                                    # 4  cost_preview
        gr.update(visible=bool(tier_cfg.get("allow_recipe_load"))),                                 # 5  recipe_accordion
        gr.update(visible=bool(tier_cfg.get("allow_negative_edit"))),                               # 6  negative_group
        gr.update(visible=bool(tier_cfg.get("allow_parsed_preview"))),                              # 7  parsed_accordion
        gr.update(visible=bool(tier_cfg.get("allow_steps_edit")), maximum=max_steps, value=def_steps),   # 8  steps_slider
        gr.update(visible=bool(tier_cfg.get("allow_guidance_edit")), value=def_guidance),           # 9  guidance_slider
        gr.update(choices=[lbl for lbl, _, _ in allowed_aspects], value=aspect_label),              # 10 aspect_dropdown
        f'<span class="ci-res-meta">Resolusi aktif: {def_w} &times; {def_h} px</span>',             # 11 resolution_preview
        gr.update(visible=is_admin, value=def_w),                                                   # 12 width_slider
        gr.update(visible=is_admin, value=def_h),                                                   # 13 height_slider
        gr.update(visible=bool(tier_cfg.get("allow_seed_edit"))),                                   # 14 seed_box
        gr.update(visible=(max_count > 1), maximum=max(2, max_count), value=1),                     # 15 count_slider
        gr.update(visible=bool(tier_cfg.get("allow_face_restore")), value=False),                   # 16 fix_faces_checkbox
        gr.update(visible=bool(tier_cfg.get("allow_recipe_load"))),                                 # 17 load_to_form_btn
        gr.update(visible=bool(tier_cfg.get("allow_img2img"))),                                     # 18 tab_img2img
        gr.update(choices=allowed_img2img, value=def_i2i_model),                                    # 19 img2img_model
        gr.update(maximum=max_steps, value=def_i2i_steps),                                          # 20 img2img_steps
        gr.update(interactive=bool(tier_cfg.get("allow_guidance_edit")), value=def_i2i_guidance),   # 21 img2img_guidance
        i2i_cost_md,                                                                                # 22 img2img_cost_preview
    )


# ═══════════════════════════════════════════════════════════════
# MAIN UI
# ═══════════════════════════════════════════════════════════════

default_init_model = MODEL_NAMES[0]

_APP_THEME_STYLE = """
html[data-app-theme] #app-theme-choice {
    display: inline-flex; align-items: center; gap: .45rem; flex-wrap: wrap;
    max-width: 100%; color: var(--ci-text-secondary); font-size: .84rem; font-weight: 600;
}
html[data-app-theme] #app-theme-select {
    max-width: 100%; min-height: 2.25rem; padding: .3rem .55rem;
    background: var(--ci-input-bg); color: var(--ci-text);
    border: 1px solid var(--ci-input-border); border-radius: var(--ci-radius-sm);
}
@media (max-width: 900px) {
    html[data-app-theme] .ci-topbar .ci-nav-actions { flex: 1 1 100%; min-width: 0; gap: .5rem; }
}
@media (max-width: 520px) {
    html[data-app-theme] #app-theme-choice { flex: 1 1 100%; width: 100%; justify-content: space-between; }
    html[data-app-theme] #app-theme-select { flex: 1 1 140px; min-width: 0; }
}

html[data-app-theme="modern"] {
    --app-bg: #090e1a; --app-card: #101828; --app-raised: #172238;
    --app-border: #33445e; --app-accent: #60a5fa; --app-radius: 12px;
    --app-text: #ecf4ff; --app-muted: #b3c4db;
}
html[data-app-theme="old"] {
    --app-bg: #211b15; --app-card: #282018; --app-raised: #382d20;
    --app-border: #8f6e3f; --app-accent: #e9bc7a; --app-radius: 4px;
    --app-text: #f8ead3; --app-muted: #d4bea2;
    --app-texture: repeating-linear-gradient(0deg, #b68d4c12 0 1px, transparent 1px 5px);
}
html[data-app-theme="cyberpunk"] {
    --app-bg: #04070d; --app-card: #0b111d; --app-raised: #101828;
    --app-border: #1e2e44; --app-accent: #22d3ee; --app-radius: 2px;
    --app-text: #e9f7ff; --app-muted: #a6bdd3;
    --app-texture: repeating-linear-gradient(90deg, #00d4e60a 0 1px, transparent 1px 32px);
}
html[data-app-theme="steampunk"] {
    --app-bg: #0e1012; --app-card: #1b1c1d; --app-raised: #29231f;
    --app-border: #776051; --app-accent: #d96f32; --app-radius: 5px;
    --app-text: #fbebd9; --app-muted: #cfbfb0;
    --app-texture: repeating-linear-gradient(0deg, #d8a43e0d 0 1px, transparent 1px 4px);
}
html[data-app-theme="solarpunk"] {
    --app-bg: #071713; --app-card: #0d2922; --app-raised: #17372c;
    --app-border: rgba(224,180,76,0.42); --app-accent: #f3cb6c; --app-radius: 14px;
    --app-text: #f0faef; --app-muted: #bbd8cb;
    --app-texture: repeating-linear-gradient(60deg, #69d5b211 0 1px, transparent 1px 40px);
}

html[data-app-theme]:not([data-app-theme="default"]),
html[data-app-theme]:not([data-app-theme="default"]) .gradio-container {
    color-scheme: dark !important;
    --ci-bg: var(--app-bg); --ci-topbar-bg: var(--app-card);
    --ci-surface: var(--app-card); --ci-surface-subtle: var(--app-bg);
    --ci-surface-elevated: var(--app-raised); --ci-surface-muted: var(--app-raised);
    --ci-surface-hover: var(--app-raised); --ci-row-hover: var(--app-raised);
    --ci-input-bg: var(--app-bg); --ci-input-border: var(--app-border);
    --ci-border: var(--app-border); --ci-border-strong: var(--app-border);
    --ci-text: var(--app-text); --ci-text-heading: var(--app-text);
    --ci-text-secondary: var(--app-muted); --ci-text-muted: var(--app-muted);
    --ci-placeholder: var(--app-muted); --ci-btn-sec-text: var(--app-text);
    --ci-btn-sec-bg: var(--app-card); --ci-btn-sec-hover: var(--app-raised);
    --ci-btn-sec-border: var(--app-border); --ci-pw-hover-bg: var(--app-raised);
    --ci-accent: var(--app-accent); --ci-accent-hover: var(--app-accent);
    --ci-accent-text: var(--app-accent); --ci-accent-border: var(--app-border);
    --ci-accent-soft: var(--app-raised); --ci-accent-ring: var(--app-accent);
    --ci-tab-hover-bg: var(--app-raised); --ci-tab-active-bg: var(--app-card);
    --ci-scroll-track: var(--app-bg); --ci-scroll-thumb: var(--app-border);
    --ci-scroll-thumb-hover: var(--app-muted); --ci-track-bg: var(--app-raised);
    --ci-radius-sm: min(var(--app-radius), 8px);
    --ci-radius-md: var(--app-radius); --ci-radius-lg: var(--app-radius);
    --ci-plan-featured-bg: var(--app-raised); --ci-plan-ultra-bg: var(--app-card);
    --ci-plan-featured-border: var(--app-accent); --ci-plan-ultra-border: var(--app-border);
    --ci-success-bg: #12392c; --ci-success-text: #a5efd5; --ci-success-border: #387d64;
    --ci-warn-bg: #3d2e16; --ci-warn-text: #ffe0a2; --ci-warn-strong: #fff0c8; --ci-warn-border: #ba853b;
    --ci-danger-bg: #3b1b22; --ci-danger-text: #ffc4ca; --ci-danger-border: #a5555d;
    --ci-purple-bg: #2d2240; --ci-purple-text: #ddc9fc; --ci-purple-border: #755b9c;
    --ci-shadow-sm: none; --ci-shadow-md: 0 4px 12px #0005;
    --ci-shadow-pop: 0 6px 14px #0007;
    --body-background-fill: var(--app-bg); --body-text-color: var(--app-text);
    --body-text-color-subdued: var(--app-muted);
    --block-background-fill: var(--app-card); --block-border-color: var(--app-border);
    --block-radius: var(--app-radius); --border-color-primary: var(--app-border);
    --background-fill-primary: var(--app-card); --background-fill-secondary: var(--app-raised);
    --input-background-fill: var(--app-bg); --input-border-color: var(--app-border);
    --input-placeholder-color: var(--app-muted); --input-radius: var(--ci-radius-sm);
    --table-even-background-fill: var(--app-card); --table-odd-background-fill: var(--app-raised);
    --table-border-color: var(--app-border); --table-row-focus: var(--app-raised);
    --slider-color: var(--app-accent); --link-text-color: var(--app-accent);
    --link-text-color-visited: var(--app-accent); --link-text-color-hover: var(--app-text);
}
html[data-app-theme]:not([data-app-theme="default"]),
html[data-app-theme]:not([data-app-theme="default"]) body {
    background-color: var(--app-bg) !important;
    background-image: var(--app-texture, none) !important;
    background-attachment: scroll !important;
}
html[data-app-theme]:not([data-app-theme="default"]) .ci-topbar {
    backdrop-filter: none; -webkit-backdrop-filter: none;
}
html[data-app-theme]:not([data-app-theme="default"]) .gradio-container button.primary {
    color: var(--app-bg) !important;
}
html[data-app-theme="old"] :is(.ci-brand-name, .ci-auth-title, .ci-plan-name, .prose h1, .prose h2,
    .prose h3, .prose h4, .gradio-container label > span, .label-wrap span) {
    font-family: "Palatino Linotype", "Book Antiqua", Palatino, Georgia, serif;
}
html[data-app-theme="old"] .ci-topbar { border: 3px double #b68d4c; }
html[data-app-theme="steampunk"] .ci-topbar { border: 2px solid #d8a43e; }
html[data-app-theme="steampunk"] .ci-brand-tag { border-color: #3fa38d; color: #a2e4d5 !important; }
html[data-app-theme="solarpunk"] .ci-topbar { box-shadow: inset 0 1px rgba(255,238,178,0.35); }
html[data-app-theme="solarpunk"] .ci-brand-tag { color: #81e0c3 !important; }

@media (prefers-reduced-motion: reduce) {
    html[data-app-theme], html[data-app-theme] body,
    html[data-app-theme] .gradio-container *,
    html[data-app-theme] .gradio-container *::before,
    html[data-app-theme] .gradio-container *::after {
        transition: none !important; animation-duration: .001ms !important;
        animation-iteration-count: 1 !important; scroll-behavior: auto !important;
    }
}
"""

_APP_THEME_JS = """
const select = element.querySelector('#app-theme-select');
const manualToggle = element.querySelector('[data-ci-theme-toggle]');
const root = document.documentElement;
const styleKey = 'celeste_app_theme_style';
const systemKey = 'celeste_app_follow_system';
const sharedKey = 'celeste_theme_mode';
const styles = ['default', 'modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
const systemScheme = window.matchMedia('(prefers-color-scheme: dark)');
let followsSystem = false;
let sharedMode = root.getAttribute('data-ci-theme') === 'light' ? 'light' : 'dark';

// Local display changes never write the shared light/dark preference.
function applyBaseMode(mode) {
    const dark = mode === 'dark';
    const background = dark ? '#0b1120' : '#f4f6f9';
    root.setAttribute('data-ci-theme', mode);
    root.style.colorScheme = mode;
    root.style.backgroundColor = background;
    document.body.style.backgroundColor = background;
    for (const node of [root, document.body, element.closest('.gradio-container')]) {
        node?.classList.toggle('dark', dark);
    }
}

function syncSystemMode() {
    if (!followsSystem) return;
    const mode = systemScheme.matches ? 'dark' : 'light';
    if (root.getAttribute('data-ci-theme') !== mode) applyBaseMode(mode);
}

const themeObserver = new MutationObserver(syncSystemMode);

function applyChoice(choice) {
    if (followsSystem) {
        themeObserver.disconnect();
        applyBaseMode(sharedMode);
    }
    followsSystem = choice === 'system';
    const style = styles.includes(choice) ? choice : 'default';
    select.value = followsSystem ? 'system' : style;
    root.setAttribute('data-app-theme', style);
    if (followsSystem) {
        sharedMode = root.getAttribute('data-ci-theme') === 'light' ? 'light' : 'dark';
        syncSystemMode();
        themeObserver.observe(root, {attributeFilter: ['data-ci-theme']});
    }
}

let initialChoice = 'default';
try {
    const saved = localStorage.getItem(styleKey);
    if (styles.includes(saved)) initialChoice = saved;
    if (saved === 'default' && localStorage.getItem(systemKey) === '1') initialChoice = 'system';
} catch {
    initialChoice = 'default';
}
applyChoice(initialChoice);

select.addEventListener('change', () => {
    applyChoice(select.value);
    try {
        localStorage.setItem(styleKey, root.getAttribute('data-app-theme'));
        localStorage.setItem(systemKey, followsSystem ? '1' : '0');
    } catch {}
});
manualToggle.addEventListener('click', () => {
    if (!followsSystem) return;
    // Let the existing delegated handler toggle from the currently displayed mode.
    followsSystem = false;
    themeObserver.disconnect();
    select.value = 'default';
    try { localStorage.setItem(systemKey, '0'); } catch {}
});
systemScheme.addEventListener('change', syncSystemMode);
window.addEventListener('storage', (event) => {
    if (event.key === sharedKey && (event.newValue === 'light' || event.newValue === 'dark')) {
        sharedMode = event.newValue;
    }
});
"""

_app_blocks_kwargs = {"title": "CelesteImperia — AI Image Studio"}
if "theme" not in inspect.signature(gr.mount_gradio_app).parameters:
    _app_blocks_kwargs["theme"] = APP_THEME
    _app_blocks_kwargs["css"] = APP_CSS
    _app_blocks_kwargs["js"] = UI_ENHANCE_JS
    _app_blocks_kwargs["head"] = DARK_MODE_HEAD

with gr.Blocks(**_app_blocks_kwargs) as demo:
    gr.HTML("""
        <div class="ci-topbar">
            <div class="ci-brand-group">
                <div class="ci-brand-row">
                    <span class="ci-brand-name">CELESTE IMPERIA</span>
                    <span class="ci-brand-tag">AI Image Studio</span>
                </div>
                <p class="ci-brand-sub">Platform pembuatan dan transformasi gambar berbasis model AI lokal pada perangkat Anda.</p>
            </div>
            <div class="ci-nav-actions">
                <button type="button" class="ci-theme-btn" data-ci-theme-toggle aria-label="Beralih ke mode terang">
                    <span class="ci-theme-icon"></span>
                    <span class="ci-theme-label">Mode Terang</span>
                </button>
                <label id="app-theme-choice" for="app-theme-select">
                    Gaya tampilan
                    <select id="app-theme-select">
                        <option value="default">Bawaan portal</option>
                        <option value="system">Sistem</option>
                        <option value="modern">Modern</option>
                        <option value="old">Old</option>
                        <option value="cyberpunk">Cyberpunk</option>
                        <option value="steampunk">Steampunk</option>
                        <option value="solarpunk">Solarpunk</option>
                    </select>
                </label>
                <a class="ci-nav-link ci-nav-link-outline" href="/work/">Work Hub</a>
                <a class="ci-nav-link ci-nav-link-outline" href="/bank/">Celeste Bank</a>
            </div>
        </div>
    """, head=f"<style>{_APP_THEME_STYLE}</style>", js_on_load=_APP_THEME_JS)

    vault_id_state = gr.BrowserState(
        default_value="",
        storage_key="celeste_vault_id_v1",
        secret=get_browser_state_secret(),
    )
    session_token_state = gr.State("")
    tab_active_user_box = gr.Textbox(value="", visible=False, elem_id="ci-tab-user-app")
    add_acc_open_state = gr.State(False)
    selected_recipe_state = gr.State(None)
    pending_checkout_state = gr.State(None)

    # ═══════════════════════════════════════════════════════════
    #  HALAMAN LOGIN / SETUP ADMIN PERTAMA
    # ═══════════════════════════════════════════════════════════
    with gr.Column(visible=True, elem_classes=["ci-auth-wrapper"]) as auth_view:
        gr.HTML("""
            <div class="ci-auth-header">
                <h2 class="ci-auth-title">Akses Ruang Kerja Studio</h2>
                <p class="ci-auth-subtitle">Silakan autentikasi akun Anda untuk mulai membuat dan mengelola karya.</p>
            </div>
        """)
        auth_mode_md = gr.Markdown("Memuat status akun...")

        with gr.Group(visible=False) as setup_group:
            setup_username = gr.Textbox(
                label="Username Administrator",
                placeholder="Contoh: admin (huruf kecil, angka, _ atau -)",
            )
            setup_password = gr.Textbox(
                label="Password Administrator",
                type="password",
                placeholder="Minimal 6 karakter",
            )
            setup_password_confirm = gr.Textbox(
                label="Konfirmasi Password",
                type="password",
                placeholder="Ulangi password",
            )
            setup_btn = gr.Button("Buat Akun Administrator", variant="primary")
            setup_status = gr.HTML("")

        with gr.Group(visible=False) as login_register_group:
            with gr.Tabs():
                with gr.TabItem("Masuk"):
                    login_username = gr.Textbox(
                        label="Username",
                        placeholder="Masukkan username Anda",
                    )
                    login_password = gr.Textbox(
                        label="Password",
                        type="password",
                        placeholder="Masukkan password",
                    )
                    login_btn = gr.Button("Masuk ke Studio", variant="primary")
                    login_status = gr.HTML("")

                with gr.TabItem("Daftar Akun"):
                    reg_info_md = gr.Markdown("")
                    reg_username = gr.Textbox(
                        label="Username Baru",
                        placeholder="3–24 karakter: huruf kecil, angka, _ atau -",
                    )
                    reg_password = gr.Textbox(
                        label="Password",
                        type="password",
                        placeholder="Minimal 6 karakter",
                    )
                    reg_password_confirm = gr.Textbox(
                        label="Konfirmasi Password",
                        type="password",
                        placeholder="Ulangi password",
                    )
                    reg_btn = gr.Button("Buat Akun Baru", variant="primary")
                    reg_status = gr.HTML("")

    # ═══════════════════════════════════════════════════════════
    #  HALAMAN UTAMA APLIKASI (HANYA SETELAH LOGIN)
    # ═══════════════════════════════════════════════════════════
    with gr.Column(visible=False) as app_view:
        with gr.Row(elem_classes=["ci-account-bar"]):
            user_header_md = gr.Markdown("", scale=2)
            admin_unlimited_toggle = gr.Checkbox(
                label="Mode Unlimited Kredit (Admin)",
                value=True,
                visible=False,
                scale=1,
            )
            account_switcher_dd = AccountDropdown(
                label="Akun Aktif",
                choices=[],
                value=None,
                allow_custom_value=False,
                scale=1,
                min_width=185,
                container=False,
            )
            toggle_add_account_btn = gr.Button("+ Tambah Akun", variant="secondary", scale=0)
            logout_btn = gr.Button("Keluar", variant="secondary", scale=0)
            logout_all_btn = gr.Button("Keluar Semua", variant="stop", visible=False, scale=0)

        with gr.Column(visible=False, elem_classes=["ci-card", "ci-add-account-panel"]) as add_account_panel:
            add_reg_switched_flag = gr.State(False)
            gr.Markdown(
                "#### Tambah atau Daftarkan Akun di Browser Ini\n"
                "Masuk ke akun lain atau buat akun AI Studio baru tanpa keluar dari akun yang sedang aktif. "
                "Daftar akun ini khusus untuk `/app/` (terpisah dari `/bank/`)."
            )
            with gr.Tabs():
                with gr.TabItem("Masuk Akun Lain"):
                    with gr.Row():
                        add_acc_username = gr.Textbox(
                            label="Username",
                            placeholder="Masukkan username akun lain",
                            min_width=200,
                        )
                        add_acc_password = gr.Textbox(
                            label="Password",
                            type="password",
                            placeholder="Masukkan password",
                            min_width=200,
                        )
                    with gr.Row():
                        add_acc_submit_btn = gr.Button("Masuk & Tambah Akun", variant="primary", scale=1)
                        add_acc_cancel_btn = gr.Button("Tutup", variant="secondary", scale=0)
                    add_acc_status = gr.Markdown("")

                with gr.TabItem("Daftar Akun Baru"):
                    add_reg_info_md = gr.Markdown("")
                    add_reg_username = gr.Textbox(
                        label="Username Baru",
                        placeholder="3–24 karakter: huruf kecil, angka, _ atau -",
                    )
                    with gr.Row():
                        add_reg_password = gr.Textbox(
                            label="Password",
                            type="password",
                            placeholder="Minimal 6 karakter",
                            min_width=200,
                        )
                        add_reg_confirm = gr.Textbox(
                            label="Konfirmasi Password",
                            type="password",
                            placeholder="Ulangi password",
                            min_width=200,
                        )
                    add_reg_switch_cb = gr.Checkbox(
                        label="Langsung beralih ke akun baru",
                        value=True,
                    )
                    with gr.Row():
                        add_reg_submit_btn = gr.Button("Buat & Tambahkan Akun", variant="primary", scale=1)
                        add_reg_cancel_btn = gr.Button("Tutup", variant="secondary", scale=0)
                    add_reg_status = gr.Markdown("")

        with gr.Tabs() as main_tabs:
            # ═══════════════════════════════════════════════════
            #  TAB 1: STUDIO GENERATE
            # ═══════════════════════════════════════════════════
            with gr.TabItem("Studio Generate", id="tab_generate"):
                with gr.Row(elem_classes=["ci-app-two-col"]):
                    with gr.Column(scale=1, min_width=280, elem_classes=["ci-card"]):
                        with gr.Column(elem_classes=["ci-subtle-box"]):
                            balance_display = gr.Markdown("")
                            cost_preview = gr.Markdown("")

                        model_dropdown = gr.Dropdown(
                            choices=MODEL_NAMES,
                            value=default_init_model,
                            label="Model AI",
                        )

                        model_info = gr.Textbox(
                            label="Spesifikasi Model",
                            value="",
                            interactive=False,
                            lines=2,
                            visible=False,
                        )

                        prompt_box = gr.Textbox(
                            label="Prompt Utama",
                            placeholder="Contoh: architectural photography of a modern glass pavilion, soft natural daylight, detailed",
                            lines=3,
                        )
                        prompt_token_display = gr.HTML(
                            value="",
                            label="Token Prompt",
                        )

                        with gr.Group(visible=False) as negative_group:
                            negative_box = gr.Textbox(
                                label="Negative Prompt",
                                value=DEFAULT_NEGATIVE,
                                lines=2,
                            )
                            negative_token_display = gr.HTML(
                                value="",
                                label="Token Negative",
                            )

                        aspect_dropdown = gr.Dropdown(
                            choices=[label for label, _, _ in ASPECT_RATIOS],
                            value="512×512 | 1:1",
                            label="Rasio Aspek & Ukuran",
                            allow_custom_value=False,
                        )

                        resolution_preview = gr.HTML(
                            value='<span class="ci-res-meta">Resolusi aktif: 512 &times; 512 px</span>',
                            label="Resolusi",
                        )

                        with gr.Row():
                            steps_slider = gr.Slider(
                                minimum=1, maximum=50, step=1, value=25, label="Steps", visible=False, min_width=150
                            )
                            guidance_slider = gr.Slider(
                                minimum=1.0, maximum=15.0, step=0.5, value=7.0, label="Guidance Scale", visible=False, min_width=150
                            )

                        with gr.Row():
                            width_slider = gr.Number(
                                minimum=256, maximum=2048, step=8, value=512, label="Lebar (px)", visible=False, min_width=140
                            )
                            height_slider = gr.Number(
                                minimum=256, maximum=2048, step=8, value=512, label="Tinggi (px)", visible=False, min_width=140
                            )

                        seed_box = gr.Number(
                            label="Seed (-1 untuk acak)",
                            value=-1,
                            precision=0,
                            visible=False,
                        )

                        count_slider = gr.Slider(
                            minimum=1, maximum=1000, step=1, value=1,
                            label="Jumlah Gambar (diproses berurutan)",
                            visible=False,
                        )

                        fix_faces_checkbox = gr.Checkbox(
                            label="Pemulihan Wajah Otomatis (GFPGAN)",
                            value=False,
                            visible=False,
                        )

                        with gr.Accordion("Impor Pengaturan dari Gambar PNG", open=False, visible=False) as recipe_accordion:
                            gr.Markdown(
                                "Unggah file PNG hasil pembuatan dari studio ini untuk memuat ulang parameter ke formulir."
                            )
                            recipe_upload = gr.Image(label="Unggah File PNG", type="filepath")
                            load_recipe_btn = gr.Button("Muat Pengaturan Gambar", variant="secondary")

                        with gr.Accordion("Statistik Penggunaan Akun", open=False, visible=False) as user_stats_accordion:
                            user_stats_btn = gr.Button("Tampilkan Statistik", variant="secondary")
                            user_stats_md = gr.Markdown("")

                        with gr.Accordion("Manajemen Kredit Cepat (Admin)", open=False, visible=False) as admin_credit_accordion:
                            topup_target_user = AccountDropdown(
                                choices=[],
                                value=None,
                                label="Akun Target",
                                allow_custom_value=False,
                            )
                            topup_amount = gr.Number(
                                value=100,
                                minimum=1,
                                label="Jumlah Kredit",
                            )
                            with gr.Row():
                                topup_btn = gr.Button("Tambah Kredit", variant="secondary")
                                deduct_btn = gr.Button("Kurangi Kredit", variant="stop")
                            with gr.Row():
                                reset_btn = gr.Button("Reset Kuota Harian", variant="secondary")
                                stats_btn = gr.Button("Ringkasan Seluruh Akun", variant="secondary")
                            usage_md = gr.HTML("")

                        with gr.Accordion("Pratinjau Struktur Prompt (Admin)", open=False, visible=False) as parsed_accordion:
                            parsed_preview = gr.JSON(label="Struktur Terurai")
                            parsed_clean = gr.Textbox(
                                label="Prompt Bersih",
                                lines=2,
                                interactive=False,
                            )

                        with gr.Row():
                            generate_btn = gr.Button("Buat Gambar", variant="primary", scale=2)
                            clear_btn = gr.Button("Bersihkan", variant="secondary", scale=1)

                    with gr.Column(scale=1, min_width=280, elem_classes=["ci-card"]):
                        output_gallery = gr.Gallery(
                            label="Hasil Render",
                            columns=2,
                            object_fit="contain",
                            height="auto",
                        )
                        output_info = gr.Textbox(
                            label="Detail Proses & Metadata",
                            lines=6,
                            interactive=False,
                        )

            # ═══════════════════════════════════════════════════
            #  TAB 2: RIWAYAT KARYA
            # ═══════════════════════════════════════════════════
            with gr.TabItem("Riwayat Karya", id="tab_history"):
                with gr.Column(elem_classes=["ci-card"]):
                    gr.Markdown("### Arsip Riwayat Pembuatan Gambar")
                    gr.Markdown(
                        "Setiap akun memiliki ruang arsip terpisah (Administrator dapat meninjau seluruh arsip). "
                        "Pilih gambar pada galeri untuk melihat parameter pembuatannya."
                    )

                    with gr.Row():
                        history_search = gr.Textbox(
                            label="Filter Kata Kunci Prompt atau Model",
                            placeholder="Contoh: landscape, portrait, deliberate...",
                            lines=1,
                            scale=3,
                            min_width=240,
                        )
                        refresh_history_btn = gr.Button("Perbarui Riwayat", variant="secondary", scale=1)

                    history_empty_html = gr.HTML("")
                    history_gallery = gr.Gallery(
                        label="Galeri Riwayat (klik gambar untuk melihat detail)",
                        columns=4,
                        object_fit="cover",
                        height="500px",
                        elem_classes=["ci-history-gallery"],
                    )
                    history_info = gr.Textbox(
                        label="Parameter Gambar Terpilih",
                        lines=8,
                        interactive=False,
                    )

                    with gr.Row():
                        load_to_form_btn = gr.Button(
                            "Gunakan Pengaturan ke Studio",
                            variant="primary",
                            visible=False,
                        )
                        history_status = gr.Textbox(
                            label="Status Arsip",
                            value="",
                            interactive=False,
                            lines=1,
                        )

            # ═══════════════════════════════════════════════════
            #  TAB 3: IMAGE TO IMAGE (Ultra & Admin)
            # ═══════════════════════════════════════════════════
            with gr.TabItem("Image to Image", id="tab_img2img", visible=False) as tab_img2img:
                with gr.Row(elem_classes=["ci-app-two-col"]):
                    with gr.Column(scale=1, min_width=280, elem_classes=["ci-card"]):
                        gr.Markdown("### Transformasi Gambar ke Gambar")
                        gr.Markdown("Ubah gaya visual gambar sumber menggunakan panduan prompt baru.")
                        img2img_model = gr.Dropdown(
                            choices=[k for k, v in MODELS.items() if v["type"] != "openvino-sdxl"],
                            value=default_init_model,
                            label="Model AI",
                        )
                        input_image = gr.Image(label="Gambar Sumber", type="filepath")
                        img2img_prompt = gr.Textbox(
                            label="Prompt Transformasi",
                            placeholder="Contoh: editorial illustration style, clean linework, balanced palette",
                        )
                        img2img_negative = gr.Textbox(
                            label="Negative Prompt",
                            value=DEFAULT_NEGATIVE,
                        )
                        strength_slider = gr.Slider(
                            0.1, 1.0, value=0.7, step=0.05,
                            label="Intensitas Perubahan (Strength)",
                        )
                        with gr.Row():
                            img2img_steps = gr.Slider(1, 50, value=25, label="Steps", min_width=150)
                            img2img_guidance = gr.Slider(1.0, 15.0, value=7.0, label="Guidance", min_width=150)
                        img2img_seed = gr.Number(value=-1, precision=0, label="Seed (-1 untuk acak)")
                        img2img_cost_preview = gr.Markdown("")
                        with gr.Row():
                            img2img_btn = gr.Button("Proses Transformasi", variant="primary", scale=2)
                            img2img_clear_btn = gr.Button("Bersihkan", variant="secondary", scale=1)

                    with gr.Column(scale=1, min_width=280, elem_classes=["ci-card"]):
                        img2img_output = gr.Image(label="Hasil Transformasi")
                        img2img_info = gr.Textbox(label="Detail Proses & Metadata", lines=6, interactive=False)

            # ═══════════════════════════════════════════════════
            #  TAB 4: PAKET & PEMBAYARAN
            # ═══════════════════════════════════════════════════
            with gr.TabItem("Paket & Pembayaran", id="tab_billing"):
                with gr.Column(elem_classes=["ci-card"]):
                    with gr.Row():
                        sub_status_md = gr.Markdown("", scale=3)
                        billing_refresh_btn = gr.Button("Sinkronkan Status", variant="secondary", scale=0)
                    wallet_status_md = gr.Markdown("")

                gr.HTML("""
                    <div class="ci-notice-banner">
                        <span class="ci-notice-banner-text">
                            <strong>MODE SIMULASI LOKAL</strong> &mdash; Pembayaran paket menggunakan kartu debit virtual dan saldo fiktif dari portal Celeste Bank.
                        </span>
                        <a class="ci-nav-link" href="/bank/" target="_blank" rel="noopener">Buka Celeste Bank</a>
                    </div>
                """)

                plans_html = gr.HTML("")

                with gr.Accordion(
                    "Pembayaran Langganan (Kartu Debit Virtual Celeste Bank)",
                    open=True,
                    visible=False,
                ) as checkout_accordion:
                    with gr.Row():
                        checkout_plan_tier = gr.Radio(
                            choices=["pro", "ultra"],
                            value="pro",
                            label="Pilih Paket Langganan",
                            min_width=220,
                        )
                        checkout_duration = gr.Radio(
                            choices=DURATION_CHOICES,
                            value="30 Hari",
                            label="Durasi Aktif",
                            min_width=220,
                        )

                    checkout_summary_md = gr.HTML("")
                    checkout_completed_flag = gr.State(False)

                    with gr.Row():
                        checkout_card_number_input = gr.Textbox(
                            label="Nomor Kartu Debit (16 digit)",
                            placeholder="9999 1234 5678 4321",
                            max_lines=1,
                            scale=2,
                            min_width=220,
                        )
                        checkout_card_expiry_input = gr.Textbox(
                            label="Masa Berlaku (MM/YY)",
                            placeholder="12/29",
                            max_lines=1,
                            scale=1,
                            min_width=130,
                        )
                        checkout_cvv_input = gr.Textbox(
                            label="CVV (3 digit)",
                            placeholder="123",
                            type="password",
                            max_lines=1,
                            scale=1,
                            min_width=130,
                        )
                    checkout_start_btn = gr.Button(
                        _checkout_btn_label(),
                        variant="primary",
                    )

                    checkout_status_md = gr.HTML("")

                    with gr.Group(visible=False) as checkout_otp_group:
                        checkout_pending_md = gr.Markdown("")
                        with gr.Row():
                            checkout_otp_input = gr.Textbox(
                                label="Kode OTP 6 Digit (lihat pada /bank/ > Kotak Masuk OTP)",
                                placeholder="123456",
                                max_lines=1,
                                scale=2,
                                min_width=220,
                            )
                            checkout_confirm_btn = gr.Button(
                                "Konfirmasi & Bayar",
                                variant="primary",
                                scale=1,
                            )
                            checkout_cancel_btn = gr.Button(
                                "Batalkan",
                                variant="secondary",
                                scale=0,
                            )

                checkout_invoice_html = gr.HTML("")

                with gr.Column(elem_classes=["ci-card"]):
                    gr.Markdown("#### Riwayat Transaksi Langganan")
                    user_invoices_empty_html = gr.HTML("")
                    user_invoices_table = gr.Dataframe(
                        headers=[
                            "Waktu",
                            "No. Invoice",
                            "Paket",
                            "Durasi",
                            "Harga Paket",
                            "Pajak Bank",
                            "Total Dibayar",
                            "Bonus Kredit",
                            "Aktif S/D",
                            "Status",
                        ],
                        datatype=["str", "str", "str", "str", "str", "str", "str", "str", "str", "str"],
                        interactive=False,
                        label="Daftar Invoice Anda",
                        wrap=True,
                        elem_classes=["ci-wide-table"],
                    )

            # ═══════════════════════════════════════════════════
            #  TAB 5: PANEL ADMIN (TAHAP 2 & 3B)
            # ═══════════════════════════════════════════════════
            with gr.TabItem("Panel Admin", id="tab_admin", visible=False) as tab_admin:
                with gr.Column(elem_classes=["ci-card"]):
                    gr.Markdown("### Pusat Administrasi Sistem & Manajemen Akun")
                    gr.Markdown(
                        "Setiap perubahan konfigurasi disimpan ke `app_settings.json` atau `users.json` "
                        "dan langsung diterapkan pada permintaan berikutnya."
                    )

                # 1. Kelola Akun & Ubah Tier
                with gr.Accordion("Manajemen Akun & Masa Aktif Paket", open=True):
                    admin_users_table = gr.Dataframe(
                        headers=["Username", "Role", "Tier", "Masa Aktif", "Dibuat Pada"],
                        datatype=["str", "str", "str", "str", "str"],
                        interactive=False,
                        label="Daftar Seluruh Akun",
                        wrap=True,
                        elem_classes=["ci-wide-table"],
                    )
                    refresh_users_btn = gr.Button("Perbarui Daftar Akun", variant="secondary")

                    with gr.Row():
                        admin_tier_target = AccountDropdown(
                            choices=[],
                            value=None,
                            label="Akun Pengguna (Non-Admin)",
                            allow_custom_value=False,
                            min_width=200,
                        )
                        admin_new_tier_dd = gr.Dropdown(
                            choices=["free", "pro", "ultra"],
                            value="pro",
                            label="Paket Baru",
                            allow_custom_value=False,
                            min_width=180,
                        )
                        admin_tier_duration = gr.Dropdown(
                            choices=["Permanen", "7 Hari", "30 Hari"],
                            value="Permanen",
                            label="Durasi Masa Aktif",
                            min_width=180,
                        )
                    admin_reset_bal_on_tier_cb = gr.Checkbox(
                        label="Sesuaikan kuota harian akun ke paket baru (saldo kantong bonus tetap utuh)",
                        value=True,
                    )
                    save_user_tier_btn = gr.Button("Simpan Perubahan Paket Akun", variant="primary")
                    admin_tier_status = gr.HTML("")

                # 2. Pengaturan Pendaftaran
                with gr.Accordion("Kebijakan Pendaftaran Akun Baru", open=False):
                    admin_allow_reg_cb = gr.Checkbox(
                        label="Buka pendaftaran akun pengguna baru",
                        value=True,
                    )
                    admin_default_tier_dd = gr.Dropdown(
                        choices=["free", "pro", "ultra"],
                        value="free",
                        label="Paket awal otomatis untuk akun baru",
                        allow_custom_value=False,
                    )
                    save_reg_settings_btn = gr.Button("Simpan Kebijakan Pendaftaran", variant="primary")
                    admin_reg_status = gr.HTML("")

                # 3. Harga Kredit & Multiplier Model
                with gr.Accordion("Konfigurasi Biaya Kredit, Resolusi & Multiplier Model", open=False):
                    gr.Markdown(
                        "Formula perhitungan kredit: `ceil(biaya_tier_ukuran × multiplier_model × multiplier_mode)`."
                    )
                    with gr.Row():
                        admin_above_max_cost_num = gr.Number(
                            value=DEFAULT_SETTINGS["above_max_cost"],
                            minimum=1,
                            label="Biaya di atas batas ukuran tertinggi (kredit)",
                        )
                        admin_img2img_mult_num = gr.Number(
                            value=DEFAULT_SETTINGS["img2img_cost_multiplier"],
                            minimum=0.1,
                            step=0.1,
                            label="Multiplier Mode Image to Image",
                        )

                    gr.Markdown("**Tingkatan Luas Resolusi (4 tingkat — diurutkan otomatis berdasarkan luas piksel)**")
                    size_tier_outputs = []
                    for idx in range(SIZE_TIER_COUNT):
                        def_area, def_cost = DEFAULT_SETTINGS["size_tiers"][idx]
                        with gr.Row():
                            area_num = gr.Number(
                                value=def_area,
                                minimum=1,
                                label=f"{DEFAULT_SIZE_SLOT_LABELS[idx]} — Luas maks (px)",
                            )
                            cost_num = gr.Number(
                                value=def_cost,
                                minimum=1,
                                label="Biaya Dasar (kredit)",
                            )
                            size_tier_outputs.extend([area_num, cost_num])

                    gr.Markdown("**Multiplier per Model AI**")
                    model_mult_inputs = []
                    for i in range(0, len(MODEL_NAMES), 2):
                        with gr.Row():
                            for name in MODEL_NAMES[i:i + 2]:
                                def_mult = float(DEFAULT_SETTINGS["model_multipliers"].get(name, 1.0))
                                mult_num = gr.Number(
                                    value=def_mult,
                                    minimum=0.1,
                                    step=0.1,
                                    label=name,
                                )
                                model_mult_inputs.append(mult_num)

                    save_pricing_btn = gr.Button("Simpan Konfigurasi Biaya & Multiplier", variant="primary")
                    admin_price_status = gr.HTML("")

                # 4. Aturan & Akses Fitur per Tier
                with gr.Accordion("Aturan Kuota & Hak Akses Fitur per Paket (Free / Pro / Ultra)", open=False):
                    admin_tier_cfg_selector = gr.Dropdown(
                        choices=["free", "pro", "ultra"],
                        value="free",
                        label="Pilih Paket yang Dikonfigurasi",
                        allow_custom_value=False,
                    )
                    with gr.Row():
                        cfg_daily_quota = gr.Number(value=30, minimum=1, label="Kuota Harian (kredit)")
                        cfg_max_per_run = gr.Number(value=10, minimum=1, label="Batas Kredit per Proses")
                        cfg_max_count = gr.Number(value=1, minimum=1, label="Maks. Gambar per Proses")
                    with gr.Row():
                        cfg_max_area = gr.Dropdown(
                            choices=[label for label, _ in RESOLUTION_CAP_OPTIONS],
                            value=RESOLUTION_CAP_OPTIONS[1][0],
                            label="Batas Resolusi Maksimal",
                            allow_custom_value=False,
                        )
                        cfg_max_steps = gr.Slider(minimum=1, maximum=50, step=1, value=25, label="Maks. Steps")

                    cfg_allowed_models = gr.CheckboxGroup(
                        choices=MODEL_NAMES,
                        value=[],
                        label="Model AI yang Diizinkan (minimal 1)",
                    )

                    gr.Markdown("**Hak Akses Fitur Studio**")
                    with gr.Row():
                        cfg_allow_face_restore = gr.Checkbox(label="Pemulihan Wajah (GFPGAN)", value=False)
                        cfg_allow_img2img = gr.Checkbox(label="Studio Image to Image", value=False)
                        cfg_allow_recipe_load = gr.Checkbox(label="Impor Metadata PNG & Riwayat", value=False)
                        cfg_recipe_own_only = gr.Checkbox(label="Batasi impor hanya karya milik sendiri", value=True)
                    with gr.Row():
                        cfg_allow_negative_edit = gr.Checkbox(label="Ubah Negative Prompt", value=False)
                        cfg_allow_steps_edit = gr.Checkbox(label="Ubah Steps", value=False)
                        cfg_allow_guidance_edit = gr.Checkbox(label="Ubah Guidance Scale", value=False)
                        cfg_allow_seed_edit = gr.Checkbox(label="Ubah Seed", value=False)
                    with gr.Row():
                        cfg_allow_lora = gr.Checkbox(label="Dukungan Sintaks LoRA", value=False)
                        cfg_allow_advanced_stats = gr.Checkbox(label="Rincian statistik per model", value=False)

                    save_tier_rules_btn = gr.Button("Simpan Aturan Paket", variant="primary")
                    admin_rule_status = gr.HTML("")

                # 5. Harga Paket Langganan & Bonus 30 Hari
                with gr.Accordion("Harga Paket Langganan & Persentase Bonus 30 Hari", open=False):
                    gr.Markdown(
                        "Atur harga simulasi paket **7 hari / 30 hari** serta persentase bonus kredit "
                        "sekali pakai untuk pembelian 30 hari (dihitung dari kuota harian paket)."
                    )
                    with gr.Row():
                        admin_pro_7d = gr.Number(
                            value=DEFAULT_SETTINGS["subscription_plans"]["pro"]["price_7d"],
                            minimum=0,
                            label="Harga PRO — 7 Hari (Rp)",
                        )
                        admin_pro_30d = gr.Number(
                            value=49000,
                            minimum=0,
                            label="Harga PRO — 30 Hari (Rp)",
                        )
                    with gr.Row():
                        admin_ultra_7d = gr.Number(
                            value=DEFAULT_SETTINGS["subscription_plans"]["ultra"]["price_7d"],
                            minimum=0,
                            label="Harga ULTRA — 7 Hari (Rp)",
                        )
                        admin_ultra_30d = gr.Number(
                            value=99000,
                            minimum=0,
                            label="Harga ULTRA — 30 Hari (Rp)",
                        )
                    admin_bonus_30d_pct = gr.Number(
                        value=20,
                        minimum=0,
                        maximum=500,
                        label="Persentase Bonus 30 Hari (% dari Kuota Harian)",
                    )
                    admin_require_otp_cb = gr.Checkbox(
                        value=True,
                        label="Wajibkan verifikasi OTP 6 digit di Celeste Bank saat checkout",
                    )
                    admin_merchant_account_input = gr.Textbox(
                        value="",
                        label="Rekening Tujuan Settlement Celeste Bank (Akun Nasabah Biasa — bukan Admin Bank)",
                        placeholder="contoh: 8801-1234-5678 atau admin_studio (akun nasabah /bank)",
                    )
                    admin_bank_tax_info_md = gr.Markdown("")
                    admin_save_sub_btn = gr.Button(
                        "Simpan Harga Paket, Bonus & Rekening Merchant",
                        variant="primary",
                    )
                    admin_sub_status_md = gr.HTML("")

                # 5B. Pengaturan Diskon Paket Langganan Dinamis
                with gr.Accordion("Pengaturan Diskon Paket Langganan (Dinamis)", open=False):
                    with gr.Row():
                        gr.Markdown(
                            "Atur diskon **persentase (%)** atau **nominal tetap (Rp)** per paket & durasi "
                            "(atau semua durasi sekaligus). Masa berlaku bersifat opsional (`YYYY-MM-DD`, inklusif). "
                            "Harga akhir tidak pernah di bawah **Rp 0**, dan riwayat transaksi lama tidak berubah.",
                            scale=3,
                        )
                        admin_disc_refresh_btn = gr.Button("Muat Ulang Diskon", variant="secondary", scale=0)
                    admin_disc_table = gr.Dataframe(
                        headers=["Paket & Durasi", "Harga Asli", "Diskon", "Masa Berlaku", "Status", "Harga Akhir"],
                        datatype=["str", "str", "str", "str", "str", "str"],
                        interactive=False,
                        label="Ringkasan Status Diskon Aktif",
                        wrap=True,
                        elem_classes=["ci-wide-table"],
                    )
                    with gr.Row():
                        admin_disc_target_dd = gr.Dropdown(
                            choices=DISCOUNT_TARGET_CHOICES,
                            value="pro_30d",
                            allow_custom_value=False,
                            label="Target Paket & Durasi",
                            scale=2,
                        )
                        admin_disc_enabled_cb = gr.Checkbox(value=False, label="Aktifkan Diskon", scale=1)
                    with gr.Row():
                        admin_disc_type_radio = gr.Radio(
                            choices=[("Persentase (%)", "percent"), ("Nominal Tetap (Rp)", "fixed")],
                            value="percent",
                            label="Tipe Diskon",
                            scale=2,
                        )
                        admin_disc_value_num = gr.Number(
                            value=0,
                            minimum=0,
                            label="Nilai Diskon (% maks 100 / Rp)",
                            scale=1,
                        )
                        admin_disc_label_tb = gr.Textbox(
                            value="",
                            label="Label Promo (Opsional)",
                            placeholder="Contoh: Promo Akhir Tahun",
                            scale=2,
                        )
                    with gr.Row():
                        admin_disc_start_tb = gr.Textbox(
                            value="",
                            label="Tanggal Mulai (YYYY-MM-DD, opsional)",
                            placeholder="Kosong = langsung berlaku",
                        )
                        admin_disc_end_tb = gr.Textbox(
                            value="",
                            label="Tanggal Berakhir (YYYY-MM-DD, opsional)",
                            placeholder="Kosong = tanpa batas akhir",
                        )
                    with gr.Row():
                        admin_disc_save_btn = gr.Button("Simpan Diskon", variant="primary")
                        admin_disc_disable_btn = gr.Button("Nonaktifkan Diskon", variant="stop")
                    admin_disc_status_md = gr.HTML("")

                with gr.Accordion("Pengaturan Diskon Trial User Baru", open=False):
                    admin_trial_enabled = gr.Checkbox(label="Aktifkan Trial PRO")
                    with gr.Row():
                        admin_trial_price = gr.Textbox(label="Harga Trial (Rp)", max_lines=1)
                        admin_trial_days = gr.Textbox(label="Durasi Trial (hari)", max_lines=1)
                        admin_trial_label = gr.Textbox(label="Label Penawaran", max_lines=1)
                    with gr.Row():
                        admin_trial_pro_7d = gr.Textbox(label="Harga Reguler PRO 7 Hari (Rp)", max_lines=1)
                        admin_trial_ultra_7d = gr.Textbox(label="Harga Reguler ULTRA 7 Hari (Rp)", max_lines=1)
                    with gr.Row():
                        admin_trial_save_btn = gr.Button("Simpan Pengaturan Trial", variant="primary")
                        admin_trial_refresh_btn = gr.Button("Muat Ulang Pengaturan Trial", variant="secondary")
                    admin_trial_status = gr.HTML("")

                # 6. Laporan Transaksi / Invoice (Read-Only)
                with gr.Accordion("Laporan Transaksi & Invoice Langganan (Read-Only)", open=False):
                    with gr.Row():
                        admin_invoices_summary_md = gr.Markdown("", scale=3)
                        admin_invoices_refresh_btn = gr.Button(
                            "Perbarui Laporan",
                            variant="secondary",
                            scale=0,
                        )
                    admin_invoices_empty_html = gr.HTML("")
                    admin_invoices_table = gr.Dataframe(
                        headers=[
                            "Waktu",
                            "No. Invoice",
                            "User",
                            "Paket",
                            "Durasi",
                            "Harga Paket (Admin)",
                            "Pajak Bank",
                            "Total Dibayar",
                            "Bonus Kredit",
                            "Aktif S/D",
                            "Status",
                        ],
                        datatype=["str", "str", "str", "str", "str", "str", "str", "str", "str", "str", "str"],
                        interactive=False,
                        label="Seluruh Riwayat Invoice Simulasi",
                        wrap=True,
                        elem_classes=["ci-wide-table"],
                    )

                # 7. Reset ke default (konfirmasi 2 langkah inline)
                reset_settings_confirm_cb = gr.Checkbox(
                    value=False,
                    label="Saya yakin ingin mengembalikan seluruh pengaturan aplikasi ke nilai default",
                    elem_classes=["ci-confirm-check"],
                )
                with gr.Row():
                    reset_settings_btn = gr.Button(
                        "Kembalikan Seluruh Pengaturan ke Default",
                        variant="stop",
                        interactive=False,
                    )
                reset_settings_status_html = gr.HTML("")

    # ═══════════════════════════════════════════════════════════
    #  DAFTAR OUTPUT BERSAMA
    # ═══════════════════════════════════════════════════════════
    admin_pricing_outputs = (
        [admin_above_max_cost_num, admin_img2img_mult_num]
        + size_tier_outputs
        + model_mult_inputs
    )

    admin_tier_rule_outputs = [
        cfg_daily_quota,
        cfg_max_per_run,
        cfg_max_area,
        cfg_max_steps,
        cfg_max_count,
        cfg_allowed_models,
        cfg_allow_face_restore,
        cfg_allow_img2img,
        cfg_allow_recipe_load,
        cfg_recipe_own_only,
        cfg_allow_negative_edit,
        cfg_allow_steps_edit,
        cfg_allow_guidance_edit,
        cfg_allow_seed_edit,
        cfg_allow_lora,
        cfg_allow_advanced_stats,
    ]

    session_outputs = (
        [
            session_token_state,      # 0
            auth_view,                # 1
            app_view,                 # 2
            user_header_md,           # 3
            admin_unlimited_toggle,   # 4
            model_dropdown,           # 5
            model_info,               # 6
            balance_display,          # 7
            cost_preview,             # 8
            admin_credit_accordion,   # 9
            topup_target_user,        # 10
            user_stats_accordion,     # 11
            user_stats_md,            # 12
            recipe_accordion,         # 13
            negative_group,           # 14
            negative_box,             # 15
            parsed_accordion,         # 16
            steps_slider,             # 17
            guidance_slider,          # 18
            aspect_dropdown,          # 19
            resolution_preview,       # 20
            width_slider,             # 21
            height_slider,            # 22
            seed_box,                 # 23
            count_slider,             # 24
            fix_faces_checkbox,       # 25
            prompt_token_display,     # 26
            negative_token_display,   # 27
            history_gallery,          # 28
            history_status,           # 29
            load_to_form_btn,         # 30
            tab_img2img,              # 31
            img2img_model,            # 32
            img2img_steps,            # 33
            img2img_guidance,         # 34
            img2img_cost_preview,     # 35
            output_gallery,           # 36
            output_info,              # 37
            img2img_output,           # 38
            img2img_info,             # 39
            selected_recipe_state,    # 40
            history_info,             # 41
            main_tabs,                # 42
            tab_admin,                # 43
            admin_users_table,        # 44
            admin_tier_target,        # 45
            admin_tier_status,        # 46
            admin_allow_reg_cb,       # 47
            admin_default_tier_dd,    # 48
            admin_reg_status,         # 49
            admin_price_status,       # 50
            admin_rule_status,        # 51
            admin_tier_cfg_selector,  # 52
        ]
        + admin_pricing_outputs
        + admin_tier_rule_outputs
        + [
            vault_id_state,
            account_switcher_dd,
            logout_all_btn,
            add_account_panel,
            add_acc_open_state,
            tab_active_user_box,
            usage_md,
        ]
    )

    billing_sync_outputs = [
        sub_status_md,
        wallet_status_md,
        plans_html,
        checkout_accordion,
        checkout_summary_md,
        pending_checkout_state,
        checkout_otp_group,
        checkout_pending_md,
        checkout_status_md,
        checkout_invoice_html,
        user_invoices_table,
        checkout_card_number_input,
        checkout_card_expiry_input,
        checkout_cvv_input,
        checkout_otp_input,
        checkout_start_btn,
        checkout_duration,
    ]

    admin_trial_fields = [
        admin_trial_enabled, admin_trial_price, admin_trial_days, admin_trial_label,
        admin_trial_pro_7d, admin_trial_ultra_7d,
    ]
    admin_trial_outputs = admin_trial_fields + [admin_trial_status]

    admin_billing_sync_outputs = [
        admin_pro_7d,
        admin_pro_30d,
        admin_ultra_7d,
        admin_ultra_30d,
        admin_bonus_30d_pct,
        admin_require_otp_cb,
        admin_merchant_account_input,
        admin_bank_tax_info_md,
        admin_sub_status_md,
        admin_invoices_summary_md,
        admin_invoices_table,
        checkout_start_btn,
        admin_disc_table,
    ] + admin_trial_outputs

    tier_ui_sync_outputs = [
        user_header_md,
        balance_display,
        model_dropdown,
        model_info,
        cost_preview,
        recipe_accordion,
        negative_group,
        parsed_accordion,
        steps_slider,
        guidance_slider,
        aspect_dropdown,
        resolution_preview,
        width_slider,
        height_slider,
        seed_box,
        count_slider,
        fix_faces_checkbox,
        load_to_form_btn,
        tab_img2img,
        img2img_model,
        img2img_steps,
        img2img_guidance,
        img2img_cost_preview,
    ]

    # ═══════════════════════════════════════════════════════════
    #  EVENT HANDLERS
    # ═══════════════════════════════════════════════════════════

    demo.load(
        fn=handle_app_boot,
        inputs=[vault_id_state, tab_active_user_box],
        outputs=session_outputs + [setup_group, login_register_group, auth_mode_md, reg_info_md],
        js=LOAD_TAB_USER_APP_JS,
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=_sync_app_empty_states,
        inputs=[session_token_state, history_search],
        outputs=[history_empty_html, user_invoices_empty_html, admin_invoices_empty_html],
        show_progress="hidden",
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )

    setup_btn.click(
        fn=handle_setup,
        inputs=[vault_id_state, setup_username, setup_password, setup_password_confirm],
        outputs=session_outputs + [setup_status, setup_password, setup_password_confirm],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    login_btn.click(
        fn=handle_login,
        inputs=[vault_id_state, login_username, login_password],
        outputs=session_outputs + [login_status, login_password],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=_sync_app_empty_states,
        inputs=[session_token_state, history_search],
        outputs=[history_empty_html, user_invoices_empty_html, admin_invoices_empty_html],
        show_progress="hidden",
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    login_password.submit(
        fn=handle_login,
        inputs=[vault_id_state, login_username, login_password],
        outputs=session_outputs + [login_status, login_password],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    reg_btn.click(
        fn=handle_register,
        inputs=[reg_username, reg_password, reg_password_confirm],
        outputs=[reg_status, reg_password, reg_password_confirm, reg_username],
    )
    toggle_add_account_btn.click(
        fn=handle_toggle_add_account,
        inputs=[vault_id_state, session_token_state, add_acc_open_state],
        outputs=[
            add_account_panel,
            add_acc_open_state,
            account_switcher_dd,
            logout_all_btn,
            add_acc_status,
            add_acc_password,
            add_reg_info_md,
            add_reg_status,
            add_reg_password,
            add_reg_confirm,
        ],
    )
    add_acc_cancel_btn.click(
        fn=lambda: (gr.update(visible=False), False, "", "", "", "", ""),
        outputs=[
            add_account_panel,
            add_acc_open_state,
            add_acc_status,
            add_acc_password,
            add_reg_status,
            add_reg_password,
            add_reg_confirm,
        ],
    )
    add_reg_cancel_btn.click(
        fn=lambda: (gr.update(visible=False), False, "", "", "", "", ""),
        outputs=[
            add_account_panel,
            add_acc_open_state,
            add_acc_status,
            add_acc_password,
            add_reg_status,
            add_reg_password,
            add_reg_confirm,
        ],
    )
    add_reg_submit_btn.click(
        fn=handle_register_in_app,
        inputs=[
            vault_id_state,
            session_token_state,
            add_reg_username,
            add_reg_password,
            add_reg_confirm,
            add_reg_switch_cb,
            topup_target_user,
            admin_tier_target,
        ],
        outputs=session_outputs + [
            add_reg_status,
            add_reg_username,
            add_reg_password,
            add_reg_confirm,
            add_reg_switched_flag,
        ],
    ).then(
        fn=lambda tok, tier, dur, sw: do_sync_billing_on_session(tok, tier, dur) if sw else (gr.update(),) * len(billing_sync_outputs),
        inputs=[session_token_state, checkout_plan_tier, checkout_duration, add_reg_switched_flag],
        outputs=billing_sync_outputs,
    ).then(
        fn=lambda tok, sw: do_sync_admin_billing_on_session(tok) if sw else [gr.update()] * len(admin_billing_sync_outputs),
        inputs=[session_token_state, add_reg_switched_flag],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    add_reg_confirm.submit(
        fn=handle_register_in_app,
        inputs=[
            vault_id_state,
            session_token_state,
            add_reg_username,
            add_reg_password,
            add_reg_confirm,
            add_reg_switch_cb,
            topup_target_user,
            admin_tier_target,
        ],
        outputs=session_outputs + [
            add_reg_status,
            add_reg_username,
            add_reg_password,
            add_reg_confirm,
            add_reg_switched_flag,
        ],
    ).then(
        fn=lambda tok, tier, dur, sw: do_sync_billing_on_session(tok, tier, dur) if sw else (gr.update(),) * len(billing_sync_outputs),
        inputs=[session_token_state, checkout_plan_tier, checkout_duration, add_reg_switched_flag],
        outputs=billing_sync_outputs,
    ).then(
        fn=lambda tok, sw: do_sync_admin_billing_on_session(tok) if sw else [gr.update()] * len(admin_billing_sync_outputs),
        inputs=[session_token_state, add_reg_switched_flag],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    add_acc_submit_btn.click(
        fn=handle_add_account,
        inputs=[vault_id_state, add_acc_username, add_acc_password],
        outputs=session_outputs + [add_acc_status, add_acc_username, add_acc_password],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    add_acc_password.submit(
        fn=handle_add_account,
        inputs=[vault_id_state, add_acc_username, add_acc_password],
        outputs=session_outputs + [add_acc_status, add_acc_username, add_acc_password],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    account_switcher_dd.input(
        fn=handle_switch_account,
        inputs=[vault_id_state, session_token_state, account_switcher_dd],
        outputs=session_outputs,
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    logout_btn.click(
        fn=handle_logout,
        inputs=[vault_id_state, session_token_state],
        outputs=session_outputs + [setup_group, login_register_group, auth_mode_md, reg_info_md],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )
    logout_all_btn.click(
        fn=handle_logout_all,
        inputs=[vault_id_state, session_token_state],
        outputs=session_outputs + [setup_group, login_register_group, auth_mode_md, reg_info_md],
    ).then(
        fn=do_sync_billing_on_session,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=billing_sync_outputs,
    ).then(
        fn=do_sync_admin_billing_on_session,
        inputs=[session_token_state],
        outputs=admin_billing_sync_outputs,
    ).then(
        fn=None,
        inputs=[tab_active_user_box],
        js=SAVE_TAB_USER_APP_JS,
    )

    admin_unlimited_toggle.input(
        fn=do_toggle_unlimited,
        inputs=[
            session_token_state, admin_unlimited_toggle,
            model_dropdown, steps_slider, width_slider, height_slider,
            img2img_model, img2img_steps, strength_slider,
        ],
        outputs=[user_header_md, balance_display, cost_preview, img2img_cost_preview],
    )

    def _wire_locked_click(btn, fn, inputs, outputs, idle_label=None, idle_label_fn=None, busy_label="Memproses...", extra_after=None):
        """Kunci tombol saat request berjalan untuk mencegah double-submit."""
        def _unlock():
            lbl = idle_label_fn() if idle_label_fn is not None else idle_label
            return gr.update(interactive=True, value=lbl) if lbl is not None else gr.update(interactive=True)

        chain = (
            btn.click(
                fn=lambda: gr.update(interactive=False, value=busy_label),
                outputs=[btn],
                show_progress="hidden",
            )
            .then(
                fn=fn,
                inputs=inputs,
                outputs=outputs,
                trigger_mode="once",
                show_progress="minimal",
            )
        )
        if extra_after is not None:
            after_fn, after_inputs, after_outputs = extra_after
            chain = chain.then(fn=after_fn, inputs=after_inputs, outputs=after_outputs, show_progress="hidden")
        chain.then(fn=_unlock, outputs=[btn], show_progress="hidden")

    # Panel Admin handlers
    refresh_users_btn.click(
        fn=do_refresh_admin_users,
        inputs=[session_token_state, topup_target_user],
        outputs=[admin_users_table, admin_tier_target, topup_target_user, admin_tier_status],
        show_progress="minimal",
    )
    _wire_locked_click(
        save_user_tier_btn,
        do_update_user_tier,
        [session_token_state, admin_tier_target, admin_new_tier_dd, admin_reset_bal_on_tier_cb, admin_tier_duration],
        [admin_tier_status, admin_users_table, admin_tier_target],
        idle_label="Simpan Perubahan Paket Akun",
    )
    _wire_locked_click(
        save_reg_settings_btn,
        do_save_registration_settings,
        [session_token_state, admin_allow_reg_cb, admin_default_tier_dd],
        [admin_reg_status],
        idle_label="Simpan Kebijakan Pendaftaran",
    )
    _wire_locked_click(
        save_pricing_btn,
        do_save_pricing_settings,
        (
            [session_token_state, admin_above_max_cost_num, admin_img2img_mult_num]
            + size_tier_outputs
            + model_mult_inputs
            + [model_dropdown, steps_slider, width_slider, height_slider, img2img_model, img2img_steps, strength_slider]
        ),
        [admin_price_status, cost_preview, img2img_cost_preview] + admin_pricing_outputs,
        idle_label="Simpan Konfigurasi Biaya & Multiplier",
    )
    admin_tier_cfg_selector.input(
        fn=do_load_tier_rules,
        inputs=[session_token_state, admin_tier_cfg_selector],
        outputs=admin_tier_rule_outputs + [admin_rule_status],
        show_progress="minimal",
    )
    _wire_locked_click(
        save_tier_rules_btn,
        do_save_tier_rules,
        [session_token_state, admin_tier_cfg_selector] + admin_tier_rule_outputs,
        [admin_rule_status],
        idle_label="Simpan Aturan Paket",
    )
    reset_settings_confirm_cb.change(
        fn=lambda ok: gr.update(interactive=bool(ok)),
        inputs=[reset_settings_confirm_cb],
        outputs=[reset_settings_btn],
        show_progress="hidden",
    )
    reset_settings_btn.click(
        fn=lambda: gr.update(interactive=False, value="Memproses..."),
        outputs=[reset_settings_btn],
        show_progress="hidden",
    ).then(
        fn=do_reset_all_settings,
        inputs=[
            session_token_state,
            model_dropdown, steps_slider, width_slider, height_slider,
            img2img_model, img2img_steps, strength_slider,
            admin_tier_cfg_selector,
        ],
        outputs=(
            [
                admin_price_status, admin_reg_status, admin_rule_status, admin_sub_status_md,
                cost_preview, img2img_cost_preview,
                admin_allow_reg_cb, admin_default_tier_dd,
                plans_html,
            ]
            + admin_pricing_outputs
            + admin_tier_rule_outputs
            + [
                admin_pro_7d,
                admin_pro_30d,
                admin_ultra_7d,
                admin_ultra_30d,
                admin_bonus_30d_pct,
                admin_require_otp_cb,
                admin_merchant_account_input,
                admin_bank_tax_info_md,
                checkout_start_btn,
                admin_disc_table,
                reset_settings_status_html,
                reset_settings_confirm_cb,
                reset_settings_btn,
            ]
            + admin_trial_outputs
        ),
        trigger_mode="once",
        show_progress="minimal",
    )

    # Model change
    model_dropdown.input(
        fn=on_model_change_for_user,
        inputs=[session_token_state, model_dropdown],
        outputs=[steps_slider, guidance_slider, width_slider, height_slider, aspect_dropdown, resolution_preview],
    )
    model_dropdown.change(
        fn=update_model_info,
        inputs=[session_token_state, model_dropdown],
        outputs=[model_info],
    )

    # Muat pengaturan dari PNG
    load_recipe_btn.click(
        fn=load_recipe_from_image,
        inputs=[session_token_state, recipe_upload],
        outputs=[
            model_dropdown, prompt_box, negative_box,
            steps_slider, guidance_slider,
            width_slider, height_slider, seed_box,
            output_info,
        ],
    )

    # Estimasi biaya
    for comp in [model_dropdown, steps_slider, width_slider, height_slider]:
        comp.change(
            fn=update_cost_preview,
            inputs=[session_token_state, model_dropdown, steps_slider, width_slider, height_slider],
            outputs=[cost_preview],
        )

    for comp in [img2img_model, img2img_steps, strength_slider]:
        comp.change(
            fn=update_img2img_cost_preview,
            inputs=[session_token_state, img2img_model, img2img_steps, strength_slider],
            outputs=[img2img_cost_preview],
        )

    # Kelola kredit Admin & Statistik
    _wire_locked_click(
        topup_btn,
        do_admin_topup,
        [session_token_state, topup_target_user, topup_amount],
        [balance_display, usage_md],
        idle_label="Tambah Kredit",
    )
    _wire_locked_click(
        deduct_btn,
        do_admin_deduct,
        [session_token_state, topup_target_user, topup_amount],
        [balance_display, usage_md],
        idle_label="Kurangi Kredit",
    )
    _wire_locked_click(
        reset_btn,
        do_admin_reset,
        [session_token_state, topup_target_user],
        [balance_display, usage_md],
        idle_label="Reset Kuota Harian",
    )
    stats_btn.click(
        fn=do_admin_stats,
        inputs=[session_token_state],
        outputs=[usage_md],
    )
    user_stats_btn.click(
        fn=do_user_stats,
        inputs=[session_token_state],
        outputs=[user_stats_md],
    )

    # Aspect ratio
    aspect_dropdown.change(
        fn=on_aspect_change,
        inputs=[aspect_dropdown],
        outputs=[width_slider, height_slider, resolution_preview],
    )

    # Token counters
    prompt_box.change(fn=get_token_html, inputs=[prompt_box], outputs=[prompt_token_display])
    negative_box.change(fn=get_token_html, inputs=[negative_box], outputs=[negative_token_display])

    # Parsed preview
    prompt_box.change(
        fn=update_parsed_preview,
        inputs=[session_token_state, prompt_box, negative_box],
        outputs=[parsed_preview, parsed_clean],
    )
    negative_box.change(
        fn=update_parsed_preview,
        inputs=[session_token_state, prompt_box, negative_box],
        outputs=[parsed_preview, parsed_clean],
    )

    # Generate (masuk antrean Hybrid Priority backend: Tier -> Aging -> FIFO)
    generate_btn.click(
        fn=generate,
        inputs=[
            session_token_state,
            model_dropdown, prompt_box, negative_box,
            steps_slider, guidance_slider,
            width_slider, height_slider, seed_box, count_slider,
            fix_faces_checkbox,
        ],
        outputs=[output_gallery, output_info],
        concurrency_id="render_intake",
        concurrency_limit=16,
        trigger_mode="once",
    ).then(
        fn=refresh_balance,
        inputs=[session_token_state],
        outputs=[balance_display],
    ).then(
        fn=do_refresh_history,
        inputs=[session_token_state, history_search],
        outputs=[history_gallery, history_status, history_empty_html],
        show_progress="hidden",
    )

    clear_btn.click(
        fn=lambda: (None, ""),
        outputs=[output_gallery, output_info],
    )

    # Riwayat
    refresh_history_btn.click(
        fn=do_refresh_history,
        inputs=[session_token_state, history_search],
        outputs=[history_gallery, history_status, history_empty_html],
    )
    history_gallery.select(
        fn=on_history_select,
        inputs=[session_token_state, history_search],
        outputs=[selected_recipe_state, history_info],
    )
    load_to_form_btn.click(
        fn=do_fill_form_from_history,
        inputs=[session_token_state, selected_recipe_state],
        outputs=[
            model_dropdown, prompt_box, negative_box,
            steps_slider, guidance_slider,
            width_slider, height_slider, seed_box,
            history_status,
            main_tabs,
        ],
    )

    # Img2Img (masuk antrean Hybrid Priority backend bersama txt2img)
    img2img_btn.click(
        fn=generate_img2img,
        inputs=[
            session_token_state,
            img2img_model, input_image, img2img_prompt, img2img_negative,
            strength_slider, img2img_steps, img2img_guidance, img2img_seed,
        ],
        outputs=[img2img_output, img2img_info],
        concurrency_id="render_intake",
        concurrency_limit=16,
        trigger_mode="once",
    ).then(
        fn=refresh_balance,
        inputs=[session_token_state],
        outputs=[balance_display],
    ).then(
        fn=do_refresh_history,
        inputs=[session_token_state, history_search],
        outputs=[history_gallery, history_status, history_empty_html],
        show_progress="hidden",
    )

    img2img_clear_btn.click(
        fn=lambda: (None, ""),
        outputs=[img2img_output, img2img_info],
    )

    # ═══════════════════════════════════════════════════════════
    #  EVENT HANDLERS PAKET LANGGANAN, CHECKOUT OTP & INVOICE
    # ═══════════════════════════════════════════════════════════
    checkout_plan_tier.change(
        fn=do_change_checkout_plan,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=[checkout_summary_md, checkout_duration],
    )
    checkout_duration.change(
        fn=do_preview_checkout,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=[checkout_summary_md],
    )

    billing_refresh_btn.click(
        fn=do_refresh_billing_tab,
        inputs=[session_token_state, checkout_plan_tier, checkout_duration],
        outputs=[
            sub_status_md,
            balance_display,
            plans_html,
            wallet_status_md,
            checkout_accordion,
            checkout_summary_md,
            pending_checkout_state,
            checkout_otp_group,
            checkout_pending_md,
            user_invoices_table,
            checkout_start_btn,
            checkout_duration,
        ],
    ).then(
        fn=do_sync_tier_ui,
        inputs=[session_token_state],
        outputs=tier_ui_sync_outputs,
    ).then(
        fn=lambda vid, tok: _build_switcher_updates(vid, (get_session_user(tok) or {}).get("username", "")),
        inputs=[vault_id_state, session_token_state],
        outputs=[account_switcher_dd, logout_all_btn],
    ).then(
        fn=_sync_app_empty_states,
        inputs=[session_token_state, history_search],
        outputs=[history_empty_html, user_invoices_empty_html, admin_invoices_empty_html],
        show_progress="hidden",
    )

    _wire_locked_click(
        checkout_start_btn,
        do_initiate_checkout,
        [
            session_token_state,
            checkout_plan_tier,
            checkout_duration,
            checkout_card_number_input,
            checkout_card_expiry_input,
            checkout_cvv_input,
        ],
        [
            checkout_status_md,
            checkout_invoice_html,
            pending_checkout_state,
            checkout_otp_group,
            checkout_pending_md,
            checkout_card_number_input,
            checkout_card_expiry_input,
            checkout_cvv_input,
            checkout_otp_input,
            user_invoices_table,
            sub_status_md,
            wallet_status_md,
            checkout_summary_md,
            user_header_md,
            balance_display,
            checkout_completed_flag,
            checkout_duration,
        ],
        idle_label_fn=_checkout_btn_label,
        extra_after=(
            lambda tok, done: do_sync_tier_ui(tok) if done else (gr.update(),) * len(tier_ui_sync_outputs),
            [session_token_state, checkout_completed_flag],
            tier_ui_sync_outputs,
        ),
    )

    _wire_locked_click(
        checkout_cancel_btn,
        do_cancel_checkout,
        [session_token_state, pending_checkout_state],
        [
            checkout_status_md,
            pending_checkout_state,
            checkout_otp_group,
            checkout_pending_md,
            checkout_otp_input,
        ],
        idle_label="Batalkan",
    )

    _wire_locked_click(
        checkout_confirm_btn,
        do_confirm_checkout,
        [
            session_token_state,
            pending_checkout_state,
            checkout_otp_input,
            checkout_plan_tier,
            checkout_duration,
        ],
        [
            checkout_status_md,
            checkout_invoice_html,
            pending_checkout_state,
            checkout_otp_group,
            checkout_pending_md,
            checkout_otp_input,
            user_invoices_table,
            sub_status_md,
            wallet_status_md,
            checkout_summary_md,
            user_header_md,
            balance_display,
            checkout_duration,
        ],
        idle_label="Konfirmasi & Bayar",
        extra_after=(do_sync_tier_ui, [session_token_state], tier_ui_sync_outputs),
    )

    _wire_locked_click(
        admin_save_sub_btn,
        do_save_subscription_settings,
        [
            session_token_state,
            admin_pro_7d,
            admin_pro_30d,
            admin_ultra_7d,
            admin_ultra_30d,
            admin_bonus_30d_pct,
            admin_require_otp_cb,
            admin_merchant_account_input,
        ],
        [
            admin_sub_status_md,
            plans_html,
            admin_pro_7d,
            admin_pro_30d,
            admin_ultra_7d,
            admin_ultra_30d,
            admin_bonus_30d_pct,
            admin_require_otp_cb,
            admin_merchant_account_input,
            admin_bank_tax_info_md,
            checkout_start_btn,
        ] + admin_trial_outputs,
        idle_label="Simpan Harga Paket, Bonus & Rekening Merchant",
    )

    admin_trial_refresh_btn.click(
        fn=do_load_trial_settings,
        inputs=[session_token_state],
        outputs=admin_trial_outputs,
    )
    _wire_locked_click(
        admin_trial_save_btn,
        do_save_trial_settings,
        [session_token_state] + admin_trial_fields,
        admin_trial_outputs + [admin_pro_7d, admin_ultra_7d, plans_html, admin_disc_table],
        idle_label="Simpan Pengaturan Trial",
    )

    admin_invoices_refresh_btn.click(
        fn=do_refresh_admin_invoices,
        inputs=[session_token_state],
        outputs=[admin_invoices_summary_md, admin_invoices_table],
    ).then(
        fn=_sync_app_empty_states,
        inputs=[session_token_state, history_search],
        outputs=[history_empty_html, user_invoices_empty_html, admin_invoices_empty_html],
        show_progress="hidden",
    )

    # Wiring Pengaturan Diskon Paket Langganan (komponen mandiri, tidak mengubah parity auth)
    _disc_load_outputs = [
        admin_disc_table,
        admin_disc_enabled_cb,
        admin_disc_type_radio,
        admin_disc_value_num,
        admin_disc_start_tb,
        admin_disc_end_tb,
        admin_disc_label_tb,
        admin_disc_status_md,
    ]
    admin_disc_refresh_btn.click(
        fn=handle_admin_disc_load,
        inputs=[session_token_state, admin_disc_target_dd],
        outputs=_disc_load_outputs,
    )
    admin_disc_target_dd.change(
        fn=handle_admin_disc_load,
        inputs=[session_token_state, admin_disc_target_dd],
        outputs=_disc_load_outputs,
    )
    _wire_locked_click(
        admin_disc_save_btn,
        handle_admin_disc_save,
        [
            session_token_state,
            admin_disc_target_dd,
            admin_disc_enabled_cb,
            admin_disc_type_radio,
            admin_disc_value_num,
            admin_disc_start_tb,
            admin_disc_end_tb,
            admin_disc_label_tb,
            checkout_plan_tier,
            checkout_duration,
        ],
        [admin_disc_table, admin_disc_status_md, plans_html, checkout_summary_md],
        idle_label="Simpan Diskon",
    )
    _wire_locked_click(
        admin_disc_disable_btn,
        handle_admin_disc_disable,
        [session_token_state, admin_disc_target_dd, checkout_plan_tier, checkout_duration],
        [admin_disc_table, admin_disc_status_md, plans_html, checkout_summary_md, admin_disc_enabled_cb],
        idle_label="Nonaktifkan Diskon",
    )
