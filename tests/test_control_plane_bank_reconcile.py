"""Isolated coverage of Control Plane Tahap 3A /bank payment reconciliation authority."""

import ast
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import uvicorn

import bank_service
import control_plane as control
import control_plane_actions as actions
import control_plane_ipc as ipc
import control_plane_status as cp_status
import control_plane_web as web
import dev_vault
from file_lock import get_process_file_lock, write_json_atomic


CAPABILITY = control.BANK_PAYMENT_RECONCILE
OP_REFUND = control.BANK_PAYMENT_RECONCILE_OP_REFUND
OP_CANCEL = control.BANK_PAYMENT_RECONCILE_OP_CANCEL_INTENT
PAYMENT_ID = "BPAY-20261226120000-ABCD"
OTHER_PAYMENT_ID = "BPAY-20261226120001-EF12"
INTENT_ID = "BPI-1234ABCD"
OTHER_INTENT_ID = "BPI-9876FEDC"
VAULT_ORIGIN = "http://127.0.0.1:7861"
PRIVATE_VALUES = (
    "private-payer-alice",
    "private-merchant-celeste",
    "private-pan-9999111122223333",
    "private-cvv-842",
    "private-amount-750000",
    "private-otp-hash-abcdef123456",
    "private-bank-token-xyz",
)


class BankPaymentReconcileAuthorityTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-reconcile-")))
        self.ledger = self.root / "bank_ledger.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        self.seed_ledger()
        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.after_stage = Mock()
        self.preparer = Mock(side_effect=self.prepare)
        self.authority = control.ControlAuthority(prepare_bank_payment_reconcile=self.preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def seed_ledger(self):
        write_json_atomic(str(self.ledger), {
            "payments": [
                {
                    "payment_id": PAYMENT_ID,
                    "payer_username": PRIVATE_VALUES[0],
                    "merchant_username": PRIVATE_VALUES[1],
                    "total_charged_rp": 750000,
                    "status": "SETTLED",
                    "needs_reconciliation": True,
                },
                {
                    "payment_id": OTHER_PAYMENT_ID,
                    "payer_username": PRIVATE_VALUES[0],
                    "merchant_username": PRIVATE_VALUES[1],
                    "total_charged_rp": 250000,
                    "status": "SETTLED",
                    "needs_reconciliation": True,
                },
            ],
            "payment_intents": {
                INTENT_ID: {
                    "intent_id": INTENT_ID,
                    "payer_username": PRIVATE_VALUES[0],
                    "total_charged_rp": 750000,
                    "otp_hash": PRIVATE_VALUES[5],
                    "status": "pending",
                },
                OTHER_INTENT_ID: {
                    "intent_id": OTHER_INTENT_ID,
                    "payer_username": PRIVATE_VALUES[0],
                    "total_charged_rp": 150000,
                    "otp_hash": PRIVATE_VALUES[5],
                    "status": "pending",
                },
            },
        })
        self.before = self.ledger.read_bytes()

    @contextmanager
    def prepare(self, operation, target_id):
        staged = self.ledger.with_suffix(".tmp")
        with get_process_file_lock(str(self.root / ".bank.lock")):
            payload = json.loads(self.ledger.read_bytes())
            found = False
            if operation == OP_REFUND:
                for entry in payload.get("payments", []):
                    if entry.get("payment_id") == target_id and entry.get("needs_reconciliation"):
                        entry["needs_reconciliation"] = False
                        entry["status"] = "REFUNDED"
                        found = True
                        break
            elif operation == OP_CANCEL:
                intent = payload.get("payment_intents", {}).get(target_id)
                if isinstance(intent, dict) and intent.get("status") == "pending":
                    intent["status"] = "cancelled"
                    found = True
            if not found:
                yield False, None
                return
            try:
                write_json_atomic(str(staged), payload)
                self.after_stage()
                yield True, lambda: os.replace(staged, self.ledger)
            finally:
                staged.unlink(missing_ok=True)

    def issue(self, bundle=control.OPERATOR):
        request = self.call("request", {"bundle": bundle})
        session_id, pairing = request["request_id"], request.get("pairing_code", "")
        if bundle == control.SOVEREIGN:
            public_id = self.call("poll", {"request_id": session_id})["public_id"]
            self.assertTrue(self.authority.operator_action(self.vault_token, "approve", public_id))
        else:
            self.assertTrue(self.authority.approve(self.vault_token, session_id, pairing))
        grant = self.call("poll", {"request_id": session_id})["grant_id"]
        return session_id, self.call("redeem", {"grant_id": grant})["token"], pairing

    def request_step_up(self, **fields):
        return self.call("request_bank_payment_elevation", {
            "token": self.token,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def status(self, token=None):
        return self.call("check_bank_payment_elevation", {"token": token or self.token})["bank_payment_elevation"]

    def revoke(self, token=None, **fields):
        return self.call("revoke_bank_payment_elevation", {"token": token or self.token, **fields})

    def authorize(self, token=None):
        return self.call("authorize_action", {"token": token or self.token, "capability": CAPABILITY})

    def decide(self, action, public_id):
        return self.authority.operator_bank_payment_elevation(self.vault_token, "bank-payment-" + action, public_id)

    def elevate(self):
        self.assertEqual(self.request_step_up(), {"ok": True})
        entry = self.status()
        self.assertEqual(entry["state"], "pending")
        public_id = entry["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(), {
            "ok": True,
            "vault_epoch": self.authority.vault_epoch,
            "bank_payment_elevation_id": public_id,
        })
        return public_id

    def execute(self, elevation_id, operation=OP_REFUND, target_id=PAYMENT_ID, **fields):
        return self.call("execute_bank_payment_reconcile", {
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "bank_payment_elevation_id": elevation_id,
            "operation": operation,
            "target_id": target_id,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def assert_unchanged(self):
        self.assertEqual(self.ledger.read_bytes(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    @contextmanager
    def websocket_bridge(self, credentials):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            app = FastAPI()
            ipc.BridgeServer(self.authority, credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            try:
                bridge = ipc.BridgeClient.connect(credentials, port=port, startup_timeout=5, timeout=0.9)
                try:
                    self.call = bridge.call
                    self.session_id, self.token, _ = self.issue()
                    yield bridge
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

    def test_step_up_required_and_separate_from_operator_app_and_bank_session_elevations(self):
        # Non-Operator bundles cannot request, inspect, revoke, or authorize bank.payment.reconcile.
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            _, token, _ = self.issue(bundle)
            self.assertFalse(self.request_step_up(token=token)["ok"])
            self.assertFalse(self.authorize(token)["ok"])
            self.assertFalse(self.call("check_bank_payment_elevation", {"token": token})["ok"])
            self.assertFalse(self.revoke(token)["ok"])

        # Base Operator approval enables bank.account.block/unblock but NOT bank.payment.reconcile.
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_BLOCK})["ok"])
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_UNBLOCK})["ok"])
        self.assertFalse(self.call("check", {"token": self.token, "capability": CAPABILITY})["ok"])
        self.assertFalse(self.authorize()["ok"])
        self.assertFalse(self.execute(uuid4().hex)["ok"])
        # execute_action must not accept bank.payment.reconcile.
        self.assertFalse(self.call("execute_action", {
            "token": self.token, "capability": CAPABILITY, "vault_epoch": self.authority.vault_epoch,
            "target_id": PAYMENT_ID, "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        })["ok"])

        # /app Tahap 1, 3, 4 elevations and bank.session.revoke elevation do NOT authorize bank.payment.reconcile.
        for operation, panel_field, approve, action in (
            ("request_app_elevation", "app_elevations", self.authority.operator_app_elevation, "app-approve"),
            ("request_billing_elevation", "billing_elevations", self.authority.operator_billing_elevation,
             "billing-approve"),
            ("request_bank_session_elevation", "bank_session_elevations",
             self.authority.operator_bank_session_elevation, "bank-session-approve"),
        ):
            self.assertTrue(self.call(operation, {
                "token": self.token, "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            })["ok"])
            [entry] = self.authority.operator_panel(self.vault_token)[panel_field]
            self.assertTrue(approve(self.vault_token, action, entry["public_id"]))
            self.assertFalse(self.execute(entry["public_id"])["ok"])
        for cap in control.APP_OVERRIDE_CAPABILITIES:
            self.assertTrue(self.call("request_app_override_elevation", {
                "token": self.token, "capability": cap,
                "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            })["ok"])
        for entry in self.authority.operator_panel(self.vault_token)["override_elevations"]:
            self.assertTrue(self.authority.operator_app_override_elevation(
                self.vault_token, "override-approve", entry["public_id"],
            ))
            self.assertFalse(self.execute(entry["public_id"])["ok"])

        # Pending request is idempotent and cannot authorize execution.
        self.assertTrue(self.request_step_up()["ok"])
        pending = self.status()
        self.assertEqual(pending["state"], "pending")
        self.assertTrue(self.request_step_up()["ok"])
        self.assertEqual(self.status()["public_id"], pending["public_id"])
        self.assertFalse(self.authorize()["ok"])
        self.assertFalse(self.execute(pending["public_id"])["ok"])

        # Approval binds exclusively to the requesting Operator session.
        self.assertTrue(self.decide("approve", pending["public_id"]))
        _, other_token, _ = self.issue()
        self.assertFalse(self.authorize(other_token)["ok"])
        self.assertFalse(self.execute(pending["public_id"], token=other_token)["ok"])
        self.assertEqual(self.revoke(other_token), {"ok": True})
        self.assertTrue(self.authorize()["ok"])

        self.preparer.assert_not_called()
        self.assert_unchanged()
        self.assertTrue(self.execute(pending["public_id"], OP_REFUND, PAYMENT_ID)["ok"])
        self.assertTrue(self.execute(pending["public_id"], OP_CANCEL, INTENT_ID)["ok"])
        saved = json.loads(self.ledger.read_bytes())
        self.assertEqual(saved["payments"][0]["status"], "REFUNDED")
        self.assertFalse(saved["payments"][0]["needs_reconciliation"])
        self.assertEqual(saved["payment_intents"][INTENT_ID]["status"], "cancelled")

    def test_default_ttl_and_caps_by_session_and_vault_auto_lock(self):
        self.assertEqual(control.BANK_PAYMENT_ELEVATION_SECONDS, 120)
        self.elevate()
        self.assertGreater(self.status()["remaining_seconds"], 115)
        self.assertLessEqual(self.status()["remaining_seconds"], 120)
        self.revoke()

        self.authority._sessions[self.session_id].deadline = control.monotonic() + 30
        self.elevate()
        self.assertLessEqual(self.status()["remaining_seconds"], 30)
        self.revoke()

        with dev_vault._vault_lock:
            dev_vault._vault_sessions[self.vault_token]["last_activity"] -= dev_vault.AUTO_LOCK_SECONDS - 15
        self.elevate()
        self.assertLessEqual(self.status()["remaining_seconds"], 15)

    def test_expiry_vault_epoch_logout_disconnect_and_deadline_cancel_commit(self):
        # Elevation expiry after staging.
        public_id = self.elevate()
        elevation = self.authority._bank_payment_elevations[self.session_id]
        self.after_stage.side_effect = lambda: setattr(elevation, "deadline", control.monotonic())
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assert_unchanged()

        # Manual Vault lock increments vault_epoch and clears elevation.
        public_id, epoch = self.elevate(), self.authority.vault_epoch
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertGreater(self.authority.vault_epoch, epoch)
        self.assertFalse(self.authority._bank_payment_elevations)
        self.assert_unchanged()

        # Re-open Vault and test commit_deadline expiry before and after staging.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        clock = control.monotonic
        self.assertFalse(self.execute(public_id, commit_deadline=clock() - 1.0)["ok"])
        self.assertFalse(self.execute(public_id, commit_deadline=clock() + 5.0)["ok"])
        with patch.object(control, "monotonic", side_effect=clock) as mocked:
            self.after_stage.side_effect = lambda: setattr(mocked, "side_effect", lambda: clock() + 1.1)
            self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assert_unchanged()

        # Logout ends elevation and cancels staged commit.
        self.revoke()
        public_id = self.elevate()
        self.after_stage.side_effect = lambda: self.call("logout", {
            "token": self.token, "capability": control.STATUS_READ,
        })
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.authority._bank_payment_elevations)
        self.assert_unchanged()

        # Bridge disconnect cancels staged commit.
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        self.after_stage.side_effect = self.authority.mark_bridge_lost
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.authorize()["ok"])
        self.assert_unchanged()

        # drop_bridge clears pending/active elevations cleanly.
        self.assertTrue(self.authority._live.is_set() is False)
        self.authority.drop_bridge()
        self.assertFalse(self.authority._bank_payment_elevations)

    def test_manual_revoke_and_reapproval_cannot_commit_stale_execution(self):
        public_id = self.elevate()

        def replace_approval():
            self.assertTrue(self.decide("revoke", public_id))
            self.assertNotEqual(self.elevate(), public_id)

        self.after_stage.side_effect = replace_approval
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assert_unchanged()
        self.assertEqual(self.revoke(), {"ok": True})
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.STATUS_READ})["ok"])

    def test_required_audit_double_live_check_missing_adapter_and_missing_target(self):
        public_id = self.elevate()
        record_audit = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(PRIVATE_VALUES[2])
            return record_audit(event, *args)

        with (patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs(control.__name__, level="ERROR") as logs):
            result = self.execute(public_id)
        self.assertEqual(result["reason"], "storage")
        self.assertNotIn(PRIVATE_VALUES[2], "\n".join(logs.output))
        self.preparer.assert_not_called()

        # Pre-stage live-check #1: revoke right after CONTROL_EXECUTE_START prevents prepare().
        def revoke_after_start(event, *args):
            record_audit(event, *args)
            if event == "execute_start":
                self.revoke()

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_after_start):
            self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.preparer.assert_not_called()

        # Missing target returns rejected/target without mutating ledger.
        public_id = self.elevate()
        self.assertEqual(
            self.execute(public_id, OP_REFUND, "BPAY-20990101000000-0000")["reason"], "target",
        )
        self.assertEqual(
            self.execute(public_id, OP_CANCEL, "BPI-00000000")["reason"], "target",
        )
        self.assert_unchanged()

        # Authority without prepare_bank_payment_reconcile rejects mutation safely.
        self.authority = control.ControlAuthority()
        self.authority.bind_bridge()
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute(self.elevate())["reason"], "storage")
        self.assert_unchanged()

    def test_idempotency_rejects_different_operation_target_or_capability_and_enforces_limit(self):
        public_id, key = self.elevate(), uuid4().hex
        first = self.execute(public_id, OP_REFUND, PAYMENT_ID, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute(public_id, OP_REFUND, PAYMENT_ID, idempotency_key=key), first)
        conflict = {"ok": False, "reason": "conflict"}
        # Reuse with different operation.
        self.assertEqual(self.execute(public_id, OP_CANCEL, INTENT_ID, idempotency_key=key), conflict)
        # Reuse with different target_id.
        self.assertEqual(self.execute(public_id, OP_REFUND, OTHER_PAYMENT_ID, idempotency_key=key), conflict)
        # Reuse with different capability (bank.account.block).
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.BANK_BLOCK, "vault_epoch": self.authority.vault_epoch,
            "target_id": "bank-customer", "idempotency_key": key,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }), conflict)
        # Reuse while pending.
        pending_key = uuid4().hex
        self.authority._executions.setdefault(self.session_id, {})[pending_key] = control.Execution(
            pending_key, PAYMENT_ID, CAPABILITY, self.authority.vault_epoch, public_id, value=OP_REFUND,
        )
        self.assertEqual(self.execute(public_id, OP_REFUND, PAYMENT_ID, idempotency_key=pending_key), conflict)
        self.preparer.assert_called_once_with(OP_REFUND, PAYMENT_ID)

        # Different Operator session may reuse the same idempotency key.
        self.session_id, self.token, _ = self.issue()
        self.seed_ledger()
        other_elevation = self.elevate()
        self.assertTrue(self.execute(other_elevation, OP_CANCEL, INTENT_ID, idempotency_key=key)["ok"])

        # Shared 128-key per-session execution limit.
        executions = self.authority._executions.setdefault(self.session_id, {})
        while len(executions) < control.MAX_SESSION_EXECUTIONS:
            filler = uuid4().hex
            executions[filler] = control.Execution(filler, PAYMENT_ID, control.BANK_BLOCK, self.authority.vault_epoch)
        self.assertEqual(self.execute(other_elevation, OP_REFUND, OTHER_PAYMENT_ID), {"ok": False, "reason": "limit"})

        # Strict schema and cross-type target validation.
        for bad in (
            {"operation": "unknown"},
            {"operation": None},
            {"operation": OP_REFUND, "target_id": INTENT_ID},
            {"operation": OP_CANCEL, "target_id": PAYMENT_ID},
            {"operation": OP_REFUND, "target_id": "BPAY-invalid"},
            {"operation": OP_CANCEL, "target_id": "BPI-short"},
            {"operation": OP_REFUND, "target_id": "BPAY-20261226120000-abcd"},
            {"operation": OP_CANCEL, "target_id": "BPI-1234abcd"},
            {"bank_payment_elevation_id": "invalid"},
            {"idempotency_key": "invalid"},
            {"vault_epoch": "0"},
            {"extra": True},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.execute(other_elevation, **bad), {"ok": False})
        self.assertFalse(self.request_step_up(extra=True)["ok"])
        self.assertFalse(self.revoke(extra=True)["ok"])

    def test_audit_allowlist_and_redaction(self):
        key, public_id = uuid4().hex, self.elevate()
        result = self.execute(public_id, OP_REFUND, PAYMENT_ID, idempotency_key=key)
        self.assertTrue(result["ok"])
        self.revoke()

        audit = self.audit.read_text(encoding="utf-8")
        for sensitive in (
            PAYMENT_ID, INTENT_ID, OP_REFUND, OP_CANCEL, "750000", key, self.session_id,
            self.token, self.vault_token, self.pairing, self.dek.hex(), *PRIVATE_VALUES,
        ):
            self.assertNotIn(sensitive, audit)

        entries = [json.loads(line) for line in audit.splitlines()][2:]
        self.assertEqual([entry["action"] for entry in entries], [
            "CONTROL_BANK_PAYMENT_ELEVATION_REQUEST",
            "CONTROL_BANK_PAYMENT_ELEVATION_APPROVE",
            "CONTROL_EXECUTE_START",
            "CONTROL_EXECUTE",
            "CONTROL_BANK_PAYMENT_ELEVATION_END",
        ])
        for entry, outcome, correlation in zip(
            entries,
            ("requested", "approved", "started", "succeeded", "revoked"),
            (public_id, public_id, result["execution_id"], result["execution_id"], public_id),
        ):
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"], {
                "outcome": outcome,
                "capability": CAPABILITY,
                "correlation_id": correlation,
            })

        for invalid_cap in (control.STATUS_READ, control.BANK_SESSION_REVOKE, PAYMENT_ID, PRIVATE_VALUES[0]):
            with self.assertRaises(ValueError):
                dev_vault.record_control_plane_audit(
                    "bank_payment_elevation_approve", "approved", invalid_cap, uuid4(),
                )
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("approve", "approved", CAPABILITY, uuid4())

    def test_dev_vault_preserves_import_isolation(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        modules.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {
            "main", "auth", "ui", "vault", "billing", "credit_system",
            "bank_service", "bank_portal", "work_service", "work_portal",
        }
        self.assertFalse(modules & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in modules if name))

    def test_vault_panel_card_csp_timer_warnings_and_csrf_decisions(self):
        app = FastAPI()
        web.install_vault_control_panel(app, self.authority, "127.0.0.1:7861")

        @app.get("/")
        def root():
            return {}

        @app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.assertTrue(self.request_step_up()["ok"])
        public_id = self.status()["public_id"]
        headers = {"Origin": VAULT_ORIGIN}
        expected_hash = b64encode(sha256(web._VAULT_PANEL_SCRIPT.encode()).digest()).decode("ascii")
        with TestClient(app, base_url=VAULT_ORIGIN.replace("http:", "https:"), follow_redirects=False,
                        client=("127.0.0.1", 12345)) as vault:
            vault.get("/")
            self.assertEqual(vault.post("/test-bind", headers=headers).status_code, 200)
            panel = vault.get(web.PANEL_PATH)
            self.assertEqual(panel.status_code, 200)
            self.assertIn(f"script-src 'sha256-{expected_hash}'", panel.headers["Content-Security-Policy"])
            self.assertNotIn("http://cdn", panel.text)
            self.assertNotIn("https://cdn", panel.text)
            self.assertIn("connect-src 'self'", panel.headers["Content-Security-Policy"])
            for expected in (
                "Elevasi Rekonsiliasi Transaksi /bank",
                "Peringatan dampak finansial /bank",
                CAPABILITY,
                "needs_reconciliation",
                "payment_intents",
                "pending",
                public_id,
                "data-remaining=",
            ):
                self.assertIn(expected, panel.text)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
            approve_url = web.PANEL_PATH + "bank-payment-approve"
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id}, headers=headers).status_code, 403)
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id, "csrf": csrf}).status_code, 403)
            self.assertFalse(self.authorize()["ok"])

            form = {"request_id": public_id, "csrf": csrf}
            self.assertEqual(vault.post(approve_url, data=form, headers=headers).status_code, 303)
            self.assertTrue(self.authorize()["ok"])

            active_panel = vault.get(web.PANEL_PATH)
            self.assertIn("Cabut Elevasi Rekonsiliasi Bank", active_panel.text)
            self.assertEqual(vault.post(web.PANEL_PATH + "bank-payment-revoke", data=form,
                                        headers=headers).status_code, 303)
            self.assertFalse(self.authorize()["ok"])

            # Verify reject flow on a new pending request.
            self.assertTrue(self.request_step_up()["ok"])
            rejected_id = self.status()["public_id"]
            self.assertEqual(vault.post(web.PANEL_PATH + "bank-payment-reject",
                                        data={"request_id": rejected_id, "csrf": csrf},
                                        headers=headers).status_code, 303)
            self.assertEqual(self.status(), {"state": "inactive"})

    def test_websocket_ipc_caps_deadline_helpers_and_releases_locks_before_reply(self):
        self.authority = control.ControlAuthority(prepare_bank_payment_reconcile=self.preparer)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        signed_deadlines = []
        sign_frame = ipc.sign_frame
        real_lock = get_process_file_lock

        @contextmanager
        def trace_lock(path):
            with real_lock(path):
                events.append(("acquire", Path(path).name))
                yield
            events.append(("release", Path(path).name))

        def trace_frame(creds, kind, op, seq, nonce, body):
            if kind == "request" and op in ("request_bank_payment_elevation", "execute_bank_payment_reconcile"):
                signed_deadlines.append(body["commit_deadline"] - ipc.monotonic())
            if kind == "reply" and op == "execute_bank_payment_reconcile":
                events.append(("reply", op))
            return sign_frame(creds, kind, op, seq, nonce, body)

        with (patch.object(sys.modules[__name__], "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame),
              self.websocket_bridge(credentials) as bridge):
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
            self.assertEqual(
                bridge.request_bank_payment_elevation(
                    token=self.token, commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                ),
                {"ok": True},
            )
            pending = bridge.check_bank_payment_elevation(token=self.token)["bank_payment_elevation"]
            public_id = pending["public_id"]
            self.assertEqual(pending["state"], "pending")
            self.assertTrue(self.decide("approve", public_id))
            self.assertTrue(bridge.allows(self.token, CAPABILITY))
            self.after_stage.side_effect = lambda: events.append(("stage", "bank_ledger.json"))
            result = bridge.execute_bank_payment_reconcile(
                token=self.token,
                vault_epoch=self.authority.vault_epoch,
                bank_payment_elevation_id=public_id,
                operation=OP_CANCEL,
                target_id=INTENT_ID,
                idempotency_key=uuid4().hex,
                commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(events, [
                ("acquire", ".bank.lock"),
                ("stage", "bank_ledger.json"),
                ("release", ".bank.lock"),
                ("reply", "execute_bank_payment_reconcile"),
            ])
            self.assertTrue(bridge.revoke_bank_payment_elevation(token=self.token)["ok"])
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
        self.assertEqual(len(signed_deadlines), 2)
        for remaining in signed_deadlines:
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 0.9 + 1e-6)


class BankPaymentReconcileAdapterTests(unittest.TestCase):
    """Real `/bank` reconciliation inspection and adapter tests on isolated temporary stores."""

    issue = BankPaymentReconcileAuthorityTests.issue
    request_step_up = BankPaymentReconcileAuthorityTests.request_step_up
    status = BankPaymentReconcileAuthorityTests.status
    revoke = BankPaymentReconcileAuthorityTests.revoke
    authorize = BankPaymentReconcileAuthorityTests.authorize
    decide = BankPaymentReconcileAuthorityTests.decide
    elevate = BankPaymentReconcileAuthorityTests.elevate
    execute = BankPaymentReconcileAuthorityTests.execute

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-reconcile-adapter-")))
        self.ledger = self.root / "bank_ledger.json"
        self.billing = self.root / "app_billing.json"
        self.shop_journal = self.root / ".shop_transaction.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        stack.enter_context(patch.multiple(
            bank_service, DATA_FOLDER=str(self.root), BANK_LEDGER_PATH=str(self.ledger),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))
        self.write_fixtures()
        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)

        class PairedAuthority(actions.BankPaymentReconcileRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_bank_payment_reconcile=actions.prepare_bank_payment_reconcile)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def write_fixtures(self, *, merchant_balance=500_000, treasury_balance=50_000, payer_balance=100_000,
                       cashback_rp=10_000):
        write_json_atomic(str(self.billing), {"invoices": [], "pending_checkouts": {}})
        write_json_atomic(str(self.shop_journal), {"status": "pending", "marker": "untouched"})
        self.billing_before = self.billing.read_bytes()
        self.shop_before = self.shop_journal.read_bytes()

        applied_benefits = {}
        if cashback_rp > 0:
            applied_benefits[f"cashback:{PAYMENT_ID}"] = {
                "payment_id": PAYMENT_ID,
                "cashback_rp": cashback_rp,
                "status": "APPLIED",
            }
        ledger = {
            "version": 1,
            "treasury": {
                "balance_rp": treasury_balance,
                "mutations": [],
                "totals_by_type": {"PAJAK_LANGGANAN": 25_000},
            },
            "promo_cashback_total_rp": cashback_rp,
            "admin_audit_log": [],
            "accounts": {
                "alice": {
                    "username": "alice",
                    "balance_rp": payer_balance,
                    "mutations": [],
                    "otp_inbox": [
                        {
                            "id": "BOTP-AAAA1111",
                            "code": "654321",
                            "status": "active",
                            "expires_at": "2099-01-01T00:00:00",
                        },
                        {
                            "id": "BOTP-BBBB2222",
                            "code": "111222",
                            "status": "active",
                            "expires_at": "2099-01-01T00:00:00",
                        },
                    ],
                    "savings_goals": [],
                    "benefit_usage": {
                        "cashback_total_rp": cashback_rp,
                        "applied_benefits": applied_benefits,
                    },
                },
                "celeste_admin": {
                    "username": "celeste_admin",
                    "balance_rp": merchant_balance,
                    "mutations": [],
                    "otp_inbox": [],
                    "savings_goals": [],
                },
            },
            "payments": [
                {
                    "payment_id": PAYMENT_ID,
                    "intent_id": OTHER_INTENT_ID,
                    "time": "2026-12-26T10:00:00",
                    "payer_username": "alice",
                    "merchant_username": "celeste_admin",
                    "card_last4": "9999",
                    "description": "SECRET LANGGANAN DESCRIPTION",
                    "base_amount_rp": 200_000,
                    "tax_pct": 12.5,
                    "tax_rp": 25_000,
                    "total_charged_rp": 225_000,
                    "merchant_amount_rp": 200_000,
                    "cashback_rp": cashback_rp,
                    "status": "SETTLED",
                    "needs_reconciliation": True,
                    "refund_reconciliation": {
                        "recorded_at": "2026-12-26T10:05:00",
                        "reason": "Aktivasi gagal",
                        "issues": ["saldo merchant alice tidak cukup"],
                    },
                    "password_hash": "secret-pw-hash",
                    "password_salt": "secret-pw-salt",
                    "card_number_enc": "v1:secret-pan-cipher",
                    "cvv_enc": "v1:secret-cvv-cipher",
                    "card_fingerprint": "secret-fp-abc",
                    "account_number": "8801-1111-2222",
                    "holder_name": "SECRET HOLDER",
                    "session_token": "secret-session-tok",
                    "vault_browser_id": "BVLT-secret-999",
                },
                {
                    "payment_id": OTHER_PAYMENT_ID,
                    "time": "2026-12-26T09:00:00",
                    "payer_username": "alice",
                    "merchant_username": "celeste_admin",
                    "base_amount_rp": 100_000,
                    "tax_rp": 0,
                    "total_charged_rp": 100_000,
                    "merchant_amount_rp": 100_000,
                    "status": "REFUNDED",
                    "needs_reconciliation": True,
                },
            ],
            "payment_intents": {
                INTENT_ID: {
                    "intent_id": INTENT_ID,
                    "payer_username": "alice",
                    "merchant_username": "celeste_admin",
                    "merchant_account_number": "8801-9999-0000",
                    "base_amount_rp": 150_000,
                    "tax_rp": 15_000,
                    "total_charged_rp": 165_000,
                    "merchant_amount_rp": 150_000,
                    "card_last4": "4321",
                    "expiry": "12/39",
                    "description": "SECRET INTENT DESC",
                    "otp_id": "BOTP-AAAA1111",
                    "otp_hash": "secret-otp-hash-123",
                    "otp_salt": "secret-otp-salt-456",
                    "code": "654321",
                    "created_at": "2026-12-26T11:00:00",
                    "expires_at": "2026-12-26T11:05:00",
                    "status": "pending",
                },
                OTHER_INTENT_ID: {
                    "intent_id": OTHER_INTENT_ID,
                    "payer_username": "alice",
                    "status": "completed",
                    "created_at": "2026-12-26T09:59:00",
                },
            },
        }
        write_json_atomic(str(self.ledger), ledger)
        self.before = self.ledger.read_bytes()

    def assert_side_stores_untouched(self):
        self.assertEqual(self.billing.read_bytes(), self.billing_before)
        self.assertEqual(self.shop_journal.read_bytes(), self.shop_before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_inspection_reads_only_allowlisted_items_without_rewriting_files(self):
        def snapshot():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}

        before = snapshot()
        with (patch.object(bank_service, "_load_ledger_unlocked", side_effect=AssertionError("loader called")),
              patch.object(bank_service, "recover_shop_journal", side_effect=AssertionError("recovery called"))):
            result = cp_status.collect_bank_reconciliation_items()

        self.assertEqual(result, {
            "payments_needs_reconciliation": [
                {
                    "payment_id": PAYMENT_ID,
                    "intent_id": OTHER_INTENT_ID,
                    "status": "needs_reconciliation",
                    "transaction_type": "gateway_payment",
                    "origin": "gateway_otp",
                    "base_amount_rp": 200_000,
                    "tax_rp": 25_000,
                    "total_charged_rp": 225_000,
                    "cashback_rp": 10_000,
                    "created_at": "2026-12-26T10:00:00",
                    "recorded_at": "2026-12-26T10:05:00",
                },
            ],
            "pending_intents": [
                {
                    "intent_id": INTENT_ID,
                    "status": "pending",
                    "transaction_type": "gateway_payment_intent",
                    "origin": "gateway_otp",
                    "base_amount_rp": 150_000,
                    "tax_rp": 15_000,
                    "total_charged_rp": 165_000,
                    "created_at": "2026-12-26T11:00:00",
                    "expires_at": "2026-12-26T11:05:00",
                },
            ],
        })
        serialized = json.dumps(result)
        for sensitive in (
            "alice", "celeste_admin", "secret-pw-hash", "secret-pw-salt", "secret-otp-hash-123",
            "secret-otp-salt-456", "654321", "secret-pan-cipher", "secret-cvv-cipher", "secret-fp-abc",
            "8801-1111-2222", "8801-9999-0000", "SECRET HOLDER", "secret-session-tok", "BVLT-secret-999",
            "SECRET LANGGANAN DESCRIPTION", "SECRET INTENT DESC", "saldo merchant", "BOTP-AAAA1111",
            "4321", "9999", "12/39", "untouched",
        ):
            self.assertNotIn(sensitive, serialized)
        self.assertEqual(snapshot(), before)

        # Corrupt and missing ledger return None without repairing or creating files.
        self.ledger.write_text("{corrupt", encoding="utf-8")
        self.assertIsNone(cp_status.collect_bank_reconciliation_items())
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), "{corrupt")
        self.ledger.unlink()
        self.assertIsNone(cp_status.collect_bank_reconciliation_items())
        self.assertFalse(self.ledger.exists())

    def test_cancel_intent_transitions_pending_to_cancelled_without_touching_balances_or_treasury(self):
        before_data = json.loads(self.before)
        elevation_id, key = self.elevate(), uuid4().hex
        first = self.execute(elevation_id, "cancel_intent", INTENT_ID, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute(elevation_id, "cancel_intent", INTENT_ID, idempotency_key=key), first)
        self.assertEqual(self.execute(elevation_id, "cancel_intent", INTENT_ID)["reason"], "target")

        after = json.loads(self.ledger.read_bytes())
        self.assertEqual(after["payment_intents"][INTENT_ID]["status"], "cancelled")
        self.assertEqual(after["payment_intents"][OTHER_INTENT_ID]["status"], "completed")
        self.assertEqual(after["accounts"]["alice"]["otp_inbox"][0]["status"], "expired")
        self.assertEqual(after["accounts"]["alice"]["otp_inbox"][1]["status"], "active")
        self.assertEqual(after["accounts"]["alice"]["balance_rp"], before_data["accounts"]["alice"]["balance_rp"])
        self.assertEqual(after["accounts"]["celeste_admin"]["balance_rp"],
                         before_data["accounts"]["celeste_admin"]["balance_rp"])
        self.assertEqual(after["accounts"]["alice"]["mutations"], [])
        self.assertEqual(after["accounts"]["celeste_admin"]["mutations"], [])
        self.assertEqual(after["treasury"], before_data["treasury"])
        self.assertEqual(after["promo_cashback_total_rp"], before_data["promo_cashback_total_rp"])
        self.assertEqual(after["payments"], before_data["payments"])
        self.assert_side_stores_untouched()

    def test_resolve_refund_matches_bank_service_and_rejects_insufficient_balances_safely(self):
        elevation_id = self.elevate()
        # 1. Insufficient merchant balance.
        self.write_fixtures(merchant_balance=100_000, treasury_balance=50_000, payer_balance=100_000)
        self.assertEqual(self.execute(elevation_id, "resolve_refund", PAYMENT_ID)["reason"], "target")
        self.assertEqual(self.ledger.read_bytes(), self.before)
        # 2. Insufficient treasury balance even after cashback reversal (14_999 + 10_000 < 25_000).
        self.write_fixtures(merchant_balance=500_000, treasury_balance=14_999, payer_balance=100_000, cashback_rp=10_000)
        self.assertEqual(self.execute(elevation_id, "resolve_refund", PAYMENT_ID)["reason"], "target")
        self.assertEqual(self.ledger.read_bytes(), self.before)
        # 3. Insufficient projected payer balance for cashback reversal.
        self.write_fixtures(merchant_balance=500_000, treasury_balance=50_000, payer_balance=0, cashback_rp=250_000)
        self.assertEqual(self.execute(elevation_id, "resolve_refund", PAYMENT_ID)["reason"], "target")
        self.assertEqual(self.ledger.read_bytes(), self.before)
        self.assert_side_stores_untouched()

        # 4. Sufficient balances: full atomic 3-way refund + double-entry cashback reversal + admin audit.
        self.write_fixtures(merchant_balance=500_000, treasury_balance=50_000, payer_balance=100_000, cashback_rp=10_000)
        total_before = 500_000 + 100_000 + 50_000
        key = uuid4().hex
        first = self.execute(elevation_id, "resolve_refund", PAYMENT_ID, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute(elevation_id, "resolve_refund", PAYMENT_ID, idempotency_key=key), first)
        self.assertEqual(self.execute(elevation_id, "resolve_refund", PAYMENT_ID)["reason"], "target")

        saved = json.loads(self.ledger.read_bytes())
        merchant = saved["accounts"]["celeste_admin"]
        payer = saved["accounts"]["alice"]
        self.assertEqual(merchant["balance_rp"], 300_000)
        self.assertEqual(merchant["mutations"][0]["type"], "REFUND_OUT")
        self.assertEqual(merchant["mutations"][0]["amount_rp"], -200_000)
        self.assertEqual(saved["treasury"]["balance_rp"], 35_000)
        self.assertEqual([m["type"] for m in saved["treasury"]["mutations"][:2]], ["REFUND_PAJAK", "CASHBACK_REVERSAL"])
        self.assertEqual([m["amount_rp"] for m in saved["treasury"]["mutations"][:2]], [-25_000, 10_000])
        self.assertEqual([m["balance_after_rp"] for m in saved["treasury"]["mutations"][:2]], [35_000, 60_000])
        self.assertEqual(saved["treasury"]["totals_by_type"]["CASHBACK_REVERSAL"], 10_000)
        self.assertEqual(saved["treasury"]["totals_by_type"]["REFUND_PAJAK"], -25_000)
        self.assertEqual(payer["balance_rp"], 315_000)
        self.assertEqual(
            sum(int(acc.get("balance_rp", 0)) for acc in saved["accounts"].values()) + saved["treasury"]["balance_rp"],
            total_before,
        )
        self.assertEqual([m["type"] for m in payer["mutations"]], ["CASHBACK_REVERSAL", "REFUND"])
        self.assertEqual([m["amount_rp"] for m in payer["mutations"]], [-10_000, 225_000])
        cb_entry = payer["benefit_usage"]["applied_benefits"][f"cashback:{PAYMENT_ID}"]
        self.assertEqual(cb_entry["status"], "REVERSED")
        self.assertEqual(payer["benefit_usage"]["cashback_total_rp"], 0)
        self.assertEqual(saved["promo_cashback_total_rp"], 0)
        payment = saved["payments"][0]
        self.assertEqual(payment["status"], "REFUNDED")
        self.assertFalse(payment["needs_reconciliation"])
        self.assertEqual(payment["cashback_reversed_rp"], 10_000)
        self.assertTrue(payment["refunded_at"])
        self.assertEqual(payment["refund_reconciliation"]["reconciled_at"], payment["refunded_at"])
        self.assertEqual(saved["admin_audit_log"][0]["action"], "REFUND_RECONCILED")
        self.assertEqual(saved["admin_audit_log"][0]["admin"], "Control Plane")
        self.assert_side_stores_untouched()

        # 5. Exact boundary: treasury_balance (15_000) + cashback_reversal (10_000) == tax (25_000).
        self.write_fixtures(merchant_balance=500_000, treasury_balance=15_000, payer_balance=100_000, cashback_rp=10_000)
        exact_res = self.execute(elevation_id, "resolve_refund", PAYMENT_ID)
        self.assertTrue(exact_res["ok"])
        exact_saved = json.loads(self.ledger.read_bytes())
        self.assertEqual(exact_saved["treasury"]["balance_rp"], 0)
        self.assertEqual([m["type"] for m in exact_saved["treasury"]["mutations"][:2]], ["REFUND_PAJAK", "CASHBACK_REVERSAL"])
        self.assertEqual([m["balance_after_rp"] for m in exact_saved["treasury"]["mutations"][:2]], [0, 25_000])
        self.assertEqual(
            sum(int(acc.get("balance_rp", 0)) for acc in exact_saved["accounts"].values()) + exact_saved["treasury"]["balance_rp"],
            500_000 + 100_000 + 15_000,
        )

    def test_invalid_targets_changed_statuses_and_missing_or_corrupt_ledger_rejected_safely(self):
        elevation_id = self.elevate()
        for op, tid in (
            ("cancel_intent", OTHER_INTENT_ID),
            ("cancel_intent", "BPI-00000000"),
            ("resolve_refund", OTHER_PAYMENT_ID),
            ("resolve_refund", "BPAY-20990101000000-0000"),
        ):
            with self.subTest(op=op, tid=tid):
                self.assertEqual(self.execute(elevation_id, op, tid)["reason"], "target")
        for op, tid in (
            ("cancel_intent", PAYMENT_ID),
            ("resolve_refund", INTENT_ID),
            ("unknown_op", PAYMENT_ID),
        ):
            with self.subTest(op=op, tid=tid):
                self.assertEqual(self.execute(elevation_id, op, tid), {"ok": False})
        self.assertEqual(self.ledger.read_bytes(), self.before)

        # Missing ledger is rejected without creating a file.
        self.ledger.unlink()
        self.assertEqual(self.execute(elevation_id, "cancel_intent", INTENT_ID)["reason"], "target")
        self.assertFalse(self.ledger.exists())

        # Corrupt ledger fails safely without overwriting/repairing it.
        self.ledger.write_text("{broken", encoding="utf-8")
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute(elevation_id, "resolve_refund", PAYMENT_ID)["reason"], "storage")
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), "{broken")
        self.assert_side_stores_untouched()

    def test_cancel_before_commit_discards_temp_file_and_preserves_ledger(self):
        real_write_json = actions.write_json_atomic
        for op, target_id, interrupt in (
            ("cancel_intent", INTENT_ID, lambda: self.authority.lock_vault(self.vault_token)),
            ("resolve_refund", PAYMENT_ID, lambda: self.decide("revoke", self.status()["public_id"])),
            ("resolve_refund", PAYMENT_ID, lambda: self.authority.mark_bridge_lost()),
        ):
            with self.subTest(op=op):
                self.write_fixtures()
                if not self.authority._live.is_set():
                    self.authority._live.set()
                with dev_vault._vault_lock:
                    self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
                self.session_id, self.token, _ = self.issue()
                elevation_id = self.elevate()

                def stage_then_interrupt(path, payload):
                    real_write_json(path, payload)
                    interrupt()

                with patch.object(actions, "write_json_atomic", side_effect=stage_then_interrupt):
                    self.assertEqual(self.execute(elevation_id, op, target_id)["outcome"], "rejected")
                self.assertEqual(self.ledger.read_bytes(), self.before)
                self.assert_side_stores_untouched()

    def test_websocket_ipc_acquires_only_bank_lock_releases_before_reply_and_vault_wiring(self):
        class PairedAuthority(actions.BankPaymentReconcileRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_bank_payment_reconcile=actions.prepare_bank_payment_reconcile)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        sign_frame = ipc.sign_frame
        real_lock = get_process_file_lock

        @contextmanager
        def trace_lock(path):
            with real_lock(path):
                events.append(("acquire", Path(path).name))
                yield
            events.append(("release", Path(path).name))

        def trace_frame(creds, kind, op, seq, nonce, body):
            if kind == "reply" and op == "execute_bank_payment_reconcile":
                events.append(("reply", op))
            return sign_frame(creds, kind, op, seq, nonce, body)

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            app = FastAPI()
            ipc.BridgeServer(self.authority, credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            try:
                bridge = ipc.BridgeClient.connect(credentials, port=port, startup_timeout=5, timeout=0.9)
                try:
                    self.call = bridge.call
                    self.session_id, self.token, _ = self.issue()
                    elevation_id = self.elevate()
                    with (patch.object(actions, "get_process_file_lock", side_effect=trace_lock),
                          patch.object(ipc, "sign_frame", side_effect=trace_frame)):
                        res = bridge.execute_bank_payment_reconcile(
                            token=self.token,
                            vault_epoch=self.authority.vault_epoch,
                            bank_payment_elevation_id=elevation_id,
                            operation="resolve_refund",
                            target_id=PAYMENT_ID,
                            idempotency_key=uuid4().hex,
                            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                        )
                    self.assertTrue(res["ok"])
                    self.assertEqual(events, [
                        ("acquire", ".bank.lock"),
                        ("release", ".bank.lock"),
                        ("reply", "execute_bank_payment_reconcile"),
                    ])
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

        # Verify vault.create_paired_vault_app wires both mixin and preparer.
        vault_source = (Path(__file__).resolve().parents[1] / "vault.py").read_text(encoding="utf-8")
        tree = ast.parse(vault_source)
        self.assertIn("prepare_bank_payment_reconcile=prepare_bank_payment_reconcile", vault_source)
        class_defs = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                      and node.name == "PairedVaultAuthority"]
        self.assertEqual(len(class_defs), 1)
        bases = {base.id for base in class_defs[0].bases if isinstance(base, ast.Name)}
        self.assertTrue({"AppOverrideRequests", "BankPaymentReconcileRequests", "ControlAuthority"} <= bases)


