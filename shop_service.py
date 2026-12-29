"""Authorized Celeste Coin conversions between the Work and Bank ledgers."""
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
from itertools import islice
import logging
from threading import Lock
from time import monotonic
from uuid import uuid4

import bank_service as bank
import work_service as work
from numeric_input import parse_whole_number
from shop_journal import commit_shop_transaction


SHOP_ERROR = "Permintaan Shop tidak dapat diproses."
SHOP_RATE_ERROR = "Terlalu banyak permintaan Shop. Coba lagi sebentar."
SHOP_POLICY_ERROR = "Kebijakan Shop telah berubah. Buat pratinjau baru sebelum konfirmasi."
SHOP_CASHOUT_CAP_ERROR = "Plafon cashout harian Celeste Coin terlampaui."
MAX_SHOP_TOPUP_COIN = 100_000
MAX_ESTIMATE_CASHOUT_COIN = 100_000_000
SHOP_TOPUP_CAP_ERROR = "Batas Top-up adalah 100.000 Celeste Coin per transaksi."
SHOP_TREASURY_ERROR = "Kas Bank belum mencukupi untuk mencairkan jumlah ini. Silakan coba lagi nanti."
SHOP_WINDOW_SECONDS = 60
SHOP_REQUEST_LIMIT = 30
SHOP_CONFIRM_LIMIT = 6
SHOP_QUOTE_SECONDS = 300
SHOP_HISTORY_LIMIT = 10

SHOP_TITLES = {"topup": "Top-up", "cashout": "Cashout"}
_logger = logging.getLogger(__name__)
_guard = Lock()
_windows = OrderedDict()
_last_log = {}


@dataclass(frozen=True)
class ShopQuote:
    key: str
    token: str = field(repr=False)
    expires: float
    terms: dict
    policy_version: int = 0


class ShopRejected(ValueError):
    pass


def _allow(scope, actor, limit):
    key = (scope, actor)
    with _guard:
        now = monotonic()
        while _windows and next(iter(_windows.values()))[0] <= now:
            _windows.popitem(last=False)
        if key not in _windows and len(_windows) >= 4096:
            return False
        deadline, count = _windows.get(key, (now + SHOP_WINDOW_SECONDS, 0))
        if count >= limit:
            return False
        _windows[key] = (deadline, count + 1)
        return True


def _log_rejection(reason, *, exception=False):
    now = monotonic()
    with _guard:
        if now < _last_log.get(reason, -SHOP_WINDOW_SECONDS) + SHOP_WINDOW_SECONDS:
            return
        _last_log[reason] = now
    if exception:
        _logger.exception("Operasi Shop gagal.")
    else:
        _logger.warning("Permintaan Shop ditolak (%s).", reason)


def _shop_operation(operation):
    @wraps(operation)
    def run(token, *args, client=None):
        try:
            actor = client if isinstance(client, str) and len(client) <= 128 else "local"
            if not _allow("client", actor, SHOP_REQUEST_LIMIT):
                raise ShopRejected("rate_limit")
            if not bank.is_bank_gateway_available():
                raise ShopRejected("bank_unavailable")
            return operation(token, *args)
        except ShopRejected as exc:
            reason = str(exc)
            _log_rejection(reason)
            message = {
                "rate_limit": SHOP_RATE_ERROR,
                "policy_changed": SHOP_POLICY_ERROR,
                "daily_cashout_cap": SHOP_CASHOUT_CAP_ERROR,
                "topup_cap": SHOP_TOPUP_CAP_ERROR,
                "treasury_balance": SHOP_TREASURY_ERROR,
            }.get(reason, SHOP_ERROR)
            return False, message, None
        except work.WorkServiceError:
            _log_rejection("work_state")
        except Exception:
            _log_rejection("internal", exception=True)
        return False, SHOP_ERROR, None
    return run


def _worker_context(token):
    if not isinstance(token, str) or not token or len(token) > 128:
        raise ShopRejected("session")
    config = work.get_active_work_economy_config()
    profiles = work._ensure_economy_v2_unlocked(config)
    role, info, _ = work._resolve_session_unlocked(token, profiles)
    if role != "worker" or not info:
        raise ShopRejected("session")
    username = info["bank_username"]
    profile = profiles["profiles"][username]
    ledger = bank._load_ledger_unlocked(strict=True)
    account = ledger["accounts"][username]
    balances = (account["balance_rp"], profile["celeste_coin"])
    if any(type(balance) is not int or balance < 0 for balance in balances):
        raise RuntimeError("Invalid Shop balances")
    treasury = ledger.get("treasury")
    if (
        not isinstance(treasury, dict)
        or type(treasury.get("balance_rp")) is not int
        or not isinstance(treasury.get("mutations"), list)
        or not isinstance(treasury.get("totals_by_type"), dict)
    ):
        raise RuntimeError("Invalid Bank treasury")
    return config, profiles, profile, ledger, account


