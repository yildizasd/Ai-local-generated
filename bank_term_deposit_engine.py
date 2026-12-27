"""
bank_term_deposit_engine.py: Pure domain engine untuk Deposito Berjangka (Term Deposit) Celeste Bank (/bank).

Catatan arsitektur:
- Modul murni (tidak mengimpor Gradio, ui_theme, bank_portal, atau bank_service).
- Seluruh fungsi waktu menerima `now: Optional[datetime]` agar pengujian state machine
  dan jatuh tempo bersifat deterministik (clock injection).
- Aritmetika bunga, penalti, dan batas likuiditas memakai aritmetika integer eksak berbasis
  `Decimal` (floor) agar bebas galat floating-point biner.
"""
import copy
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Dict, Optional, Tuple

from numeric_input import parse_finite_number, parse_whole_number

# Status kontrak deposito berjangka
STATUS_ACTIVE = "active"
STATUS_MATURED = "matured"
STATUS_SETTLED = "settled"
STATUS_BROKEN_EARLY = "broken_early"

ALL_STATUSES = frozenset({
    STATUS_ACTIVE,
    STATUS_MATURED,
    STATUS_SETTLED,
    STATUS_BROKEN_EARLY,
})
OPEN_STATUSES = frozenset({STATUS_ACTIVE, STATUS_MATURED})
TERMINAL_STATUSES = frozenset({STATUS_SETTLED, STATUS_BROKEN_EARLY})

# Nilai default konfigurasi deposito berjangka (Sub-tahap 2C-1)
DEFAULT_TERM_DEPOSIT_TENORS: Dict[int, float] = {
    30: 4.0,
    90: 6.0,
    180: 8.0,
}
DEFAULT_MIN_PRINCIPAL_RP = 100_000
DEFAULT_MAX_ACTIVE_PER_ACCOUNT = 10
DEFAULT_EARLY_BREAK_PENALTY_PCT = 0.0
DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO = 1.0

# Batas aman keras (fail-closed)
MIN_TENOR_DAYS = 1
MAX_TENOR_DAYS = 3_650
MIN_ANNUAL_RATE_PCT = 0.0
MAX_ANNUAL_RATE_PCT = 100.0
MIN_PRINCIPAL_FLOOR_RP = 1
MAX_PRINCIPAL_CONFIG_RP = 100_000_000_000
MIN_ACTIVE_PER_ACCOUNT = 1
MAX_ACTIVE_PER_ACCOUNT_LIMIT = 100
MIN_PENALTY_PCT = 0.0
MAX_PENALTY_PCT = 100.0
MIN_BUFFER_RATIO = 0.01
MAX_BUFFER_RATIO = 1.0

DEFAULT_TERM_DEPOSIT_CONFIG: dict = {
    "enabled": True,
    "tenors": dict(DEFAULT_TERM_DEPOSIT_TENORS),
    "min_principal_rp": DEFAULT_MIN_PRINCIPAL_RP,
    "max_active_per_account": DEFAULT_MAX_ACTIVE_PER_ACCOUNT,
    "early_break_penalty_pct": DEFAULT_EARLY_BREAK_PENALTY_PCT,
    "treasury_liquidity_buffer_ratio": DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO,
}


def _parse_whole_strict(val, label: str) -> Tuple[bool, str, int]:
    """Validasi angka bulat ketat memakai numeric_input.parse_whole_number (tolak bool, float, None, kosong)."""
    if isinstance(val, (bool, float)) or val is None:
        return False, f"{label} harus berupa angka bulat valid.", 0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, f"{label} wajib diisi.", 0
        raw = s
    elif isinstance(val, int):
        raw = val
    else:
        return False, f"{label} harus berupa angka bulat valid.", 0
    try:
        whole = parse_whole_number(raw)
    except ValueError:
        return False, f"{label} harus berupa angka bulat valid.", 0
    return True, "", int(whole)


