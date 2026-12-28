"""Isolated coverage of Control Plane Tahap 1A /bank session revocation authority."""

import ast
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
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


CAPABILITY = control.BANK_SESSION_REVOKE
BANK_ONLY = control.BANK_SESSION_SCOPE_BANK_ONLY
BANK_AND_WORK = control.BANK_SESSION_SCOPE_BANK_AND_WORK
TARGET = "bank-customer-fixture"
VAULT_ORIGIN = "http://127.0.0.1:7861"
PRIVATE_VALUES = (
    "private-pan-9999111122223333",
    "private-cvv-842",
    "private-account-880199998888",
    "private-hash-abcdef123456",
    "private-vault-browser-VLT-999",
    "private-bank-token-xyz",
    "private-work-token-uvw",
)


class BankSessionRevocationAuthorityTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-sessions-")))
        self.store = self.root / "bank_sessions.json"
        self.work_store = self.root / "work_sessions.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        write_json_atomic(str(self.store), {
            "sessions": {
                PRIVATE_VALUES[5]: {
                    "username": TARGET,
                    "pan": PRIVATE_VALUES[0],
                    "cvv": PRIVATE_VALUES[1],
                    "account_number": PRIVATE_VALUES[2],
                    "password_hash": PRIVATE_VALUES[3],
                    "vault_browser_id": PRIVATE_VALUES[4],
                },
            },
        })
        write_json_atomic(str(self.work_store), {
            "sessions": {PRIVATE_VALUES[6]: {"bank_username": TARGET}},
        })
        self.before = self.store.read_bytes()
        self.work_before = self.work_store.read_bytes()
        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.after_stage = Mock()
        self.preparer = Mock(side_effect=self.prepare)
        self.authority = control.ControlAuthority(prepare_bank_session_revoke=self.preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    @contextmanager
    def prepare(self, target_id, scope):
        staged = self.store.with_suffix(".tmp")
        with (get_process_file_lock(str(self.root / ".bank.lock")),
              get_process_file_lock(str(self.root / ".work.lock"))):
            payload = json.loads(self.store.read_bytes())
            if not any(rec.get("username") == target_id for rec in payload.get("sessions", {}).values()):
                yield False, None
                return
            try:
                remaining = {k: v for k, v in payload["sessions"].items() if v.get("username") != target_id}
                write_json_atomic(str(staged), {"sessions": remaining, "last_scope": scope})
                self.after_stage()
                yield True, lambda: os.replace(staged, self.store)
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
        return self.call("request_bank_session_elevation", {
            "token": self.token,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def status(self, token=None):
        return self.call("check_bank_session_elevation", {"token": token or self.token})["bank_session_elevation"]

    def revoke(self, token=None, **fields):
        return self.call("revoke_bank_session_elevation", {"token": token or self.token, **fields})

    def authorize(self, token=None):
        return self.call("authorize_action", {"token": token or self.token, "capability": CAPABILITY})

    def decide(self, action, public_id):
        return self.authority.operator_bank_session_elevation(self.vault_token, "bank-session-" + action, public_id)

    def elevate(self):
        self.assertEqual(self.request_step_up(), {"ok": True})
        entry = self.status()
        self.assertEqual(entry["state"], "pending")
        public_id = entry["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(), {
            "ok": True,
            "vault_epoch": self.authority.vault_epoch,
            "bank_session_elevation_id": public_id,
        })
        return public_id

    def execute(self, elevation_id, scope=BANK_ONLY, **fields):
        return self.call("execute_bank_session_revoke", {
            "token": self.token,
            "vault_epoch": self.authority.vault_epoch,
            "bank_session_elevation_id": elevation_id,
            "target_id": TARGET,
            "scope": scope,
            "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            **fields,
        })

    def assert_unchanged(self):
        self.assertEqual(self.store.read_bytes(), self.before)
        self.assertEqual(self.work_store.read_bytes(), self.work_before)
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

    def test_step_up_required_and_separate_from_operator_and_app_elevations(self):
        # Non-Operator bundles cannot request or authorize bank.session.revoke.
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            _, token, _ = self.issue(bundle)
            self.assertFalse(self.request_step_up(token=token)["ok"])
            self.assertFalse(self.authorize(token)["ok"])
            self.assertFalse(self.call("check_bank_session_elevation", {"token": token})["ok"])
            self.assertFalse(self.revoke(token)["ok"])

        # Base Operator approval enables bank.account.block/unblock but NOT bank.session.revoke.
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_BLOCK})["ok"])
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.BANK_UNBLOCK})["ok"])
        self.assertFalse(self.call("check", {"token": self.token, "capability": CAPABILITY})["ok"])
        self.assertFalse(self.authorize()["ok"])
        self.assertFalse(self.execute(uuid4().hex)["ok"])

        # /app Tahap 1, 3, and 4 elevations do NOT authorize bank.session.revoke.
        for operation, panel_field, approve, action in (
            ("request_app_elevation", "app_elevations", self.authority.operator_app_elevation, "app-approve"),
            ("request_billing_elevation", "billing_elevations", self.authority.operator_billing_elevation,
             "billing-approve"),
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
        self.assertTrue(self.execute(pending["public_id"])["ok"])

    def test_default_ttl_and_caps_by_session_and_vault_auto_lock(self):
        self.assertEqual(control.BANK_SESSION_ELEVATION_SECONDS, 120)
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
        elevation = self.authority._bank_session_elevations[self.session_id]
        self.after_stage.side_effect = lambda: setattr(elevation, "deadline", control.monotonic())
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assert_unchanged()

        # Manual Vault lock increments vault_epoch and invalidates elevation.
        public_id, epoch = self.elevate(), self.authority.vault_epoch
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertGreater(self.authority.vault_epoch, epoch)
        self.assertFalse(self.authority._bank_session_elevations)
        self.assert_unchanged()

        # Re-open Vault and test commit deadline expiry after staging.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        clock = control.monotonic
        self.assertFalse(self.execute(public_id, commit_deadline=clock() - 1.0)["ok"])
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
        self.assertFalse(self.authority._bank_session_elevations)
        self.assert_unchanged()

        # Bridge disconnect cancels staged commit.
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        self.after_stage.side_effect = self.authority.mark_bridge_lost
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.authorize()["ok"])
        self.assert_unchanged()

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
                raise OSError(PRIVATE_VALUES[0])
            return record_audit(event, *args)

        with (patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs(control.__name__, level="ERROR") as logs):
            result = self.execute(public_id)
        self.assertEqual(result["reason"], "storage")
        self.assertNotIn(PRIVATE_VALUES[0], "\n".join(logs.output))
        self.preparer.assert_not_called()

        def revoke_after_start(event, *args):
            record_audit(event, *args)
            if event == "execute_start":
                self.revoke()

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_after_start):
            self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.preparer.assert_not_called()

        public_id = self.elevate()
        self.assertEqual(self.execute(public_id, target_id="missing-customer")["reason"], "target")
        self.assert_unchanged()

        self.authority = control.ControlAuthority()
        self.authority.bind_bridge()
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute(self.elevate())["reason"], "storage")
        self.assert_unchanged()

    def test_idempotency_rejects_different_scope_target_or_capability_and_enforces_limit(self):
        public_id, key = self.elevate(), uuid4().hex
        first = self.execute(public_id, scope=BANK_ONLY, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute(public_id, scope=BANK_ONLY, idempotency_key=key), first)
        conflict = {"ok": False, "reason": "conflict"}
        self.assertEqual(self.execute(public_id, scope=BANK_AND_WORK, idempotency_key=key), conflict)
        self.assertEqual(self.execute(public_id, scope=BANK_ONLY, target_id="other-account",
                                      idempotency_key=key), conflict)
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.BANK_BLOCK, "vault_epoch": self.authority.vault_epoch,
            "target_id": TARGET, "idempotency_key": key,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }), conflict)
        self.preparer.assert_called_once_with(TARGET, BANK_ONLY)

        # Different Operator session may reuse the same idempotency key.
        self.session_id, self.token, _ = self.issue()
        write_json_atomic(str(self.store), {"sessions": {PRIVATE_VALUES[5]: {"username": TARGET}}})
        other_elevation = self.elevate()
        self.assertTrue(self.execute(other_elevation, scope=BANK_AND_WORK, idempotency_key=key)["ok"])

        # Shared 128-key per-session execution limit.
        executions = self.authority._executions.setdefault(self.session_id, {})
        while len(executions) < control.MAX_SESSION_EXECUTIONS:
            filler = uuid4().hex
            executions[filler] = control.Execution(filler, TARGET, control.BANK_BLOCK, self.authority.vault_epoch)
        self.assertEqual(self.execute(other_elevation), {"ok": False, "reason": "limit"})

        # Strict schema validation.
        for bad in (
            {"scope": "all"}, {"scope": None}, {"scope": 123},
            {"target_id": "../bad"}, {"target_id": "x"},
            {"bank_session_elevation_id": "invalid"},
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
        result = self.execute(public_id, scope=BANK_AND_WORK, idempotency_key=key)
        self.assertTrue(result["ok"])
        self.revoke()

        audit = self.audit.read_text(encoding="utf-8")
        for sensitive in (
            TARGET, BANK_ONLY, BANK_AND_WORK, key, self.session_id, self.token,
            self.vault_token, self.pairing, self.dek.hex(), *PRIVATE_VALUES,
        ):
            self.assertNotIn(sensitive, audit)

        entries = [json.loads(line) for line in audit.splitlines()][2:]
        self.assertEqual([entry["action"] for entry in entries], [
            "CONTROL_BANK_SESSION_ELEVATION_REQUEST",
            "CONTROL_BANK_SESSION_ELEVATION_APPROVE",
            "CONTROL_EXECUTE_START",
            "CONTROL_EXECUTE",
            "CONTROL_BANK_SESSION_ELEVATION_END",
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

        for invalid_cap in (control.STATUS_READ, TARGET, PRIVATE_VALUES[0]):
            with self.assertRaises(ValueError):
                dev_vault.record_control_plane_audit("bank_session_elevation_approve", "approved",
                                                     invalid_cap, uuid4())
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
                "Elevasi Pencabutan Sesi /bank",
                "Peringatan dampak sesi /bank",
                CAPABILITY,
                "/bank",
                "/work",
                public_id,
                "data-remaining=",
            ):
                self.assertIn(expected, panel.text)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
            approve_url = web.PANEL_PATH + "bank-session-approve"
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id}, headers=headers).status_code, 403)
            self.assertEqual(vault.post(approve_url, data={"request_id": public_id, "csrf": csrf}).status_code, 403)
            self.assertFalse(self.authorize()["ok"])

            form = {"request_id": public_id, "csrf": csrf}
            self.assertEqual(vault.post(approve_url, data=form, headers=headers).status_code, 303)
            self.assertTrue(self.authorize()["ok"])

            active_panel = vault.get(web.PANEL_PATH)
            self.assertIn("Cabut Elevasi Sesi /bank", active_panel.text)
            self.assertEqual(vault.post(web.PANEL_PATH + "bank-session-revoke", data=form,
                                        headers=headers).status_code, 303)
            self.assertFalse(self.authorize()["ok"])

            # Verify reject flow on a new pending request.
            self.assertTrue(self.request_step_up()["ok"])
            rejected_id = self.status()["public_id"]
            self.assertEqual(vault.post(web.PANEL_PATH + "bank-session-reject",
                                        data={"request_id": rejected_id, "csrf": csrf},
                                        headers=headers).status_code, 303)
            self.assertEqual(self.status(), {"state": "inactive"})

    def test_websocket_ipc_caps_deadline_and_releases_locks_before_reply(self):
        self.authority = control.ControlAuthority(prepare_bank_session_revoke=self.preparer)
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
            if kind == "request" and op in ("request_bank_session_elevation", "execute_bank_session_revoke"):
                signed_deadlines.append(body["commit_deadline"] - ipc.monotonic())
            if kind == "reply" and op == "execute_bank_session_revoke":
                events.append(("reply", op))
            return sign_frame(creds, kind, op, seq, nonce, body)

        with (patch.object(sys.modules[__name__], "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame),
              self.websocket_bridge(credentials) as bridge):
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
            public_id = self.elevate()
            self.assertTrue(bridge.allows(self.token, CAPABILITY))
            self.after_stage.side_effect = lambda: events.append(("stage", "bank_sessions.json"))
            self.assertTrue(self.execute(public_id, scope=BANK_AND_WORK)["ok"])
            self.assertEqual(events, [
                ("acquire", ".bank.lock"),
                ("acquire", ".work.lock"),
                ("stage", "bank_sessions.json"),
                ("release", ".work.lock"),
                ("release", ".bank.lock"),
                ("reply", "execute_bank_session_revoke"),
            ])
            self.assertTrue(self.revoke()["ok"])
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
        self.assertEqual(len(signed_deadlines), 2)
        for remaining in signed_deadlines:
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 0.9 + 1e-6)


