"""
bank_admin_features.py: Komponen render (murni, tanpa Gradio/ledger) untuk Panel Admin /bank — Tahap 5A.

Cakupan:
- Ringkasan distribusi nasabah per tier (Regular / Premium / Priority).
- Perbandingan pendapatan Kas Admin (pajak + biaya administrasi) vs total cashback tier yang dibayarkan.
- Format sel Tier (grace period downgrade & override manual) untuk tabel nasabah admin.
- Format baris Audit Transaksi (pajak, biaya admin / "Gratis - Kuota Tier", cashback) dan Log Audit Override.

Modul ini hanya menerima dict/list hasil `bank_service` sehingga mudah diuji tanpa UI.
"""
import html
from datetime import datetime
from typing import List, Optional

from bank_term_deposit_engine import (
    DEFAULT_EARLY_BREAK_PENALTY_PCT,
    DEFAULT_MAX_ACTIVE_PER_ACCOUNT,
    DEFAULT_MIN_PRINCIPAL_RP,
    DEFAULT_TERM_DEPOSIT_CONFIG,
    DEFAULT_TERM_DEPOSIT_TENORS,
    DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO,
    calculate_early_break_penalty_rp,
    calculate_expected_interest_rp,
    sanitize_term_deposit_config,
)
from bank_tier_engine import (
    ARREARS_CONFIRM_PHRASE,
    DEFAULT_MAX_ARREARS_MONTHS,
    DEFAULT_MONTHLY_ADMIN_FEE_RP,
    MAX_ARREARS_MONTHS,
    MAX_MONTHLY_ADMIN_FEE_RP,
    MIN_ARREARS_MONTHS,
    get_arrears_risk_level,
)
from numeric_input import parse_whole_number

TIER_CHOICES = [("Regular", "regular"), ("Premium", "premium"), ("Priority", "priority")]
OVERRIDE_MODE_CHOICES = [
    ("Kunci tier sementara (tidak tertimpa evaluasi otomatis 30 hari)", "lock"),
    ("Hanya berlaku sampai evaluasi berikutnya (30 hari)", "until_eval"),
]

_TIER_LABELS = {"regular": "Regular", "premium": "Premium", "priority": "Priority"}
_MODE_LABELS = {
    "KUNCI_SEMENTARA": "Kunci Sementara",
    "SAMPAI_EVALUASI_BERIKUTNYA": "Sampai Evaluasi Berikutnya",
    "DILEPAS": "Dilepas",
    "CONFIG": "Konfigurasi",
    "DEMO_SIM": "Simulasi Demo",
    "MONTHLY_FEE": "Biaya Admin Bulanan",
}
_ACTION_LABELS = {
    "TIER_OVERRIDE": "Override Tier",
    "TIER_OVERRIDE_RELEASE": "Lepas Override",
    "TIER_CONFIG_UPDATE": "Ubah Konfigurasi Tier",
    "MONTHLY_ADMIN_FEE_CONFIG": "Ubah Biaya Admin Bulanan",
    "MONTHLY_ADMIN_FEE_RUN": "Eksekusi Biaya Admin Bulanan",
    "MARKET_SIM_ADVANCE": "Simulasi Hari Pasar (+)",
    "MARKET_SIM_RESET": "Reset Hari Pasar",
    "TERM_DEPOSIT_CONFIG_UPDATE": "Ubah Konfigurasi Deposito",
    "TERM_DEPOSIT_CLOSED_ON_ACCOUNT_DELETE": "Penutupan Deposito (Hapus Akun)",
    "PAYROLL_SALARY": "Gaji Kantor (/work/office)",
    "PAYROLL_TAX": "Pajak Payroll (/work/office)",
    "CENTRAL_BANK_LOAN_IN": "Pinjaman Bank Sentral",
    "CENTRAL_BANK_INTEREST": "Bunga Bank Sentral",
    "CENTRAL_BANK_REPAYMENT": "Pelunasan Pokok Bank Sentral",
}


def _rp(amount) -> str:
    n = int(amount or 0)
    sign = "-" if n < 0 else ""
    return f"{sign}Rp {abs(n):,}".replace(",", ".")


def _time_short(iso_str) -> str:
    if not iso_str:
        return "-"
    try:
        return datetime.fromisoformat(str(iso_str)).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(iso_str)


def tier_label(tier_id) -> str:
    return _TIER_LABELS.get(str(tier_id or "").lower(), str(tier_id or "-"))


def render_admin_tier_overview_html(treasury: dict) -> str:
    """Kartu statistik jumlah nasabah per tier + perbandingan pendapatan kas admin vs cashback."""
    counts = treasury.get("tier_counts") or {}
    total = int(treasury.get("total_customers_count", 0))
    tier_cards = []
    for tid in ("regular", "premium", "priority"):
        tier_cards.append(
            f'<div class="cb-stat-card cb-tier-card-{tid}">'
            f'<div class="cb-stat-label">Nasabah {tier_label(tid)}</div>'
            f'<div class="cb-stat-value">{int(counts.get(tid, 0))} akun</div>'
            "</div>"
        )
    grace_n = int(treasury.get("grace_customers_count", 0))
    override_n = int(treasury.get("override_customers_count", 0))
    tier_cards.append(
        '<div class="cb-stat-card">'
        '<div class="cb-stat-label">Masa Tenggang / Override</div>'
        f'<div class="cb-stat-value">{grace_n} / {override_n}</div>'
        '<div class="cb-adm-sub">grace downgrade / override manual aktif</div>'
        "</div>"
    )

    tax_income = int(treasury.get("tax_income_total_rp", 0))
    fee_income = int(treasury.get("admin_fee_income_total_rp", 0))
    income = int(treasury.get("tax_and_fee_income_total_rp", tax_income + fee_income))
    cashback = int(treasury.get("cashback_paid_total_rp", treasury.get("promo_cashback_total_rp", 0)))
    treasury_cb_net = int(treasury.get("treasury_cashback_net_rp", 0))
    treasury_cb_out = abs(int(treasury.get("treasury_cashback_total_rp", 0)))
    treasury_cb_rev = int(treasury.get("treasury_cashback_reversal_total_rp", 0))
    cb_loan_in = int(treasury.get("central_bank_loan_in_total_rp", 0) or 0)
    cb_interest_out = abs(int(treasury.get("central_bank_interest_total_rp", 0) or 0))
    cb_repayment_out = abs(int(treasury.get("central_bank_repayment_total_rp", 0) or 0))
    net = int(treasury.get("net_after_cashback_rp", income - cashback))
    ratio_pct = (cashback / income * 100.0) if income > 0 else 0.0
    bar_pct = max(0.0, min(100.0, ratio_pct))
    net_cls = "cb-adm-net-pos" if net >= 0 else "cb-adm-net-neg"
    ratio_txt = f"{ratio_pct:.1f}% dari pendapatan" if income > 0 else "belum ada pendapatan"
    if (income <= 0 and cashback > 0) or ratio_pct >= 100.0:
        bar_cls = "cb-tier-fill-danger"
    elif ratio_pct >= 60.0:
        bar_cls = "cb-tier-fill-warn"
    else:
        bar_cls = "cb-tier-fill-ok"

    return f"""
    <div class="cb-adm-sec-title">Distribusi Nasabah per Tier ({total} nasabah)</div>
    <div class="cb-stats-grid">{''.join(tier_cards)}</div>
    <div class="cb-adm-sec-title">Kas Admin vs Cashback Tier</div>
    <div class="cb-stats-grid">
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pendapatan Pajak</div>
            <div class="cb-stat-value">{html.escape(_rp(tax_income))}</div>
            <div class="cb-adm-sub">Pajak langganan, transfer &amp; payroll (neto refund)</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pendapatan Biaya Admin</div>
            <div class="cb-stat-value">{html.escape(_rp(fee_income))}</div>
            <div class="cb-adm-sub">Biaya bulanan, transfer P2P, Shop Coin, FX &amp; Investasi</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Total Pajak + Biaya Admin</div>
            <div class="cb-stat-value">{html.escape(_rp(income))}</div>
            <div class="cb-adm-sub">Masuk ke Kas Admin</div>
        </div>
        <div class="cb-stat-card cb-adm-cashback-card">
            <div class="cb-stat-label">Cashback Dibayarkan</div>
            <div class="cb-stat-value">{html.escape(_rp(cashback))}</div>
            <div class="cb-adm-sub">Kas Bank bersih: {html.escape(_rp(treasury_cb_net))} (keluar {html.escape(_rp(treasury_cb_out))} &minus; reversal {html.escape(_rp(treasury_cb_rev))}). Catatan lama <code>promo_cashback_total_rp</code> dapat memuat promo sebelum integrasi Kas Bank.</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Selisih Bersih</div>
            <div class="cb-stat-value {net_cls}">{html.escape(_rp(net))}</div>
            <div class="cb-adm-sub">Pendapatan &minus; cashback</div>
        </div>
    </div>
    <div class="cb-adm-compare">
        <div class="cb-tier-progress-meta"><span>Rasio cashback terhadap pendapatan Kas Admin</span><span>{html.escape(ratio_txt)}</span></div>
        <div class="cb-tier-progress-track"><div class="cb-tier-progress-fill {bar_cls}" style="width:{bar_pct:.1f}%"></div></div>
    </div>
    <div class="cb-adm-sec-title">Arus Bank Sentral (Non-Pendapatan Organik)</div>
    <div class="cb-stats-grid">
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pinjaman Masuk Bank Sentral</div>
            <div class="cb-stat-value">{html.escape(_rp(cb_loan_in))}</div>
            <div class="cb-adm-sub">CENTRAL_BANK_LOAN_IN &middot; tidak dihitung sebagai laba harian</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Bunga Bank Sentral Dibayar</div>
            <div class="cb-stat-value">{html.escape(_rp(cb_interest_out))}</div>
            <div class="cb-adm-sub">CENTRAL_BANK_INTEREST &middot; dibayar dari Kas Bank</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pelunasan Pokok Bank Sentral</div>
            <div class="cb-stat-value">{html.escape(_rp(cb_repayment_out))}</div>
            <div class="cb-adm-sub">CENTRAL_BANK_REPAYMENT &middot; terpisah dari kas payroll</div>
        </div>
    </div>
    """