def _parse_finite_strict(val, label: str) -> Tuple[bool, str, float]:
    """Validasi angka desimal terbatas ketat memakai numeric_input.parse_finite_number."""
    if isinstance(val, bool) or val is None:
        return False, f"{label} harus berupa angka valid.", 0.0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, f"{label} wajib diisi.", 0.0
        raw = s
    else:
        raw = val
    try:
        num = parse_finite_number(raw)
    except ValueError:
        return False, f"{label} harus berupa angka valid.", 0.0
    return True, "", float(num)


def _floor_mul_div_decimal(amount: int, factor: Decimal, divisor: int) -> int:
    """Hitung floor(amount * factor / divisor) secara eksak tanpa galat float."""
    if amount <= 0 or divisor <= 0 or factor <= 0:
        return 0
    exp = max(0, -factor.as_tuple().exponent)
    scale = 10 ** exp
    factor_scaled = int((factor * scale).to_integral_exact())
    return (int(amount) * factor_scaled) // (int(divisor) * scale)


def sanitize_term_deposit_config(raw: Optional[dict]) -> dict:
    """
    Normalisasi konfigurasi deposito berjangka dengan fallback aman ke default.
    Mendukung ledger lama tanpa field `term_deposit_config` maupun kunci JSON string (`"30"`).
    """
    cfg = copy.deepcopy(DEFAULT_TERM_DEPOSIT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    if isinstance(raw.get("enabled"), bool):
        cfg["enabled"] = raw["enabled"]

    raw_tenors = raw.get("tenors")
    if isinstance(raw_tenors, dict):
        parsed_tenors: Dict[int, float] = {}
        for k, v in raw_tenors.items():
            ok_k, _, days = _parse_whole_strict(k, "Tenor")
            ok_v, _, rate = _parse_finite_strict(v, "Bunga tenor")
            if ok_k and ok_v and MIN_TENOR_DAYS <= days <= MAX_TENOR_DAYS:
                if MIN_ANNUAL_RATE_PCT <= rate <= MAX_ANNUAL_RATE_PCT:
                    parsed_tenors[days] = round(rate, 2)
        if parsed_tenors:
            cfg["tenors"] = dict(sorted(parsed_tenors.items()))

    if "min_principal_rp" in raw:
        ok, _, mp = _parse_whole_strict(raw.get("min_principal_rp"), "Pokok minimum")
        if ok and MIN_PRINCIPAL_FLOOR_RP <= mp <= MAX_PRINCIPAL_CONFIG_RP:
            cfg["min_principal_rp"] = mp

    if "max_active_per_account" in raw:
        ok, _, ma = _parse_whole_strict(raw.get("max_active_per_account"), "Maks kontrak aktif")
        if ok and MIN_ACTIVE_PER_ACCOUNT <= ma <= MAX_ACTIVE_PER_ACCOUNT_LIMIT:
            cfg["max_active_per_account"] = ma

    if "early_break_penalty_pct" in raw:
        ok, _, pen = _parse_finite_strict(raw.get("early_break_penalty_pct"), "Penalti cair dini")
        if ok and MIN_PENALTY_PCT <= pen <= MAX_PENALTY_PCT:
            cfg["early_break_penalty_pct"] = round(pen, 2)

    if "treasury_liquidity_buffer_ratio" in raw:
        ok, _, br = _parse_finite_strict(
            raw.get("treasury_liquidity_buffer_ratio"),
            "Rasio buffer likuiditas treasury",
        )
        if ok and MIN_BUFFER_RATIO <= br <= MAX_BUFFER_RATIO:
            cfg["treasury_liquidity_buffer_ratio"] = round(br, 4)

    return cfg


def validate_term_deposit_config(raw: dict) -> Tuple[bool, str, dict]:
    """Validasi ketat fail-closed seluruh konfigurasi deposito berjangka dari Admin."""
    if not isinstance(raw, dict):
        return False, "Format konfigurasi deposito berjangka tidak valid.", {}

    enabled = raw.get("enabled")
    if not isinstance(enabled, bool):
        return False, "Status aktif (`enabled`) deposito berjangka harus bernilai boolean (true/false).", {}

    raw_tenors = raw.get("tenors")
    if not isinstance(raw_tenors, dict) or not raw_tenors:
        return False, "Daftar tenor deposito berjangka wajib berupa map tidak kosong.", {}

    clean_tenors: Dict[int, float] = {}
    for raw_k, raw_v in raw_tenors.items():
        ok_k, err_k, days = _parse_whole_strict(raw_k, "Tenor (hari)")
        if not ok_k:
            return False, err_k, {}
        if not (MIN_TENOR_DAYS <= days <= MAX_TENOR_DAYS):
            return False, f"Tenor harus di antara {MIN_TENOR_DAYS} dan {MAX_TENOR_DAYS} hari.", {}
        if days in clean_tenors:
            return False, f"Duplikasi kunci tenor `{days}` hari tidak diizinkan.", {}

        ok_v, err_v, rate = _parse_finite_strict(raw_v, f"Bunga tahunan tenor {days} hari")
        if not ok_v:
            return False, err_v, {}
        if not (MIN_ANNUAL_RATE_PCT <= rate <= MAX_ANNUAL_RATE_PCT):
            return (
                False,
                f"Bunga tahunan tenor {days} hari harus di antara {MIN_ANNUAL_RATE_PCT:g}% dan {MAX_ANNUAL_RATE_PCT:g}%.",
                {},
            )
        clean_tenors[days] = round(rate, 2)

    ok, err, min_principal = _parse_whole_strict(raw.get("min_principal_rp"), "Nominal pokok minimum")
    if not ok:
        return False, err, {}
    if not (MIN_PRINCIPAL_FLOOR_RP <= min_principal <= MAX_PRINCIPAL_CONFIG_RP):
        return (
            False,
            f"Nominal pokok minimum harus di antara Rp {MIN_PRINCIPAL_FLOOR_RP:,}".replace(",", ".")
            + f" dan Rp {MAX_PRINCIPAL_CONFIG_RP:,}".replace(",", ".")
            + ".",
            {},
        )

    ok, err, max_active = _parse_whole_strict(raw.get("max_active_per_account"), "Maksimal kontrak aktif per akun")
    if not ok:
        return False, err, {}
    if not (MIN_ACTIVE_PER_ACCOUNT <= max_active <= MAX_ACTIVE_PER_ACCOUNT_LIMIT):
        return (
            False,
            f"Maksimal kontrak aktif per akun harus di antara {MIN_ACTIVE_PER_ACCOUNT} dan {MAX_ACTIVE_PER_ACCOUNT_LIMIT}.",
            {},
        )

    ok, err, penalty_pct = _parse_finite_strict(raw.get("early_break_penalty_pct"), "Penalti pencairan dini (%)")
    if not ok:
        return False, err, {}
    if not (MIN_PENALTY_PCT <= penalty_pct <= MAX_PENALTY_PCT):
        return (
            False,
            f"Penalti pencairan dini harus di antara {MIN_PENALTY_PCT:g}% dan {MAX_PENALTY_PCT:g}%.",
            {},
        )

    buffer_ratio = DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO
    if "treasury_liquidity_buffer_ratio" in raw:
        ok, err, br = _parse_finite_strict(
            raw.get("treasury_liquidity_buffer_ratio"),
            "Rasio buffer likuiditas treasury",
        )
        if not ok:
            return False, err, {}
        if not (MIN_BUFFER_RATIO <= br <= MAX_BUFFER_RATIO):
            return (
                False,
                f"Rasio buffer likuiditas treasury harus di antara {MIN_BUFFER_RATIO:g} dan {MAX_BUFFER_RATIO:g}.",
                {},
            )
        buffer_ratio = round(br, 4)

    return True, "", {
        "enabled": enabled,
        "tenors": dict(sorted(clean_tenors.items())),
        "min_principal_rp": min_principal,
        "max_active_per_account": max_active,
        "early_break_penalty_pct": round(penalty_pct, 2),
        "treasury_liquidity_buffer_ratio": buffer_ratio,
    }


def calculate_expected_interest_rp(principal_rp: int, annual_rate_pct: float, tenor_days: int) -> int:
    """Hitung bunga eksak: floor(principal_rp * annual_rate_pct / 100 * tenor_days / 365)."""
    p = int(principal_rp)
    t = int(tenor_days)
    if p <= 0 or t <= 0:
        return 0
    rate_d = Decimal(str(parse_finite_number(annual_rate_pct)))
    if rate_d <= 0:
        return 0
    return max(0, _floor_mul_div_decimal(p, rate_d * Decimal(t), 36_500))


def calculate_early_break_penalty_rp(principal_rp: int, early_break_penalty_pct: float) -> int:
    """Hitung penalti pencairan dini: floor(principal_rp * penalty_pct / 100), dibatasi [0, principal_rp]."""
    p = int(principal_rp)
    if p <= 0:
        return 0
    pen_d = Decimal(str(parse_finite_number(early_break_penalty_pct)))
    if pen_d <= 0:
        return 0
    penalty = _floor_mul_div_decimal(p, pen_d, 100)
    return max(0, min(p, penalty))


def normalize_datetime(now: Optional[datetime] = None) -> datetime:
    """Normalisasi parameter waktu opsional ke naive datetime presisi detik."""
    if now is None:
        return datetime.now().replace(microsecond=0)
    if isinstance(now, datetime):
        if now.tzinfo is not None:
            return now.replace(tzinfo=None, microsecond=0)
        return now.replace(microsecond=0)
    if isinstance(now, str):
        parsed = datetime.fromisoformat(now.strip())
        if parsed.tzinfo is not None:
            return parsed.replace(tzinfo=None, microsecond=0)
        return parsed.replace(microsecond=0)
    raise ValueError("Parameter waktu (`now`) tidak valid.")


def parse_contract_datetime(raw: Optional[str]) -> Optional[datetime]:
    """Parse string ISO timestamp kontrak deposito secara aman."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
        return dt.replace(tzinfo=None, microsecond=0) if dt.tzinfo is not None else dt.replace(microsecond=0)
    except ValueError:
        return None


def ensure_term_deposit_schema(account: dict) -> bool:
    """Pastikan koleksi `term_deposits` tersedia pada akun dan terpisah dari `mutations`."""
    if not isinstance(account.get("term_deposits"), dict):
        account["term_deposits"] = {}
        return True
    return False


def compute_effective_status(contract: dict, now_dt: datetime) -> str:
    """Hitung status efektif baca-saja (`active` ditampilkan `matured` bila sudah jatuh tempo)."""
    status = str(contract.get("status", "")).strip().lower()
    if status == STATUS_ACTIVE:
        maturity_dt = parse_contract_datetime(contract.get("maturity_at"))
        if maturity_dt is not None and now_dt >= maturity_dt:
            return STATUS_MATURED
    return status


def validate_transition(
    current_status: str,
    target_status: str,
    now_dt: datetime,
    maturity_dt: datetime,
) -> Tuple[bool, str]:
    """
    Validasi state machine kontrak deposito berjangka secara fail-closed.
    Transisi valid:
    - active  -> matured       (now >= maturity_at)
    - active  -> settled       (now >= maturity_at)
    - active  -> broken_early  (now < maturity_at)
    - matured -> settled       (now >= maturity_at)
    Status akhir (`settled`, `broken_early`) tidak boleh bertransisi ke mana pun.
    """
    cur = str(current_status or "").strip().lower()
    tgt = str(target_status or "").strip().lower()

    if cur in TERMINAL_STATUSES:
        return False, f"Kontrak deposito sudah berstatus akhir `{cur}` dan tidak dapat diubah lagi."
    if cur not in OPEN_STATUSES:
        return False, f"Status kontrak deposito `{cur}` tidak valid."
    if tgt not in ALL_STATUSES:
        return False, f"Status tujuan `{tgt}` tidak valid."

    if cur == STATUS_ACTIVE and tgt in (STATUS_MATURED, STATUS_SETTLED):
        if now_dt < maturity_dt:
            return False, "Kontrak deposito belum mencapai tanggal jatuh tempo."
        return True, ""

    if cur == STATUS_ACTIVE and tgt == STATUS_BROKEN_EARLY:
        if now_dt >= maturity_dt:
            return False, "Kontrak deposito sudah jatuh tempo; gunakan pencairan jatuh tempo."
        return True, ""

    if cur == STATUS_MATURED and tgt == STATUS_SETTLED:
        if now_dt < maturity_dt:
            return False, "Kontrak deposito belum mencapai tanggal jatuh tempo."
        return True, ""

    return False, f"Transisi status `{cur}` -> `{tgt}` tidak diizinkan."


def compute_global_term_deposit_exposure(accounts: dict) -> Tuple[int, int]:
    """
    Hitung total pokok terkunci dan total kewajiban bunga dari seluruh kontrak belum cair
    (`active` + `matured`) lintas semua akun.
    """
    locked_principal_rp = 0
    active_interest_liability_rp = 0
    if not isinstance(accounts, dict):
        return 0, 0
    for acc in accounts.values():
        if not isinstance(acc, dict):
            continue
        deposits = acc.get("term_deposits")
        if not isinstance(deposits, dict):
            continue
        for c in deposits.values():
            if not isinstance(c, dict):
                continue
            if str(c.get("status", "")).strip().lower() in OPEN_STATUSES:
                locked_principal_rp += max(0, int(c.get("principal_rp", 0) or 0))
                active_interest_liability_rp += max(0, int(c.get("expected_interest_rp", 0) or 0))
    return locked_principal_rp, active_interest_liability_rp


def check_treasury_interest_guardrail(
    treasury_balance_rp: int,
    locked_principal_rp: int,
    active_interest_liability_rp: int,
    new_interest_rp: int,
    buffer_ratio: float = DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO,
) -> Tuple[bool, int, int]:
    """
    Guardrail likuiditas treasury fail-closed untuk pembukaan deposito baru.
    - Kas bebas untuk jaminan bunga = max(0, treasury_balance_rp - locked_principal_rp)
      karena pokok deposito nasabah yang ditampung di treasury merupakan liabilitas.
    - Anggaran bunga = floor(available_for_interest * buffer_ratio).
    - Lolos hanya bila active_interest_liability_rp + new_interest_rp <= interest_budget_rp.
    """
    available_for_interest = max(0, int(treasury_balance_rp) - max(0, int(locked_principal_rp)))
    ratio_d = Decimal(str(parse_finite_number(buffer_ratio)))
    interest_budget_rp = _floor_mul_div_decimal(available_for_interest, ratio_d, 1)
    projected_interest_rp = max(0, int(active_interest_liability_rp)) + max(0, int(new_interest_rp))
    return projected_interest_rp <= interest_budget_rp, interest_budget_rp, projected_interest_rp


def build_term_deposit_contract(
    deposit_id: str,
    username: str,
    principal_rp: int,
    tenor_days: int,
    annual_rate_pct: float,
    early_break_penalty_pct: float,
    opened_dt: datetime,
) -> dict:
    """Bangun kontrak deposito berjangka baru dengan rate & penalty terkunci saat pembukaan."""
    p = int(principal_rp)
    t = int(tenor_days)
    rate = round(float(annual_rate_pct), 2)
    penalty_pct = round(float(early_break_penalty_pct), 2)
    opened = normalize_datetime(opened_dt)
    maturity = opened + timedelta(days=t)
    expected_interest = calculate_expected_interest_rp(p, rate, t)

    return {
        "deposit_id": str(deposit_id),
        "username": str(username),
        "principal_rp": p,
        "tenor_days": t,
        "annual_rate_pct": rate,
        "expected_interest_rp": expected_interest,
        "early_break_penalty_pct": penalty_pct,
        "opened_at": opened.isoformat(timespec="seconds"),
        "maturity_at": maturity.isoformat(timespec="seconds"),
        "status": STATUS_ACTIVE,
        "settled_at": None,
        "payout_principal_rp": 0,
        "payout_interest_rp": 0,
        "penalty_rp": 0,
    }
