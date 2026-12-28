"""Isolated coverage of Control Plane Tahap 4A /bank balance adjustment authority."""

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

import bank_admin_features
import bank_portal
import bank_premium_features
import bank_service
import control_plane as control
import control_plane_actions as actions
import control_plane_ipc as ipc
import control_plane_status as cp_status
import control_plane_web as web
import dev_vault
from file_lock import get_process_file_lock, write_json_atomic


CAPABILITY = control.BANK_BALANCE_ADJUST
DIR_CREDIT = control.BANK_BALANCE_ADJUST_CREDIT
DIR_DEBIT = control.BANK_BALANCE_ADJUST_DEBIT
TARGET_ID = "alice_customer"
OTHER_TARGET_ID = "bob_customer"
AMOUNT_RP = 125000
OTHER_AMOUNT_RP = 50000
REASON = "Koreksi selisih settlement harian #42"
OTHER_REASON = "Koreksi manual duplikasi biaya transfer"
VAULT_ORIGIN = "http://127.0.0.1:7861"
PRIVATE_VALUES = (
    "private-bank-acct-880011223344",
    "private-payer-alice-name",
    "private-pan-9999111122223333",
    "private-cvv-842",
    "private-reason-secret-note-77",
    "private-bank-token-xyz",
)


class BankBalanceAdjustAuthorityTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-adjust-")))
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
        self.authority = control.ControlAuthority(prepare_bank_balance_adjust=self.preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def seed_ledger(self):
        write_json_atomic(str(self.ledger), {
            "accounts": {
                TARGET_ID: {
                    "account_number": PRIVATE_VALUES[0],
                    "balance_rp": 500000,
                    "mutations": [],
                },
                OTHER_TARGET_ID: {
                    "account_number": "private-bob-990011",
                    "balance_rp": 300000,
                    "mutations": [],
                },
            },
            "treasury": {
                "balance_rp": 1000000,
                "mutations": [],
                "totals_by_type": {},
            },
        })
        self.before = self.ledger.read_bytes()

    @contextmanager
    def prepare(self, target_id, direction, amount_rp, reason):
        staged = self.ledger.with_suffix(".tmp")
        with get_process_file_lock(str(self.root / ".bank.lock")):
            payload = json.loads(self.ledger.read_bytes())
            account = payload.get("accounts", {}).get(target_id)
            if not isinstance(account, dict):
                yield False, None
                return
            delta = amount_rp if direction == DIR_CREDIT else -amount_rp
            account["balance_rp"] += delta
            account["mutations"].insert(0, {
                "type": "CONTROL_ADJUST_CREDIT" if direction == DIR_CREDIT else "CONTROL_ADJUST_DEBIT",
                "amount_rp": delta,
                "reason": reason,
            })
            payload["treasury"]["balance_rp"] -= delta
            payload["treasury"]["mutations"].insert(0, {
                "type": "CONTROL_ADJUST_CONTRA",
                "amount_rp": -delta,
                "reason": reason,
            })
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
        return self.call("request_bank_balance_elevation", {
            "token": self.token,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def status(self, token=None):
        return self.call("check_bank_balance_elevation", {"token": token or self.token})["bank_balance_elevation"]

    def revoke(self, token=None, **fields):
        return self.call("revoke_bank_balance_elevation", {"token": token or self.token, **fields})

    def authorize(self, token=None):
        return self.call("authorize_action", {"token": token or self.token, "capability": CAPABILITY})

    def decide(self, action, public_id):
        return self.authority.operator_bank_balance_elevation(self.vault_token, "bank-balance-" + action, public_id)

    def elevate(self):
        self.assertEqual(self.request_step_up(), {"ok": True})
        entry = self.status()
        self.assertEqual(entry["state"], "pending")
        public_id = entry["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(), {
            "ok": True,
            "vault_epoch": self.authority.vault_epoch,
            "bank_balance_elevation_id": public_id,
        })
        return public_id

    def execute(self, elevation_id, target_id=TARGET_ID, direction=DIR_CREDIT,
                amount_rp=AMOUNT_RP, reason=REASON, **fields):
        return self.call("execute_bank_balance_adjust", {
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "bank_balance_elevation_id": elevation_id,
            "target_id": target_id,
            "direction": direction,
            "amount_rp": amount_rp,
            "reason": reason,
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

    def test_step_up_required_and_separate_from_operator_app_and_other_bank_elevations(self):
        # Non-Operator bundles cannot request, inspect, revoke, or authorize bank.balance.adjust.
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            _, token, _ = self.issue(bundle)
            self.assertFalse(self.request_step_up(token=token)["ok"])
            self.assertFalse(self.authorize(token)["ok"])
            self.assertFalse(self.call("check_bank_balance_elevation", {"token": token})["ok"])
            self.assertFalse(self.revoke(token)["ok"])

        # Base Operator approval enables bank.account.block/unblock but NOT bank.balance.adjust.
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_BLOCK})["ok"])
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_UNBLOCK})["ok"])
        self.assertNotIn(CAPABILITY, control.BUNDLE_CAPABILITIES[control.OPERATOR])
        self.assertNotIn(CAPABILITY, control.ACTION_CAPABILITIES)
        self.assertFalse(self.call("check", {"token": self.token, "capability": CAPABILITY})["ok"])
        self.assertFalse(self.authorize()["ok"])
        self.assertFalse(self.execute(uuid4().hex)["ok"])
        # execute_action must not accept bank.balance.adjust.
        self.assertFalse(self.call("execute_action", {
            "token": self.token, "capability": CAPABILITY, "vault_epoch": self.authority.vault_epoch,
            "target_id": TARGET_ID, "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        })["ok"])

        # /app Tahap 1, 3, 4 elevations, bank.session.revoke, and bank.payment.reconcile do NOT authorize this.
        for operation, panel_field, approve, action in (
            ("request_app_elevation", "app_elevations", self.authority.operator_app_elevation, "app-approve"),
            ("request_billing_elevation", "billing_elevations", self.authority.operator_billing_elevation,
             "billing-approve"),
            ("request_bank_session_elevation", "bank_session_elevations",
             self.authority.operator_bank_session_elevation, "bank-session-approve"),
            ("request_bank_payment_elevation", "bank_payment_elevations",
             self.authority.operator_bank_payment_elevation, "bank-payment-approve"),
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
        self.assertTrue(self.execute(pending["public_id"], TARGET_ID, DIR_CREDIT, AMOUNT_RP, REASON)["ok"])
        self.assertTrue(self.execute(pending["public_id"], OTHER_TARGET_ID, DIR_DEBIT, OTHER_AMOUNT_RP,
                                     OTHER_REASON)["ok"])
        saved = json.loads(self.ledger.read_bytes())
        self.assertEqual(saved["accounts"][TARGET_ID]["balance_rp"], 500000 + AMOUNT_RP)
        self.assertEqual(saved["accounts"][OTHER_TARGET_ID]["balance_rp"], 300000 - OTHER_AMOUNT_RP)
        self.assertEqual(saved["treasury"]["balance_rp"], 1000000 - AMOUNT_RP + OTHER_AMOUNT_RP)

    def test_default_ttl_and_caps_by_session_and_vault_auto_lock(self):
        self.assertEqual(control.BANK_BALANCE_ADJUST_ELEVATION_SECONDS, 120)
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
        elevation = self.authority._bank_balance_elevations[self.session_id]
        self.after_stage.side_effect = lambda: setattr(elevation, "deadline", control.monotonic())
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assert_unchanged()

        # Manual Vault lock increments vault_epoch and clears elevation.
        public_id, epoch = self.elevate(), self.authority.vault_epoch
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertGreater(self.authority.vault_epoch, epoch)
        self.assertFalse(self.authority._bank_balance_elevations)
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
        self.assertFalse(self.authority._bank_balance_elevations)
        self.assert_unchanged()

        # Bridge disconnect cancels staged commit.
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        self.after_stage.side_effect = self.authority.mark_bridge_lost
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.authorize()["ok"])
        self.assert_unchanged()

        # drop_bridge clears pending/active elevations cleanly.
        self.assertFalse(self.authority._live.is_set())
        self.authority.drop_bridge()
        self.assertFalse(self.authority._bank_balance_elevations)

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
        self.assertEqual(self.execute(public_id, target_id="nonexistent_user")["reason"], "target")
        self.assert_unchanged()

        # Authority without prepare_bank_balance_adjust rejects mutation safely.
        self.authority = control.ControlAuthority()
        self.authority.bind_bridge()
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute(self.elevate())["reason"], "storage")
        self.assert_unchanged()

    def test_idempotency_rejects_different_target_direction_amount_reason_or_capability_and_enforces_limit(self):
        public_id, key = self.elevate(), uuid4().hex
        first = self.execute(public_id, TARGET_ID, DIR_CREDIT, AMOUNT_RP, f"  {REASON}  ", idempotency_key=key)
        self.assertTrue(first["ok"])
        # Replay with identical normalized values (trimmed whitespace) returns original result without re-staging.
        self.assertEqual(
            self.execute(public_id, TARGET_ID, DIR_CREDIT, AMOUNT_RP, REASON, idempotency_key=key),
            first,
        )
        conflict = {"ok": False, "reason": "conflict"}
        # Reuse with different target_id.
        self.assertEqual(
            self.execute(public_id, OTHER_TARGET_ID, DIR_CREDIT, AMOUNT_RP, REASON, idempotency_key=key),
            conflict,
        )
        # Reuse with different direction.
        self.assertEqual(
            self.execute(public_id, TARGET_ID, DIR_DEBIT, AMOUNT_RP, REASON, idempotency_key=key),
            conflict,
        )
        # Reuse with different amount_rp.
        self.assertEqual(
            self.execute(public_id, TARGET_ID, DIR_CREDIT, OTHER_AMOUNT_RP, REASON, idempotency_key=key),
            conflict,
        )
        # Reuse with different reason.
        self.assertEqual(
            self.execute(public_id, TARGET_ID, DIR_CREDIT, AMOUNT_RP, OTHER_REASON, idempotency_key=key),
            conflict,
        )
        # Reuse with different capability (bank.account.block).
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.BANK_BLOCK, "vault_epoch": self.authority.vault_epoch,
            "target_id": TARGET_ID, "idempotency_key": key,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }), conflict)
        # Reuse while pending.
        pending_key = uuid4().hex
        reason_hash = sha256(REASON.encode("utf-8")).hexdigest()
        self.authority._executions.setdefault(self.session_id, {})[pending_key] = control.Execution(
            pending_key, TARGET_ID, CAPABILITY, self.authority.vault_epoch, public_id,
            value=(DIR_CREDIT, AMOUNT_RP, reason_hash),
        )
        self.assertEqual(self.execute(public_id, idempotency_key=pending_key), conflict)
        self.preparer.assert_called_once_with(TARGET_ID, DIR_CREDIT, AMOUNT_RP, REASON)

        # Different Operator session may reuse the same idempotency key.
        self.session_id, self.token, _ = self.issue()
        self.seed_ledger()
        other_elevation = self.elevate()
        self.assertTrue(self.execute(
            other_elevation, OTHER_TARGET_ID, DIR_DEBIT, OTHER_AMOUNT_RP, OTHER_REASON, idempotency_key=key,
        )["ok"])

        # Shared 128-key per-session execution limit.
        executions = self.authority._executions.setdefault(self.session_id, {})
        while len(executions) < control.MAX_SESSION_EXECUTIONS:
            filler = uuid4().hex
            executions[filler] = control.Execution(filler, TARGET_ID, control.BANK_BLOCK, self.authority.vault_epoch)
        self.assertEqual(self.execute(other_elevation, TARGET_ID, DIR_CREDIT, AMOUNT_RP, REASON),
                         {"ok": False, "reason": "limit"})

        # Strict schema and value validation.
        for bad in (
            {"target_id": "invalid target!"},
            {"target_id": "ab"},
            {"target_id": None},
            {"direction": "refund"},
            {"direction": "CREDIT"},
            {"direction": None},
            {"amount_rp": 0},
            {"amount_rp": -100},
            {"amount_rp": True},
            {"amount_rp": False},
            {"amount_rp": 100.5},
            {"amount_rp": "100"},
            {"amount_rp": control.MAX_BANK_BALANCE_ADJUST_RP + 1},
            {"reason": ""},
            {"reason": "   "},
            {"reason": "baris1\nbaris2"},
            {"reason": "x" * (control.MAX_BANK_BALANCE_ADJUST_REASON_LENGTH + 1)},
            {"reason": None},
            {"bank_balance_elevation_id": "invalid"},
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
        secret_reason = PRIVATE_VALUES[4]
        result = self.execute(public_id, TARGET_ID, DIR_DEBIT, AMOUNT_RP, secret_reason, idempotency_key=key)
        self.assertTrue(result["ok"])
        self.revoke()

        audit = self.audit.read_text(encoding="utf-8")
        for sensitive in (
            TARGET_ID, DIR_CREDIT, DIR_DEBIT, str(AMOUNT_RP), secret_reason, key, self.session_id,
            self.token, self.vault_token, self.pairing, self.dek.hex(), *PRIVATE_VALUES,
        ):
            self.assertNotIn(sensitive, audit)

        entries = [json.loads(line) for line in audit.splitlines()][2:]
        self.assertEqual([entry["action"] for entry in entries], [
            "CONTROL_BANK_BALANCE_ELEVATION_REQUEST",
            "CONTROL_BANK_BALANCE_ELEVATION_APPROVE",
            "CONTROL_EXECUTE_START",
            "CONTROL_EXECUTE",
            "CONTROL_BANK_BALANCE_ELEVATION_END",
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

        for invalid_cap in (control.STATUS_READ, control.BANK_PAYMENT_RECONCILE, TARGET_ID, PRIVATE_VALUES[0]):
            with self.assertRaises(ValueError):
                dev_vault.record_control_plane_audit(
                    "bank_balance_elevation_approve", "approved", invalid_cap, uuid4(),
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
                "Elevasi Penyesuaian Saldo /bank",
                "Peringatan dampak finansial nyata /bank",
                CAPABILITY,
                "credit",
                "debit",
                "saldo nasabah",
                "treasury",
                public_id,
                "data-remaining=",
            ):
                self.assertIn(expected, panel.text)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
            approve_url = web.PANEL_PATH + "bank-balance-approve"
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id}, headers=headers).status_code, 403)
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id, "csrf": csrf}).status_code, 403)
            self.assertFalse(self.authorize()["ok"])

            form = {"request_id": public_id, "csrf": csrf}
            self.assertEqual(vault.post(approve_url, data=form, headers=headers).status_code, 303)
            self.assertTrue(self.authorize()["ok"])

            active_panel = vault.get(web.PANEL_PATH)
            self.assertIn("Cabut Elevasi Penyesuaian Saldo Bank", active_panel.text)
            self.assertEqual(vault.post(web.PANEL_PATH + "bank-balance-revoke", data=form,
                                        headers=headers).status_code, 303)
            self.assertFalse(self.authorize()["ok"])

            # Verify reject flow on a new pending request.
            self.assertTrue(self.request_step_up()["ok"])
            rejected_id = self.status()["public_id"]
            self.assertEqual(vault.post(web.PANEL_PATH + "bank-balance-reject",
                                        data={"request_id": rejected_id, "csrf": csrf},
                                        headers=headers).status_code, 303)
            self.assertEqual(self.status(), {"state": "inactive"})

    def test_websocket_ipc_caps_deadline_helpers_and_releases_locks_before_reply(self):
        self.authority = control.ControlAuthority(prepare_bank_balance_adjust=self.preparer)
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
            if kind == "request" and op in ("request_bank_balance_elevation", "execute_bank_balance_adjust"):
                signed_deadlines.append(body["commit_deadline"] - ipc.monotonic())
            if kind == "reply" and op == "execute_bank_balance_adjust":
                events.append(("reply", op))
            return sign_frame(creds, kind, op, seq, nonce, body)

        with (patch.object(sys.modules[__name__], "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame),
              self.websocket_bridge(credentials) as bridge):
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
            self.assertEqual(
                bridge.request_bank_balance_elevation(
                    token=self.token, commit_deadline=control.monotonic() + 30.0,
                ),
                {"ok": True},
            )
            pending = bridge.check_bank_balance_elevation(token=self.token)["bank_balance_elevation"]
            public_id = pending["public_id"]
            self.assertEqual(pending["state"], "pending")
            self.assertTrue(self.decide("approve", public_id))
            self.assertTrue(bridge.allows(self.token, CAPABILITY))
            self.after_stage.side_effect = lambda: events.append(("stage", "bank_ledger.json"))
            result = bridge.execute_bank_balance_adjust(
                token=self.token,
                vault_epoch=self.authority.vault_epoch,
                bank_balance_elevation_id=public_id,
                target_id=TARGET_ID,
                direction=DIR_CREDIT,
                amount_rp=AMOUNT_RP,
                reason=REASON,
                idempotency_key=uuid4().hex,
                commit_deadline=control.monotonic() + 30.0,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(len(signed_deadlines), 2)
            for remaining in signed_deadlines:
                self.assertGreater(remaining, 0)
                self.assertLessEqual(remaining, bridge._timeout + 1e-6)
            self.assertEqual(events, [
                ("acquire", ".bank.lock"),
                ("stage", "bank_ledger.json"),
                ("release", ".bank.lock"),
                ("reply", "execute_bank_balance_adjust"),
            ])
            self.assertEqual(bridge.revoke_bank_balance_elevation(token=self.token), {"ok": True})
            self.assertFalse(bridge.allows(self.token, CAPABILITY))


class BankBalanceAdjustAdapterTests(unittest.TestCase):
    """Real `/bank` balance inspection and atomic journal-based adjustment adapter tests."""

    issue = BankBalanceAdjustAuthorityTests.issue
    request_step_up = BankBalanceAdjustAuthorityTests.request_step_up
    status = BankBalanceAdjustAuthorityTests.status
    revoke = BankBalanceAdjustAuthorityTests.revoke
    authorize = BankBalanceAdjustAuthorityTests.authorize
    decide = BankBalanceAdjustAuthorityTests.decide
    elevate = BankBalanceAdjustAuthorityTests.elevate
    execute = BankBalanceAdjustAuthorityTests.execute

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-adjust-adapter-")))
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

        class PairedAuthority(actions.BankBalanceAdjustRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_bank_balance_adjust=actions.prepare_bank_balance_adjust)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def write_fixtures(self, *, alice_balance=500_000, bob_balance=100_000, treasury_balance=200_000):
        write_json_atomic(str(self.billing), {"invoices": [{"id": "INV-1", "status": "LUNAS"}],
                                              "pending_checkouts": {}})
        write_json_atomic(str(self.shop_journal), {"status": "pending", "marker": "shop-untouched"})
        self.billing_before = self.billing.read_bytes()
        self.shop_before = self.shop_journal.read_bytes()

        write_json_atomic(str(self.users), {
            "version": 1,
            "users": {
                TARGET_ID: {
                    "username": TARGET_ID,
                    "role": "customer",
                    "blocked": False,
                    "account_number": "8801-1111-2222",
                    "display_name": "Alice Display Secret",
                    "password_hash": "pw-hash-alice-secret",
                    "password_salt": "pw-salt-alice-secret",
                    "session_token": "tok-alice-secret",
                    "vault_browser_id": "BVLT-alice-secret",
                    "secret_key": "sk-alice-secret",
                },
                OTHER_TARGET_ID: {
                    "username": OTHER_TARGET_ID,
                    "role": "customer",
                    "blocked": True,
                    "block_reason": "Alasan blokir rahasia",
                    "account_number": "8801-3333-4444",
                },
                "charlie_bad_bal": {
                    "username": "charlie_bad_bal",
                    "role": "customer",
                    "blocked": False,
                },
                "dana_bool_bal": {
                    "username": "dana_bool_bal",
                    "role": "customer",
                    "blocked": False,
                },
                "eve_str_bal": {
                    "username": "eve_str_bal",
                    "role": "customer",
                    "blocked": False,
                },
                "frank_no_ledger": {
                    "username": "frank_no_ledger",
                    "role": "customer",
                    "blocked": False,
                },
                "gina_bad_tier": {
                    "username": "gina_bad_tier",
                    "role": "customer",
                    "blocked": False,
                },
                "bank_boss": {
                    "username": "bank_boss",
                    "role": "bank_admin",
                    "blocked": False,
                    "account_number": "8801-0000-0001",
                    "password_hash": "pw-hash-admin-secret",
                    "password_salt": "pw-salt-admin-secret",
                },
                "unknown_role_user": {
                    "username": "unknown_role_user",
                    "role": "auditor",
                    "blocked": False,
                },
            },
        })
        self.users_before = self.users.read_bytes()

        write_json_atomic(str(self.ledger), {
            "version": 1,
            "treasury": {
                "balance_rp": treasury_balance,
                "mutations": [],
                "totals_by_type": {"PAJAK_LANGGANAN": 50_000},
            },
            "promo_cashback_total_rp": 12_345,
            "admin_audit_log": [],
            "payment_intents": {
                "BPI-1234ABCD": {
                    "intent_id": "BPI-1234ABCD",
                    "payer_username": TARGET_ID,
                    "status": "pending",
                    "otp_hash": "otp-hash-secret",
                    "otp_salt": "otp-salt-secret",
                },
            },
            "payments": [
                {
                    "payment_id": "BPAY-20261226100000-AA11",
                    "status": "SETTLED",
                    "payer_username": TARGET_ID,
                    "merchant_username": OTHER_TARGET_ID,
                    "base_amount_rp": 100_000,
                    "tax_rp": 10_000,
                },
            ],
            "accounts": {
                TARGET_ID: {
                    "username": TARGET_ID,
                    "balance_rp": alice_balance,
                    "tier_state": {"current_tier": "premium"},
                    "card": {
                        "holder_name": "ALICE HOLDER SECRET",
                        "last4": "9876",
                        "expiry": "12/30",
                        "cvv_hash": "cvv-hash-secret",
                        "cvv_salt": "cvv-salt-secret",
                        "card_number_enc": "v1:pan-enc-secret",
                        "cvv_enc": "v1:cvv-enc-secret",
                        "card_fingerprint": "fp-secret-1234",
                    },
                    "otp_inbox": [
                        {"id": "BOTP-1111AAAA", "code": "987654", "status": "active"},
                    ],
                    "mutations": [
                        {
                            "id": "BTX-20261226090000-AA01",
                            "time": "2026-12-26T09:00:00",
                            "type": "DEPOSIT",
                            "description": "Deposit awal",
                            "amount_rp": alice_balance,
                            "balance_after_rp": alice_balance,
                        },
                    ],
                    "savings_goals": [],
                },
                OTHER_TARGET_ID: {
                    "username": OTHER_TARGET_ID,
                    "balance_rp": bob_balance,
                    "tier_state": {"current_tier": "regular"},
                    "mutations": [],
                    "otp_inbox": [],
                    "savings_goals": [],
                },
                "charlie_bad_bal": {"username": "charlie_bad_bal", "balance_rp": -50, "mutations": []},
                "dana_bool_bal": {"username": "dana_bool_bal", "balance_rp": True, "mutations": []},
                "eve_str_bal": {"username": "eve_str_bal", "balance_rp": "100", "mutations": []},
                "gina_bad_tier": {
                    "username": "gina_bad_tier",
                    "balance_rp": 0,
                    "tier_state": {"current_tier": "vip_invalid"},
                    "mutations": [],
                },
                "orphan_ledger_only": {"username": "orphan_ledger_only", "balance_rp": 999, "mutations": []},
            },
        })
        self.before = self.ledger.read_bytes()

    def assert_side_stores_untouched(self):
        self.assertEqual(self.users.read_bytes(), self.users_before)
        self.assertEqual(self.billing.read_bytes(), self.billing_before)
        self.assertEqual(self.shop_journal.read_bytes(), self.shop_before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_inspection_reads_only_allowlisted_fields_without_rewriting_files(self):
        def snapshot():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.iterdir()}

        before = snapshot()
        with (patch.object(bank_service, "_load_users_unlocked", side_effect=AssertionError("users loader")),
              patch.object(bank_service, "_load_ledger_unlocked", side_effect=AssertionError("ledger loader")),
              patch.object(bank_service, "recover_shop_journal", side_effect=AssertionError("recovery"))):
            rows = cp_status.collect_bank_balance_targets()

        self.assertEqual(rows, [
            {"username": TARGET_ID, "role": "customer", "blocked": False,
             "balance_rp": 500_000, "tier": "premium"},
            {"username": "bank_boss", "role": "bank_admin", "blocked": False,
             "balance_rp": None, "tier": None},
            {"username": OTHER_TARGET_ID, "role": "customer", "blocked": True,
             "balance_rp": 100_000, "tier": "regular"},
            {"username": "charlie_bad_bal", "role": "customer", "blocked": False,
             "balance_rp": None, "tier": None},
            {"username": "dana_bool_bal", "role": "customer", "blocked": False,
             "balance_rp": None, "tier": None},
            {"username": "eve_str_bal", "role": "customer", "blocked": False,
             "balance_rp": None, "tier": None},
            {"username": "frank_no_ledger", "role": "customer", "blocked": False,
             "balance_rp": None, "tier": None},
            {"username": "gina_bad_tier", "role": "customer", "blocked": False,
             "balance_rp": 0, "tier": None},
        ])
        expected_keys = {"username", "role", "blocked", "balance_rp", "tier"}
        for row in rows:
            self.assertEqual(set(row.keys()), expected_keys)
        serialized = json.dumps(rows)
        for sensitive in (
            "pw-hash", "pw-salt", "otp-hash", "otp-salt", "987654", "pan-enc", "cvv-enc", "cvv-hash",
            "cvv-salt", "12/30", "9876", "fp-secret", "ALICE HOLDER", "Alice Display", "8801-",
            "tok-alice", "BVLT-alice", "sk-alice", "shop-untouched", "Alasan blokir", "orphan_ledger_only",
            "unknown_role_user",
        ):
            self.assertNotIn(sensitive, serialized)
        self.assertEqual(snapshot(), before)

        # Corrupt and missing stores return None without creating or repairing files.
        self.ledger.write_text("{corrupt", encoding="utf-8")
        self.assertIsNone(cp_status.collect_bank_balance_targets())
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), "{corrupt")
        self.ledger.unlink()
        self.assertIsNone(cp_status.collect_bank_balance_targets())
        self.assertFalse(self.ledger.exists())

        self.write_fixtures()
        self.users.write_text("[]", encoding="utf-8")
        self.assertIsNone(cp_status.collect_bank_balance_targets())
        self.assertEqual(self.users.read_text(encoding="utf-8"), "[]")
        self.users.unlink()
        self.assertIsNone(cp_status.collect_bank_balance_targets())
        self.assertFalse(self.users.exists())

    def test_credit_increases_balance_writes_journal_treasury_and_admin_audit_and_is_ui_compatible(self):
        self.write_fixtures(treasury_balance=300_000)
        before_data = json.loads(self.before)
        elevation_id, key = self.elevate(), uuid4().hex
        first = self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 250_000, f"  {REASON}  ", idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(
            self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 250_000, REASON, idempotency_key=key),
            first,
        )

        saved = json.loads(self.ledger.read_bytes())
        acc = saved["accounts"][TARGET_ID]
        self.assertEqual(acc["balance_rp"], 750_000)
        mut = acc["mutations"][0]
        self.assertTrue(mut["id"].startswith("BTX-"))
        self.assertEqual(mut["type"], "ADJUSTMENT_CREDIT")
        self.assertEqual(mut["amount_rp"], 250_000)
        self.assertEqual(mut["balance_after_rp"], 750_000)
        self.assertIn(REASON, mut["description"])
        self.assertEqual(len(acc["mutations"]), 2)

        tr = saved["treasury"]
        self.assertEqual(tr["balance_rp"], 50_000)
        tr_mut = tr["mutations"][0]
        self.assertTrue(tr_mut["id"].startswith("TR-"))
        self.assertEqual(tr_mut["type"], "ADJUSTMENT_CREDIT_CONTRA")
        self.assertEqual(tr_mut["amount_rp"], -250_000)
        self.assertEqual(tr_mut["balance_after_rp"], 50_000)
        self.assertIn(TARGET_ID, tr_mut["description"])
        self.assertIn(REASON, tr_mut["description"])
        self.assertEqual(tr["totals_by_type"]["ADJUSTMENT_CREDIT_CONTRA"], -250_000)
        self.assertEqual(tr["totals_by_type"]["PAJAK_LANGGANAN"], 50_000)

        audit = saved["admin_audit_log"][0]
        self.assertTrue(audit["id"].startswith("AUD-"))
        self.assertEqual(audit["action"], "BALANCE_ADJUST_CREDIT")
        self.assertEqual(audit["admin"], "Control Plane")
        self.assertEqual(audit["target_username"], TARGET_ID)
        self.assertEqual(audit["old_tier"], "premium")
        self.assertEqual(audit["mode"], "CREDIT")
        self.assertEqual(audit["direction"], DIR_CREDIT)
        self.assertEqual(audit["amount_rp"], 250_000)
        self.assertEqual(audit["balance_before_rp"], 500_000)
        self.assertEqual(audit["balance_after_rp"], 750_000)
        self.assertEqual(audit["reason"], REASON)
        self.assertEqual(audit["mutation_id"], mut["id"])
        self.assertEqual(audit["treasury_mutation_id"], tr_mut["id"])

        # Unrelated ledger sections and external stores remain untouched.
        self.assertEqual(saved["promo_cashback_total_rp"], before_data["promo_cashback_total_rp"])
        self.assertEqual(saved["payment_intents"], before_data["payment_intents"])
        self.assertEqual(saved["payments"], before_data["payments"])
        self.assertEqual(saved["accounts"][OTHER_TARGET_ID], before_data["accounts"][OTHER_TARGET_ID])
        self.assert_side_stores_untouched()

        # Verify /bank UI renderers & monthly reports accept the adjustment entries cleanly.
        formatted_cust = bank_portal._format_mutations(acc["mutations"])
        self.assertEqual(formatted_cust[0][1], "ADJUSTMENT_CREDIT")
        formatted_tr = bank_portal._format_mutations(tr["mutations"])
        self.assertEqual(formatted_tr[0][1], "ADJUSTMENT_CREDIT_CONTRA")
        audit_rows = bank_admin_features.format_override_log_rows(saved["admin_audit_log"])
        self.assertEqual(len(audit_rows), 1)
        self.assertEqual(audit_rows[0][8], REASON)
        month_key = mut["time"][:7]
        analytics = bank_premium_features.compute_financial_analytics(
            acc, saved["payments"], TARGET_ID, month_key=month_key,
        )
        self.assertEqual(analytics["total_inflow_rp"], 750_000)
        stmt = bank_premium_features.compute_monthly_statement(
            acc, saved["payments"], {"username": TARGET_ID}, {"tier_label": "Premium"}, month_key=month_key,
        )
        self.assertEqual(stmt["opening_balance_rp"], 0)
        self.assertEqual(stmt["total_inflow_rp"], 750_000)
        self.assertEqual(stmt["closing_balance_rp"], 750_000)

    def test_credit_rejects_insufficient_treasury_safely_and_allows_exact_drain(self):
        elevation_id = self.elevate()

        # treasury_balance is 200_000 by default: amount > treasury must be rejected without touching ledger.
        for over_amount in (200_001, 250_000):
            with self.subTest(over_amount=over_amount):
                rejected = self.execute(elevation_id, TARGET_ID, DIR_CREDIT, over_amount, REASON)
                self.assertEqual(rejected["outcome"], "rejected")
                self.assertEqual(rejected["reason"], "target")
                self.assertEqual(self.ledger.read_bytes(), self.before)
                self.assert_side_stores_untouched()

        # Zero and negative treasury block credit even for Rp 1, while debit still succeeds and replenishes treasury.
        for bad_treasury in (0, -10_000):
            with self.subTest(bad_treasury=bad_treasury):
                self.write_fixtures(treasury_balance=bad_treasury)
                rejected = self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 1, REASON)
                self.assertEqual(rejected["outcome"], "rejected")
                self.assertEqual(rejected["reason"], "target")
                self.assertEqual(self.ledger.read_bytes(), self.before)
                self.assert_side_stores_untouched()

                debit_ok = self.execute(elevation_id, TARGET_ID, DIR_DEBIT, 50_000, OTHER_REASON)
                self.assertTrue(debit_ok["ok"])
                saved = json.loads(self.ledger.read_bytes())
                self.assertEqual(saved["accounts"][TARGET_ID]["balance_rp"], 450_000)
                self.assertEqual(saved["treasury"]["balance_rp"], bad_treasury + 50_000)
                self.assert_side_stores_untouched()

        # Exact match treasury == amount_rp is allowed and leaves treasury at 0.
        self.write_fixtures(treasury_balance=200_000)
        exact_ok = self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 200_000, REASON)
        self.assertTrue(exact_ok["ok"])
        saved = json.loads(self.ledger.read_bytes())
        self.assertEqual(saved["accounts"][TARGET_ID]["balance_rp"], 700_000)
        self.assertEqual(saved["treasury"]["balance_rp"], 0)
        self.assertEqual(saved["treasury"]["mutations"][0]["balance_after_rp"], 0)
        self.assert_side_stores_untouched()

    def test_debit_decreases_balance_writes_journal_and_rejects_insufficient_balance_safely(self):
        before_data = json.loads(self.before)
        elevation_id = self.elevate()

        # Insufficient balance rejected cleanly without mutating files.
        rejected = self.execute(elevation_id, TARGET_ID, DIR_DEBIT, 500_001, REASON)
        self.assertEqual(rejected["outcome"], "rejected")
        self.assertEqual(rejected["reason"], "target")
        self.assertEqual(self.ledger.read_bytes(), self.before)
        self.assert_side_stores_untouched()

        # Partial debit with replay.
        key = uuid4().hex
        first = self.execute(elevation_id, TARGET_ID, DIR_DEBIT, 200_000, REASON, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute(elevation_id, TARGET_ID, DIR_DEBIT, 200_000, REASON, idempotency_key=key), first)

        # Exact drain to 0 succeeds.
        drain = self.execute(elevation_id, TARGET_ID, DIR_DEBIT, 300_000, OTHER_REASON)
        self.assertTrue(drain["ok"])

        saved = json.loads(self.ledger.read_bytes())
        acc = saved["accounts"][TARGET_ID]
        self.assertEqual(acc["balance_rp"], 0)
        self.assertEqual([m["type"] for m in acc["mutations"][:2]], ["ADJUSTMENT_DEBIT", "ADJUSTMENT_DEBIT"])
        self.assertEqual([m["amount_rp"] for m in acc["mutations"][:2]], [-300_000, -200_000])
        self.assertEqual([m["balance_after_rp"] for m in acc["mutations"][:2]], [0, 300_000])

        tr = saved["treasury"]
        self.assertEqual(tr["balance_rp"], 700_000)
        self.assertEqual([m["type"] for m in tr["mutations"][:2]],
                         ["ADJUSTMENT_DEBIT_CONTRA", "ADJUSTMENT_DEBIT_CONTRA"])
        self.assertEqual([m["amount_rp"] for m in tr["mutations"][:2]], [300_000, 200_000])
        self.assertEqual(tr["totals_by_type"]["ADJUSTMENT_DEBIT_CONTRA"], 500_000)

        self.assertEqual(saved["admin_audit_log"][0]["action"], "BALANCE_ADJUST_DEBIT")
        self.assertEqual(saved["admin_audit_log"][0]["mode"], "DEBIT")
        self.assertEqual(saved["admin_audit_log"][0]["balance_before_rp"], 300_000)
        self.assertEqual(saved["admin_audit_log"][0]["balance_after_rp"], 0)
        self.assertEqual(saved["admin_audit_log"][1]["action"], "BALANCE_ADJUST_DEBIT")
        self.assertEqual(saved["admin_audit_log"][1]["balance_before_rp"], 500_000)
        self.assertEqual(saved["admin_audit_log"][1]["balance_after_rp"], 300_000)

        self.assertEqual(saved["promo_cashback_total_rp"], before_data["promo_cashback_total_rp"])
        self.assertEqual(saved["payment_intents"], before_data["payment_intents"])
        self.assertEqual(saved["payments"], before_data["payments"])
        self.assert_side_stores_untouched()

        month_key = acc["mutations"][0]["time"][:7]
        analytics = bank_premium_features.compute_financial_analytics(
            acc, saved["payments"], TARGET_ID, month_key=month_key,
        )
        self.assertEqual(analytics["total_outflow_rp"], 500_000)
        stmt = bank_premium_features.compute_monthly_statement(
            acc, saved["payments"], {"username": TARGET_ID}, {"tier_label": "Regular"}, month_key=month_key,
        )
        self.assertEqual(stmt["closing_balance_rp"], 0)

    def test_invalid_targets_inputs_and_missing_or_corrupt_stores_rejected_safely(self):
        elevation_id = self.elevate()
        for bad_target in ("bank_boss", "nonexistent_acc", "frank_no_ledger", "unknown_role_user"):
            with self.subTest(bad_target=bad_target):
                res = self.execute(elevation_id, bad_target, DIR_CREDIT, 1_000, REASON)
                self.assertEqual(res["outcome"], "rejected")
                self.assertEqual(res["reason"], "target")

        for bad in (
            {"direction": "refund"},
            {"direction": "CREDIT"},
            {"direction": ""},
            {"direction": None},
            {"amount_rp": 0},
            {"amount_rp": -1},
            {"amount_rp": True},
            {"amount_rp": False},
            {"amount_rp": 12.5},
            {"amount_rp": "100"},
            {"amount_rp": actions.MAX_BANK_BALANCE_ADJUST_RP + 1},
            {"reason": ""},
            {"reason": "   "},
            {"reason": "a\nb"},
            {"reason": "a\tb"},
            {"reason": "\x00"},
            {"reason": "x" * 201},
            {"reason": None},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.execute(elevation_id, **bad), {"ok": False})

        # Direct preparer rejects invalid parameters with ValueError.
        for args in (
            (TARGET_ID, "refund", 1_000, REASON),
            (TARGET_ID, DIR_CREDIT, 0, REASON),
            (TARGET_ID, DIR_CREDIT, -5, REASON),
            (TARGET_ID, DIR_CREDIT, True, REASON),
            (TARGET_ID, DIR_CREDIT, 10.5, REASON),
            (TARGET_ID, DIR_CREDIT, actions.MAX_BANK_BALANCE_ADJUST_RP + 1, REASON),
            (TARGET_ID, DIR_CREDIT, 1_000, ""),
            (TARGET_ID, DIR_CREDIT, 1_000, "   "),
            (TARGET_ID, DIR_CREDIT, 1_000, "line1\nline2"),
            (TARGET_ID, DIR_CREDIT, 1_000, "x" * 201),
        ):
            with self.subTest(direct_args=args), self.assertRaises(ValueError):
                with actions.prepare_bank_balance_adjust(*args):
                    pass

        self.assertEqual(self.ledger.read_bytes(), self.before)
        self.assert_side_stores_untouched()

        # Missing stores return rejected/target without creating files.
        self.ledger.unlink()
        self.assertEqual(self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 1_000, REASON)["reason"], "target")
        self.assertFalse(self.ledger.exists())
        self.write_fixtures()
        self.users.unlink()
        self.assertEqual(self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 1_000, REASON)["reason"], "target")
        self.assertFalse(self.users.exists())

        # Corrupt ledger fails safely without overwriting/repairing it.
        self.write_fixtures()
        self.ledger.write_text("{broken", encoding="utf-8")
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute(elevation_id, TARGET_ID, DIR_CREDIT, 1_000, REASON)["reason"], "storage")
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), "{broken")
        self.assert_side_stores_untouched()

    def test_cancel_before_commit_discards_temp_file_and_preserves_ledger(self):
        real_write_json = actions.write_json_atomic
        for direction, interrupt in (
            (DIR_CREDIT, lambda: self.authority.lock_vault(self.vault_token)),
            (DIR_DEBIT, lambda: self.decide("revoke", self.status()["public_id"])),
            (DIR_CREDIT, lambda: self.authority.mark_bridge_lost()),
        ):
            with self.subTest(direction=direction):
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
                    res = self.execute(elevation_id, TARGET_ID, direction, 50_000, REASON)
                    self.assertEqual(res["outcome"], "rejected")
                self.assertEqual(self.ledger.read_bytes(), self.before)
                self.assert_side_stores_untouched()

    def test_websocket_ipc_acquires_only_bank_lock_releases_before_reply_and_vault_wiring(self):
        class PairedAuthority(actions.BankBalanceAdjustRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_bank_balance_adjust=actions.prepare_bank_balance_adjust)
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
            if kind == "reply" and op == "execute_bank_balance_adjust":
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
                        res = bridge.execute_bank_balance_adjust(
                            token=self.token,
                            vault_epoch=self.authority.vault_epoch,
                            bank_balance_elevation_id=elevation_id,
                            target_id=TARGET_ID,
                            direction=DIR_CREDIT,
                            amount_rp=50_000,
                            reason=REASON,
                            idempotency_key=uuid4().hex,
                            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                        )
                    self.assertTrue(res["ok"])
                    self.assertEqual(events, [
                        ("acquire", ".bank.lock"),
                        ("release", ".bank.lock"),
                        ("reply", "execute_bank_balance_adjust"),
                    ])
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

        # Verify vault.create_paired_vault_app wires both mixin and preparer without importing vault.
        vault_source = (Path(__file__).resolve().parents[1] / "vault.py").read_text(encoding="utf-8")
        tree = ast.parse(vault_source)
        self.assertIn("prepare_bank_balance_adjust=prepare_bank_balance_adjust", vault_source)
        class_defs = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                      and node.name == "PairedVaultAuthority"]
        self.assertEqual(len(class_defs), 1)
        bases = {base.id for base in class_defs[0].bases if isinstance(base, ast.Name)}
        self.assertTrue({
            "AppOverrideRequests",
            "BankPaymentReconcileRequests",
            "BankBalanceAdjustRequests",
            "ControlAuthority",
        } <= bases)