def format_tier_cell(item: dict) -> str:
    """Teks kolom Tier pada tabel nasabah admin: tier + indikator grace downgrade + override manual."""
    base = str(item.get("tier_label") or "-")
    if item.get("role") == "bank_admin":
        return base
    parts = [base]
    if item.get("override_active"):
        until = item.get("override_expires_at") or "-"
        if item.get("override_locked"):
            parts.append(f"[Override Terkunci s/d {until}]")
        else:
            parts.append(f"[Override s/d evaluasi {until}]")
    if item.get("grace_pending_tier"):
        pend = item.get("grace_pending_label") or tier_label(item.get("grace_pending_tier"))
        parts.append(f"[Masa Tenggang {int(item.get('grace_days_remaining', 0))} hr -> {pend}]")
    return " ".join(parts)


def format_audit_rows(audit: dict) -> List[list]:
    """Baris tabel Audit Transaksi: Pajak, Biaya Administrasi (atau Gratis - Kuota Tier), dan Cashback dipisah."""
    rows = []
    for r in audit.get("rows", []):
        cashback = int(r.get("cashback_rp", 0))
        if r.get("status") == "REFUNDED" and cashback > 0:
            cashback_txt = f"{_rp(cashback)} (dibatalkan)"
        elif cashback > 0:
            cashback_txt = f"+{_rp(cashback)}"
        else:
            cashback_txt = "-"
        tax = int(r.get("tax_rp", 0))
        fee_txt = r.get("fee_label") or "-"
        if r.get("kind") == "TRANSFER" and not r.get("fee_waived") and int(r.get("admin_fee_rp", 0)) == 0:
            fee_txt = "Rp 0"
        rows.append([
            _time_short(r.get("time")),
            r.get("id", ""),
            "Transfer P2P" if r.get("kind") == "TRANSFER" else "Pembelian/Langganan",
            r.get("customer", ""),
            r.get("tier_label", tier_label(r.get("tier"))),
            _rp(r.get("principal_rp", 0)),
            _rp(tax) if tax > 0 else "-",
            fee_txt,
            cashback_txt,
            r.get("status", ""),
        ])
    return rows


def render_audit_totals_md(audit: dict) -> str:
    t = audit.get("totals", {})
    return (
        f"**{int(t.get('count', 0))} transaksi** • "
        f"Total Pajak: **{_rp(t.get('tax_rp', 0))}** • "
        f"Total Biaya Admin: **{_rp(t.get('admin_fee_rp', 0))}** "
        f"({int(t.get('free_fee_count', 0))} transfer *Gratis - Kuota Tier*) • "
        f"Total Cashback ke Nasabah: **{_rp(t.get('cashback_rp', 0))}**\n\n"
        "*Pajak, biaya administrasi, dan cashback ditampilkan terpisah. Transaksi yang sudah di-refund tidak dihitung pada total.*"
    )


def format_override_log_rows(log: List[dict]) -> List[list]:
    rows = []
    for e in log:
        rows.append([
            _time_short(e.get("time")),
            e.get("admin", ""),
            e.get("target_username") or e.get("target", ""),
            _ACTION_LABELS.get(e.get("action"), str(e.get("action", ""))),
            tier_label(e.get("old_tier")),
            tier_label(e.get("new_tier")),
            _MODE_LABELS.get(e.get("mode"), str(e.get("mode", ""))),
            e.get("expires_at") or "-",
            e.get("reason", ""),
        ])
    return rows


OVERRIDE_LOG_HEADERS = ["Waktu", "Admin", "Nasabah", "Aksi", "Tier Lama", "Tier Baru", "Mode", "Berlaku s/d", "Alasan"]
AUDIT_HEADERS = [
    "Waktu", "ID Transaksi", "Jenis", "Nasabah", "Tier", "Nominal Pokok",
    "Pajak", "Biaya Administrasi", "Cashback", "Status",
]


def render_tier_config_summary_md(cfg: dict) -> str:
    """Ringkasan aturan konfigurasi tier & kurs FX yang sedang aktif."""
    prem_min = int(cfg.get("premium_min_balance_rp", 20_000_000))
    prio_min = int(cfg.get("priority_min_balance_rp", 75_000_000))
    gdays = int(cfg.get("downgrade_grace_days", 30))
    q = cfg.get("monthly_free_transfers", {})
    cb = cfg.get("cashback_rate_pct", {})
    fx = cfg.get("fx_rates_idr", {})
    return (
        f"**Aturan Aktif:** Premium min **{_rp(prem_min)}** &bull; "
        f"Priority **&gt; {_rp(prio_min)}** &bull; "
        f"Grace Period **{gdays} hari**\n\n"
        f"- **Regular:** Kuota transfer gratis **{int(q.get('regular', 0))}/bln** &bull; Cashback **{float(cb.get('regular', 0.0)):g}%**\n"
        f"- **Premium:** Kuota transfer gratis **{int(q.get('premium', 20))}/bln** &bull; Cashback **{float(cb.get('premium', 1.0)):g}%**\n"
        f"- **Priority:** Kuota transfer gratis **{int(q.get('priority', 100))}/bln** &bull; Cashback **{float(cb.get('priority', 2.0)):g}%**\n"
        f"- **Kurs Referensi FX:** USD **{_rp(fx.get('USD', 16_000))}** &bull; SGD **{_rp(fx.get('SGD', 11_900))}** &bull; "
        f"EUR **{_rp(fx.get('EUR', 17_300))}** &bull; JPY **{_rp(fx.get('JPY', 106))}** "
        f"&bull; Spread FX **{float(cfg.get('fx_spread_pct', 1.0)):g}%** "
        f"&bull; Biaya Investasi **{float(cfg.get('invest_fee_pct', 0.5)):g}%**\n"
        f"- **Biaya Admin Bulanan:** Regular **{_rp(cfg.get('monthly_admin_fee_rp', {}).get('regular', DEFAULT_MONTHLY_ADMIN_FEE_RP['regular']))}** &bull; "
        f"Premium **{_rp(cfg.get('monthly_admin_fee_rp', {}).get('premium', DEFAULT_MONTHLY_ADMIN_FEE_RP['premium']))}** &bull; "
        f"Priority **{_rp(cfg.get('monthly_admin_fee_rp', {}).get('priority', DEFAULT_MONTHLY_ADMIN_FEE_RP['priority']))}** &bull; "
        f"Batas Tunggakan **{int(cfg.get('max_arrears_months', DEFAULT_MAX_ARREARS_MONTHS))} bulan**\n\n"
        "*Perubahan hanya berlaku ke depan (forward-only): riwayat transaksi lama, nominal cashback lama, "
        "refund reversal historis, dan masa tenggang downgrade yang sudah berjalan tidak diubah.*"
    )


def _rp_nbsp(amount, signed: bool = False) -> str:
    n = int(amount or 0)
    if n < 0:
        prefix = "-Rp\u00a0"
    elif signed and n > 0:
        prefix = "+Rp\u00a0"
    else:
        prefix = "Rp\u00a0"
    return f"{prefix}{abs(n):,}".replace(",", ".")


def _fmt_pct_id(val: float, decimals: int = 2, signed: bool = True) -> str:
    num = float(val or 0.0)
    rounded = round(num, decimals)
    if rounded == 0:
        rounded = 0.0
    sign = "+" if (signed and rounded > 0) else ""
    return f"{sign}{rounded:.{decimals}f}%".replace(".", ",")


def _render_sparkline_svg(code: str, points: List[int], trend: str) -> str:
    safe_code = "".join(ch for ch in str(code) if ch.isalnum() or ch in ("_", "-")) or "ins"
    if len(points) < 2:
        pts = points * 2 if points else [0, 0]
    else:
        pts = points

    if trend == "up":
        stroke = "#10b981"
        grad_top = "rgba(16, 185, 129, 0.30)"
        grad_bot = "rgba(16, 185, 129, 0.02)"
        halo = "rgba(16, 185, 129, 0.28)"
    elif trend == "down":
        stroke = "#ef4444"
        grad_top = "rgba(239, 68, 68, 0.30)"
        grad_bot = "rgba(239, 68, 68, 0.02)"
        halo = "rgba(239, 68, 68, 0.28)"
    else:
        stroke = "#94a3b8"
        grad_top = "rgba(148, 163, 184, 0.24)"
        grad_bot = "rgba(148, 163, 184, 0.02)"
        halo = "rgba(148, 163, 184, 0.25)"

    w, h = 180.0, 44.0
    pad_x, pad_top, pad_bot = 4.0, 6.0, 5.0
    plot_w = w - pad_x * 2.0
    plot_h = h - pad_top - pad_bot

    lo = min(pts)
    hi = max(pts)
    span = hi - lo
    count = len(pts)
    coords = []
    for idx, val in enumerate(pts):
        x = pad_x + (idx / (count - 1)) * plot_w
        if span <= 0:
            y = pad_top + plot_h * 0.5
        else:
            y = pad_top + (1.0 - (val - lo) / span) * plot_h
        coords.append((x, y))

    line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    first_x, _ = coords[0]
    last_x, last_y = coords[-1]
    base_y = h - 2.0
    area_d = f"M {first_x:.1f},{base_y:.1f} L " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in coords) + f" L {last_x:.1f},{base_y:.1f} Z"
    grad_id = f"cb-mkt-g-{safe_code}"

    return (
        f'<svg class="cb-mkt-spark" viewBox="0 0 180 44" preserveAspectRatio="none" aria-hidden="true">'
        f'<defs><linearGradient id="{grad_id}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{grad_top}"/>'
        f'<stop offset="100%" stop-color="{grad_bot}"/>'
        f'</linearGradient></defs>'
        f'<path d="{area_d}" fill="url(#{grad_id})"/>'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" points="{line_pts}"/>'
        f'<circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="5" fill="{halo}"/>'
        f'<circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="2.6" fill="{stroke}" stroke="#0f172a" stroke-width="1"/>'
        f'</svg>'
    )