def _parse_amount(raw_amount, *, topup=False):
    try:
        if isinstance(raw_amount, str) and len(raw_amount) > 64:
            raise ValueError
        if topup and type(raw_amount) is not int:
            if not isinstance(raw_amount, str) or not raw_amount.strip().isascii() or not raw_amount.strip().isdecimal():
                raise ValueError
        amount = parse_whole_number(raw_amount)
    except ValueError:
        raise ShopRejected("amount") from None
    if amount <= 0:
        raise ShopRejected("amount")
    return amount


def _quote_terms(kind, amount, config):
    rate = config["idr_per_coin"]
    if kind == "topup":
        coin, remainder = divmod(amount, rate)
        if remainder:
            raise ShopRejected("rate_multiple")
        if not 1 <= coin <= MAX_SHOP_TOPUP_COIN:
            raise ShopRejected("topup_cap")
        gross, fee_pct = amount, config["topup_spread_pct"]
        fee = (gross * fee_pct + 99) // 100
        net = gross + fee
    elif kind == "cashout":
        if amount < config["min_cashout_coin"]:
            raise ShopRejected("minimum_cashout")
        coin, gross, fee_pct = amount, amount * rate, config["cashout_fee_pct"]
        fee = gross * fee_pct // 100
        net = gross - fee
    else:
        raise ShopRejected("direction")
    return {
        "kind": kind, "amount": amount, "coin": coin, "idr_per_coin": rate,
        "gross_rp": gross, "fee_pct": fee_pct, "fee_rp": fee, "net_rp": net,
    }


def _validate_estimate_config(config):
    """Validasi kebijakan ekonomi Shop untuk kalkulasi murni tanpa I/O."""
    if not isinstance(config, dict):
        raise ValueError("Invalid config")
    idr_per_coin = config.get("idr_per_coin")
    topup_spread_pct = config.get("topup_spread_pct")
    cashout_fee_pct = config.get("cashout_fee_pct")
    min_cashout_coin = config.get("min_cashout_coin")
    policy_version = config.get("policy_version", 0)
    daily_cashout_cap_coin = config.get("daily_cashout_cap_coin", 0)
    updated_at = config.get("updated_at")

    if type(idr_per_coin) is not int or idr_per_coin <= 0:
        raise ValueError("Invalid idr_per_coin")
    if type(topup_spread_pct) is not int or not 0 <= topup_spread_pct <= 100:
        raise ValueError("Invalid topup_spread_pct")
    if type(cashout_fee_pct) is not int or not 0 <= cashout_fee_pct <= 100:
        raise ValueError("Invalid cashout_fee_pct")
    if type(min_cashout_coin) is not int or min_cashout_coin < 1:
        raise ValueError("Invalid min_cashout_coin")
    if type(policy_version) is not int or policy_version < 0:
        raise ValueError("Invalid policy_version")
    if type(daily_cashout_cap_coin) is not int or daily_cashout_cap_coin < 0:
        raise ValueError("Invalid daily_cashout_cap_coin")
    if updated_at is not None and not isinstance(updated_at, str):
        raise ValueError("Invalid updated_at")

    return {
        "idr_per_coin": idr_per_coin,
        "topup_spread_pct": topup_spread_pct,
        "cashout_fee_pct": cashout_fee_pct,
        "min_cashout_coin": min_cashout_coin,
        "policy_version": policy_version,
        "daily_cashout_cap_coin": daily_cashout_cap_coin,
        "updated_at": updated_at,
    }


def _fmt_rp_plain(amount: int) -> str:
    return f"Rp {amount:,}".replace(",", ".")


def _fmt_int_plain(amount: int) -> str:
    return f"{amount:,}".replace(",", ".")