CONTROL_ORIGIN = "http://control.localhost:7860"


class BankPaymentReconcileWebTests(unittest.TestCase):
    """End-to-end Tahap 3C `/bank` reconciliation gateway, modal, CSP, and security tests."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-reconcile-web-")))
        self.users = self.root / "bank_users.json"
        self.ledger = self.root / "bank_ledger.json"
        self.billing = self.root / "app_billing.json"
        self.shop_journal = self.root / ".shop_transaction.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        stack.enter_context(patch.multiple(
            bank_service, DATA_FOLDER=str(self.root), BANK_USERS_PATH=str(self.users),
            BANK_LEDGER_PATH=str(self.ledger),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))
        self.write_fixtures()

        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)

        class PairedAuthority(actions.BankPaymentReconcileRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_bank_payment_reconcile=actions.prepare_bank_payment_reconcile)
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = ipc.BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)

        self.app = FastAPI()
        self.gateway = web.ControlBrowser()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(self.app, 7860)
        self.app.state.control_plane_client = self.bridge
        self.browser = stack.enter_context(TestClient(
            self.app, base_url=CONTROL_ORIGIN.replace("http:", "https:"),
            client=("127.0.0.1", 12345), follow_redirects=False,
        ))

        vault_app = FastAPI()
        web.install_vault_control_panel(vault_app, self.authority, "127.0.0.1:7861")

        @vault_app.get("/")
        def vault_root():
            return {}

        @vault_app.post("/test-bind")
        def vault_bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.vault = stack.enter_context(TestClient(
            vault_app, base_url=VAULT_ORIGIN.replace("http:", "https:"),
            client=("127.0.0.1", 12345), follow_redirects=False,
        ))
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).status_code, 200)

    def write_fixtures(self, *, merchant_balance=500_000, treasury_balance=50_000, payer_balance=100_000,
                       cashback_rp=10_000):
        write_json_atomic(str(self.users), {"version": 1, "users": {
            "alice": {"username": "alice", "role": "customer", "blocked": False},
        }})
        write_json_atomic(str(self.billing), {"invoices": [], "pending_checkouts": {}})
        write_json_atomic(str(self.shop_journal), {"status": "pending", "marker": "untouched"})
        self.billing_before = self.billing.read_bytes()
        self.shop_before = self.shop_journal.read_bytes()

        applied_benefits = {}
        if cashback_rp > 0:
            applied_benefits[f"cashback:{PAYMENT_ID}"] = {
                "payment_id": PAYMENT_ID, "cashback_rp": cashback_rp, "status": "APPLIED",
            }
        write_json_atomic(str(self.ledger), {
            "version": 1,
            "treasury": {
                "balance_rp": treasury_balance,
                "mutations": [],
                "totals_by_type": {"PAJAK_LANGGANAN": 25_000},
            },
            "promo_cashback_total_rp": cashback_rp,
            "admin_audit_log": [],
            "accounts": {
                "alice": {
                    "username": "alice",
                    "balance_rp": payer_balance,
                    "mutations": [],
                    "otp_inbox": [
                        {"id": "BOTP-AAAA1111", "code": "654321", "status": "active",
                         "expires_at": "2099-01-01T00:00:00"},
                    ],
                    "savings_goals": [],
                    "benefit_usage": {
                        "cashback_total_rp": cashback_rp,
                        "applied_benefits": applied_benefits,
                    },
                },
                "celeste_admin": {
                    "username": "celeste_admin",
                    "balance_rp": merchant_balance,
                    "mutations": [],
                    "otp_inbox": [],
                    "savings_goals": [],
                },
            },
            "payments": [
                {
                    "payment_id": PAYMENT_ID,
                    "intent_id": OTHER_INTENT_ID,
                    "time": "2026-12-26T10:00:00",
                    "payer_username": "alice",
                    "merchant_username": "celeste_admin",
                    "card_last4": "9999",
                    "description": "SECRET LANGGANAN DESCRIPTION",
                    "base_amount_rp": 200_000,
                    "tax_pct": 12.5,
                    "tax_rp": 25_000,
                    "total_charged_rp": 225_000,
                    "merchant_amount_rp": 200_000,
                    "cashback_rp": cashback_rp,
                    "status": "SETTLED",
                    "needs_reconciliation": True,
                    "refund_reconciliation": {
                        "recorded_at": "2026-12-26T10:05:00",
                        "reason": "Aktivasi gagal",
                    },
                    "password_hash": "secret-pw-hash",
                    "card_number_enc": "v1:secret-pan-cipher",
                    "cvv_enc": "v1:secret-cvv-cipher",
                    "session_token": "secret-session-tok",
                },
            ],
            "payment_intents": {
                INTENT_ID: {
                    "intent_id": INTENT_ID,
                    "payer_username": "alice",
                    "merchant_username": "celeste_admin",
                    "base_amount_rp": 150_000,
                    "tax_rp": 15_000,
                    "total_charged_rp": 165_000,
                    "merchant_amount_rp": 150_000,
                    "otp_id": "BOTP-AAAA1111",
                    "otp_hash": "secret-otp-hash-123",
                    "created_at": "2026-12-26T11:00:00",
                    "expires_at": "2026-12-26T11:05:00",
                    "status": "pending",
                },
            },
        })
        self.before = self.ledger.read_bytes()

    def stored(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def assert_unchanged(self):
        self.assertEqual(self.ledger.read_bytes(), self.before)
        self.assertEqual(self.billing.read_bytes(), self.billing_before)
        self.assertEqual(self.shop_journal.read_bytes(), self.shop_before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def hidden(self, response, name):
        match = re.search(rf'name="{name}" value="([a-f0-9]+)"', response.text)
        self.assertIsNotNone(match, f"Field {name} missing (HTTP {response.status_code})")
        return match[1]

    def issue(self, bundle=control.OPERATOR):
        csrf = self.hidden(self.browser.get(web.CONTROL_PATH), "csrf")
        choice = self.browser.post(
            web.CONTROL_PATH + "request-access", data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        )
        self.assertEqual(choice.status_code, 200)
        self.assertEqual(self.browser.post(
            web.CONTROL_PATH + "request",
            data={"csrf": self.hidden(choice, "csrf"), "bundle": bundle},
            headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 303)
        panel = self.vault.get(web.PANEL_PATH)
        pending_section = panel.text.split('id="pending-title"', 1)[1]
        public_id = re.search(r'name="request_id" value="([a-f0-9]{32})"', pending_section)[1]
        self.assertEqual(self.vault.post(
            web.PANEL_PATH + "approve",
            data={"csrf": self.hidden(panel, "csrf"), "request_id": public_id},
            headers={"Origin": VAULT_ORIGIN},
        ).status_code, 303)
        csrf = self.hidden(self.browser.get(web.CONTROL_PATH), "csrf")
        self.assertEqual(self.browser.post(
            web.CONTROL_PATH + "redeem", data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 303)
        self.token = self.browser.cookies[web.SESSION_COOKIE]

    def request_elevation(self):
        csrf = web._nonce(self.gateway.key, self.token, "request-bank-payment-access")
        return self.browser.post(
            web.BANK_PAYMENT_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        )

    def approve_elevation(self):
        panel = self.vault.get(web.PANEL_PATH)
        card = panel.text.split('data-elevation="bank-payment"', 1)[1]
        public_id = re.search(r'name="request_id" value="([a-f0-9]{32})"', card)[1]
        csrf = self.hidden(panel, "csrf")
        self.assertEqual(self.vault.post(
            web.PANEL_PATH + "bank-payment-approve",
            data={"csrf": csrf, "request_id": public_id},
            headers={"Origin": VAULT_ORIGIN},
        ).status_code, 303)
        return public_id

    def reconcile_form(self, operation="resolve_refund", target_id=PAYMENT_ID, **overrides):
        form = {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": CAPABILITY,
            "operation": operation,
            "target_id": target_id,
            "idempotency_key": uuid4().hex,
            "confirmation": "confirmed",
        }
        form.update(overrides)
        return {k: v for k, v in form.items() if v is not None}

    def post_action(self, form, **headers):
        return self.browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def test_cross_role_and_unelevated_operator_get_403_and_skip_read(self):
        with patch.object(web, "collect_bank_reconciliation_items",
                          side_effect=AssertionError("must not read without elevation")):
            for bundle in (control.OBSERVER, control.SOVEREIGN):
                self.browser.cookies.clear()
                self.issue(bundle)
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn("Rekonsiliasi Refund &amp; Intent Tertunda", page.text)
                self.assertNotIn('id="bank-reconcile-details"', page.text)
                self.assertEqual(self.request_elevation().status_code, 403)
                response = self.post_action(self.reconcile_form())
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json(), {"detail": "Akses ditolak."})
                self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
                self.assert_unchanged()

            self.browser.cookies.clear()
            self.issue(control.OPERATOR)
            page = self.browser.get(web.CONTROL_PATH)
            self.assertIn("Aksi Reversibel", page.text)
            self.assertIn("Sesi Aktif &amp; Pencabutan Paksa", page.text)
            self.assertIn("Minta Akses Rekonsiliasi Bank", page.text)
            self.assertNotIn("data-bank-reconcile-tables", page.text)
            response = self.post_action(self.reconcile_form())
            self.assertEqual(response.status_code, 403)
            self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
            self.assert_unchanged()

    def test_request_validation_host_origin_csrf_operation_target_and_confirmation(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()

        # Host, Origin, and CSRF checks.
        self.assertEqual(self.post_action(self.reconcile_form(csrf="0" * 64)).status_code, 403)
        self.assertEqual(self.browser.post(web.ACTIONS_PATH, data=self.reconcile_form()).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.reconcile_form(),
            headers={"Origin": "http://evil.example:7860"},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.reconcile_form(),
            headers={"Host": "evil.localhost:7860", "Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.BANK_PAYMENT_ACCESS_PATH, data={"csrf": "0" * 64}, headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.BANK_PAYMENT_ACCESS_PATH,
            data={"csrf": web._nonce(self.gateway.key, self.token, "request-bank-payment-access")},
        ).status_code, 403)

        # Operation, cross-type target, confirmation, and idempotency key checks.
        for bad in (
            {"operation": "unknown"},
            {"operation": "reconcile_refund"},
            {"operation": "cancel_pending_intent"},
            {"operation": ""},
            {"operation": None},
            {"operation": "cancel_intent", "target_id": PAYMENT_ID},
            {"operation": "resolve_refund", "target_id": INTENT_ID},
            {"operation": "resolve_refund", "target_id": "BPAY-invalid"},
            {"operation": "cancel_intent", "target_id": "BPI-short"},
            {"confirmation": "yes"},
            {"confirmation": None},
            {"idempotency_key": "invalid"},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.post_action(self.reconcile_form(**bad)).status_code, 400)
        # Unexpected extra fields exceed max_fields=6 and fail closed with HTTP 403.
        self.assertEqual(self.post_action(self.reconcile_form(extra="1")).status_code, 403)

        # Missing targets return generic HTTP 404.
        for op, target_id in (
            ("resolve_refund", "BPAY-20990101000000-0000"),
            ("cancel_intent", "BPI-00000000"),
        ):
            response = self.post_action(self.reconcile_form(operation=op, target_id=target_id))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assert_unchanged()

    def test_full_flow_ui_security_headers_cancel_intent_and_resolve_refund(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        pending_page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(pending_page.status_code, 200)
        self.assertIn("Menunggu persetujuan di", pending_page.text)
        public_id = self.approve_elevation()
        self.assertIn(public_id, pending_page.text)

        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        self.assertEqual(page.headers["X-Frame-Options"], "DENY")
        expected_hash = b64encode(sha256(web._DASHBOARD_SCRIPT.encode()).digest()).decode("ascii")
        self.assertIn(f"script-src 'sha256-{expected_hash}'", page.headers["Content-Security-Policy"])
        self.assertNotIn("http://cdn", page.text)
        self.assertNotIn("https://cdn", page.text)
        for expected in (
            "Aksi Reversibel",
            "Sesi Aktif &amp; Pencabutan Paksa",
            "Rekonsiliasi Refund &amp; Intent Tertunda",
            'data-elevation-seconds="bank-payment" data-elevation-format="mmss"',
            "Refund <code>needs_reconciliation</code>",
            "Intent <code>pending</code>",
            "Rekonsiliasi Refund",
            "Batalkan Intent",
            f"<code>{PAYMENT_ID}</code>",
            f"<code>{INTENT_ID}</code>",
            "Peringatan Dampak Finansial",
            "impact-warning",
            "impact-danger",
            "data-bank-reconcile-confirm",
            "<svg ",
        ):
            self.assertIn(expected, page.text)
        # Sensitive fields never appear in the reconciliation panel HTML.
        reconcile_panel = page.text.split('id="bank-reconcile"', 1)[1].split("</article>", 1)[0]
        for secret in (
            "alice", "celeste_admin", "SECRET LANGGANAN DESCRIPTION", "secret-pw-hash",
            "secret-pan-cipher", "secret-cvv-cipher", "secret-session-tok", "secret-otp-hash-123",
            "654321", "Aktivasi gagal", "BOTP-AAAA1111",
        ):
            self.assertNotIn(secret, reconcile_panel)
            if secret not in ("alice",):
                self.assertNotIn(secret, page.text)

        # Execute cancel_intent + idempotent replay + conflict.
        key_cancel = uuid4().hex
        first_cancel = self.post_action(self.reconcile_form("cancel_intent", INTENT_ID, idempotency_key=key_cancel))
        self.assertEqual(first_cancel.status_code, 200)
        self.assertEqual(first_cancel.json()["outcome"], "succeeded")
        self.assertEqual(
            self.post_action(self.reconcile_form("cancel_intent", INTENT_ID, idempotency_key=key_cancel)).json(),
            first_cancel.json(),
        )
        self.assertEqual(
            self.post_action(self.reconcile_form("resolve_refund", PAYMENT_ID, idempotency_key=key_cancel)).status_code,
            409,
        )
        self.assertEqual(self.stored(self.ledger)["payment_intents"][INTENT_ID]["status"], "cancelled")
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        self.assertIn("Tidak ada intent pending.", fragment.text)
        self.assertIn(f"<code>{PAYMENT_ID}</code>", fragment.text)

        # Execute resolve_refund + idempotent replay.
        key_refund = uuid4().hex
        first_refund = self.post_action(self.reconcile_form("resolve_refund", PAYMENT_ID, idempotency_key=key_refund))
        self.assertEqual(first_refund.status_code, 200)
        self.assertEqual(first_refund.json()["outcome"], "succeeded")
        self.assertEqual(
            self.post_action(self.reconcile_form("resolve_refund", PAYMENT_ID, idempotency_key=key_refund)).json(),
            first_refund.json(),
        )
        saved = self.stored(self.ledger)
        self.assertEqual(saved["payments"][0]["status"], "REFUNDED")
        self.assertFalse(saved["payments"][0]["needs_reconciliation"])
        self.assertEqual(saved["accounts"]["celeste_admin"]["balance_rp"], 300_000)
        self.assertEqual(saved["accounts"]["alice"]["balance_rp"], 315_000)
        fragment2 = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment2.status_code, 200)
        self.assertIn("Tidak ada refund yang perlu direkonsiliasi.", fragment2.text)

    def test_none_inspection_handling_and_mid_read_revocation(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        public_id = self.approve_elevation()

        # Corrupt ledger -> collect_bank_reconciliation_items() returns None -> safe "Tidak tersedia."
        self.ledger.write_text("{broken", encoding="utf-8")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        panel = page.text.split('id="bank-reconcile"', 1)[1].split("</article>", 1)[0]
        self.assertIn("Tidak tersedia.", panel)
        self.assertNotIn("data-bank-reconcile-tables", panel)

        # Elevation revoked during snapshot read discards reconciliation tables.
        self.write_fixtures()
        collect = web.collect_bank_reconciliation_items

        def revoke_during_read():
            items = collect()
            self.assertTrue(self.authority.operator_bank_payment_elevation(
                self.vault_token, "bank-payment-revoke", public_id,
            ))
            return items

        with patch.object(web, "collect_bank_reconciliation_items", side_effect=revoke_during_read):
            page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("data-bank-reconcile-tables", page.text)
        self.assertIn("Minta Akses Rekonsiliasi Bank", page.text)

    def test_vault_lock_and_ipc_disconnect_before_commit_cancel_and_clear_cookie(self):
        # Vault lock after staging cancels commit, returns 403, and clears session cookie.
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        real_prepare = actions.prepare_bank_payment_reconcile

        @contextmanager
        def lock_after_staging(op, target_id):
            with real_prepare(op, target_id) as change:
                self.authority.lock_vault(self.vault_token)
                yield change

        self.authority._prepare_bank_payment_reconcile = lock_after_staging
        response = self.post_action(self.reconcile_form("resolve_refund", PAYMENT_ID))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()

        # IPC disconnect before commit returns 403 and clears session cookie.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority._prepare_bank_payment_reconcile = real_prepare
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).status_code, 200)
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        response = self.post_action(self.reconcile_form("cancel_intent", INTENT_ID))
        self.assertEqual(response.status_code, 403)
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
