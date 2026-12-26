"""RAM-only Control Plane authority for the paired standalone Vault."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import logging
import re
from math import ceil
from secrets import token_hex, token_urlsafe
from threading import Event, Lock, RLock
from time import monotonic
from uuid import UUID, uuid4

import dev_vault
from file_lock import get_process_file_lock
from numeric_input import parse_whole_number


OBSERVER = "Observer"
OPERATOR = "Operator"
SOVEREIGN = "Sovereign"
STATUS_READ = "control.status.read"
BANK_BLOCK = "bank.account.block"
BANK_UNBLOCK = "bank.account.unblock"
BANK_SESSION_REVOKE = "bank.session.revoke"
BANK_SESSION_SCOPE_BANK_ONLY = "bank_only"
BANK_SESSION_SCOPE_BANK_AND_WORK = "bank_and_work"
BANK_SESSION_REVOKE_SCOPES = (BANK_SESSION_SCOPE_BANK_ONLY, BANK_SESSION_SCOPE_BANK_AND_WORK)
BANK_PAYMENT_RECONCILE = "bank.payment.reconcile"
BANK_PAYMENT_RECONCILE_OP_REFUND = "reconcile_refund"
BANK_PAYMENT_RECONCILE_OP_CANCEL_INTENT = "cancel_pending_intent"
BANK_PAYMENT_RECONCILE_OPERATIONS = (BANK_PAYMENT_RECONCILE_OP_REFUND, BANK_PAYMENT_RECONCILE_OP_CANCEL_INTENT)
BANK_BALANCE_ADJUST = "bank.balance.adjust"
BANK_BALANCE_ADJUST_CREDIT = "credit"
BANK_BALANCE_ADJUST_DEBIT = "debit"
BANK_BALANCE_ADJUST_DIRECTIONS = (BANK_BALANCE_ADJUST_CREDIT, BANK_BALANCE_ADJUST_DEBIT)
MAX_BANK_BALANCE_ADJUST_RP = (1 << 53) - 1
MAX_BANK_BALANCE_ADJUST_REASON_LENGTH = 200
WORK_SUSPEND = "work.worker.suspend"
WORK_RESTORE = "work.worker.restore"
WORK_SESSION_REVOKE = "work.session.revoke"
WORK_ADMIN_SESSION_REVOKE = "work.admin.session.revoke"
WORK_SHOP_RECOVER = "work.shop.recover"
WORK_COIN_ADJUST = "work.coin.adjust"
WORK_ECONOMY_POLICY = "work.economy.policy"
WORK_ECONOMY_POLICY_CONFIRMATION = "UPDATE WORK ECONOMY"
_WORK_ECONOMY_POLICY_RANGES = {
    "idr_per_coin": (100, 100_000),
    "cashout_fee_pct": (0, 50),
    "min_cashout_coin": (1, 100_000),
    "daily_cap_coin": (1, 10_000),
    "daily_cashout_cap_coin": (0, 1_000_000),
    "topup_spread_pct": (0, 50),
}
MAX_WORK_COIN_ADJUST_AMOUNT = (1 << 53) - 1
WORK_SESSION_ROLE_WORKER = "worker"
WORK_SESSION_ROLE_ADMIN = "work_admin"
WORK_SESSION_ROLES = (WORK_SESSION_ROLE_WORKER, WORK_SESSION_ROLE_ADMIN)
WORK_ADMIN_SESSION_REVOKE_CONFIRMATION = "REVOKE WORK ADMIN"
APP_SUSPEND = "app.account.suspend"
APP_RESTORE = "app.account.restore"
APP_REVOKE = "app.session.revoke"
APP_BILLING_RECONCILE = "app.billing.reconcile"
APP_CREDIT_OVERRIDE = "app.credit.override"
APP_SUBSCRIPTION_OVERRIDE = "app.subscription.override"
APP_OVERRIDE_CAPABILITIES = (APP_CREDIT_OVERRIDE, APP_SUBSCRIPTION_OVERRIDE)
APP_CAPABILITIES = (APP_SUSPEND, APP_RESTORE, APP_REVOKE)
OPERATOR_ACTION_CAPABILITIES = (BANK_BLOCK, BANK_UNBLOCK, WORK_SUSPEND, WORK_RESTORE)
ACTION_CAPABILITIES = (*OPERATOR_ACTION_CAPABILITIES, *APP_CAPABILITIES)
FREEZE_ENABLE = "system.freeze.enable"
FREEZE_DISABLE = "system.freeze.disable"
FREEZE_CAPABILITIES = (FREEZE_ENABLE, FREEZE_DISABLE)
APP_FREEZE_ENABLE = "app.freeze.enable"
APP_FREEZE_DISABLE = "app.freeze.disable"
APP_FREEZE_CAPABILITIES = (APP_FREEZE_ENABLE, APP_FREEZE_DISABLE)
BANK_FREEZE_ENABLE = "bank.freeze.enable"
BANK_FREEZE_DISABLE = "bank.freeze.disable"
BANK_FREEZE_CAPABILITIES = (BANK_FREEZE_ENABLE, BANK_FREEZE_DISABLE)
BANK_FREEZE_STATE_NORMAL = "normal"
BANK_FREEZE_STATE_WEB_ONLY = "web_only"
BANK_FREEZE_STATE_FULL = "full"
BANK_FREEZE_STATES = (BANK_FREEZE_STATE_NORMAL, BANK_FREEZE_STATE_WEB_ONLY, BANK_FREEZE_STATE_FULL)
BANK_FREEZE_ACTIVE_MODES = (BANK_FREEZE_STATE_WEB_ONLY, BANK_FREEZE_STATE_FULL)
BANK_FREEZE_CONFIRMATIONS = {
    (BANK_FREEZE_ENABLE, BANK_FREEZE_STATE_WEB_ONLY): "FREEZE BANK WEB",
    (BANK_FREEZE_ENABLE, BANK_FREEZE_STATE_FULL): "FREEZE BANK FULL",
    (BANK_FREEZE_DISABLE, BANK_FREEZE_STATE_NORMAL): "UNFREEZE BANK",
}
WORK_FREEZE_ENABLE = "work.freeze.enable"
WORK_FREEZE_DISABLE = "work.freeze.disable"
WORK_FREEZE_CAPABILITIES = (WORK_FREEZE_ENABLE, WORK_FREEZE_DISABLE)
WORK_FREEZE_CONFIRMATIONS = {
    WORK_FREEZE_ENABLE: "FREEZE WORK",
    WORK_FREEZE_DISABLE: "UNFREEZE WORK",
}
_GLOBAL_AND_APP_FREEZE_CAPABILITIES = FREEZE_CAPABILITIES + APP_FREEZE_CAPABILITIES
_FREEZE_ACTION_CAPABILITIES = (
    _GLOBAL_AND_APP_FREEZE_CAPABILITIES + BANK_FREEZE_CAPABILITIES + WORK_FREEZE_CAPABILITIES
)
BUNDLE_CAPABILITIES = {
    OBSERVER: (STATUS_READ,),
    OPERATOR: (STATUS_READ, *OPERATOR_ACTION_CAPABILITIES),
    SOVEREIGN: (STATUS_READ, *_FREEZE_ACTION_CAPABILITIES, WORK_ADMIN_SESSION_REVOKE, WORK_ECONOMY_POLICY),
}
STEP_UP_CAPABILITIES = {OPERATOR: APP_CAPABILITIES}
APP_ELEVATION_SECONDS = 300
BILLING_ELEVATION_SECONDS = 120
APP_OVERRIDE_ELEVATION_SECONDS = 120
BANK_SESSION_ELEVATION_SECONDS = 120
BANK_PAYMENT_ELEVATION_SECONDS = 120
BANK_BALANCE_ADJUST_ELEVATION_SECONDS = 120
WORK_SESSION_ELEVATION_SECONDS = 120
WORK_SHOP_ELEVATION_SECONDS = 120
WORK_COIN_ELEVATION_SECONDS = 120
DEFAULT_TTL_MINUTES = 15
REQUEST_SECONDS = 300
REDEMPTION_SECONDS = 60
MAX_REQUESTS = 256
MAX_SESSION_EXECUTIONS = 128
ACTION_COMMIT_SECONDS = 1.0
_EXECUTION_KEY = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_TRIAL_CHECKOUT_ID = re.compile(r"CHK-[0-9A-F]{8}")
_BANK_PAYMENT_ID = re.compile(r"BPAY-[0-9]{14}-[0-9A-F]{4}")
_BANK_INTENT_ID = re.compile(r"BPI-[0-9A-F]{8}")
_APP_ACCESS = "app_access"
_BILLING_RECONCILE = "billing_reconcile"
_BANK_SESSION_REVOKE = "bank_session_revoke"
_BANK_PAYMENT_RECONCILE = "bank_payment_reconcile"
_BANK_BALANCE_ADJUST = "bank_balance_adjust"
_WORK_SESSION_REVOKE = "work_session_revoke"
_WORK_SHOP_RECOVER = "work_shop_recover"
_WORK_COIN_ADJUST = "work_coin_adjust"
_ELEVATION_SCOPES = (
    _APP_ACCESS, _BILLING_RECONCILE, *APP_OVERRIDE_CAPABILITIES,
    _BANK_SESSION_REVOKE, _BANK_PAYMENT_RECONCILE, _BANK_BALANCE_ADJUST, _WORK_SESSION_REVOKE,
    _WORK_SHOP_RECOVER, _WORK_COIN_ADJUST,
)
_ACTION_ELEVATION_SCOPES = {
    **dict.fromkeys(APP_CAPABILITIES, _APP_ACCESS),
    APP_BILLING_RECONCILE: _BILLING_RECONCILE,
    **{capability: capability for capability in APP_OVERRIDE_CAPABILITIES},
    BANK_SESSION_REVOKE: _BANK_SESSION_REVOKE,
    BANK_PAYMENT_RECONCILE: _BANK_PAYMENT_RECONCILE,
    BANK_BALANCE_ADJUST: _BANK_BALANCE_ADJUST,
    WORK_SESSION_REVOKE: _WORK_SESSION_REVOKE,
    WORK_SHOP_RECOVER: _WORK_SHOP_RECOVER,
    WORK_COIN_ADJUST: _WORK_COIN_ADJUST,
}
_ELEVATION_ID_FIELDS = {
    _APP_ACCESS: "app_elevation_id",
    _BILLING_RECONCILE: "billing_elevation_id",
    **dict.fromkeys(APP_OVERRIDE_CAPABILITIES, "override_elevation_id"),
    _BANK_SESSION_REVOKE: "bank_session_elevation_id",
    _BANK_PAYMENT_RECONCILE: "bank_payment_elevation_id",
    _BANK_BALANCE_ADJUST: "bank_balance_elevation_id",
    _WORK_SESSION_REVOKE: "work_session_elevation_id",
    _WORK_SHOP_RECOVER: "work_shop_elevation_id",
    _WORK_COIN_ADJUST: "work_coin_elevation_id",
}
_LOGGER = logging.getLogger(__name__)


def validate_ttl_minutes(value: object) -> int:
    if type(value) is not int and not (type(value) is str and re.fullmatch(r"[0-9]{2}", value)):
        raise ValueError("Control Plane TTL must be a whole number from 15 to 30")
    minutes = parse_whole_number(value)
    if not 15 <= minutes <= 30:
        raise ValueError("Control Plane TTL must be a whole number from 15 to 30")
    return minutes


def _digest(value: object) -> bytes:
    if type(value) is not str or not 1 <= len(value) <= 128 or not value.isascii():
        return b""
    return sha256(value.encode("ascii")).digest()


def valid_execution_key(value: object) -> bool:
    return type(value) is str and _EXECUTION_KEY.fullmatch(value) is not None


def valid_bank_freeze_confirmation(capability: object, mode: object, confirmation: object) -> bool:
    if type(capability) is not str or type(mode) is not str or type(confirmation) is not str:
        return False
    expected = BANK_FREEZE_CONFIRMATIONS.get((capability, mode))
    return expected is not None and compare_digest(confirmation, expected)


def valid_bank_payment_target(operation: object, target_id: object) -> bool:
    if type(operation) is not str or type(target_id) is not str:
        return False
    if operation == BANK_PAYMENT_RECONCILE_OP_REFUND:
        return _BANK_PAYMENT_ID.fullmatch(target_id) is not None
    if operation == BANK_PAYMENT_RECONCILE_OP_CANCEL_INTENT:
        return _BANK_INTENT_ID.fullmatch(target_id) is not None
    return False


def valid_bank_balance_adjust_direction(direction: object) -> bool:
    return type(direction) is str and direction in BANK_BALANCE_ADJUST_DIRECTIONS


def valid_bank_balance_adjust_amount(amount_rp: object) -> bool:
    return type(amount_rp) is int and 1 <= amount_rp <= MAX_BANK_BALANCE_ADJUST_RP


def normalize_bank_balance_adjust_reason(reason: object) -> str | None:
    if type(reason) is not str:
        return None
    cleaned = reason.strip()
    if not 1 <= len(cleaned) <= MAX_BANK_BALANCE_ADJUST_REASON_LENGTH or not cleaned.isprintable():
        return None
    return cleaned


def valid_work_freeze_confirmation(capability: object, confirmation: object) -> bool:
    if type(capability) is not str or type(confirmation) is not str or not confirmation.isascii():
        return False
    expected = WORK_FREEZE_CONFIRMATIONS.get(capability)
    return expected is not None and compare_digest(confirmation, expected)


def valid_work_admin_session_revoke_confirmation(confirmation: object) -> bool:
    return (
        type(confirmation) is str
        and confirmation.isascii()
        and compare_digest(confirmation, WORK_ADMIN_SESSION_REVOKE_CONFIRMATION)
    )


@dataclass
class AccessRequest:
    pairing_hash: bytes = field(repr=False)
    deadline: float
    pairing_code: str = field(default="", repr=False)
    correlation_id: UUID = field(default_factory=uuid4)
    state: str = "pending"
    bundle: str = OBSERVER


@dataclass
class Grant:
    grant_id: str = field(repr=False)
    operator: bytes = field(repr=False)
    deadline: float
    ttl_minutes: int
    vault_epoch: int
    state: str = "issued"
    bundle: str = OBSERVER


@dataclass
class Session:
    token_hash: bytes = field(repr=False)
    deadline: float
    state: str = "active"
    bundle: str = OBSERVER


@dataclass
class AppElevation:
    vault_epoch: int
    deadline: float
    public_id: UUID = field(default_factory=uuid4)
    approver: bytes = field(default=b"", repr=False)


@dataclass
class Execution:
    idempotency_key: str = field(repr=False)
    target_id: str | tuple[str, str]
    capability: str
    vault_epoch: int
    elevation_id: str = ""
    execution_id: UUID = field(default_factory=uuid4)
    outcome: str = "pending"
    reason: str = ""
    audited: bool = False
    value: int | bool | str | tuple | dict | None = field(default=None, repr=False)

    def reply(self) -> dict:
        return {
            "ok": self.outcome == "succeeded", "outcome": self.outcome, "reason": self.reason,
            "execution_id": self.execution_id.hex,
        }


class ControlAuthority:
    """Owner of request, grant and session state. Operator methods stay in the Vault process."""

    def __init__(self, *, prepare_billing_reconcile=None, prepare_app_override=None,
                 prepare_bank_session_revoke=None, prepare_bank_payment_reconcile=None,
                 prepare_bank_balance_adjust=None, prepare_work_session_revoke=None,
                 prepare_work_shop_recover=None, prepare_work_coin_adjust=None, prepare_work_economy_policy=None):
        self._lock = RLock()
        self._freeze_lock = Lock()
        self._live = Event()
        self._frozen = False
        self._freeze_changed_at = datetime.now(timezone.utc).isoformat()
        self._app_frozen = False
        self._app_freeze_changed_at = self._freeze_changed_at
        self._bank_freeze_state = BANK_FREEZE_STATE_NORMAL
        self._bank_freeze_changed_at = self._freeze_changed_at
        self._work_frozen = False
        self._work_freeze_changed_at = self._freeze_changed_at
        self._bound = False
        self._vault_sessions = set()
        self._requests: dict[str, AccessRequest] = {}
        self._grants: dict[str, Grant] = {}
        self._sessions: dict[str, Session] = {}
        self._app_elevations: dict[str, AppElevation] = {}
        self._billing_elevations: dict[str, AppElevation] = {}
        self._override_elevations: dict[str, dict[str, AppElevation]] = {
            capability: {} for capability in APP_OVERRIDE_CAPABILITIES
        }
        self._bank_session_elevations: dict[str, AppElevation] = {}
        self._bank_payment_elevations: dict[str, AppElevation] = {}
        self._bank_balance_elevations: dict[str, AppElevation] = {}
        self._work_session_elevations: dict[str, AppElevation] = {}
        self._work_shop_elevations: dict[str, AppElevation] = {}
        self._work_coin_elevations: dict[str, AppElevation] = {}
        self._prepare_billing_reconcile = prepare_billing_reconcile
        self._prepare_app_override = prepare_app_override
        self._prepare_bank_session_revoke = prepare_bank_session_revoke
        self._prepare_bank_payment_reconcile = prepare_bank_payment_reconcile
        self._prepare_bank_balance_adjust = prepare_bank_balance_adjust
        self._prepare_work_session_revoke = prepare_work_session_revoke
        self._prepare_work_shop_recover = prepare_work_shop_recover
        self._prepare_work_coin_adjust = prepare_work_coin_adjust
        self._prepare_work_economy_policy = prepare_work_economy_policy
        self._executions: dict[str, dict[str, Execution]] = {}
        self.vault_epoch = 0
        self.ttl_minutes = DEFAULT_TTL_MINUTES

    def bind_bridge(self) -> bool:
        with self._lock:
            if self._bound:
                return False
            self._bound = True
            with self._freeze_lock:
                self._live.set()
            return True

    def mark_bridge_lost(self) -> None:
        with self._freeze_lock:
            self._live.clear()

    def _bank_freeze_snapshot(self) -> dict:
        bank_frozen = self._bank_freeze_state != BANK_FREEZE_STATE_NORMAL
        return {
            "state": self._bank_freeze_state,
            "changed_at": self._bank_freeze_changed_at,
            "frozen": bank_frozen,
            "effective_frozen": self._frozen or bank_frozen,
            "effective_state": (
                BANK_FREEZE_STATE_FULL
                if self._frozen or self._bank_freeze_state == BANK_FREEZE_STATE_FULL
                else self._bank_freeze_state
            ),
            "web_frozen": self._frozen or bank_frozen,
            "gateway_frozen": self._frozen or self._bank_freeze_state == BANK_FREEZE_STATE_FULL,
        }

    def _bank_freeze_status(self) -> dict:
        with self._freeze_lock:
            if not self._live.is_set():
                return {"ok": False}
            return {
                "ok": True,
                "global_frozen": self._frozen,
                "global_changed_at": self._freeze_changed_at,
                "bank_freeze": self._bank_freeze_snapshot(),
            }

    def _freeze_status(self, *, include_app: bool, include_bank: bool = False, include_work: bool = False) -> dict:
        # This lock only protects RAM state and bridge liveness.
        with self._freeze_lock:
            if not self._live.is_set():
                return {"ok": False}
            status = {"ok": True, "frozen": self._frozen, "changed_at": self._freeze_changed_at}
            if include_app:
                status["app_freeze"] = {
                    "frozen": self._app_frozen,
                    "changed_at": self._app_freeze_changed_at,
                    "effective_frozen": self._frozen or self._app_frozen,
                }
            if include_bank:
                status["bank_freeze"] = self._bank_freeze_snapshot()
            if include_work:
                status["work_freeze"] = {
                    "frozen": self._work_frozen,
                    "changed_at": self._work_freeze_changed_at,
                    "effective_frozen": self._frozen or self._work_frozen,
                }
            return status

    def drop_bridge(self) -> None:
        self.mark_bridge_lost()
        with self._lock:
            for request in self._requests.values():
                if request.state == "pending":
                    request.state = "cancelled"
                    request.pairing_code = ""
            self._invalidate("bridge_lost", "disconnected")

    def _invalidate(self, event_type: str, outcome: str) -> None:
        for grant in self._grants.values():
            if grant.state == "issued":
                grant.state = "revoked"
        for session in self._sessions.values():
            if session.state == "active":
                session.state = "revoked"
        for scope in _ELEVATION_SCOPES:
            for session_id in tuple(self._elevations(scope)):
                self._end_elevation(scope, session_id, outcome)
        dev_vault.record_control_plane_audit(event_type, outcome, STATUS_READ, uuid4())

    @contextmanager
    def _state(self):
        with self._lock, dev_vault.passive_vault_session_deadlines() as deadlines:
            now = monotonic()
            deadlines = {key: deadline for key, deadline in deadlines.items() if now < deadline}
            if self._vault_sessions - deadlines.keys():
                self.vault_epoch += 1
                self._invalidate("lock", "locked")
            self._vault_sessions = set(deadlines)
            for request in self._requests.values():
                if request.state == "pending" and now >= request.deadline:
                    request.state = "expired"
                    request.pairing_code = ""
            for grant in self._grants.values():
                if grant.state == "issued" and now >= grant.deadline:
                    grant.state = "expired"
            for session in self._sessions.values():
                if session.state == "active" and now >= session.deadline:
                    session.state = "expired"
            for scope in _ELEVATION_SCOPES:
                for session_id, elevation in tuple(self._elevations(scope).items()):
                    if not self._live.is_set():
                        self._end_elevation(scope, session_id, "disconnected")
                    elif elevation.vault_epoch != self.vault_epoch:
                        self._end_elevation(scope, session_id, "locked")
                    elif now >= self._elevation_deadline(session_id, elevation, deadlines):
                        self._end_elevation(scope, session_id, "expired")
            yield deadlines

    def expire(self) -> float:
        with self._state() as deadlines:
            now = monotonic()
            return max(0.001, min(1.0, min(deadlines.values(), default=now + 1.0) - now))

    def lock_vault(self, vault_token: str) -> None:
        # Hold the authority lock across the existing Vault lock and epoch change.
        with self._lock:
            self.expire()
            dev_vault.lock_vault(vault_token)
            self.expire()

    def set_ttl_minutes(self, vault_token: str, value: object) -> bool:
        minutes = validate_ttl_minutes(value)
        with self._state() as deadlines:
            if not self._live.is_set() or not self._operator_live(_digest(vault_token), deadlines):
                return False
            self.ttl_minutes = minutes
            return True

    @staticmethod
    def _operator_live(operator: bytes, deadlines: dict) -> bool:
        return monotonic() < deadlines.get(operator, 0)

    def approve(self, vault_token: str, request_id: str, pairing_code: str) -> bool:
        with self._state() as deadlines:
            request = self._requests.get(request_id) if type(request_id) is str else None
            operator = _digest(vault_token)
            if (not self._live.is_set() or not self._operator_live(operator, deadlines)
                    or request is None or request.state != "pending"
                    or not compare_digest(request.pairing_hash, _digest(pairing_code))):
                return False
            try:
                dev_vault.record_control_plane_audit("approve", "approved", STATUS_READ, request.correlation_id)
            except Exception:
                return False
            now = monotonic()
            if not self._live.is_set() or now >= min(request.deadline, deadlines[operator]):
                return False
            self._grants[request_id] = Grant(
                token_urlsafe(32), operator, now + REDEMPTION_SECONDS, self.ttl_minutes, self.vault_epoch,
                bundle=request.bundle,
            )
            request.state = "approved"
            request.pairing_code = ""
            return True

    def reject(self, vault_token: str, request_id: str) -> bool:
        with self._state() as deadlines:
            if not self._live.is_set() or not self._operator_live(_digest(vault_token), deadlines):
                return False
            return self._finish_request(request_id, "reject", "rejected")

    def revoke(self, vault_token: str, request_id: str) -> bool:
        with self._state() as deadlines:
            if (not self._live.is_set() or not self._operator_live(_digest(vault_token), deadlines)
                    or type(request_id) is not str):
                return False
            grant = self._grants.get(request_id)
            session = self._sessions.get(request_id)
            if grant and grant.state == "issued":
                grant.state = "revoked"
            elif session and session.state == "active":
                session.state = "revoked"
                self._end_session_elevations(request_id)
            else:
                return False
            dev_vault.record_control_plane_audit(
                "revoke", "revoked", STATUS_READ, self._requests[request_id].correlation_id,
            )
            return True

    def _finish_request(self, request_id: str, event_type: str, outcome: str) -> bool:
        request = self._requests.get(request_id) if type(request_id) is str else None
        if request is None or request.state != "pending" or monotonic() >= request.deadline:
            return False
        request.state = outcome
        request.pairing_code = ""
        dev_vault.record_control_plane_audit(event_type, outcome, STATUS_READ, request.correlation_id)
        return True

    def _request(self, bundle: str) -> dict:
        if len(self._requests) >= MAX_REQUESTS:
            for request_id, request in self._requests.items():
                grant = self._grants.get(request_id)
                session = self._sessions.get(request_id)
                if (request.state != "pending" and (grant is None or grant.state != "issued")
                        and (session is None or session.state != "active")):
                    break
            else:
                return {"ok": False}
            del self._requests[request_id]
            self._grants.pop(request_id, None)
            self._sessions.pop(request_id, None)
            self._executions.pop(request_id, None)
        request_id, pairing_code = token_urlsafe(32), token_hex(8)
        self._requests[request_id] = AccessRequest(
            _digest(pairing_code), monotonic() + REQUEST_SECONDS, pairing_code=pairing_code,
            bundle=bundle,
        )
        response = {"ok": True, "request_id": request_id, "bundle": bundle}
        if bundle != SOVEREIGN:
            response["pairing_code"] = pairing_code
        return response

    def _poll(self, request_id: str, deadlines: dict) -> dict:
        request = self._requests.get(request_id)
        if request is None:
            return {"ok": False}
        response = {"ok": True, "state": request.state}
        if request.bundle == SOVEREIGN and request.state == "pending":
            response["public_id"] = request.correlation_id.hex
        grant = self._grants.get(request_id)
        if grant:
            response["grant_state"] = grant.state
            if grant.state == "issued" and self._operator_live(grant.operator, deadlines):
                response["grant_id"] = grant.grant_id
        return response

    def _redeem(self, grant_id: str, deadlines: dict) -> dict:
        request_id = next((
            key for key, grant in self._grants.items() if compare_digest(grant.grant_id, grant_id)
        ), None)
        grant = self._grants.get(request_id)
        if grant is None or grant.state != "issued" or grant.vault_epoch != self.vault_epoch:
            return {"ok": False}
        if monotonic() >= min(grant.deadline, deadlines.get(grant.operator, 0)):
            return {"ok": False}
        try:
            dev_vault.record_control_plane_audit(
                "issue", "issued", STATUS_READ, self._requests[request_id].correlation_id,
            )
        except Exception:
            return {"ok": False}
        now = monotonic()
        if not self._live.is_set() or now >= min(grant.deadline, deadlines[grant.operator]):
            return {"ok": False}
        token = token_urlsafe(32)
        self._sessions[request_id] = Session(_digest(token), now + grant.ttl_minutes * 60, bundle=grant.bundle)
        grant.state = "consumed"
        return {"ok": True, "token": token, "capability": STATUS_READ}

    def _session_deadline(self, session_id: str, deadlines: dict) -> float:
        session = self._sessions[session_id]
        grant = self._grants[session_id]
        if session.state != "active" or grant.vault_epoch != self.vault_epoch:
            return 0
        return min(session.deadline, deadlines.get(grant.operator, 0))

    def _live_session(self, token: str, deadlines: dict) -> tuple[str, float] | None:
        digest = _digest(token)
        for request_id, session in self._sessions.items():
            if session.state == "active" and compare_digest(session.token_hash, digest):
                deadline = self._session_deadline(request_id, deadlines)
                if self._live.is_set() and monotonic() < deadline:
                    return request_id, deadline
                break
        return None

    def _elevations(self, scope):
        if scope == _APP_ACCESS:
            return self._app_elevations
        if scope == _BILLING_RECONCILE:
            return self._billing_elevations
        if scope == _BANK_SESSION_REVOKE:
            return self._bank_session_elevations
        if scope == _BANK_PAYMENT_RECONCILE:
            return self._bank_payment_elevations
        if scope == _BANK_BALANCE_ADJUST:
            return self._bank_balance_elevations
        if scope == _WORK_SESSION_REVOKE:
            return self._work_session_elevations
        if scope == _WORK_SHOP_RECOVER:
            return self._work_shop_elevations
        if scope == _WORK_COIN_ADJUST:
            return self._work_coin_elevations
        return self._override_elevations[scope]

    def _elevation_deadline(self, session_id, elevation, deadlines):
        deadline = min(elevation.deadline, self._session_deadline(session_id, deadlines))
        if elevation.approver:
            deadline = min(deadline, deadlines.get(elevation.approver, 0))
        return deadline

    @staticmethod
    def _audit_elevation(scope, event, outcome, elevation):
        if scope == _BILLING_RECONCILE:
            event_type, capability = f"billing_elevation_{event}", APP_BILLING_RECONCILE
        elif scope == _BANK_SESSION_REVOKE:
            event_type, capability = f"bank_session_elevation_{event}", BANK_SESSION_REVOKE
        elif scope == _BANK_PAYMENT_RECONCILE:
            event_type, capability = f"bank_payment_elevation_{event}", BANK_PAYMENT_RECONCILE
        elif scope == _BANK_BALANCE_ADJUST:
            event_type, capability = f"bank_balance_elevation_{event}", BANK_BALANCE_ADJUST
        elif scope == _WORK_SESSION_REVOKE:
            event_type, capability = f"work_session_elevation_{event}", WORK_SESSION_REVOKE
        elif scope == _WORK_SHOP_RECOVER:
            event_type, capability = f"work_shop_elevation_{event}", WORK_SHOP_RECOVER
        elif scope == _WORK_COIN_ADJUST:
            event_type, capability = f"work_coin_elevation_{event}", WORK_COIN_ADJUST
        elif scope in APP_OVERRIDE_CAPABILITIES:
            event_type, capability = f"app_override_elevation_{event}", scope
        else:
            event_type, capability = f"app_elevation_{event}", "app.access.elevation"
        dev_vault.record_control_plane_audit(event_type, outcome, capability, elevation.public_id)

    def _end_elevation(self, scope, session_id, outcome):
        if elevation := self._elevations(scope).pop(session_id, None):
            self._audit_elevation(scope, "end", outcome, elevation)

    def _end_session_elevations(self, session_id):
        for scope in _ELEVATION_SCOPES:
            self._end_elevation(scope, session_id, "revoked")

    def _elevation_status(self, scope, session_id, deadlines):
        if elevation := self._elevations(scope).get(session_id):
            remaining = self._elevation_deadline(session_id, elevation, deadlines) - monotonic()
            if self._live.is_set() and remaining > 0:
                return {"state": "active" if elevation.approver else "pending",
                        "public_id": elevation.public_id.hex, "remaining_seconds": ceil(remaining)}
        return {"state": "inactive"}

    def _request_elevation(self, scope, body, deadlines):
        if body.keys() != {"token", "commit_deadline"}:
            return {"ok": False}
        now, commit_deadline = monotonic(), body["commit_deadline"]
        if type(commit_deadline) is not float or not now < commit_deadline <= now + ACTION_COMMIT_SECONDS:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None:
            return {"ok": False}
        session_id, session_deadline = match
        if self._sessions[session_id].bundle != OPERATOR:
            return {"ok": False, "session_active": True}
        if self._elevation_status(scope, session_id, deadlines)["state"] != "inactive":
            return {"ok": True}

        elevation = AppElevation(self.vault_epoch, min(now + REQUEST_SECONDS, session_deadline))
        try:
            self._audit_elevation(scope, "request", "requested", elevation)
        except Exception:
            return {"ok": False}
        with self._freeze_lock:
            if not self._live.is_set() or monotonic() >= min(commit_deadline, elevation.deadline):
                return {"ok": False}
            self._elevations(scope)[session_id] = elevation
        return {"ok": True}

    def operator_app_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_APP_ACCESS, vault_token, action, public_id)

    def operator_billing_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_BILLING_RECONCILE, vault_token, action, public_id)

    def operator_app_override_elevation(self, vault_token, action, public_id):
        return any(self._operator_elevation(scope, vault_token, action, public_id)
                   for scope in APP_OVERRIDE_CAPABILITIES)

    def operator_bank_session_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_BANK_SESSION_REVOKE, vault_token, action, public_id)

    def operator_bank_payment_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_BANK_PAYMENT_RECONCILE, vault_token, action, public_id)

    def operator_bank_balance_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_BANK_BALANCE_ADJUST, vault_token, action, public_id)

    def operator_work_session_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_WORK_SESSION_REVOKE, vault_token, action, public_id)

    def operator_work_shop_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_WORK_SHOP_RECOVER, vault_token, action, public_id)

    def operator_work_coin_elevation(self, vault_token, action, public_id):
        return self._operator_elevation(_WORK_COIN_ADJUST, vault_token, action, public_id)

    def _operator_elevation(self, scope, vault_token, action, public_id):
        if scope == _APP_ACCESS:
            prefix, ttl = "app", APP_ELEVATION_SECONDS
        elif scope == _BILLING_RECONCILE:
            prefix, ttl = "billing", BILLING_ELEVATION_SECONDS
        elif scope == _BANK_SESSION_REVOKE:
            prefix, ttl = "bank-session", BANK_SESSION_ELEVATION_SECONDS
        elif scope == _BANK_PAYMENT_RECONCILE:
            prefix, ttl = "bank-payment", BANK_PAYMENT_ELEVATION_SECONDS
        elif scope == _BANK_BALANCE_ADJUST:
            prefix, ttl = "bank-balance", BANK_BALANCE_ADJUST_ELEVATION_SECONDS
        elif scope == _WORK_SESSION_REVOKE:
            prefix, ttl = "work-session", WORK_SESSION_ELEVATION_SECONDS
        elif scope == _WORK_SHOP_RECOVER:
            prefix, ttl = "work-shop", WORK_SHOP_ELEVATION_SECONDS
        elif scope == _WORK_COIN_ADJUST:
            prefix, ttl = "work-coin", WORK_COIN_ELEVATION_SECONDS
        else:
            prefix, ttl = "override", APP_OVERRIDE_ELEVATION_SECONDS
        with self._state() as deadlines:
            operator = _digest(vault_token)
            if not self._live.is_set() or not self._operator_live(operator, deadlines):
                return False
            elevations = self._elevations(scope)
            session_id = next((key for key, entry in elevations.items()
                               if entry.public_id.hex == public_id), None)
            if session_id is None:
                return False
            elevation = elevations[session_id]
            decision_deadline = min(self._elevation_deadline(session_id, elevation, deadlines), deadlines[operator])
            if monotonic() >= decision_deadline:
                return False
            if action == (f"{prefix}-revoke" if elevation.approver else f"{prefix}-reject"):
                with self._freeze_lock:
                    if not self._live.is_set() or monotonic() >= decision_deadline:
                        return False
                    del elevations[session_id]
                self._audit_elevation(scope, "end", "revoked" if elevation.approver else "rejected", elevation)
                return True
            if action != f"{prefix}-approve" or elevation.approver:
                return False
            try:
                self._audit_elevation(scope, "approve", "approved", elevation)
            except Exception:
                return False
            with self._freeze_lock:
                now = monotonic()
                if not self._live.is_set() or now >= decision_deadline:
                    return False
                elevation.deadline = min(now + ttl,
                                         self._session_deadline(session_id, deadlines), deadlines[operator])
                elevation.approver = operator
            return True

    def _peer_billing_elevation(self, operation, body, deadlines):
        if body.keys() != {"token"}:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None or self._sessions[match[0]].bundle != OPERATOR:
            return {"ok": False}
        session_id, deadline = match
        if operation == "check_billing_elevation":
            return {"ok": True, "billing_elevation": self._elevation_status(_BILLING_RECONCILE, session_id, deadlines)}
        if not self._live.is_set() or monotonic() >= deadline:
            return {"ok": False}
        self._end_elevation(_BILLING_RECONCILE, session_id, "revoked")
        return {"ok": True}

    def _peer_app_override_elevation(self, operation, body, deadlines):
        capability = body.get("capability")
        if capability not in APP_OVERRIDE_CAPABILITIES:
            return {"ok": False}
        fields = {"token", "capability"}
        if operation == "request_app_override_elevation":
            if body.keys() != fields | {"commit_deadline"}:
                return {"ok": False}
            return self._request_elevation(capability, {
                "token": body["token"], "commit_deadline": body["commit_deadline"],
            }, deadlines)
        if body.keys() != fields:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None or self._sessions[match[0]].bundle != OPERATOR:
            return {"ok": False}
        session_id, deadline = match
        if operation == "check_app_override_elevation":
            return {"ok": True, "override_elevation": self._elevation_status(capability, session_id, deadlines)}
        with self._freeze_lock:
            if not self._live.is_set() or monotonic() >= deadline:
                return {"ok": False}
            elevation = self._elevations(capability).pop(session_id, None)
        if elevation:
            self._audit_elevation(capability, "end", "revoked", elevation)
        return {"ok": True}

    def _peer_bank_session_elevation(self, operation, body, deadlines):
        if body.keys() != {"token"}:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None or self._sessions[match[0]].bundle != OPERATOR:
            return {"ok": False}
        session_id, deadline = match
        if operation == "check_bank_session_elevation":
            return {
                "ok": True,
                "bank_session_elevation": self._elevation_status(_BANK_SESSION_REVOKE, session_id, deadlines),
            }
        with self._freeze_lock:
            if not self._live.is_set() or monotonic() >= deadline:
                return {"ok": False}
            elevation = self._elevations(_BANK_SESSION_REVOKE).pop(session_id, None)
        if elevation:
            self._audit_elevation(_BANK_SESSION_REVOKE, "end", "revoked", elevation)
        return {"ok": True}

    def _peer_bank_payment_elevation(self, operation, body, deadlines):
        if body.keys() != {"token"}:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None or self._sessions[match[0]].bundle != OPERATOR:
            return {"ok": False}
        session_id, deadline = match
        if operation == "check_bank_payment_elevation":
            return {
                "ok": True,
                "bank_payment_elevation": self._elevation_status(_BANK_PAYMENT_RECONCILE, session_id, deadlines),
            }
        with self._freeze_lock:
            if not self._live.is_set() or monotonic() >= deadline:
                return {"ok": False}
            elevation = self._elevations(_BANK_PAYMENT_RECONCILE).pop(session_id, None)
        if elevation:
            self._audit_elevation(_BANK_PAYMENT_RECONCILE, "end", "revoked", elevation)
        return {"ok": True}

    def _peer_bank_balance_elevation(self, operation, body, deadlines):
        if body.keys() != {"token"}:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None or self._sessions[match[0]].bundle != OPERATOR:
            return {"ok": False}
        session_id, deadline = match
        if operation == "check_bank_balance_elevation":
            return {
                "ok": True,
                "bank_balance_elevation": self._elevation_status(_BANK_BALANCE_ADJUST, session_id, deadlines),
            }
        with self._freeze_lock:
            if not self._live.is_set() or monotonic() >= deadline:
                return {"ok": False}
            elevation = self._elevations(_BANK_BALANCE_ADJUST).pop(session_id, None)
        if elevation:
            self._audit_elevation(_BANK_BALANCE_ADJUST, "end", "revoked", elevation)
        return {"ok": True}

    def _peer_work_elevation(self, scope, operation, body, deadlines):
        if body.keys() != {"token"}:
            return {"ok": False}
        match = self._live_session(body["token"], deadlines)
        if match is None or self._sessions[match[0]].bundle != OPERATOR:
            return {"ok": False}
        session_id, deadline = match
        if operation.startswith("check_"):
            return {
                "ok": True,
                operation.removeprefix("check_"): self._elevation_status(scope, session_id, deadlines),
            }
        with self._freeze_lock:
            if not self._live.is_set() or monotonic() >= deadline:
                return {"ok": False}
            elevation = self._elevations(scope).pop(session_id, None)
        if elevation:
            self._audit_elevation(scope, "end", "revoked", elevation)
        return {"ok": True}

    def _operator_request_id(self, public_id: str) -> str | None:
        return next((key for key, entry in self._requests.items() if entry.correlation_id.hex == public_id), None)

    def operator_panel(self, vault_token: str) -> dict | None:
        with self._state() as deadlines:
            if not self._operator_live(_digest(vault_token), deadlines):
                return None
            now = monotonic()
            pending, active, bundles = [], [], {}
            live = self._live.is_set()
            for request_id, entry in self._requests.items() if live else ():
                public_id = entry.correlation_id.hex
                if entry.state == "pending" and now < entry.deadline:
                    pending.append((public_id, ceil(entry.deadline - now)))
                    bundles[public_id] = entry.bundle
                grant = self._grants.get(request_id)
                if grant is None or grant.vault_epoch != self.vault_epoch:
                    continue
                session = self._sessions.get(request_id)
                if grant.state == "issued":
                    label, deadline = "Grant", grant.deadline
                elif session is not None and session.state == "active":
                    label, deadline = "Sesi", session.deadline
                else:
                    continue
                deadline = min(deadline, deadlines.get(grant.operator, 0))
                if now < deadline:
                    active.append((public_id, label, ceil(deadline - now)))
                    bundles[public_id] = grant.bundle
            panel = {"pending": pending, "active": active, "bundles": bundles, "ttl": self.ttl_minutes, "live": live}
            for scope, field in (
                (_APP_ACCESS, "app_elevations"),
                (_BILLING_RECONCILE, "billing_elevations"),
                (_BANK_SESSION_REVOKE, "bank_session_elevations"),
                (_BANK_PAYMENT_RECONCILE, "bank_payment_elevations"),
                (_BANK_BALANCE_ADJUST, "bank_balance_elevations"),
                (_WORK_SESSION_REVOKE, "work_session_elevations"),
                (_WORK_SHOP_RECOVER, "work_shop_elevations"),
                (_WORK_COIN_ADJUST, "work_coin_elevations"),
            ):
                statuses = (self._elevation_status(scope, session_id, deadlines)
                            for session_id in self._elevations(scope))
                panel[field] = [entry for entry in statuses if entry["state"] != "inactive"]
            panel["override_elevations"] = []
            for capability in APP_OVERRIDE_CAPABILITIES:
                for session_id in self._elevations(capability):
                    status = self._elevation_status(capability, session_id, deadlines)
                    if status["state"] != "inactive":
                        panel["override_elevations"].append({**status, "capability": capability})
            return panel

    def operator_pairing_code(self, vault_token: str, public_id: str) -> str:
        with self._state() as deadlines:
            if not self._live.is_set() or not self._operator_live(_digest(vault_token), deadlines):
                return ""
            return self._display_pairing_code(self._operator_request_id(public_id))

    def operator_action(self, vault_token: str, action: str, public_id: str) -> bool:
        with self._lock:
            request_id = self._operator_request_id(public_id)
            if request_id is None:
                return False
            if action == "approve":
                return self.approve(vault_token, request_id, self._pending_pairing_code(request_id))
            if action == "reject":
                return self.reject(vault_token, request_id)
            if action == "revoke":
                return self.revoke(vault_token, request_id)
            return False

    def _pending_pairing_code(self, request_id: str | None) -> str:
        request = self._requests.get(request_id)
        if request is not None and request.state == "pending" and monotonic() < request.deadline:
            return request.pairing_code
        return ""

    def _display_pairing_code(self, request_id: str | None) -> str:
        request = self._requests.get(request_id)
        if request is not None and request.bundle != SOVEREIGN:
            return self._pending_pairing_code(request_id)
        return ""

    def _audit_execution(self, execution: Execution) -> None:
        if execution.audited:
            return
        try:
            dev_vault.record_control_plane_audit(
                "execute", execution.outcome, execution.capability, execution.execution_id,
            )
            execution.audited = True
        except Exception as exc:
            _LOGGER.error("Audit hasil aksi Control Plane gagal (%s)", type(exc).__name__)

    def _action_access(self, match, capability, deadlines):
        if match is None:
            return None
        session_id, deadline = match
        bundle = self._sessions[session_id].bundle
        scope = _ACTION_ELEVATION_SCOPES.get(capability)
        if bundle == OPERATOR and scope is not None:
            elevation = self._elevations(scope).get(session_id)
            if elevation and elevation.approver and elevation.vault_epoch == self.vault_epoch:
                deadline = self._elevation_deadline(session_id, elevation, deadlines)
                if monotonic() < deadline:
                    return session_id, deadline, elevation.public_id.hex
            return None
        if capability in BUNDLE_CAPABILITIES[bundle]:
            return session_id, deadline, ""
        return None

    def _action_session(self, token, capability, epoch, deadlines, elevation_id=""):
        match = self._action_access(self._live_session(token, deadlines), capability, deadlines)
        if match and epoch == self.vault_epoch and match[2] == elevation_id:
            return match
        return None

    def _commit_action(self, execution, token, deadline, found, write):
        # Manual Vault lock can run journal recovery that takes the portal locks.
        # If the authority is busy, release the portal locks before waiting on it.
        if not self._lock.acquire(blocking=False):
            return "rejected", "busy"
        try:
            with self._state() as deadlines:
                match = self._action_session(token, execution.capability, execution.vault_epoch, deadlines,
                                             execution.elevation_id)
                if match is None:
                    return "rejected", "denied"
                if not found:
                    return "rejected", "target"
                if dev_vault._account_deletion_pending():
                    return "failed", "storage"
                # Synchronize with manual lock/revoke and recheck after disk reads
                # and staging, immediately before the atomic rename.
                with self._freeze_lock:
                    if not self._live.is_set() or monotonic() >= min(deadline, match[1]):
                        return "rejected", "denied"
                    if write is not None:
                        write()
                return "succeeded", ""
        finally:
            self._lock.release()

    def _execute_action(self, body: dict) -> dict:
        from control_plane_actions import prepare_action, valid_target_id

        fields = {"capability", "token", "vault_epoch", "target_id", "idempotency_key", "commit_deadline"}
        app_action = body.get("capability") in APP_CAPABILITIES
        if body.keys() != (fields | {"app_elevation_id"} if app_action else fields):
            return {"ok": False}
        capability, token, epoch = body["capability"], body["token"], body["vault_epoch"]
        target_id, key = body["target_id"], body["idempotency_key"]
        deadline = body["commit_deadline"]
        app_elevation_id = body.get("app_elevation_id", "")
        now = monotonic()
        if (capability not in ACTION_CAPABILITIES or type(epoch) is not int or not valid_target_id(target_id)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, target_id, capability, epoch, app_elevation_id)
        return self._execute_prepared_action(execution, token, deadline, lambda: prepare_action(capability, target_id))

    @contextmanager
    def _prepare_billing_action(self, target_id, checkout_id):
        # The trusted in-process preparer stages a change and supplies a single
        # atomic rename for the final check. Merely receiving an IPC frame cannot install it.
        if self._prepare_billing_reconcile is None:
            raise RuntimeError("Billing reconciliation unavailable")
        path = dev_vault.APP_BILLING_PATH
        with get_process_file_lock(path + ".checkout.lock"), get_process_file_lock(path + ".lock"):
            with self._prepare_billing_reconcile(target_id, checkout_id) as change:
                yield change

    def _execute_billing_reconcile(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

        if body.keys() != {"token", "vault_epoch", "billing_elevation_id", "target_id", "checkout_id",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["billing_elevation_id"]
        target_id, checkout_id = body["target_id"], body["checkout_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_target_id(target_id)
                or type(checkout_id) is not str or not _TRIAL_CHECKOUT_ID.fullmatch(checkout_id)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, (target_id, checkout_id), APP_BILLING_RECONCILE, epoch, elevation_id)
        return self._execute_prepared_action(
            execution, token, deadline, lambda: self._prepare_billing_action(target_id, checkout_id),
        )

    def _execute_app_override(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

        if body.keys() != {"token", "capability", "vault_epoch", "override_elevation_id", "target_id", "value",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        capability, value = body["capability"], body["value"]
        if capability == APP_CREDIT_OVERRIDE:
            valid_value = type(value) is int and value >= 0
        elif capability == APP_SUBSCRIPTION_OVERRIDE:
            valid_value = type(value) is bool
        else:
            return {"ok": False}
        target_id, epoch, elevation_id = body["target_id"], body["vault_epoch"], body["override_elevation_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (not valid_value or not valid_target_id(target_id) or type(epoch) is not int
                or not valid_execution_key(elevation_id) or not valid_execution_key(key)
                or type(deadline) is not float or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, target_id, capability, epoch, elevation_id, value=value)

        def prepare():
            # The trusted adapter holds the portal locks, stages the change and
            # yields a callback for a single atomic replacement.
            if self._prepare_app_override is None:
                raise RuntimeError("App override unavailable")
            return self._prepare_app_override(capability, target_id, value)

        return self._execute_prepared_action(execution, body["token"], deadline, prepare)

    def _execute_bank_session_revoke(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

        if body.keys() != {"token", "vault_epoch", "bank_session_elevation_id", "target_id", "scope",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["bank_session_elevation_id"]
        target_id, scope = body["target_id"], body["scope"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_execution_key(elevation_id)
                or not valid_target_id(target_id)
                or type(scope) is not str or scope not in BANK_SESSION_REVOKE_SCOPES
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, target_id, BANK_SESSION_REVOKE, epoch, elevation_id, value=scope)

        def prepare():
            if self._prepare_bank_session_revoke is None:
                raise RuntimeError("Bank session revocation unavailable")
            return self._prepare_bank_session_revoke(target_id, scope)

        return self._execute_prepared_action(execution, token, deadline, prepare)

    def _execute_bank_payment_reconcile(self, body: dict) -> dict:
        if body.keys() != {"token", "vault_epoch", "bank_payment_elevation_id", "operation", "target_id",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["bank_payment_elevation_id"]
        operation, target_id = body["operation"], body["target_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_execution_key(elevation_id)
                or type(operation) is not str or operation not in BANK_PAYMENT_RECONCILE_OPERATIONS
                or not valid_bank_payment_target(operation, target_id)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, target_id, BANK_PAYMENT_RECONCILE, epoch, elevation_id, value=operation)

        def prepare():
            if self._prepare_bank_payment_reconcile is None:
                raise RuntimeError("Bank payment reconciliation unavailable")
            return self._prepare_bank_payment_reconcile(operation, target_id)

        return self._execute_prepared_action(execution, token, deadline, prepare)

    def _execute_bank_balance_adjust(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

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
        # Bind idempotency to normalized direction, amount, and reason hash without retaining free text in Execution.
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

    def _execute_work_session_revoke(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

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

    def _execute_work_admin_session_revoke(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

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

    def _execute_work_shop_recover(self, body: dict) -> dict:
        if body.keys() != {"token", "vault_epoch", "work_shop_elevation_id", "target_id",
                           "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["work_shop_elevation_id"]
        target_id = body["target_id"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_execution_key(elevation_id)
                or type(target_id) is not str
                or not (target_id == "shop_transaction"
                        or (target_id.startswith("SHOP-") and valid_execution_key(target_id[5:])))
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(key, target_id, WORK_SHOP_RECOVER, epoch, elevation_id)

        def prepare():
            # The trusted adapter holds .bank.lock then .work.lock and yields
            # (found, write) after staging, with write responsible for journaled commit.
            if self._prepare_work_shop_recover is None:
                raise RuntimeError("Shop journal recovery unavailable")
            return self._prepare_work_shop_recover(target_id)

        return self._execute_prepared_action(execution, token, deadline, prepare)

    def _execute_work_coin_adjust(self, body: dict) -> dict:
        from control_plane_actions import valid_target_id

        if body.keys() != {"token", "vault_epoch", "work_coin_elevation_id", "target_id", "direction",
                           "amount_coin", "reason", "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, elevation_id = body["token"], body["vault_epoch"], body["work_coin_elevation_id"]
        target_id, direction, amount_coin = body["target_id"], body["direction"], body["amount_coin"]
        raw_reason = body["reason"]
        reason = raw_reason.strip() if type(raw_reason) is str else ""
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or not valid_execution_key(elevation_id) or not valid_target_id(target_id)
                or type(direction) is not str or direction not in ("credit", "debit")
                or type(amount_coin) is not int or not 1 <= amount_coin <= MAX_WORK_COIN_ADJUST_AMOUNT
                or not 1 <= len(reason) <= 200 or not reason.isprintable()
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        execution = Execution(
            key, target_id, WORK_COIN_ADJUST, epoch, elevation_id,
            value=(direction, amount_coin, sha256(reason.encode("utf-8")).hexdigest()),
        )

        def prepare():
            if self._prepare_work_coin_adjust is None:
                raise RuntimeError("Work coin adjustment unavailable")
            # The adapter holds its storage locks through staging and atomic write().
            return self._prepare_work_coin_adjust(target_id, direction, amount_coin, reason)

        return self._execute_prepared_action(execution, token, deadline, prepare)

    def _execute_work_economy_policy(self, body: dict) -> dict:
        if body.keys() != {"token", "vault_epoch", "policy", "confirmation", "idempotency_key", "commit_deadline"}:
            return {"ok": False}
        token, epoch, confirmation = body["token"], body["vault_epoch"], body["confirmation"]
        key, deadline, now = body["idempotency_key"], body["commit_deadline"], monotonic()
        if (type(epoch) is not int or type(confirmation) is not str or not confirmation.isascii()
                or not compare_digest(confirmation, WORK_ECONOMY_POLICY_CONFIRMATION)
                or not valid_execution_key(key) or type(deadline) is not float
                or not now < deadline <= now + ACTION_COMMIT_SECONDS or type(body["policy"]) is not dict):
            return {"ok": False}
        policy = body["policy"].copy()
        if policy.keys() != _WORK_ECONOMY_POLICY_RANGES.keys():
            return {"ok": False}
        for field, (minimum, maximum) in _WORK_ECONOMY_POLICY_RANGES.items():
            value = policy[field]
            if type(value) is not int or not minimum <= value <= maximum:
                return {"ok": False}

        canonical_policy = json.dumps(policy, sort_keys=True, separators=(",", ":")).encode("ascii")
        execution = Execution(key, sha256(canonical_policy).hexdigest(), WORK_ECONOMY_POLICY, epoch)

        def prepare():
            if self._prepare_work_economy_policy is None:
                raise RuntimeError("Work economy policy update unavailable")
            # The trusted adapter keeps its storage locks through staging and write().
            return self._prepare_work_economy_policy(policy)

        return self._execute_prepared_action(execution, token, deadline, prepare)

    def _execute_prepared_action(self, execution, token, deadline, prepare):
        capability, epoch, elevation_id = execution.capability, execution.vault_epoch, execution.elevation_id
        key, target_id = execution.idempotency_key, execution.target_id
        with self._state() as deadlines:
            match = self._action_session(token, capability, epoch, deadlines, elevation_id)
            if match is None or monotonic() >= deadline:
                return {"ok": False}
            executions = self._executions.setdefault(match[0], {})
            if previous := executions.get(key):
                if ((previous.capability, previous.target_id, previous.value) != (capability, target_id, execution.value)
                        or previous.outcome == "pending"):
                    return {"ok": False, "reason": "conflict"}
                self._audit_execution(previous)
                return previous.reply()
            if len(executions) >= MAX_SESSION_EXECUTIONS:
                return {"ok": False, "reason": "limit"}
            executions[key] = execution

        pre_stage_recheck = capability in APP_OVERRIDE_CAPABILITIES or capability in (
            BANK_SESSION_REVOKE, BANK_PAYMENT_RECONCILE, BANK_BALANCE_ADJUST,
            WORK_SESSION_REVOKE, WORK_ADMIN_SESSION_REVOKE, WORK_SHOP_RECOVER, WORK_COIN_ADJUST,
            WORK_ECONOMY_POLICY,
        )
        audit_before_prepare = pre_stage_recheck or capability == APP_BILLING_RECONCILE
        outcome, reason = "failed", "storage"
        try:
            if audit_before_prepare:
                dev_vault.record_control_plane_audit("execute_start", "started", capability, execution.execution_id)
            ready = True
            if pre_stage_recheck:
                with self._state() as deadlines:
                    ready = (self._action_session(token, capability, epoch, deadlines, elevation_id) is not None
                             and monotonic() < deadline)
            if ready:
                with prepare() as (found, write):
                    if (capability in (WORK_SHOP_RECOVER, WORK_COIN_ADJUST, WORK_ECONOMY_POLICY)
                            and found and not callable(write)):
                        raise RuntimeError("Control Plane commit unavailable")
                    if not audit_before_prepare and write is not None:
                        dev_vault.record_control_plane_audit(
                            "execute_start", "started", capability, execution.execution_id,
                        )
                    outcome, reason = self._commit_action(execution, token, deadline, found, write)
            else:
                outcome, reason = "rejected", "denied"
        except Exception as exc:
            _LOGGER.error("Aksi Control Plane %s gagal (%s)", capability, type(exc).__name__)
        with self._state() as deadlines:
            if outcome != "succeeded" and (
                self._action_session(token, capability, epoch, deadlines, elevation_id) is None
                or monotonic() >= deadline
            ):
                outcome, reason = "rejected", "denied"
            execution.outcome, execution.reason = outcome, reason
            self._audit_execution(execution)
        return execution.reply()

    def _execute_freeze(self, body: dict) -> dict:
        base_fields = {"capability", "token", "vault_epoch", "idempotency_key", "commit_deadline"}
        capability = body.get("capability")
        if capability in _GLOBAL_AND_APP_FREEZE_CAPABILITIES:
            if body.keys() != base_fields:
                return {"ok": False}
        elif capability in WORK_FREEZE_CAPABILITIES:
            if body.keys() != base_fields | {"confirmation"} or not valid_work_freeze_confirmation(
                capability, body["confirmation"],
            ):
                return {"ok": False}
        else:
            return {"ok": False}
        token, epoch = body["token"], body["vault_epoch"]
        key, deadline = body["idempotency_key"], body["commit_deadline"]
        now = monotonic()
        if (type(epoch) is not int or not valid_execution_key(key)
                or type(deadline) is not float or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        with self._state() as deadlines:
            match = self._action_session(token, capability, epoch, deadlines)
            if match is None or monotonic() >= deadline:
                return {"ok": False}
            executions = self._executions.setdefault(match[0], {})
            if execution := executions.get(key):
                # The capability identifies both the action and the Freeze scope.
                if execution.capability != capability or execution.outcome == "pending":
                    return {"ok": False, "reason": "conflict"}
                self._audit_execution(execution)
                return execution.reply()
            if len(executions) >= MAX_SESSION_EXECUTIONS:
                return {"ok": False, "reason": "limit"}
            execution = executions[key] = Execution(key, "", capability, epoch)

        # Let Vault lock/revoke proceed while the required audit entry is written.
        try:
            dev_vault.record_control_plane_audit("execute_start", "started", capability, execution.execution_id)
            audited = True
        except Exception as exc:
            _LOGGER.error("Audit awal aksi Control Plane %s gagal (%s)", capability, type(exc).__name__)
            audited = False

        with self._state() as deadlines:
            changed_at = datetime.now(timezone.utc).isoformat()
            match = self._action_session(token, capability, epoch, deadlines)
            with self._freeze_lock:
                if match is None or not self._live.is_set() or monotonic() >= min(deadline, match[1]):
                    execution.outcome, execution.reason = "rejected", "denied"
                elif not audited:
                    execution.outcome, execution.reason = "failed", "storage"
                else:
                    if capability in WORK_FREEZE_CAPABILITIES:
                        frozen = capability == WORK_FREEZE_ENABLE
                        if self._work_frozen != frozen:
                            self._work_frozen = frozen
                            self._work_freeze_changed_at = changed_at
                    elif capability in APP_FREEZE_CAPABILITIES:
                        frozen = capability == APP_FREEZE_ENABLE
                        if self._app_frozen != frozen:
                            self._app_frozen = frozen
                            self._app_freeze_changed_at = changed_at
                    else:
                        frozen = capability == FREEZE_ENABLE
                        if self._frozen != frozen:
                            self._frozen = frozen
                            self._freeze_changed_at = changed_at
                    execution.outcome = "succeeded"
            self._audit_execution(execution)
        return execution.reply()

    def _execute_bank_freeze(self, body: dict) -> dict:
        if body.keys() != {"capability", "token", "vault_epoch", "mode", "confirmation", "idempotency_key",
                           "commit_deadline"}:
            return {"ok": False}
        capability, token, epoch = body["capability"], body["token"], body["vault_epoch"]
        mode, confirmation = body["mode"], body["confirmation"]
        key, deadline = body["idempotency_key"], body["commit_deadline"]
        now = monotonic()
        if (capability not in BANK_FREEZE_CAPABILITIES or type(epoch) is not int
                or not valid_bank_freeze_confirmation(capability, mode, confirmation)
                or not valid_execution_key(key)
                or type(deadline) is not float or not now < deadline <= now + ACTION_COMMIT_SECONDS):
            return {"ok": False}
        with self._state() as deadlines:
            match = self._action_session(token, capability, epoch, deadlines)
            if match is None or monotonic() >= deadline:
                return {"ok": False}
            executions = self._executions.setdefault(match[0], {})
            if execution := executions.get(key):
                if execution.capability != capability or execution.value != mode or execution.outcome == "pending":
                    return {"ok": False, "reason": "conflict"}
                self._audit_execution(execution)
                return execution.reply()
            if len(executions) >= MAX_SESSION_EXECUTIONS:
                return {"ok": False, "reason": "limit"}
            execution = executions[key] = Execution(key, "", capability, epoch, value=mode)

        # Let Vault lock/revoke proceed while the required audit entry is written.
        try:
            dev_vault.record_control_plane_audit("execute_start", "started", capability, execution.execution_id)
            audited = True
        except Exception as exc:
            _LOGGER.error("Audit awal aksi Control Plane %s gagal (%s)", capability, type(exc).__name__)
            audited = False

        with self._state() as deadlines:
            changed_at = datetime.now(timezone.utc).isoformat()
            match = self._action_session(token, capability, epoch, deadlines)
            with self._freeze_lock:
                if match is None or not self._live.is_set() or monotonic() >= min(deadline, match[1]):
                    execution.outcome, execution.reason = "rejected", "denied"
                elif not audited:
                    execution.outcome, execution.reason = "failed", "storage"
                else:
                    if self._bank_freeze_state != mode:
                        self._bank_freeze_state = mode
                        self._bank_freeze_changed_at = changed_at
                    execution.outcome = "succeeded"
            self._audit_execution(execution)
        return execution.reply()

    def peer_call(self, operation: str, body: dict) -> dict:
        """Handle the paired main process's request and session operations."""
        if operation == "execute_action":
            return self._execute_action(body)
        if operation == "execute_freeze":
            return self._execute_freeze(body)
        if operation == "execute_bank_freeze":
            return self._execute_bank_freeze(body)
        if operation == "execute_billing_reconcile":
            return self._execute_billing_reconcile(body)
        if operation == "execute_app_override":
            return self._execute_app_override(body)
        if operation == "execute_bank_session_revoke":
            return self._execute_bank_session_revoke(body)
        if operation == "execute_bank_payment_reconcile":
            return self._execute_bank_payment_reconcile(body)
        if operation == "execute_bank_balance_adjust":
            return self._execute_bank_balance_adjust(body)
        if operation == "execute_work_session_revoke":
            return self._execute_work_session_revoke(body)
        if operation == "execute_work_admin_session_revoke":
            return self._execute_work_admin_session_revoke(body)
        if operation == "execute_work_shop_recover":
            return self._execute_work_shop_recover(body)
        if operation == "execute_work_coin_adjust":
            return self._execute_work_coin_adjust(body)
        if operation == "execute_work_economy_policy":
            return self._execute_work_economy_policy(body)
        if operation == "bank_freeze_status" and not body:
            return self._bank_freeze_status()
        if operation == "freeze_status" and not body:
            return self._freeze_status(include_app=True, include_bank=True, include_work=True)
        with self._state() as deadlines:
            if not self._live.is_set():
                return {"ok": False}
            if operation == "request_app_elevation":
                return self._request_elevation(_APP_ACCESS, body, deadlines)
            if operation == "request_billing_elevation":
                return self._request_elevation(_BILLING_RECONCILE, body, deadlines)
            if operation in ("check_billing_elevation", "revoke_billing_elevation"):
                return self._peer_billing_elevation(operation, body, deadlines)
            if operation in ("request_app_override_elevation", "check_app_override_elevation",
                             "revoke_app_override_elevation"):
                return self._peer_app_override_elevation(operation, body, deadlines)
            if operation == "request_bank_session_elevation":
                return self._request_elevation(_BANK_SESSION_REVOKE, body, deadlines)
            if operation in ("check_bank_session_elevation", "revoke_bank_session_elevation"):
                return self._peer_bank_session_elevation(operation, body, deadlines)
            if operation == "request_bank_payment_elevation":
                return self._request_elevation(_BANK_PAYMENT_RECONCILE, body, deadlines)
            if operation in ("check_bank_payment_elevation", "revoke_bank_payment_elevation"):
                return self._peer_bank_payment_elevation(operation, body, deadlines)
            if operation == "request_bank_balance_elevation":
                return self._request_elevation(_BANK_BALANCE_ADJUST, body, deadlines)
            if operation in ("check_bank_balance_elevation", "revoke_bank_balance_elevation"):
                return self._peer_bank_balance_elevation(operation, body, deadlines)
            if operation == "request_work_session_elevation":
                return self._request_elevation(_WORK_SESSION_REVOKE, body, deadlines)
            if operation in ("check_work_session_elevation", "revoke_work_session_elevation"):
                return self._peer_work_elevation(_WORK_SESSION_REVOKE, operation, body, deadlines)
            if operation == "request_work_shop_elevation":
                return self._request_elevation(_WORK_SHOP_RECOVER, body, deadlines)
            if operation in ("check_work_shop_elevation", "revoke_work_shop_elevation"):
                return self._peer_work_elevation(_WORK_SHOP_RECOVER, operation, body, deadlines)
            if operation == "request_work_coin_elevation":
                return self._request_elevation(_WORK_COIN_ADJUST, body, deadlines)
            if operation in ("check_work_coin_elevation", "revoke_work_coin_elevation"):
                return self._peer_work_elevation(_WORK_COIN_ADJUST, operation, body, deadlines)
            if (operation == "request" and body.keys() == {"bundle"} and type(body["bundle"]) is str
                    and body["bundle"] in BUNDLE_CAPABILITIES):
                return self._request(body["bundle"])
            if operation in ("poll", "cancel") and body.keys() == {"request_id"} and _digest(body["request_id"]):
                request_id = body["request_id"]
                if operation == "poll":
                    return self._poll(request_id, deadlines)
                return {"ok": self._finish_request(request_id, "cancel", "cancelled")}
            if operation == "redeem" and body.keys() == {"grant_id"} and _digest(body["grant_id"]):
                return self._redeem(body["grant_id"], deadlines)
            if operation == "pairing" and body.keys() == {"request_id"} and _digest(body["request_id"]):
                code = self._display_pairing_code(body["request_id"])
                return {"ok": True, "pairing_code": code} if code else {"ok": False}
            capability = body.get("capability")
            if (operation in ("check", "session_status", "logout", "authorize_action")
                    and body.keys() == {"capability", "token"}
                    and (capability in (STATUS_READ, APP_BILLING_RECONCILE, BANK_SESSION_REVOKE,
                                        BANK_PAYMENT_RECONCILE, BANK_BALANCE_ADJUST,
                                        WORK_SESSION_REVOKE, WORK_ADMIN_SESSION_REVOKE, WORK_SHOP_RECOVER,
                                        WORK_COIN_ADJUST, WORK_ECONOMY_POLICY)
                         or capability in ACTION_CAPABILITIES + _FREEZE_ACTION_CAPABILITIES + APP_OVERRIDE_CAPABILITIES)):
                match = self._live_session(body["token"], deadlines)
                if match is None:
                    return {"ok": False}
                request_id, deadline = match
                bundle = self._sessions[request_id].bundle
                if operation == "authorize_action":
                    access = self._action_access(match, capability, deadlines)
                    if capability == STATUS_READ or access is None:
                        return {"ok": False, "session_active": True}
                    result = {"ok": True, "vault_epoch": self.vault_epoch}
                    if access[2]:
                        field = _ELEVATION_ID_FIELDS[_ACTION_ELEVATION_SCOPES[capability]]
                        result[field] = access[2]
                    return result
                if self._action_access(match, capability, deadlines) is None:
                    return {"ok": False}
                if operation != "check" and capability != STATUS_READ:
                    return {"ok": False}
                if operation == "session_status":
                    seconds = ceil(deadline - monotonic())
                    freeze = self._freeze_status(include_app=False)
                    if seconds <= 0 or not freeze.pop("ok"):
                        return {"ok": False}
                    result = {"ok": True, "remaining_seconds": seconds, "bundle": bundle, "freeze": freeze}
                    if bundle in STEP_UP_CAPABILITIES:
                        result["app_elevation"] = self._elevation_status(_APP_ACCESS, request_id, deadlines)
                    return result
                if operation == "logout":
                    self._sessions[request_id].state = "revoked"
                    self._end_session_elevations(request_id)
                    dev_vault.record_control_plane_audit(
                        "revoke", "revoked", STATUS_READ, self._requests[request_id].correlation_id,
                    )
                return {"ok": True}
            return {"ok": False}
