"""Read-only, allowlisted aggregates from independently replaced portal JSON files."""

from base64 import b64decode
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import logging
from pathlib import Path
import re

import config as _config
from config import DATA_FOLDER
from session_expiry import session_deadline
from shop_journal import JOURNAL_NAME
from work_economy_history import collect_work_economy_history as _collect_work_economy_history
from work_economy_policy import (
    WORK_ECONOMY_CONFIG_PATH, WORK_ECONOMY_OVERRIDES_NAME,
    base_work_economy_policy, parse_work_economy_override,
)

_INITIAL_DATA_FOLDER = DATA_FOLDER


def resolve_data_folder():
    """Use patched status.DATA_FOLDER when overridden, otherwise follow config.DATA_FOLDER."""
    return DATA_FOLDER if DATA_FOLDER != _INITIAL_DATA_FOLDER else _config.DATA_FOLDER


_LOGGER = logging.getLogger(__name__)
_TRIAL_CHECKOUT_ID = re.compile(r"CHK-[0-9A-F]{8}")
_BANK_PAYMENT_ID = re.compile(r"BPAY-[0-9]{14}-[0-9A-F]{4}")
_BANK_INTENT_ID = re.compile(r"BPI-[0-9A-F]{8}")
_APP_USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,23}")
_APP_RESERVED_NAMES = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])")
_PORTAL_USERNAME = re.compile(r"[a-z0-9_.-]{3,32}")
WORK_SHOP_JOURNAL_TARGET = "shop_transaction"
APP_CREDIT_POCKETS = ("daily_balance", "bonus_balance")
APP_SUBSCRIPTION_FLAGS = ("pro_trial_used", "has_paid_subscription")


def valid_app_override_target(value):
    """Accept the canonical username syntax used by App registration."""
    return (type(value) is str and _APP_USERNAME.fullmatch(value) is not None
            and _APP_RESERVED_NAMES.fullmatch(value) is None)


def _stored_credit(value):
    return value if type(value) is int and value >= 0 else None


def app_credit_pockets(record):
    """Return stored v3 pockets when the entry has completed migration."""
    if not isinstance(record, dict) or record.get("migrated_pending", False) is not False:
        return None
    balances = {field: _stored_credit(record.get(field)) for field in APP_CREDIT_POCKETS}
    return balances if None not in balances.values() else None


def _app_account_records(data):
    users = data["users"]
    if not isinstance(users, dict):
        raise ValueError("Invalid App accounts")
    return {"users": users}


def _active_app_tier(account, now):
    """Project the auth.py tier and expiry rules without mutating the account."""
    if account.get("role") == "admin":
        return None
    tier = account.get("tier", "free")
    if not isinstance(tier, str):
        return None
    tier = tier.lower()
    if tier == "free":
        return tier
    if tier not in ("pro", "ultra"):
        return None

    expires_at = account.get("tier_expires_at")
    if expires_at is None:
        return tier
    if not isinstance(expires_at, str):
        return None
    try:
        expires = datetime.fromisoformat(expires_at)
    except ValueError:
        return None
    # Auth compares local, timezone-naive timestamps.
    if expires.tzinfo is not None:
        return None
    return "free" if now >= expires else tier


def _records(data, key, *, sequence=False):
    container = data[key]
    expected_type = list if sequence else dict
    if not isinstance(container, expected_type):
        raise ValueError("Invalid record container")
    records = container if sequence else container.values()
    if any(not isinstance(record, dict) for record in records):
        raise ValueError("Invalid record")
    return records


def _users(data):
    return {"registered_accounts": len(_records(data, "users"))}


def _sum_credits(records, field):
    values = [record[field] for record in records]
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("Invalid credit balance")
    return sum(values)


