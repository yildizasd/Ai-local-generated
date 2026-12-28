"""Isolated coverage of Control Plane Tahap 1A /work session revocation authority."""

import ast
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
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
import work_service


WORKER_CAP = control.WORK_SESSION_REVOKE
ADMIN_CAP = control.WORK_ADMIN_SESSION_REVOKE
ROLE_WORKER = control.WORK_SESSION_ROLE_WORKER
ROLE_ADMIN = control.WORK_SESSION_ROLE_ADMIN
CONFIRM = control.WORK_ADMIN_SESSION_REVOKE_CONFIRMATION
WORKER_TARGET = "work-member-fixture"
ADMIN_TARGET = "work-admin-fixture"
CONTROL_ORIGIN = "http://control.localhost:7860"
VAULT_ORIGIN = "http://127.0.0.1:7861"
PRIVATE_VALUES = (
    "WRKS-private-worker-token-12345",
    "WADM-private-admin-token-67890",
    "private-account-880177776666",
    "private-card-fingerprint-deadbeef",
    "private-pan-9999444455556666",
    "private-cvv-917",
    "private-vault-browser-VLT-555",
)


class WorkSessionRevocationAuthorityTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-sessions-")))
        self.store = self.root / "work_sessions.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        write_json_atomic(str(self.store), {
            "sessions": {
                PRIVATE_VALUES[0]: {
                    "role": ROLE_WORKER,
                    "bank_username": WORKER_TARGET,
                    "account_number": PRIVATE_VALUES[2],
                    "card_fingerprint": PRIVATE_VALUES[3],
                    "pan": PRIVATE_VALUES[4],
                    "cvv": PRIVATE_VALUES[5],
                    "vault_browser_id": PRIVATE_VALUES[6],
                },
                PRIVATE_VALUES[1]: {
                    "role": ROLE_ADMIN,
                    "username": ADMIN_TARGET,
                },
            },
        })
        self.before = self.store.read_bytes()
        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.after_stage = Mock()
        self.preparer = Mock(side_effect=self.prepare)
        self.authority = control.ControlAuthority(prepare_work_session_revoke=self.preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    @contextmanager
    def prepare(self, role, target_id):
        if role not in (ROLE_WORKER, ROLE_ADMIN):
            raise ValueError("Invalid role")
        staged = self.store.with_suffix(".tmp")
        with get_process_file_lock(str(self.root / ".work.lock")):
            payload = json.loads(self.store.read_bytes())
            sessions = payload.get("sessions", {})
            key_field = "bank_username" if role == ROLE_WORKER else "username"
            matched = any(
                rec.get("role") == role and rec.get(key_field) == target_id
                for rec in sessions.values()
            )
            if not matched:
                yield False, None
                return
            try:
                remaining = {
                    tok: rec for tok, rec in sessions.items()
                    if not (rec.get("role") == role and rec.get(key_field) == target_id)
                }
                write_json_atomic(str(staged), {"sessions": remaining})
                self.after_stage()
                yield True, lambda: os.replace(staged, self.store)
            finally:
                staged.unlink(missing_ok=True)

    def reset_store(self):
        write_json_atomic(str(self.store), json.loads(self.before))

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
        return self.call("request_work_session_elevation", {
            "token": self.token,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def status(self, token=None):
        return self.call("check_work_session_elevation", {"token": token or self.token})["work_session_elevation"]

    def revoke(self, token=None, **fields):
        return self.call("revoke_work_session_elevation", {"token": token or self.token, **fields})

    def authorize(self, capability=WORKER_CAP, token=None):
        return self.call("authorize_action", {"token": token or self.token, "capability": capability})

    def decide(self, action, public_id):
        return self.authority.operator_work_session_elevation(self.vault_token, "work-session-" + action, public_id)

    def elevate(self):
        self.assertEqual(self.request_step_up(), {"ok": True})
        entry = self.status()
        self.assertEqual(entry["state"], "pending")
        public_id = entry["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(WORKER_CAP), {
            "ok": True,
            "vault_epoch": self.authority.vault_epoch,
            "work_session_elevation_id": public_id,
        })
        return public_id

    def execute_worker(self, elevation_id, **fields):
        return self.call("execute_work_session_revoke", {
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "work_session_elevation_id": elevation_id,
            "target_id": WORKER_TARGET,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def execute_admin(self, token, **fields):
        return self.call("execute_work_admin_session_revoke", {
            "token": token,
            "vault_epoch": self.authority.vault_epoch,
            "target_id": ADMIN_TARGET,
            "confirmation": CONFIRM,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def assert_unchanged(self):
        self.assertEqual(self.store.read_bytes(), self.before)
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

    def test_step_up_required_and_separate_from_operator_app_and_bank_elevations(self):
        # Non-Operator bundles cannot request or authorize work.session.revoke.
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            _, token, _ = self.issue(bundle)
            self.assertFalse(self.request_step_up(token=token)["ok"])
            self.assertFalse(self.authorize(WORKER_CAP, token)["ok"])
            self.assertFalse(self.call("check_work_session_elevation", {"token": token})["ok"])
            self.assertFalse(self.revoke(token)["ok"])

        # Base Operator approval keeps work.worker.suspend/restore active, NOT work.session.revoke.
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.WORK_SUSPEND})["ok"])
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.WORK_RESTORE})["ok"])
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_BLOCK})["ok"])
        self.assertFalse(self.call("check", {"token": self.token, "capability": WORKER_CAP})["ok"])
        self.assertFalse(self.authorize(WORKER_CAP)["ok"])
        self.assertFalse(self.execute_worker(uuid4().hex)["ok"])

        # /app (Tahap 1/3/4) and /bank (Tahap 1/3/4) elevations do NOT authorize work.session.revoke.
        for operation, panel_field, approve, action in (
            ("request_app_elevation", "app_elevations", self.authority.operator_app_elevation, "app-approve"),
            ("request_billing_elevation", "billing_elevations", self.authority.operator_billing_elevation,
             "billing-approve"),
            ("request_bank_session_elevation", "bank_session_elevations",
             self.authority.operator_bank_session_elevation, "bank-session-approve"),
            ("request_bank_payment_elevation", "bank_payment_elevations",
             self.authority.operator_bank_payment_elevation, "bank-payment-approve"),
            ("request_bank_balance_elevation", "bank_balance_elevations",
             self.authority.operator_bank_balance_elevation, "bank-balance-approve"),
        ):
            self.assertTrue(self.call(operation, {
                "token": self.token, "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            })["ok"])
            [entry] = self.authority.operator_panel(self.vault_token)[panel_field]
            self.assertTrue(approve(self.vault_token, action, entry["public_id"]))
            self.assertFalse(self.execute_worker(entry["public_id"])["ok"])
        for cap in control.APP_OVERRIDE_CAPABILITIES:
            self.assertTrue(self.call("request_app_override_elevation", {
                "token": self.token, "capability": cap,
                "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            })["ok"])
        for entry in self.authority.operator_panel(self.vault_token)["override_elevations"]:
            self.assertTrue(self.authority.operator_app_override_elevation(
                self.vault_token, "override-approve", entry["public_id"],
            ))
            self.assertFalse(self.execute_worker(entry["public_id"])["ok"])

        # Pending request is idempotent and cannot authorize execution.
        self.assertTrue(self.request_step_up()["ok"])
        pending = self.status()
        self.assertEqual(pending["state"], "pending")
        self.assertTrue(self.request_step_up()["ok"])
        self.assertEqual(self.status()["public_id"], pending["public_id"])
        self.assertFalse(self.authorize(WORKER_CAP)["ok"])
        self.assertFalse(self.execute_worker(pending["public_id"])["ok"])

        # Approval binds exclusively to the requesting Operator session.
        self.assertTrue(self.decide("approve", pending["public_id"]))
        _, other_token, _ = self.issue()
        self.assertFalse(self.authorize(WORKER_CAP, other_token)["ok"])
        self.assertFalse(self.execute_worker(pending["public_id"], token=other_token)["ok"])
        self.assertEqual(self.revoke(other_token), {"ok": True})
        self.assertTrue(self.authorize(WORKER_CAP)["ok"])

        self.preparer.assert_not_called()
        self.assert_unchanged()
        self.assertTrue(self.execute_worker(pending["public_id"])["ok"])
        self.preparer.assert_called_once_with(ROLE_WORKER, WORKER_TARGET)
        stored = json.loads(self.store.read_bytes())["sessions"]
        self.assertNotIn(PRIVATE_VALUES[0], stored)
        self.assertIn(PRIVATE_VALUES[1], stored)

    def test_default_ttl_and_caps_by_session_and_vault_auto_lock(self):
        self.assertEqual(control.WORK_SESSION_ELEVATION_SECONDS, 120)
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

    def test_work_admin_session_revoke_requires_sovereign_and_exact_confirmation(self):
        self.assertIn(ADMIN_CAP, control.BUNDLE_CAPABILITIES[control.SOVEREIGN])
        self.assertNotIn(ADMIN_CAP, control.BUNDLE_CAPABILITIES[control.OBSERVER])
        self.assertNotIn(ADMIN_CAP, control.BUNDLE_CAPABILITIES[control.OPERATOR])

        # Observer and Operator (even with active work.session.revoke elevation) are denied.
        _, obs_token, _ = self.issue(control.OBSERVER)
        self.elevate()
        for denied_token in (obs_token, self.token):
            self.assertFalse(self.call("check", {"token": denied_token, "capability": ADMIN_CAP})["ok"])
            self.assertFalse(self.authorize(ADMIN_CAP, denied_token)["ok"])
            self.assertFalse(self.execute_admin(denied_token)["ok"])
        self.preparer.assert_not_called()
        self.assert_unchanged()

        # Sovereign with invalid confirmations is strictly rejected before calling adapter.
        _, sov_token, _ = self.issue(control.SOVEREIGN)
        self.assertTrue(self.call("check", {"token": sov_token, "capability": ADMIN_CAP})["ok"])
        self.assertEqual(self.authorize(ADMIN_CAP, sov_token), {
            "ok": True, "vault_epoch": self.authority.vault_epoch,
        })
        for bad_confirm in (
            "",
            "revoke work admin",
            "Revoke Work Admin",
            " REVOKE WORK ADMIN",
            "REVOKE WORK ADMIN ",
            "REVOKE  WORK ADMIN",
            "REVOKE WORK ADM\u0130N",
            "révoke work admin",
            b"REVOKE WORK ADMIN",
            None,
            True,
            123,
        ):
            with self.subTest(confirmation=bad_confirm):
                self.assertEqual(self.execute_admin(sov_token, confirmation=bad_confirm), {"ok": False})
        self.assertEqual(self.execute_admin(sov_token, vault_epoch=self.authority.vault_epoch + 1), {"ok": False})
        self.preparer.assert_not_called()
        self.assert_unchanged()

        # Exact confirmation succeeds and leaves Freeze state untouched.
        result = self.execute_admin(sov_token)
        self.assertTrue(result["ok"])
        self.preparer.assert_called_once_with(ROLE_ADMIN, ADMIN_TARGET)
        stored = json.loads(self.store.read_bytes())["sessions"]
        self.assertIn(PRIVATE_VALUES[0], stored)
        self.assertNotIn(PRIVATE_VALUES[1], stored)
        self.assertFalse(self.authority._frozen)
        self.assertFalse(self.authority._app_frozen)
        self.assertEqual(self.authority._bank_freeze_state, control.BANK_FREEZE_STATE_NORMAL)

    def test_expiry_vault_epoch_logout_disconnect_and_deadline_cancel_commit(self):
        # Worker: elevation expiry after staging.
        public_id = self.elevate()
        elevation = self.authority._work_session_elevations[self.session_id]
        self.after_stage.side_effect = lambda: setattr(elevation, "deadline", control.monotonic())
        self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assert_unchanged()

        # Worker: manual Vault lock increments vault_epoch and invalidates elevation.
        public_id, epoch = self.elevate(), self.authority.vault_epoch
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.assertGreater(self.authority.vault_epoch, epoch)
        self.assertFalse(self.authority._work_session_elevations)
        self.assert_unchanged()

        # Re-open Vault and test commit deadline expiry after staging (worker & admin).
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        clock = control.monotonic
        self.assertFalse(self.execute_worker(public_id, commit_deadline=clock() - 1.0)["ok"])
        with patch.object(control, "monotonic", side_effect=clock) as mocked:
            self.after_stage.side_effect = lambda: setattr(mocked, "side_effect", lambda: clock() + 1.1)
            self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.assert_unchanged()

        _, sov_token, _ = self.issue(control.SOVEREIGN)
        self.assertFalse(self.execute_admin(sov_token, commit_deadline=clock() - 1.0)["ok"])
        with patch.object(control, "monotonic", side_effect=clock) as mocked:
            self.after_stage.side_effect = lambda: setattr(mocked, "side_effect", lambda: clock() + 1.1)
            self.assertEqual(self.execute_admin(sov_token)["outcome"], "rejected")
        self.assert_unchanged()

        # Worker: logout ends elevation and cancels staged commit.
        self.revoke()
        public_id = self.elevate()
        self.after_stage.side_effect = lambda: self.call("logout", {
            "token": self.token, "capability": control.STATUS_READ,
        })
        self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.assertFalse(self.authority._work_session_elevations)
        self.assert_unchanged()

        # Admin: Vault lock after staging cancels commit.
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute_admin(sov_token)["outcome"], "rejected")
        self.assert_unchanged()

        # Admin: logout after staging cancels commit.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        _, sov_token, _ = self.issue(control.SOVEREIGN)
        self.after_stage.side_effect = lambda: self.call("logout", {
            "token": sov_token, "capability": control.STATUS_READ,
        })
        self.assertEqual(self.execute_admin(sov_token)["outcome"], "rejected")
        self.assert_unchanged()

        # Bridge disconnect cancels staged commit (worker & admin).
        self.session_id, self.token, self.pairing = self.issue()
        _, sov_token, _ = self.issue(control.SOVEREIGN)
        public_id = self.elevate()
        self.after_stage.side_effect = self.authority.mark_bridge_lost
        self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.assertFalse(self.authorize(WORKER_CAP)["ok"])
        self.assert_unchanged()

        self.authority.drop_bridge()
        self.assertFalse(self.execute_admin(sov_token)["ok"])
        self.assert_unchanged()

    def test_manual_revoke_and_reapproval_cannot_commit_stale_execution(self):
        public_id = self.elevate()

        def replace_approval():
            self.assertTrue(self.decide("revoke", public_id))
            self.assertNotEqual(self.elevate(), public_id)

        self.after_stage.side_effect = replace_approval
        self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.assert_unchanged()
        self.assertEqual(self.revoke(), {"ok": True})
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.STATUS_READ})["ok"])

    def test_required_audit_double_live_check_missing_adapter_and_missing_target(self):
        public_id = self.elevate()
        sov_id, sov_token, _ = self.issue(control.SOVEREIGN)
        record_audit = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(PRIVATE_VALUES[0])
            return record_audit(event, *args)

        with (patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs(control.__name__, level="ERROR") as logs):
            self.assertEqual(self.execute_worker(public_id)["reason"], "storage")
            self.assertEqual(self.execute_admin(sov_token)["reason"], "storage")
        self.assertNotIn(PRIVATE_VALUES[0], "\n".join(logs.output))
        self.preparer.assert_not_called()

        # Live-check #1: revoke right after CONTROL_EXECUTE_START before staging.
        def revoke_worker_after_start(event, *args):
            record_audit(event, *args)
            if event == "execute_start":
                self.revoke()

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_worker_after_start):
            self.assertEqual(self.execute_worker(public_id)["outcome"], "rejected")
        self.preparer.assert_not_called()

        def revoke_sov_after_start(event, *args):
            record_audit(event, *args)
            if event == "execute_start":
                self.authority.revoke(self.vault_token, sov_id)

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_sov_after_start):
            self.assertEqual(self.execute_admin(sov_token)["outcome"], "rejected")
        self.preparer.assert_not_called()

        # Missing targets.
        public_id = self.elevate()
        _, sov_token, _ = self.issue(control.SOVEREIGN)
        self.assertEqual(self.execute_worker(public_id, target_id="missing-worker")["reason"], "target")
        self.assertEqual(self.execute_admin(sov_token, target_id="missing-admin")["reason"], "target")
        self.assert_unchanged()

        # Missing adapter fails closed with storage error.
        self.authority = control.ControlAuthority()
        self.authority.bind_bridge()
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()
        _, sov_token, _ = self.issue(control.SOVEREIGN)
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute_worker(self.elevate())["reason"], "storage")
            self.assertEqual(self.execute_admin(sov_token)["reason"], "storage")
        self.assert_unchanged()

    def test_idempotency_conflicts_shared_limit_and_strict_schema(self):
        # Worker idempotency & cross-capability conflict.
        public_id, key = self.elevate(), uuid4().hex
        first = self.execute_worker(public_id, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute_worker(public_id, idempotency_key=key), first)
        conflict = {"ok": False, "reason": "conflict"}
        self.assertEqual(self.execute_worker(public_id, target_id="other-worker", idempotency_key=key), conflict)
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.WORK_SUSPEND, "vault_epoch": self.authority.vault_epoch,
            "target_id": WORKER_TARGET, "idempotency_key": key,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }), conflict)
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.BANK_BLOCK, "vault_epoch": self.authority.vault_epoch,
            "target_id": WORKER_TARGET, "idempotency_key": key,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }), conflict)
        self.preparer.assert_called_once_with(ROLE_WORKER, WORKER_TARGET)

        # In-flight pending execution rejects reuse.
        pending_key = uuid4().hex
        self.authority._executions[self.session_id][pending_key] = control.Execution(
            pending_key, WORKER_TARGET, WORKER_CAP, self.authority.vault_epoch, public_id, value=ROLE_WORKER,
        )
        self.assertEqual(self.execute_worker(public_id, idempotency_key=pending_key), conflict)

        # Sovereign admin idempotency & conflict against Freeze capability.
        self.reset_store()
        sov_id, sov_token, _ = self.issue(control.SOVEREIGN)
        admin_key = uuid4().hex
        admin_first = self.execute_admin(sov_token, idempotency_key=admin_key)
        self.assertTrue(admin_first["ok"])
        self.assertEqual(self.execute_admin(sov_token, idempotency_key=admin_key), admin_first)
        self.assertEqual(self.execute_admin(sov_token, target_id="other-admin", idempotency_key=admin_key), conflict)
        self.assertEqual(self.call("execute_freeze", {
            "token": sov_token, "capability": control.FREEZE_ENABLE, "vault_epoch": self.authority.vault_epoch,
            "idempotency_key": admin_key,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }), conflict)

        # Different Operator session may reuse the same idempotency key.
        self.reset_store()
        self.session_id, self.token, _ = self.issue()
        other_elevation = self.elevate()
        self.assertTrue(self.execute_worker(other_elevation, idempotency_key=key)["ok"])

        # Shared 128-key per-session limit.
        executions = self.authority._executions.setdefault(self.session_id, {})
        while len(executions) < control.MAX_SESSION_EXECUTIONS:
            filler = uuid4().hex
            executions[filler] = control.Execution(filler, WORKER_TARGET, control.WORK_SUSPEND,
                                                   self.authority.vault_epoch)
        self.assertEqual(self.execute_worker(other_elevation), {"ok": False, "reason": "limit"})

        # Strict schema validation.
        for bad in (
            {"target_id": "../bad"}, {"target_id": "x"},
            {"work_session_elevation_id": "invalid"},
            {"idempotency_key": "invalid"},
            {"vault_epoch": "0"},
            {"extra": True},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.execute_worker(other_elevation, **bad), {"ok": False})
        for bad in (
            {"target_id": "../bad"}, {"target_id": "x"},
            {"idempotency_key": "invalid"},
            {"vault_epoch": "0"},
            {"extra": True},
        ):
            with self.subTest(admin_bad=bad):
                self.assertEqual(self.execute_admin(sov_token, **bad), {"ok": False})
        self.assertFalse(self.request_step_up(extra=True)["ok"])
        self.assertFalse(self.revoke(extra=True)["ok"])

    def test_audit_allowlist_redaction_and_dev_vault_import_isolation(self):
        worker_key, public_id = uuid4().hex, self.elevate()
        worker_result = self.execute_worker(public_id, idempotency_key=worker_key)
        self.assertTrue(worker_result["ok"])
        self.revoke()

        _, sov_token, _ = self.issue(control.SOVEREIGN)
        admin_key = uuid4().hex
        admin_result = self.execute_admin(sov_token, idempotency_key=admin_key)
        self.assertTrue(admin_result["ok"])

        audit = self.audit.read_text(encoding="utf-8")
        for sensitive in (
            WORKER_TARGET, ADMIN_TARGET, CONFIRM, worker_key, admin_key,
            self.session_id, self.token, sov_token, self.vault_token, self.pairing,
            self.dek.hex(), ROLE_WORKER, ROLE_ADMIN, *PRIVATE_VALUES,
        ):
            self.assertNotIn(sensitive, audit)

        entries = [json.loads(line) for line in audit.splitlines()]
        work_entries = [
            entry for entry in entries
            if entry["action"].startswith("CONTROL_WORK_SESSION_ELEVATION_")
            or entry["action"].startswith("CONTROL_EXECUTE")
        ]
        self.assertEqual([entry["action"] for entry in work_entries], [
            "CONTROL_WORK_SESSION_ELEVATION_REQUEST",
            "CONTROL_WORK_SESSION_ELEVATION_APPROVE",
            "CONTROL_EXECUTE_START",
            "CONTROL_EXECUTE",
            "CONTROL_WORK_SESSION_ELEVATION_END",
            "CONTROL_EXECUTE_START",
            "CONTROL_EXECUTE",
        ])
        expected_meta = [
            ("requested", WORKER_CAP, public_id),
            ("approved", WORKER_CAP, public_id),
            ("started", WORKER_CAP, worker_result["execution_id"]),
            ("succeeded", WORKER_CAP, worker_result["execution_id"]),
            ("revoked", WORKER_CAP, public_id),
            ("started", ADMIN_CAP, admin_result["execution_id"]),
            ("succeeded", ADMIN_CAP, admin_result["execution_id"]),
        ]
        for entry, (outcome, cap, correlation) in zip(work_entries, expected_meta, strict=True):
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"], {
                "outcome": outcome,
                "capability": cap,
                "correlation_id": correlation,
            })

        # Invalid event/capability combinations are rejected.
        for invalid_cap in (control.STATUS_READ, ADMIN_CAP, WORKER_TARGET, PRIVATE_VALUES[0]):
            with self.assertRaises(ValueError):
                dev_vault.record_control_plane_audit("work_session_elevation_approve", "approved",
                                                     invalid_cap, uuid4())
        for invalid_cap in (WORKER_CAP, ADMIN_CAP):
            with self.assertRaises(ValueError):
                dev_vault.record_control_plane_audit("approve", "approved", invalid_cap, uuid4())

        # dev_vault.py AST import isolation remains intact.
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
        # Also enqueue a pending Sovereign request to verify work.admin.session.revoke renders automatically.
        sov_req = self.call("request", {"bundle": control.SOVEREIGN})
        self.assertTrue(sov_req["ok"])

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
                "Elevasi Pencabutan Sesi Pekerja /work",
                "Peringatan dampak sesi pekerja /work",
                WORKER_CAP,
                ADMIN_CAP,
                "WRKS-",
                "/bank",
                public_id,
                "data-remaining=",
            ):
                self.assertIn(expected, panel.text)

            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
            approve_url = web.PANEL_PATH + "work-session-approve"
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id}, headers=headers).status_code, 403)
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id, "csrf": csrf}).status_code, 403)
            self.assertEqual(
                vault.post(approve_url, data={"request_id": public_id, "csrf": csrf, "extra": "1"},
                           headers=headers).status_code,
                403,
            )
            self.assertFalse(self.authorize(WORKER_CAP)["ok"])

            form = {"request_id": public_id, "csrf": csrf}
            self.assertEqual(vault.post(approve_url, data=form, headers=headers).status_code, 303)
            self.assertTrue(self.authorize(WORKER_CAP)["ok"])

            active_panel = vault.get(web.PANEL_PATH)
            self.assertIn("Cabut Elevasi Sesi Pekerja /work", active_panel.text)
            self.assertEqual(vault.post(web.PANEL_PATH + "work-session-revoke", data=form,
                                        headers=headers).status_code, 303)
            self.assertFalse(self.authorize(WORKER_CAP)["ok"])

            # Verify reject flow on a new pending request.
            self.assertTrue(self.request_step_up()["ok"])
            rejected_id = self.status()["public_id"]
            self.assertEqual(vault.post(web.PANEL_PATH + "work-session-reject",
                                        data={"request_id": rejected_id, "csrf": csrf},
                                        headers=headers).status_code, 303)
            self.assertEqual(self.status(), {"state": "inactive"})

    def test_websocket_ipc_clamps_deadlines_and_releases_locks_before_reply(self):
        self.authority = control.ControlAuthority(prepare_work_session_revoke=self.preparer)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        signed_deadlines = {}
        sign_frame = ipc.sign_frame

        real_lock = get_process_file_lock

        @contextmanager
        def trace_lock(path):
            with real_lock(path):
                events.append(("acquire", Path(path).name))
                try:
                    yield
                finally:
                    events.append(("release", Path(path).name))

        def trace_frame(creds, kind, op, seq, nonce, body):
            if kind == "request" and op in (
                "request_work_session_elevation",
                "execute_work_session_revoke",
                "execute_work_admin_session_revoke",
            ):
                signed_deadlines[op] = body["commit_deadline"] - ipc.monotonic()
            if kind == "reply" and op in ("execute_work_session_revoke", "execute_work_admin_session_revoke"):
                events.append(("reply", op))
            return sign_frame(creds, kind, op, seq, nonce, body)

        with (patch.object(sys.modules[__name__], "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame),
              self.websocket_bridge(credentials) as bridge):
            # Worker step-up via BridgeClient helpers.
            self.assertFalse(bridge.allows(self.token, WORKER_CAP))
            self.assertEqual(bridge.request_work_session_elevation(
                token=self.token, commit_deadline=ipc.monotonic() + 30.0,
            ), {"ok": True})
            public_id = bridge.check_work_session_elevation(token=self.token)["work_session_elevation"]["public_id"]
            self.assertTrue(self.decide("approve", public_id))
            self.assertTrue(bridge.allows(self.token, WORKER_CAP))

            self.after_stage.side_effect = lambda: events.append(("stage", "worker"))
            worker_res = bridge.execute_work_session_revoke(
                token=self.token,
                vault_epoch=self.authority.vault_epoch,
                work_session_elevation_id=public_id,
                target_id=WORKER_TARGET,
                idempotency_key=uuid4().hex,
                commit_deadline=ipc.monotonic() + 30.0,
            )
            self.assertTrue(worker_res["ok"])
            self.assertEqual(bridge.revoke_work_session_elevation(token=self.token), {"ok": True})
            self.assertFalse(bridge.allows(self.token, WORKER_CAP))

            # Sovereign work_admin revoke (33-char operation name) via BridgeClient helper.
            _, sov_token, _ = self.issue(control.SOVEREIGN)
            self.assertTrue(bridge.allows(sov_token, ADMIN_CAP))
            self.after_stage.side_effect = lambda: events.append(("stage", "work_admin"))
            admin_res = bridge.execute_work_admin_session_revoke(
                token=sov_token,
                vault_epoch=self.authority.vault_epoch,
                target_id=ADMIN_TARGET,
                confirmation=CONFIRM,
                idempotency_key=uuid4().hex,
                commit_deadline=ipc.monotonic() + 30.0,
            )
            self.assertTrue(admin_res["ok"])

        self.assertEqual(events, [
            ("acquire", ".work.lock"),
            ("stage", "worker"),
            ("release", ".work.lock"),
            ("reply", "execute_work_session_revoke"),
            ("acquire", ".work.lock"),
            ("stage", "work_admin"),
            ("release", ".work.lock"),
            ("reply", "execute_work_admin_session_revoke"),
        ])
        self.assertEqual(set(signed_deadlines), {
            "request_work_session_elevation",
            "execute_work_session_revoke",
            "execute_work_admin_session_revoke",
        })
        for remaining in signed_deadlines.values():
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 0.9 + 1e-6)