def quote_shop_policy_estimate(kind, raw_amount, config):
    """Hitung estimasi konversi Rupiah <-> Celeste Coin secara murni (O(1), tanpa lock/I/O).

    Mengembalikan tuple `(ok, message, estimate_dict_or_none)`.
    """
    if not isinstance(kind, str) or kind not in ("topup", "cashout"):
        return False, "Arah konversi tidak valid. Pilih Top-Up atau Cashout.", None
    try:
        cfg = _validate_estimate_config(config)
    except ValueError:
        return False, "Konfigurasi kebijakan ekonomi Shop tidak valid.", None
    try:
        amount = _parse_amount(raw_amount, topup=True)
    except ShopRejected:
        return False, "Nominal harus berupa bilangan bulat positif yang valid.", None

    rate = cfg["idr_per_coin"]
    policy_version = cfg["policy_version"]
    daily_cap = cfg["daily_cashout_cap_coin"]
    min_coin = cfg["min_cashout_coin"]

    if kind == "topup":
        coin_floor, remainder = divmod(amount, rate)
        if coin_floor < 1:
            return (
                False,
                f"Nominal Top-Up minimal {_fmt_rp_plain(rate)} (1× kurs aktif) untuk memperoleh minimal 1 Celeste Coin.",
                None,
            )
        if coin_floor > MAX_SHOP_TOPUP_COIN:
            return False, SHOP_TOPUP_CAP_ERROR, None
        adjusted_amount = coin_floor * rate
        terms = _quote_terms("topup", adjusted_amount, cfg)
        rate_adjusted = remainder > 0
        nearest_upper_rp = adjusted_amount + rate if rate_adjusted else adjusted_amount
        effective_rate = terms["net_rp"] / terms["coin"]
        rule_notes = []
        if rate_adjusted:
            rule_notes.append(
                f"Transaksi nyata Top-Up di Shop wajib kelipatan tepat kurs aktif ({_fmt_rp_plain(rate)} / Coin). "
                f"Input {_fmt_rp_plain(amount)} disesuaikan ke kelipatan bawah {_fmt_rp_plain(adjusted_amount)} "
                f"(sisa {_fmt_rp_plain(remainder)}; kelipatan atas {_fmt_rp_plain(nearest_upper_rp)})."
            )
        else:
            rule_notes.append(
                f"Nominal sesuai kelipatan kurs aktif ({_fmt_rp_plain(rate)} / Coin)."
            )
        rule_notes.append(
            f"Spread/biaya Top-Up ({terms['fee_pct']}%) dibulatkan ke atas (ceil) ke Rupiah bulat terdekat. "
            f"Batas maksimal {_fmt_int_plain(MAX_SHOP_TOPUP_COIN)} Coin per transaksi."
        )
        rule_notes.append(f"Versi kebijakan aktif: v{policy_version}.")
        return True, "", {
            "kind": "topup",
            "input_amount": amount,
            "adjusted_amount": adjusted_amount,
            "rate_adjusted": rate_adjusted,
            "remainder_rp": remainder,
            "nearest_upper_rp": nearest_upper_rp,
            "coin": terms["coin"],
            "idr_per_coin": rate,
            "gross_rp": terms["gross_rp"],
            "fee_pct": terms["fee_pct"],
            "fee_rp": terms["fee_rp"],
            "net_rp": terms["net_rp"],
            "effective_rate_rp_per_coin": effective_rate,
            "rounding_mode": "ceil",
            "min_cashout_coin": min_coin,
            "max_topup_coin": MAX_SHOP_TOPUP_COIN,
            "daily_cashout_cap_coin": daily_cap,
            "meets_min_cashout": True,
            "shortfall_coin": 0,
            "eligible_in_shop": not rate_adjusted,
            "policy_version": policy_version,
            "updated_at": cfg["updated_at"],
            "rule_notes": rule_notes,
        }

    # kind == "cashout"
    if amount > MAX_ESTIMATE_CASHOUT_COIN:
        return False, "Nominal estimasi Cashout melebihi batas simulasi.", None
    meets_min = amount >= min_coin
    if meets_min:
        terms = _quote_terms("cashout", amount, cfg)
    else:
        fee_pct = cfg["cashout_fee_pct"]
        gross = amount * rate
        fee = gross * fee_pct // 100
        net = gross - fee
        terms = {
            "kind": "cashout", "amount": amount, "coin": amount, "idr_per_coin": rate,
            "gross_rp": gross, "fee_pct": fee_pct, "fee_rp": fee, "net_rp": net,
        }
    shortfall_coin = max(0, min_coin - amount)
    effective_rate = terms["net_rp"] / terms["coin"]
    rule_notes = []
    if meets_min:
        rule_notes.append(
            f"Nominal memenuhi batas minimum Cashout ({_fmt_int_plain(min_coin)} Coin)."
        )
    else:
        rule_notes.append(
            f"Batas minimum Cashout di Shop adalah {_fmt_int_plain(min_coin)} Coin "
            f"(kurang {_fmt_int_plain(shortfall_coin)} Coin lagi). Angka di bawah bersifat indikatif."
        )
    rule_notes.append(
        f"Biaya Cashout ({terms['fee_pct']}%) dibulatkan ke bawah (floor) ke Rupiah bulat terdekat."
    )
    if daily_cap > 0:
        rule_notes.append(
            f"Plafon Cashout harian aktif: {_fmt_int_plain(daily_cap)} Coin per rekening."
        )
    rule_notes.append(f"Versi kebijakan aktif: v{policy_version}.")
    return True, "", {
        "kind": "cashout",
        "input_amount": amount,
        "adjusted_amount": amount,
        "rate_adjusted": False,
        "remainder_rp": 0,
        "nearest_upper_rp": amount,
        "coin": terms["coin"],
        "idr_per_coin": rate,
        "gross_rp": terms["gross_rp"],
        "fee_pct": terms["fee_pct"],
        "fee_rp": terms["fee_rp"],
        "net_rp": terms["net_rp"],
        "effective_rate_rp_per_coin": effective_rate,
        "rounding_mode": "floor",
        "min_cashout_coin": min_coin,
        "max_topup_coin": MAX_SHOP_TOPUP_COIN,
        "daily_cashout_cap_coin": daily_cap,
        "meets_min_cashout": meets_min,
        "shortfall_coin": shortfall_coin,
        "eligible_in_shop": meets_min,
        "policy_version": policy_version,
        "updated_at": cfg["updated_at"],
        "rule_notes": rule_notes,
    }