def _risk_badge_class(risk: str) -> str:
    r = str(risk or "").strip().lower()
    if r == "rendah":
        return "cb-mkt-risk-low"
    if "rendah" in r:
        return "cb-mkt-risk-lowmid"
    if r == "menengah":
        return "cb-mkt-risk-mid"
    return "cb-mkt-risk-high"


def render_admin_market_monitor_html(overview: dict | None) -> str:
    """Panel visual tanggal referensi pasar, offset, sparkline 14h & arah 4 instrumen (khusus Admin)."""
    if not isinstance(overview, dict) or not overview.get("allowed"):
        return ""
    eff_date = str(overview.get("effective_date") or "-")
    base_date = str(overview.get("base_date") or "-")
    offset = int(overview.get("market_day_offset", 0) or 0)
    if offset > 0:
        offset_txt = f"Offset +{offset}h"
    elif offset == 0:
        offset_txt = "Offset 0h (Hari Ini)"
    else:
        offset_txt = f"Offset {offset}h"

    scope_label = str(overview.get("scope_label") or "Semua Nasabah")
    mixed = bool(overview.get("mixed_offsets"))
    distinct = overview.get("distinct_offsets") or [offset]

    instruments = list(overview.get("instruments") or [])
    up_n = sum(1 for ins in instruments if ins.get("direction") == "up")
    down_n = sum(1 for ins in instruments if ins.get("direction") == "down")
    flat_n = sum(1 for ins in instruments if ins.get("direction") == "flat")

    dir_parts = [f"{up_n} Naik", f"{down_n} Turun"]
    if flat_n > 0:
        dir_parts.append(f"{flat_n} Tetap")
    dir_summary = " / ".join(dir_parts)

    if mixed:
        min_d = min(distinct)
        max_d = max(distinct)
        min_s = f"+{min_d}" if min_d >= 0 else str(min_d)
        max_s = f"+{max_d}" if max_d >= 0 else str(max_d)
        scope_pill = (
            f'<span class="cb-mkt-pill cb-mkt-pill-warn">'
            f'Offset Beragam ({html.escape(min_s, quote=True)}..{html.escape(max_s, quote=True)}h)'
            f'</span>'
        )
    else:
        scope_pill = (
            f'<span class="cb-mkt-pill">'
            f'Target: <strong>{html.escape(scope_label, quote=True)}</strong>'
            f'</span>'
        )

    cards = []
    for ins in instruments:
        code = str(ins.get("code") or "-")
        risk = str(ins.get("risk") or "-")
        name = str(ins.get("name") or "-")
        nav_rp = int(round(float(ins.get("nav_rp", 0) or 0)))
        prev_nav_rp = int(round(float(ins.get("prev_nav_rp", 0) or 0)))
        if "delta_rp" in ins and ins.get("delta_rp") is not None:
            delta_rp = int(round(float(ins.get("delta_rp", 0) or 0)))
        else:
            delta_rp = nav_rp - prev_nav_rp
        chg_pct = float(ins.get("daily_change_pct", 0.0) or 0.0)
        direction = str(ins.get("direction") or "flat")

        if direction == "up":
            chg_cls = "cb-mkt-chg-up"
            arrow = "&#9650;"
            pct_txt = _fmt_pct_id(chg_pct, decimals=2, signed=True)
        elif direction == "down":
            chg_cls = "cb-mkt-chg-down"
            arrow = "&#9660;"
            pct_txt = _fmt_pct_id(chg_pct, decimals=2, signed=True)
        else:
            chg_cls = "cb-mkt-chg-flat"
            arrow = "&bull;"
            pct_txt = _fmt_pct_id(0.0, decimals=2, signed=False)

        raw_hist = ins.get("history_14d") or []
        nav_series: List[int] = []
        for pt in raw_hist:
            if isinstance(pt, dict) and "nav_rp" in pt:
                nav_series.append(int(round(float(pt.get("nav_rp", 0) or 0))))
            elif isinstance(pt, (int, float)):
                nav_series.append(int(round(float(pt))))
        if len(nav_series) < 2:
            nav_series = [prev_nav_rp, nav_rp]

        low_14d_rp = int(round(float(ins.get("low_14d_rp", min(nav_series)))))
        high_14d_rp = int(round(float(ins.get("high_14d_rp", max(nav_series)))))
        if "pct_14d" in ins and ins.get("pct_14d") is not None:
            pct_14d = float(ins.get("pct_14d", 0.0) or 0.0)
        else:
            first_v = nav_series[0]
            pct_14d = round(((nav_rp - first_v) / first_v) * 100.0, 2) if first_v > 0 else 0.0

        if pct_14d > 0:
            spark_trend = "up"
            p14_cls = "cb-mkt-txt-up"
        elif pct_14d < 0:
            spark_trend = "down"
            p14_cls = "cb-mkt-txt-down"
        else:
            spark_trend = direction
            p14_cls = "cb-mkt-txt-flat"

        span = high_14d_rp - low_14d_rp
        if span <= 0:
            pos_pct = 50.0
        else:
            pos_pct = max(0.0, min(100.0, ((nav_rp - low_14d_rp) / span) * 100.0))
        dot_color = "#10b981" if spark_trend == "up" else ("#ef4444" if spark_trend == "down" else "#94a3b8")

        spark_svg = _render_sparkline_svg(code, nav_series, spark_trend)
        risk_cls = _risk_badge_class(risk)
        delta_txt = _rp_nbsp(delta_rp, signed=True)
        prev_txt = _rp_nbsp(prev_nav_rp, signed=False)
        nav_txt = _rp_nbsp(nav_rp, signed=False)
        low_txt = _rp_nbsp(low_14d_rp, signed=False)
        high_txt = _rp_nbsp(high_14d_rp, signed=False)
        pct_14d_txt = _fmt_pct_id(pct_14d, decimals=1, signed=True)

        cards.append(
            f'<div class="cb-mkt-card">'
            f'<div class="cb-mkt-card-hdr">'
            f'<span class="cb-mkt-code" title="{html.escape(name, quote=True)}">{html.escape(code, quote=True)}</span>'
            f'<span class="cb-mkt-risk {risk_cls}">{html.escape(risk, quote=True)}</span>'
            f'</div>'
            f'<div class="cb-mkt-nav-row">'
            f'<span class="cb-mkt-nav cb-mkt-nowrap">{html.escape(nav_txt, quote=True)}</span>'
            f'<span class="cb-mkt-chg {chg_cls} cb-mkt-nowrap">{arrow} {html.escape(pct_txt, quote=True)}</span>'
            f'</div>'
            f'{spark_svg}'
            f'<div class="cb-mkt-range">'
            f'<div class="cb-mkt-range-track">'
            f'<div class="cb-mkt-range-fill" style="width:{pos_pct:.1f}%;background:{dot_color};"></div>'
            f'<div class="cb-mkt-range-dot" style="left:{pos_pct:.1f}%;background:{dot_color};"></div>'
            f'</div>'
            f'<div class="cb-mkt-range-lbls">'
            f'<span class="cb-mkt-nowrap">Low {html.escape(low_txt, quote=True)}</span>'
            f'<span class="cb-mkt-nowrap">High {html.escape(high_txt, quote=True)}</span>'
            f'</div>'
            f'</div>'
            f'<div class="cb-mkt-meta">'
            f'<span>&Delta; <strong class="cb-mkt-nowrap">{html.escape(delta_txt, quote=True)}</strong></span>'
            f'<span class="cb-mkt-sep">&middot;</span>'
            f'<span>Kmrn <strong class="cb-mkt-nowrap">{html.escape(prev_txt, quote=True)}</strong></span>'
            f'<span class="cb-mkt-sep">&middot;</span>'
            f'<span>14h <strong class="{p14_cls} cb-mkt-nowrap">{html.escape(pct_14d_txt, quote=True)}</strong></span>'
            f'</div>'
            f'</div>'
        )

    return f"""
    <style>
    .cb-mkt-wrap {{
        color-scheme: dark;
        background: #0f172a;
        border: 1px solid rgba(148, 163, 184, 0.22);
        border-radius: 14px;
        padding: 12px 14px;
        margin: 4px 0 12px 0;
        color: #e2e8f0;
        font-family: inherit;
    }}
    .cb-mkt-meta-bar {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 8px;
        padding-bottom: 10px;
        margin-bottom: 10px;
        border-bottom: 1px solid rgba(148, 163, 184, 0.16);
    }}
    .cb-mkt-pills {{
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 6px;
    }}
    .cb-mkt-pill {{
        display: inline-flex;
        align-items: center;
        gap: 5px;
        padding: 4px 10px;
        border-radius: 999px;
        font-size: 0.74rem;
        line-height: 1.25;
        font-weight: 600;
        background: #172338;
        border: 1px solid rgba(148, 163, 184, 0.24);
        color: #cbd5e1;
        white-space: nowrap;
        font-variant-numeric: tabular-nums;
    }}
    .cb-mkt-pill strong {{ color: #f8fafc; font-weight: 700; }}
    .cb-mkt-pill-date {{
        background: rgba(56, 189, 248, 0.10);
        border-color: rgba(56, 189, 248, 0.28);
        color: #e0f2fe;
    }}
    .cb-mkt-pill-warn {{
        background: rgba(245, 158, 11, 0.16);
        border-color: rgba(245, 158, 11, 0.42);
        color: #fcd34d;
    }}
    .cb-mkt-pill-admin {{
        background: rgba(16, 185, 129, 0.12);
        border-color: rgba(16, 185, 129, 0.30);
        color: #6ee7b7;
        font-size: 0.70rem;
        letter-spacing: 0.02em;
    }}
    .cb-mkt-grid {{
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 10px;
    }}
    .cb-mkt-card {{
        background: #111c30;
        border: 1px solid rgba(148, 163, 184, 0.20);
        border-radius: 12px;
        padding: 11px 12px;
        display: flex;
        flex-direction: column;
        gap: 7px;
        min-width: 0;
    }}
    .cb-mkt-card-hdr {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
    }}
    .cb-mkt-code {{
        font-size: 0.80rem;
        font-weight: 800;
        letter-spacing: 0.06em;
        color: #f8fafc;
        white-space: nowrap;
    }}
    .cb-mkt-risk {{
        font-size: 0.66rem;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 999px;
        white-space: nowrap;
        border: 1px solid transparent;
    }}
    .cb-mkt-risk-low {{
        background: rgba(16, 185, 129, 0.14);
        color: #6ee7b7;
        border-color: rgba(16, 185, 129, 0.34);
    }}
    .cb-mkt-risk-lowmid {{
        background: rgba(56, 189, 248, 0.14);
        color: #7dd3fc;
        border-color: rgba(56, 189, 248, 0.34);
    }}
    .cb-mkt-risk-mid {{
        background: rgba(245, 158, 11, 0.16);
        color: #fcd34d;
        border-color: rgba(245, 158, 11, 0.36);
    }}
    .cb-mkt-risk-high {{
        background: rgba(244, 63, 94, 0.16);
        color: #fda4af;
        border-color: rgba(244, 63, 94, 0.36);
    }}
    .cb-mkt-nav-row {{
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        flex-wrap: wrap;
        gap: 6px;
    }}
    .cb-mkt-nav {{
        font-size: 1.24rem;
        font-weight: 800;
        letter-spacing: -0.02em;
        color: #f8fafc;
        line-height: 1.15;
    }}
    .cb-mkt-chg {{
        display: inline-flex;
        align-items: center;
        gap: 3px;
        font-size: 0.72rem;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 999px;
        line-height: 1.25;
    }}
    .cb-mkt-chg-up {{
        background: rgba(16, 185, 129, 0.16);
        color: #34d399;
        border: 1px solid rgba(16, 185, 129, 0.32);
    }}
    .cb-mkt-chg-down {{
        background: rgba(239, 68, 68, 0.16);
        color: #f87171;
        border: 1px solid rgba(239, 68, 68, 0.32);
    }}
    .cb-mkt-chg-flat {{
        background: rgba(148, 163, 184, 0.16);
        color: #cbd5e1;
        border: 1px solid rgba(148, 163, 184, 0.30);
    }}
    .cb-mkt-spark {{
        display: block;
        width: 100%;
        height: 44px;
    }}
    .cb-mkt-range {{
        display: flex;
        flex-direction: column;
        gap: 4px;
    }}
    .cb-mkt-range-track {{
        position: relative;
        height: 4px;
        border-radius: 999px;
        background: #1e293b;
        overflow: visible;
    }}
    .cb-mkt-range-fill {{
        position: absolute;
        left: 0;
        top: 0;
        bottom: 0;
        border-radius: 999px;
        opacity: 0.45;
    }}
    .cb-mkt-range-dot {{
        position: absolute;
        top: 50%;
        width: 8px;
        height: 8px;
        border-radius: 50%;
        transform: translate(-50%, -50%);
        border: 1.5px solid #0f172a;
    }}
    .cb-mkt-range-lbls {{
        display: flex;
        justify-content: space-between;
        gap: 6px;
        font-size: 0.65rem;
        color: #94a3b8;
    }}
    .cb-mkt-meta {{
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 4px 6px;
        padding-top: 6px;
        border-top: 1px solid rgba(148, 163, 184, 0.14);
        font-size: 0.69rem;
        color: #94a3b8;
        line-height: 1.3;
    }}
    .cb-mkt-meta strong {{ color: #e2e8f0; font-weight: 700; }}
    .cb-mkt-sep {{ color: #475569; }}
    .cb-mkt-txt-up {{ color: #34d399 !important; }}
    .cb-mkt-txt-down {{ color: #f87171 !important; }}
    .cb-mkt-txt-flat {{ color: #cbd5e1 !important; }}
    .cb-mkt-nowrap {{
        white-space: nowrap;
        font-variant-numeric: tabular-nums;
    }}
    .cb-mkt-btn-row {{
        display: grid !important;
        grid-template-columns: repeat(4, minmax(0, 1fr)) !important;
        gap: 8px !important;
        align-items: stretch !important;
    }}
    .cb-mkt-btn-row > div,
    .cb-mkt-btn-row button {{
        width: 100% !important;
        min-width: 0 !important;
    }}
    .cb-mkt-btn-row button {{
        min-height: 40px !important;
        height: 40px !important;
        padding: 0 12px !important;
        white-space: nowrap !important;
        font-size: 0.82rem !important;
        font-weight: 700 !important;
        border-radius: 10px !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
    }}
    .cb-mkt-btn-row button.cb-mkt-btn-primary,
    .cb-mkt-btn-row .cb-mkt-btn-primary button {{
        background: linear-gradient(135deg, #d97706 0%, #b45309 100%) !important;
        border: 1px solid #f59e0b !important;
        color: #fffbeb !important;
    }}
    .cb-mkt-btn-row button.cb-mkt-btn-reset,
    .cb-mkt-btn-row .cb-mkt-btn-reset button {{
        background: rgba(148, 163, 184, 0.08) !important;
        border: 1px solid rgba(148, 163, 184, 0.24) !important;
        color: #cbd5e1 !important;
    }}
    @media (max-width: 1080px) {{
        .cb-mkt-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    }}
    @media (max-width: 900px) {{
        .cb-mkt-btn-row {{ grid-template-columns: repeat(2, minmax(0, 1fr)) !important; }}
    }}
    @media (max-width: 560px) {{
        .cb-mkt-grid {{ grid-template-columns: 1fr; }}
    }}
    @media (max-width: 480px) {{
        .cb-mkt-btn-row {{ grid-template-columns: 1fr !important; }}
    }}
    </style>
    <div class="cb-mkt-wrap">
        <div class="cb-mkt-meta-bar">
            <div class="cb-mkt-pills">
                <span class="cb-mkt-pill cb-mkt-pill-date">{html.escape(base_date, quote=True)} &rarr; {html.escape(eff_date, quote=True)}</span>
                <span class="cb-mkt-pill" title="market_day_offset">{html.escape(offset_txt, quote=True)}</span>
                <span class="cb-mkt-pill">{html.escape(dir_summary, quote=True)}</span>
                {scope_pill}
            </div>
            <span class="cb-mkt-pill cb-mkt-pill-admin">Admin Only &middot; Audit Aktif</span>
        </div>
        <div class="cb-mkt-grid">{''.join(cards)}</div>
    </div>
    """