WORK_SECRETS = (
    "secret-pw-salt-alpha",
    "secret-pw-hash-bravo",
    "SECRET ADMIN DISPLAY NAME",
    "WRKS-alice-active",
    "WRKS-alice-old-card",
    "WRKS-alice-legacy-ok",
    "WRKS-alice-legacy-exp",
    "WRKS-alice-tz-ok",
    "WRKS-alice-expired",
    "WRKS-bob-active",
    "WRKS-orphan-active",
    "WRKS-orphan-expired",
    "WADM-alice-same-name",
    "WADM-admin-a-active",
    "WADM-admin-a-legacy-ok",
    "WADM-admin-a-expired",
    "8800-1111-2222",
    "ALICE SECRET HOLDER",
    "last4-9988",
    "card-fp-secret-current",
    "card-fp-secret-old",
    "Alasan suspend rahasia",
    "Pesan inbox rahasia",
    "msg-read-secret-id",
    "challenge-code-secret",
    "audit-log-secret-entry",
)


class WorkSessionAdapterTests(unittest.TestCase):
    """Real `/work` session inspection and `prepare_work_session_revoke` adapter on isolated stores."""

    issue = WorkSessionRevocationAuthorityTests.issue
    request_step_up = WorkSessionRevocationAuthorityTests.request_step_up
    status = WorkSessionRevocationAuthorityTests.status
    revoke = WorkSessionRevocationAuthorityTests.revoke
    authorize = WorkSessionRevocationAuthorityTests.authorize
    decide = WorkSessionRevocationAuthorityTests.decide
    elevate = WorkSessionRevocationAuthorityTests.elevate
    execute_worker = WorkSessionRevocationAuthorityTests.execute_worker
    execute_admin = WorkSessionRevocationAuthorityTests.execute_admin

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-adapter-")))
        self.profiles = self.root / "work_profiles.json"
        self.users = self.root / "work_users.json"
        self.sessions = self.root / "work_sessions.json"
        self.bank_sessions = self.root / "bank_sessions.json"
        self.bank_ledger = self.root / "bank_ledger.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        stack.enter_context(patch.multiple(
            work_service, DATA_FOLDER=str(self.root),
            WORK_PROFILES_PATH=str(self.profiles),
            WORK_USERS_PATH=str(self.users),
            WORK_SESSIONS_PATH=str(self.sessions),
        ))
        stack.enter_context(patch.multiple(
            bank_service, DATA_FOLDER=str(self.root),
            BANK_SESSIONS_PATH=str(self.bank_sessions),
            BANK_LEDGER_PATH=str(self.bank_ledger),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))
        self.write_fixtures()

        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority = control.ControlAuthority(
            prepare_work_session_revoke=actions.prepare_work_session_revoke,
        )
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def write_fixtures(self):
        now = datetime.now()
        now_utc = datetime.now(timezone.utc)
        iso = lambda dt: dt.isoformat(timespec="seconds")

        def worker_meta(owner, *, expires=None, created=None, fp="card-fp-secret-current",
                        account="8800-1111-2222", role="worker"):
            rec = {
                "role": role,
                "bank_username": owner,
                "account_number": account,
                "card_last4": "last4-9988",
                "card_fingerprint": fp,
                "created_at": iso(created or now),
                "last_seen": iso(now),
            }
            if expires is not None:
                rec["expires_at"] = iso(expires)
            return rec

        def admin_meta(owner, *, expires=None, created=None, role="work_admin"):
            rec = {
                "role": role,
                "username": owner,
                "created_at": iso(created or now),
                "last_seen": iso(now),
            }
            if expires is not None:
                rec["expires_at"] = iso(expires)
            return rec

        write_json_atomic(str(self.profiles), {
            "version": 2,
            "inbox_messages": [{"id": "g1", "title": "Pesan inbox rahasia"}],
            "audit_log": [{"title": "audit-log-secret-entry"}],
            "profiles": {
                "alice": {
                    "bank_username": "alice",
                    "account_number": "8800-1111-2222",
                    "holder_name": "ALICE SECRET HOLDER",
                    "suspended": False,
                    "suspend_reason": "",
                    "inbox_messages": [{"id": "p1", "title": "Pesan inbox rahasia"}],
                    "inbox_read_ids": ["msg-read-secret-id"],
                    "active_challenges": {"batch": {"code": "challenge-code-secret"}},
                },
                "bob": {
                    "bank_username": "bob",
                    "suspended": True,
                    "suspend_reason": "Alasan suspend rahasia",
                },
                "carol": {"bank_username": "carol", "suspended": False},
                "dana": {"bank_username": "dana", "suspended": "yes"},
                "../bad": {"bank_username": "../bad", "suspended": False},
            },
        })
        write_json_atomic(str(self.users), {
            "version": 1,
            "users": {
                "admin_a": {
                    "username": "admin_a",
                    "display_name": "SECRET ADMIN DISPLAY NAME",
                    "role": "work_admin",
                    "password_salt": "secret-pw-salt-alpha",
                    "password_hash": "secret-pw-hash-bravo",
                },
                "admin_b": {
                    "username": "admin_b",
                    "display_name": "Admin B",
                    "role": "work_admin",
                    "password_salt": "salt-b",
                    "password_hash": "hash-b",
                },
                "not_admin": {"username": "not_admin", "role": "viewer"},
                "BAD!": {"username": "BAD!", "role": "work_admin"},
            },
        })
        write_json_atomic(str(self.sessions), {
            "economy_version": 2,
            "sessions": {
                "WRKS-alice-active": worker_meta("alice", expires=now + timedelta(days=1)),
                "WRKS-alice-old-card": worker_meta(
                    "alice", expires=now + timedelta(days=2),
                    fp="card-fp-secret-old", account="8800-0000-0000",
                ),
                "WRKS-alice-legacy-ok": worker_meta("alice", created=now - timedelta(days=2)),
                "WRKS-alice-legacy-exp": worker_meta("alice", created=now - timedelta(days=31)),
                "WRKS-alice-tz-ok": worker_meta("alice", expires=now_utc + timedelta(hours=2)),
                "WRKS-alice-expired": worker_meta("alice", expires=now - timedelta(days=1)),
                "WRKS-bob-active": worker_meta("bob", expires=now + timedelta(days=1)),
                "WRKS-orphan-active": worker_meta("orphan_worker", expires=now + timedelta(days=1)),
                "WRKS-orphan-expired": worker_meta("orphan_expired", expires=now - timedelta(days=1)),
                "WRKS-bad-role": worker_meta("alice", expires=now + timedelta(days=1), role="work_admin"),
                "OTHER-alice": worker_meta("alice", expires=now + timedelta(days=1)),
                "WADM-alice-same-name": admin_meta("alice", expires=now + timedelta(days=1)),
                "WADM-admin-a-active": admin_meta("admin_a", expires=now + timedelta(days=1)),
                "WADM-admin-a-legacy-ok": admin_meta("admin_a", created=now - timedelta(days=5)),
                "WADM-admin-a-expired": admin_meta("admin_a", expires=now - timedelta(days=1)),
                "WADM-admin-a-bad-role": admin_meta("admin_a", expires=now + timedelta(days=1), role="worker"),
                "OTHER-admin-a": admin_meta("admin_a", expires=now + timedelta(days=1)),
            },
        })
        write_json_atomic(str(self.bank_sessions), {
            "sessions": {"BTK-alice-1": {"username": "alice", "expires_at": iso(now + timedelta(days=1))}},
        })
        write_json_atomic(str(self.bank_ledger), {
            "accounts": {"alice": {"balance_rp": 500_000}},
        })
        self.before = self.snapshot()

    def snapshot(self):
        return {
            path.name: path.read_bytes()
            for path in (self.profiles, self.users, self.sessions, self.bank_sessions, self.bank_ledger)
        }

    def run_adapter(self, role, target, *, commit=True):
        summary = {}
        with actions.prepare_work_session_revoke(role, target, summary=summary) as (found, write):
            if commit and write is not None:
                write()
        return found, write is not None, summary

    def test_inspection_is_read_only_redacted_handles_orphans_and_returns_none_on_damage(self):
        mtimes = {p.name: p.stat().st_mtime_ns for p in self.root.iterdir()}
        listing = sorted(p.name for p in self.root.iterdir())
        with ExitStack() as guard:
            for module, name in (
                (work_service, "_load_users_unlocked"),
                (work_service, "_load_sessions_unlocked"),
                (work_service, "_read_sessions_unlocked"),
                (work_service, "_load_profiles_unlocked"),
                (work_service, "recover_shop_journal"),
                (bank_service, "_load_users_unlocked"),
                (bank_service, "_load_sessions_unlocked"),
                (bank_service, "_load_ledger_unlocked"),
                (bank_service, "recover_shop_journal"),
            ):
                guard.enter_context(patch.object(module, name, side_effect=AssertionError(name)))
            workers = cp_status.collect_work_worker_session_targets()
            admins = cp_status.collect_work_admin_session_targets()

        self.assertEqual(workers, [
            {"username": "alice", "suspended": False, "in_profiles": True, "active_sessions": 4},
            {"username": "bob", "suspended": True, "in_profiles": True, "active_sessions": 1},
            {"username": "carol", "suspended": False, "in_profiles": True, "active_sessions": 0},
            {"username": "dana", "suspended": None, "in_profiles": True, "active_sessions": 0},
            {"username": "orphan_worker", "suspended": None, "in_profiles": False, "active_sessions": 1},
        ])
        self.assertEqual(admins, [
            {"username": "admin_a", "role": "work_admin", "active_sessions": 2},
            {"username": "admin_b", "role": "work_admin", "active_sessions": 0},
        ])
        for row in workers:
            self.assertEqual(set(row), {"username", "suspended", "in_profiles", "active_sessions"})
        for row in admins:
            self.assertEqual(set(row), {"username", "role", "active_sessions"})
        exposed = json.dumps({"workers": workers, "admins": admins})
        for sensitive in WORK_SECRETS:
            self.assertNotIn(sensitive, exposed)
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual({p.name: p.stat().st_mtime_ns for p in self.root.iterdir()}, mtimes)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), listing)

        # Damaged or missing files return None without creating or repairing anything.
        self.sessions.write_text("{corrupt", encoding="utf-8")
        self.assertIsNone(cp_status.collect_work_worker_session_targets())
        self.assertIsNone(cp_status.collect_work_admin_session_targets())
        self.assertEqual(self.sessions.read_text(encoding="utf-8"), "{corrupt")

        self.write_fixtures()
        self.profiles.write_text("[]", encoding="utf-8")
        self.assertIsNone(cp_status.collect_work_worker_session_targets())
        self.assertEqual(self.profiles.read_text(encoding="utf-8"), "[]")
        self.assertIsNotNone(cp_status.collect_work_admin_session_targets())

        self.users.unlink()
        self.assertIsNone(cp_status.collect_work_admin_session_targets())
        self.assertFalse(self.users.exists())

        self.write_fixtures()
        self.sessions.unlink()
        self.assertIsNone(cp_status.collect_work_worker_session_targets())
        self.assertIsNone(cp_status.collect_work_admin_session_targets())
        self.assertFalse(self.sessions.exists())

    def test_worker_revokes_all_wrks_including_old_cards_and_orphans_without_touching_bank_or_wadm(self):
        before_sessions = json.loads(self.before["work_sessions.json"])["sessions"]
        found, staged, summary = self.run_adapter(ROLE_WORKER, "alice")
        self.assertEqual((found, staged), (True, True))
        self.assertEqual(summary, {"sessions_revoked": 6, "committed": True})

        saved = json.loads(self.sessions.read_text(encoding="utf-8"))
        self.assertEqual(saved["economy_version"], 2)
        removed_alice = {
            "WRKS-alice-active", "WRKS-alice-old-card", "WRKS-alice-legacy-ok",
            "WRKS-alice-legacy-exp", "WRKS-alice-tz-ok", "WRKS-alice-expired",
        }
        self.assertEqual(set(saved["sessions"]), set(before_sessions) - removed_alice)
        self.assertIn("WADM-alice-same-name", saved["sessions"])
        self.assertIn("WRKS-bad-role", saved["sessions"])
        self.assertIn("OTHER-alice", saved["sessions"])
        self.assertEqual(self.bank_sessions.read_bytes(), self.before["bank_sessions.json"])
        self.assertEqual(self.bank_ledger.read_bytes(), self.before["bank_ledger.json"])
        self.assertEqual(self.profiles.read_bytes(), self.before["work_profiles.json"])
        self.assertEqual(self.users.read_bytes(), self.before["work_users.json"])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        # Zero sessions remaining: no rewrite and no temp files.
        after_bytes = self.sessions.read_bytes()
        after_mtime = self.sessions.stat().st_mtime_ns
        found, staged, summary = self.run_adapter(ROLE_WORKER, "alice")
        self.assertEqual((found, staged), (True, False))
        self.assertEqual(summary, {"sessions_revoked": 0, "committed": False})
        self.assertEqual(self.sessions.read_bytes(), after_bytes)
        self.assertEqual(self.sessions.stat().st_mtime_ns, after_mtime)

        # Orphan worker with WRKS- session can be revoked; afterwards it is rejected as unknown target.
        found, staged, summary = self.run_adapter(ROLE_WORKER, "orphan_worker")
        self.assertEqual((found, staged, summary), (True, True, {"sessions_revoked": 1, "committed": True}))
        self.assertNotIn("WRKS-orphan-active", json.loads(self.sessions.read_text(encoding="utf-8"))["sessions"])
        self.assertEqual(self.run_adapter(ROLE_WORKER, "orphan_worker")[:2], (False, False))

    def test_work_admin_revokes_all_wadm_without_touching_work_users_or_wrks(self):
        before_sessions = json.loads(self.before["work_sessions.json"])["sessions"]
        _, sov_token, _ = self.issue(control.SOVEREIGN)
        result = self.execute_admin(sov_token, target_id="admin_a")
        self.assertTrue(result["ok"])

        saved = json.loads(self.sessions.read_text(encoding="utf-8"))
        self.assertEqual(saved["economy_version"], 2)
        removed_admin = {"WADM-admin-a-active", "WADM-admin-a-legacy-ok", "WADM-admin-a-expired"}
        self.assertEqual(set(saved["sessions"]), set(before_sessions) - removed_admin)
        self.assertIn("WADM-admin-a-bad-role", saved["sessions"])
        self.assertIn("OTHER-admin-a", saved["sessions"])
        self.assertIn("WADM-alice-same-name", saved["sessions"])
        self.assertIn("WRKS-alice-active", saved["sessions"])
        self.assertEqual(self.users.read_bytes(), self.before["work_users.json"])
        self.assertEqual(self.profiles.read_bytes(), self.before["work_profiles.json"])
        self.assertEqual(self.bank_sessions.read_bytes(), self.before["bank_sessions.json"])
        self.assertEqual(self.bank_ledger.read_bytes(), self.before["bank_ledger.json"])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        # Zero remaining WADM- sessions: write=None without rewriting file.
        after_bytes = self.sessions.read_bytes()
        after_mtime = self.sessions.stat().st_mtime_ns
        found, staged, summary = self.run_adapter(ROLE_ADMIN, "admin_a")
        self.assertEqual((found, staged, summary), (True, False, {"sessions_revoked": 0, "committed": False}))
        self.assertEqual(self.sessions.read_bytes(), after_bytes)
        self.assertEqual(self.sessions.stat().st_mtime_ns, after_mtime)

    def test_invalid_targets_bad_roles_and_corrupt_stores_rejected_safely(self):
        for bad_role in ("admin", "bank_admin", "customer", "", None, 123, ["worker"]):
            with self.subTest(bad_role=bad_role), self.assertRaises(ValueError):
                self.run_adapter(bad_role, "alice")

        for target in ("unknown_worker", "../bad", "x", "ALICE", None):
            with self.subTest(worker_target=target):
                self.assertEqual(self.run_adapter(ROLE_WORKER, target)[:2], (False, False))
        for target in ("alice", "not_admin", "unknown_admin", "../bad", "ADMIN_A", None):
            with self.subTest(admin_target=target):
                self.assertEqual(self.run_adapter(ROLE_ADMIN, target)[:2], (False, False))
        self.assertEqual(self.snapshot(), self.before)

        # Missing work_users.json rejects work_admin safely without creating the file.
        self.users.unlink()
        self.assertEqual(self.run_adapter(ROLE_ADMIN, "admin_a")[:2], (False, False))
        self.assertFalse(self.users.exists())
        self.assertEqual(self.sessions.read_bytes(), self.before["work_sessions.json"])

        # Corrupt stores fail safely with failed/storage via ControlAuthority and no auto-repair.
        public_id = self.elevate()
        _, sov_token, _ = self.issue(control.SOVEREIGN)

        self.write_fixtures()
        self.sessions.write_text("{corrupt", encoding="utf-8")
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute_worker(public_id, target_id="alice")["reason"], "storage")
            self.assertEqual(self.execute_admin(sov_token, target_id="admin_a")["reason"], "storage")
        self.assertEqual(self.sessions.read_text(encoding="utf-8"), "{corrupt")
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        self.write_fixtures()
        self.profiles.write_text("[]", encoding="utf-8")
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute_worker(public_id, target_id="alice")["reason"], "storage")
        self.assertEqual(self.profiles.read_text(encoding="utf-8"), "[]")

        self.write_fixtures()
        self.users.write_text("[]", encoding="utf-8")
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute_admin(sov_token, target_id="admin_a")["reason"], "storage")
        self.assertEqual(self.users.read_text(encoding="utf-8"), "[]")

    def test_cancellation_before_commit_discards_temp_file_without_modifying_store(self):
        for role, target in ((ROLE_WORKER, "alice"), (ROLE_ADMIN, "admin_a")):
            found, staged, summary = self.run_adapter(role, target, commit=False)
            self.assertEqual((found, staged, summary["committed"]), (True, True, False))
            self.assertEqual(self.snapshot(), self.before)
            self.assertEqual(list(self.root.glob("*.tmp")), [])

        real_write_json = actions.write_json_atomic
        cases = (
            (ROLE_WORKER, lambda: self.authority.lock_vault(self.vault_token)),
            (ROLE_WORKER, lambda: self.decide("revoke", self.status()["public_id"])),
            (ROLE_WORKER, lambda: self.authority.mark_bridge_lost()),
            (ROLE_ADMIN, lambda: self.authority.lock_vault(self.vault_token)),
            (ROLE_ADMIN, lambda: self.authority.mark_bridge_lost()),
        )
        for role, interrupt in cases:
            with self.subTest(role=role):
                self.write_fixtures()
                if not self.authority._live.is_set():
                    self.authority._live.set()
                with dev_vault._vault_lock:
                    self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
                self.session_id, self.token, _ = self.issue()
                staged_seen = []

                def stage_then_interrupt(path, payload):
                    real_write_json(path, payload)
                    staged_seen.append(Path(path).name)
                    interrupt()

                with patch.object(actions, "write_json_atomic", side_effect=stage_then_interrupt):
                    if role == ROLE_WORKER:
                        elevation_id = self.elevate()
                        res = self.execute_worker(elevation_id, target_id="alice")
                    else:
                        _, sov_token, _ = self.issue(control.SOVEREIGN)
                        res = self.execute_admin(sov_token, target_id="admin_a")
                self.assertEqual(res["outcome"], "rejected")
                self.assertEqual(len(staged_seen), 1)
                self.assertTrue(staged_seen[0].endswith(".tmp"))
                self.assertEqual(self.snapshot(), self.before)
                self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_websocket_ipc_acquires_only_work_lock_releases_before_reply_and_vault_wiring(self):
        class PairedAuthority(actions.WorkSessionRevokeRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_work_session_revoke=actions.prepare_work_session_revoke)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        sign_frame = ipc.sign_frame
        real_lock = get_process_file_lock

        @contextmanager
        def trace_lock(path):
            with real_lock(path):
                events.append(("acquire", Path(path).name))
                try:
                    yield
                finally:
                    events.append(("release", Path(path).name))

        def trace_frame(creds, kind, op, seq, nonce, body):
            if kind == "reply" and op in ("execute_work_session_revoke", "execute_work_admin_session_revoke"):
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
                    _, sov_token, _ = self.issue(control.SOVEREIGN)
                    with (patch.object(actions, "get_process_file_lock", side_effect=trace_lock),
                          patch.object(ipc, "sign_frame", side_effect=trace_frame)):
                        w_res = bridge.execute_work_session_revoke(
                            token=self.token,
                            vault_epoch=self.authority.vault_epoch,
                            work_session_elevation_id=elevation_id,
                            target_id="alice",
                            idempotency_key=uuid4().hex,
                            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                        )
                        a_res = bridge.execute_work_admin_session_revoke(
                            token=sov_token,
                            vault_epoch=self.authority.vault_epoch,
                            target_id="admin_a",
                            confirmation=CONFIRM,
                            idempotency_key=uuid4().hex,
                            commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS,
                        )
                    self.assertTrue(w_res["ok"])
                    self.assertTrue(a_res["ok"])
                    self.assertEqual(events, [
                        ("acquire", ".work.lock"),
                        ("release", ".work.lock"),
                        ("reply", "execute_work_session_revoke"),
                        ("acquire", ".work.lock"),
                        ("release", ".work.lock"),
                        ("reply", "execute_work_admin_session_revoke"),
                    ])
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

        # Lock is released cleanly if staging fails on corrupt work_sessions.json.
        fail_events = []

        @contextmanager
        def trace_fail_lock(path):
            with real_lock(path):
                fail_events.append(("acquire", Path(path).name))
                try:
                    yield
                finally:
                    fail_events.append(("release", Path(path).name))

        self.sessions.write_text("{corrupt", encoding="utf-8")
        with patch.object(actions, "get_process_file_lock", side_effect=trace_fail_lock), self.assertRaises(ValueError):
            self.run_adapter(ROLE_WORKER, "alice")
        self.assertEqual(fail_events, [("acquire", ".work.lock"), ("release", ".work.lock")])

        # Verify vault.create_paired_vault_app wires both mixin and preparer without importing vault.
        vault_source = (Path(__file__).resolve().parents[1] / "vault.py").read_text(encoding="utf-8")
        tree = ast.parse(vault_source)
        self.assertIn("prepare_work_session_revoke=prepare_work_session_revoke", vault_source)
        class_defs = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
                      and node.name == "PairedVaultAuthority"]
        self.assertEqual(len(class_defs), 1)
        bases = {base.id for base in class_defs[0].bases if isinstance(base, ast.Name)}
        self.assertTrue({
            "AppOverrideRequests",
            "BankPaymentReconcileRequests",
            "BankBalanceAdjustRequests",
            "WorkSessionRevokeRequests",
            "ControlAuthority",
        } <= bases)