def _check_balance(terms, profile, account):
    if terms["kind"] == "topup":
        sufficient = account["balance_rp"] >= terms["net_rp"]
    else:
        sufficient = profile["celeste_coin"] >= terms["coin"]
    if not sufficient:
        raise ShopRejected("balance")


def _check_treasury_liquidity(terms, ledger):
    if terms["kind"] == "cashout" and ledger["treasury"]["balance_rp"] < terms["net_rp"]:
        raise ShopRejected("treasury_balance")


def _cashout_total(account, today, coin, cap):
    counter = account.get("shop_daily_cashout", {})
    if counter.get("date") == today:
        used = counter["coin"]
        if type(used) is not int or used < 0:
            raise RuntimeError("Invalid Shop cashout counter")
    else:
        used = 0
    total = used + coin
    if cap > 0 and total > cap:
        raise ShopRejected("daily_cashout_cap")
    return total


def _snapshot(config, profile, account):
    receipts = account.get("shop_receipts", {})
    return {
        "celeste_coin": profile["celeste_coin"], "balance_rp": account["balance_rp"],
        **{key: config[key] for key in ("idr_per_coin", "cashout_fee_pct", "min_cashout_coin", "topup_spread_pct")},
        "history": [dict(row) for row in islice(reversed(receipts.values()), SHOP_HISTORY_LIMIT)],
    }


@_shop_operation
def get_shop_snapshot(token):
    with work._profile_state_lock():
        config, _, profile, _, account = _worker_context(token)
        return True, "", _snapshot(config, profile, account)


@_shop_operation
def preview_shop(token, kind, amount):
    with work._profile_state_lock():
        config, _, profile, ledger, account = _worker_context(token)
        terms = _quote_terms(kind, _parse_amount(amount, topup=kind == "topup"), config)
        _check_balance(terms, profile, account)
        if kind == "cashout":
            _cashout_total(account, datetime.now().date().isoformat(), terms["coin"], config["daily_cashout_cap_coin"])
        _check_treasury_liquidity(terms, ledger)
        return True, "", ShopQuote(uuid4().hex, token, monotonic() + SHOP_QUOTE_SECONDS, terms, config["policy_version"])