ADMIN = "bank-admin-fixture"
OTHER = "other-customer"
TARGET_ACCOUNT = "880011112222"
STORE_SECRETS = (
    "secret-password-hash-1", "secret-password-salt-2", "secret-otp-hash-3", "secret-card-cipher-4",
    "secret-cvv-hash-5", TARGET_ACCOUNT, "880033334444", "SECRET HOLDER NAME", "654321",
    "BVLT-secret-shared", "BVLT-secret-solo", "tok-target-1", "tok-target-2", "WRKS-target-1", "WRKS-target-2",
)


class BankSessionAdapterTests(unittest.TestCase):
    """Real `/bank` session inspection and `bank.session.revoke` adapter on isolated stores."""

    # Reuse the authority harness of the Tahap 1A tests (plain helpers, not collected as tests).
    issue = BankSessionRevocationAuthorityTests.issue
    request_step_up = BankSessionRevocationAuthorityTests.request_step_up
    status = BankSessionRevocationAuthorityTests.status
    revoke = BankSessionRevocationAuthorityTests.revoke
    authorize = BankSessionRevocationAuthorityTests.authorize
    decide = BankSessionRevocationAuthorityTests.decide
    elevate = BankSessionRevocationAuthorityTests.elevate
    execute = BankSessionRevocationAuthorityTests.execute

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-adapter-")))
        self.users, self.ledger = self.root / "bank_users.json", self.root / "bank_ledger.json"
        self.bank_store, self.work_store = self.root / "bank_sessions.json", self.root / "work_sessions.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        stack.enter_context(patch.multiple(
            bank_service, DATA_FOLDER=str(self.root), BANK_USERS_PATH=str(self.users),
            BANK_SESSIONS_PATH=str(self.bank_store), BANK_LEDGER_PATH=str(self.ledger),
        ))
        stack.enter_context(patch.multiple(
            work_service, DATA_FOLDER=str(self.root), WORK_PROFILES_PATH=str(self.root / "work_profiles.json"),
            WORK_SESSIONS_PATH=str(self.work_store),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))

        self.card = {
            "last4": "1111", "expiry": "12/39", "cvv_hash": "secret-cvv-hash-5",
            "created_at": "2026-01-01T00:00:00", "pan_encrypted": "v1:secret-card-cipher-4",
            "holder_name": "SECRET HOLDER NAME",
        }
        self.other_card = {**self.card, "last4": "2222", "cvv_hash": "other-cvv-hash"}
        self.fingerprint = bank_service._card_fingerprint(self.card)
        self.other_fingerprint = bank_service._card_fingerprint(self.other_card)
        self.write_fixtures()

        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority = control.ControlAuthority(prepare_bank_session_revoke=actions.prepare_bank_session_revoke)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call

    def write_fixtures(self):
        now = datetime.now()

        def bank_session(username, lifetime=timedelta(days=1)):
            return {"username": username, "created_at": now.isoformat(timespec="seconds"),
                    "last_seen": now.isoformat(timespec="seconds"),
                    "expires_at": (now + lifetime).isoformat(timespec="seconds")}

        def worker(owner, fingerprint, account=TARGET_ACCOUNT):
            return {**bank_session(owner), "role": "worker", "bank_username": owner, "account_number": account,
                    "card_last4": "1111", "card_fingerprint": fingerprint}

        secret_fields = {"password_hash": STORE_SECRETS[0], "password_salt": STORE_SECRETS[1]}
        write_json_atomic(str(self.users), {"version": 1, "users": {
            TARGET: {"username": TARGET, "role": "customer", "account_number": TARGET_ACCOUNT,
                     "display_name": "SECRET HOLDER NAME", "blocked": False, **secret_fields},
            OTHER: {"username": OTHER, "role": "customer", "account_number": "880033334444",
                    "blocked": True, **secret_fields},
            ADMIN: {"username": ADMIN, "role": "bank_admin", "account_number": "880099990000", **secret_fields},
            "role-unknown": {"username": "role-unknown", "role": "auditor"},
        }})
        write_json_atomic(str(self.ledger), {"accounts": {
            TARGET: {"card": self.card, "balance_rp": 5,
                     "otp_messages": [{"code": "654321", "otp_hash": STORE_SECRETS[2]}]},
            OTHER: {"card": self.other_card},
            ADMIN: {},
        }})
        write_json_atomic(str(self.bank_store), {
            "sessions": {
                "tok-target-1": bank_session(TARGET), "tok-target-2": bank_session(TARGET),
                "tok-target-expired": bank_session(TARGET, timedelta(days=-1)),
                "tok-other": bank_session(OTHER), "tok-admin": bank_session(ADMIN),
            },
            "vaults": {
                "BVLT-secret-shared": {"accounts": {TARGET: "tok-target-1", OTHER: "tok-other"},
                                       "last_active": {"bank": TARGET}, "updated_at": "2026-01-01T00:00:00"},
                "BVLT-secret-solo": {"accounts": {TARGET: "tok-target-2"}, "last_active": {"bank": TARGET},
                                     "updated_at": "2026-01-01T00:00:00"},
                "BVLT-untouched": {"accounts": {OTHER: "tok-other"}, "last_active": {"bank": OTHER},
                                   "updated_at": "2026-01-01T00:00:00"},
            },
        })
        write_json_atomic(str(self.work_store), {"economy_version": 2, "sessions": {
            "WRKS-target-1": worker(TARGET, self.fingerprint),
            "WRKS-target-2": worker(TARGET, self.fingerprint),
            "WRKS-target-stale-card": worker(TARGET, "0" * 24),
            "WRKS-target-wrong-account": worker(TARGET, self.fingerprint, account="880000000000"),
            "WRKS-other": worker(OTHER, self.other_fingerprint, account="880033334444"),
            "WADM-target-name": {**bank_session(TARGET), "role": "work_admin", "username": TARGET},
        }})
        self.before = self.snapshot()

    def snapshot(self):
        return {path.name: path.read_bytes() for path in (self.users, self.ledger, self.bank_store, self.work_store)}

    def assert_unchanged(self):
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def stored(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def run_adapter(self, target, scope, *, commit=True):
        summary = {}
        with actions.prepare_bank_session_revoke(target, scope, summary=summary) as (found, write):
            if commit and write is not None:
                write()
        return found, write is not None, summary

    def test_inspection_is_read_only_and_exposes_only_allowlisted_fields(self):
        mtimes = {path.name: path.stat().st_mtime_ns for path in self.root.iterdir()}
        listing = sorted(path.name for path in self.root.iterdir())
        with ExitStack() as guard:
            for module, name in ((bank_service, "_load_users_unlocked"), (bank_service, "_load_sessions_unlocked"),
                                 (bank_service, "_load_ledger_unlocked"), (work_service, "_load_sessions_unlocked"),
                                 (work_service, "_read_sessions_unlocked")):
                guard.enter_context(patch.object(module, name, side_effect=AssertionError(name)))
            rows = cp_status.collect_bank_session_targets()

        template = {"role": "customer", "blocked": False}
        self.assertEqual(rows, [
            {"username": ADMIN, "role": "bank_admin", "blocked": False, "bank_sessions": 1, "work_sessions": 0},
            {"username": TARGET, **template, "bank_sessions": 2, "work_sessions": 2},
            {"username": OTHER, "role": "customer", "blocked": True, "bank_sessions": 1, "work_sessions": 1},
        ])
        for row in rows:
            self.assertEqual(set(row), {"username", "role", "blocked", "bank_sessions", "work_sessions"})
        exposed = json.dumps(rows)
        for private in (*STORE_SECRETS[:5], *STORE_SECRETS[6:], self.fingerprint, self.other_fingerprint,
                        "tok-other", "WRKS-other", *PRIVATE_VALUES):
            self.assertNotIn(private, exposed)
        self.assertNotIn(TARGET_ACCOUNT, exposed)
        self.assert_unchanged()
        self.assertEqual({path.name: path.stat().st_mtime_ns for path in self.root.iterdir()}, mtimes)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), listing)

    def test_inspection_degrades_without_repairing_damaged_files(self):
        self.assertEqual(cp_status.card_fingerprint(self.card), self.fingerprint)

        self.work_store.write_text("{not json", encoding="utf-8")
        rows = {row["username"]: row for row in cp_status.collect_bank_session_targets()}
        self.assertEqual(rows[TARGET]["bank_sessions"], 2)
        self.assertIsNone(rows[TARGET]["work_sessions"])
        self.assertEqual(self.work_store.read_text(encoding="utf-8"), "{not json")

        self.bank_store.write_text("[]", encoding="utf-8")
        self.assertIsNone(cp_status.collect_bank_session_targets())
        self.assertEqual(self.bank_store.read_text(encoding="utf-8"), "[]")
        self.bank_store.unlink()
        self.users.unlink()
        self.assertIsNone(cp_status.collect_bank_session_targets())
        self.assertFalse(self.users.exists() or self.bank_store.exists())

    def test_bank_only_revokes_bank_sessions_and_browser_vaults_but_keeps_work_sessions(self):
        found, staged, summary = self.run_adapter(TARGET, BANK_ONLY)
        self.assertEqual((found, staged), (True, True))
        self.assertEqual(summary, {
            "bank_sessions_revoked": 3, "work_sessions_revoked": 0, "browser_links_cleared": 2, "committed": True,
        })
        payload = self.stored(self.bank_store)
        before = json.loads(self.before["bank_sessions.json"])
        self.assertEqual(set(payload["sessions"]), {"tok-other", "tok-admin"})
        self.assertEqual(payload["sessions"]["tok-other"], before["sessions"]["tok-other"])
        self.assertEqual(payload["vaults"], {
            "BVLT-secret-shared": {"accounts": {OTHER: "tok-other"}, "last_active": {"bank": OTHER},
                                   "updated_at": "2026-01-01T00:00:00"},
            "BVLT-untouched": before["vaults"]["BVLT-untouched"],
        })
        self.assertEqual(self.work_store.read_bytes(), self.before["work_sessions.json"])
        self.assertEqual(self.users.read_bytes(), self.before["bank_users.json"])
        self.assertEqual(self.ledger.read_bytes(), self.before["bank_ledger.json"])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        # Already revoked: nothing is staged and no file is rewritten.
        after = self.snapshot()
        found, staged, summary = self.run_adapter(TARGET, BANK_ONLY)
        self.assertEqual((found, staged), (True, False))
        self.assertEqual(summary, {
            "bank_sessions_revoked": 0, "work_sessions_revoked": 0, "browser_links_cleared": 0, "committed": False,
        })
        self.assertEqual(self.snapshot(), after)

    def test_bank_only_matches_bank_service_revocation(self):
        expected = json.loads(self.before["bank_sessions.json"])
        expected["sessions"].pop("tok-target-expired")  # bank_service prunes expired entries on load.
        with patch.object(bank_service, "_save_sessions_unlocked"):
            self.assertEqual(bank_service._revoke_user_sessions_unlocked(expected, TARGET), 2)
        self.run_adapter(TARGET, BANK_ONLY)
        self.assertEqual(self.stored(self.bank_store), expected)

    def test_bank_and_work_revokes_only_workers_bound_to_the_target_card(self):
        found, staged, summary = self.run_adapter(TARGET, BANK_AND_WORK)
        self.assertEqual((found, staged), (True, True))
        self.assertEqual(summary, {
            "bank_sessions_revoked": 3, "work_sessions_revoked": 2, "browser_links_cleared": 2, "committed": True,
        })
        self.assertEqual(set(self.stored(self.bank_store)["sessions"]), {"tok-other", "tok-admin"})
        work = self.stored(self.work_store)
        before = json.loads(self.before["work_sessions.json"])
        self.assertEqual(work["economy_version"], 2)
        # Same owner with an earlier card or another account, a Work admin and other workers stay intact.
        self.assertEqual(set(work["sessions"]), {
            "WRKS-target-stale-card", "WRKS-target-wrong-account", "WRKS-other", "WADM-target-name",
        })
        for token, meta in work["sessions"].items():
            self.assertEqual(meta, before["sessions"][token])
        self.assertEqual(self.users.read_bytes(), self.before["bank_users.json"])
        self.assertEqual(self.ledger.read_bytes(), self.before["bank_ledger.json"])
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        self.assertNotIn(self.fingerprint, json.dumps(summary))

        # A second run changes nothing; a customer without an issued card never loses worker sessions.
        after = self.snapshot()
        self.assertEqual(self.run_adapter(TARGET, BANK_AND_WORK)[1:2], (False,))
        self.assertEqual(self.snapshot(), after)
        ledger = self.stored(self.ledger)
        del ledger["accounts"][OTHER]["card"]
        write_json_atomic(str(self.ledger), ledger)
        found, staged, summary = self.run_adapter(OTHER, BANK_AND_WORK)
        self.assertEqual((found, staged, summary["work_sessions_revoked"]), (True, True, 0))
        self.assertIn("WRKS-other", self.stored(self.work_store)["sessions"])

    def test_admin_missing_and_invalid_targets_and_scopes_are_rejected_without_changes(self):
        for target in (ADMIN, "missing-customer", "role-unknown", "../bad", "x", "Bank-Customer-Fixture", None):
            for scope in (BANK_ONLY, BANK_AND_WORK):
                with self.subTest(target=target, scope=scope):
                    self.assertEqual(self.run_adapter(target, scope)[:2], (False, False))
                    self.assert_unchanged()
        for scope in ("all", "", None, 1, ["bank_only"]):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                self.run_adapter(TARGET, scope)
        self.assert_unchanged()

        self.users.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_adapter(TARGET, BANK_AND_WORK)
        self.users.unlink()
        self.assertEqual(self.run_adapter(TARGET, BANK_ONLY)[:2], (False, False))
        self.assertEqual(self.bank_store.read_bytes(), self.before["bank_sessions.json"])

        # Damaged session stores fail instead of being repaired by a loader.
        write_json_atomic(str(self.users), json.loads(self.before["bank_users.json"]))
        self.work_store.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run_adapter(TARGET, BANK_AND_WORK)
        self.assertEqual(self.bank_store.read_bytes(), self.before["bank_sessions.json"])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_authority_rejects_admin_and_unknown_targets_and_applies_both_scopes(self):
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        for target in (ADMIN, "missing-customer"):
            self.assertEqual(self.execute(public_id, target_id=target, scope=BANK_AND_WORK)["reason"], "target")
        self.assert_unchanged()

        result = self.execute(public_id, scope=BANK_ONLY)
        self.assertEqual((result["ok"], result["outcome"]), (True, "succeeded"))
        self.assertNotIn("tok-target-1", self.bank_store.read_text(encoding="utf-8"))
        self.assertEqual(self.work_store.read_bytes(), self.before["work_sessions.json"])
        self.assertTrue(self.execute(public_id, scope=BANK_AND_WORK)["ok"])
        self.assertEqual(set(self.stored(self.work_store)["sessions"]), {
            "WRKS-target-stale-card", "WRKS-target-wrong-account", "WRKS-other", "WADM-target-name",
        })
        self.revoke()
        audit = self.audit.read_text(encoding="utf-8")
        for private in (*STORE_SECRETS, self.fingerprint, TARGET, ADMIN, OTHER, self.token):
            self.assertNotIn(private, audit)

    def test_cancellation_before_commit_changes_no_store_and_removes_temp_files(self):
        # Caller drops the staged change (failed final live-check): nothing is written.
        for scope in (BANK_ONLY, BANK_AND_WORK):
            found, staged, summary = self.run_adapter(TARGET, scope, commit=False)
            self.assertEqual((found, staged, summary["committed"]), (True, True, False))
            self.assert_unchanged()

        # Vault lock between staging and the final check cancels the commit.
        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        real_prepare, staged_files = actions.prepare_bank_session_revoke, []

        @contextmanager
        def lock_after_staging(target, scope):
            with real_prepare(target, scope) as change:
                staged_files.append(sorted(path.name for path in self.root.glob("*.tmp")))
                self.authority.lock_vault(self.vault_token)
                yield change

        self.authority._prepare_bank_session_revoke = lock_after_staging
        self.assertEqual(self.execute(public_id, scope=BANK_AND_WORK)["outcome"], "rejected")
        self.assertEqual([len(names) for names in staged_files], [2])
        self.assertTrue(all(name.endswith(".tmp") and ".json." in name for name in staged_files[0]))
        self.assert_unchanged()

    def test_failed_second_replace_rolls_back_the_first_store(self):
        replace = os.replace

        def fail_work_commit(source, destination):
            if str(destination) == str(self.work_store) and str(source).endswith(".tmp"):
                raise OSError("simulated rename failure")
            return replace(source, destination)

        with patch.object(actions.os, "replace", side_effect=fail_work_commit):
            with self.assertRaises(OSError):
                self.run_adapter(TARGET, BANK_AND_WORK)
        self.assert_unchanged()

    def test_locks_follow_the_dag_and_release_in_reverse_order_before_the_reply(self):
        events, real_lock = [], get_process_file_lock

        @contextmanager
        def traced(path, *args, **kwargs):
            with real_lock(path, *args, **kwargs):
                events.append(("acquire", Path(path).name))
                try:
                    yield
                finally:
                    events.append(("release", Path(path).name))

        def traced_prepare(target, scope):
            @contextmanager
            def scoped():
                with actions.prepare_bank_session_revoke(target, scope) as (found, write):
                    def committed():
                        events.append(("commit", scope))
                        write()
                    yield found, committed
            return scoped()

        self.session_id, self.token, self.pairing = self.issue()
        public_id = self.elevate()
        self.authority._prepare_bank_session_revoke = traced_prepare
        with patch.object(actions, "get_process_file_lock", side_effect=traced):
            self.assertTrue(self.execute(public_id, scope=BANK_ONLY)["ok"])
            events.append(("reply", BANK_ONLY))
            self.assertTrue(self.execute(public_id, scope=BANK_AND_WORK)["ok"])
            events.append(("reply", BANK_AND_WORK))
        self.assertEqual(events, [
            ("acquire", ".bank.lock"), ("commit", BANK_ONLY),
            ("release", ".bank.lock"), ("reply", BANK_ONLY),
            ("acquire", ".bank.lock"), ("acquire", ".work.lock"), ("commit", BANK_AND_WORK),
            ("release", ".work.lock"), ("release", ".bank.lock"), ("reply", BANK_AND_WORK),
        ])

    def test_lock_dag_is_released_when_staging_fails(self):
        events, real_lock = [], get_process_file_lock

        @contextmanager
        def traced(path, *args, **kwargs):
            with real_lock(path, *args, **kwargs):
                events.append(("acquire", Path(path).name))
                try:
                    yield
                finally:
                    events.append(("release", Path(path).name))

        self.work_store.write_text("[]", encoding="utf-8")
        with patch.object(actions, "get_process_file_lock", side_effect=traced), self.assertRaises(ValueError):
            self.run_adapter(TARGET, BANK_AND_WORK)
        self.assertEqual(events, [
            ("acquire", ".bank.lock"), ("acquire", ".work.lock"),
            ("release", ".work.lock"), ("release", ".bank.lock"),
        ])
        # The locks are free again for the next caller.
        with real_lock(str(self.root / ".bank.lock")), real_lock(str(self.root / ".work.lock")):
            pass