class WorkSessionWebTests(unittest.TestCase):
    """End-to-end Tahap 1C /work gateway endpoints and dashboard UI tests."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-web-")))
        self.profiles = self.root / "work_profiles.json"
        self.users = self.root / "work_users.json"
        self.sessions = self.root / "work_sessions.json"
        self.bank_users = self.root / "bank_users.json"
        self.bank_sessions = self.root / "bank_sessions.json"
        self.bank_ledger = self.root / "bank_ledger.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        stack.enter_context(patch.multiple(
            work_service, DATA_FOLDER=str(self.root),
            WORK_PROFILES_PATH=str(self.profiles),
            WORK_USERS_PATH=str(self.users),
            WORK_SESSIONS_PATH=str(self.sessions),
        ))
        stack.enter_context(patch.multiple(
            bank_service, DATA_FOLDER=str(self.root),
            BANK_USERS_PATH=str(self.bank_users),
            BANK_SESSIONS_PATH=str(self.bank_sessions),
            BANK_LEDGER_PATH=str(self.bank_ledger),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))
        self.write_fixtures()

        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)

        class PairedAuthority(actions.WorkSessionRevokeRequests, control.ControlAuthority):
            pass

        self.authority = PairedAuthority(prepare_work_session_revoke=actions.prepare_work_session_revoke)
        self.assertTrue(self.authority.bind_bridge())
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = ipc.BridgeClient(credentials, None, None, 2)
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

    def write_fixtures(self):
        now = datetime.now()
        iso = lambda dt: dt.isoformat(timespec="seconds")

        def worker_meta(owner, *, expires=None, fp="card-fp-secret-current"):
            return {
                "role": "worker",
                "bank_username": owner,
                "account_number": "8800-1111-2222",
                "card_last4": "last4-9988",
                "card_fingerprint": fp,
                "created_at": iso(now),
                "last_seen": iso(now),
                "expires_at": iso(expires or (now + timedelta(days=1))),
            }

        def admin_meta(owner, *, expires=None):
            return {
                "role": "work_admin",
                "username": owner,
                "created_at": iso(now),
                "last_seen": iso(now),
                "expires_at": iso(expires or (now + timedelta(days=1))),
            }

        write_json_atomic(str(self.profiles), {
            "version": 2,
            "profiles": {
                "alice": {"bank_username": "alice", "holder_name": "ALICE SECRET HOLDER", "suspended": False},
                "bob": {"bank_username": "bob", "suspended": True, "suspend_reason": "Alasan suspend rahasia"},
            },
        })
        write_json_atomic(str(self.users), {
            "version": 1,
            "users": {
                "admin_a": {
                    "username": "admin_a",
                    "display_name": "SECRET ADMIN DISPLAY NAME",
                    "role": "work_admin",
                    "password_salt": "secret-pw-salt-alpha",
                    "password_hash": "secret-pw-hash-bravo",
                },
                "admin_b": {
                    "username": "admin_b",
                    "display_name": "Admin B",
                    "role": "work_admin",
                    "password_salt": "salt-b",
                    "password_hash": "hash-b",
                },
            },
        })
        write_json_atomic(str(self.sessions), {
            "economy_version": 2,
            "sessions": {
                "WRKS-alice-active": worker_meta("alice"),
                "WRKS-alice-old-card": worker_meta("alice", fp="card-fp-secret-old"),
                "WRKS-bob-active": worker_meta("bob"),
                "WRKS-orphan-active": worker_meta("orphan_worker"),
                "WADM-alice-same-name": admin_meta("alice"),
                "WADM-admin-a-active": admin_meta("admin_a"),
                "WADM-admin-a-second": admin_meta("admin_a"),
            },
        })
        write_json_atomic(str(self.bank_users), {"version": 1, "users": {
            "alice": {"username": "alice", "role": "customer", "blocked": False},
        }})
        write_json_atomic(str(self.bank_sessions), {
            "sessions": {"BTK-alice-1": {"username": "alice", "expires_at": iso(now + timedelta(days=1))}},
        })
        write_json_atomic(str(self.bank_ledger), {"accounts": {"alice": {"balance_rp": 500_000}}})
        self.before = self.snapshot()

    def snapshot(self):
        return {
            path.name: path.read_bytes()
            for path in (self.profiles, self.users, self.sessions, self.bank_sessions, self.bank_ledger)
        }

    def assert_unchanged(self):
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def stored(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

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
        csrf = web._nonce(self.gateway.key, self.token, "request-work-session-access")
        return self.browser.post(
            web.WORK_SESSION_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        )

    def approve_elevation(self):
        panel = self.vault.get(web.PANEL_PATH)
        card = panel.text.split('data-elevation="work-session"', 1)[1]
        approve_form = re.search(
            rf'<form method="post" action="{re.escape(web.PANEL_PATH + "work-session-approve")}">(.*?)</form>',
            card, re.S,
        )
        self.assertIsNotNone(approve_form)
        public_id = re.search(r'name="request_id" value="([a-f0-9]{32})"', approve_form[1])[1]
        csrf = self.hidden(panel, "csrf")
        self.assertEqual(self.vault.post(
            web.PANEL_PATH + "work-session-approve",
            data={"csrf": csrf, "request_id": public_id},
            headers={"Origin": VAULT_ORIGIN},
        ).status_code, 303)
        return public_id

    def worker_form(self, target_id="alice", **overrides):
        form = {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": WORKER_CAP,
            "target_id": target_id,
            "idempotency_key": uuid4().hex,
            "confirmation": "confirmed",
        }
        form.update(overrides)
        return {k: v for k, v in form.items() if v is not None}

    def admin_form(self, target_id="admin_a", **overrides):
        form = {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": ADMIN_CAP,
            "target_id": target_id,
            "idempotency_key": uuid4().hex,
            "confirmation": CONFIRM,
        }
        form.update(overrides)
        return {k: v for k, v in form.items() if v is not None}

    def post_action(self, form, **headers):
        return self.browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def test_cross_role_and_unelevated_operator_get_403_and_skip_read(self):
        with (patch.object(web, "collect_work_worker_session_targets",
                           side_effect=AssertionError("must not read worker targets without elevation")),
              patch.object(web, "collect_work_admin_session_targets",
                           side_effect=AssertionError("must not read admin targets for non-Sovereign"))):
            # Observer: denied both capabilities and sees neither panel.
            self.issue(control.OBSERVER)
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('id="work-sessions"', page.text)
            self.assertNotIn('id="work-admin-sessions"', page.text)
            self.assertNotIn('id="work-session-details"', page.text)
            self.assertNotIn('id="work-admin-session-details"', page.text)
            self.assertEqual(self.request_elevation().status_code, 403)
            for form in (self.worker_form(), self.admin_form()):
                res = self.post_action(form)
                self.assertEqual(res.status_code, 403)
                self.assertEqual(res.json(), {"detail": "Akses ditolak."})
                self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)

            # Unelevated Operator: sees Aksi Reversibel & request button, denied both actions.
            self.browser.cookies.clear()
            self.issue(control.OPERATOR)
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertIn("Aksi Reversibel", page.text)
            self.assertIn("Minta Akses Cabut Sesi Pekerja", page.text)
            self.assertNotIn("data-work-session-table", page.text)
            self.assertNotIn('id="work-admin-sessions"', page.text)
            for form in (self.worker_form(), self.admin_form()):
                res = self.post_action(form)
                self.assertEqual(res.status_code, 403)
                self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)

        # Operator WITH active work.session.revoke elevation is still denied work.admin.session.revoke.
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        res = self.post_action(self.admin_form())
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json(), {"detail": "Akses ditolak."})
        self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)

        # Sovereign: denied request-work-session-access and work.session.revoke, never reads worker targets.
        self.browser.cookies.clear()
        self.issue(control.SOVEREIGN)
        with patch.object(web, "collect_work_worker_session_targets",
                          side_effect=AssertionError("must not read worker targets for Sovereign")):
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('id="work-sessions"', page.text)
            self.assertIn('id="work-admin-sessions"', page.text)
            self.assertEqual(self.request_elevation().status_code, 403)
            res = self.post_action(self.worker_form())
            self.assertEqual(res.status_code, 403)
            self.assertEqual(res.json(), {"detail": "Akses ditolak."})
            self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
        self.assert_unchanged()

    def test_request_validation_host_origin_csrf_confirmation_target_and_extra_fields(self):
        self.issue(control.OPERATOR)
        # Access request validation (Host, Origin, CSRF, extra field).
        valid_req_csrf = web._nonce(self.gateway.key, self.token, "request-work-session-access")
        self.assertEqual(self.browser.post(
            web.WORK_SESSION_ACCESS_PATH, data={"csrf": "0" * 64}, headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.WORK_SESSION_ACCESS_PATH, data={"csrf": valid_req_csrf},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.WORK_SESSION_ACCESS_PATH, data={"csrf": valid_req_csrf},
            headers={"Origin": "http://evil.example:7860"},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.WORK_SESSION_ACCESS_PATH, data={"csrf": valid_req_csrf},
            headers={"Host": "evil.localhost:7860", "Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.WORK_SESSION_ACCESS_PATH, data={"csrf": valid_req_csrf, "extra": "1"},
            headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 403)

        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        self.assertEqual(self.post_action(self.worker_form(csrf="0" * 64)).status_code, 403)
        self.assertEqual(self.browser.post(web.ACTIONS_PATH, data=self.worker_form()).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.worker_form(), headers={"Origin": "http://evil.example:7860"},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.worker_form(),
            headers={"Host": "evil.localhost:7860", "Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        for bad in (
            {"confirmation": "yes"},
            {"confirmation": None},
            {"target_id": "../bad"},
            {"target_id": "x"},
            {"idempotency_key": "invalid"},
            {"extra": "1"},
        ):
            with self.subTest(worker_bad=bad):
                self.assertEqual(self.post_action(self.worker_form(**bad)).status_code, 400)
        res = self.post_action(self.worker_form(target_id="missing_worker"))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json(), {"detail": "Akses ditolak."})

        # Sovereign confirmation & field checks.
        self.browser.cookies.clear()
        self.issue(control.SOVEREIGN)
        self.assertEqual(self.post_action(self.admin_form(csrf="0" * 64)).status_code, 403)
        self.assertEqual(self.browser.post(web.ACTIONS_PATH, data=self.admin_form()).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.admin_form(), headers={"Origin": "http://evil.example:7860"},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.admin_form(),
            headers={"Host": "evil.localhost:7860", "Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        for bad in (
            {"confirmation": ""},
            {"confirmation": "confirmed"},
            {"confirmation": "revoke work admin"},
            {"confirmation": "Revoke Work Admin"},
            {"confirmation": " REVOKE WORK ADMIN"},
            {"confirmation": "REVOKE WORK ADMIN "},
            {"confirmation": "REVOKE WORK ADM\u0130N"},
            {"confirmation": None},
            {"target_id": "../bad"},
            {"target_id": "x"},
            {"idempotency_key": "invalid"},
            {"extra": "1"},
        ):
            with self.subTest(admin_bad=bad):
                self.assertEqual(self.post_action(self.admin_form(**bad)).status_code, 400)
        res = self.post_action(self.admin_form(target_id="missing_admin"))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json(), {"detail": "Akses ditolak."})
        self.assert_unchanged()

    def test_full_flow_operator_worker_revoke_ui_headers_and_idempotency(self):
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
        self.assertIn("frame-ancestors 'none'", page.headers["Content-Security-Policy"])
        self.assertNotIn("http://cdn", page.text)
        self.assertNotIn("https://cdn", page.text)
        for expected in (
            "Aksi Reversibel",
            "Tangguhkan",
            "Pulihkan",
            'id="work-sessions"',
            'data-elevation-seconds="work-session" data-elevation-format="mmss"',
            "<code>alice</code>",
            "<code>bob</code>",
            "<code>orphan_worker</code>",
            "Di luar profil",
            "Cabut Sesi Pekerja",
            'class="impact-callout impact-warning" id="work-session-impact"',
            "data-work-session-confirm",
            "<svg ",
        ):
            self.assertIn(expected, page.text)
        work_panel = page.text.split('id="work-sessions"', 1)[1].split("</article>", 1)[0]
        for secret in (
            "WRKS-alice-active", "WRKS-alice-old-card", "WRKS-bob-active", "WRKS-orphan-active",
            "WADM-alice-same-name", "card-fp-secret-current", "card-fp-secret-old", "8800-1111-2222",
            "ALICE SECRET HOLDER", "last4-9988", "Alasan suspend rahasia",
        ):
            self.assertNotIn(secret, work_panel)
            self.assertNotIn(secret, page.text)

        key = uuid4().hex
        first = self.post_action(self.worker_form("alice", idempotency_key=key))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["outcome"], "succeeded")
        self.assertEqual(
            self.post_action(self.worker_form("alice", idempotency_key=key)).json(),
            first.json(),
        )
        self.assertEqual(
            self.post_action(self.worker_form("bob", idempotency_key=key)).status_code,
            409,
        )
        self.assertEqual(self.post_action({
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": control.WORK_SUSPEND,
            "target_id": "alice",
            "idempotency_key": key,
        }).status_code, 409)

        saved = self.stored(self.sessions)["sessions"]
        self.assertNotIn("WRKS-alice-active", saved)
        self.assertNotIn("WRKS-alice-old-card", saved)
        self.assertIn("WADM-alice-same-name", saved)
        self.assertIn("WRKS-bob-active", saved)
        self.assertEqual(self.bank_sessions.read_bytes(), self.before["bank_sessions.json"])
        self.assertEqual(self.bank_ledger.read_bytes(), self.before["bank_ledger.json"])

        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        alice_row = fragment.text.split('id="work-sessions"', 1)[1].split("<code>alice</code>", 1)[1].split("</tr>", 1)[0]
        self.assertIn("<td>0</td>", alice_row)

    def test_full_flow_sovereign_work_admin_revoke_ui_headers_and_idempotency(self):
        self.issue(control.SOVEREIGN)
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        self.assertEqual(page.headers["X-Frame-Options"], "DENY")
        expected_hash = b64encode(sha256(web._DASHBOARD_SCRIPT.encode()).digest()).decode("ascii")
        self.assertIn(f"script-src 'sha256-{expected_hash}'", page.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", page.headers["Content-Security-Policy"])
        self.assertNotIn("http://cdn", page.text)
        self.assertNotIn("https://cdn", page.text)
        for expected in (
            'class="freeze-grid"',
            'id="work-admin-sessions"',
            "<code>admin_a</code>",
            "<code>admin_b</code>",
            "Cabut Sesi Admin",
            'class="impact-callout impact-danger" id="work-admin-session-impact"',
            "REVOKE WORK ADMIN",
            "data-work-admin-session-input",
            "<svg ",
        ):
            self.assertIn(expected, page.text)
        admin_panel = page.text.split('id="work-admin-sessions"', 1)[1].split("</article>", 1)[0]
        for secret in (
            "WADM-admin-a-active", "WADM-admin-a-second", "WADM-alice-same-name",
            "WRKS-alice-active", "SECRET ADMIN DISPLAY NAME", "secret-pw-salt-alpha", "secret-pw-hash-bravo",
        ):
            self.assertNotIn(secret, admin_panel)
            self.assertNotIn(secret, page.text)

        key = uuid4().hex
        first = self.post_action(self.admin_form("admin_a", idempotency_key=key))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["outcome"], "succeeded")
        self.assertEqual(
            self.post_action(self.admin_form("admin_a", idempotency_key=key)).json(),
            first.json(),
        )
        self.assertEqual(
            self.post_action(self.admin_form("admin_b", idempotency_key=key)).status_code,
            409,
        )
        saved = self.stored(self.sessions)["sessions"]
        self.assertNotIn("WADM-admin-a-active", saved)
        self.assertNotIn("WADM-admin-a-second", saved)
        self.assertIn("WRKS-alice-active", saved)
        self.assertIn("WADM-alice-same-name", saved)
        self.assertEqual(self.users.read_bytes(), self.before["work_users.json"])

        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        row = fragment.text.split('id="work-admin-sessions"', 1)[1].split("<code>admin_a</code>", 1)[1].split("</tr>", 1)[0]
        self.assertIn("<td>0</td>", row)

    def test_none_inspection_handling_and_mid_read_revocation(self):
        # Corrupt work_sessions.json -> "Tidak tersedia." for both Operator and Sovereign.
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        public_id = self.approve_elevation()
        self.sessions.write_text("{broken", encoding="utf-8")
        op_page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(op_page.status_code, 200)
        work_panel = op_page.text.split('id="work-sessions"', 1)[1].split("</article>", 1)[0]
        self.assertIn("Tidak tersedia.", work_panel)
        self.assertNotIn("data-work-session-table", work_panel)

        self.browser.cookies.clear()
        self.issue(control.SOVEREIGN)
        sov_page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(sov_page.status_code, 200)
        admin_panel = sov_page.text.split('id="work-admin-sessions"', 1)[1].split("</article>", 1)[0]
        self.assertIn("Tidak tersedia.", admin_panel)
        self.assertNotIn("data-work-admin-session-table", admin_panel)

        # Mid-read elevation revoke discards worker table and shows request button.
        self.write_fixtures()
        self.browser.cookies.clear()
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        public_id = self.approve_elevation()
        collect_worker = web.collect_work_worker_session_targets

        def revoke_elevation_during_read():
            rows = collect_worker()
            self.assertTrue(self.authority.operator_work_session_elevation(
                self.vault_token, "work-session-revoke", public_id,
            ))
            return rows

        with patch.object(web, "collect_work_worker_session_targets", side_effect=revoke_elevation_during_read):
            page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("data-work-session-table", page.text)
        self.assertIn("Minta Akses Cabut Sesi Pekerja", page.text)

        # Mid-read session revoke for Sovereign returns 403 and clears session cookie.
        self.browser.cookies.clear()
        self.issue(control.SOVEREIGN)
        collect_admin = web.collect_work_admin_session_targets

        def lock_during_admin_read():
            rows = collect_admin()
            self.authority.lock_vault(self.vault_token)
            return rows

        with patch.object(web, "collect_work_admin_session_targets", side_effect=lock_during_admin_read):
            page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 403)
        self.assertIn("Max-Age=0", page.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)

    def test_vault_lock_and_ipc_disconnect_before_commit_cancel_and_clear_cookie(self):
        real_prepare = actions.prepare_work_session_revoke

        @contextmanager
        def lock_after_staging(role, target_id):
            with real_prepare(role, target_id) as change:
                self.authority.lock_vault(self.vault_token)
                yield change

        # Operator: Vault lock after staging cancels commit, returns 403, clears cookie.
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        self.authority._prepare_work_session_revoke = lock_after_staging
        res = self.post_action(self.worker_form("alice"))
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", res.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()

        # Sovereign: Vault lock after staging cancels commit, returns 403, clears cookie.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).status_code, 200)
        self.issue(control.SOVEREIGN)
        res = self.post_action(self.admin_form("admin_a"))
        self.assertEqual(res.status_code, 403)
        self.assertIn("Max-Age=0", res.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()

        # IPC disconnect before commit (Operator & Sovereign) returns 403 and clears cookie.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority._prepare_work_session_revoke = real_prepare
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).status_code, 200)

        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        res = self.post_action(self.worker_form("alice"))
        self.assertEqual(res.status_code, 403)
        self.assertIn("Max-Age=0", res.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()

        self.bridge.call.side_effect = self.authority.peer_call
        self.issue(control.SOVEREIGN)
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        res = self.post_action(self.admin_form("admin_a"))
        self.assertEqual(res.status_code, 403)
        self.assertIn("Max-Age=0", res.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
