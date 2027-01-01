"""Portal storage adapters for the paired Vault's Operator bundle."""

from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
from secrets import token_hex

from control_plane import (
    ACTION_COMMIT_SECONDS, APP_CAPABILITIES, APP_CREDIT_OVERRIDE, APP_RESTORE, APP_REVOKE,
    APP_SUBSCRIPTION_OVERRIDE, APP_SUSPEND, BANK_BALANCE_ADJUST, BANK_BALANCE_ADJUST_CREDIT,
    BANK_BALANCE_ADJUST_DEBIT, BANK_BLOCK, BANK_PAYMENT_RECONCILE,
    BANK_PAYMENT_RECONCILE_OP_CANCEL_INTENT, BANK_PAYMENT_RECONCILE_OP_REFUND, BANK_SESSION_REVOKE_SCOPES,
    BANK_SESSION_SCOPE_BANK_AND_WORK, BANK_UNBLOCK, Execution,
    WORK_ADMIN_SESSION_REVOKE, WORK_RESTORE, WORK_SESSION_REVOKE, WORK_SESSION_ROLE_ADMIN,
    WORK_SESSION_ROLE_WORKER, WORK_SESSION_ROLES, WORK_SUSPEND, normalize_bank_balance_adjust_reason,
    valid_bank_balance_adjust_direction, valid_execution_key,
    valid_work_admin_session_revoke_confirmation,
)
from control_plane_status import (
    APP_CREDIT_POCKETS, APP_SUBSCRIPTION_FLAGS, WORK_SHOP_JOURNAL_TARGET, app_credit_pockets,
    bank_account_role, bank_session_tokens, current_card_fingerprint, decode_work_shop_snapshots,
    session_records, unresolved_trial_checkout, valid_app_override_target, work_shop_journal_phase,
    work_admin_session_tokens, work_session_records, work_shop_journal_pending, work_worker_session_tokens,
    worker_session_tokens,
)
import dev_vault
from file_lock import atomic_replace_with_retry, get_process_file_lock, write_bytes_atomic, write_json_atomic
from shop_journal import JOURNAL_NAME
from work_economy_policy import (
    MAX_WORK_COIN_ADJUST_AMOUNT,
    WORK_ECONOMY_OVERRIDES_NAME, WORK_ECONOMY_OVERRIDE_VERSION,
    parse_work_economy_override, validate_work_economy_policy,
)


_LOGGER = logging.getLogger(__name__)
_TARGET_ID = re.compile(r"[a-z0-9_.-]{3,32}")
MAX_APP_OVERRIDE_CREDIT = 1_000_000
MAX_APP_OVERRIDE_REASON_LENGTH = 200
MAX_BANK_BALANCE_ADJUST_RP = 100_000_000
_BANK_ADJUST_TIERS = ("regular", "premium", "priority")


def valid_bank_balance_adjust_amount(amount_rp):
    """Accept only pure positive integers within the safe balance adjustment limit."""
    return type(amount_rp) is int and 1 <= amount_rp <= MAX_BANK_BALANCE_ADJUST_RP
BANK_RECONCILE_OP_CANCEL_INTENT = "cancel_intent"
BANK_RECONCILE_OP_RESOLVE_REFUND = "resolve_refund"
BANK_RECONCILE_OPERATIONS = (BANK_RECONCILE_OP_CANCEL_INTENT, BANK_RECONCILE_OP_RESOLVE_REFUND)
_BANK_RECONCILE_OP_MAP = {
    BANK_RECONCILE_OP_CANCEL_INTENT: BANK_RECONCILE_OP_CANCEL_INTENT,
    BANK_PAYMENT_RECONCILE_OP_CANCEL_INTENT: BANK_RECONCILE_OP_CANCEL_INTENT,
    BANK_RECONCILE_OP_RESOLVE_REFUND: BANK_RECONCILE_OP_RESOLVE_REFUND,
    BANK_PAYMENT_RECONCILE_OP_REFUND: BANK_RECONCILE_OP_RESOLVE_REFUND,
}
_BANK_PAYMENT_ID = re.compile(r"BPAY-[0-9]{14}-[0-9A-F]{4}")
_BANK_INTENT_ID = re.compile(r"BPI-[0-9A-F]{8}")


def normalize_bank_reconcile_operation(operation):
    if type(operation) is not str:
        return None
    return _BANK_RECONCILE_OP_MAP.get(operation)


def valid_bank_reconcile_target(operation, target_id):
    op = normalize_bank_reconcile_operation(operation)
    if op is None or type(target_id) is not str:
        return False
    if op == BANK_RECONCILE_OP_CANCEL_INTENT:
        return _BANK_INTENT_ID.fullmatch(target_id) is not None
    return _BANK_PAYMENT_ID.fullmatch(target_id) is not None


def valid_target_id(value):
    return type(value) is str and _TARGET_ID.fullmatch(value) is not None


def _target_rows(path, container, flag, actions, *, bank=False):
    try:
        with Path(path).open(encoding="utf-8") as stream:
            records = json.load(stream)[container]
        if not isinstance(records, dict):
            raise ValueError("Invalid target records")
        return [
            {"id": username, "restricted": bool(record.get(flag)), "capability": actions[bool(record.get(flag))]}
            for username, record in sorted(records.items())
            if valid_target_id(username) and isinstance(record, dict)
            and (not bank or record.get("role", "customer") == "customer")
        ]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        _LOGGER.warning("Data target Control Plane tidak tersedia (%s/%s)", container, type(exc).__name__)
        return None


def list_targets(*, include_app=False):
    """Read only portal usernames and the action implied by the stored status."""
    import bank_service
    import work_service

    targets = {
        "bank": _target_rows(bank_service.BANK_USERS_PATH, "users", "blocked", (BANK_BLOCK, BANK_UNBLOCK), bank=True),
        "work": _target_rows(work_service.WORK_PROFILES_PATH, "profiles", "suspended", (WORK_SUSPEND, WORK_RESTORE)),
    }
    if include_app:
        targets["app"] = _target_rows(dev_vault.APP_USERS_PATH, "users", "app_suspended", (APP_SUSPEND, APP_RESTORE))
    return targets