# ═══════════════════════════════════════════════════════════════
# PANEL ADMIN BIAYA ADMIN BULANAN (PILIHAN 2B)
# ═══════════════════════════════════════════════════════════════

MONTHLY_FEE_PREVIEW_HEADERS = [
    "Username",
    "Tier Efektif",
    "Saldo",
    "Tarif",
    "Tunggakan Aktif",
    "Status",
    "Catatan",
]

_MONTHLY_FEE_STATUS_LABELS = {
    "charged": "Dipungut",
    "free": "Gratis (Rp 0)",
    "skipped_blocked": "Dilewati (Diblokir)",
    "already_processed": "Sudah Diproses (Idempoten)",
    "arrears": "Tunggakan Baru",
    "arrears_capped": "Batas Tunggakan (Capped)",
}

_IDEAL_MONTHLY_FEE_MAX_RP = {
    "regular": 15_000,
    "premium": 5_000,
    "priority": 0,
}


def _safe_whole_opt(raw) -> Optional[int]:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        val = s
    else:
        val = raw
    try:
        return int(parse_whole_number(val))
    except ValueError:
        return None


def render_monthly_fee_summary_md(cfg: dict, stats: dict | None = None) -> str:
    """Ringkasan konfigurasi aktif & total tunggakan (tidak masuk Kas Bank sampai terbayar)."""
    mf = cfg.get("monthly_admin_fee_rp") or {}
    reg_fee = int(mf.get("regular", DEFAULT_MONTHLY_ADMIN_FEE_RP["regular"]))
    prem_fee = int(mf.get("premium", DEFAULT_MONTHLY_ADMIN_FEE_RP["premium"]))
    prio_fee = int(mf.get("priority", DEFAULT_MONTHLY_ADMIN_FEE_RP["priority"]))
    max_arr = int(cfg.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS))

    lines = [
        f"**Tarif Aktif per Bulan:** Regular **{_rp(reg_fee)}** &bull; Premium **{_rp(prem_fee)}** &bull; Priority **{_rp(prio_fee)}**",
        f"**Batas Maksimal Tunggakan:** **{max_arr:,}** bulan".replace(",", "."),
    ]
    if isinstance(stats, dict):
        earned = int(stats.get("monthly_admin_fee_total_rp", 0) or 0)
        tot_arr = int(stats.get("total_arrears_rp", 0) or 0)
        arr_cnt = int(stats.get("customers_with_arrears_count", 0) or 0)
        act_cnt = sum((stats.get("active_tier_counts") or {}).values())
        blk_cnt = int(stats.get("blocked_count", 0) or 0)
        lines.append(
            f"**Kas Bank dari Biaya Admin Bulanan:** **{_rp(earned)}** &bull; "
            f"**Total Tunggakan Nasabah:** **{_rp(tot_arr)}** ({arr_cnt} akun — *belum masuk Kas Bank sampai terbayar*)"
        )
        lines.append(
            f"**Populasi Nasabah:** **{act_cnt}** aktif, **{blk_cnt}** diblokir (dilewati), akun Admin dikecualikan."
        )
    return "\n\n".join(lines)


