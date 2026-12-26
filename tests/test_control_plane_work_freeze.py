"""Freeze /work Tahap 2A–2C authority, RAM state, IPC contract, audit allowlist, middleware, and web UI tests."""

import ast
import asyncio
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from hashlib import sha256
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
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
import gradio
from starlette.testclient import WebSocketDenialResponse
import uvicorn

import control_plane as control
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeServer, BridgeUnavailable
import control_plane_web as web


CONTROL_ORIGIN = "http://control.localhost:7860"


class WorkFreezeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-freeze-")))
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

    def work_body(self, capability, confirmation=None, **overrides):
        if confirmation is None:
            confirmation = control.WORK_FREEZE_CONFIRMATIONS[capability]
        return {
            "capability": capability,
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "confirmation": confirmation,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **overrides,
        }

    def execute_work(self, capability, confirmation=None, **overrides):
        return self.bridge.call("execute_freeze", self.work_body(capability, confirmation, **overrides))

    def execute_other(self, capability, **overrides):
        return self.bridge.call("execute_freeze", {
            "capability": capability,
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **overrides,
        })

    def status(self):
        return self.bridge.call("freeze_status", {})

    def audit_events(self):
        if not self.audit.exists():
            return []
        events = [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()]
        return [event for event in events if event["action"] in ("CONTROL_EXECUTE_START", "CONTROL_EXECUTE")]

    def test_only_sovereign_with_current_epoch_can_access_work_freeze(self):
        self.assertEqual(len(control.BUNDLE_CAPABILITIES[control.SOVEREIGN]), 11)
        self.assertEqual(
            control.BUNDLE_CAPABILITIES[control.SOVEREIGN],
            (
                control.STATUS_READ,
                control.FREEZE_ENABLE,
                control.FREEZE_DISABLE,
                control.APP_FREEZE_ENABLE,
                control.APP_FREEZE_DISABLE,
                control.BANK_FREEZE_ENABLE,
                control.BANK_FREEZE_DISABLE,
                control.WORK_FREEZE_ENABLE,
                control.WORK_FREEZE_DISABLE,
                control.WORK_ADMIN_SESSION_REVOKE,
                control.WORK_ECONOMY_POLICY,
            ),
        )
        before = self.status()
        for bundle in (control.OBSERVER, control.OPERATOR):
            self.assertNotIn(control.WORK_FREEZE_ENABLE, control.BUNDLE_CAPABILITIES[bundle])
            self.assertNotIn(control.WORK_FREEZE_DISABLE, control.BUNDLE_CAPABILITIES[bundle])
            _, token = self.issue(self.authority, self.bridge, bundle)
            for capability in control.WORK_FREEZE_CAPABILITIES:
                with self.subTest(bundle=bundle, capability=capability):
                    self.assertFalse(self.bridge.allows(token, capability))
                    self.assertEqual(
                        self.bridge.call("authorize_action", {"token": token, "capability": capability}),
                        {"ok": False, "session_active": True},
                    )
                    self.assertEqual(self.execute_work(capability, token=token), {"ok": False})

        # Stale vault_epoch rejected
        self.assertEqual(
            self.execute_work(control.WORK_FREEZE_ENABLE, vault_epoch=self.authority.vault_epoch + 1),
            {"ok": False},
        )
        # execute_bank_freeze rejects work.freeze.*
        for capability in control.WORK_FREEZE_CAPABILITIES:
            self.assertEqual(
                self.bridge.call("execute_bank_freeze", {
                    "capability": capability,
                    "token": self.token,
                    "vault_epoch": self.authority.vault_epoch,
                    "mode": "normal",
                    "confirmation": control.WORK_FREEZE_CONFIRMATIONS[capability],
                    "idempotency_key": uuid4().hex,
                    "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
                }),
                {"ok": False},
            )
        self.assertEqual(self.status(), before)
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/work"))
        self.assertEqual(self.audit_events(), [])

    def test_explicit_confirmation_and_payload_validation(self):
        before = self.status()
        invalid_pairs = (
            (control.WORK_FREEZE_ENABLE, "freeze work"),
            (control.WORK_FREEZE_ENABLE, "Freeze Work"),
            (control.WORK_FREEZE_ENABLE, "FREEZE WORK "),
            (control.WORK_FREEZE_ENABLE, " FREEZE WORK"),
            (control.WORK_FREEZE_ENABLE, "UNFREEZE WORK"),
            (control.WORK_FREEZE_ENABLE, "FREEZE"),
            (control.WORK_FREEZE_ENABLE, "FREEZE APP"),
            (control.WORK_FREEZE_ENABLE, "FREEZE BANK WEB"),
            (control.WORK_FREEZE_ENABLE, "FREEZE W\u00d6RK"),
            (control.WORK_FREEZE_ENABLE, "FREEZE WORK \u2713"),
            (control.WORK_FREEZE_ENABLE, "FR\u0415\u0415Z\u0415 WORK"),  # Cyrillic homoglyphs
            (control.WORK_FREEZE_ENABLE, None),
            (control.WORK_FREEZE_ENABLE, True),
            (control.WORK_FREEZE_ENABLE, 123),
            (control.WORK_FREEZE_ENABLE, b"FREEZE WORK"),
            (control.WORK_FREEZE_DISABLE, "unfreeze work"),
            (control.WORK_FREEZE_DISABLE, "Unfreeze Work"),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE WORK "),
            (control.WORK_FREEZE_DISABLE, " UNFREEZE WORK"),
            (control.WORK_FREEZE_DISABLE, "FREEZE WORK"),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE"),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE APP"),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE BANK"),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE W\u00d6RK"),
            (control.WORK_FREEZE_DISABLE, None),
            (control.WORK_FREEZE_DISABLE, False),
            (control.APP_FREEZE_ENABLE, "FREEZE WORK"),
            (control.FREEZE_ENABLE, "FREEZE WORK"),
        )
        for capability, confirmation in invalid_pairs:
            with self.subTest(capability=capability, confirmation=confirmation):
                self.assertFalse(control.valid_work_freeze_confirmation(capability, confirmation))
                self.assertEqual(
                    self.bridge.call("execute_freeze", {
                        "capability": capability,
                        "token": self.token,
                        "vault_epoch": self.authority.vault_epoch,
                        "confirmation": confirmation,
                        "idempotency_key": uuid4().hex,
                        "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
                    }),
                    {"ok": False},
                )

        # Missing confirmation, extra field, bad idempotency_key, bad commit_deadline
        valid = self.work_body(control.WORK_FREEZE_ENABLE)
        missing = dict(valid)
        missing.pop("confirmation")
        self.assertEqual(self.bridge.call("execute_freeze", missing), {"ok": False})
        self.assertEqual(self.bridge.call("execute_freeze", {**valid, "extra": 1}), {"ok": False})
        self.assertEqual(self.bridge.call("execute_freeze", {**valid, "idempotency_key": "bad"}), {"ok": False})
        now = control.monotonic()
        for bad_deadline in (now - 0.1, now, now + control.ACTION_COMMIT_SECONDS + 0.5, True, "1"):
            self.assertEqual(
                self.bridge.call("execute_freeze", {**valid, "commit_deadline": bad_deadline}),
                {"ok": False},
            )

        # Existing Global and /app freeze retain their exact 5-key contract (reject confirmation)
        for capability in (control.FREEZE_ENABLE, control.APP_FREEZE_ENABLE):
            self.assertEqual(self.execute_other(capability, confirmation="FREEZE"), {"ok": False})

        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

        # Confirm Global and /app still succeed with their 5-key contract
        self.assertTrue(self.execute_other(control.APP_FREEZE_ENABLE)["ok"])
        self.assertTrue(self.execute_other(control.APP_FREEZE_DISABLE)["ok"])
        self.assertTrue(self.execute_other(control.FREEZE_ENABLE)["ok"])
        self.assertTrue(self.execute_other(control.FREEZE_DISABLE)["ok"])

    def test_independence_from_global_app_bank_and_global_umbrella(self):
        initial = self.status()
        self.assertEqual(initial["work_freeze"], {
            "frozen": False,
            "changed_at": initial["changed_at"],
            "effective_frozen": False,
        })
        self.assertEqual(datetime.fromisoformat(initial["work_freeze"]["changed_at"]).utcoffset(), timedelta(0))
        changed_at = datetime.fromisoformat(initial["work_freeze"]["changed_at"]) + timedelta(seconds=5)
        with patch.object(control, "datetime", wraps=datetime) as clock:
            clock.now.return_value = changed_at
            self.assertTrue(self.execute_work(control.WORK_FREEZE_ENABLE)["ok"])
        frozen = self.status()
        self.assertEqual(frozen["work_freeze"], {
            "frozen": True,
            "changed_at": changed_at.isoformat(),
            "effective_frozen": True,
        })
        # Global, /app, and /bank untouched
        self.assertEqual(frozen["frozen"], initial["frozen"])
        self.assertEqual(frozen["changed_at"], initial["changed_at"])
        self.assertEqual(frozen["app_freeze"], initial["app_freeze"])
        self.assertEqual(frozen["bank_freeze"], initial["bank_freeze"])
        self.assertTrue(self.bridge.portal_requests_allowed(scope="global"))
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/app"))
        self.assertTrue(self.bridge.bank_requests_allowed(surface="web"))
        self.assertTrue(self.bridge.bank_requests_allowed(surface="gateway"))
        self.assertFalse(self.bridge.portal_requests_allowed(scope="/work"))

        # No-op enable preserves changed_at
        later = changed_at + timedelta(seconds=10)
        with patch.object(control, "datetime", wraps=datetime) as clock:
            clock.now.return_value = later
            self.assertTrue(self.execute_work(control.WORK_FREEZE_ENABLE)["ok"])
        self.assertEqual(self.status()["work_freeze"]["changed_at"], changed_at.isoformat())

        # Toggling /app and /bank does not touch work_freeze
        work_snapshot = self.status()["work_freeze"]
        self.assertTrue(self.execute_other(control.APP_FREEZE_ENABLE)["ok"])
        self.assertTrue(self.bridge.execute_bank_freeze(
            token=self.token,
            capability=control.BANK_FREEZE_ENABLE,
            vault_epoch=self.authority.vault_epoch,
            mode=control.BANK_FREEZE_STATE_FULL,
            confirmation="FREEZE BANK FULL",
            idempotency_key=uuid4().hex,
            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
        )["ok"])
        self.assertEqual(self.status()["work_freeze"], work_snapshot)
        self.assertTrue(self.execute_other(control.APP_FREEZE_DISABLE)["ok"])
        self.assertTrue(self.bridge.execute_bank_freeze(
            token=self.token,
            capability=control.BANK_FREEZE_DISABLE,
            vault_epoch=self.authority.vault_epoch,
            mode=control.BANK_FREEZE_STATE_NORMAL,
            confirmation="UNFREEZE BANK",
            idempotency_key=uuid4().hex,
            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
        )["ok"])
        self.assertEqual(self.status()["work_freeze"], work_snapshot)

        # Reset /work to normal before umbrella matrix
        self.assertTrue(self.execute_work(control.WORK_FREEZE_DISABLE)["ok"])
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/work"))

        # Full Global x /work matrix
        steps = (
            (control.FREEZE_ENABLE, None, True, False),
            (control.WORK_FREEZE_ENABLE, "FREEZE WORK", True, True),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE WORK", True, False),
            (control.WORK_FREEZE_ENABLE, "FREEZE WORK", True, True),
            (control.FREEZE_DISABLE, None, False, True),
            (control.WORK_FREEZE_DISABLE, "UNFREEZE WORK", False, False),
        )
        for capability, confirmation, global_frozen, work_frozen in steps:
            with self.subTest(capability=capability, global_frozen=global_frozen, work_frozen=work_frozen):
                before = self.status()
                if confirmation is None:
                    self.assertTrue(self.execute_other(capability)["ok"])
                else:
                    self.assertTrue(self.execute_work(capability, confirmation)["ok"])
                after = self.status()
                self.assertIs(after["frozen"], global_frozen)
                self.assertIs(after["work_freeze"]["frozen"], work_frozen)
                self.assertIs(after["work_freeze"]["effective_frozen"], global_frozen or work_frozen)
                self.assertIs(self.bridge.portal_requests_allowed(scope="global"), not global_frozen)
                self.assertIs(self.bridge.portal_requests_allowed(scope="/app"), not global_frozen)
                self.assertIs(self.bridge.portal_requests_allowed(scope="/work"), not (global_frozen or work_frozen))
                if capability in control.FREEZE_CAPABILITIES:
                    self.assertEqual(after["work_freeze"]["changed_at"], before["work_freeze"]["changed_at"])
                else:
                    self.assertEqual(after["changed_at"], before["changed_at"])
                    self.assertEqual(after["app_freeze"], before["app_freeze"])
                    self.assertEqual(after["bank_freeze"], before["bank_freeze"])

    def test_work_freeze_survives_session_end_and_vault_lock_until_restart(self):
        self.assertTrue(self.execute_work(control.WORK_FREEZE_ENABLE)["ok"])
        frozen = self.status()
        self.assertTrue(frozen["work_freeze"]["frozen"])

        # Session revocation keeps work_freeze
        self.assertTrue(self.authority.revoke(self.vault_token, self.request_id))
        self.assertFalse(self.bridge.allows(self.token, control.STATUS_READ))
        self.assertEqual(self.status(), frozen)

        # Session expiry keeps work_freeze
        second_req, second_token = self.issue(self.authority, self.bridge)
        self.authority._sessions[second_req].deadline = control.monotonic()
        self.authority.expire()
        self.assertFalse(self.bridge.allows(second_token, control.STATUS_READ))
        self.assertEqual(self.status(), frozen)

        # Vault lock & reopen keeps work_freeze
        self.authority.lock_vault(self.vault_token)
        self.assertFalse(self.vault.is_vault_unlocked(self.vault_token))
        self.assertEqual(self.status(), frozen)
        reopened = self.open_vault()
        self.assertTrue(self.vault.is_vault_unlocked(reopened))
        self.assertEqual(self.status(), frozen)

        # Full authority restart resets to NORMAL
        restarted = control.ControlAuthority()
        self.assertTrue(restarted.bind_bridge())
        self.bridge.call.side_effect = restarted.peer_call
        status = self.status()
        self.assertIs(status["frozen"], False)
        self.assertEqual(status["work_freeze"], {
            "frozen": False,
            "changed_at": status["changed_at"],
            "effective_frozen": False,
        })
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/work"))
        self.assertFalse(self.bridge.allows(self.token, control.WORK_FREEZE_ENABLE))

    def test_idempotency_conflicts_cross_scope_and_shared_128_limit(self):
        key = uuid4().hex
        enabled = self.execute_work(control.WORK_FREEZE_ENABLE, idempotency_key=key)
        self.assertTrue(enabled["ok"])
        frozen = self.status()
        # Exact replay returns original response without changing timestamp or adding audit
        self.assertEqual(self.execute_work(control.WORK_FREEZE_ENABLE, idempotency_key=key), enabled)
        self.assertEqual(self.status(), frozen)
        # Reusing key across different capability / scope conflicts
        self.assertEqual(
            self.execute_work(control.WORK_FREEZE_DISABLE, idempotency_key=key),
            {"ok": False, "reason": "conflict"},
        )
        for other_cap in (control.FREEZE_ENABLE, control.APP_FREEZE_ENABLE):
            self.assertEqual(
                self.execute_other(other_cap, idempotency_key=key),
                {"ok": False, "reason": "conflict"},
            )
        self.assertEqual(
            self.bridge.call("execute_bank_freeze", {
                "capability": control.BANK_FREEZE_ENABLE,
                "token": self.token,
                "vault_epoch": self.authority.vault_epoch,
                "mode": control.BANK_FREEZE_STATE_WEB_ONLY,
                "confirmation": "FREEZE BANK WEB",
                "idempotency_key": key,
                "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            }),
            {"ok": False, "reason": "conflict"},
        )
        self.assertEqual(
            self.bridge.call("execute_work_admin_session_revoke", {
                "token": self.token,
                "vault_epoch": self.authority.vault_epoch,
                "target_id": "admin_a",
                "confirmation": control.WORK_ADMIN_SESSION_REVOKE_CONFIRMATION,
                "idempotency_key": key,
                "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            }),
            {"ok": False, "reason": "conflict"},
        )
        # Replay remains valid after a subsequent unfreeze
        self.assertTrue(self.execute_work(control.WORK_FREEZE_DISABLE)["ok"])
        normal = self.status()
        self.assertEqual(self.execute_work(control.WORK_FREEZE_ENABLE, idempotency_key=key), enabled)
        self.assertEqual(self.status(), normal)
        self.assertEqual(len(self.audit_events()), 4)

        # Separate session has independent idempotency namespace
        _, other_token = self.issue(self.authority, self.bridge)
        self.assertTrue(self.execute_other(control.FREEZE_ENABLE, idempotency_key=key, token=other_token)["ok"])
        self.assertEqual(
            self.execute_work(control.WORK_FREEZE_ENABLE, idempotency_key=key, token=other_token),
            {"ok": False, "reason": "conflict"},
        )

        # Shared 128-key cap across actions in the same session (other_token already has 1 key)
        for index in range(control.MAX_SESSION_EXECUTIONS - 1):
            cap = control.WORK_FREEZE_ENABLE if index % 2 == 0 else control.APP_FREEZE_DISABLE
            if cap == control.WORK_FREEZE_ENABLE:
                res = self.execute_work(cap, token=other_token)
            else:
                res = self.execute_other(cap, token=other_token)
            self.assertTrue(res["ok"], index)
        self.assertEqual(
            self.execute_work(control.WORK_FREEZE_DISABLE, token=other_token),
            {"ok": False, "reason": "limit"},
        )

    def test_pre_commit_cancellation_and_pending_conflict(self):
        for invalidate in ("revoke", "lock", "expire"):
            with self.subTest(invalidate=invalidate):
                self.vault_token = self.open_vault()
                request_id, self.token = self.issue(self.authority, self.bridge)
                before = self.status()
                started, resume = Event(), Event()
                record = self.vault.record_control_plane_audit

                def pause(event, *args):
                    record(event, *args)
                    if event == "execute_start":
                        started.set()
                        resume.wait(5)

                key = uuid4().hex
                with (patch.object(self.vault, "record_control_plane_audit", side_effect=pause),
                      ThreadPoolExecutor(max_workers=2) as pool):
                    future = pool.submit(self.execute_work, control.WORK_FREEZE_ENABLE, idempotency_key=key)
                    try:
                        self.assertTrue(started.wait(5))
                        self.assertEqual(
                            self.execute_work(control.WORK_FREEZE_ENABLE, idempotency_key=key),
                            {"ok": False, "reason": "conflict"},
                        )
                        if invalidate == "revoke":
                            self.assertTrue(pool.submit(self.authority.revoke, self.vault_token, request_id).result(3))
                        elif invalidate == "lock":
                            pool.submit(self.authority.lock_vault, self.vault_token).result(3)
                        else:
                            self.authority._sessions[request_id].deadline = control.monotonic()
                    finally:
                        resume.set()
                    decision = future.result(5)
                self.assertEqual(decision["outcome"], "rejected")
                self.assertEqual(decision["reason"], "denied")
                self.assertEqual(self.status(), before)
                self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_elapsed_commit_deadline_and_ipc_loss_cancel_work_unfreeze(self):
        self.assertTrue(self.execute_work(control.WORK_FREEZE_ENABLE)["ok"])
        before = self.status()
        record = self.vault.record_control_plane_audit
        body = self.work_body(control.WORK_FREEZE_DISABLE)
        now = control.monotonic
        audited = False

        def cross_deadline(event, *args):
            nonlocal audited
            record(event, *args)
            audited |= event == "execute_start"

        with (patch.object(self.vault, "record_control_plane_audit", side_effect=cross_deadline),
              patch.object(control, "monotonic", side_effect=lambda: body["commit_deadline"] if audited else now())):
            decision = self.bridge.call("execute_freeze", body)
        self.assertEqual(decision["outcome"], "rejected")
        self.assertEqual(self.status(), before)

        def disconnect(event, *args):
            record(event, *args)
            if event == "execute_start":
                self.authority.mark_bridge_lost()

        with patch.object(self.vault, "record_control_plane_audit", side_effect=disconnect):
            self.assertEqual(self.execute_work(control.WORK_FREEZE_DISABLE)["outcome"], "rejected")
        self.assertTrue(self.authority._work_frozen)
        self.assertEqual(self.status(), {"ok": False})
        self.assertFalse(self.bridge.portal_requests_allowed(scope="/work"))

    def test_failed_start_audit_prevents_mutation_and_redacts_errors(self):
        record = self.vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(self.vault_token)
            record(event, *args)

        before = self.status()
        with (patch.object(self.vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs("control_plane", level="ERROR") as logged):
            decision = self.execute_work(control.WORK_FREEZE_ENABLE)
        self.assertEqual(decision["outcome"], "failed")
        self.assertEqual(decision["reason"], "storage")
        self.assertNotIn(self.vault_token, str(decision) + "\n".join(logged.output))
        self.assertEqual(self.status(), before)
        self.assertEqual([event["action"] for event in self.audit_events()], ["CONTROL_EXECUTE"])

    def test_portal_requests_allowed_work_scope_fails_closed(self):
        base_ok = {
            "ok": True,
            "frozen": False,
            "app_freeze": {"frozen": False, "effective_frozen": False},
            "work_freeze": {"frozen": False, "effective_frozen": False},
        }
        with patch.object(self.bridge, "call", return_value=base_ok):
            self.assertTrue(self.bridge.portal_requests_allowed(scope="/work"))
            self.assertTrue(self.bridge.portal_requests_allowed(scope="/app"))
            self.assertTrue(self.bridge.portal_requests_allowed(scope="global"))
            self.assertFalse(self.bridge.portal_requests_allowed(scope="/unknown"))

        # Only /work frozen -> global and /app remain allowed
        work_only = {**base_ok, "work_freeze": {"frozen": True, "effective_frozen": True}}
        with patch.object(self.bridge, "call", return_value=work_only):
            self.assertFalse(self.bridge.portal_requests_allowed(scope="/work"))
            self.assertTrue(self.bridge.portal_requests_allowed(scope="/app"))
            self.assertTrue(self.bridge.portal_requests_allowed(scope="global"))

        bad_payloads = (
            None,
            [],
            "ok",
            {"ok": False, "frozen": False, "work_freeze": {"frozen": False, "effective_frozen": False}},
            {"ok": True, "frozen": True, "work_freeze": {"frozen": False, "effective_frozen": False}},
            {"ok": True, "frozen": None, "work_freeze": {"frozen": False, "effective_frozen": False}},
            {"ok": True, "frozen": 0, "work_freeze": {"frozen": False, "effective_frozen": False}},
            {"ok": True, "frozen": False},
            {"ok": True, "frozen": False, "work_freeze": None},
            {"ok": True, "frozen": False, "work_freeze": {}},
            {"ok": True, "frozen": False, "work_freeze": "normal"},
            {"ok": True, "frozen": False, "work_freeze": {"frozen": False, "effective_frozen": True}},
            {"ok": True, "frozen": False, "work_freeze": {"frozen": True, "effective_frozen": False}},
            {"ok": True, "frozen": False, "work_freeze": {"frozen": 0, "effective_frozen": 0}},
        )
        for payload in bad_payloads:
            with self.subTest(payload=payload), patch.object(self.bridge, "call", return_value=payload):
                self.assertFalse(self.bridge.portal_requests_allowed(scope="/work"))

        with patch.object(self.bridge, "call", side_effect=BridgeUnavailable("down")):
            self.assertFalse(self.bridge.portal_requests_allowed(scope="/work"))

    def test_audit_allowlist_redaction_and_dev_vault_import_isolation(self):
        expected, keys = [], []
        for capability in control.WORK_FREEZE_CAPABILITIES:
            key = uuid4().hex
            keys.append(key)
            result = self.execute_work(capability, idempotency_key=key)
            self.assertTrue(result["ok"])
            self.assertEqual(UUID(result["execution_id"]).version, 4)
            for action, outcome in (("CONTROL_EXECUTE_START", "started"), ("CONTROL_EXECUTE", "succeeded")):
                expected.append((action, "Control Plane", "vault", {
                    "outcome": outcome,
                    "capability": capability,
                    "correlation_id": result["execution_id"],
                }))
        self.assertEqual(
            [(e["action"], e["target"], e["module"], e["details"]) for e in self.audit_events()],
            expected,
        )
        raw_log = self.audit.read_text(encoding="utf-8")
        for secret in (
            self.token,
            self.vault_token,
            self.credentials.secret.hex(),
            "FREEZE WORK",
            "UNFREEZE WORK",
            *keys,
        ):
            self.assertNotIn(secret, raw_log)

        for event_type, outcome in (
            ("approve", "approved"),
            ("work_session_elevation_request", "requested"),
            ("issue", "issued"),
        ):
            for capability in control.WORK_FREEZE_CAPABILITIES:
                with self.assertRaises(ValueError):
                    self.vault.record_control_plane_audit(event_type, outcome, capability, uuid4())
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("execute_start", "started", self.token, uuid4())

        # AST import isolation check on dev_vault.py
        tree = ast.parse(Path(self.vault.__file__).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        imported.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {
            "main", "auth", "bank_service", "billing", "settings_store", "credit_system", "generator",
            "ui", "bank_portal", "work_portal", "work_service", "vault",
        }
        self.assertFalse({name.split(".")[0] for name in imported} & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in imported))

    def test_real_ipc_transports_work_freeze_and_clamps_deadline(self):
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
                    for capability, expected_frozen in (
                        (control.WORK_FREEZE_ENABLE, True),
                        (control.WORK_FREEZE_DISABLE, False),
                    ):
                        self.assertTrue(bridge.allows(token, capability))
                        authz = bridge.call("authorize_action", {"token": token, "capability": capability})
                        self.assertTrue(authz["ok"])
                        result = bridge.execute_work_freeze(
                            token=token,
                            capability=capability,
                            vault_epoch=authz["vault_epoch"],
                            confirmation=control.WORK_FREEZE_CONFIRMATIONS[capability],
                            idempotency_key=uuid4().hex,
                            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                        )
                        self.assertTrue(result["ok"])
                        status = bridge.call("freeze_status", {})
                        self.assertIn("app_freeze", status)
                        self.assertIn("bank_freeze", status)
                        self.assertIs(status["frozen"], False)
                        self.assertIs(status["work_freeze"]["frozen"], expected_frozen)
                        self.assertIs(status["work_freeze"]["effective_frozen"], expected_frozen)
                        self.assertTrue(bridge.portal_requests_allowed(scope="global"))
                        self.assertTrue(bridge.portal_requests_allowed(scope="/app"))
                        self.assertIs(bridge.portal_requests_allowed(scope="/work"), not expected_frozen)

                    # Verify _COMMIT_OPERATIONS clamps far commit_deadline cleanly
                    authz = bridge.call("authorize_action", {"token": token, "capability": control.WORK_FREEZE_ENABLE})
                    with patch.object(bridge, "_exchange", wraps=bridge._exchange) as exchange:
                        far_deadline = control.monotonic() + 10.0
                        res = bridge.execute_work_freeze(
                            token=token,
                            capability=control.WORK_FREEZE_ENABLE,
                            vault_epoch=authz["vault_epoch"],
                            confirmation="FREEZE WORK",
                            idempotency_key=uuid4().hex,
                            commit_deadline=far_deadline,
                        )
                        self.assertEqual(res, {"ok": False})
                        sent_body = exchange.call_args.args[1]
                        self.assertLess(sent_body["commit_deadline"], far_deadline)
                        self.assertLessEqual(sent_body["commit_deadline"], control.monotonic() + bridge._timeout)

                    old_timeout = bridge._timeout
                    bridge._timeout = 0.5
                    try:
                        with patch.object(bridge, "_exchange", wraps=bridge._exchange) as exchange:
                            far_deadline = control.monotonic() + 10.0
                            res = bridge.execute_work_freeze(
                                token=token,
                                capability=control.WORK_FREEZE_ENABLE,
                                vault_epoch=authz["vault_epoch"],
                                confirmation="FREEZE WORK",
                                idempotency_key=uuid4().hex,
                                commit_deadline=far_deadline,
                            )
                            self.assertTrue(res["ok"])
                            sent_body = exchange.call_args.args[1]
                            self.assertLess(sent_body["commit_deadline"], far_deadline)
                            self.assertFalse(bridge.portal_requests_allowed(scope="/work"))
                    finally:
                        bridge._timeout = old_timeout
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())


class WorkFreezeMiddlewareTests(unittest.TestCase):
    _internal_terms = ("control plane", "sovereign", "vault", "7861", "freeze", "frozen", "ipc", "paired")

    def setUp(self):
        import main

        self.main = main
        demo = SimpleNamespace(queue=lambda: None)
        modules = {
            "ui": SimpleNamespace(demo=demo),
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=""),
            "work_portal": SimpleNamespace(WORK_JS="", work_demo=demo),
            "vault": SimpleNamespace(VAULT_CSS="", VAULT_JS="", vault_demo=demo),
        }
        with (patch.dict(sys.modules, modules),
              patch.object(gradio, "mount_gradio_app", side_effect=self.mount_portal)):
            self.app = main._create_portal_app()
        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock()
        self.app.state.control_plane_client = self.bridge
        self.set_status(work_frozen=True)
        self.client = TestClient(
            self.app,
            base_url="http://127.0.0.1:7860",
            client=("127.0.0.1", 12345),
            follow_redirects=False,
        )
        self.addCleanup(self.client.close)

    @staticmethod
    def mount_portal(app, _demo, *, path, **_kwargs):
        portal = FastAPI()

        @portal.get("/")
        def home():
            return {"portal": path}

        if path == "/work":
            @portal.get("/gradio_api/session")
            def session(request: Request):
                from fastapi.responses import JSONResponse
                import work_service

                role, info, err = work_service.resolve_work_session(request.cookies.get("work-session"))
                if not role:
                    return JSONResponse({"ok": False, "error": err or "unauthorized"}, status_code=401)
                return {"ok": True, "role": role, "info": info}

        @portal.websocket("/queue/join")
        async def queue(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_json({"portal": path})
            await websocket.close()

        app.mount(path, portal)
        return app

    def set_status(self, *, global_frozen=False, app_frozen=False, bank_state="normal", work_frozen=False):
        bank_frozen = bank_state != "normal"
        effective_bank_state = "full" if global_frozen or bank_state == "full" else bank_state
        bank_payload = {
            "ok": True,
            "global_frozen": global_frozen,
            "bank_freeze": {
                "state": bank_state,
                "frozen": bank_frozen,
                "effective_frozen": global_frozen or bank_frozen,
                "effective_state": effective_bank_state,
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

        def respond(op, _body):
            if op == "bank_freeze_status":
                return bank_payload
            return freeze_payload

        self.bridge.call.side_effect = respond
        self.bridge.call.return_value = freeze_payload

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
        for term in self._internal_terms:
            self.assertNotIn(term, lowered)

    def test_work_paths_are_matched_by_segment_after_normalization(self):
        for path in ("/work", "/work/", "/WORK", "/WoRk//assets//coin.webp", "/%77ORK%2F%2Fextra", "//WoRk///"):
            with self.subTest(path=path):
                self.assert_frozen_html(self.client.get(f"http://127.0.0.1:7860{path}"))
        for path in ("/work2", "/worker", "/api/work2/health", "/api/other/work"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_work_api_and_sse_denials_return_503_json(self):
        cases = (
            ("POST", "/WoRk//GrAdIo_ApI///queue/join", {}),
            ("GET", "/work/gradio_api/queue/data", {"Accept": "text/event-stream"}),
            ("GET", "/work/", {"Accept": "text/event-stream"}),
            ("GET", "/work/", {"Accept": "application/json"}),
            ("GET", "/work/config", {}),
            ("GET", "/work/config/", {}),
            ("POST", "/work/login", {}),
            ("GET", "/work/manifest.json", {}),
            ("GET", "/work/monitoring/summary", {}),
            ("GET", "/work/openapi.json", {}),
            ("GET", "/api/work", {}),
            ("GET", "/api/work/", {}),
            ("GET", "/api/work/health", {}),
            ("GET", "/API//WORK///status", {}),
        )
        for method, path, headers in cases:
            with self.subTest(method=method, path=path, headers=headers):
                self.assert_frozen_api(self.client.request(method, path, headers=headers))

    def test_work_websocket_denial_503_and_fallback_close_1013(self):
        with self.assertRaises(WebSocketDenialResponse) as denied:
            with self.client.websocket_connect("/WORK//QUEUE/join"):
                self.fail("The frozen /work WebSocket upgrade was accepted")
        self.assert_frozen_api(denied.exception)

        sent = []

        async def run_ws_fallback():
            middleware = self.main._GlobalFreezeMiddleware(self.app)
            scope = {
                "type": "websocket",
                "path": "/work/queue/join",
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

        with self.client.websocket_connect("/app/queue/join") as websocket:
            self.assertEqual(websocket.receive_json(), {"portal": "/app"})
        with self.client.websocket_connect("/bank/queue/join") as websocket:
            self.assertEqual(websocket.receive_json(), {"portal": "/bank"})

        self.set_status()
        with self.client.websocket_connect("/work/queue/join") as websocket:
            self.assertEqual(websocket.receive_json(), {"portal": "/work"})

    def test_work_freeze_leaves_other_portals_and_recovery_routes_available(self):
        for portal in ("app", "bank", "vault"):
            with self.subTest(portal=portal):
                self.assertEqual(self.client.get(f"/{portal}").status_code, 307)
                self.assertEqual(self.client.get(f"/{portal}/").json(), {"portal": f"/{portal}"})
        self.assertEqual(self.client.get("/api/bank/health").json()["status"], "ok")
        with patch("bank_service.gateway_get_tax_info", return_value={"tax": 11}):
            self.assertEqual(self.client.get("/api/bank/tax-info").json(), {"tax": 11})

        self.bridge.call.reset_mock()
        control_url = "http://control.localhost:7860/control"
        self.assertEqual(self.client.get(control_url).status_code, 307)
        self.assertIn("Access Restricted", self.client.get(control_url + "/").text)
        self.assertEqual(self.client.get(control_url + "/api/status").status_code, 403)
        self.assertEqual(self.client.get("/vault/").status_code, 200)
        self.assertEqual(
            self.client.post("/vault/api/account-deletion/preview", json={"username": "alice"}).status_code,
            401,
        )
        with patch.object(self.main, "audit_vault_backup") as audit:
            backup = self.client.post("/vault/api/backup/restore/execute")
        self.assertEqual(backup.status_code, 400)
        audit.assert_called_once_with("VAULT_BACKUP_RESTORE", False, "CONFIRMATION_REQUIRED", required=True)
        self.bridge.call.assert_not_called()

    def test_global_and_work_freeze_priority_matrix(self):
        for global_frozen, work_frozen in ((False, False), (False, True), (True, True), (True, False)):
            with self.subTest(global_frozen=global_frozen, work_frozen=work_frozen):
                self.set_status(global_frozen=global_frozen, work_frozen=work_frozen)
                self.bridge.call.reset_mock()
                work_status = 503 if global_frozen or work_frozen else 200
                work_api_status = 503 if global_frozen or work_frozen else 404
                other_status = 503 if global_frozen else 200
                for path, expected in (
                    ("/work/", work_status),
                    ("/api/work/health", work_api_status),
                    ("/app/", other_status),
                    ("/bank/", other_status),
                    ("/api/bank/health", other_status),
                ):
                    self.assertEqual(self.client.get(path).status_code, expected, path)
                self.assertEqual(
                    [call.args for call in self.bridge.call.call_args_list],
                    [
                        ("freeze_status", {}),
                        ("freeze_status", {}),
                        ("freeze_status", {}),
                        ("bank_freeze_status", {}),
                        ("bank_freeze_status", {}),
                    ],
                )

    def test_uncertain_status_and_ipc_disconnect_fail_closed(self):
        for status in ({"ok": False}, {"ok": True, "frozen": None}):
            with self.subTest(status=status):
                self.bridge.call.side_effect = None
                self.bridge.call.return_value = status
                for path in ("/work/", "/api/work/health", "/app/", "/bank/", "/api/bank/health"):
                    self.assertEqual(self.client.get(path).status_code, 503)

        malformed_work_statuses = (
            "__missing__",
            None,
            {},
            {"frozen": False},
            {"frozen": False, "effective_frozen": True},
            {"frozen": True, "effective_frozen": False},
        )
        for work_status in malformed_work_statuses:
            with self.subTest(work_status=work_status):
                self.set_status()
                default_respond = self.bridge.call.side_effect

                def work_malformed(op, body, _ws=work_status, _default=default_respond):
                    if op == "freeze_status":
                        payload = {
                            "ok": True,
                            "frozen": False,
                            "app_freeze": {"frozen": False, "effective_frozen": False},
                        }
                        if _ws != "__missing__":
                            payload["work_freeze"] = _ws
                        return payload
                    return _default(op, body)

                self.bridge.call.side_effect = work_malformed
                self.assertEqual(self.client.get("/work/").status_code, 503)
                self.assert_frozen_api(self.client.get("/api/work/health"))
                self.assertEqual(self.client.get("/app/").status_code, 200)
                self.assertEqual(self.client.get("/api/bank/health").status_code, 200)

        self.set_status()
        self.assertEqual(self.client.get("/work/").status_code, 200)
        self.bridge.call.side_effect = BridgeUnavailable("synthetic IPC disconnect")
        self.assert_frozen_html(self.client.get("/work/"))
        self.assert_frozen_api(self.client.get("/work/gradio_api/queue/data", headers={"Accept": "text/event-stream"}))
        self.assert_frozen_api(self.client.get("/api/work/status"))
        self.assertEqual(self.client.get("/app/").status_code, 503)
        self.assert_frozen_api(self.client.get("/api/bank/health"))
        self.assertEqual(self.client.get("/vault/").status_code, 200)

    def test_standalone_admits_work_requests_without_freeze_checks(self):
        del self.app.state.control_plane_client
        with (patch.object(self.main, "_get_portal_app", return_value=self.app),
              patch.object(BridgeClient, "connect") as connect,
              patch.object(uvicorn, "run") as serve,
              patch("builtins.print")):
            self.main._serve_portal(paired=False)
        serve.assert_called_once()
        self.assertIs(serve.call_args.args[0], self.app)
        self.assertEqual(self.client.get("/work/").status_code, 200)
        self.assertEqual(self.client.get("/app/").status_code, 200)
        self.assertEqual(self.client.get("/api/bank/health").status_code, 200)
        connect.assert_not_called()
        self.bridge.call.assert_not_called()

    def test_work_sessions_and_profiles_survive_freeze_and_unfreeze(self):
        import work_service

        synthetic_card = {
            "bank_username": "alice",
            "account_number": "9999000011112222",
            "holder_name": "ALICE",
            "card_last4": "2222",
            "card_fingerprint": "fp-alice-synthetic",
        }
        with TemporaryDirectory(prefix="celeste-work-session-") as data:
            root = Path(data)
            with patch.multiple(
                work_service,
                WORK_USERS_PATH=str(root / "work_users.json"),
                WORK_SESSIONS_PATH=str(root / "work_sessions.json"),
                WORK_PROFILES_PATH=str(root / "work_profiles.json"),
                WORK_SETTINGS_PATH=str(root / "work_settings.json"),
                WORK_SECRET_PATH=str(root / ".work_browser_secret"),
                _sync_to_dev_vault=Mock(),
                recover_shop_journal=Mock(),
                is_bank_gateway_available=Mock(return_value=True),
                gateway_verify_debit_card=Mock(return_value=(True, "ok", synthetic_card)),
                gateway_check_card_binding=Mock(return_value=(True, "ok", synthetic_card)),
            ):
                password = "synthetic work freeze password"
                ok, msg, admin_token = work_service.setup_first_work_admin("work_admin", password, password)
                self.assertTrue(ok, msg)
                ok, msg, worker_token = work_service.login_worker_with_card("9999000011112222", "12/30", "123")
                self.assertTrue(ok, msg)
                self.assertTrue(worker_token.startswith("WRKS-"))

                self.set_status()
                path = "/work/gradio_api/session"
                self.client.cookies.set("work-session", worker_token)
                before = self.client.get(path)
                self.assertEqual(before.status_code, 200)
                self.assertEqual(before.json()["role"], "worker")
                self.assertEqual(before.json()["info"]["bank_username"], "alice")

                tracked = ("work_sessions.json", "work_profiles.json", "work_users.json")
                files = {name: ((root / name).read_bytes(), (root / name).stat().st_mtime_ns) for name in tracked}

                self.set_status(work_frozen=True)
                denied = self.client.get(path)
                self.assert_frozen_api(denied)
                self.assertNotIn("set-cookie", denied.headers)
                self.assert_frozen_html(self.client.get("/work/"))
                self.assertEqual(
                    {name: ((root / name).read_bytes(), (root / name).stat().st_mtime_ns) for name in tracked},
                    files,
                )

                self.set_status()
                self.assertEqual(
                    {name: ((root / name).read_bytes(), (root / name).stat().st_mtime_ns) for name in tracked},
                    files,
                )

                after_worker = self.client.get(path)
                self.assertEqual(after_worker.status_code, 200)
                self.assertEqual(after_worker.json(), before.json())
                self.assertEqual(self.client.cookies["work-session"], worker_token)

                self.client.cookies.set("work-session", admin_token)
                after_admin = self.client.get(path)
                self.assertEqual(after_admin.status_code, 200)
                self.assertEqual(after_admin.json()["role"], "work_admin")
                self.assertEqual(after_admin.json()["info"]["username"], "work_admin")

                sessions_data = json.loads((root / "work_sessions.json").read_text(encoding="utf-8"))
                self.assertIn(worker_token, sessions_data["sessions"])
                self.assertIn(admin_token, sessions_data["sessions"])
                self.assertEqual((root / "work_profiles.json").read_bytes(), files["work_profiles.json"][0])

    def test_real_ipc_drives_work_freeze_middleware(self):
        vault = control.dev_vault
        with TemporaryDirectory(prefix="celeste-work-freeze-ipc-") as data:
            root = Path(data)
            with patch.multiple(
                vault,
                DATA_FOLDER=str(root),
                VAULT_PATH=str(root / "dev_vault.enc.json"),
                VAULT_AUDIT_LOG_PATH=str(root / "dev_vault_audit.jsonl"),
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
                            req = bridge.call("request", {"bundle": control.SOVEREIGN})
                            [(pub_id, _)] = authority.operator_panel(vault_token)["pending"]
                            self.assertTrue(authority.operator_action(vault_token, "approve", pub_id))
                            grant = bridge.call("poll", {"request_id": req["request_id"]})["grant_id"]
                            token = bridge.call("redeem", {"grant_id": grant})["token"]

                            # Enable Freeze /work
                            authz = bridge.call("authorize_action", {"token": token, "capability": control.WORK_FREEZE_ENABLE})
                            self.assertTrue(authz["ok"])
                            res = bridge.execute_work_freeze(
                                token=token,
                                capability=control.WORK_FREEZE_ENABLE,
                                vault_epoch=authz["vault_epoch"],
                                confirmation=control.WORK_FREEZE_CONFIRMATIONS[control.WORK_FREEZE_ENABLE],
                                idempotency_key=uuid4().hex,
                                commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                            )
                            self.assertTrue(res["ok"])
                            self.assert_frozen_html(self.client.get("/work/"))
                            self.assert_frozen_api(self.client.get("/work/config"))
                            self.assert_frozen_api(self.client.get("/api/work/health"))
                            with self.assertRaises(WebSocketDenialResponse) as denied:
                                with self.client.websocket_connect("/work/queue/join"):
                                    self.fail("Frozen /work WebSocket upgrade was accepted")
                            self.assert_frozen_api(denied.exception)
                            for open_path in ("/app/", "/bank/", "/api/bank/health", "/vault/"):
                                self.assertEqual(self.client.get(open_path).status_code, 200, open_path)

                            # Disable Freeze /work
                            authz = bridge.call("authorize_action", {"token": token, "capability": control.WORK_FREEZE_DISABLE})
                            self.assertTrue(authz["ok"])
                            res = bridge.execute_work_freeze(
                                token=token,
                                capability=control.WORK_FREEZE_DISABLE,
                                vault_epoch=authz["vault_epoch"],
                                confirmation=control.WORK_FREEZE_CONFIRMATIONS[control.WORK_FREEZE_DISABLE],
                                idempotency_key=uuid4().hex,
                                commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                            )
                            self.assertTrue(res["ok"])
                            self.assertEqual(self.client.get("/work/").status_code, 200)
                            with self.client.websocket_connect("/work/queue/join") as websocket:
                                self.assertEqual(websocket.receive_json(), {"portal": "/work"})

                            # Global Freeze blocks /work even while work_freeze is NORMAL
                            for cap, expected_work in (
                                (control.FREEZE_ENABLE, 503),
                                (control.FREEZE_DISABLE, 200),
                            ):
                                authz = bridge.call("authorize_action", {"token": token, "capability": cap})
                                self.assertTrue(authz["ok"])
                                res = bridge.call("execute_freeze", {
                                    "capability": cap,
                                    "token": token,
                                    "vault_epoch": authz["vault_epoch"],
                                    "idempotency_key": uuid4().hex,
                                    "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
                                })
                                self.assertTrue(res["ok"])
                                self.assertEqual(self.client.get("/work/").status_code, expected_work)
                        finally:
                            bridge.close()
                    finally:
                        server.should_exit = True
                        worker.join(5)
                        self.assertFalse(worker.is_alive())


class WorkFreezeWebTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-freeze-web-")))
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

    def web_form(self, capability=control.WORK_FREEZE_ENABLE, *, token=None, confirmation=None, key=None, purpose="freeze-work"):
        if confirmation is None:
            confirmation = control.WORK_FREEZE_CONFIRMATIONS[capability]
        return {
            "csrf": web._nonce(self.gateway.key, token or self.token, purpose),
            "capability": capability,
            "confirmation": confirmation,
            "idempotency_key": uuid4().hex if key is None else key,
        }

    def post_freeze(self, form, *, path=web.WORK_FREEZE_PATH, **headers):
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
        self.browser.cookies.clear()
        self.assert_web_denied(self.post_freeze(self.web_form()), clear=True)
        self.browser.cookies.set(web.SESSION_COOKIE, "invalid", domain="control.localhost", path="/")
        self.assert_web_denied(self.post_freeze(self.web_form()), clear=True)

        for bundle in (control.OBSERVER, control.OPERATOR):
            _, token = self.issue(bundle)
            self.browser.cookies.set(web.SESSION_COOKIE, token, domain="control.localhost", path="/")
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('id="tab-system"', page.text)
            self.assertNotIn('id="work-freeze-card"', page.text)
            self.assertNotIn('id="work-freeze-details"', page.text)
            for capability in control.WORK_FREEZE_CAPABILITIES:
                with self.subTest(bundle=bundle, capability=capability):
                    self.bridge.call.reset_mock()
                    self.assert_web_denied(self.post_freeze(self.web_form(capability, token=token)))
                    self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list], ["authorize_action"])
                    self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], token)

        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_validates_host_origin_csrf_confirmation_and_scope_separation(self):
        before = self.status()
        form = self.web_form()
        global_csrf = web._nonce(self.gateway.key, self.token, "freeze")
        app_csrf = web._nonce(self.gateway.key, self.token, "freeze-app")

        self.bridge.call.reset_mock()
        self.assert_web_denied(self.post_freeze(form, Host="wrong.localhost:7860"))
        self.assert_web_denied(self.post_freeze(form, Origin="http://wrong.localhost:7860"))
        self.assert_web_denied(self.browser.post(web.WORK_FREEZE_PATH, data=form))
        self.assert_web_denied(self.post_freeze({**form, "csrf": "0" * 64}))
        self.assert_web_denied(self.post_freeze({**form, "csrf": global_csrf}))
        self.assert_web_denied(self.post_freeze({**form, "csrf": app_csrf}))

        # work.freeze.* rejected on /control/api/freeze and /control/api/freeze-app
        for capability in control.WORK_FREEZE_CAPABILITIES:
            self.assert_web_denied(
                self.post_freeze(self.web_form(capability, purpose="freeze"), path=web.FREEZE_PATH)
            )
            self.assert_web_denied(
                self.post_freeze(self.web_form(capability, purpose="freeze-app"), path=web.APP_FREEZE_PATH)
            )

        # system/app/bank freeze capabilities rejected on /control/api/freeze-work
        for other_cap, word in (
            (control.FREEZE_ENABLE, "FREEZE"),
            (control.FREEZE_DISABLE, "UNFREEZE"),
            (control.APP_FREEZE_ENABLE, "FREEZE APP"),
            (control.APP_FREEZE_DISABLE, "UNFREEZE APP"),
            (control.BANK_FREEZE_ENABLE, "FREEZE BANK WEB"),
            (control.BANK_FREEZE_DISABLE, "UNFREEZE BANK"),
        ):
            self.assert_web_denied(self.post_freeze({
                "csrf": web._nonce(self.gateway.key, self.token, "freeze-work"),
                "capability": other_cap,
                "confirmation": word,
                "idempotency_key": uuid4().hex,
            }))
        self.bridge.call.assert_not_called()

        # Invalid confirmations, bad idempotency_key, missing/extra fields
        for bad_fields in (
            {"confirmation": "freeze work"},
            {"confirmation": "Freeze Work"},
            {"confirmation": "FREEZE WORK "},
            {"confirmation": " FREEZE WORK"},
            {"confirmation": "UNFREEZE WORK"},
            {"confirmation": "FREEZE"},
            {"confirmation": "FREEZE APP"},
            {"confirmation": "FREEZE BANK WEB"},
            {"idempotency_key": "bad"},
        ):
            with self.subTest(bad_fields=bad_fields):
                self.assert_web_denied(self.post_freeze({**form, **bad_fields}), 400)
        self.assert_web_denied(
            self.post_freeze({k: v for k, v in form.items() if k != "confirmation"}), 400
        )
        self.bridge.call.reset_mock()
        self.assert_web_denied(self.post_freeze({**form, "extra": "1"}), 403)
        self.bridge.call.assert_not_called()

        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_freeze_unfreeze_flow_independence_and_idempotency_conflicts(self):
        initial = self.status()
        key_on = uuid4().hex
        key_off = uuid4().hex

        enable_form = self.web_form(control.WORK_FREEZE_ENABLE, key=key_on)
        r1 = self.post_freeze(enable_form)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["outcome"], "succeeded")
        after_on = self.status()
        self.assertTrue(after_on["work_freeze"]["frozen"])
        self.assertTrue(after_on["work_freeze"]["effective_frozen"])
        self.assertFalse(after_on["frozen"])
        self.assertFalse(after_on["app_freeze"]["frozen"])
        self.assertEqual(after_on["bank_freeze"]["state"], "normal")
        self.assertEqual(after_on["changed_at"], initial["changed_at"])

        # Conflicts on reusing key across capability or scope
        self.assert_web_denied(
            self.post_freeze(self.web_form(control.WORK_FREEZE_DISABLE, key=key_on)), 409
        )
        self.assert_web_denied(self.post_freeze({
            "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
            "capability": control.FREEZE_ENABLE,
            "confirmation": "FREEZE",
            "idempotency_key": key_on,
        }, path=web.FREEZE_PATH), 409)
        self.assert_web_denied(self.post_freeze({
            "csrf": web._nonce(self.gateway.key, self.token, "freeze-app"),
            "capability": control.APP_FREEZE_ENABLE,
            "confirmation": "FREEZE APP",
            "idempotency_key": key_on,
        }, path=web.APP_FREEZE_PATH), 409)
        self.assert_web_denied(self.post_freeze({
            "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
            "capability": control.BANK_FREEZE_ENABLE,
            "mode": "web_only",
            "confirmation": "FREEZE BANK WEB",
            "idempotency_key": key_on,
        }, path=web.FREEZE_PATH), 409)

        disable_form = self.web_form(control.WORK_FREEZE_DISABLE, key=key_off)
        r2 = self.post_freeze(disable_form)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["outcome"], "succeeded")
        final = self.status()
        self.assertFalse(final["work_freeze"]["frozen"])
        self.assertFalse(final["work_freeze"]["effective_frozen"])
        self.assertFalse(final["frozen"])
        self.assertFalse(final["app_freeze"]["frozen"])
        self.assertEqual(final["bank_freeze"]["state"], "normal")
        self.assertEqual(final["changed_at"], initial["changed_at"])

        # Exact replays return original result without changing state or adding audits
        for form, original in ((enable_form, r1), (disable_form, r2)):
            replay = self.post_freeze(form)
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json(), original.json())
        self.assertEqual(self.status(), final)
        self.assertEqual(len(self.audit_events()), 4)

    def test_cancels_at_commit_and_deletes_cookie_on_session_or_ipc_loss(self):
        self.assertEqual(self.post_freeze(self.web_form(control.WORK_FREEZE_ENABLE)).status_code, 200)
        for invalidate in ("expire", "revoke", "lock", "disconnect"):
            with self.subTest(invalidate=invalidate):
                self.vault_token = self.open_vault()
                request_id, self.token = self.issue(control.SOVEREIGN)
                self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")
                before = self.authority._work_freeze_changed_at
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
                    if invalidate == "disconnect" and operation == "execute_freeze":
                        raise BridgeUnavailable("synthetic disconnect before commit")
                    return reply

                with (patch.object(self.vault, "record_control_plane_audit", side_effect=interrupt),
                      patch.object(self.bridge, "call", side_effect=call)):
                    response = self.post_freeze(self.web_form(control.WORK_FREEZE_DISABLE))
                self.assert_web_denied(response, clear=True)
                self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
                self.assertTrue(self.authority._work_frozen)
                self.assertEqual(self.authority._work_freeze_changed_at, before)
                self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_dashboard_refresh_and_summary_matrix_with_valid_csp(self):
        expected_hash = b64encode(sha256(web._DASHBOARD_SCRIPT.encode()).digest()).decode("ascii")
        _, observer_token = self.issue(control.OBSERVER)
        _, operator_token = self.issue(control.OPERATOR)
        bundle_tokens = (
            (control.OBSERVER, observer_token),
            (control.OPERATOR, operator_token),
            (control.SOVEREIGN, self.token),
        )
        for global_frozen in (False, True):
            self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")
            self.assertEqual(
                self.post_freeze({
                    "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
                    "capability": control.FREEZE_ENABLE if global_frozen else control.FREEZE_DISABLE,
                    "confirmation": "FREEZE" if global_frozen else "UNFREEZE",
                    "idempotency_key": uuid4().hex,
                }, path=web.FREEZE_PATH).status_code,
                200,
            )
            for work_frozen in (False, True):
                with self.subTest(global_frozen=global_frozen, work_frozen=work_frozen):
                    self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")
                    cap = control.WORK_FREEZE_ENABLE if work_frozen else control.WORK_FREEZE_DISABLE
                    self.assertEqual(self.post_freeze(self.web_form(cap)).status_code, 200)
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
                            self.assertIn("frame-ancestors 'none'", resp.headers["content-security-policy"])
                            self.assertIn('id="work-freeze-details"', page)
                            self.assertIn('id="work-freeze-impact"', page)
                            self.assertIn("<svg ", page.split('id="work-freeze-details"', 1)[1])
                            self.assertIn("data-work-freeze-input", page)
                        self.assertIn('id="tab-system"', page)
                        self.assertIn("work.freeze.enable, work.freeze.disable", page)
                        match = re.search(
                            r'<article class="dashboard-card freeze-controls" id="work-freeze-card">(.*?)</article>',
                            page, re.S,
                        )
                        self.assertIsNotNone(match)
                        card = match[1]
                        self.assertIn(">FROZEN<" if work_frozen else ">NORMAL<", card)
                        self.assertIn(f'datetime="{status["work_freeze"]["changed_at"]}"', card)
                        self.assertIn(" WIB</time>", card)
                        self.assertEqual("ditahan oleh Freeze Global" in card, global_frozen)
                        self.assertIn(f'action="{web.WORK_FREEZE_PATH}"', card)
                        self.assertIn(
                            f'name="csrf" value="{web._nonce(self.gateway.key, self.token, "freeze-work")}"',
                            card,
                        )
                        expected_word = "UNFREEZE WORK" if work_frozen else "FREEZE WORK"
                        expected_label = "Unfreeze /work" if work_frozen else "Freeze /work"
                        self.assertIn(f'data-confirm-word="{expected_word}"', card)
                        self.assertIn(f">{expected_label}</button>", card)
                        # work_admin panel stays intact below .freeze-grid
                        self.assertLess(page.index('id="work-freeze-card"'), page.index('id="work-admin-sessions"'))

                    # Verify Ringkasan Status /work badge across all bundles
                    for bundle, btoken in bundle_tokens:
                        self.browser.cookies.set(web.SESSION_COOKIE, btoken, domain="control.localhost", path="/")
                        for path in (web.CONTROL_PATH, web.STATUS_SUMMARY_PATH):
                            resp = self.browser.get(path, headers={"Accept": "text/html"})
                            self.assertEqual(resp.status_code, 200, (bundle, path))
                            # Slice up to the end of panel-summary (before panel-bank / panel-system or end)
                            marker = 'id="panel-summary"'
                            tail = resp.text.split(marker, 1)[1]
                            next_panel = re.search(r'<section class="dashboard-panel"', tail)
                            panel = tail[:next_panel.start()] if next_panel else tail
                            work_card = panel.split('<code class="portal-path">/work</code>', 1)[1].split("</article>", 1)[0]
                            self.assertEqual(">FROZEN<" in work_card, work_frozen and not global_frozen, (bundle, path))
                            self.assertNotIn("http://cdn", resp.text)
                            self.assertNotIn("https://cdn", resp.text)
        self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")

    def test_authorized_summary_rejects_missing_or_malformed_work_freeze(self):
        real_call = self.authority.peer_call
        for bad_work in (None, "normal", MISSING := object()):
            with self.subTest(bad_work=bad_work):
                def call(op, body, _bad=bad_work):
                    reply = real_call(op, body)
                    if op == "freeze_status" and reply.get("ok"):
                        reply = dict(reply)
                        if _bad is MISSING:
                            reply.pop("work_freeze", None)
                        else:
                            reply["work_freeze"] = _bad
                    return reply

                with patch.object(self.bridge, "call", side_effect=call):
                    resp = self.browser.get(web.CONTROL_PATH)
                    self.assertEqual(resp.status_code, 403)
                    self.assertIn("Max-Age=0", resp.headers["set-cookie"])
                self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")


if __name__ == "__main__":
    unittest.main()
