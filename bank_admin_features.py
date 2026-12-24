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
}
_ACTION_LABELS = {
    "TIER_OVERRIDE": "Override Tier",
    "TIER_OVERRIDE_RELEASE": "Lepas Override",
    "TIER_CONFIG_UPDATE": "Ubah Konfigurasi Tier",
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
            <div class="cb-adm-sub">Biaya transfer P2P (di luar kuota gratis tier)</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Total Pajak + Biaya Admin</div>
            <div class="cb-stat-value">{html.escape(_rp(income))}</div>
            <div class="cb-adm-sub">Masuk ke Kas Admin</div>
        </div>
        <div class="cb-stat-card cb-adm-cashback-card">
            <div class="cb-stat-label">Cashback Dibayarkan</div>
            <div class="cb-stat-value">{html.escape(_rp(cashback))}</div>
            <div class="cb-adm-sub">Beban promo tier (neto reversal refund)</div>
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
        f"EUR **{_rp(fx.get('EUR', 17_300))}** &bull; JPY **{_rp(fx.get('JPY', 106))}**\n\n"
        "*Perubahan hanya berlaku ke depan (forward-only): riwayat transaksi lama, nominal cashback lama, "
        "refund reversal historis, dan masa tenggang downgrade yang sudah berjalan tidak diubah.*"
    )