def render_monthly_fee_impact_html(
    reg_fee_raw,
    prem_fee_raw,
    prio_fee_raw,
    stats: dict | None = None,
) -> str:
    """Peringatan dampak live & referensi tarif ideal untuk form biaya admin bulanan."""
    reg_v = _safe_whole_opt(reg_fee_raw)
    prem_v = _safe_whole_opt(prem_fee_raw)
    prio_v = _safe_whole_opt(prio_fee_raw)

    errors = []
    for lbl, v in (("Regular", reg_v), ("Premium", prem_v), ("Priority", prio_v)):
        if v is None:
            errors.append(f"Tarif {lbl} harus berupa angka bulat.")
        elif v < 0:
            errors.append(f"Tarif {lbl} tidak boleh negatif.")
        elif v > MAX_MONTHLY_ADMIN_FEE_RP:
            errors.append(f"Tarif {lbl} melebihi batas {_rp_nbsp(MAX_MONTHLY_ADMIN_FEE_RP)}.")

    if errors:
        err_html = "<br/>".join(html.escape(e) for e in errors)
        return (
            '<div style="padding:12px 14px;border-radius:10px;border:1px solid #ef4444;'
            'background:rgba(127,29,29,0.35);color:#fecaca;font-size:0.84rem;line-height:1.45;">'
            f'<strong>Input Tarif Tidak Valid:</strong><br/>{err_html}</div>'
        )

    assert reg_v is not None and prem_v is not None and prio_v is not None
    warnings = []
    if reg_v > _IDEAL_MONTHLY_FEE_MAX_RP["regular"]:
        warnings.append(
            f"Tarif <strong>Regular</strong> ({html.escape(_rp_nbsp(reg_v))}) melebihi referensi ideal Rp\u00a00–15.000."
        )
    if prem_v > _IDEAL_MONTHLY_FEE_MAX_RP["premium"]:
        warnings.append(
            f"Tarif <strong>Premium</strong> ({html.escape(_rp_nbsp(prem_v))}) melebihi referensi ideal Rp\u00a00–5.000."
        )
    if prio_v > _IDEAL_MONTHLY_FEE_MAX_RP["priority"]:
        warnings.append(
            f"Tarif <strong>Priority</strong> ({html.escape(_rp_nbsp(prio_v))}) melebihi referensi ideal Rp\u00a00 (dapat menurunkan daya tarik tier tertinggi)."
        )

    tier_counts = (stats or {}).get("active_tier_counts") or {"regular": 0, "premium": 0, "priority": 0}
    balances_by_tier = (stats or {}).get("active_balances_by_tier") or {}
    fees = {"regular": reg_v, "premium": prem_v, "priority": prio_v}

    potential_rp = 0
    collectible_rp = 0
    arrears_est_rp = 0
    est_arrears_cnt = 0
    est_drain_cnt = 0

    for tid in ("regular", "premium", "priority"):
        f_rp = fees[tid]
        bal_list = balances_by_tier.get(tid)
        cnt = len(bal_list) if isinstance(bal_list, list) else int(tier_counts.get(tid, 0) or 0)
        potential_rp += f_rp * cnt
        if isinstance(bal_list, list) and f_rp > 0:
            for b in bal_list:
                bi = int(b or 0)
                if bi >= f_rp:
                    collectible_rp += f_rp
                    if bi > 0 and f_rp >= bi * 0.5:
                        est_drain_cnt += 1
                else:
                    arrears_est_rp += f_rp
                    est_arrears_cnt += 1

    if est_arrears_cnt > 0:
        warnings.append(
            f"Berpotensi memicu <strong>{est_arrears_cnt} nasabah masuk tunggakan</strong> "
            f"(<span style='white-space:nowrap'>{html.escape(_rp_nbsp(arrears_est_rp))}</span> belum masuk Kas Bank)."
        )
    if est_drain_cnt > 0:
        warnings.append(
            f"Risiko saldo terkuras: <strong>{est_drain_cnt} nasabah</strong> akan kehilangan &ge;50% saldo bulan ini."
        )

    border = "#f59e0b" if warnings else "#10b981"
    bg = "rgba(120,53,15,0.28)" if warnings else "rgba(6,78,59,0.26)"
    title_col = "#fde68a" if warnings else "#a7f3d0"
    warn_html = (
        '<ul style="margin:6px 0 0 18px;padding:0;color:#fde68a;">'
        + "".join(f"<li>{w}</li>" for w in warnings)
        + "</ul>"
        if warnings
        else '<div style="margin-top:6px;color:#a7f3d0;">Seluruh tarif berada dalam rentang referensi ideal.</div>'
    )

    return f"""
    <div style="padding:12px 14px;border-radius:10px;border:1px solid {border};background:{bg};color:#e2e8f0;font-size:0.83rem;line-height:1.45;">
        <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px 14px;">
            <strong style="color:{title_col};">Estimasi Dampak Bulanan (Live)</strong>
            <span style="font-size:0.78rem;color:#cbd5e1;">Referensi Ideal &bull; Regular: Rp&nbsp;0&ndash;15.000 &bull; Premium: Rp&nbsp;0&ndash;5.000 &bull; Priority: Rp&nbsp;0</span>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:8px;margin-top:8px;">
            <div style="padding:8px 10px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid rgba(148,163,184,0.2);">
                <div style="font-size:0.72rem;color:#94a3b8;text-transform:uppercase;">Potensi Kotor / Bulan</div>
                <div style="font-size:1rem;font-weight:800;white-space:nowrap;">{html.escape(_rp_nbsp(potential_rp))}</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid rgba(148,163,184,0.2);">
                <div style="font-size:0.72rem;color:#94a3b8;text-transform:uppercase;">Estimasi Tertagih (Saldo Cukup)</div>
                <div style="font-size:1rem;font-weight:800;color:#34d399;white-space:nowrap;">{html.escape(_rp_nbsp(collectible_rp))}</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid rgba(148,163,184,0.2);">
                <div style="font-size:0.72rem;color:#94a3b8;text-transform:uppercase;">Risiko Tunggakan / Bulan</div>
                <div style="font-size:1rem;font-weight:800;color:#fbbf24;white-space:nowrap;">{html.escape(_rp_nbsp(arrears_est_rp))} ({est_arrears_cnt} akun)</div>
            </div>
        </div>
        {warn_html}
    </div>
    """


def render_arrears_friction_html(max_arrears_raw) -> str:
    """Peringatan psikologis bertingkat untuk batas tunggakan (0–1.200 bulan)."""
    m = _safe_whole_opt(max_arrears_raw)
    level = get_arrears_risk_level(m) if m is not None else "invalid"

    if level == "invalid":
        return (
            '<div style="padding:12px 14px;border-radius:10px;border:1px solid #ef4444;'
            'background:rgba(127,29,29,0.38);color:#fecaca;font-size:0.84rem;line-height:1.45;">'
            f'<strong>Batas Tunggakan Tidak Valid:</strong> Masukkan angka bulat antara '
            f'<strong>{MIN_ARREARS_MONTHS}</strong> dan <strong>{MAX_ARREARS_MONTHS:,}</strong> bulan (100 tahun). '
            'Backend akan menolak nilai di luar rentang secara fail-closed.'
            '</div>'
        ).replace(",", ".")

    assert m is not None
    years_txt = f" (~{m / 12:.1f} tahun)" if m >= 12 else ""
    if level == "normal":
        badge, color, border, bg = "IDEAL / NORMAL (HIJAU)", "#34d399", "#10b981", "rgba(6,78,59,0.26)"
        body = (
            f"Batas <strong>{m} bulan{html.escape(years_txt)}</strong> berada pada zona aman dan wajar. "
            "Konfigurasi dapat disimpan secara normal tanpa konfirmasi tambahan."
        )
    elif level == "warn":
        badge, color, border, bg = "KETAT / WASPADA (KUNING)", "#fbbf24", "#eab308", "rgba(113,63,18,0.30)"
        body = (
            f"Batas <strong>{m} bulan{html.escape(years_txt)}</strong> mulai ketat untuk nasabah pasif. "
            "Tunggakan yang menumpuk berisiko membuat nasabah enggan kembali. "
            "<strong>Wajib centang konfirmasi risiko</strong> sebelum menyimpan."
        )
    elif level == "danger":
        badge, color, border, bg = "EKSTREM / BERBAHAYA (ORANYE)", "#fb923c", "#f97316", "rgba(124,45,18,0.35)"
        body = (
            f"Peringatan keras! Batas <strong>{m} bulan{html.escape(years_txt)}</strong> dapat menciptakan beban "
            "tunggakan multi-tahun bagi akun pasif dan menggelembungkan piutang semu. "
            "<strong>Wajib centang konfirmasi risiko</strong> sebelum menyimpan."
        )
    else:
        badge, color, border, bg = "ABSURD / KRITIS (MERAH)", "#f87171", "#ef4444", "rgba(127,29,29,0.42)"
        body = (
            f"PERINGATAN KRITIS! Batas <strong>{m:,} bulan{html.escape(years_txt)}</strong> adalah pengaturan ekstrem "
            "hingga satu abad. Pengaturan ini dapat membuat nasabah pasif menanggung tunggakan sangat besar dan tidak realistis. "
            f"Untuk melanjutkan, ketik frasa konfirmasi eksak: <code style='color:#fef08a;font-weight:800;'>{html.escape(ARREARS_CONFIRM_PHRASE)}</code> "
            "(juga divalidasi ulang di backend)."
        ).replace(",", ".")

    return (
        f'<div style="padding:12px 14px;border-radius:10px;border:1px solid {border};background:{bg};'
        f'color:#f1f5f9;font-size:0.84rem;line-height:1.5;">'
        f'<div style="font-weight:800;color:{color};letter-spacing:0.03em;margin-bottom:4px;">{badge}</div>'
        f'<div>{body}</div>'
        f'</div>'
    )