def _credits(data):
    users = _records(data, "users")
    version = data.get("version")
    if version == 2:
        balances = {"legacy_balance_total": _sum_credits(users, "balance")}
    elif version == 3:
        balances = {
            "daily_balance_total": _sum_credits(users, "daily_balance"),
            "bonus_balance_total": _sum_credits(users, "bonus_balance"),
        }
        pending = [user for user in users if user.get("migrated_pending") is True]
        if pending:
            balances["legacy_balance_total"] = _sum_credits(pending, "raw_legacy_balance")
    else:
        raise ValueError("Unsupported credit ledger version")
    return {"credit_accounts": len(users), **balances}


def unresolved_trial_checkout(marker):
    """Return the checkout reference for a Trial marker in the billing schema."""
    if not isinstance(marker, dict) or "status" in marker:
        return None
    checkout_id = marker.get("checkout_id")
    if isinstance(checkout_id, str) and _TRIAL_CHECKOUT_ID.fullmatch(checkout_id):
        return checkout_id
    return None


def _trial_timestamp(value):
    if isinstance(value, str) and len(value) in (19, 25):
        try:
            timestamp = datetime.fromisoformat(value).isoformat(timespec="seconds")
        except ValueError:
            return None
        if timestamp == value:
            return timestamp
    return None


def _trial_settlement_rows(settlements):
    if not isinstance(settlements, dict):
        raise ValueError("Invalid Trial settlements")
    return sorted(
        ((target_id, {"checkout_id": checkout_id, "status": "needs_reconciliation",
                      "created_at": _trial_timestamp(marker.get("created_at"))})
         for target_id, marker in settlements.items()
         if (checkout_id := unresolved_trial_checkout(marker)) is not None),
        key=lambda entry: entry[1]["checkout_id"],
    )


def _billing(data):
    invoices = _records(data, "invoices", sequence=True)
    checkouts = _records(data, "pending_checkouts")
    summary = {
        "invoices": len(invoices),
        "paid_invoices": sum(invoice.get("status") == "LUNAS" for invoice in invoices),
        "recorded_pending_checkouts": sum(checkout.get("status") == "pending" for checkout in checkouts),
    }
    if "trial_settlements" in data:
        summary["trial_settlements"] = [row for _, row in _trial_settlement_rows(data["trial_settlements"])]
    return summary


def _count_flag(records, flag):
    values = [record.get(flag, False) for record in records]
    if any(type(value) is not bool for value in values):
        raise ValueError("Invalid account status")
    return sum(values)


def _bank_users(data):
    users = _records(data, "users")
    blocked = _count_flag(users, "blocked")
    return {"registered_accounts": len(users), "blocked_accounts": blocked, "unblocked_accounts": len(users) - blocked}


def _bank_ledger(data):
    return {"ledger_accounts": len(_records(data, "accounts"))}


def _work_profiles(data):
    profiles = _records(data, "profiles")
    return {"worker_profiles": len(profiles), "suspended_workers": _count_flag(profiles, "suspended")}


def _work_users(data):
    return {"admin_accounts": len(_records(data, "users"))}


_SOURCES = {
    "app": {
        "auth": ("users.json", _users),
        "credits": ("credit_ledger.json", _credits),
        "billing": ("app_billing.json", _billing),
    },
    "bank": {
        "users": ("bank_users.json", _bank_users),
        "ledger": ("bank_ledger.json", _bank_ledger),
    },
    "work": {
        "profiles": ("work_profiles.json", _work_profiles),
        "admins": ("work_users.json", _work_users),
    },
}