def _read_object(path):
    try:
        with Path(path).open(encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError("Invalid storage object")
    return data


def _prepare_app_action(capability, target_id):
    path = dev_vault.APP_USERS_PATH
    users = _read_object(path)
    if users is None:
        return path, False, None
    record = users["users"].get(target_id)
    if not isinstance(record, dict):
        return path, False, None
    if capability == APP_REVOKE:
        path = dev_vault.APP_SESSIONS_PATH
        payload = _read_object(path)
        if payload is None:
            return path, True, None
        # Auth also accepts pre-vault files with a flat mapping of tokens.
        wrapped = "sessions" in payload or "vaults" in payload
        snapshot = payload if wrapped else {"sessions": payload}
        if not isinstance(snapshot.get("sessions"), dict):
            raise ValueError("Invalid App sessions")
        _, changed = dev_vault._drop_account_sessions(snapshot, target_id)
        return path, True, payload if changed else None

    if capability == APP_SUSPEND:
        if record.get("app_suspended"):
            return path, True, None
        record.update(app_suspended=True, app_suspended_by="Control Plane",
                      app_suspended_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    else:
        before = len(record)
        for key in ("app_suspended", "app_suspended_by", "app_suspended_at"):
            record.pop(key, None)
        if len(record) == before:
            return path, True, None
    return path, True, users


@contextmanager
def _stage_write(path, payload):
    # Finish JSON encoding and fsync before the Vault's final check. The
    # commit callback only performs the atomic rename of the staged file.
    stage = Path(f"{path}.{os.getpid()}.{token_hex(6)}.control.tmp")
    try:
        write_json_atomic(str(stage), payload)
        yield lambda: os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _validate_app_override_value(capability, value):
    if type(value) is not dict:
        raise ValueError("Invalid App override value")
    if capability == APP_CREDIT_OVERRIDE:
        reason = value.get("reason")
        pockets = value.keys() - {"reason"}
        if (not pockets or not pockets <= set(APP_CREDIT_POCKETS)
                or any(type(value[key]) is not int or not 0 <= value[key] <= MAX_APP_OVERRIDE_CREDIT
                       for key in pockets)
                or type(reason) is not str):
            raise ValueError("Invalid App credit override")
        reason = reason.strip()
        if not 1 <= len(reason) <= MAX_APP_OVERRIDE_REASON_LENGTH or not reason.isprintable():
            raise ValueError("Invalid App credit override reason")
        return {**value, "reason": reason}
    if (capability != APP_SUBSCRIPTION_OVERRIDE or not value
            or not value.keys() <= set(APP_SUBSCRIPTION_FLAGS)
            or any(type(flag) is not bool for flag in value.values())):
        raise ValueError("Invalid App subscription override")
    return value.copy()


def _apply_credit_override(entry, balances, value, execution_id):
    updates = {key: value[key] for key in APP_CREDIT_POCKETS if key in value}
    today = date.today().isoformat()
    # An explicit daily balance applies to the current day. The portal would
    # otherwise overwrite it on the first read after a day change.
    daily_rollover = "daily_balance" in updates and entry.get("last_refill") != today
    if not daily_rollover and all(balances[key] == amount for key, amount in updates.items()):
        return False
    history = entry.setdefault("control_plane_credit_overrides", [])
    if not isinstance(history, list):
        raise ValueError("Invalid App credit override history")
    if daily_rollover:
        entry.update(last_refill=today, used_today=0)
    entry.update(updates)
    history.append({
        "changed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "execution_id": execution_id,
        "reason": value["reason"],
        "before": {key: balances[key] for key in updates},
        "after": updates,
    })
    return True


def _apply_subscription_override(record, value):
    changed = any(record.get(key, False) is not flag for key, flag in value.items())
    # Trial eligibility also checks the timestamp even when the flag is false.
    if value.get("pro_trial_used") is False and record.get("pro_trial_used_at") is not None:
        record["pro_trial_used_at"] = None
        changed = True
    if changed:
        record.update(value)
    return changed


@contextmanager
def prepare_app_override(capability, target_id, value, *, execution_id=None):
    """Stage one App file under the locks used by checkout and account deletion."""
    value = _validate_app_override_value(capability, value)
    if not valid_app_override_target(target_id):
        yield False, None
        return

    users_path = Path(dev_vault.APP_USERS_PATH)
    checkout_lock = get_process_file_lock(f"{dev_vault.APP_BILLING_PATH}.checkout.lock")
    with ExitStack() as locks:
        locks.enter_context(checkout_lock)
        locks.enter_context(get_process_file_lock(f"{users_path}.lock"))
        if capability == APP_CREDIT_OVERRIDE:
            path = Path(dev_vault.APP_CREDIT_LEDGER_PATH)
            locks.enter_context(get_process_file_lock(str(path.with_name(".credit_ledger.lock"))))
        else:
            path = users_path

        users = _read_object(users_path)
        account = None if users is None else users["users"].get(target_id)
        if not isinstance(account, dict):
            yield False, None
            return
        if capability == APP_CREDIT_OVERRIDE:
            payload = _read_object(path)
            entry = (payload["users"].get(target_id)
                     if payload is not None and payload.get("version") == 3 else None)
            balances = app_credit_pockets(entry)
            if balances is None:
                yield False, None
                return
            changed = _apply_credit_override(entry, balances, value, execution_id)
        else:
            payload = users
            changed = _apply_subscription_override(account, value)

        if changed:
            with _stage_write(path, payload) as write:
                yield True, write
        else:
            yield True, None


class AppOverrideRequests:
    """Accept the App adapter's structured payload on the paired Vault bridge."""

    def _execute_app_override(self, body):
        from control_plane import monotonic

        if body.keys() != {"token", "capability", "vault_epoch", "override_elevation_id", "target_id", "value",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        capability, target_id = body["capability"], body["target_id"]
        epoch, elevation_id = body["vault_epoch"], body["override_elevation_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (not valid_app_override_target(target_id) or type(epoch) is not int
                or not valid_execution_key(elevation_id) or not valid_execution_key(key)
                or type(deadline) is not float or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        try:
            value = _validate_app_override_value(capability, body["value"])
        except ValueError:
            return {"ok": False}
        # Bind replay to the full normalized request without retaining free text in Execution.
        value_id = sha256(json.dumps(value, sort_keys=True).encode("ascii")).hexdigest()
        execution = Execution(key, (target_id, value_id), capability, epoch, elevation_id)
        return self._execute_prepared_action(
            execution, body["token"], deadline,
            lambda: self._prepare_app_override(capability, target_id, value, execution_id=execution.execution_id.hex),
        )


@contextmanager
def prepare_billing_reconcile(target_id, checkout_id):
    """Stage the Trial settlement change under ControlAuthority's billing locks."""
    path = dev_vault.APP_BILLING_PATH
    payload = _read_object(path)
    settlements = {} if payload is None else payload.get("trial_settlements", {})
    if not isinstance(settlements, dict):
        raise ValueError("Invalid Trial settlements")
    marker = settlements.get(target_id)
    if not checkout_id or unresolved_trial_checkout(marker) != checkout_id:
        yield False, None
        return

    invoices = payload.get("invoices", [])
    checkouts = payload.get("pending_checkouts", {})
    if not isinstance(invoices, list) or not isinstance(checkouts, dict):
        raise ValueError("Invalid billing records")
    if any(isinstance(invoice, dict) and invoice.get("checkout_id") == checkout_id
           and invoice.get("username") == target_id and invoice.get("status") == "LUNAS"
           for invoice in invoices):
        yield False, None
        return

    if checkout_id in checkouts:
        pending = checkouts[checkout_id]
        if (not isinstance(pending, dict) or pending.get("username") != target_id
                or pending.get("checkout_id") != checkout_id or pending.get("is_trial") is not True):
            yield False, None
            return
        status = pending.get("status")
        if status in ("pending", "refund_reconciliation"):
            pending["status"] = "failed"
        elif status not in ("failed", "cancelled", "expired"):
            yield False, None
            return

    # Approval is the operator's decision after matching the checkout in Bank.
    # Removing the active marker follows billing's failed debit/refund path.
    del settlements[target_id]
    with _stage_write(path, payload) as write:
        yield True, write


@contextmanager
def prepare_action(capability, target_id):
    """Hold the portal locks through the caller's final authorization and atomic write."""
    with ExitStack() as locks:
        if capability in (BANK_BLOCK, BANK_UNBLOCK):
            import bank_service

            locks.enter_context(bank_service._bank_lock)
            path = bank_service.BANK_USERS_PATH
            found, payload = bank_service._prepare_control_account_block_unlocked(target_id, capability == BANK_BLOCK)
        elif capability in (WORK_SUSPEND, WORK_RESTORE):
            import work_service

            locks.enter_context(work_service._bank_auth_lock)
            locks.enter_context(work_service._work_lock)
            path = work_service.WORK_PROFILES_PATH
            found, payload = work_service._prepare_control_worker_suspension_unlocked(target_id, capability == WORK_SUSPEND)
        elif capability in APP_CAPABILITIES:
            locks.enter_context(get_process_file_lock(dev_vault.APP_USERS_PATH + ".lock"))
            path, found, payload = _prepare_app_action(capability, target_id)
        else:
            raise ValueError("Invalid action")
        if payload is None:
            yield found, None
            return

        with _stage_write(path, payload) as write:
            yield found, write



def _read_snapshot(path):
    """Return `(raw bytes, parsed object)` for an existing JSON object file, or `(None, None)` when missing."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None, None
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid session data")
    return raw, data


def _drop_bank_sessions(payload, username):
    """Mirror bank_service._revoke_user_sessions_unlocked in memory, touching only records tied to `username`.

    Returns `(sessions removed, browser vault entries changed)`.
    """
    tokens = bank_session_tokens(payload, username)
    sessions = payload.get("sessions", {})
    for token in tokens:
        del sessions[token]
    dropped = set(tokens)

    vaults, touched = payload.get("vaults"), 0
    if not isinstance(vaults, dict):
        return len(tokens), touched
    for vault_id, vault in list(vaults.items()):
        accounts = vault.get("accounts") if isinstance(vault, dict) else None
        if not isinstance(accounts, dict):
            continue
        removed = {name for name, token in accounts.items()
                   if name == username or (type(token) is str and token in dropped)}
        last_active = vault.get("last_active")
        stale = (isinstance(last_active, dict)
                 and any(value == username for value in last_active.values()))
        if not removed and not stale:
            continue
        for name in removed:
            del accounts[name]
        if isinstance(last_active, dict):
            for key, value in list(last_active.items()):
                if value == username or (type(value) is str and value in removed):
                    if accounts:
                        last_active[key] = next(iter(accounts))
                    else:
                        del last_active[key]
        if not accounts:
            del vaults[vault_id]
        touched += 1
    return len(tokens), touched


@contextmanager
def prepare_bank_session_revoke(target_id, scope, *, summary=None):
    """Stage `bank.session.revoke` for a /bank customer under the Bank (and Work) portal locks.

    Lock DAG: `.bank.lock`, then `.work.lock` only for `bank_and_work`; the ExitStack releases them in reverse
    order, after the caller's final live-check and commit and before it replies. Every changed store is fully
    written to `<path>.<pid>.<hex>.tmp` first. The yielded callback only renames the staged files, so a
    cancelled execution leaves every store untouched and its temporary files are removed.

    `summary`, when given, receives only counts: `bank_sessions_revoked`, `work_sessions_revoked`,
    `browser_links_cleared` and `committed`. Nothing identifying (tokens, card data, accounts) is exposed.
    """
    if type(scope) is not str or scope not in BANK_SESSION_REVOKE_SCOPES:
        raise ValueError("Invalid revocation scope")
    import bank_service
    import work_service

    summary = {} if summary is None else summary
    summary.update(bank_sessions_revoked=0, work_sessions_revoked=0, browser_links_cleared=0, committed=False)
    with_work = scope == BANK_SESSION_SCOPE_BANK_AND_WORK
    bank_dir = os.path.dirname(bank_service.BANK_LEDGER_PATH) or bank_service.DATA_FOLDER
    with ExitStack() as locks:
        locks.enter_context(get_process_file_lock(os.path.join(bank_dir, ".bank.lock")))
        if with_work:
            work_dir = os.path.dirname(work_service.WORK_PROFILES_PATH) or work_service.DATA_FOLDER
            locks.enter_context(get_process_file_lock(os.path.join(work_dir, ".work.lock")))

        # Raw reads only: Bank/Work loaders recover journals and rewrite files.
        _, users = _read_snapshot(bank_service.BANK_USERS_PATH)
        if (not valid_target_id(target_id) or users is None
                or bank_account_role(users, target_id) != "customer"):
            yield False, None
            return

        changes = []
        bank_raw, bank_payload = _read_snapshot(bank_service.BANK_SESSIONS_PATH)
        if bank_payload is not None:
            session_records(bank_payload)
            revoked, touched = _drop_bank_sessions(bank_payload, target_id)
            summary.update(bank_sessions_revoked=revoked, browser_links_cleared=touched)
            if revoked or touched:
                changes.append((bank_service.BANK_SESSIONS_PATH, bank_payload, bank_raw))

        if with_work:
            work_raw, work_payload = _read_snapshot(work_service.WORK_SESSIONS_PATH)
            if work_payload is not None:
                _, ledger = _read_snapshot(bank_service.BANK_LEDGER_PATH)
                fingerprint = current_card_fingerprint(ledger or {"accounts": {}}, target_id)
                tokens = worker_session_tokens(
                    work_payload, target_id, users["users"][target_id].get("account_number"), fingerprint,
                )
                for token in tokens:
                    del work_payload["sessions"][token]
                summary["work_sessions_revoked"] = len(tokens)
                if tokens:
                    changes.append((work_service.WORK_SESSIONS_PATH, work_payload, work_raw))

        if not changes:
            yield True, None
            return

        stages = []
        try:
            for path, payload, _ in changes:
                stage = Path(f"{path}.{os.getpid()}.{token_hex(6)}.tmp")
                stages.append(stage)
                write_json_atomic(str(stage), payload)

            def commit():
                replaced = []
                try:
                    for (path, _, original), stage in zip(changes, stages):
                        os.replace(stage, path)
                        replaced.append((path, original))
                except BaseException:
                    # Report a failed commit as "no change": put back whatever was already swapped.
                    for path, original in reversed(replaced):
                        try:
                            write_bytes_atomic(path, original)
                        except OSError as exc:
                            _LOGGER.error("Rollback sesi Control Plane gagal (%s)", type(exc).__name__)
                    raise
                summary["committed"] = True

            yield True, commit
        finally:
            for stage in stages:
                stage.unlink(missing_ok=True)


class BankPaymentReconcileRequests:
    """Accept canonical Tahap 3B operations (`cancel_intent`, `resolve_refund`) and Tahap 3A aliases."""

    def _execute_bank_payment_reconcile(self, body):
        from control_plane import monotonic

        if body.keys() != {"token", "vault_epoch", "bank_payment_elevation_id", "operation", "target_id",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["bank_payment_elevation_id"]
        operation = normalize_bank_reconcile_operation(body["operation"])
        target_id = body["target_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_execution_key(elevation_id)
                or operation is None or not valid_bank_reconcile_target(operation, target_id)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, target_id, BANK_PAYMENT_RECONCILE, epoch, elevation_id, value=operation)

        def prepare():
            if self._prepare_bank_payment_reconcile is None:
                raise RuntimeError("Bank payment reconciliation unavailable")
            return self._prepare_bank_payment_reconcile(operation, target_id)

        return self._execute_prepared_action(execution, token, deadline, prepare)


@contextmanager
def prepare_bank_payment_reconcile(operation, target_id):
    """Stage `bank.payment.reconcile` against `bank_ledger.json` under `.bank.lock` only.

    Reads the raw ledger JSON without invoking Bank loaders or journal recovery, never touches
    `app_billing.json` or `.shop_transaction.json`, and writes through an atomic `<path>.<pid>.<hex>.tmp`
    file so cancellations discard the staged file without modifying the ledger.
    """
    op = normalize_bank_reconcile_operation(operation)
    if op is None:
        raise ValueError("Invalid bank reconciliation operation")
    import bank_service
    from bank_benefits_engine import reverse_purchase_cashback

    bank_dir = os.path.dirname(bank_service.BANK_LEDGER_PATH) or bank_service.DATA_FOLDER
    with get_process_file_lock(os.path.join(bank_dir, ".bank.lock")):
        if not valid_bank_reconcile_target(op, target_id):
            yield False, None
            return
        _, ledger = _read_snapshot(bank_service.BANK_LEDGER_PATH)
        if ledger is None:
            yield False, None
            return
        if not isinstance(ledger.get("accounts"), dict):
            raise ValueError("Invalid Bank ledger")

        if op == BANK_RECONCILE_OP_CANCEL_INTENT:
            intents = ledger.get("payment_intents", {})
            if not isinstance(intents, dict):
                raise ValueError("Invalid Bank payment intents")
            intent = intents.get(target_id)
            if (not isinstance(intent, dict) or intent.get("intent_id", target_id) != target_id
                    or intent.get("status") != "pending"):
                yield False, None
                return
            intent["status"] = "cancelled"
            payer_raw = intent.get("payer_username")
            if type(payer_raw) is str:
                payer_acc = ledger["accounts"].get(payer_raw)
                if isinstance(payer_acc, dict):
                    bank_service._mark_otp_status_unlocked(payer_acc, intent.get("otp_id"), "expired")
        else:
            payments = ledger.get("payments", [])
            if not isinstance(payments, list):
                raise ValueError("Invalid Bank payments")
            target = next((
                p for p in payments if isinstance(p, dict) and p.get("payment_id") == target_id
            ), None)
            if (target is None or target.get("status") != "SETTLED"
                    or target.get("needs_reconciliation") is not True):
                yield False, None
                return
            payer_raw = target.get("payer_username")
            merchant_raw = target.get("merchant_username")
            if type(payer_raw) is not str or not payer_raw.strip() or type(merchant_raw) is not str or not merchant_raw.strip():
                yield False, None
                return
            payer_uname = bank_service._normalize_username(payer_raw)
            merchant_uname = bank_service._normalize_username(merchant_raw)
            if (not isinstance(ledger["accounts"].get(payer_uname), dict)
                    or not isinstance(ledger["accounts"].get(merchant_uname), dict)):
                yield False, None
                return

            merchant_amt = target.get("merchant_amount_rp", target.get("net_merchant_rp", 0))
            tax = target.get("tax_rp", 0)
            total_charged = target.get(
                "total_charged_rp",
                target.get("gross_amount_rp",
                           merchant_amt + tax if type(merchant_amt) is int and type(tax) is int else -1),
            )
            if (type(merchant_amt) is not int or merchant_amt < 0
                    or type(tax) is not int or tax < 0
                    or type(total_charged) is not int or total_charged < 0):
                yield False, None
                return

            if not isinstance(ledger.get("admin_audit_log", []), list):
                raise ValueError("Invalid Bank admin audit log")

            merchant_acc, _ = bank_service._ensure_account_unlocked(ledger, merchant_uname)
            payer_acc, _ = bank_service._ensure_account_unlocked(ledger, payer_uname)

            merchant_bal = int(merchant_acc.get("balance_rp", 0))
            payer_bal = int(payer_acc.get("balance_rp", 0))
            applied_cb = (
                payer_acc.get("benefit_usage", {})
                .get("applied_benefits", {})
                .get(f"cashback:{target_id}")
            )
            expected_cb_rp = (
                max(0, int(applied_cb.get("cashback_rp", 0)))
                if isinstance(applied_cb, dict) and applied_cb.get("status") == "APPLIED"
                else 0
            )
            if tax > 0 or expected_cb_rp > 0:
                treasury = ledger.get("treasury")
                if (not isinstance(treasury, dict)
                        or not isinstance(treasury.get("mutations", []), list)
                        or not isinstance(treasury.get("totals_by_type", {}), dict)):
                    raise ValueError("Invalid Bank treasury")
            treasury_bal = int(ledger.get("treasury", {}).get("balance_rp", 0)) if isinstance(ledger.get("treasury"), dict) else 0
            treasury_after_cb = treasury_bal + expected_cb_rp
            payer_projected_before_cb = (
                payer_bal
                - (merchant_amt if payer_uname == merchant_uname else 0)
                + total_charged
            )

            if ((merchant_amt > 0 and merchant_bal < merchant_amt)
                    or (tax > 0 and treasury_after_cb < tax)
                    or (expected_cb_rp > 0 and payer_projected_before_cb < expected_cb_rp)):
                yield False, None
                return

            rec = target.get("refund_reconciliation")
            rec_reason = rec.get("reason") if isinstance(rec, dict) else None
            clean_reason = (
                (rec_reason.strip() if type(rec_reason) is str and rec_reason.strip()
                 else "Rekonsiliasi refund Control Plane")[:80]
            )

            merchant_acc["balance_rp"] = merchant_bal - merchant_amt
            bank_service._append_mutation(merchant_acc, "REFUND_OUT", f"Reversal {target_id}: {clean_reason}", -merchant_amt)

            payer_acc["balance_rp"] = int(payer_acc.get("balance_rp", 0)) + total_charged
            bank_service._append_mutation(payer_acc, "REFUND", f"Refund {target_id}: {clean_reason}", total_charged)

            rev_ok, rev_cb_rp, _ = reverse_purchase_cashback(payer_acc, target_id, clean_reason)
            if rev_ok and rev_cb_rp > 0:
                payer_acc["balance_rp"] = int(payer_acc.get("balance_rp", 0)) - rev_cb_rp
                bank_service._append_mutation(
                    payer_acc, "CASHBACK_REVERSAL", f"Pembatalan cashback {target_id}: {clean_reason}", -rev_cb_rp,
                )
                ledger["treasury"].setdefault("mutations", [])
                ledger["treasury"].setdefault("totals_by_type", {})
                bank_service._append_treasury_mutation(
                    ledger, "CASHBACK_REVERSAL", f"Pengembalian promo cashback {target_id}: {clean_reason}", rev_cb_rp,
                )
                ledger["promo_cashback_total_rp"] = max(0, int(ledger.get("promo_cashback_total_rp", 0)) - rev_cb_rp)
                target["cashback_reversed_rp"] = int(rev_cb_rp)

            if tax > 0:
                ledger["treasury"].setdefault("mutations", [])
                ledger["treasury"].setdefault("totals_by_type", {})
                bank_service._append_treasury_mutation(
                    ledger, "REFUND_PAJAK", f"Reversal pajak {target_id}: {clean_reason}", -tax,
                )

            tcfg = ledger.get("tier_config")
            bank_service._eval_customer_tier(payer_acc, tier_config=tcfg)
            bank_service._eval_customer_tier(merchant_acc, tier_config=tcfg)

            refunded_at = datetime.now().isoformat(timespec="seconds")
            target["status"] = "REFUNDED"
            target["refund_reason"] = clean_reason
            target["refunded_at"] = refunded_at
            target["needs_reconciliation"] = False
            if isinstance(target.get("refund_reconciliation"), dict):
                target["refund_reconciliation"]["reconciled_at"] = refunded_at

            bank_service._append_admin_audit_unlocked(ledger, {
                "action": "REFUND_RECONCILED",
                "admin": "Control Plane",
                "target_username": merchant_uname,
                "old_tier": "-",
                "new_tier": "-",
                "mode": "RECONCILIATION",
                "expires_at": None,
                "reason": f"Rekonsiliasi refund {target_id} selesai"[:120],
            })

        stage = Path(f"{bank_service.BANK_LEDGER_PATH}.{os.getpid()}.{token_hex(6)}.tmp")
        try:
            write_json_atomic(str(stage), ledger)
            yield True, lambda: os.replace(stage, bank_service.BANK_LEDGER_PATH)
        finally:
            stage.unlink(missing_ok=True)


class BankBalanceAdjustRequests:
    """Enforce the Tahap 4B safe balance limit on the paired Vault bridge."""

    def _execute_bank_balance_adjust(self, body):
        from control_plane import monotonic

        if body.keys() != {"token", "vault_epoch", "bank_balance_elevation_id", "target_id", "direction",
                           "amount_rp", "reason", "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["bank_balance_elevation_id"]
        target_id, direction = body["target_id"], body["direction"]
        amount_rp, reason_raw = body["amount_rp"], body["reason"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        reason_clean = normalize_bank_balance_adjust_reason(reason_raw)
        if (type(epoch) is not int or not valid_execution_key(elevation_id)
                or not valid_target_id(target_id)
                or not valid_bank_balance_adjust_direction(direction)
                or not valid_bank_balance_adjust_amount(amount_rp)
                or reason_clean is None
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        reason_hash = sha256(reason_clean.encode("utf-8")).hexdigest()
        execution = Execution(
            key, target_id, BANK_BALANCE_ADJUST, epoch, elevation_id,
            value=(direction, amount_rp, reason_hash),
        )

        def prepare():
            if self._prepare_bank_balance_adjust is None:
                raise RuntimeError("Bank balance adjustment unavailable")
            return self._prepare_bank_balance_adjust(target_id, direction, amount_rp, reason_clean)

        return self._execute_prepared_action(execution, token, deadline, prepare)


@contextmanager
def prepare_bank_balance_adjust(target_id, direction, amount_rp, reason):
    """Stage a journal-based `bank.balance.adjust` in `bank_ledger.json` under `.bank.lock` only.

    Reads raw JSON without invoking Bank loaders or journal recovery, never modifies
    `promo_cashback_total_rp`, `payment_intents`, `payments`, `app_billing.json`,
    `.shop_transaction.json`, or `bank_users.json`, and writes through an atomic
    `<path>.<pid>.<hex>.tmp` file so cancellations discard the temp file without altering the ledger.
    """
    if not valid_bank_balance_adjust_direction(direction):
        raise ValueError("Invalid bank balance adjustment direction")
    if not valid_bank_balance_adjust_amount(amount_rp):
        raise ValueError("Invalid bank balance adjustment amount")
    reason_clean = normalize_bank_balance_adjust_reason(reason)
    if reason_clean is None:
        raise ValueError("Invalid bank balance adjustment reason")
    import bank_service

    bank_dir = os.path.dirname(bank_service.BANK_LEDGER_PATH) or bank_service.DATA_FOLDER
    with get_process_file_lock(os.path.join(bank_dir, ".bank.lock")):
        if not valid_target_id(target_id):
            yield False, None
            return
        _, users = _read_snapshot(bank_service.BANK_USERS_PATH)
        if users is None or bank_account_role(users, target_id) != "customer":
            yield False, None
            return
        _, ledger = _read_snapshot(bank_service.BANK_LEDGER_PATH)
        if ledger is None:
            yield False, None
            return
        accounts = ledger.get("accounts")
        if not isinstance(accounts, dict):
            raise ValueError("Invalid Bank ledger")
        account = accounts.get(target_id)
        if account is None:
            yield False, None
            return
        if not isinstance(account, dict):
            raise ValueError("Invalid Bank account")
        balance_before = account.get("balance_rp")
        if type(balance_before) is not int or balance_before < 0:
            raise ValueError("Invalid Bank account balance")
        if not isinstance(account.get("mutations", []), list):
            raise ValueError("Invalid Bank account mutations")
        treasury = ledger.get("treasury")
        if (not isinstance(treasury, dict)
                or type(treasury.get("balance_rp", 0)) is not int
                or not isinstance(treasury.get("mutations", []), list)
                or not isinstance(treasury.get("totals_by_type", {}), dict)):
            raise ValueError("Invalid Bank treasury")
        if not isinstance(ledger.get("admin_audit_log", []), list):
            raise ValueError("Invalid Bank admin audit log")

        treasury_balance = treasury.get("balance_rp", 0)
        if direction == BANK_BALANCE_ADJUST_CREDIT and treasury_balance < amount_rp:
            yield False, None
            return
        if direction == BANK_BALANCE_ADJUST_DEBIT and balance_before < amount_rp:
            yield False, None
            return

        raw_ts = account.get("tier_state")
        old_tier = (
            raw_ts.get("current_tier")
            if isinstance(raw_ts, dict) and raw_ts.get("current_tier") in _BANK_ADJUST_TIERS
            else "-"
        )
        account, _ = bank_service._ensure_account_unlocked(ledger, target_id)
        treasury.setdefault("balance_rp", 0)
        treasury.setdefault("mutations", [])
        treasury.setdefault("totals_by_type", {})

        if direction == BANK_BALANCE_ADJUST_CREDIT:
            delta = amount_rp
            acc_tx_type = "ADJUSTMENT_CREDIT"
            acc_desc = f"Penyesuaian saldo masuk (Control Plane): {reason_clean}"
            tr_tx_type = "ADJUSTMENT_CREDIT_CONTRA"
            tr_desc = f"Lawan penyesuaian saldo masuk {target_id} (Control Plane): {reason_clean}"
            audit_action = "BALANCE_ADJUST_CREDIT"
            audit_mode = "CREDIT"
        else:
            delta = -amount_rp
            acc_tx_type = "ADJUSTMENT_DEBIT"
            acc_desc = f"Penyesuaian saldo keluar (Control Plane): {reason_clean}"
            tr_tx_type = "ADJUSTMENT_DEBIT_CONTRA"
            tr_desc = f"Lawan penyesuaian saldo keluar {target_id} (Control Plane): {reason_clean}"
            audit_action = "BALANCE_ADJUST_DEBIT"
            audit_mode = "DEBIT"

        balance_after = balance_before + delta
        account["balance_rp"] = balance_after
        acc_mut = bank_service._append_mutation(account, acc_tx_type, acc_desc, delta)
        treasury_mut = bank_service._append_treasury_mutation(ledger, tr_tx_type, tr_desc, -delta)

        eval_res = bank_service._eval_customer_tier(account, tier_config=ledger.get("tier_config"))
        new_tier = eval_res["tier_id"]

        bank_service._append_admin_audit_unlocked(ledger, {
            "action": audit_action,
            "admin": "Control Plane",
            "target_username": target_id,
            "old_tier": old_tier,
            "new_tier": new_tier,
            "mode": audit_mode,
            "expires_at": None,
            "reason": reason_clean,
            "direction": direction,
            "amount_rp": amount_rp,
            "balance_before_rp": balance_before,
            "balance_after_rp": balance_after,
            "mutation_id": acc_mut["id"],
            "treasury_mutation_id": treasury_mut["id"],
        })

        stage = Path(f"{bank_service.BANK_LEDGER_PATH}.{os.getpid()}.{token_hex(6)}.tmp")
        try:
            write_json_atomic(str(stage), ledger)
            yield True, lambda: os.replace(stage, bank_service.BANK_LEDGER_PATH)
        finally:
            stage.unlink(missing_ok=True)


class WorkSessionRevokeRequests:
    """Accept Tahap 1A `/work` session revocation payloads on the paired Vault bridge."""

    def _execute_work_session_revoke(self, body):
        from control_plane import monotonic

        if body.keys() != {"token", "vault_epoch", "work_session_elevation_id", "target_id",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["work_session_elevation_id"]
        target_id = body["target_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_execution_key(elevation_id)
                or not valid_target_id(target_id)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(
            key, target_id, WORK_SESSION_REVOKE, epoch, elevation_id, value=WORK_SESSION_ROLE_WORKER,
        )

        def prepare():
            if self._prepare_work_session_revoke is None:
                raise RuntimeError("Work session revocation unavailable")
            return self._prepare_work_session_revoke(WORK_SESSION_ROLE_WORKER, target_id)

        return self._execute_prepared_action(execution, token, deadline, prepare)

    def _execute_work_admin_session_revoke(self, body):
        from control_plane import monotonic

        if body.keys() != {"token", "vault_epoch", "target_id", "confirmation",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, target_id = body["token"], body["vault_epoch"], body["target_id"]
        confirmation = body["confirmation"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_target_id(target_id)
                or not valid_work_admin_session_revoke_confirmation(confirmation)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(
            key, target_id, WORK_ADMIN_SESSION_REVOKE, epoch, value=WORK_SESSION_ROLE_ADMIN,
        )

        def prepare():
            if self._prepare_work_session_revoke is None:
                raise RuntimeError("Work session revocation unavailable")
            return self._prepare_work_session_revoke(WORK_SESSION_ROLE_ADMIN, target_id)

        return self._execute_prepared_action(execution, token, deadline, prepare)


@contextmanager
def prepare_work_session_revoke(role, target_id, *, summary=None):
    """Stage `/work` session revocation in `work_sessions.json` under `.work.lock` only.

    Never acquires `.bank.lock`, never calls Work/Bank loaders or `.shop_transaction.json` recovery,
    never touches `bank_sessions.json`, `bank_ledger.json`, or `work_users.json`, and writes through
    an atomic `<path>.<pid>.<hex>.tmp` file so cancellations discard the temp file without altering
    the original store.

    `summary`, when given, receives only numeric/boolean fields: `sessions_revoked` and `committed`.
    """
    if type(role) is not str or role not in WORK_SESSION_ROLES:
        raise ValueError("Invalid work session revocation role")
    import work_service

    summary = {} if summary is None else summary
    summary.update(sessions_revoked=0, committed=False)
    work_dir = os.path.dirname(work_service.WORK_PROFILES_PATH) or work_service.DATA_FOLDER
    with get_process_file_lock(os.path.join(work_dir, ".work.lock")):
        if not valid_target_id(target_id):
            yield False, None
            return

        if role == WORK_SESSION_ROLE_WORKER:
            _, profiles_data = _read_snapshot(work_service.WORK_PROFILES_PATH)
            if profiles_data is not None:
                profiles = profiles_data.get("profiles")
                if not isinstance(profiles, dict) or any(not isinstance(rec, dict) for rec in profiles.values()):
                    raise ValueError("Invalid Work profiles")
                in_profiles = target_id in profiles
            else:
                in_profiles = False
            _, sessions_data = _read_snapshot(work_service.WORK_SESSIONS_PATH)
            if sessions_data is not None:
                work_session_records(sessions_data)
                tokens = work_worker_session_tokens(sessions_data, target_id)
            else:
                tokens = []
            if not in_profiles and not tokens:
                yield False, None
                return
        else:
            _, users_data = _read_snapshot(work_service.WORK_USERS_PATH)
            if users_data is None:
                yield False, None
                return
            users = users_data.get("users")
            if not isinstance(users, dict) or any(not isinstance(rec, dict) for rec in users.values()):
                raise ValueError("Invalid Work users")
            record = users.get(target_id)
            if not isinstance(record, dict) or record.get("role") != WORK_SESSION_ROLE_ADMIN:
                yield False, None
                return
            _, sessions_data = _read_snapshot(work_service.WORK_SESSIONS_PATH)
            if sessions_data is not None:
                work_session_records(sessions_data)
                tokens = work_admin_session_tokens(sessions_data, target_id)
            else:
                tokens = []

        if not tokens:
            yield True, None
            return

        for token in tokens:
            del sessions_data["sessions"][token]
        summary["sessions_revoked"] = len(tokens)

        stage = Path(f"{work_service.WORK_SESSIONS_PATH}.{os.getpid()}.{token_hex(6)}.tmp")
        try:
            write_json_atomic(str(stage), sessions_data)

            def commit():
                os.replace(stage, work_service.WORK_SESSIONS_PATH)
                summary["committed"] = True

            yield True, commit
        finally:
            stage.unlink(missing_ok=True)


class WorkShopRecoverRequests:
    """Install the storage adapter for the existing Stage 3A request handler."""

    def __init__(self, **kwargs):
        kwargs.setdefault("prepare_work_shop_recover", prepare_work_shop_recover)
        super().__init__(**kwargs)


@contextmanager
def prepare_work_shop_recover(target_id, *, summary=None):
    """Stage the Shop rollback under Bank then Work locks for the Vault's final live check.

    An optional summary receives a boolean `committed` flag.
    """
    summary = {} if summary is None else summary
    summary["committed"] = False
    if type(target_id) is not str or not (
        target_id == WORK_SHOP_JOURNAL_TARGET
        or (target_id.startswith("SHOP-") and valid_execution_key(target_id[5:]))
    ):
        yield False, None
        return

    bank_path = Path(dev_vault.BANK_LEDGER_PATH)
    work_path = Path(dev_vault.WORK_PROFILES_PATH)
    journal_path = bank_path.with_name(JOURNAL_NAME)
    with ExitStack() as stack:
        stack.enter_context(get_process_file_lock(str(bank_path.with_name(".bank.lock"))))
        stack.enter_context(get_process_file_lock(str(work_path.with_name(".work.lock"))))

        try:
            journal_original, journal = _read_snapshot(journal_path)
        except (ValueError, RecursionError):
            raise ValueError("Invalid Shop journal") from None
        if journal is None or work_shop_journal_phase(journal) != "pending":
            yield False, None
            return

        bank_before, work_before = decode_work_shop_snapshots(journal)
        transaction_id = journal.get("transaction_id")
        if not isinstance(transaction_id, str) or not transaction_id:
            raise ValueError("Missing Shop transaction ID")
        if target_id != WORK_SHOP_JOURNAL_TARGET and target_id != transaction_id:
            yield False, None
            return

        rolled_back = {"version": 1, "transaction_id": transaction_id, "phase": "rolled_back"}
        journal_after = json.dumps(rolled_back, ensure_ascii=False, indent=2).encode("utf-8")
        originals = {journal_path: journal_original}
        for path in (bank_path, work_path):
            try:
                originals[path] = path.read_bytes()
            except FileNotFoundError:
                originals[path] = None

        stages = []
        for path, raw in ((bank_path, bank_before), (work_path, work_before), (journal_path, journal_after)):
            stage = Path(f"{path}.{os.getpid()}.{token_hex(6)}.tmp")
            with stage.open("xb") as stream:
                stack.callback(stage.unlink, missing_ok=True)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            stages.append((stage, path))

        def write():
            replaced = []
            try:
                # Keep the pending journal in place until both ledgers have been restored.
                for stage, path in stages:
                    os.replace(stage, path)
                    replaced.append(path)
            except BaseException:
                for path in reversed(replaced):
                    try:
                        original = originals[path]
                        if original is None:
                            path.unlink()
                        else:
                            write_bytes_atomic(path, original)
                    except OSError as exc:
                        _LOGGER.error("Rollback Shop Control Plane gagal (%s)", type(exc).__name__)
                raise
            summary["committed"] = True

        yield True, write


def valid_work_coin_adjust_amount(amount_coin):
    return type(amount_coin) is int and 1 <= amount_coin <= MAX_WORK_COIN_ADJUST_AMOUNT


class WorkCoinAdjustRequests:
    """Apply the storage limit before the Stage 4A authority processes a request."""

    def _execute_work_coin_adjust(self, body):
        if not valid_work_coin_adjust_amount(body.get("amount_coin")):
            return {"ok": False}
        return super()._execute_work_coin_adjust(body)


@contextmanager
def prepare_work_coin_adjust(target_id, direction, amount_coin, reason):
    """Stage a Coin adjustment under the Bank and Work locks for the Vault's final check."""
    if type(direction) is not str or direction not in ("credit", "debit"):
        raise ValueError("Invalid Work Coin direction")
    if not valid_work_coin_adjust_amount(amount_coin):
        raise ValueError("Invalid Work Coin amount")
    note = reason.strip() if type(reason) is str else ""
    if not 1 <= len(note) <= 200 or not note.isprintable():
        raise ValueError("Invalid Work Coin reason")
    if not valid_target_id(target_id):
        yield False, None
        return

    import work_service

    bank_path = Path(dev_vault.BANK_LEDGER_PATH)
    work_path = Path(dev_vault.WORK_PROFILES_PATH)
    with ExitStack() as stack:
        stack.enter_context(get_process_file_lock(str(bank_path.with_name(".bank.lock"))))
        stack.enter_context(get_process_file_lock(str(work_path.with_name(".work.lock"))))
        if work_shop_journal_pending(bank_path.with_name(JOURNAL_NAME)):
            raise ValueError("Unresolved Shop journal")
        store = _read_object(work_path)
        if store is None:
            yield False, None
            return
        profiles = store.get("profiles")
        if not isinstance(profiles, dict) or any(not isinstance(profile, dict) for profile in profiles.values()):
            raise ValueError("Invalid Work profiles")
        profile = profiles.get(target_id)
        if profile is None:
            yield False, None
            return
        before = profile.get("celeste_coin")
        if type(before) is not int or before < 0:
            raise ValueError("Invalid Work Coin balance")
        delta = amount_coin if direction == "credit" else -amount_coin
        after = before + delta
        if after < 0:
            yield False, None
            return

        activity = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "category": "admin_adjust", "title": "Penyesuaian saldo oleh admin",
            "net_coin": delta, "xp": 0, "admin_username": "Control Plane", "reason": note,
            "balance_before_coin": before, "balance_after_coin": after,
        }
        profile["celeste_coin"] = after
        recent = profile.setdefault("recent_activity", [])
        recent.insert(0, activity)
        del recent[work_service.MAX_RECENT_ACTIVITY:]
        store.setdefault("audit_log", [])
        work_service._append_audit(store, {**activity, "worker": target_id})
        work_service._add_inbox_message_unlocked(
            store, target_id, "Penyesuaian Saldo Celeste Coin",
            f"{format(delta, '+,d').replace(',', '.')} Coin\nAlasan: {note}\n"
            f"Saldo: {format(before, ',d').replace(',', '.')} → {format(after, ',d').replace(',', '.')} Coin",
            "coin_adjust", "Control Plane",
        )

        stage = Path(f"{work_path}.{os.getpid()}.{token_hex(6)}.tmp")
        with stage.open("x", encoding="utf-8", newline="\n") as stream:
            stack.callback(stage.unlink, missing_ok=True)
            json.dump(store, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        yield True, lambda: os.replace(stage, work_path)


class WorkEconomyPolicyRequests:
    """Install the storage adapter for the Stage 5A Sovereign request handler."""

    def __init__(self, **kwargs):
        kwargs.setdefault("prepare_work_economy_policy", prepare_work_economy_policy)
        super().__init__(**kwargs)


_WORK_ECONOMY_POLICY_BACKUP_KEEP = 8


def _prune_work_economy_policy_backups(path: Path, keep: int = _WORK_ECONOMY_POLICY_BACKUP_KEEP) -> int:
    backups = []
    for candidate in path.parent.glob(f"{path.name}.pre-policy-*.bak"):
        try:
            backups.append((candidate.stat().st_mtime_ns, candidate.name, candidate))
        except OSError:
            continue
    backups.sort()
    removed = 0
    for _, _, candidate in backups[:-keep] if keep > 0 else backups:
        try:
            candidate.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


@contextmanager
def prepare_work_economy_policy(policy):
    """Stage an override under the Work lock and hand the Vault an atomic commit callback."""
    validate_work_economy_policy(policy)
    path = Path(dev_vault.WORK_PROFILES_PATH).with_name(WORK_ECONOMY_OVERRIDES_NAME)
    with ExitStack() as stack:
        stack.enter_context(get_process_file_lock(str(path.with_name(".work.lock"))))
        original, previous = _read_snapshot(path)
        previous_version = 0 if previous is None else parse_work_economy_override(previous)[1]
        now = datetime.now(timezone.utc)
        payload = {
            "version": WORK_ECONOMY_OVERRIDE_VERSION, "policy_version": previous_version + 1,
            "updated_at": now.isoformat(), "updated_by": "Control Plane", **policy,
        }
        stage = Path(f"{path}.{os.getpid()}.{token_hex(6)}.tmp")
        with stage.open("x", encoding="utf-8", newline="\n") as stream:
            stack.callback(stage.unlink, missing_ok=True)
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())

        with ExitStack() as rollback_backup:
            if original is not None:
                stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
                backup = Path(f"{path}.pre-policy-{stamp}-{token_hex(4)}.bak")
                with backup.open("xb") as stream:
                    rollback_backup.callback(backup.unlink, missing_ok=True)
                    stream.write(original)
                    stream.flush()
                    os.fsync(stream.fileno())

            def write():
                atomic_replace_with_retry(str(stage), str(path))
                rollback_backup.pop_all()
                _prune_work_economy_policy_backups(path)

            yield True, write