def render_arrears_simulation_table_html(reg_fee_raw, max_arrears_raw=None) -> str:
    """Tabel simulasi dampak live untuk skenario 3, 12, 120, dan 1.200 bulan."""
    reg_v = _safe_whole_opt(reg_fee_raw)
    if reg_v is None or reg_v < 0:
        reg_fee = 0
        invalid_note = '<div style="color:#fca5a5;font-size:0.78rem;margin-bottom:6px;">Tarif Regular belum valid — menampilkan simulasi dengan dasar Rp&nbsp;0.</div>'
    else:
        reg_fee = reg_v
        invalid_note = ""
    cur_max = _safe_whole_opt(max_arrears_raw)

    scenarios = (
        (3, "Normal (Hijau)", "#34d399", "Beban ringan; ideal untuk menjaga retensi nasabah pasif."),
        (12, "Waspada (Kuning)", "#fbbf24", "Setara 1 tahun biaya admin; nasabah pasif mungkin terkejut saat kembali."),
        (120, "Kritis (Merah)", "#f87171", "10 tahun tunggakan; berisiko memicu abandon akun & piutang semu besar."),
        (1_200, "Absurd / Maks (Merah)", "#ef4444", "100 tahun tunggakan; tidak realistis secara bisnis — hanya untuk stress test."),
    )
    rows_html = []
    for months, zone_lbl, z_col, note in scenarios:
        per_one = reg_fee * months
        per_100 = per_one * 100
        active_mark = (
            ' style="background:rgba(56,189,248,0.14);border-left:3px solid #38bdf8;"'
            if cur_max == months
            else ""
        )
        m_txt = f"{months:,}".replace(",", ".")
        rows_html.append(
            f"<tr{active_mark}>"
            f'<td style="padding:8px 10px;border-bottom:1px solid rgba(148,163,184,0.16);white-space:nowrap;"><strong>{m_txt} bln</strong> ({months // 12 if months >= 12 else 0} th)</td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid rgba(148,163,184,0.16);white-space:nowrap;color:{z_col};font-weight:700;">{html.escape(zone_lbl)}</td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid rgba(148,163,184,0.16);text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums;"><strong>{html.escape(_rp_nbsp(per_one))}</strong></td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid rgba(148,163,184,0.16);text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums;"><strong>{html.escape(_rp_nbsp(per_100))}</strong></td>'
            f'<td style="padding:8px 10px;border-bottom:1px solid rgba(148,163,184,0.16);color:#cbd5e1;">{html.escape(note)}</td>'
            f"</tr>"
        )

    return f"""
    <div style="margin-top:8px;padding:12px 14px;border-radius:10px;border:1px solid rgba(148,163,184,0.22);background:rgba(15,23,42,0.65);color:#f1f5f9;">
        <div style="font-size:0.86rem;font-weight:700;margin-bottom:6px;">
            Tabel Simulasi Dampak Live — Dasar Tarif Regular:
            <span style="color:#38bdf8;white-space:nowrap;">{html.escape(_rp_nbsp(reg_fee))}/bulan</span>
        </div>
        {invalid_note}
        <div style="overflow-x:auto;">
            <table style="width:100%;border-collapse:collapse;font-size:0.8rem;">
                <thead>
                    <tr style="background:rgba(30,41,59,0.85);color:#cbd5e1;">
                        <th style="padding:8px 10px;text-align:left;border-bottom:1px solid rgba(148,163,184,0.28);white-space:nowrap;">Skenario Batas</th>
                        <th style="padding:8px 10px;text-align:left;border-bottom:1px solid rgba(148,163,184,0.28);white-space:nowrap;">Zona Risiko</th>
                        <th style="padding:8px 10px;text-align:right;border-bottom:1px solid rgba(148,163,184,0.28);white-space:nowrap;">Tunggakan / 1 Nasabah Pasif</th>
                        <th style="padding:8px 10px;text-align:right;border-bottom:1px solid rgba(148,163,184,0.28);white-space:nowrap;">Tunggakan / 100 Nasabah Pasif</th>
                        <th style="padding:8px 10px;text-align:left;border-bottom:1px solid rgba(148,163,184,0.28);">Catatan Efek Samping</th>
                    </tr>
                </thead>
                <tbody>{''.join(rows_html)}</tbody>
            </table>
        </div>
        <div style="margin-top:8px;font-size:0.75rem;color:#94a3b8;line-height:1.4;">
            <strong>Asumsi penting:</strong> simulasi mengasumsikan nasabah pasif bersaldo di bawah tarif bulanan sehingga mekanisme <em>fail-closed</em> berlaku.
            Saldo nasabah tidak pernah negatif, dan <strong>tunggakan (<code>arrears</code>) belum dihitung masuk ke Kas Bank (<code>treasury</code>) sampai benar-benar terbayar</strong>.
        </div>
    </div>
    """


def render_monthly_fee_preview_html(report: dict | None) -> str:
    """Kartu ringkasan hasil pratinjau atau eksekusi biaya admin bulanan."""
    if not isinstance(report, dict) or not report.get("period"):
        return ""
    c = report.get("counts") or {}
    mode_lbl = "Hasil Eksekusi" if report.get("mode") == "execute" else "Pratinjau (Read-Only)"
    period = str(report.get("period", "-"))
    tot_charged = int(report.get("total_charged_rp", 0) or 0)
    tot_arrears = int(report.get("total_new_arrears_rp", 0) or 0)
    extra_treasury = ""
    if report.get("mode") == "execute":
        extra_treasury = (
            f'<div style="margin-top:8px;font-size:0.78rem;color:#cbd5e1;">'
            f'Saldo Kas Bank setelah eksekusi: <strong style="color:#34d399;white-space:nowrap;">'
            f'{html.escape(_rp_nbsp(report.get("treasury_balance_after_rp", 0)))}</strong> '
            f'(tunggakan baru tidak ditambahkan ke Kas Bank).</div>'
        )
    return f"""
    <div style="padding:12px 14px;border-radius:10px;border:1px solid rgba(148,163,184,0.24);background:rgba(15,23,42,0.7);color:#f1f5f9;">
        <div style="font-size:0.86rem;font-weight:700;margin-bottom:8px;">
            {html.escape(mode_lbl)} — Periode <code>{html.escape(period)}</code>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;font-size:0.78rem;">
            <div style="padding:8px 10px;border-radius:8px;background:rgba(6,78,59,0.3);border:1px solid rgba(16,185,129,0.35);">
                <div style="color:#94a3b8;">Dipungut</div>
                <div style="font-size:0.95rem;font-weight:800;color:#34d399;">{int(c.get('charged', 0))} akun</div>
                <div style="white-space:nowrap;color:#a7f3d0;">{html.escape(_rp_nbsp(tot_charged))}</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(113,63,18,0.3);border:1px solid rgba(234,179,8,0.35);">
                <div style="color:#94a3b8;">Tunggakan Baru</div>
                <div style="font-size:0.95rem;font-weight:800;color:#fbbf24;">{int(c.get('arrears', 0))} akun</div>
                <div style="white-space:nowrap;color:#fde68a;">{html.escape(_rp_nbsp(tot_arrears))}</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(127,29,29,0.32);border:1px solid rgba(239,68,68,0.35);">
                <div style="color:#94a3b8;">Batas / Capped</div>
                <div style="font-size:0.95rem;font-weight:800;color:#f87171;">{int(c.get('arrears_capped', 0))} akun</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.22);">
                <div style="color:#94a3b8;">Gratis (Rp 0)</div>
                <div style="font-size:0.95rem;font-weight:800;">{int(c.get('free', 0))} akun</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.22);">
                <div style="color:#94a3b8;">Diblokir</div>
                <div style="font-size:0.95rem;font-weight:800;">{int(c.get('skipped_blocked', 0))} akun</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.22);">
                <div style="color:#94a3b8;">Sudah Diproses</div>
                <div style="font-size:0.95rem;font-weight:800;">{int(c.get('already_processed', 0))} akun</div>
            </div>
            <div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.22);">
                <div style="color:#94a3b8;">Admin Dikecualikan</div>
                <div style="font-size:0.95rem;font-weight:800;">{int(c.get('excluded_admin', 0))} akun</div>
            </div>
        </div>
        {extra_treasury}
    </div>
    """


def format_monthly_fee_preview_rows(report: dict | None) -> List[list]:
    """Baris tabel pratinjau / hasil eksekusi biaya admin bulanan."""
    if not isinstance(report, dict):
        return []
    rows = []
    for item in report.get("items", []):
        if not isinstance(item, dict):
            continue
        rows.append([
            str(item.get("username", "")),
            str(item.get("tier_label") or tier_label(item.get("tier_at_charge"))),
            _rp(item.get("balance_rp", 0)),
            _rp(item.get("fee_rp", 0)),
            f"{int(item.get('active_arrears_months', 0))} bln ({_rp(item.get('total_arrears_rp', 0))})",
            _MONTHLY_FEE_STATUS_LABELS.get(item.get("status"), str(item.get("status", "-"))),
            str(item.get("note", "")),
        ])
    return rows


# ═══════════════════════════════════════════════════════════════
# PANEL DEPOSITO BERJANGKA (PILIHAN 2C-3)
# ═══════════════════════════════════════════════════════════════

