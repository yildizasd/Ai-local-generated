"""Penyimpanan riwayat snapshot harian ringan ekonomi /work <-> /bank.

Modul ini menggunakan file JSON terpisah (`work_economy_history.json`) dan lock
terpisah (`work_economy_history.json.lock`) tanpa menyentuh urutan lock DAG
portal maupun file `work_economy_overrides.json`, `work_profiles.json`, dan
`bank_ledger.json`.

Definisi rumus (`FORMULA_VERSION = 1`):
- `liability_rp = coin_supply * idr_per_coin`
- `coverage_ratio_pct = round(100 * treasury_rp / liability_rp, 2)` bila
  `liability_rp > 0`, atau `None` bila `liability_rp == 0` (bukan `0`).
- `risk_level`:
  - `Rendah`  : `liability_rp == 0` atau `coverage_ratio_pct >= 100%`
  - `Moderat` : `75% <= coverage_ratio_pct < 100%`
  - `Tinggi`  : `50% <= coverage_ratio_pct < 75%`
  - `Kritis`  : `coverage_ratio_pct < 50%`
"""

from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import re
from typing import Dict, List, Optional

import config
from file_lock import get_process_file_lock, write_json_atomic


_LOGGER = logging.getLogger(__name__)

HISTORY_FILENAME = "work_economy_history.json"
HISTORY_LOCK_FILENAME = "work_economy_history.json.lock"
HISTORY_SCHEMA_VERSION = 1
FORMULA_VERSION = 1
MAX_HISTORY_DAYS = 365
ALLOWED_RISK_LEVELS = ("Rendah", "Moderat", "Tinggi", "Kritis")

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _resolve_folder(data_folder=None) -> Path:
    return Path(data_folder if data_folder is not None else config.DATA_FOLDER)


def history_path(data_folder=None) -> Path:
    """Kembalikan path file `work_economy_history.json` pada folder data aktif."""
    return _resolve_folder(data_folder) / HISTORY_FILENAME


def history_lock_path(data_folder=None) -> Path:
    """Kembalikan path lock terpisah `work_economy_history.json.lock`."""
    return _resolve_folder(data_folder) / HISTORY_LOCK_FILENAME


def _validate_date_str(value) -> str:
    if type(value) is not str or _DATE_RE.fullmatch(value) is None:
        raise ValueError("Invalid snapshot date")
    datetime.strptime(value, "%Y-%m-%d")
    return value


def _validate_iso_timestamp(value) -> str:
    if type(value) is not str or not 10 <= len(value) <= 40:
        raise ValueError("Invalid snapshot timestamp")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    datetime.fromisoformat(normalized)
    return value


def _reject_json_constant(_value):
    raise ValueError("Invalid JSON constant")


def _normalize_record(raw) -> dict:
    """Validasi dan proyeksikan tepat 10 field allowlist untuk satu record harian."""
    if not isinstance(raw, dict):
        raise ValueError("Invalid history record")

    date_str = _validate_date_str(raw.get("date"))
    updated_at = _validate_iso_timestamp(raw.get("updated_at"))

    formula_version = raw.get("formula_version")
    if type(formula_version) is not int or formula_version < 1:
        raise ValueError("Invalid formula_version")

    policy_version = raw.get("policy_version")
    if type(policy_version) is not int or policy_version < 0:
        raise ValueError("Invalid policy_version")

    idr_per_coin = raw.get("idr_per_coin")
    if type(idr_per_coin) is not int or idr_per_coin <= 0:
        raise ValueError("Invalid idr_per_coin")

    treasury_rp = raw.get("treasury_rp")
    if type(treasury_rp) is not int:
        raise ValueError("Invalid treasury_rp")

    coin_supply = raw.get("coin_supply")
    if type(coin_supply) is not int or coin_supply < 0:
        raise ValueError("Invalid coin_supply")

    liability_rp = raw.get("liability_rp")
    if type(liability_rp) is not int or liability_rp < 0:
        raise ValueError("Invalid liability_rp")

    raw_coverage = raw.get("coverage_ratio_pct")
    if liability_rp == 0:
        if raw_coverage is not None:
            raise ValueError("coverage_ratio_pct must be None when liability_rp == 0")
        coverage_ratio_pct = None
    else:
        if type(raw_coverage) not in (int, float) or not math.isfinite(raw_coverage):
            raise ValueError("Invalid coverage_ratio_pct")
        coverage_ratio_pct = round(float(raw_coverage), 2)

    risk_level = raw.get("risk_level")
    if type(risk_level) is not str or risk_level not in ALLOWED_RISK_LEVELS:
        raise ValueError("Invalid risk_level")

    return {
        "date": date_str,
        "updated_at": updated_at,
        "formula_version": formula_version,
        "policy_version": policy_version,
        "idr_per_coin": idr_per_coin,
        "treasury_rp": treasury_rp,
        "coin_supply": coin_supply,
        "liability_rp": liability_rp,
        "coverage_ratio_pct": coverage_ratio_pct,
        "risk_level": risk_level,
    }


