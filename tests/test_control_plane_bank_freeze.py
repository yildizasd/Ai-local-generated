"""Freeze /bank Tahap 2A authority, 3-state RAM lifecycle, IPC, and audit tests."""

import ast
import asyncio
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta
from hashlib import sha256
from importlib import import_module, util
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
import gradio
from starlette.testclient import WebSocketDenialResponse
import uvicorn

import config
import control_plane as control
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeServer, BridgeUnavailable
import control_plane_web as web


class BankFreezeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-freeze-")))
        self.vault = control.dev_vault
        self.audit = root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            self.vault,
            DATA_FOLDER=str(root),
            VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit),
            _vault_sessions={},
        ))
        self.vault_token = self.open_vault()
        self.authority = control.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        self.request_id, self.token = self.issue(self.authority, self.bridge)

    def open_vault(self):
        with self.vault._vault_lock:
            return self.vault._create_vault_session_unlocked(token_bytes(64))

    def issue(self, authority, bridge, bundle=control.SOVEREIGN):
        request = bridge.call("request", {"bundle": bundle})
        request_id = request["request_id"]
        [(public_id, _)] = authority.operator_panel(self.vault_token)["pending"]
        self.assertTrue(authority.operator_action(self.vault_token, "approve", public_id))
        grant = bridge.call("poll", {"request_id": request_id})["grant_id"]
        return request_id, bridge.call("redeem", {"grant_id": grant})["token"]

    def bank_body(self, capability, mode, confirmation=None, **overrides):
        if confirmation is None:
            confirmation = control.BANK_FREEZE_CONFIRMATIONS[(capability, mode)]
        return {
            "capability": capability,
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "mode": mode,
            "confirmation": confirmation,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **overrides,
        }

    def execute_bank(self, capability, mode, confirmation=None, **overrides):
        return self.bridge.call("execute_bank_freeze", self.bank_body(capability, mode, confirmation, **overrides))

    def execute_other(self, capability, **overrides):
        body = {
            "capability": capability,
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **overrides,
        }
        return self.bridge.call("execute_freeze", body)

    def audit_events(self):
        if not self.audit.exists():
            return []
        events = [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()]
        return [event for event in events if event["action"] in ("CONTROL_EXECUTE_START", "CONTROL_EXECUTE")]

    def test_only_sovereign_with_current_epoch_can_access_bank_freeze(self):
        before = self.bridge.bank_freeze_status()
        self.assertIn(control.BANK_FREEZE_ENABLE, control.BUNDLE_CAPABILITIES[control.SOVEREIGN])
        self.assertIn(control.BANK_FREEZE_DISABLE, control.BUNDLE_CAPABILITIES[control.SOVEREIGN])
        for bundle in (control.OBSERVER, control.OPERATOR):
            self.assertNotIn(control.BANK_FREEZE_ENABLE, control.BUNDLE_CAPABILITIES[bundle])
            self.assertNotIn(control.BANK_FREEZE_DISABLE, control.BUNDLE_CAPABILITIES[bundle])
            _, token = self.issue(self.authority, self.bridge, bundle)
            for capability, mode in (
                (control.BANK_FREEZE_ENABLE, control.BANK_FREEZE_STATE_WEB_ONLY),
                (control.BANK_FREEZE_ENABLE, control.BANK_FREEZE_STATE_FULL),
                (control.BANK_FREEZE_DISABLE, control.BANK_FREEZE_STATE_NORMAL),
            ):
                with self.subTest(bundle=bundle, capability=capability, mode=mode):
                    self.assertFalse(self.bridge.allows(token, capability))
                    self.assertEqual(
                        self.bridge.call("authorize_action", {"token": token, "capability": capability}),
                        {"ok": False, "session_active": True},
                    )
                    self.assertEqual(self.execute_bank(capability, mode, token=token), {"ok": False})
        # Stale epoch rejected
        self.assertEqual(
            self.execute_bank(
                control.BANK_FREEZE_ENABLE,
                control.BANK_FREEZE_STATE_WEB_ONLY,
                vault_epoch=self.authority.vault_epoch + 1,
            ),
            {"ok": False},
        )
        # Old execute_freeze route rejects bank.freeze.* and leaves global/app intact
        for capability in control.BANK_FREEZE_CAPABILITIES:
            self.assertEqual(self.execute_other(capability), {"ok": False})
        self.assertEqual(self.bridge.bank_freeze_status(), before)
        self.assertTrue(self.bridge.portal_requests_allowed(scope="global"))
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/app"))
        self.assertEqual(self.audit_events(), [])

    def test_explicit_confirmation_and_payload_validation(self):
        before = self.bridge.bank_freeze_status()
        invalid_pairs = (
            (control.BANK_FREEZE_ENABLE, "web_only", "FREEZE BANK FULL"),
            (control.BANK_FREEZE_ENABLE, "web_only", "FREEZE BANK"),
            (control.BANK_FREEZE_ENABLE, "web_only", "freeze bank web"),
            (control.BANK_FREEZE_ENABLE, "web_only", "FREEZE BANK WEB "),
            (control.BANK_FREEZE_ENABLE, "web_only", "UNFREEZE BANK"),
            (control.BANK_FREEZE_ENABLE, "full", "FREEZE BANK WEB"),
            (control.BANK_FREEZE_ENABLE, "full", "FREEZE BANK"),
            (control.BANK_FREEZE_ENABLE, "full", "freeze bank full"),
            (control.BANK_FREEZE_ENABLE, "full", "UNFREEZE BANK"),
            (control.BANK_FREEZE_ENABLE, "normal", "UNFREEZE BANK"),
            (control.BANK_FREEZE_ENABLE, "normal", "FREEZE BANK WEB"),
            (control.BANK_FREEZE_DISABLE, "web_only", "UNFREEZE BANK"),
            (control.BANK_FREEZE_DISABLE, "full", "UNFREEZE BANK"),
            (control.BANK_FREEZE_DISABLE, "normal", "FREEZE BANK WEB"),
            (control.BANK_FREEZE_DISABLE, "normal", "FREEZE BANK FULL"),
            (control.BANK_FREEZE_DISABLE, "normal", "unfreeze bank"),
            (control.BANK_FREEZE_DISABLE, "normal", "UNFREEZE BANK "),
            (control.BANK_FREEZE_ENABLE, "invalid_mode", "FREEZE BANK WEB"),
            (control.BANK_FREEZE_ENABLE, None, "FREEZE BANK WEB"),
            (control.BANK_FREEZE_ENABLE, "web_only", None),
            (control.BANK_FREEZE_ENABLE, "web_only", True),
            (control.BANK_FREEZE_ENABLE, 123, "FREEZE BANK WEB"),
            ("app.freeze.enable", "web_only", "FREEZE BANK WEB"),
            ("system.freeze.enable", "full", "FREEZE BANK FULL"),
        )
        for capability, mode, confirmation in invalid_pairs:
            with self.subTest(capability=capability, mode=mode, confirmation=confirmation):
                self.assertFalse(control.valid_bank_freeze_confirmation(capability, mode, confirmation))
                self.assertEqual(
                    self.bridge.call("execute_bank_freeze", {
                        "capability": capability,
                        "token": self.token,
                        "vault_epoch": self.authority.vault_epoch,
                        "mode": mode,
                        "confirmation": confirmation,
                        "idempotency_key": uuid4().hex,
                        "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
                    }),
                    {"ok": False},
                )

        # Extra/missing fields, invalid key, invalid deadlines
        valid = self.bank_body(control.BANK_FREEZE_ENABLE, "web_only")
        self.assertEqual(self.bridge.call("execute_bank_freeze", {**valid, "extra": 1}), {"ok": False})
        missing = dict(valid)
        missing.pop("confirmation")
        self.assertEqual(self.bridge.call("execute_bank_freeze", missing), {"ok": False})
        self.assertEqual(self.bridge.call("execute_bank_freeze", {**valid, "idempotency_key": "bad"}), {"ok": False})
        now = control.monotonic()
        for bad_deadline in (now - 0.1, now, now + control.ACTION_COMMIT_SECONDS + 0.5, True, "1"):
            self.assertEqual(
                self.bridge.call("execute_bank_freeze", {**valid, "commit_deadline": bad_deadline}),
                {"ok": False},
            )
        self.assertEqual(self.bridge.bank_freeze_status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_three_state_transitions_and_noop_timestamp_stability(self):
        initial = self.bridge.bank_freeze_status()
        self.assertIs(initial["ok"], True)
        self.assertIs(initial["global_frozen"], False)
        bank0 = initial["bank_freeze"]
        self.assertEqual(bank0["state"], "normal")
        self.assertEqual(bank0["effective_state"], "normal")
        self.assertIs(bank0["frozen"], False)
        self.assertIs(bank0["effective_frozen"], False)
        self.assertIs(bank0["web_frozen"], False)
        self.assertIs(bank0["gateway_frozen"], False)
        base_time = datetime.fromisoformat(bank0["changed_at"])
        self.assertEqual(base_time.utcoffset(), timedelta(0))

        steps = (
            (control.BANK_FREEZE_ENABLE, "web_only", 1, True, False, True),
            (control.BANK_FREEZE_ENABLE, "web_only", 2, True, False, False),  # no-op keeps changed_at
            (control.BANK_FREEZE_ENABLE, "full", 3, True, True, True),
            (control.BANK_FREEZE_ENABLE, "full", 4, True, True, False),       # no-op keeps changed_at
            (control.BANK_FREEZE_ENABLE, "web_only", 5, True, False, True),
            (control.BANK_FREEZE_DISABLE, "normal", 6, False, False, True),
            (control.BANK_FREEZE_ENABLE, "full", 7, True, True, True),
            (control.BANK_FREEZE_DISABLE, "normal", 8, False, False, True),
        )
        prev_changed_at = bank0["changed_at"]
        for capability, mode, offset, web_frozen, gateway_frozen, should_change_ts in steps:
            with self.subTest(capability=capability, mode=mode, offset=offset):
                tick = base_time + timedelta(seconds=offset)
                with patch.object(control, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = tick
                    result = self.execute_bank(capability, mode)
                self.assertTrue(result["ok"])
                status = self.bridge.bank_freeze_status()
                bank = status["bank_freeze"]
                expected_ts = tick.isoformat() if should_change_ts else prev_changed_at
                self.assertEqual(bank, {
                    "state": mode,
                    "changed_at": expected_ts,
                    "frozen": mode != "normal",
                    "effective_frozen": mode != "normal",
                    "effective_state": mode,
                    "web_frozen": web_frozen,
                    "gateway_frozen": gateway_frozen,
                })
                self.assertIs(self.bridge.bank_requests_allowed(surface="web"), not web_frozen)
                self.assertIs(self.bridge.bank_requests_allowed(surface="gateway"), not gateway_frozen)
                prev_changed_at = expected_ts

    def test_global_umbrella_matrix_and_app_freeze_independence(self):
        # Toggle /app freeze and ensure /bank is completely untouched
        bank_before = self.bridge.bank_freeze_status()["bank_freeze"]
        self.assertTrue(self.execute_other(control.APP_FREEZE_ENABLE)["ok"])
        self.assertEqual(self.bridge.bank_freeze_status()["bank_freeze"], bank_before)
        self.assertTrue(self.bridge.bank_requests_allowed(surface="web"))
        self.assertTrue(self.bridge.bank_requests_allowed(surface="gateway"))

        # Enable /bank web_only while /app is frozen
        self.assertTrue(self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only")["ok"])
        app_before = self.bridge.call("freeze_status", {})["app_freeze"]
        self.assertTrue(app_before["frozen"])
        # Turn off /app freeze -> /bank remains web_only
        self.assertTrue(self.execute_other(control.APP_FREEZE_DISABLE)["ok"])
        self.assertEqual(self.bridge.bank_freeze_status()["bank_freeze"]["state"], "web_only")
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/app"))
        self.assertFalse(self.bridge.bank_requests_allowed(surface="web"))
        self.assertTrue(self.bridge.bank_requests_allowed(surface="gateway"))

        # Full 6-state matrix of (global_frozen, bank_state)
        for global_frozen in (False, True):
            self.assertTrue(
                self.execute_other(control.FREEZE_ENABLE if global_frozen else control.FREEZE_DISABLE)["ok"]
            )
            for bank_state in control.BANK_FREEZE_STATES:
                with self.subTest(global_frozen=global_frozen, bank_state=bank_state):
                    cap = control.BANK_FREEZE_DISABLE if bank_state == "normal" else control.BANK_FREEZE_ENABLE
                    self.assertTrue(self.execute_bank(cap, bank_state)["ok"])
                    status = self.bridge.bank_freeze_status()
                    bank = status["bank_freeze"]
                    combined = self.bridge.call("freeze_status", {})
                    self.assertEqual(combined["bank_freeze"], bank)
                    self.assertIs(status["global_frozen"], global_frozen)
                    self.assertEqual(bank["state"], bank_state)
                    self.assertIs(bank["frozen"], bank_state != "normal")
                    expected_eff_state = "full" if global_frozen or bank_state == "full" else bank_state
                    expected_eff_frozen = global_frozen or bank_state != "normal"
                    self.assertEqual(bank["effective_state"], expected_eff_state)
                    self.assertIs(bank["effective_frozen"], expected_eff_frozen)
                    self.assertIs(bank["web_frozen"], expected_eff_frozen)
                    self.assertIs(bank["gateway_frozen"], global_frozen or bank_state == "full")
                    self.assertIs(self.bridge.bank_requests_allowed(surface="web"), not expected_eff_frozen)
                    self.assertIs(
                        self.bridge.bank_requests_allowed(surface="gateway"),
                        not (global_frozen or bank_state == "full"),
                    )
                    self.assertIs(self.bridge.portal_requests_allowed(scope="global"), not global_frozen)
                    self.assertIs(self.bridge.portal_requests_allowed(scope="/app"), not global_frozen)

        # Preserve bank state/timestamp across Global unfreeze
        self.assertTrue(self.execute_other(control.FREEZE_ENABLE)["ok"])
        self.assertTrue(self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only")["ok"])
        ts_during_global = self.bridge.bank_freeze_status()["bank_freeze"]["changed_at"]
        self.assertTrue(self.execute_other(control.FREEZE_DISABLE)["ok"])
        after = self.bridge.bank_freeze_status()["bank_freeze"]
        self.assertEqual(after["state"], "web_only")
        self.assertEqual(after["effective_state"], "web_only")
        self.assertEqual(after["changed_at"], ts_during_global)
        self.assertFalse(self.bridge.bank_requests_allowed(surface="web"))
        self.assertTrue(self.bridge.bank_requests_allowed(surface="gateway"))

    def test_survives_session_expiry_revoke_and_vault_lock_reopen_until_restart(self):
        self.assertTrue(self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only")["ok"])
        frozen_web = self.bridge.bank_freeze_status()

        # Session expires -> RAM state preserved
        self.authority._sessions[self.request_id].deadline = control.monotonic()
        self.authority.expire()
        self.assertFalse(self.bridge.allows(self.token, control.STATUS_READ))
        self.assertEqual(self.bridge.bank_freeze_status(), frozen_web)

        # New session upgrades to full, then Vault is locked and reopened
        req2, tok2 = self.issue(self.authority, self.bridge)
        self.token = tok2
        self.assertTrue(self.execute_bank(control.BANK_FREEZE_ENABLE, "full")["ok"])
        frozen_full = self.bridge.bank_freeze_status()
        self.assertTrue(self.authority.revoke(self.vault_token, req2))
        self.assertEqual(self.bridge.bank_freeze_status(), frozen_full)

        self.authority.lock_vault(self.vault_token)
        self.assertFalse(self.vault.is_vault_unlocked(self.vault_token))
        self.assertEqual(self.bridge.bank_freeze_status(), frozen_full)

        # Reopen Vault and issue new Sovereign session -> state still full
        self.vault_token = self.open_vault()
        _, self.token = self.issue(self.authority, self.bridge)
        self.assertEqual(self.bridge.bank_freeze_status(), frozen_full)
        self.assertFalse(self.bridge.bank_requests_allowed(surface="web"))
        self.assertFalse(self.bridge.bank_requests_allowed(surface="gateway"))

        # Full restart (new ControlAuthority) resets to normal
        restarted = control.ControlAuthority()
        self.assertTrue(restarted.bind_bridge())
        self.bridge.call.side_effect = restarted.peer_call
        status = self.bridge.bank_freeze_status()
        self.assertIs(status["ok"], True)
        self.assertIs(status["global_frozen"], False)
        self.assertEqual(status["bank_freeze"]["state"], "normal")
        self.assertEqual(status["bank_freeze"]["effective_state"], "normal")
        self.assertTrue(self.bridge.bank_requests_allowed(surface="web"))
        self.assertTrue(self.bridge.bank_requests_allowed(surface="gateway"))
        self.assertFalse(self.bridge.allows(self.token, control.BANK_FREEZE_ENABLE))

    def test_idempotency_rejects_mode_capability_and_pending_reuse_and_enforces_limit(self):
        key = uuid4().hex
        first = self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only", idempotency_key=key)
        self.assertTrue(first["ok"])
        state_web = self.bridge.bank_freeze_status()

        # Exact replay returns original outcome without duplicate audit or state mutation
        self.assertEqual(self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only", idempotency_key=key), first)
        self.assertEqual(self.bridge.bank_freeze_status(), state_web)

        # Same key reused for different mode or different capability -> conflict
        self.assertEqual(
            self.execute_bank(control.BANK_FREEZE_ENABLE, "full", idempotency_key=key),
            {"ok": False, "reason": "conflict"},
        )
        self.assertEqual(
            self.execute_bank(control.BANK_FREEZE_DISABLE, "normal", idempotency_key=key),
            {"ok": False, "reason": "conflict"},
        )
        self.assertEqual(
            self.execute_other(control.FREEZE_ENABLE, idempotency_key=key),
            {"ok": False, "reason": "conflict"},
        )
        self.assertEqual(
            self.execute_other(control.APP_FREEZE_ENABLE, idempotency_key=key),
            {"ok": False, "reason": "conflict"},
        )

        # Replay after later state transition still returns original reply without reverting state
        self.assertTrue(self.execute_bank(control.BANK_FREEZE_ENABLE, "full")["ok"])
        state_full = self.bridge.bank_freeze_status()
        self.assertEqual(self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only", idempotency_key=key), first)
        self.assertEqual(self.bridge.bank_freeze_status(), state_full)
        self.assertEqual(len(self.audit_events()), 4)

        # Separate Sovereign session has its own idempotency namespace
        _, other_token = self.issue(self.authority, self.bridge)
        self.assertTrue(
            self.execute_bank(control.BANK_FREEZE_ENABLE, "full", idempotency_key=key, token=other_token)["ok"]
        )
        self.assertEqual(
            self.execute_bank(control.BANK_FREEZE_ENABLE, "web_only", idempotency_key=key, token=other_token),
            {"ok": False, "reason": "conflict"},
        )

        # Enforce MAX_SESSION_EXECUTIONS per session
        _, fresh_token = self.issue(self.authority, self.bridge)
        for _ in range(control.MAX_SESSION_EXECUTIONS):
            self.assertTrue(self.execute_bank(control.BANK_FREEZE_ENABLE, "full", token=fresh_token)["ok"])
        self.assertEqual(
            self.execute_bank(control.BANK_FREEZE_DISABLE, "normal", token=fresh_token),
            {"ok": False, "reason": "limit"},
        )

    def test_commit_aborts_on_revoke_lock_expire_deadline_and_ipc_loss(self):
        for invalidate in ("revoke", "lock", "expire", "deadline", "disconnect"):
            with self.subTest(invalidate=invalidate):
                self.vault_token = self.vault_token if self.vault.is_vault_unlocked(self.vault_token) else self.open_vault()
                request_id, self.token = self.issue(self.authority, self.bridge)
                if invalidate == "disconnect":
                    self.assertTrue(self.authority.bind_bridge() or self.authority._live.is_set())
                before = self.bridge.bank_freeze_status()
                started, resume = Event(), Event()
                record = self.vault.record_control_plane_audit
                body = self.bank_body(
                    control.BANK_FREEZE_ENABLE,
                    "full" if before["bank_freeze"]["state"] != "full" else "web_only",
                )
                now = control.monotonic
                crossed = False

                def intercept(event, *args):
                    nonlocal crossed
                    record(event, *args)
                    if event != "execute_start":
                        return
                    if invalidate in ("revoke", "lock"):
                        started.set()
                        resume.wait(5)
                    elif invalidate == "expire":
                        self.authority._sessions[request_id].deadline = now()
                    elif invalidate == "deadline":
                        crossed = True
                    elif invalidate == "disconnect":
                        self.authority.mark_bridge_lost()

                monotonic_mock = (
                    patch.object(control, "monotonic", side_effect=lambda: body["commit_deadline"] if crossed else now())
                    if invalidate == "deadline"
                    else patch.object(control, "monotonic", side_effect=now)
                )
                with (patch.object(self.vault, "record_control_plane_audit", side_effect=intercept),
                      monotonic_mock,
                      ThreadPoolExecutor(max_workers=2) as pool):
                    future = pool.submit(self.bridge.call, "execute_bank_freeze", body)
                    try:
                        if invalidate in ("revoke", "lock"):
                            self.assertTrue(started.wait(5))
                            # Concurrent duplicate key sees pending -> conflict
                            self.assertEqual(
                                self.bridge.call("execute_bank_freeze", body),
                                {"ok": False, "reason": "conflict"},
                            )
                            if invalidate == "revoke":
                                self.assertTrue(pool.submit(self.authority.revoke, self.vault_token, request_id).result(3))
                            else:
                                pool.submit(self.authority.lock_vault, self.vault_token).result(3)
                    finally:
                        resume.set()
                    decision = future.result(5)
                self.assertEqual(decision["outcome"], "rejected")
                self.assertEqual(decision["reason"], "denied")
                if invalidate == "disconnect":
                    self.assertEqual(self.authority._bank_freeze_state, before["bank_freeze"]["state"])
                    self.assertEqual(self.authority._bank_freeze_changed_at, before["bank_freeze"]["changed_at"])
                    self.assertEqual(self.bridge.bank_freeze_status(), {"ok": False})
                    self.assertFalse(self.bridge.bank_requests_allowed(surface="web"))
                    self.assertFalse(self.bridge.bank_requests_allowed(surface="gateway"))
                    self.authority._live.set()
                else:
                    self.assertEqual(self.bridge.bank_freeze_status(), before)
                self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_failed_start_audit_blocks_mutation_and_redacts_errors(self):
        record = self.vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(f"secret-{self.vault_token}")
            record(event, *args)

        before = self.bridge.bank_freeze_status()
        with (patch.object(self.vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs("control_plane", level="ERROR") as logged):
            decision = self.execute_bank(control.BANK_FREEZE_ENABLE, "full")
        self.assertEqual(decision["outcome"], "failed")
        self.assertEqual(decision["reason"], "storage")
        self.assertNotIn(self.vault_token, str(decision) + "\n".join(logged.output))
        self.assertEqual(self.bridge.bank_freeze_status(), before)
        self.assertEqual([event["action"] for event in self.audit_events()], ["CONTROL_EXECUTE"])

    def test_bank_requests_allowed_fails_closed_on_errors_and_malformed_payloads(self):
        bad_payloads = (
            {"ok": False},
            {"ok": True, "global_frozen": None, "bank_freeze": {}},
            {"ok": True, "global_frozen": False},
            {"ok": True, "global_frozen": False, "bank_freeze": "bad"},
            {"ok": True, "global_frozen": False, "bank_freeze": {
                "state": "normal", "effective_state": "full",
                "frozen": False, "effective_frozen": False, "web_frozen": False, "gateway_frozen": False,
            }},
            {"ok": True, "global_frozen": False, "bank_freeze": {
                "state": "web_only", "effective_state": "web_only",
                "frozen": True, "effective_frozen": True, "web_frozen": True, "gateway_frozen": True,
            }},
        )
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.bridge.call.side_effect = None
                self.bridge.call.return_value = payload
                self.assertFalse(self.bridge.bank_requests_allowed(surface="web"))
                self.assertFalse(self.bridge.bank_requests_allowed(surface="gateway"))
        # Unknown surface fails closed
        self.bridge.call.side_effect = self.authority.peer_call
        self.assertFalse(self.bridge.bank_requests_allowed(surface="unknown"))
        # BridgeUnavailable fails closed
        self.bridge.call.side_effect = BridgeUnavailable("synthetic disconnect")
        self.assertEqual(self.bridge.bank_freeze_status(), {"ok": False})
        self.assertFalse(self.bridge.bank_requests_allowed(surface="web"))
        self.assertFalse(self.bridge.bank_requests_allowed(surface="gateway"))

    def test_audit_allowlist_target_and_redaction(self):
        raw_username = "nasabah_rahasia_01"
        keys = []
        expected = []
        for capability, mode in (
            (control.BANK_FREEZE_ENABLE, "web_only"),
            (control.BANK_FREEZE_ENABLE, "full"),
            (control.BANK_FREEZE_DISABLE, "normal"),
        ):
            key = uuid4().hex
            keys.append(key)
            result = self.execute_bank(capability, mode, idempotency_key=key)
            self.assertTrue(result["ok"])
            for action, outcome in (("CONTROL_EXECUTE_START", "started"), ("CONTROL_EXECUTE", "succeeded")):
                expected.append((action, "Control Plane", {
                    "outcome": outcome,
                    "capability": capability,
                    "correlation_id": result["execution_id"],
                }))
        actual = [(event["action"], event["target"], event["details"]) for event in self.audit_events()]
        self.assertEqual(actual, expected)
        raw_log = self.audit.read_text(encoding="utf-8")
        for secret in (
            self.token,
            self.vault_token,
            self.credentials.secret.hex(),
            raw_username,
            "FREEZE BANK WEB",
            "FREEZE BANK FULL",
            "UNFREEZE BANK",
            "web_only",
            *keys,
        ):
            self.assertNotIn(secret, raw_log)
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("approve", "approved", control.BANK_FREEZE_ENABLE, uuid4())
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("approve", "approved", control.BANK_FREEZE_DISABLE, uuid4())
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("execute_start", "started", self.token, uuid4())

    def test_dev_vault_preserves_import_isolation(self):
        tree = ast.parse(Path(self.vault.__file__).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        imported.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {
            "main", "auth", "bank_service", "billing", "settings_store", "credit_system", "generator",
            "ui", "bank_portal", "work_portal", "work_service", "vault",
        }
        self.assertFalse({name.split(".")[0] for name in imported} & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in imported))

    def test_real_ipc_transports_bank_freeze_operations_and_deadline_clamping(self):
        authority = control.ControlAuthority()
        app = FastAPI()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            BridgeServer(authority, self.credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            try:
                bridge = BridgeClient.connect(self.credentials, port=port, startup_timeout=5)
                try:
                    _, token = self.issue(authority, bridge)
                    for capability, mode, expect_web, expect_gw in (
                        (control.BANK_FREEZE_ENABLE, "web_only", False, True),
                        (control.BANK_FREEZE_ENABLE, "full", False, False),
                        (control.BANK_FREEZE_DISABLE, "normal", True, True),
                    ):
                        self.assertTrue(bridge.allows(token, capability))
                        authz = bridge.call("authorize_action", {"token": token, "capability": capability})
                        self.assertTrue(authz["ok"])
                        result = bridge.execute_bank_freeze(
                            token=token,
                            capability=capability,
                            vault_epoch=authz["vault_epoch"],
                            mode=mode,
                            confirmation=control.BANK_FREEZE_CONFIRMATIONS[(capability, mode)],
                            idempotency_key=uuid4().hex,
                            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                        )
                        self.assertTrue(result["ok"])
                        status = bridge.bank_freeze_status()
                        combined = bridge.call("freeze_status", {})
                        self.assertEqual(status["bank_freeze"]["state"], mode)
                        self.assertEqual(combined["bank_freeze"], status["bank_freeze"])
                        self.assertIs(status["global_frozen"], False)
                        self.assertIs(bridge.portal_requests_allowed(scope="global"), True)
                        self.assertIs(bridge.portal_requests_allowed(scope="/app"), True)
                        self.assertIs(bridge.bank_requests_allowed(surface="web"), expect_web)
                        self.assertIs(bridge.bank_requests_allowed(surface="gateway"), expect_gw)

                    # Verify _COMMIT_OPERATIONS clamps an excessively far commit_deadline cleanly
                    authz = bridge.call("authorize_action", {"token": token, "capability": control.BANK_FREEZE_ENABLE})
                    with patch.object(bridge, "_exchange", wraps=bridge._exchange) as exchange:
                        far_deadline = control.monotonic() + 10.0
                        res = bridge.execute_bank_freeze(
                            token=token,
                            capability=control.BANK_FREEZE_ENABLE,
                            vault_epoch=authz["vault_epoch"],
                            mode="web_only",
                            confirmation="FREEZE BANK WEB",
                            idempotency_key=uuid4().hex,
                            commit_deadline=far_deadline,
                        )
                        # Clamped to bridge._timeout (2.0s), which still exceeds ACTION_COMMIT_SECONDS (1.0s)
                        self.assertEqual(res, {"ok": False})
                        sent_body = exchange.call_args.args[1]
                        self.assertLess(sent_body["commit_deadline"], far_deadline)
                        self.assertLessEqual(
                            sent_body["commit_deadline"],
                            control.monotonic() + bridge._timeout,
                        )

                    # With a tighter IPC timeout (<= ACTION_COMMIT_SECONDS), the clamped deadline succeeds
                    old_timeout = bridge._timeout
                    bridge._timeout = 0.5
                    try:
                        with patch.object(bridge, "_exchange", wraps=bridge._exchange) as exchange:
                            far_deadline = control.monotonic() + 10.0
                            res = bridge.execute_bank_freeze(
                                token=token,
                                capability=control.BANK_FREEZE_ENABLE,
                                vault_epoch=authz["vault_epoch"],
                                mode="web_only",
                                confirmation="FREEZE BANK WEB",
                                idempotency_key=uuid4().hex,
                                commit_deadline=far_deadline,
                            )
                            self.assertTrue(res["ok"])
                            sent_body = exchange.call_args.args[1]
                            self.assertLess(sent_body["commit_deadline"], far_deadline)
                            self.assertLessEqual(
                                sent_body["commit_deadline"],
                                control.monotonic() + 0.5,
                            )
                    finally:
                        bridge._timeout = old_timeout
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())


ROOT = Path(__file__).resolve().parents[1]
PORTAL_PASSWORD = "synthetic bank freeze password"
INTERNAL_TERMS = (
    "control plane", "sovereign", "vault", "7861", "freeze", "frozen", "ipc", "paired", "web_only", "full",
)


class BankFreezeEnforcementTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-freeze-enf-")))
        self.economy_cfg = self.root / "work_economy_v2.json"
        self.economy_cfg.write_bytes((ROOT / "work_economy_v2.json").read_bytes())
        isolated_config = SimpleNamespace(**(vars(config) | {
            "DATA_FOLDER": str(self.root),
            "USERS_FOLDER": str(self.root / "users"),
            "USERS_PATH": str(self.root / "users.json"),
            "SETTINGS_PATH": str(self.root / "app_settings.json"),
            "ENABLE_LAN": False,
            "SERVER_PORT": 7860,
        }))
        demo = SimpleNamespace(queue=lambda: None)
        modules = stack.enter_context(patch.dict(sys.modules, {
            "config": isolated_config,
            "ui": SimpleNamespace(demo=demo),
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=str(self.root)),
            "work_portal": SimpleNamespace(WORK_JS="", work_demo=demo),
            "vault": SimpleNamespace(VAULT_CSS="", VAULT_JS="", vault_demo=demo),
        }))
        for name in (
            "settings_store", "auth", "credit_system", "bank_service",
            "billing", "work_service", "shop_service",
        ):
            modules.pop(name, None)
        self.settings_store = import_module("settings_store")
        self.auth = import_module("auth")
        self.credit = import_module("credit_system")
        self.bank = import_module("bank_service")
        self.billing = import_module("billing")
        self.work = import_module("work_service")
        self.shop = import_module("shop_service")

        stack.enter_context(patch.object(self.work, "WORK_ECONOMY_CONFIG_PATH", str(self.economy_cfg)))
        stack.enter_context(patch.object(self.auth, "_sync_to_dev_vault", Mock()))
        stack.enter_context(patch.object(self.bank, "_sync_to_dev_vault", Mock()))
        stack.enter_context(patch.object(self.work, "_sync_to_dev_vault", Mock()))
        self.addCleanup(self.bank.set_control_plane_client, None)

        spec = util.spec_from_file_location("bank_freeze_test_main", ROOT / "main.py")
        self.main = util.module_from_spec(spec)
        with (patch.object(gradio, "mount_gradio_app", side_effect=self.mount_portal),
              patch.object(BridgeClient, "connect") as connect):
            spec.loader.exec_module(self.main)
            self.app = self.main.app
            connect.assert_not_called()

        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock()
        self.set_status(global_frozen=False, app_frozen=False, bank_state="normal")
        self.app.state.control_plane_client = self.bridge
        self.bank.set_control_plane_client(self.bridge)

        self.client = TestClient(
            self.app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 12345), follow_redirects=False,
        )
        stack.callback(self.client.close)

        # Seed accounts across /app, /bank, and /work in temp storage
        ok, msg, self.app_admin_token = self.auth.setup_first_admin("app_admin", PORTAL_PASSWORD, PORTAL_PASSWORD)
        self.assertTrue(ok, msg)
        ok, msg, self.app_user_token = self.auth.register_user_and_login("buyer", PORTAL_PASSWORD, PORTAL_PASSWORD)
        self.assertTrue(ok, msg)

        ok, msg, self.bank_admin_token = self.bank.setup_first_bank_admin("bank_admin", PORTAL_PASSWORD, PORTAL_PASSWORD)
        self.assertTrue(ok, msg)
        ok, msg, self.merchant_token = self.bank.register_bank_customer("merchant", PORTAL_PASSWORD, PORTAL_PASSWORD)
        self.assertTrue(ok, msg)
        ok, msg, self.alice_bank_token = self.bank.register_bank_customer("alice", PORTAL_PASSWORD, PORTAL_PASSWORD)
        self.assertTrue(ok, msg)
        ok, msg = self.bank.deposit_wallet(self.alice_bank_token, 2_000_000)
        self.assertTrue(ok, msg)
        ok, msg, _ = self.bank.create_demo_card(self.alice_bank_token, "ALICE")
        self.assertTrue(ok, msg)
        ok, msg, self.card = self.bank.get_revealed_card_details(self.alice_bank_token)
        self.assertTrue(ok, msg)

        self.settings_store.update_subscription_settings(
            190_000, 350_000, 270_000, 550_000, 10,
            checkout_require_otp=True, merchant_bank_account="merchant",
        )

        ok, msg, self.work_admin_token = self.work.setup_first_work_admin("work_admin", PORTAL_PASSWORD, PORTAL_PASSWORD)
        self.assertTrue(ok, msg)
        ok, msg, self.worker_token = self.work.login_worker_with_card(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )
        self.assertTrue(ok, msg)
        self.card_fp = self.bank.gateway_verify_debit_card(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )[2]["card_fingerprint"]

        # Seed a real Shop journal file in committed state (and give alice >= 100 Coin for cashout quotes)
        ok, msg, seed_quote = self.shop.preview_shop(self.worker_token, "topup", 100_000)
        self.assertTrue(ok, msg)
        ok, msg, _ = self.shop.confirm_shop(self.worker_token, seed_quote, 100_000)
        self.assertTrue(ok, msg)

    @staticmethod
    def mount_portal(app, _demo, *, path, **_kwargs):
        portal = FastAPI()

        @portal.get("/")
        def home():
            return {"portal": path}

        @portal.websocket("/queue/join")
        async def queue(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_json({"portal": path})
            await websocket.close()

        app.mount(path, portal)
        return app

    def set_status(self, *, global_frozen=False, app_frozen=False, bank_state="normal", work_frozen=False):
        bank_frozen = bank_state != "normal"
        effective_state = "full" if global_frozen or bank_state == "full" else bank_state
        bank_payload = {
            "ok": True,
            "global_frozen": global_frozen,
            "bank_freeze": {
                "state": bank_state,
                "frozen": bank_frozen,
                "effective_frozen": global_frozen or bank_frozen,
                "effective_state": effective_state,
                "web_frozen": global_frozen or bank_frozen,
                "gateway_frozen": global_frozen or bank_state == "full",
            },
        }
        freeze_payload = {
            "ok": True,
            "frozen": global_frozen,
            "app_freeze": {"frozen": app_frozen, "effective_frozen": global_frozen or app_frozen},
            "work_freeze": {"frozen": work_frozen, "effective_frozen": global_frozen or work_frozen},
        }
        self.bridge.call.side_effect = lambda op, _body: (
            bank_payload if op == "bank_freeze_status" else freeze_payload
        )

    def assert_frozen_api(self, response):
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {"error": "service_frozen"})

    def assert_frozen_html(self, response):
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(response.headers["content-type"].startswith("text/html"))
        self.assertIn("<h1>Akses Dihentikan Sementara</h1>", response.text)
        self.assertIn("STATUS · 503", response.text)
        self.assertIn("color-scheme: dark", response.text)
        lowered = response.text.lower()
        for term in INTERNAL_TERMS:
            self.assertNotIn(term, lowered)

    def assert_generic_gateway_error(self, message: str):
        self.assertEqual(message, self.bank.BANK_GATEWAY_UNAVAILABLE_MSG)
        lowered = message.lower()
        for term in INTERNAL_TERMS:
            self.assertNotIn(term, lowered)
        for sensitive in ("alice", "merchant", "9999", self.card["cvv"], self.card_fp):
            self.assertNotIn(sensitive, message)

    def snapshot_files(self):
        names = (
            "bank_ledger.json", "bank_users.json", "bank_sessions.json",
            "work_profiles.json", "work_sessions.json", "app_billing.json", ".shop_transaction.json",
        )
        out = {}
        for name in names:
            p = self.root / name
            if p.exists():
                out[name] = (p.read_bytes(), p.stat().st_mtime_ns)
            else:
                out[name] = None
        return out

    def latest_otp_code(self, username: str) -> str:
        ledger = json.loads((self.root / "bank_ledger.json").read_bytes())
        return ledger["accounts"][username]["otp_inbox"][0]["code"]

    def test_web_only_blocks_bank_web_routes_but_keeps_portals_and_gateway_normal(self):
        self.set_status(bank_state="web_only")

        # Browser page paths (normalized segments, case-insensitive, slash collapsing)
        for path in ("/bank", "/bank/", "/BANK", "/BaNk//assets//logo.png", "/%62ANK%2F%2Fextra", "//BaNk///"):
            with self.subTest(page_path=path):
                self.assert_frozen_html(self.client.get(f"http://127.0.0.1:7860{path}"))

        # API & SSE routes return HTTP 503 JSON service_frozen
        for method, path, headers in (
            ("POST", "/BaNk//GrAdIo_ApI///queue/join", {}),
            ("GET", "/bank/gradio_api/queue/data", {"Accept": "text/event-stream"}),
            ("GET", "/bank/", {"Accept": "text/event-stream"}),
            ("GET", "/bank/", {"Accept": "application/json"}),
            ("GET", "/bank/config/", {}),
            ("GET", "/bank/openapi.json", {}),
            ("GET", "/bank/manifest.json", {}),
            ("POST", "/bank/login", {}),
            ("GET", "/bank/monitoring/summary", {}),
            ("GET", "/api/bank/health", {}),
            ("GET", "/api/bank/tax-info", {}),
            ("GET", "/API//BANK///health", {}),
        ):
            with self.subTest(method=method, api_path=path, headers=headers):
                self.assert_frozen_api(self.client.request(method, path, headers=headers))

        # WebSocket upgrade denied with HTTP 503 JSON
        with self.assertRaises(WebSocketDenialResponse) as denied:
            with self.client.websocket_connect("/BANK//QUEUE/join"):
                self.fail("Frozen /bank WebSocket upgrade was accepted")
        self.assert_frozen_api(denied.exception)

        # Fallback close 1013 when ASGI lacks websocket.http.response extension
        sent = []

        async def run_ws_fallback():
            middleware = self.main._GlobalFreezeMiddleware(self.app)
            scope = {
                "type": "websocket",
                "path": "/bank/queue/join",
                "app": self.app,
                "headers": [],
                "extensions": {},
            }

            async def receive():
                return {"type": "websocket.connect"}

            async def send(msg):
                sent.append(msg)

            await middleware(scope, receive, send)

        asyncio.run(run_ws_fallback())
        self.assertEqual(sent, [{"type": "websocket.close", "code": 1013}])

        # Non-bank lookalikes are unaffected by /bank matcher
        for path in ("/bank2", "/banking", "/api/bank2/health", "/api/other/bank"):
            with self.subTest(non_bank=path):
                self.assertEqual(self.client.get(path).status_code, 404)

        # Other portals, Control Plane, and Vault stay accessible
        self.assertEqual(self.client.get("/app/").status_code, 200)
        self.assertEqual(self.client.get("/work/").status_code, 200)
        self.bridge.call.reset_mock()
        control_url = "http://control.localhost:7860/control"
        self.assertEqual(self.client.get(control_url).status_code, 307)
        self.assertIn("Access Restricted", self.client.get(control_url + "/").text)
        self.assertEqual(self.client.get("/vault/").status_code, 200)
        self.assertEqual(
            self.client.post("/vault/api/account-deletion/preview", json={"username": "alice"}).status_code,
            401,
        )
        with patch.object(self.main, "audit_vault_backup"):
            self.assertEqual(self.client.post("/vault/api/backup/restore/execute").status_code, 400)
        self.bridge.call.assert_not_called()

        # All Python gateway entry points, billing, work_service, and Shop stay NORMAL in web_only
        tax_info = self.bank.gateway_get_tax_info()
        self.assertNotIn("available", tax_info)
        self.assertTrue(self.bank.gateway_validate_merchant_account("merchant")["valid"])

        ok, msg, intent, _ = self.bank.gateway_initiate_payment(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
            10_000, "merchant", "web_only cancel", require_otp=True,
        )
        self.assertTrue(ok, msg)
        self.assertTrue(self.bank.gateway_cancel_payment(intent["intent_id"])[0])

        ok, msg, intent2, _ = self.bank.gateway_initiate_payment(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
            10_000, "merchant", "web_only confirm+refund", require_otp=True,
        )
        self.assertTrue(ok, msg)
        ok, msg, pay = self.bank.gateway_confirm_payment(intent2["intent_id"], self.latest_otp_code("alice"))
        self.assertTrue(ok, msg)
        self.assertTrue(self.bank.gateway_refund_payment(pay["payment_id"], "web_only test")[0])

        self.assertTrue(self.bank.gateway_verify_debit_card(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )[0])
        self.assertTrue(self.bank.gateway_check_card_binding("alice", self.card_fp)[0])
        before_legacy = json.loads((self.root / "bank_ledger.json").read_bytes())["accounts"]["alice"]["balance_rp"]
        ok, msg, bal = self.bank.gateway_credit_work_reward("alice", self.card_fp, 1_000, "REWARD", "test")
        self.assertFalse(ok)
        self.assertEqual(msg, self.bank.LEGACY_WORK_ENDPOINT_DISABLED_MSG)
        self.assertIsNone(bal)
        ok, msg, bal = self.bank.gateway_execute_slot_wager("alice", self.card_fp, 1_000, 0, "bet", "win")
        self.assertFalse(ok)
        self.assertEqual(msg, self.bank.LEGACY_WORK_ENDPOINT_DISABLED_MSG)
        self.assertIsNone(bal)
        after_legacy = json.loads((self.root / "bank_ledger.json").read_bytes())["accounts"]["alice"]["balance_rp"]
        self.assertEqual(after_legacy, before_legacy)

        # /app billing checkout OTP flow works in web_only
        ok, msg, pending, _ = self.billing.initiate_subscription_checkout(
            self.app_user_token, "pro", 7, self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )
        self.assertTrue(ok, msg)
        ok, msg, invoice = self.billing.confirm_subscription_checkout(
            self.app_user_token, pending["checkout_id"], self.latest_otp_code("alice"),
        )
        self.assertTrue(ok, msg)
        self.assertEqual(invoice["status"], "LUNAS")

        # /work worker login & session resolve work in web_only
        role, info, err = self.work.resolve_work_session(self.worker_token)
        self.assertEqual((role, err), ("worker", ""))
        self.assertEqual(info["bank_username"], "alice")
        ok, msg, new_w_tok = self.work.login_worker_with_card(
            self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )
        self.assertTrue(ok, msg)
        self.assertTrue(new_w_tok)

        # Shop SHOP_TOPUP & SHOP_CASHOUT work in web_only
        ok, msg, snap = self.shop.get_shop_snapshot(self.worker_token)
        self.assertTrue(ok, msg)
        ok, msg, q_top = self.shop.preview_shop(self.worker_token, "topup", 100_000)
        self.assertTrue(ok, msg)
        self.assertTrue(self.shop.confirm_shop(self.worker_token, q_top, 100_000)[0])
        ok, msg, q_out = self.shop.preview_shop(self.worker_token, "cashout", 100)
        self.assertTrue(ok, msg)
        self.assertTrue(self.shop.confirm_shop(self.worker_token, q_out, 100)[0])
        self.assertEqual(snap["idr_per_coin"], 1000)

    def test_full_mode_blocks_web_and_gateway_without_locks_journal_or_mutations(self):
        # Create a pending checkout and a Shop quote while still normal
        ok, msg, pending, _ = self.billing.initiate_subscription_checkout(
            self.app_user_token, "ultra", 7, self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )
        self.assertTrue(ok, msg)
        ok, msg, shop_quote = self.shop.preview_shop(self.worker_token, "topup", 5_000)
        self.assertTrue(ok, msg)
        ok, msg, cashout_quote = self.shop.preview_shop(self.worker_token, "cashout", 100)
        self.assertTrue(ok, msg)
        valid_otp = self.latest_otp_code("alice")
        bank_intent_id = pending["bank_intent_id"]
        checkout_id = pending["checkout_id"]

        self.set_status(bank_state="full")

        # Web /bank blocked; /app, /work, /control/, /vault/ stay accessible
        self.assert_frozen_html(self.client.get("/bank/"))
        self.assert_frozen_api(self.client.get("/api/bank/health"))
        self.assert_frozen_api(self.client.get("/api/bank/tax-info"))
        self.assert_frozen_api(self.client.get("/bank/gradio_api/queue/data", headers={"Accept": "text/event-stream"}))
        with self.assertRaises(WebSocketDenialResponse) as denied:
            with self.client.websocket_connect("/bank/queue/join"):
                self.fail("Frozen /bank WebSocket upgrade was accepted")
        self.assert_frozen_api(denied.exception)
        self.assertEqual(self.client.get("/app/").status_code, 200)
        self.assertEqual(self.client.get("/work/").status_code, 200)
        self.assertIn("Access Restricted", self.client.get("http://control.localhost:7860/control/").text)
        self.assertEqual(self.client.get("/vault/").status_code, 200)

        # work_admin stays functional during full Bank freeze (may refresh its own last_seen)
        role, admin_info, err = self.work.resolve_work_session(self.work_admin_token)
        self.assertEqual((role, err), ("work_admin", ""))
        self.assertEqual(admin_info["username"], "work_admin")

        # Snapshot all stores right before verifying rejected full-mode gateway/worker/shop calls
        before_files = self.snapshot_files()

        # Verify zero ledger loads, zero journal recovery, and zero lock acquisitions during full freeze
        with (patch.object(self.bank, "_load_ledger_unlocked", side_effect=AssertionError("ledger loaded")),
              patch.object(self.bank, "_load_users_unlocked", side_effect=AssertionError("users loaded")),
              patch.object(self.bank, "recover_shop_journal", side_effect=AssertionError("bank recover called")),
              patch.object(self.work, "recover_shop_journal", side_effect=AssertionError("work recover called")),
              patch.object(self.bank._bank_lock, "__enter__", side_effect=AssertionError("bank lock acquired")),
              patch.object(self.work._work_lock, "__enter__", side_effect=AssertionError("work lock acquired")),
              patch.object(self.work._bank_auth_lock, "__enter__", side_effect=AssertionError("work bank lock acquired")),
              patch.object(self.billing._checkout_lock, "__enter__", side_effect=AssertionError("checkout lock acquired"))):
            # 10 direct gateway_* functions
            tax = self.bank.gateway_get_tax_info()
            self.assertIs(tax["available"], False)
            self.assert_generic_gateway_error(tax["reason"])

            val = self.bank.gateway_validate_merchant_account("merchant")
            self.assertIs(val["valid"], False)
            self.assert_generic_gateway_error(val["reason"])

            gw_status = self.billing.get_merchant_gateway_status()
            self.assertIs(gw_status["ready"], False)
            self.assert_generic_gateway_error(gw_status["reason"])

            ok, msg, intent, pay = self.bank.gateway_initiate_payment(
                self.card["card_number_raw"], self.card["expiry"], self.card["cvv"], 10_000, "merchant", "blocked",
            )
            self.assertFalse(ok)
            self.assertIsNone(intent)
            self.assertIsNone(pay)
            self.assert_generic_gateway_error(msg)

            ok, msg, pay = self.bank.gateway_confirm_payment(bank_intent_id, valid_otp)
            self.assertFalse(ok)
            self.assertIsNone(pay)
            self.assert_generic_gateway_error(msg)

            ok, msg = self.bank.gateway_cancel_payment(bank_intent_id)
            self.assertFalse(ok)
            self.assert_generic_gateway_error(msg)

            ok, msg = self.bank.gateway_refund_payment("BPAY-NONE", "blocked")
            self.assertFalse(ok)
            self.assert_generic_gateway_error(msg)

            ok, msg, card_info = self.bank.gateway_verify_debit_card(
                self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
            )
            self.assertFalse(ok)
            self.assertIsNone(card_info)
            self.assert_generic_gateway_error(msg)

            ok, msg, bind_info = self.bank.gateway_check_card_binding("alice", self.card_fp)
            self.assertFalse(ok)
            self.assertIsNone(bind_info)
            self.assert_generic_gateway_error(msg)

            ok, msg, bal = self.bank.gateway_credit_work_reward("alice", self.card_fp, 1_000, "REWARD", "blocked")
            self.assertFalse(ok)
            self.assertIsNone(bal)
            self.assert_generic_gateway_error(msg)

            ok, msg, bal = self.bank.gateway_execute_slot_wager("alice", self.card_fp, 1_000, 0, "bet", "win")
            self.assertFalse(ok)
            self.assertIsNone(bal)
            self.assert_generic_gateway_error(msg)

            # /app billing checkout, confirm, cancel, and Trial non-OTP
            ok, msg, p, inv = self.billing.initiate_subscription_checkout(
                self.app_user_token, "pro", 7, self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
                trial=True,
            )
            self.assertFalse(ok)
            self.assertIsNone(p)
            self.assertIsNone(inv)
            self.assert_generic_gateway_error(msg)

            ok, msg, inv = self.billing.confirm_subscription_checkout(self.app_user_token, checkout_id, valid_otp)
            self.assertFalse(ok)
            self.assertIsNone(inv)
            self.assert_generic_gateway_error(msg)

            ok, msg = self.billing.cancel_subscription_checkout(self.app_user_token, checkout_id)
            self.assertFalse(ok)
            self.assert_generic_gateway_error(msg)

            # /work card login, session resolve, and worker operations
            ok, msg, tok = self.work.login_worker_with_card(
                self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
            )
            self.assertFalse(ok)
            self.assertIsNone(tok)
            self.assert_generic_gateway_error(msg)

            role, info, err = self.work.resolve_work_session(self.worker_token)
            self.assertIsNone(role)
            self.assertIsNone(info)
            self.assert_generic_gateway_error(err)

            for fn, args in (
                (self.work.get_worker_snapshot, (self.worker_token,)),
                (self.work.spin_mini_slot, (self.worker_token, "coin", 1)),
                (self.work.claim_quick_job, (self.worker_token, "review_prompt")),
                (self.work.refresh_curate_challenge, (self.worker_token,)),
                (self.work.submit_curate_answer, (self.worker_token, "A")),
                (self.work.get_worker_work_inbox, (self.worker_token,)),
                (self.work.mark_work_inbox_read, (self.worker_token, "missing")),
                (self.work.delete_work_inbox_message, (self.worker_token, "missing")),
            ):
                res = fn(*args)
                self.assertFalse(res[0], fn.__name__)
                self.assert_generic_gateway_error(res[1])

            # Shop operations (SHOP_TOPUP & SHOP_CASHOUT)
            for res in (
                self.shop.get_shop_snapshot(self.worker_token, client="full-test"),
                self.shop.preview_shop(self.worker_token, "topup", 5_000, client="full-test"),
                self.shop.confirm_shop(self.worker_token, shop_quote, 5_000, client="full-test"),
                self.shop.confirm_shop(self.worker_token, cashout_quote, 100, client="full-test"),
            ):
                self.assertEqual(res, (False, self.shop.SHOP_ERROR, None))

        # Exact byte and mtime equality across all ledgers, journals, and session stores
        after_files = self.snapshot_files()
        self.assertEqual(after_files, before_files)

        # Defensive guard: even a non-WRKS- worker token is NOT deleted by _resolve_session_unlocked
        sessions = json.loads((self.root / "work_sessions.json").read_bytes())
        legacy_tok = "LEGACY-worker-tok"
        sessions["sessions"][legacy_tok] = dict(sessions["sessions"][self.worker_token])
        (self.root / "work_sessions.json").write_text(json.dumps(sessions), encoding="utf-8")
        before_with_legacy = (
            (self.root / "work_sessions.json").read_bytes(),
            (self.root / "work_sessions.json").stat().st_mtime_ns,
        )
        with self.work._profile_state_lock():
            store = self.work._load_profiles_unlocked()
            role, info, err = self.work._resolve_session_unlocked(legacy_tok, store)
        self.assertIsNone(role)
        self.assertIsNone(info)
        self.assert_generic_gateway_error(err)
        self.assertEqual(
            (
                (self.root / "work_sessions.json").read_bytes(),
                (self.root / "work_sessions.json").stat().st_mtime_ns,
            ),
            before_with_legacy,
        )

    def test_transition_back_to_normal_restores_routes_gateway_and_preserves_sessions(self):
        # Cycle through web_only -> full -> normal
        self.set_status(bank_state="web_only")
        self.assertEqual(self.client.get("/bank/").status_code, 503)
        self.set_status(bank_state="full")
        self.assertFalse(self.bank.is_bank_gateway_available())
        self.assertEqual(self.client.get("/api/bank/health").status_code, 503)

        self.set_status(bank_state="normal")
        self.assertTrue(self.bank.is_bank_gateway_available())
        self.assertEqual(self.client.get("/bank/").status_code, 200)
        self.assertEqual(self.client.get("/api/bank/health").json()["status"], "ok")
        self.assertIn("subscription_tax_pct", self.client.get("/api/bank/tax-info").json())
        with self.client.websocket_connect("/bank/queue/join") as ws:
            self.assertEqual(ws.receive_json(), {"portal": "/bank"})

        # Existing sessions across /bank, /work, and /app remain valid without re-login
        self.assertEqual(self.bank.get_bank_session_user(self.alice_bank_token)["username"], "alice")
        self.assertEqual(self.auth.get_session_user(self.app_user_token)["username"], "buyer")
        role, info, err = self.work.resolve_work_session(self.worker_token)
        self.assertEqual((role, err), ("worker", ""))
        self.assertEqual(info["bank_username"], "alice")

        # Gateway checkout and Shop resume cleanly
        ok, msg, pending, _ = self.billing.initiate_subscription_checkout(
            self.app_user_token, "pro", 7, self.card["card_number_raw"], self.card["expiry"], self.card["cvv"],
        )
        self.assertTrue(ok, msg)
        self.assertTrue(self.billing.cancel_subscription_checkout(self.app_user_token, pending["checkout_id"])[0])
        ok, msg, quote = self.shop.preview_shop(self.worker_token, "topup", 5_000)
        self.assertTrue(ok, msg)
        self.assertTrue(self.shop.confirm_shop(self.worker_token, quote, 5_000)[0])

    def test_fail_closed_standalone_and_no_circular_imports(self):
        # Global freeze blocks gateway even when bank_state is normal
        self.set_status(global_frozen=True, bank_state="normal")
        self.assertFalse(self.bank.is_bank_gateway_available())
        self.assert_frozen_api(self.client.get("/api/bank/health"))

        # BridgeUnavailable & malformed reply & non-callable checker fail closed
        self.bridge.call.side_effect = BridgeUnavailable("disconnect")
        self.assertFalse(self.bank.is_bank_gateway_available())
        self.bridge.call.side_effect = None
        self.bridge.call.return_value = {"ok": True, "global_frozen": False, "bank_freeze": "bad"}
        self.assertFalse(self.bank.is_bank_gateway_available())
        self.bank.set_control_plane_client(object())
        self.assertFalse(self.bank.is_bank_gateway_available())

        # Standalone (client is None) bypasses freeze checks
        self.bank.set_control_plane_client(None)
        del self.app.state.control_plane_client
        self.assertTrue(self.bank.is_bank_gateway_available())
        self.assertEqual(self.client.get("/bank/").status_code, 200)
        self.assertEqual(self.client.get("/api/bank/health").status_code, 200)

        # AST import check: bank_service.py must not import main or control_plane*
        tree = ast.parse(Path(self.bank.__file__).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        imported.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        roots = {name.split(".")[0] for name in imported}
        self.assertNotIn("main", roots)
        self.assertFalse(any(name.startswith("control_plane") for name in roots))

    def test_serve_portal_wires_and_clears_bank_gateway_client(self):
        fake_client = Mock()
        seen_during_run = []

        def fake_uvicorn_run(app, **_kwargs):
            seen_during_run.append((app.state.control_plane_client, self.bank.get_control_plane_client()))

        with (patch.object(self.main, "_get_portal_app", return_value=self.app),
              patch("control_plane_ipc.read_bootstrap", return_value=self.credentials),
              patch.object(BridgeClient, "connect", return_value=fake_client),
              patch.object(uvicorn, "run", side_effect=fake_uvicorn_run),
              patch("builtins.print")):
            self.main._serve_portal(paired=True)

        self.assertEqual(seen_during_run, [(fake_client, fake_client)])
        self.assertIsNone(self.bank.get_control_plane_client())
        fake_client.close.assert_called_once_with()

    def test_real_ipc_drives_middleware_and_gateway_enforcement(self):
        vault = control.dev_vault
        with patch.multiple(
            vault,
            DATA_FOLDER=str(self.root),
            VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.root / "dev_vault_audit.jsonl"),
            _vault_sessions={},
        ):
            with vault._vault_lock:
                vault_token = vault._create_vault_session_unlocked(token_bytes(64))
            authority = control.ControlAuthority()
            ipc_app = FastAPI()
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
                listener.listen()
                BridgeServer(authority, self.credentials, port=port).install(ipc_app)
                server = uvicorn.Server(uvicorn.Config(ipc_app, http="h11", log_level="critical", access_log=False))
                worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
                worker.start()
                try:
                    bridge = BridgeClient.connect(self.credentials, port=port, startup_timeout=5)
                    try:
                        self.app.state.control_plane_client = bridge
                        self.bank.set_control_plane_client(bridge)
                        req = bridge.call("request", {"bundle": control.SOVEREIGN})
                        [(pub_id, _)] = authority.operator_panel(vault_token)["pending"]
                        self.assertTrue(authority.operator_action(vault_token, "approve", pub_id))
                        grant = bridge.call("poll", {"request_id": req["request_id"]})["grant_id"]
                        token = bridge.call("redeem", {"grant_id": grant})["token"]

                        for cap, mode, expect_http, expect_gw in (
                            (control.BANK_FREEZE_ENABLE, "web_only", 503, True),
                            (control.BANK_FREEZE_ENABLE, "full", 503, False),
                            (control.BANK_FREEZE_DISABLE, "normal", 200, True),
                        ):
                            authz = bridge.call("authorize_action", {"token": token, "capability": cap})
                            self.assertTrue(authz["ok"])
                            res = bridge.execute_bank_freeze(
                                token=token,
                                capability=cap,
                                vault_epoch=authz["vault_epoch"],
                                mode=mode,
                                confirmation=control.BANK_FREEZE_CONFIRMATIONS[(cap, mode)],
                                idempotency_key=uuid4().hex,
                                commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                            )
                            self.assertTrue(res["ok"])
                            self.assertEqual(self.client.get("/bank/").status_code, expect_http)
                            self.assertEqual(self.client.get("/api/bank/health").status_code, expect_http)
                            self.assertIs(self.bank.is_bank_gateway_available(), expect_gw)
                            self.assertIs(self.bank.gateway_validate_merchant_account("merchant")["valid"], expect_gw)
                    finally:
                        bridge.close()
                finally:
                    server.should_exit = True
                    worker.join(5)
                    self.assertFalse(worker.is_alive())


CONTROL_ORIGIN = "http://control.localhost:7860"


class BankFreezeWebTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-freeze-web-")))
        self.vault = control.dev_vault
        self.audit = root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            self.vault,
            DATA_FOLDER=str(root),
            VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit),
            _vault_sessions={},
        ))
        self.vault_token = self.open_vault()
        self.authority = control.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        self.request_id, self.token = self.issue(control.SOVEREIGN)

        app = FastAPI()
        app.state.control_plane_client = self.bridge
        self.gateway = web.ControlBrowser()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(app, 7860)
        # HTTPX needs HTTPS to send Secure cookies; gateway validates literal HTTP Origin.
        self.browser = TestClient(app, base_url="https://control.localhost:7860", client=("127.0.0.1", 12345))
        self.addCleanup(self.browser.close)
        self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")

    def open_vault(self):
        with self.vault._vault_lock:
            return self.vault._create_vault_session_unlocked(token_bytes(64))

    def issue(self, bundle=control.SOVEREIGN):
        request_id = self.bridge.call("request", {"bundle": bundle})["request_id"]
        [(public_id, _)] = self.authority.operator_panel(self.vault_token)["pending"]
        self.assertTrue(self.authority.operator_action(self.vault_token, "approve", public_id))
        grant = self.bridge.call("poll", {"request_id": request_id})["grant_id"]
        return request_id, self.bridge.call("redeem", {"grant_id": grant})["token"]

    def status(self):
        return self.bridge.call("freeze_status", {})

    def audit_events(self):
        if not self.audit.exists():
            return []
        events = [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()]
        return [event for event in events if event["action"] in ("CONTROL_EXECUTE_START", "CONTROL_EXECUTE")]

    def web_form(self, capability=control.BANK_FREEZE_ENABLE, mode="web_only", *, token=None, confirmation=None, key=None):
        if confirmation is None:
            confirmation = control.BANK_FREEZE_CONFIRMATIONS[(capability, mode)]
        return {
            "csrf": web._nonce(self.gateway.key, token or self.token, "freeze"),
            "capability": capability,
            "mode": mode,
            "confirmation": confirmation,
            "idempotency_key": uuid4().hex if key is None else key,
        }

    def post_freeze(self, form, *, path=web.FREEZE_PATH, **headers):
        return self.browser.post(path, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def assert_web_denied(self, response, status=403, *, clear=False):
        self.assertEqual(response.status_code, status)
        if response.headers["content-type"].startswith("text/plain"):
            self.assertEqual(response.text, "Akses ditolak.")
        else:
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        if clear:
            cookie = response.headers["set-cookie"]
            for item in (web.SESSION_COOKIE, "Max-Age=0", "Secure", "HttpOnly", "SameSite=strict", "Path=/"):
                self.assertIn(item, cookie)
        else:
            self.assertNotIn("set-cookie", response.headers)

    def test_denies_observer_operator_and_invalid_sessions(self):
        before = self.status()
        # Missing cookie clears SESSION_COOKIE
        self.browser.cookies.clear()
        self.assert_web_denied(self.post_freeze(self.web_form()), clear=True)
        # Malformed cookie clears SESSION_COOKIE
        self.browser.cookies.set(web.SESSION_COOKIE, "invalid", domain="control.localhost", path="/")
        self.assert_web_denied(self.post_freeze(self.web_form()), clear=True)

        # Observer and Operator get 403 and do not see Kontrol Sistem / bank freeze UI
        for bundle in (control.OBSERVER, control.OPERATOR):
            _, token = self.issue(bundle)
            self.browser.cookies.set(web.SESSION_COOKIE, token, domain="control.localhost", path="/")
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('id="tab-system"', page.text)
            self.assertNotIn('id="bank-freeze-card"', page.text)
            self.assertNotIn('id="bank-freeze-details"', page.text)
            for capability, mode in (
                (control.BANK_FREEZE_ENABLE, "web_only"),
                (control.BANK_FREEZE_ENABLE, "full"),
                (control.BANK_FREEZE_DISABLE, "normal"),
            ):
                with self.subTest(bundle=bundle, capability=capability, mode=mode):
                    self.bridge.call.reset_mock()
                    self.assert_web_denied(self.post_freeze(self.web_form(capability, mode, token=token)))
                    self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list], ["authorize_action"])
                    self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], token)

        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_validates_host_origin_csrf_mode_confirmation_and_scope_separation(self):
        before = self.status()
        form = self.web_form()
        app_csrf = web._nonce(self.gateway.key, self.token, "freeze-app")

        self.bridge.call.reset_mock()
        self.assert_web_denied(self.post_freeze(form, Host="wrong.localhost:7860"))
        self.assert_web_denied(self.post_freeze(form, Origin="http://wrong.localhost:7860"))
        self.assert_web_denied(self.browser.post(web.FREEZE_PATH, data=form))
        self.assert_web_denied(self.post_freeze({**form, "csrf": "0" * 64}))
        self.assert_web_denied(self.post_freeze({**form, "csrf": app_csrf}))
        # bank.freeze.* sent to /control/api/freeze-app is rejected
        self.assert_web_denied(self.post_freeze({**form, "csrf": app_csrf}, path=web.APP_FREEZE_PATH))
        self.bridge.call.assert_not_called()

        # Invalid confirmation, mode, missing/extra fields, and bad idempotency_key -> 400
        for bad_fields in (
            {"confirmation": "FREEZE BANK"},
            {"confirmation": "FREEZE BANK FULL"},
            {"confirmation": "freeze bank web"},
            {"confirmation": "FREEZE BANK WEB "},
            {"confirmation": "UNFREEZE BANK"},
            {"mode": "invalid"},
            {"mode": "full"},
            {"mode": "normal"},
            {"idempotency_key": "bad"},
        ):
            with self.subTest(bad_fields=bad_fields):
                self.assert_web_denied(self.post_freeze({**form, **bad_fields}), 400)
        self.bridge.call.reset_mock()
        self.assert_web_denied(self.post_freeze({**form, "extra": "1"}), 403)
        self.bridge.call.assert_not_called()
        missing_mode = {k: v for k, v in form.items() if k != "mode"}
        self.assert_web_denied(self.post_freeze(missing_mode), 400)

        # Global freeze rejects extra mode field with 400
        global_with_mode = {
            "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
            "capability": control.FREEZE_ENABLE,
            "mode": "web_only",
            "confirmation": "FREEZE",
            "idempotency_key": uuid4().hex,
        }
        self.assert_web_denied(self.post_freeze(global_with_mode), 400)
        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_transitions_normal_web_only_full_web_only_normal_and_idempotency(self):
        initial = self.status()
        key_web = uuid4().hex
        key_full = uuid4().hex
        key_back_web = uuid4().hex
        key_normal = uuid4().hex

        web_form = self.web_form(control.BANK_FREEZE_ENABLE, "web_only", key=key_web)
        r1 = self.post_freeze(web_form)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["outcome"], "succeeded")
        self.assertEqual(self.status()["bank_freeze"]["state"], "web_only")
        self.assertFalse(self.status()["frozen"])
        self.assertFalse(self.status()["app_freeze"]["frozen"])
        self.assertEqual(self.status()["changed_at"], initial["changed_at"])

        # Conflict when reusing key with different mode, capability, global, or /app freeze
        self.assert_web_denied(self.post_freeze(self.web_form(control.BANK_FREEZE_ENABLE, "full", key=key_web)), 409)
        self.assert_web_denied(self.post_freeze(self.web_form(control.BANK_FREEZE_DISABLE, "normal", key=key_web)), 409)
        self.assert_web_denied(self.post_freeze({
            "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
            "capability": control.FREEZE_ENABLE,
            "confirmation": "FREEZE",
            "idempotency_key": key_web,
        }), 409)
        self.assert_web_denied(self.post_freeze({
            "csrf": web._nonce(self.gateway.key, self.token, "freeze-app"),
            "capability": control.APP_FREEZE_ENABLE,
            "confirmation": "FREEZE APP",
            "idempotency_key": key_web,
        }, path=web.APP_FREEZE_PATH), 409)

        # Escalate to full -> downgrade to web_only -> unfreeze to normal
        full_form = self.web_form(control.BANK_FREEZE_ENABLE, "full", key=key_full)
        r2 = self.post_freeze(full_form)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(self.status()["bank_freeze"]["state"], "full")

        back_web_form = self.web_form(control.BANK_FREEZE_ENABLE, "web_only", key=key_back_web)
        r3 = self.post_freeze(back_web_form)
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(self.status()["bank_freeze"]["state"], "web_only")

        normal_form = self.web_form(control.BANK_FREEZE_DISABLE, "normal", key=key_normal)
        r4 = self.post_freeze(normal_form)
        self.assertEqual(r4.status_code, 200)
        final = self.status()
        self.assertEqual(final["bank_freeze"]["state"], "normal")
        self.assertFalse(final["frozen"])
        self.assertFalse(final["app_freeze"]["frozen"])
        self.assertEqual(final["changed_at"], initial["changed_at"])

        # Exact replays return original result without changing state or adding audits
        for form, original in ((web_form, r1), (full_form, r2), (back_web_form, r3), (normal_form, r4)):
            replay = self.post_freeze(form)
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json(), original.json())
        self.assertEqual(self.status(), final)
        self.assertEqual(len(self.audit_events()), 8)

    def test_cancels_at_commit_and_deletes_cookie_on_session_or_ipc_loss(self):
        self.assertEqual(self.post_freeze(self.web_form(control.BANK_FREEZE_ENABLE, "full")).status_code, 200)
        for invalidate in ("expire", "revoke", "lock", "disconnect"):
            with self.subTest(invalidate=invalidate):
                self.vault_token = self.open_vault()
                request_id, self.token = self.issue(control.SOVEREIGN)
                self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")
                before = self.authority._bank_freeze_changed_at
                record = self.vault.record_control_plane_audit

                def interrupt(event, *args):
                    record(event, *args)
                    if event != "execute_start":
                        return
                    if invalidate == "expire":
                        self.authority._sessions[request_id].deadline = control.monotonic()
                    elif invalidate == "revoke":
                        self.authority.revoke(self.vault_token, request_id)
                    elif invalidate == "lock":
                        self.authority.lock_vault(self.vault_token)
                    else:
                        self.authority.mark_bridge_lost()

                def call(operation, body):
                    reply = self.authority.peer_call(operation, body)
                    if invalidate == "disconnect" and operation == "execute_bank_freeze":
                        raise BridgeUnavailable("synthetic disconnect before commit")
                    return reply

                with (patch.object(self.vault, "record_control_plane_audit", side_effect=interrupt),
                      patch.object(self.bridge, "call", side_effect=call)):
                    response = self.post_freeze(self.web_form(control.BANK_FREEZE_DISABLE, "normal"))
                self.assert_web_denied(response, clear=True)
                self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
                self.assertEqual(self.authority._bank_freeze_state, "full")
                self.assertEqual(self.authority._bank_freeze_changed_at, before)
                self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_dashboard_and_refresh_render_bank_freeze_matrix_and_valid_csp(self):
        expected_hash = b64encode(sha256(web._DASHBOARD_SCRIPT.encode()).digest()).decode("ascii")
        expected_actions = {
            "normal": [
                (control.BANK_FREEZE_ENABLE, "web_only", "FREEZE BANK WEB"),
                (control.BANK_FREEZE_ENABLE, "full", "FREEZE BANK FULL"),
            ],
            "web_only": [
                (control.BANK_FREEZE_ENABLE, "full", "FREEZE BANK FULL"),
                (control.BANK_FREEZE_DISABLE, "normal", "UNFREEZE BANK"),
            ],
            "full": [
                (control.BANK_FREEZE_ENABLE, "web_only", "FREEZE BANK WEB"),
                (control.BANK_FREEZE_DISABLE, "normal", "UNFREEZE BANK"),
            ],
        }
        expected_badges = {
            "normal": ">NORMAL<",
            "web_only": ">FROZEN (Web/API)<",
            "full": ">FROZEN (Penuh)<",
        }
        for global_frozen in (False, True):
            self.assertEqual(
                self.post_freeze({
                    "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
                    "capability": control.FREEZE_ENABLE if global_frozen else control.FREEZE_DISABLE,
                    "confirmation": "FREEZE" if global_frozen else "UNFREEZE",
                    "idempotency_key": uuid4().hex,
                }).status_code,
                200,
            )
            for bank_state in control.BANK_FREEZE_STATES:
                with self.subTest(global_frozen=global_frozen, bank_state=bank_state):
                    cap = control.BANK_FREEZE_DISABLE if bank_state == "normal" else control.BANK_FREEZE_ENABLE
                    self.assertEqual(self.post_freeze(self.web_form(cap, bank_state)).status_code, 200)
                    status = self.status()
                    for path in (web.CONTROL_PATH, web.STATUS_SUMMARY_PATH):
                        resp = self.browser.get(path, headers={"Accept": "text/html"})
                        self.assertEqual(resp.status_code, 200)
                        self.assertEqual(resp.headers["cache-control"], "no-store")
                        self.assertEqual(resp.headers["x-frame-options"], "DENY")
                        page = resp.text
                        if path == web.CONTROL_PATH:
                            self.assertIn(f"script-src 'sha256-{expected_hash}'",
                                          resp.headers["content-security-policy"])
                            self.assertIn('id="bank-freeze-details"', page)
                            self.assertIn('id="bank-freeze-impact"', page)
                            self.assertIn("<svg ", page.split('id="bank-freeze-details"', 1)[1])
                            self.assertIn('data-bank-freeze-input', page)
                        self.assertIn('id="tab-system"', page)
                        self.assertIn("bank.freeze.enable, bank.freeze.disable", page)
                        match = re.search(
                            r'<article class="dashboard-card freeze-controls" id="bank-freeze-card">(.*?)</article>',
                            page, re.S,
                        )
                        self.assertIsNotNone(match)
                        card = match[1]
                        self.assertIn(expected_badges[bank_state], card)
                        self.assertIn(f'datetime="{status["bank_freeze"]["changed_at"]}"', card)
                        self.assertIn(" WIB</time>", card)
                        self.assertEqual("ditahan oleh Freeze Global" in card, global_frozen)
                        forms = re.findall(r'<form method="post" action="/control/api/freeze" data-bank-freeze-form>(.*?)</form>',
                                           card, re.S)
                        self.assertEqual(len(forms), 2)
                        parsed = []
                        for fhtml in forms:
                            fields = dict(re.findall(r'name="(\w+)" value="([^"]+)"', fhtml))
                            self.assertEqual(fields["csrf"], web._nonce(self.gateway.key, self.token, "freeze"))
                            self.assertTrue(control.valid_execution_key(fields["idempotency_key"]))
                            word = re.search(r'data-confirm-word="([^"]+)"', fhtml)[1]
                            parsed.append((fields["capability"], fields["mode"], word))
                        self.assertEqual(parsed, expected_actions[bank_state])
                        summary = page.split('id="panel-summary"', 1)[1].split('id="panel-system"', 1)[0]
                        if not global_frozen and bank_state != "normal":
                            self.assertIn(expected_badges[bank_state], summary)
                        else:
                            self.assertNotIn(">FROZEN (Web/API)<", summary)
                            self.assertNotIn(">FROZEN (Penuh)<", summary)
                        self.assertNotIn(">FROZEN<", summary)


if __name__ == "__main__":
    unittest.main()