TERM_DEPOSIT_CUSTOMER_HEADERS = [
    "ID Deposito",
    "Pokok",
    "Tenor",
    "Bunga p.a.",
    "Proyeksi Bunga",
    "Jatuh Tempo",
    "Status",
    "Nilai Cair",
]

TERM_DEPOSIT_ADMIN_HEADERS = [
    "ID Deposito",
    "Nasabah",
    "Pokok",
    "Tenor",
    "Bunga p.a.",
    "Proyeksi Bunga",
    "Jatuh Tempo",
    "Status",
    "Nilai Cair",
]

_TERM_DEPOSIT_STATUS_LABELS = {
    "active": "Aktif",
    "matured": "Jatuh Tempo (Siap Cair)",
    "settled": "Cair (Jatuh Tempo)",
    "broken_early": "Cair Dini",
}


def _td_status_label(status) -> str:
    s = str(status or "").strip().lower()
    return _TERM_DEPOSIT_STATUS_LABELS.get(s, s or "-")


def _td_payout_text(contract: dict) -> str:
    eff_status = str(contract.get("effective_status") or contract.get("status") or "").strip().lower()
    principal = int(contract.get("principal_rp", 0) or 0)
    expected_interest = int(contract.get("expected_interest_rp", 0) or 0)
    if eff_status == "settled":
        p_out = int(contract.get("payout_principal_rp", 0) or 0)
        i_out = int(contract.get("payout_interest_rp", 0) or 0)
        return _rp(p_out + i_out)
    if eff_status == "broken_early":
        p_out = int(contract.get("payout_principal_rp", 0) or 0)
        pen = int(contract.get("penalty_rp", 0) or 0)
        if pen > 0:
            return f"{_rp(p_out)} (Penalti {_rp(pen)})"
        return _rp(p_out)
    return f"Est. {_rp(principal + expected_interest)}"


def render_admin_term_deposit_overview_html(summary: dict | None, cfg: dict | None = None) -> str:
    """Ringkasan HTML murni konfigurasi & eksposur global deposito berjangka beserta guardrail treasury."""
    s = summary if isinstance(summary, dict) else {}
    clean_cfg = sanitize_term_deposit_config(cfg if isinstance(cfg, dict) else s.get("config"))
    enabled = bool(clean_cfg.get("enabled", True))
    status_lbl = "Aktif" if enabled else "Nonaktif"
    status_bg = "rgba(16,185,129,0.16)" if enabled else "rgba(239,68,68,0.16)"
    status_bd = "rgba(16,185,129,0.38)" if enabled else "rgba(239,68,68,0.38)"
    status_col = "#6ee7b7" if enabled else "#fca5a5"

    tenors = clean_cfg.get("tenors") or dict(DEFAULT_TERM_DEPOSIT_TENORS)
    tenor_pills = "".join(
        f'<span style="display:inline-flex;align-items:center;padding:3px 10px;border-radius:999px;'
        f'background:rgba(56,189,248,0.12);border:1px solid rgba(56,189,248,0.30);'
        f'color:#e0f2fe;font-size:0.76rem;font-weight:700;white-space:nowrap;">'
        f'{html.escape(str(int(d)), quote=True)} hr &middot; {html.escape(f"{float(r):g}% p.a.", quote=True)}'
        f'</span>'
        for d, r in sorted(tenors.items(), key=lambda kv: int(kv[0]))
    )

    min_principal = int(clean_cfg.get("min_principal_rp", DEFAULT_MIN_PRINCIPAL_RP))
    max_active = int(clean_cfg.get("max_active_per_account", DEFAULT_MAX_ACTIVE_PER_ACCOUNT))
    penalty_pct = float(clean_cfg.get("early_break_penalty_pct", DEFAULT_EARLY_BREAK_PENALTY_PCT))
    buffer_ratio = float(clean_cfg.get("treasury_liquidity_buffer_ratio", DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO))

    locked_principal = int(s.get("global_locked_principal_rp", s.get("locked_principal_rp", 0)) or 0)
    active_interest = int(s.get("global_active_interest_liability_rp", s.get("active_interest_liability_rp", 0)) or 0)
    treasury_bal = int(s.get("treasury_balance_rp", 0) or 0)
    interest_budget = int(s.get("treasury_interest_budget_rp", 0) or 0)
    remaining_cap = int(s.get("treasury_remaining_interest_capacity_rp", 0) or 0)

    active_n = int(s.get("active_count", 0) or 0)
    matured_n = int(s.get("matured_ready_count", 0) or 0)
    settled_n = int(s.get("settled_count", 0) or 0)
    broken_n = int(s.get("broken_early_count", 0) or 0)

    cap_col = "#34d399" if remaining_cap > 0 else "#f87171"

    return f"""
    <div style="padding:14px;border-radius:12px;border:1px solid rgba(148,163,184,0.22);background:rgba(15,23,42,0.72);color:#e2e8f0;">
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
            <div style="font-size:0.92rem;font-weight:800;color:#f8fafc;">Ringkasan Global &amp; Guardrail Likuiditas Deposito Berjangka</div>
            <span style="display:inline-flex;align-items:center;padding:3px 10px;border-radius:999px;font-size:0.74rem;font-weight:700;background:{status_bg};border:1px solid {status_bd};color:{status_col};">Layanan {html.escape(status_lbl, quote=True)}</span>
        </div>
        <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:12px;">
            <span style="font-size:0.76rem;color:#94a3b8;margin-right:2px;">Tenor Aktif:</span>
            {tenor_pills}
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:8px;margin-bottom:10px;">
            <div style="padding:9px 11px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.18);">
                <div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Total Pokok Terkunci</div>
                <div style="font-size:1.02rem;font-weight:800;color:#f8fafc;white-space:nowrap;">{html.escape(_rp_nbsp(locked_principal), quote=True)}</div>
                <div style="font-size:0.70rem;color:#94a3b8;">{active_n} aktif &bull; {matured_n} siap cair</div>
            </div>
            <div style="padding:9px 11px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.18);">
                <div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Kewajiban Bunga Aktif</div>
                <div style="font-size:1.02rem;font-weight:800;color:#fbbf24;white-space:nowrap;">{html.escape(_rp_nbsp(active_interest), quote=True)}</div>
                <div style="font-size:0.70rem;color:#94a3b8;">Proyeksi kontrak terbuka</div>
            </div>
            <div style="padding:9px 11px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.18);">
                <div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Anggaran Bunga Guardrail</div>
                <div style="font-size:1.02rem;font-weight:800;color:#38bdf8;white-space:nowrap;">{html.escape(_rp_nbsp(interest_budget), quote=True)}</div>
                <div style="font-size:0.70rem;color:#94a3b8;">Buffer rasio {html.escape(f"{buffer_ratio:g}", quote=True)} &bull; Kas {html.escape(_rp_nbsp(treasury_bal), quote=True)}</div>
            </div>
            <div style="padding:9px 11px;border-radius:8px;background:rgba(30,41,59,0.65);border:1px solid rgba(148,163,184,0.18);">
                <div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Sisa Anggaran Bunga</div>
                <div style="font-size:1.02rem;font-weight:800;color:{cap_col};white-space:nowrap;">{html.escape(_rp_nbsp(remaining_cap), quote=True)}</div>
                <div style="font-size:0.70rem;color:#94a3b8;">Selesai: {settled_n} cair &bull; {broken_n} dini</div>
            </div>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:8px 16px;padding-top:8px;border-top:1px solid rgba(148,163,184,0.15);font-size:0.76rem;color:#cbd5e1;">
            <span>Pokok Min: <strong>{html.escape(_rp_nbsp(min_principal), quote=True)}</strong></span>
            <span>Maks Aktif / Akun: <strong>{html.escape(str(max_active), quote=True)} kontrak</strong></span>
            <span>Penalti Cair Dini: <strong>{html.escape(f"{penalty_pct:g}%", quote=True)}</strong> (bunga hangus 0%)</span>
            <span>Buffer Likuiditas Treasury: <strong>{html.escape(f"{buffer_ratio:g}", quote=True)}</strong></span>
        </div>
    </div>
    """