def _read_source(root, filename, summarize):
    try:
        with (root / filename).open("r", encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("Invalid source root")
        return {"status": "ok", **summarize(data)}
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        # Exceptions from JSON and filesystem reads can contain source contents or paths.
        _LOGGER.debug("Sumber ringkasan Control Plane %s tidak tersedia (%s)", filename, type(exc).__name__)
        return {"status": "unavailable"}


def collect_status_summary():
    """Read each file as stored, without portal loaders, lock files, or recovery."""
    root = Path(DATA_FOLDER)
    portals = {
        portal: {source: _read_source(root, *definition) for source, definition in sources.items()}
        for portal, sources in _SOURCES.items()
    }
    return {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "portals": portals}


def collect_trial_reconcile_targets():
    """Read account/checkout pairs for the elevated dashboard from one snapshot."""
    source = _read_source(
        Path(DATA_FOLDER), "app_billing.json",
        lambda data: {"targets": _trial_settlement_rows(data.get("trial_settlements", {}))},
    )
    return source.get("targets")


def work_shop_journal_phase(journal):
    """Validate the journal header shared by inspection and recovery."""
    if isinstance(journal, dict) and type(journal.get("version")) is int and journal["version"] == 1:
        phase = journal.get("phase")
        if phase in ("pending", "committed", "rolled_back"):
            return phase
    raise ValueError("Invalid Shop journal header")


def _invalid_shop_json_constant(_value):
    raise ValueError("Invalid JSON constant in Shop journal")


def decode_work_shop_snapshots(journal):
    """Validate both stored JSON objects and return their exact bytes."""
    snapshots = []
    for key in ("bank_before", "work_before"):
        encoded = journal.get(key)
        if not isinstance(encoded, str):
            raise ValueError("Missing Shop snapshot")
        try:
            raw = b64decode(encoded, validate=True)
            snapshot = json.loads(raw.decode("utf-8"), parse_constant=_invalid_shop_json_constant)
        except (ValueError, RecursionError):
            raise ValueError("Invalid Shop snapshot") from None
        if not isinstance(snapshot, dict):
            raise ValueError("Invalid Shop snapshot object")
        snapshots.append(raw)
    return tuple(snapshots)


def _shop_journal_timestamp(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 35:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value).isoformat()
    except ValueError:
        return None


def collect_work_shop_journal_status():
    """Inspect the Shop journal with a single read and an allowlisted result."""
    result = {
        "present": False, "state": "none", "phase": None, "version": None,
        "created_at": None, "recoverable": False, "target_id": None,
    }
    try:
        with (Path(DATA_FOLDER) / JOURNAL_NAME).open(encoding="utf-8") as stream:
            journal = json.load(stream)
        phase = work_shop_journal_phase(journal)
    except FileNotFoundError:
        return result
    except OSError:
        return None
    except (ValueError, RecursionError):
        return {**result, "present": True, "state": "corrupt"}

    result.update(present=True, state=phase, phase=phase, version=1,
                  created_at=_shop_journal_timestamp(journal.get("created_at")), target_id=WORK_SHOP_JOURNAL_TARGET)
    if phase == "pending":
        try:
            decode_work_shop_snapshots(journal)
        except ValueError:
            pass
        else:
            result["recoverable"] = True
    return result


def _nonneg_int(value):
    return value if type(value) is int and value >= 0 else None


def collect_work_economy_history():
    """Read daily economy trend snapshots without locks, creation, or writes."""
    return _collect_work_economy_history(data_folder=resolve_data_folder())


def collect_work_economy_status():
    """Project policy and coverage from raw JSON without opening the Shop journal."""
    root = Path(resolve_data_folder())
    try:
        config = _load_object(WORK_ECONOMY_CONFIG_PATH, optional=False)
        if type(config.get("economy_version")) is not int or config["economy_version"] != 2:
            raise ValueError("Invalid Work economy config version")
        policy, version, updated_at = base_work_economy_policy(config), 0, None
        override = _load_object(root / WORK_ECONOMY_OVERRIDES_NAME, optional=True)
        if override is not None:
            policy, version, updated_at = parse_work_economy_override(override)
        profiles = _records(_load_object(root / "work_profiles.json", optional=False), "profiles")
        supply = 0
        for profile in profiles:
            balance = _nonneg_int(profile.get("celeste_coin"))
            if balance is None:
                raise ValueError("Invalid Work Coin balance")
            supply += balance
        ledger = _load_object(root / "bank_ledger.json", optional=False)
        treasury = ledger.get("treasury")
        if not isinstance(treasury, dict) or type(treasury.get("balance_rp")) is not int:
            raise ValueError("Invalid Bank treasury balance")
        balance_rp = treasury["balance_rp"]
        liability = supply * policy["idr_per_coin"]
        coverage = round(100 * balance_rp / liability, 2) if liability else None
    except (OSError, ValueError, KeyError, OverflowError, RecursionError) as exc:
        _LOGGER.debug("Status ekonomi /work Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None

    if not liability or balance_rp >= liability:
        risk = "Rendah"
    elif 100 * balance_rp >= 75 * liability:
        risk = "Moderat"
    elif 100 * balance_rp >= 50 * liability:
        risk = "Tinggi"
    else:
        risk = "Kritis"
    return {
        "policy": policy, "policy_version": version, "updated_at": updated_at,
        "total_coin_supply": supply, "estimated_liability_rp": liability, "treasury_balance_rp": balance_rp,
        "coverage_ratio_pct": coverage, "risk_level": risk,
    }


def work_shop_journal_pending(path):
    """Treat any unreadable or non-final Shop journal as unsafe for Coin adjustment."""
    try:
        with path.open(encoding="utf-8") as stream:
            journal = json.load(stream, parse_constant=_invalid_shop_json_constant)
        return work_shop_journal_phase(journal) == "pending"
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True


def collect_work_coin_targets():
    """Read one Work profile snapshot and project the Coin supply and target allowlist."""
    root = Path(DATA_FOLDER)
    try:
        data = _load_object(root / "work_profiles.json", optional=False)
        profiles = data["profiles"]
        if not isinstance(profiles, dict):
            raise ValueError("Invalid Work profiles")
        targets, total_coin = [], 0
        for username, profile in sorted(profiles.items()):
            if not valid_target_id_syntax(username) or not isinstance(profile, dict):
                raise ValueError("Invalid Work profile")
            suspended = profile.get("suspended", False)
            if type(suspended) is not bool:
                raise ValueError("Invalid Work suspension")
            balance = _nonneg_int(profile.get("celeste_coin"))
            if balance is not None:
                total_coin += balance
            targets.append({"username": username, "suspended": suspended, "celeste_coin": balance})
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        _LOGGER.debug("Target Coin /work Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None
    return {
        "targets": targets,
        "total_coin": total_coin,
        "shop_journal_pending": work_shop_journal_pending(root / JOURNAL_NAME),
    }


def collect_bank_reconciliation_items():
    """Read `payments` needing reconciliation and `pending` intents from one raw ledger snapshot.

    Never calls Bank loaders (which recover journals and rewrite files), never acquires locks, and never
    modifies disk. Returns None if `bank_ledger.json` is missing, unreadable, or structurally invalid.
    Only allowlisted non-sensitive fields leave this function.
    """
    try:
        ledger = _load_object(Path(DATA_FOLDER) / "bank_ledger.json", optional=False)
        payments = ledger.get("payments", [])
        intents = ledger.get("payment_intents", {})
        if not isinstance(payments, list):
            raise ValueError("Invalid Bank payments")
        if not isinstance(intents, dict):
            raise ValueError("Invalid Bank payment intents")
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        _LOGGER.debug("Item rekonsiliasi /bank Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None

    payment_rows = []
    for entry in payments:
        if not isinstance(entry, dict):
            continue
        payment_id = entry.get("payment_id")
        if (type(payment_id) is not str or _BANK_PAYMENT_ID.fullmatch(payment_id) is None
                or entry.get("status") != "SETTLED" or entry.get("needs_reconciliation") is not True):
            continue
        raw_intent = entry.get("intent_id")
        intent_id = (raw_intent if type(raw_intent) is str and _BANK_INTENT_ID.fullmatch(raw_intent) is not None
                     else None)
        rec = entry.get("refund_reconciliation")
        payment_rows.append({
            "payment_id": payment_id,
            "intent_id": intent_id,
            "status": "needs_reconciliation",
            "transaction_type": "gateway_payment",
            "origin": "gateway_otp" if intent_id is not None else "gateway_direct",
            "base_amount_rp": _nonneg_int(
                entry.get("base_amount_rp", entry.get("merchant_amount_rp", entry.get("net_merchant_rp")))
            ),
            "tax_rp": _nonneg_int(entry.get("tax_rp", 0)),
            "total_charged_rp": _nonneg_int(entry.get("total_charged_rp", entry.get("gross_amount_rp"))),
            "cashback_rp": _nonneg_int(entry.get("cashback_rp", 0)),
            "created_at": _trial_timestamp(entry.get("time")),
            "recorded_at": _trial_timestamp(rec.get("recorded_at")) if isinstance(rec, dict) else None,
        })
    payment_rows.sort(key=lambda row: row["payment_id"])

    intent_rows = []
    for iid, entry in intents.items():
        if (type(iid) is not str or _BANK_INTENT_ID.fullmatch(iid) is None
                or not isinstance(entry, dict) or entry.get("intent_id", iid) != iid
                or entry.get("status") != "pending"):
            continue
        intent_rows.append({
            "intent_id": iid,
            "status": "pending",
            "transaction_type": "gateway_payment_intent",
            "origin": "gateway_otp",
            "base_amount_rp": _nonneg_int(
                entry.get("base_amount_rp", entry.get("merchant_amount_rp", entry.get("net_merchant_rp")))
            ),
            "tax_rp": _nonneg_int(entry.get("tax_rp", 0)),
            "total_charged_rp": _nonneg_int(entry.get("total_charged_rp", entry.get("gross_amount_rp"))),
            "created_at": _trial_timestamp(entry.get("created_at")),
            "expires_at": _trial_timestamp(entry.get("expires_at")),
        })
    intent_rows.sort(key=lambda row: row["intent_id"])

    return {"payments_needs_reconciliation": payment_rows, "pending_intents": intent_rows}


BANK_SESSION_ROLES = ("bank_admin", "customer")
_BANK_TIERS = ("regular", "premium", "priority")


def _bank_account_tier(account):
    """Return the stored /bank tier identifier when valid, otherwise None."""
    tier_state = account.get("tier_state") if isinstance(account, dict) else None
    if not isinstance(tier_state, dict):
        return None
    raw = tier_state.get("current_tier")
    return raw if type(raw) is str and raw in _BANK_TIERS else None


def collect_bank_balance_targets():
    """Read /bank accounts for the balance-adjustment screen from raw JSON snapshots.

    Never calls Bank loaders (which recover journals and rewrite files), never acquires locks,
    and never creates, repairs, or modifies files on disk. Returns None if `bank_users.json` or
    `bank_ledger.json` is missing, unreadable, or structurally invalid. Only allowlisted
    non-sensitive fields leave this function: `username`, `role`, `blocked`, `balance_rp`, `tier`.
    """
    root = Path(DATA_FOLDER)
    try:
        users = _load_object(root / "bank_users.json", optional=False)
        if not isinstance(users.get("users"), dict):
            raise ValueError("Invalid Bank accounts")
        ledger = _load_object(root / "bank_ledger.json", optional=False)
        accounts = ledger.get("accounts")
        if not isinstance(accounts, dict):
            raise ValueError("Invalid Bank ledger")
    except (OSError, ValueError, RecursionError) as exc:
        _LOGGER.debug("Target saldo /bank Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None

    rows = []
    for username, record in sorted(users["users"].items()):
        if not valid_target_id_syntax(username):
            continue
        role = bank_account_role(users, username)
        if role is None:
            continue
        if role == "customer":
            account = accounts.get(username)
            balance_rp = _nonneg_int(account.get("balance_rp")) if isinstance(account, dict) else None
            tier = _bank_account_tier(account) if isinstance(account, dict) else None
        else:
            balance_rp = None
            tier = None
        rows.append({
            "username": username,
            "role": role,
            "blocked": record.get("blocked", False) is True,
            "balance_rp": balance_rp,
            "tier": tier,
        })
    return rows


def _load_object(path, *, optional):
    """Parse one JSON object as stored. A missing optional file yields None; nothing is repaired or written."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        if optional:
            return None
        raise
    if not isinstance(data, dict):
        raise ValueError("Invalid source root")
    return data


def bank_account_role(users_data, username):
    """Return `bank_admin`/`customer` for a stored /bank account, or None for an unknown or malformed one."""
    users = users_data.get("users")
    if not isinstance(users, dict):
        raise ValueError("Invalid Bank accounts")
    record = users.get(username)
    if not isinstance(record, dict):
        return None
    role = record.get("role", "customer")
    return role if type(role) is str and role in BANK_SESSION_ROLES else None


def session_records(store):
    """Return the `sessions` mapping of a Bank/Work session store; a missing store or key has no sessions."""
    sessions = {} if store is None else store.get("sessions", {})
    if not isinstance(sessions, dict):
        raise ValueError("Invalid session store")
    return sessions


def _session_is_active(meta, now):
    deadline = session_deadline(meta)
    return deadline is not None and now < deadline


def bank_session_tokens(store, username, *, now=None):
    """Tokens whose record names `username`, as Bank resolves them (exact match). `now` limits to unexpired ones."""
    return [
        token for token, meta in session_records(store).items()
        if isinstance(meta, dict) and meta.get("username") == username
        and (now is None or _session_is_active(meta, now))
    ]


def card_fingerprint(card):
    """Mirror of bank_service._card_fingerprint, the identity `/work` stores in a worker session."""
    raw = f"{card.get('last4', '')}|{card.get('expiry', '')}|{card.get('cvv_hash', '')}|{card.get('created_at', '')}"
    return sha256(raw.encode("utf-8")).hexdigest()[:24]


def current_card_fingerprint(ledger, username):
    """Fingerprint of the card currently issued to `username`, or None without an active card."""
    accounts = ledger.get("accounts")
    if not isinstance(accounts, dict):
        raise ValueError("Invalid Bank ledger")
    account = accounts.get(username)
    card = account.get("card") if isinstance(account, dict) else None
    return card_fingerprint(card) if isinstance(card, dict) else None


def worker_session_tokens(store, username, account_number, fingerprint, *, now=None):
    """Tokens of `/work` worker sessions bound to this account's current card.

    work_service stores `bank_username`, `account_number`, `card_last4` and `card_fingerprint` when a worker
    logs in with a card, and later accepts the session only while the owner's present card fingerprint equals
    the stored one. Match the same binding: role, owner and fingerprint, plus the account number when the
    session carries one. Sessions of other workers or of an earlier card never match.
    """
    if fingerprint is None:
        return []
    matches = []
    for token, meta in session_records(store).items():
        if not isinstance(meta, dict) or meta.get("role") != "worker":
            continue
        owner, stored_fp, stored_account = meta.get("bank_username"), meta.get("card_fingerprint"), meta.get("account_number")
        if (type(owner) is not str or owner.strip().lower() != username
                or type(stored_fp) is not str or not compare_digest(stored_fp, fingerprint)):
            continue
        if stored_account is not None and (type(account_number) is not str or stored_account != account_number):
            continue
        if now is None or _session_is_active(meta, now):
            matches.append(token)
    return matches


def collect_bank_session_targets():
    """Read the /bank accounts for the session-revocation screen from independent snapshots.

    Only the allowlisted fields leave this function: username, role indicator, blocked status and the active
    session counts. Bank loaders (which recover journals and rewrite files) are never called. Returns None when
    the account list is unavailable; a count is None when its source files cannot be read safely.
    """
    root = Path(DATA_FOLDER)
    try:
        users = _load_object(root / "bank_users.json", optional=False)
        if not isinstance(users.get("users"), dict):
            raise ValueError("Invalid Bank accounts")
        bank_store = _load_object(root / "bank_sessions.json", optional=True)
        session_records(bank_store)
    except (OSError, ValueError, RecursionError) as exc:
        _LOGGER.debug("Target sesi /bank Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None

    try:
        work_store = _load_object(root / "work_sessions.json", optional=True)
        session_records(work_store)
        ledger = _load_object(root / "bank_ledger.json", optional=True) or {"accounts": {}}
        current_card_fingerprint(ledger, "")  # Validates the accounts container before any per-user lookup.
    except (OSError, ValueError, RecursionError) as exc:
        _LOGGER.debug("Sesi /work Control Plane tidak tersedia (%s)", type(exc).__name__)
        work_store = ledger = None

    now = datetime.now()
    rows = []
    for username, record in sorted(users["users"].items()):
        if not valid_target_id_syntax(username):
            continue
        role = bank_account_role(users, username)
        if role is None:
            continue
        work = None
        if ledger is not None:
            if role == "customer":
                account_number = record.get("account_number")
                work = len(worker_session_tokens(
                    work_store, username, account_number, current_card_fingerprint(ledger, username), now=now,
                ))
            else:
                work = 0
        rows.append({
            "username": username, "role": role, "blocked": record.get("blocked", False) is True,
            "bank_sessions": len(bank_session_tokens(bank_store, username, now=now)),
            "work_sessions": work,
        })
    return rows


def valid_target_id_syntax(value):
    """Portal username syntax shared by /bank and /work (3-32 of a-z, 0-9, `_`, `.`, `-`)."""
    return type(value) is str and _PORTAL_USERNAME.fullmatch(value) is not None


_WORK_WORKER_TOKEN_PREFIX = "WRKS-"
_WORK_ADMIN_TOKEN_PREFIX = "WADM-"


def work_session_records(store):
    """Return the `sessions` mapping of a Work session store, rejecting missing or malformed containers."""
    if not isinstance(store, dict) or not isinstance(store.get("sessions"), dict):
        raise ValueError("Invalid Work sessions")
    return store["sessions"]


def work_worker_session_tokens(store, username, *, now=None):
    """Tokens with prefix `WRKS-` whose record has `role == 'worker'` and `bank_username == username`.

    Does not filter by `card_fingerprint` or `account_number` so old/stale card sessions are matched too.
    When `now` is given, only unexpired active sessions (per `session_expiry.session_deadline`) are returned.
    """
    return [
        token for token, meta in work_session_records(store).items()
        if (type(token) is str and token.startswith(_WORK_WORKER_TOKEN_PREFIX)
            and isinstance(meta, dict) and meta.get("role") == "worker"
            and meta.get("bank_username") == username
            and (now is None or _session_is_active(meta, now)))
    ]


def work_admin_session_tokens(store, username, *, now=None):
    """Tokens with prefix `WADM-` whose record has `role == 'work_admin'` and `username == username`.

    When `now` is given, only unexpired active sessions (per `session_expiry.session_deadline`) are returned.
    """
    return [
        token for token, meta in work_session_records(store).items()
        if (type(token) is str and token.startswith(_WORK_ADMIN_TOKEN_PREFIX)
            and isinstance(meta, dict) and meta.get("role") == "work_admin"
            and meta.get("username") == username
            and (now is None or _session_is_active(meta, now)))
    ]


def collect_work_worker_session_targets():
    """Read /work worker accounts and active `WRKS-` session counts from raw JSON snapshots.

    Never calls Work/Bank loaders, never recovers `.shop_transaction.json`, never acquires locks,
    and never creates, repairs, or writes files. Returns None if `work_profiles.json` or
    `work_sessions.json` is missing, unreadable, or structurally invalid. Includes orphan workers
    holding active `WRKS-` sessions outside `work_profiles.json` (`suspended: None`, `in_profiles: False`).
    Only allowlisted non-sensitive fields leave this function.
    """
    root = Path(DATA_FOLDER)
    try:
        profiles_data = _load_object(root / "work_profiles.json", optional=False)
        profiles = profiles_data.get("profiles")
        if not isinstance(profiles, dict) or any(not isinstance(rec, dict) for rec in profiles.values()):
            raise ValueError("Invalid Work profiles")
        sessions_data = _load_object(root / "work_sessions.json", optional=False)
        sessions = work_session_records(sessions_data)
    except (OSError, ValueError, RecursionError) as exc:
        _LOGGER.debug("Target sesi pekerja /work Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None

    now = datetime.now()
    active_counts = {}
    for token, meta in sessions.items():
        if (type(token) is not str or not token.startswith(_WORK_WORKER_TOKEN_PREFIX)
                or not isinstance(meta, dict) or meta.get("role") != "worker"):
            continue
        owner = meta.get("bank_username")
        if valid_target_id_syntax(owner) and _session_is_active(meta, now):
            active_counts[owner] = active_counts.get(owner, 0) + 1

    profile_usernames = {u for u in profiles if valid_target_id_syntax(u)}
    rows = []
    for username in sorted(profile_usernames | active_counts.keys()):
        if username in profile_usernames:
            raw_suspended = profiles[username].get("suspended", False)
            suspended = raw_suspended if type(raw_suspended) is bool else None
            in_profiles = True
        else:
            suspended = None
            in_profiles = False
        rows.append({
            "username": username,
            "suspended": suspended,
            "in_profiles": in_profiles,
            "active_sessions": active_counts.get(username, 0),
        })
    return rows


def collect_work_admin_session_targets():
    """Read /work admin accounts and active `WADM-` session counts from raw JSON snapshots.

    Never calls Work/Bank loaders, never recovers `.shop_transaction.json`, never acquires locks,
    and never creates, repairs, or writes files. Returns None if `work_users.json` or
    `work_sessions.json` is missing, unreadable, or structurally invalid. Only allowlisted
    non-sensitive fields leave this function: `username`, `role`, `active_sessions`.
    """
    root = Path(DATA_FOLDER)
    try:
        users_data = _load_object(root / "work_users.json", optional=False)
        users = users_data.get("users")
        if not isinstance(users, dict) or any(not isinstance(rec, dict) for rec in users.values()):
            raise ValueError("Invalid Work users")
        sessions_data = _load_object(root / "work_sessions.json", optional=False)
        sessions = work_session_records(sessions_data)
    except (OSError, ValueError, RecursionError) as exc:
        _LOGGER.debug("Target sesi admin /work Control Plane tidak tersedia (%s)", type(exc).__name__)
        return None

    now = datetime.now()
    active_counts = {}
    for token, meta in sessions.items():
        if (type(token) is not str or not token.startswith(_WORK_ADMIN_TOKEN_PREFIX)
                or not isinstance(meta, dict) or meta.get("role") != "work_admin"):
            continue
        owner = meta.get("username")
        if valid_target_id_syntax(owner) and _session_is_active(meta, now):
            active_counts[owner] = active_counts.get(owner, 0) + 1

    rows = []
    for username, record in sorted(users.items()):
        if not valid_target_id_syntax(username) or record.get("role") != "work_admin":
            continue
        rows.append({
            "username": username,
            "role": "work_admin",
            "active_sessions": active_counts.get(username, 0),
        })
    return rows


def collect_app_override_targets():
    """Read allowlisted account fields for an elevated caller from two snapshots."""
    root = Path(DATA_FOLDER)
    accounts = _read_source(root, "users.json", _app_account_records).get("users")
    if accounts is None:
        return None
    ledger = _read_source(root, "credit_ledger.json",
                          lambda data: {"version": data["version"], **_app_account_records(data)})
    version = ledger.get("version")
    credit_accounts = ledger.get("users", {})
    now = datetime.now()
    targets = []
    for username, account in sorted(accounts.items()):
        if not valid_app_override_target(username) or not isinstance(account, dict):
            continue
        row = {"username": username, "active_tier": _active_app_tier(account, now),
               **dict.fromkeys(APP_CREDIT_POCKETS)}
        for flag in APP_SUBSCRIPTION_FLAGS:
            value = account.get(flag, False)
            row[flag] = value if type(value) is bool else None
        entry = credit_accounts.get(username)
        if isinstance(entry, dict):
            if version == 2:
                row["legacy_balance"] = _stored_credit(entry.get("balance"))
            elif version == 3 and entry.get("migrated_pending") is True:
                row["legacy_balance"] = _stored_credit(entry.get("raw_legacy_balance"))
            elif version == 3 and (balances := app_credit_pockets(entry)) is not None:
                row.update(balances)
        targets.append(row)
    return targets