CONTROL_ORIGIN = "http://control.localhost:7860"


class BankBalanceAdjustWebTests(unittest.TestCase):
    """End-to-end Tahap 4C `/bank` balance adjustment gateway, modal, CSP, and security tests."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-adjust-web-")))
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

        class PairedAuthority(actions.BankBalanceAdjustRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_bank_balance_adjust=actions.prepare_bank_balance_adjust)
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

    def write_fixtures(self, *, alice_balance=500_000, treasury_balance=200_000):
        write_json_atomic(str(self.users), {"version": 1, "users": {
            TARGET_ID: {
                "username": TARGET_ID,
                "role": "customer",
                "blocked": False,
                "account_number": "8801-1111-2222",
                "display_name": "Alice Display Secret",
                "password_hash": "secret-pw-hash",
                "session_token": "secret-session-tok",
            },
            "bank_boss": {
                "username": "bank_boss",
                "role": "bank_admin",
                "blocked": False,
                "account_number": "8801-0000-0001",
                "password_hash": "secret-admin-pw-hash",
            },
        }})
        write_json_atomic(str(self.billing), {"invoices": [], "pending_checkouts": {}})
        write_json_atomic(str(self.shop_journal), {"status": "pending", "marker": "untouched"})
        self.users_before = self.users.read_bytes()
        self.billing_before = self.billing.read_bytes()
        self.shop_before = self.shop_journal.read_bytes()

        write_json_atomic(str(self.ledger), {
            "version": 1,
            "treasury": {
                "balance_rp": treasury_balance,
                "mutations": [],
                "totals_by_type": {"PAJAK_LANGGANAN": 50_000},
            },
            "promo_cashback_total_rp": 0,
            "admin_audit_log": [],
            "payment_intents": {},
            "payments": [],
            "accounts": {
                TARGET_ID: {
                    "username": TARGET_ID,
                    "balance_rp": alice_balance,
                    "tier_state": {"current_tier": "premium"},
                    "card": {
                        "holder_name": "ALICE HOLDER SECRET",
                        "last4": "9876",
                        "expiry": "12/30",
                        "card_number_enc": "v1:secret-pan-cipher",
                        "cvv_enc": "v1:secret-cvv-cipher",
                    },
                    "mutations": [],
                    "otp_inbox": [],
                    "savings_goals": [],
                },
            },
        })
        self.before = self.ledger.read_bytes()

    def stored(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def assert_unchanged(self):
        self.assertEqual(self.ledger.read_bytes(), self.before)
        self.assertEqual(self.users.read_bytes(), self.users_before)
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
        csrf = web._nonce(self.gateway.key, self.token, "request-bank-balance-access")
        return self.browser.post(
            web.BANK_BALANCE_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        )

    def approve_elevation(self):
        panel = self.vault.get(web.PANEL_PATH)
        card = panel.text.split('data-elevation="bank-balance"', 1)[1]
        public_id = re.search(r'name="request_id" value="([a-f0-9]{32})"', card)[1]
        csrf = self.hidden(panel, "csrf")
        self.assertEqual(self.vault.post(
            web.PANEL_PATH + "bank-balance-approve",
            data={"csrf": csrf, "request_id": public_id},
            headers={"Origin": VAULT_ORIGIN},
        ).status_code, 303)
        return public_id

    def adjust_form(self, target_id=TARGET_ID, direction=DIR_CREDIT, amount_rp=str(AMOUNT_RP),
                    reason=REASON, **overrides):
        form = {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": CAPABILITY,
            "target_id": target_id,
            "direction": direction,
            "amount_rp": amount_rp,
            "reason": reason,
            "idempotency_key": uuid4().hex,
            "confirmation": "confirmed",
        }
        form.update(overrides)
        return {k: v for k, v in form.items() if v is not None}

    def post_action(self, form, **headers):
        return self.browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def test_cross_role_and_unelevated_operator_get_403_and_skip_read(self):
        with patch.object(web, "collect_bank_balance_targets",
                          side_effect=AssertionError("must not read without elevation")):
            for bundle in (control.OBSERVER, control.SOVEREIGN):
                self.browser.cookies.clear()
                self.issue(bundle)
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn("Jurnal Penyesuaian Saldo Bank", page.text)
                self.assertNotIn('id="bank-balance-details"', page.text)
                self.assertEqual(self.request_elevation().status_code, 403)
                response = self.post_action(self.adjust_form())
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json(), {"detail": "Akses ditolak."})
                self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
                self.assert_unchanged()

            self.browser.cookies.clear()
            self.issue(control.OPERATOR)
            page = self.browser.get(web.CONTROL_PATH)
            self.assertIn("Aksi Reversibel", page.text)
            self.assertIn("Sesi Aktif &amp; Pencabutan Paksa", page.text)
            self.assertIn("Rekonsiliasi Refund &amp; Intent Tertunda", page.text)
            self.assertIn("Minta Akses Penyesuaian Saldo", page.text)
            self.assertNotIn("data-bank-balance-table", page.text)
            response = self.post_action(self.adjust_form())
            self.assertEqual(response.status_code, 403)
            self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
            self.assert_unchanged()

    def test_request_validation_host_origin_csrf_direction_amount_reason_and_confirmation(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()

        # Host, Origin, and CSRF checks.
        self.assertEqual(self.post_action(self.adjust_form(csrf="0" * 64)).status_code, 403)
        self.assertEqual(self.browser.post(web.ACTIONS_PATH, data=self.adjust_form()).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.adjust_form(),
            headers={"Origin": "http://evil.example:7860"},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.adjust_form(),
            headers={"Host": "evil.localhost:7860", "Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.BANK_BALANCE_ACCESS_PATH, data={"csrf": "0" * 64}, headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.BANK_BALANCE_ACCESS_PATH,
            data={"csrf": web._nonce(self.gateway.key, self.token, "request-bank-balance-access")},
        ).status_code, 403)

        # Direction, amount_rp, reason, confirmation, target_id, and idempotency_key checks.
        for bad in (
            {"direction": "refund"},
            {"direction": "CREDIT"},
            {"direction": ""},
            {"direction": None},
            {"amount_rp": "0"},
            {"amount_rp": "-5"},
            {"amount_rp": "10.5"},
            {"amount_rp": "100000001"},
            {"amount_rp": "abc"},
            {"amount_rp": ""},
            {"amount_rp": None},
            {"reason": ""},
            {"reason": "   "},
            {"reason": "x" * 201},
            {"reason": "a\nb"},
            {"reason": None},
            {"confirmation": "yes"},
            {"confirmation": None},
            {"target_id": "ab"},
            {"idempotency_key": "invalid"},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.post_action(self.adjust_form(**bad)).status_code, 400)

        # Unexpected 9th extra field fails closed with HTTP 403.
        self.assertEqual(self.post_action(self.adjust_form(extra="1")).status_code, 403)

        # bank_admin target, missing target, insufficient debit, and insufficient treasury credit return generic HTTP 404.
        for form in (
            self.adjust_form(target_id="bank_boss"),
            self.adjust_form(target_id="missing_user"),
            self.adjust_form(direction=DIR_DEBIT, amount_rp="500001"),
            self.adjust_form(direction=DIR_CREDIT, amount_rp="200001"),
        ):
            response = self.post_action(form)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assert_unchanged()

    def test_full_flow_ui_security_headers_credit_debit_and_idempotency(self):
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
            "Jurnal Penyesuaian Saldo Bank",
            'data-elevation-seconds="bank-balance" data-elevation-format="mmss"',
            "Kredit (+ saldo)",
            "Debit (− saldo)",
            "Peringatan Dampak Finansial",
            "impact-warning",
            "impact-danger",
            "data-bank-balance-confirm",
            "data-balance-before",
            "data-balance-after",
            "kas/treasury",
            "<svg ",
            "Rp 500.000",
        ):
            self.assertIn(expected, page.text)

        # bank_admin row has no adjustment button; customer row has adjustment button.
        balance_panel = page.text.split('id="bank-balance"', 1)[1].split("</article>", 1)[0]
        boss_row = balance_panel.split("<code>bank_boss</code>", 1)[1].split("</tr>", 1)[0]
        self.assertNotIn("data-bank-balance-action", boss_row)
        alice_row = balance_panel.split(f"<code>{TARGET_ID}</code>", 1)[1].split("</tr>", 1)[0]
        self.assertIn("data-bank-balance-action", alice_row)
        self.assertIn('data-current-balance="500000"', alice_row)

        # Sensitive fields never appear in the balance panel HTML.
        for secret in (
            "secret-pw-hash", "secret-admin-pw-hash", "secret-session-tok", "secret-pan-cipher",
            "secret-cvv-cipher", "ALICE HOLDER SECRET", "Alice Display Secret", "8801-1111-2222",
        ):
            self.assertNotIn(secret, balance_panel)
            self.assertNotIn(secret, page.text)

        # Execute credit + idempotent replay + conflict.
        key_credit = uuid4().hex
        first_credit = self.post_action(self.adjust_form(
            direction=DIR_CREDIT, amount_rp="125000", reason=REASON, idempotency_key=key_credit,
        ))
        self.assertEqual(first_credit.status_code, 200)
        self.assertEqual(first_credit.json()["outcome"], "succeeded")
        self.assertEqual(
            self.post_action(self.adjust_form(
                direction=DIR_CREDIT, amount_rp="125000", reason=REASON, idempotency_key=key_credit,
            )).json(),
            first_credit.json(),
        )
        self.assertEqual(
            self.post_action(self.adjust_form(
                direction=DIR_DEBIT, amount_rp="125000", reason=REASON, idempotency_key=key_credit,
            )).status_code,
            409,
        )
        saved = self.stored(self.ledger)
        self.assertEqual(saved["accounts"][TARGET_ID]["balance_rp"], 625_000)
        self.assertEqual(saved["treasury"]["balance_rp"], 75_000)
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        self.assertIn("Rp 625.000", fragment.text)

        # Execute debit + idempotent replay + HTML fragment reload.
        key_debit = uuid4().hex
        first_debit = self.post_action(self.adjust_form(
            direction=DIR_DEBIT, amount_rp="200000", reason=OTHER_REASON, idempotency_key=key_debit,
        ))
        self.assertEqual(first_debit.status_code, 200)
        self.assertEqual(first_debit.json()["outcome"], "succeeded")
        self.assertEqual(
            self.post_action(self.adjust_form(
                direction=DIR_DEBIT, amount_rp="200000", reason=OTHER_REASON, idempotency_key=key_debit,
            )).json(),
            first_debit.json(),
        )
        saved = self.stored(self.ledger)
        self.assertEqual(saved["accounts"][TARGET_ID]["balance_rp"], 425_000)
        self.assertEqual(saved["treasury"]["balance_rp"], 275_000)
        fragment2 = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment2.status_code, 200)
        self.assertIn("Rp 425.000", fragment2.text)

    def test_none_inspection_handling_and_mid_read_revocation(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        public_id = self.approve_elevation()

        # Corrupt ledger -> collect_bank_balance_targets() returns None -> safe "Tidak tersedia."
        self.ledger.write_text("{broken", encoding="utf-8")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        panel = page.text.split('id="bank-balance"', 1)[1].split("</article>", 1)[0]
        self.assertIn("Tidak tersedia.", panel)
        self.assertNotIn("data-bank-balance-table", panel)

        # Elevation revoked during snapshot read discards adjustment table.
        self.write_fixtures()
        collect = web.collect_bank_balance_targets

        def revoke_during_read():
            rows = collect()
            self.assertTrue(self.authority.operator_bank_balance_elevation(
                self.vault_token, "bank-balance-revoke", public_id,
            ))
            return rows

        with patch.object(web, "collect_bank_balance_targets", side_effect=revoke_during_read):
            page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("data-bank-balance-table", page.text)
        self.assertIn("Minta Akses Penyesuaian Saldo", page.text)

    def test_vault_lock_and_ipc_disconnect_before_commit_cancel_and_clear_cookie(self):
        # Vault lock after staging cancels commit, returns 403, and clears session cookie.
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        real_prepare = actions.prepare_bank_balance_adjust

        @contextmanager
        def lock_after_staging(target_id, direction, amount_rp, reason):
            with real_prepare(target_id, direction, amount_rp, reason) as change:
                self.authority.lock_vault(self.vault_token)
                yield change

        self.authority._prepare_bank_balance_adjust = lock_after_staging
        response = self.post_action(self.adjust_form())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()

        # IPC disconnect before commit returns 403 and clears session cookie.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority._prepare_bank_balance_adjust = real_prepare
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).status_code, 200)
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        response = self.post_action(self.adjust_form())
        self.assertEqual(response.status_code, 403)
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