@_shop_operation
def confirm_shop(token, quote, amount):
    with work._profile_state_lock():
        config, profiles, profile, ledger, account = _worker_context(token)
        if not isinstance(quote, ShopQuote) or quote.token != token:
            raise ShopRejected("confirmation")
        if quote.policy_version != config["policy_version"]:
            raise ShopRejected("policy_changed")
        confirmed_amount = _parse_amount(amount, topup=quote.terms["kind"] == "topup")
        if confirmed_amount != quote.terms["amount"]:
            raise ShopRejected("confirmation")
        receipts = account.setdefault("shop_receipts", {})
        previous = receipts.get(quote.key)
        if previous is not None:
            if any(previous[key] != value for key, value in quote.terms.items()):
                raise ShopRejected("confirmation")
            return True, "Transaksi Shop sudah tercatat.", _snapshot(config, profile, account)

        if not _allow("worker", account["username"], SHOP_CONFIRM_LIMIT):
            raise ShopRejected("rate_limit")
        terms = _quote_terms(quote.terms["kind"], confirmed_amount, config)
        if monotonic() >= quote.expires or terms != quote.terms:
            raise ShopRejected("confirmation")
        _check_balance(terms, profile, account)
        _check_treasury_liquidity(terms, ledger)

        topup = terms["kind"] == "topup"
        kind = "SHOP_TOPUP" if topup else "SHOP_CASHOUT"
        title = SHOP_TITLES[terms["kind"]]
        coin_delta = terms["coin"] if topup else -terms["coin"]
        bank_delta = -terms["net_rp"] if topup else terms["net_rp"]
        treasury_delta = -bank_delta
        now = datetime.now()
        if not topup:
            today = now.date().isoformat()
            total = _cashout_total(account, today, terms["coin"], config["daily_cashout_cap_coin"])
            account["shop_daily_cashout"] = {"date": today, "coin": total}
        receipt = {
            **terms, "transaction_id": f"SHOP-{quote.key}",
            "time": now.isoformat(timespec="seconds"),
            "bank_delta_rp": bank_delta, "treasury_delta_rp": treasury_delta, "coin_delta": coin_delta,
        }

        account["balance_rp"] += bank_delta
        # Shop uses direct wallet mutations. Purchase settlement grants tier cashback.
        bank._append_mutation(account, kind, f"{title} Celeste Coin", bank_delta).update(receipt)
        treasury_meta = {
            "transaction_id": receipt["transaction_id"],
            "username": account["username"],
            "coin": terms["coin"],
            "gross_rp": terms["gross_rp"],
            "fee_pct": terms["fee_pct"],
            "fee_rp": terms["fee_rp"],
            "net_rp": terms["net_rp"],
        }
        if topup:
            treasury_meta["spread_rp"] = terms["fee_rp"]
            bank._append_treasury_mutation(
                ledger,
                "SHOP_TOPUP",
                f"Top-up Celeste Coin {account['username']} ({terms['coin']} Coin) • {receipt['transaction_id']}",
                terms["gross_rp"],
            ).update(treasury_meta)
            if terms["fee_rp"] > 0:
                bank._append_treasury_mutation(
                    ledger,
                    "SHOP_TOPUP_SPREAD",
                    f"Spread Top-up {terms['fee_pct']}% {account['username']} ({terms['coin']} Coin) • {receipt['transaction_id']}",
                    terms["fee_rp"],
                ).update(treasury_meta)
        else:
            # Record fee inflow before gross payout so intermediate balance_after_rp never drops below 0.
            if terms["fee_rp"] > 0:
                bank._append_treasury_mutation(
                    ledger,
                    "SHOP_CASHOUT_FEE",
                    f"Potongan fee Cashout {terms['fee_pct']}% {account['username']} ({terms['coin']} Coin) • {receipt['transaction_id']}",
                    terms["fee_rp"],
                ).update(treasury_meta)
            bank._append_treasury_mutation(
                ledger,
                "SHOP_CASHOUT",
                f"Pencairan Cashout Celeste Coin {account['username']} ({terms['coin']} Coin, bersih {bank.format_rupiah(terms['net_rp'])}) • {receipt['transaction_id']}",
                -terms["gross_rp"],
            ).update(treasury_meta)
        bank._eval_customer_tier(account, tier_config=ledger["tier_config"])
        receipts[quote.key] = receipt

        profile["celeste_coin"] += coin_delta
        work._record_activity_unlocked(
            profiles, profile, kind, title, coin_delta, 0,
            transaction_id=receipt["transaction_id"], balance_after_coin=profile["celeste_coin"],
            gross_rp=terms["gross_rp"], fee_rp=terms["fee_rp"], net_rp=terms["net_rp"],
            treasury_delta_rp=treasury_delta,
        )
        commit_shop_transaction(
            bank.BANK_LEDGER_PATH, work.WORK_PROFILES_PATH, receipt["transaction_id"], ledger, profiles,
        )
        return True, "Transaksi Shop berhasil.", _snapshot(config, profile, account)
