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
from typing import List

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
}
_ACTION_LABELS = {
    "TIER_OVERRIDE": "Override Tier",
    "TIER_OVERRIDE_RELEASE": "Lepas Override",
    "TIER_CONFIG_UPDATE": "Ubah Konfigurasi Tier",
    "MARKET_SIM_ADVANCE": "Simulasi Hari Pasar (+)",
    "MARKET_SIM_RESET": "Reset Hari Pasar",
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
            <div class="cb-adm-sub">Pajak langganan + pajak transfer (neto refund)</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pendapatan Biaya Admin</div>
            <div class="cb-stat-value">{html.escape(_rp(fee_income))}</div>
            <div class="cb-adm-sub">Biaya transfer P2P, Shop Coin, FX &amp; Investasi</div>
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
            e.get("target_username", ""),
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
        f"&bull; Biaya Investasi **{float(cfg.get('invest_fee_pct', 0.5)):g}%**\n\n"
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