CONTROL_ORIGIN = "http://control.localhost:7860"


class BankSessionWebTests(unittest.TestCase):
    """End-to-end Tahap 1C `/bank` gateway, modal, CSP, and session revocation tests."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-bank-web-")))
        self.users, self.ledger = self.root / "bank_users.json", self.root / "bank_ledger.json"
        self.bank_store, self.work_store = self.root / "bank_sessions.json", self.root / "work_sessions.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        stack.enter_context(patch.multiple(
            bank_service, DATA_FOLDER=str(self.root), BANK_USERS_PATH=str(self.users),
            BANK_SESSIONS_PATH=str(self.bank_store), BANK_LEDGER_PATH=str(self.ledger),
        ))
        stack.enter_context(patch.multiple(
            work_service, DATA_FOLDER=str(self.root), WORK_PROFILES_PATH=str(self.root / "work_profiles.json"),
            WORK_SESSIONS_PATH=str(self.work_store),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))
        self.card = {
            "last4": "1111", "expiry": "12/39", "cvv_hash": "secret-cvv-hash-5",
            "created_at": "2026-01-01T00:00:00", "pan_encrypted": "v1:secret-card-cipher-4",
            "holder_name": "SECRET HOLDER NAME",
        }
        self.other_card = {**self.card, "last4": "2222", "cvv_hash": "other-cvv-hash"}
        self.fingerprint = bank_service._card_fingerprint(self.card)
        self.other_fingerprint = bank_service._card_fingerprint(self.other_card)
        self.write_fixtures()

        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority = control.ControlAuthority(prepare_bank_session_revoke=actions.prepare_bank_session_revoke)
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

    def write_fixtures(self):
        now = datetime.now()

        def bank_session(username, lifetime=timedelta(days=1)):
            return {"username": username, "created_at": now.isoformat(timespec="seconds"),
                    "last_seen": now.isoformat(timespec="seconds"),
                    "expires_at": (now + lifetime).isoformat(timespec="seconds")}

        def worker(owner, fingerprint, account=TARGET_ACCOUNT):
            return {**bank_session(owner), "role": "worker", "bank_username": owner, "account_number": account,
                    "card_last4": "1111", "card_fingerprint": fingerprint}

        secret_fields = {"password_hash": STORE_SECRETS[0], "password_salt": STORE_SECRETS[1]}
        write_json_atomic(str(self.users), {"version": 1, "users": {
            TARGET: {"username": TARGET, "role": "customer", "account_number": TARGET_ACCOUNT,
                     "blocked": False, **secret_fields},
            OTHER: {"username": OTHER, "role": "customer", "account_number": "880033334444",
                    "blocked": True, **secret_fields},
            ADMIN: {"username": ADMIN, "role": "bank_admin", "account_number": "880099990000", **secret_fields},
        }})
        write_json_atomic(str(self.ledger), {"accounts": {
            TARGET: {"card": self.card, "balance_rp": 5},
            OTHER: {"card": self.other_card},
            ADMIN: {},
        }})
        write_json_atomic(str(self.bank_store), {
            "sessions": {
                "tok-target-1": bank_session(TARGET), "tok-target-2": bank_session(TARGET),
                "tok-other": bank_session(OTHER), "tok-admin": bank_session(ADMIN),
            },
            "vaults": {
                "BVLT-secret-shared": {"accounts": {TARGET: "tok-target-1", OTHER: "tok-other"},
                                       "last_active": {"bank": TARGET}, "updated_at": "2026-01-01T00:00:00"},
            },
        })
        write_json_atomic(str(self.work_store), {"economy_version": 2, "sessions": {
            "WRKS-target-1": worker(TARGET, self.fingerprint),
            "WRKS-target-2": worker(TARGET, self.fingerprint),
            "WRKS-target-stale-card": worker(TARGET, "0" * 24),
            "WRKS-other": worker(OTHER, self.other_fingerprint, account="880033334444"),
            "WADM-target-name": {**bank_session(TARGET), "role": "work_admin", "username": TARGET},
        }})
        self.before = self.snapshot()

    def snapshot(self):
        return {path.name: path.read_bytes() for path in (self.users, self.ledger, self.bank_store, self.work_store)}

    def stored(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def assert_unchanged(self):
        self.assertEqual(self.snapshot(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def hidden(self, response, name):
        match = re.search(rf'name="{name}" value="([a-f0-9]+)"', response.text)
        self.assertIsNotNone(match, f"Field {name} missing (HTTP {response.status_code})")
        return match[1]

    def issue(self, bundle=control.OPERATOR):
        csrf = self.hidden(self.browser.get(web.CONTROL_PATH), "csrf")
        choice = self.browser.post(web.CONTROL_PATH + "request-access", data={"csrf": csrf},
                                   headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(choice.status_code, 200)
        self.assertEqual(self.browser.post(
            web.CONTROL_PATH + "request",
            data={"csrf": self.hidden(choice, "csrf"), "bundle": bundle},
            headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 303)
        panel = self.vault.get(web.PANEL_PATH)
        pending_section = panel.text.split('id="pending-title"', 1)[1]
        self.public_id = re.search(r'name="request_id" value="([a-f0-9]{32})"', pending_section)[1]
        self.assertEqual(self.vault.post(
            web.PANEL_PATH + "approve",
            data={"csrf": self.hidden(panel, "csrf"), "request_id": self.public_id},
            headers={"Origin": VAULT_ORIGIN},
        ).status_code, 303)
        csrf = self.hidden(self.browser.get(web.CONTROL_PATH), "csrf")
        self.assertEqual(self.browser.post(
            web.CONTROL_PATH + "redeem", data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 303)
        self.token = self.browser.cookies[web.SESSION_COOKIE]

    def request_elevation(self):
        csrf = web._nonce(self.gateway.key, self.token, "request-bank-session-access")
        return self.browser.post(
            web.BANK_SESSION_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN},
        )

    def approve_elevation(self):
        panel = self.vault.get(web.PANEL_PATH)
        card = panel.text.split('data-elevation="bank-session"', 1)[1]
        public_id = re.search(r'name="request_id" value="([a-f0-9]{32})"', card)[1]
        csrf = self.hidden(panel, "csrf")
        self.assertEqual(self.vault.post(
            web.PANEL_PATH + "bank-session-approve",
            data={"csrf": csrf, "request_id": public_id},
            headers={"Origin": VAULT_ORIGIN},
        ).status_code, 303)
        return public_id

    def revoke_form(self, target_id=TARGET, scope=BANK_ONLY, **overrides):
        form = {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": CAPABILITY,
            "target_id": target_id,
            "idempotency_key": uuid4().hex,
            "scope": scope,
            "confirmation": "confirmed",
        }
        form.update(overrides)
        return {k: v for k, v in form.items() if v is not None}

    def post_action(self, form, **headers):
        return self.browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def test_cross_role_and_unelevated_operator_get_403_and_hidden_panel(self):
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            self.browser.cookies.clear()
            self.issue(bundle)
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn("Sesi Aktif &amp; Pencabutan Paksa", page.text)
            self.assertNotIn('id="bank-session-details"', page.text)
            self.assertEqual(self.request_elevation().status_code, 403)
            response = self.post_action(self.revoke_form())
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
            self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
            self.assert_unchanged()

        self.browser.cookies.clear()
        self.issue(control.OPERATOR)
        page = self.browser.get(web.CONTROL_PATH)
        self.assertIn("Aksi Reversibel", page.text)
        self.assertIn("Minta Akses Cabut Sesi", page.text)
        self.assertNotIn("data-bank-session-table", page.text)
        self.assertNotIn(ADMIN, page.text)
        response = self.post_action(self.revoke_form())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
        self.assert_unchanged()

    def test_request_validation_host_origin_csrf_scope_and_targets(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()

        # Host, Origin, and CSRF checks.
        bad_csrf = self.revoke_form(csrf="0" * 64)
        self.assertEqual(self.post_action(bad_csrf).status_code, 403)
        self.assertEqual(self.browser.post(web.ACTIONS_PATH, data=self.revoke_form()).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.revoke_form(),
            headers={"Origin": "http://evil.example:7860"},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.ACTIONS_PATH, data=self.revoke_form(),
            headers={"Host": "evil.localhost:7860", "Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.BANK_SESSION_ACCESS_PATH, data={"csrf": "0" * 64}, headers={"Origin": CONTROL_ORIGIN},
        ).status_code, 403)
        self.assertEqual(self.browser.post(
            web.BANK_SESSION_ACCESS_PATH,
            data={"csrf": web._nonce(self.gateway.key, self.token, "request-bank-session-access")},
        ).status_code, 403)

        # Scope, confirmation, idempotency key, and unexpected field checks.
        for bad in (
            {"scope": "all"},
            {"scope": ""},
            {"scope": None},
            {"confirmation": "yes"},
            {"confirmation": None},
            {"idempotency_key": "invalid"},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.post_action(self.revoke_form(**bad)).status_code, 400)
        # Unexpected extra fields exceed max_fields=6 and fail closed with HTTP 403.
        self.assertEqual(self.post_action(self.revoke_form(extra="1")).status_code, 403)

        # bank_admin and unknown targets return generic HTTP 404.
        for target_id in (ADMIN, "missing-customer"):
            response = self.post_action(self.revoke_form(target_id=target_id, scope=BANK_AND_WORK))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assert_unchanged()

    def test_full_flow_ui_security_headers_and_both_scopes(self):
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
            "Sesi Aktif &amp; Pencabutan Paksa",
            'data-elevation-seconds="bank-session" data-elevation-format="mmss"',
            "Hanya sesi /bank",
            "Sesi /bank + sesi /work terkait",
            "kartu aktif",
            "Peringatan Dampak Operator",
            "impact-warning",
            "data-bank-session-confirm",
            f"<code>{TARGET}</code>",
            f"<code>{OTHER}</code>",
            f"<code>{ADMIN}</code>",
            "Admin Bank",
            "Nasabah",
            "Diblokir",
        ):
            self.assertIn(expected, page.text)

        # bank_admin row has NO Cabut Sesi button or form.
        admin_row = re.search(rf'<tr><th scope="row">.*?<code>{ADMIN}</code>.*?</tr>', page.text, re.S)[0]
        self.assertNotIn("Cabut Sesi", admin_row)
        self.assertNotIn("data-bank-session-action", admin_row)
        self.assertNotIn("<form", admin_row)
        # Sensitive fields never appear in HTML.
        for secret in (*STORE_SECRETS[:5], *STORE_SECRETS[6:], self.fingerprint, TARGET_ACCOUNT):
            self.assertNotIn(secret, page.text)

        # Execute bank_only: /bank sessions revoked, /work sessions intact.
        key_only = uuid4().hex
        first = self.post_action(self.revoke_form(target_id=TARGET, scope=BANK_ONLY, idempotency_key=key_only))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["outcome"], "succeeded")
        self.assertEqual(set(self.stored(self.bank_store)["sessions"]), {"tok-other", "tok-admin"})
        self.assertEqual(self.work_store.read_bytes(), self.before["work_sessions.json"])

        # Idempotent replay returns same execution_id; different scope/target conflicts (409).
        replay = self.post_action(self.revoke_form(target_id=TARGET, scope=BANK_ONLY, idempotency_key=key_only))
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json(), first.json())
        self.assertEqual(
            self.post_action(self.revoke_form(target_id=TARGET, scope=BANK_AND_WORK, idempotency_key=key_only)).status_code,
            409,
        )
        self.assertEqual(
            self.post_action(self.revoke_form(target_id=OTHER, scope=BANK_ONLY, idempotency_key=key_only)).status_code,
            409,
        )

        # Reload HTML fragment reflects 0 /bank and 2 /work for TARGET.
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        target_row = re.search(rf'<tr><th scope="row">.*?<code>{TARGET}</code>.*?</tr>', fragment.text, re.S)[0]
        self.assertIn("<td>0</td><td>2</td>", target_row)

        # Execute bank_and_work: card-bound /work sessions revoked, unrelated intact.
        second = self.post_action(self.revoke_form(target_id=TARGET, scope=BANK_AND_WORK))
        self.assertEqual(second.status_code, 200)
        self.assertEqual(set(self.stored(self.work_store)["sessions"]), {
            "WRKS-target-stale-card", "WRKS-other", "WADM-target-name",
        })
        fragment2 = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        target_row2 = re.search(rf'<tr><th scope="row">.*?<code>{TARGET}</code>.*?</tr>', fragment2.text, re.S)[0]
        self.assertIn("<td>0</td><td>0</td>", target_row2)

    def test_none_inspection_handling_and_mid_read_revocation(self):
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        public_id = self.approve_elevation()

        # Corrupt work_sessions.json -> work_sessions is None -> "Tidak tersedia" (NOT "0").
        self.work_store.write_text("{broken", encoding="utf-8")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        target_row = re.search(rf'<tr><th scope="row">.*?<code>{TARGET}</code>.*?</tr>', page.text, re.S)[0]
        self.assertIn("<td>2</td><td>Tidak tersedia</td>", target_row)

        # Corrupt bank_sessions.json -> collect_bank_session_targets() returns None -> safe "Tidak tersedia".
        self.bank_store.write_text("[]", encoding="utf-8")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        panel = page.text.split('id="bank-sessions"', 1)[1].split("</article>", 1)[0]
        self.assertIn("Tidak tersedia.", panel)
        self.assertNotIn("data-bank-session-table", panel)

        # Elevation revoked while reading snapshot discards table.
        self.write_fixtures()
        collect = web.collect_bank_session_targets

        def revoke_during_read():
            rows = collect()
            self.assertTrue(self.authority.operator_bank_session_elevation(
                self.vault_token, "bank-session-revoke", public_id,
            ))
            return rows

        with patch.object(web, "collect_bank_session_targets", side_effect=revoke_during_read):
            page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("data-bank-session-table", page.text)
        self.assertIn("Minta Akses Cabut Sesi", page.text)

    def test_vault_lock_and_ipc_disconnect_before_commit_cancel_and_clear_cookie(self):
        # Vault lock after staging cancels commit, returns 403, and clears session cookie.
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        real_prepare = actions.prepare_bank_session_revoke

        @contextmanager
        def lock_after_staging(target, scope):
            with real_prepare(target, scope) as change:
                self.authority.lock_vault(self.vault_token)
                yield change

        self.authority._prepare_bank_session_revoke = lock_after_staging
        response = self.post_action(self.revoke_form(target_id=TARGET, scope=BANK_AND_WORK))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()

        # IPC disconnect before commit returns 403 and clears session cookie.
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.authority._prepare_bank_session_revoke = real_prepare
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).status_code, 200)
        self.issue(control.OPERATOR)
        self.assertEqual(self.request_elevation().status_code, 303)
        self.approve_elevation()
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        response = self.post_action(self.revoke_form(target_id=TARGET, scope=BANK_ONLY))
        self.assertEqual(response.status_code, 403)
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