def render_customer_term_deposit_rules_html(cfg: dict | None, summary: dict | None = None) -> str:
    """Ringkasan aturan aktif deposito berjangka untuk nasabah (dan ringkasan posisi akun bila tersedia)."""
    clean_cfg = sanitize_term_deposit_config(cfg if isinstance(cfg, dict) else (summary or {}).get("config"))
    enabled = bool(clean_cfg.get("enabled", True))
    tenors = clean_cfg.get("tenors") or dict(DEFAULT_TERM_DEPOSIT_TENORS)
    min_principal = int(clean_cfg.get("min_principal_rp", DEFAULT_MIN_PRINCIPAL_RP))
    max_active = int(clean_cfg.get("max_active_per_account", DEFAULT_MAX_ACTIVE_PER_ACCOUNT))
    penalty_pct = float(clean_cfg.get("early_break_penalty_pct", DEFAULT_EARLY_BREAK_PENALTY_PCT))

    tenor_items = "".join(
        f'<span style="display:inline-flex;align-items:center;padding:3px 10px;border-radius:999px;'
        f'background:rgba(56,189,248,0.12);border:1px solid rgba(56,189,248,0.30);'
        f'color:#e0f2fe;font-size:0.76rem;font-weight:700;white-space:nowrap;">'
        f'{html.escape(str(int(d)), quote=True)} Hari: {html.escape(f"{float(r):g}% p.a.", quote=True)}'
        f'</span>'
        for d, r in sorted(tenors.items(), key=lambda kv: int(kv[0]))
    )
    status_banner = (
        '<span style="color:#6ee7b7;font-weight:700;">Layanan Aktif</span>'
        if enabled
        else '<span style="color:#fca5a5;font-weight:700;">Layanan Sedang Dinonaktifkan Sementara</span>'
    )
    penalty_txt = (
        f"bunga hangus 0% + penalti {penalty_pct:g}% dari pokok"
        if penalty_pct > 0
        else "bunga hangus 0% (tanpa penalti pokok / 0%)"
    )

    pos_html = ""
    if isinstance(summary, dict):
        locked = int(summary.get("locked_principal_rp", 0) or 0)
        interest = int(summary.get("active_interest_liability_rp", 0) or 0)
        open_n = int(summary.get("open_count", 0) or 0)
        matured_n = int(summary.get("matured_ready_count", 0) or 0)
        pos_html = (
            '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-top:10px;">'
            '<div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.62);border:1px solid rgba(148,163,184,0.18);">'
            '<div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Pokok Deposito Anda</div>'
            f'<div style="font-size:1rem;font-weight:800;color:#f8fafc;white-space:nowrap;">{html.escape(_rp_nbsp(locked), quote=True)}</div></div>'
            '<div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.62);border:1px solid rgba(148,163,184,0.18);">'
            '<div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Proyeksi Bunga Aktif</div>'
            f'<div style="font-size:1rem;font-weight:800;color:#34d399;white-space:nowrap;">+{html.escape(_rp_nbsp(interest), quote=True)}</div></div>'
            '<div style="padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.62);border:1px solid rgba(148,163,184,0.18);">'
            '<div style="font-size:0.71rem;color:#94a3b8;text-transform:uppercase;">Kontrak Terbuka</div>'
            f'<div style="font-size:1rem;font-weight:800;color:#f8fafc;">{open_n} / {max_active} aktif</div>'
            f'<div style="font-size:0.70rem;color:#fbbf24;">{matured_n} siap dicairkan</div></div>'
            '</div>'
        )

    return f"""
    <div style="padding:13px 14px;border-radius:12px;border:1px solid rgba(148,163,184,0.22);background:rgba(15,23,42,0.72);color:#e2e8f0;font-size:0.82rem;line-height:1.45;">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:8px;">
            <strong style="font-size:0.9rem;color:#f8fafc;">Aturan Aktif Deposito Berjangka</strong>
            <span>{status_banner}</span>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px;">{tenor_items}</div>
        <div style="display:flex;flex-wrap:wrap;gap:6px 16px;font-size:0.78rem;color:#cbd5e1;">
            <span>Pokok minimal: <strong>{html.escape(_rp_nbsp(min_principal), quote=True)}</strong></span>
            <span>Maksimal kontrak aktif: <strong>{html.escape(str(max_active), quote=True)} kontrak</strong></span>
            <span>Pencairan dini: <strong>{html.escape(penalty_txt, quote=True)}</strong></span>
        </div>
        {pos_html}
    </div>
    """


def render_customer_term_deposit_preview_html(principal_raw, tenor_days_raw, cfg: dict | None = None) -> str:
    """Pratinjau estimasi bunga deposito berjangka tanpa mutasi disk."""
    clean_cfg = sanitize_term_deposit_config(cfg)
    if not clean_cfg.get("enabled", True):
        return (
            '<div style="padding:10px 12px;border-radius:10px;border:1px solid rgba(239,68,68,0.4);'
            'background:rgba(127,29,29,0.28);color:#fecaca;font-size:0.82rem;">'
            'Layanan deposito berjangka sedang dinonaktifkan sementara oleh Admin Bank.'
            '</div>'
        )

    principal = _safe_whole_opt(principal_raw)
    tenor = _safe_whole_opt(tenor_days_raw)
    min_principal = int(clean_cfg.get("min_principal_rp", DEFAULT_MIN_PRINCIPAL_RP))
    tenors = clean_cfg.get("tenors") or {}
    penalty_pct = float(clean_cfg.get("early_break_penalty_pct", DEFAULT_EARLY_BREAK_PENALTY_PCT))

    if principal is None or principal <= 0:
        return (
            '<div style="padding:10px 12px;border-radius:10px;border:1px solid rgba(148,163,184,0.25);'
            'background:rgba(30,41,59,0.55);color:#cbd5e1;font-size:0.82rem;">'
            f'Masukkan nominal pokok bulat minimal <strong>{html.escape(_rp_nbsp(min_principal), quote=True)}</strong> untuk melihat estimasi bunga.'
            '</div>'
        )
    if principal < min_principal:
        return (
            '<div style="padding:10px 12px;border-radius:10px;border:1px solid rgba(245,158,11,0.42);'
            'background:rgba(120,53,15,0.28);color:#fde68a;font-size:0.82rem;">'
            f'Nominal pokok di bawah batas minimal <strong>{html.escape(_rp_nbsp(min_principal), quote=True)}</strong>.'
            '</div>'
        )
    if tenor is None or tenor not in tenors:
        return (
            '<div style="padding:10px 12px;border-radius:10px;border:1px solid rgba(245,158,11,0.42);'
            'background:rgba(120,53,15,0.28);color:#fde68a;font-size:0.82rem;">'
            'Pilih tenor deposito yang tersedia pada konfigurasi aktif.'
            '</div>'
        )

    rate_pct = float(tenors[tenor])
    est_interest = calculate_expected_interest_rp(principal, rate_pct, tenor)
    total_maturity = principal + est_interest
    pen_rp = calculate_early_break_penalty_rp(principal, penalty_pct)
    early_note = (
        f"Jika dicairkan dini: bunga hangus 0% dan penalti {penalty_pct:g}% ({_rp(pen_rp)}) sehingga pokok kembali {_rp(principal - pen_rp)}."
        if penalty_pct > 0
        else "Jika dicairkan dini: bunga hangus 0% tanpa penalti pokok (100% pokok kembali)."
    )

    return (
        '<div style="padding:11px 13px;border-radius:10px;border:1px solid rgba(16,185,129,0.38);'
        'background:rgba(6,78,59,0.25);color:#e2e8f0;font-size:0.82rem;line-height:1.45;">'
        '<div style="font-weight:700;color:#6ee7b7;margin-bottom:4px;">Pratinjau Estimasi Hasil Deposito (Bunga Terkunci)</div>'
        f'<div>Pokok: <strong>{html.escape(_rp_nbsp(principal), quote=True)}</strong> &bull; '
        f'Tenor: <strong>{html.escape(str(tenor), quote=True)} hari</strong> &bull; '
        f'Bunga: <strong>{html.escape(f"{rate_pct:g}% p.a.", quote=True)}</strong></div>'
        f'<div style="margin-top:4px;">Estimasi Bunga: <strong style="color:#34d399;">+{html.escape(_rp_nbsp(est_interest), quote=True)}</strong> &bull; '
        f'Total Cair Jatuh Tempo: <strong style="color:#f8fafc;">{html.escape(_rp_nbsp(total_maturity), quote=True)}</strong></div>'
        f'<div style="margin-top:5px;font-size:0.76rem;color:#fde68a;">{html.escape(early_note, quote=True)}</div>'
        '</div>'
    )


def format_term_deposit_rows(contracts: List[dict] | None, include_username: bool = False) -> List[list]:
    """Konversi daftar kontrak deposito ke baris tabel (murni, tanpa efek samping)."""
    if not isinstance(contracts, list):
        return []
    rows: List[list] = []
    for c in contracts:
        if not isinstance(c, dict):
            continue
        eff_status = str(c.get("effective_status") or c.get("status") or "").strip().lower()
        row = [str(c.get("deposit_id", "-"))]
        if include_username:
            row.append(str(c.get("username", "-")))
        row.extend([
            _rp(c.get("principal_rp", 0)),
            f"{int(c.get('tenor_days', 0) or 0)} hr",
            f"{float(c.get('annual_rate_pct', 0.0) or 0.0):g}%",
            _rp(c.get("expected_interest_rp", 0)),
            _time_short(c.get("maturity_at")),
            _td_status_label(eff_status),
            _td_payout_text(c),
        ])
        rows.append(row)
    return rows


def render_term_deposit_contracts_html(contracts: List[dict] | None, include_username: bool = False) -> str:
    """Render tabel/daftar kontrak deposito berjangka dalam HTML aman (seluruh field di-escape)."""
    items = [c for c in (contracts or []) if isinstance(c, dict)] if isinstance(contracts, list) else []
    if not items:
        return (
            '<div style="padding:14px;border-radius:10px;border:1px dashed rgba(148,163,184,0.32);'
            'background:rgba(15,23,42,0.45);color:#94a3b8;font-size:0.82rem;text-align:center;">'
            'Belum ada kontrak deposito berjangka yang tercatat.'
            '</div>'
        )

    headers = TERM_DEPOSIT_ADMIN_HEADERS if include_username else TERM_DEPOSIT_CUSTOMER_HEADERS
    th_html = "".join(
        f'<th style="padding:8px 10px;text-align:left;border-bottom:1px solid rgba(148,163,184,0.28);white-space:nowrap;">'
        f'{html.escape(h, quote=True)}</th>'
        for h in headers
    )
    body_rows = []
    for row in format_term_deposit_rows(items, include_username=include_username):
        tds = "".join(
            f'<td style="padding:8px 10px;border-bottom:1px solid rgba(148,163,184,0.14);white-space:nowrap;">'
            f'{html.escape(str(cell), quote=True)}</td>'
            for cell in row
        )
        body_rows.append(f"<tr>{tds}</tr>")

    return (
        '<div style="overflow-x:auto;border:1px solid rgba(148,163,184,0.22);border-radius:10px;background:rgba(15,23,42,0.65);">'
        '<table style="width:100%;border-collapse:collapse;font-size:0.80rem;color:#e2e8f0;">'
        f'<thead><tr style="background:rgba(30,41,59,0.85);color:#cbd5e1;">{th_html}</tr></thead>'
        f'<tbody>{"".join(body_rows)}</tbody>'
        '</table></div>'
    )