def _load_history_records_unlocked(path: Path) -> List[dict]:
    """Baca dan validasi daftar record dari disk tanpa mengambil lock."""
    with path.open("r", encoding="utf-8") as stream:
        data = json.load(stream, parse_constant=_reject_json_constant)
    if not isinstance(data, dict):
        raise ValueError("Invalid history root")
    if type(data.get("version")) is not int or data["version"] != HISTORY_SCHEMA_VERSION:
        raise ValueError("Unsupported history schema version")
    raw_records = data.get("records")
    if not isinstance(raw_records, list):
        raise ValueError("Invalid history records container")

    seen_dates = set()
    normalized: List[dict] = []
    for entry in raw_records:
        record = _normalize_record(entry)
        if record["date"] in seen_dates:
            raise ValueError("Duplicate snapshot date")
        seen_dates.add(record["date"])
        normalized.append(record)
    normalized.sort(key=lambda item: item["date"])
    return normalized


def collect_work_economy_history(data_folder=None) -> Optional[List[dict]]:
    """Baca riwayat tren harian secara murni baca-saja tanpa lock dan tanpa menulis file.

    Mengembalikan:
    - `[]` bila file belum ada.
    - `list[dict]` terurut kronologis menaik berdasarkan `date` bila valid.
    - `None` bila file rusak, skema tidak cocok, atau terjadi error I/O selain file hilang.
    """
    path = history_path(data_folder)
    try:
        return _load_history_records_unlocked(path)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        _LOGGER.debug("Riwayat tren ekonomi /work tidak tersedia (%s)", type(exc).__name__)
        return None


def upsert_work_economy_snapshot(
    status_snapshot: dict,
    *,
    data_folder=None,
    local_date: Optional[str] = None,
    now_utc: Optional[datetime] = None,
) -> dict:
    """Lakukan upsert snapshot harian ke `work_economy_history.json` secara atomik.

    Menggunakan lock terpisah (`work_economy_history.json.lock`) dan memangkas
    riwayat agar maksimal menyimpan `MAX_HISTORY_DAYS` (365) hari terakhir.
    """
    if not isinstance(status_snapshot, dict):
        raise ValueError("Invalid status snapshot")
    policy = status_snapshot.get("policy")
    if not isinstance(policy, dict):
        raise ValueError("Invalid snapshot policy")

    if local_date is None:
        date_str = datetime.now().astimezone().strftime("%Y-%m-%d")
    else:
        date_str = _validate_date_str(local_date)

    timestamp_src = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if not isinstance(timestamp_src, datetime):
        raise ValueError("Invalid now_utc")
    if timestamp_src.tzinfo is None:
        timestamp_src = timestamp_src.replace(tzinfo=timezone.utc)
    updated_at = timestamp_src.astimezone(timezone.utc).isoformat(timespec="seconds")

    liability_rp = status_snapshot.get("estimated_liability_rp")
    raw_coverage = status_snapshot.get("coverage_ratio_pct")
    if type(liability_rp) is int and liability_rp == 0:
        coverage_ratio_pct = None
    elif type(raw_coverage) in (int, float) and math.isfinite(raw_coverage):
        coverage_ratio_pct = round(float(raw_coverage), 2)
    else:
        raise ValueError("Invalid coverage_ratio_pct")

    record = _normalize_record({
        "date": date_str,
        "updated_at": updated_at,
        "formula_version": FORMULA_VERSION,
        "policy_version": status_snapshot.get("policy_version"),
        "idr_per_coin": policy.get("idr_per_coin"),
        "treasury_rp": status_snapshot.get("treasury_balance_rp"),
        "coin_supply": status_snapshot.get("total_coin_supply"),
        "liability_rp": liability_rp,
        "coverage_ratio_pct": coverage_ratio_pct,
        "risk_level": status_snapshot.get("risk_level"),
    })

    path = history_path(data_folder)
    lock_file = history_lock_path(data_folder)
    with get_process_file_lock(str(lock_file)):
        records_by_date: Dict[str, dict] = {}
        try:
            existing = _load_history_records_unlocked(path)
        except FileNotFoundError:
            existing = []
        for item in existing:
            records_by_date[item["date"]] = item
        records_by_date[date_str] = record
        ordered = [records_by_date[key] for key in sorted(records_by_date)]
        if len(ordered) > MAX_HISTORY_DAYS:
            ordered = ordered[-MAX_HISTORY_DAYS:]
        write_json_atomic(str(path), {"version": HISTORY_SCHEMA_VERSION, "records": ordered})
    return record
