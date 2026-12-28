"""Isolated coverage of Work Shop recovery across authority, storage, and web."""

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
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import uvicorn

import control_plane as control
import control_plane_actions as actions
import control_plane_ipc as ipc
import control_plane_status as cp_status
import control_plane_web as web
import dev_vault
from file_lock import get_process_file_lock, write_json_atomic


CAPABILITY = control.WORK_SHOP_RECOVER
TARGET = "shop_transaction"
TRANSACTION_ID = "SHOP-123456789abc4def8123456789abcdef"
ORIGIN = "http://127.0.0.1:7861"
CONTROL_ORIGIN = "http://control.localhost:7860"


class WorkShopRecoveryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-shop-")))
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        self.after_stage = Mock()
        self.preparer = Mock(side_effect=self.prepare)
        self.marker = self.root / "test-commit.json"
        self.lock_events = []
        self.reset_authority(self.preparer)

    def reset_authority(self, preparer):
        self.authority = control.ControlAuthority(prepare_work_shop_recover=preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token = self.issue()

    def issue(self, bundle=control.OPERATOR):
        request = self.call("request", {"bundle": bundle})
        session_id = request["request_id"]
        if bundle == control.SOVEREIGN:
            public_id = self.call("poll", {"request_id": session_id})["public_id"]
            self.assertTrue(self.authority.operator_action(self.vault_token, "approve", public_id))
        else:
            self.assertTrue(self.authority.approve(self.vault_token, session_id, request["pairing_code"]))
        grant = self.call("poll", {"request_id": session_id})["grant_id"]
        return session_id, self.call("redeem", {"grant_id": grant})["token"]

    @contextmanager
    def traced_lock(self, name):
        with get_process_file_lock(str(self.root / name)):
            self.lock_events.append(("acquire", name))
            yield
        self.lock_events.append(("release", name))

    @contextmanager
    def prepare(self, target_id):
        # This test adapter has no access to live ledgers. The marker observes write().
        staged = self.marker.with_suffix(".tmp")
        with self.traced_lock(".bank.lock"), self.traced_lock(".work.lock"):
            if target_id not in (TARGET, TRANSACTION_ID):
                yield False, None
                return
            try:
                write_json_atomic(str(staged), {"target": target_id})
                self.after_stage()
                yield True, lambda: os.replace(staged, self.marker)
            finally:
                staged.unlink(missing_ok=True)

    @staticmethod
    def deadline():
        return control.monotonic() + control.ACTION_COMMIT_SECONDS

    def request(self, token=None):
        return self.call("request_work_shop_elevation", {
            "token": token or self.token, "commit_deadline": self.deadline(),
        })

    def status(self, token=None):
        return self.call("check_work_shop_elevation", {"token": token or self.token})["work_shop_elevation"]

    def decide(self, action, public_id):
        return self.authority.operator_work_shop_elevation(self.vault_token, f"work-shop-{action}", public_id)

    def authorize(self, token=None, capability=CAPABILITY):
        return self.call("authorize_action", {"token": token or self.token, "capability": capability})

    def elevate(self):
        self.assertEqual(self.request(), {"ok": True})
        public_id = self.status()["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(), {
            "ok": True, "vault_epoch": self.authority.vault_epoch, "work_shop_elevation_id": public_id,
        })
        return public_id

    def execute(self, elevation_id, **fields):
        return self.call("execute_work_shop_recover", {
            "token": self.token, "vault_epoch": self.authority.vault_epoch,
            "work_shop_elevation_id": elevation_id, "target_id": TARGET,
            "idempotency_key": uuid4().hex, "commit_deadline": self.deadline(), **fields,
        })

    def test_elevation_is_operator_only_and_separate_from_other_approvals(self):
        self.assertEqual(self.authorize(), {"ok": False, "session_active": True})
        self.assertEqual(self.execute(uuid4().hex), {"ok": False})
        other_approvals = (
            ("app", "app", "app_elevations", self.authority.operator_app_elevation),
            ("billing", "billing", "billing_elevations", self.authority.operator_billing_elevation),
            ("bank_session", "bank-session", "bank_session_elevations", self.authority.operator_bank_session_elevation),
            ("bank_payment", "bank-payment", "bank_payment_elevations", self.authority.operator_bank_payment_elevation),
            ("bank_balance", "bank-balance", "bank_balance_elevations", self.authority.operator_bank_balance_elevation),
            ("work_session", "work-session", "work_session_elevations", self.authority.operator_work_session_elevation),
            ("app_override", "override", "override_elevations", self.authority.operator_app_override_elevation),
        )
        for op, action, field, decide in other_approvals:
            with self.subTest(op=op):
                body = {"token": self.token, "commit_deadline": self.deadline()}
                if op == "app_override":
                    body["capability"] = control.APP_CREDIT_OVERRIDE
                self.assertTrue(self.call(f"request_{op}_elevation", body)["ok"])
                public_id = self.authority.operator_panel(self.vault_token)[field][0]["public_id"]
                self.assertTrue(decide(self.vault_token, f"{action}-approve", public_id))
                self.assertFalse(self.authorize()["ok"])
                self.assertFalse(self.execute(public_id)["ok"])
        public_id = self.elevate()
        _, other_token = self.issue()
        self.assertEqual(self.status(other_token), {"state": "inactive"})
        self.assertFalse(self.execute(public_id, token=other_token)["ok"])
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            _, token = self.issue(bundle)
            self.assertFalse(self.request(token)["ok"])
            self.assertFalse(self.authorize(token)["ok"])
            for operation in ("check_work_shop_elevation", "revoke_work_shop_elevation"):
                self.assertFalse(self.call(operation, {"token": token})["ok"])
        self.call("revoke_work_shop_elevation", {"token": self.token})
        self.assertTrue(self.authorize(capability=control.WORK_SESSION_REVOKE)["ok"])
        self.preparer.assert_not_called()

    def test_pending_and_approved_ttl_with_session_and_auto_lock_caps(self):
        now = control.monotonic()
        with patch.object(control, "monotonic", return_value=now) as clock:
            self.assertTrue(self.request()["ok"])
            pending = self.status()
            self.assertEqual(pending["remaining_seconds"], 300)
            self.assertFalse(self.authorize()["ok"])
            self.assertFalse(self.execute(pending["public_id"])["ok"])
            clock.return_value = now + 300
            self.assertFalse(self.decide("approve", pending["public_id"]))
            self.assertEqual(self.status(), {"state": "inactive"})

            public_id = self.elevate()
            self.assertEqual(self.status()["remaining_seconds"], 120)
            clock.return_value += 120
            self.assertFalse(self.execute(public_id)["ok"])
            self.assertEqual(self.status(), {"state": "inactive"})

            clock.return_value = now
            with dev_vault._vault_lock:
                dev_vault._vault_sessions[self.vault_token]["last_activity"] = now - dev_vault.AUTO_LOCK_SECONDS + 21
            self.elevate()
            self.assertEqual(self.status()["remaining_seconds"], 21)
            self.assertTrue(self.call("revoke_work_shop_elevation", {"token": self.token})["ok"])
            self.authority._sessions[self.session_id].deadline = now + 9
            self.elevate()
            self.assertEqual(self.status()["remaining_seconds"], 9)
            clock.return_value += 9
            self.authority.expire()
            self.assertFalse(self.authority._work_shop_elevations)

    def test_revocation_epoch_disconnect_and_deadline_cancel_staged_write(self):
        def replace_approval():
            self.assertTrue(self.decide("revoke", public_id))
            self.assertNotEqual(self.elevate(), public_id)

        for end in ("replace", "logout", "epoch", "lock", "disconnect", "deadline"):
            with self.subTest(end=end):
                with dev_vault._vault_lock:
                    self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
                self.reset_authority(self.preparer)
                with patch.object(control, "monotonic", return_value=control.monotonic()) as clock:
                    public_id = self.elevate()
                    self.after_stage.side_effect = {
                        "replace": replace_approval,
                        "logout": lambda: self.call("logout", {"token": self.token, "capability": control.STATUS_READ}),
                        "epoch": lambda: setattr(self.authority, "vault_epoch", self.authority.vault_epoch + 1),
                        "lock": lambda: self.authority.lock_vault(self.vault_token),
                        "disconnect": self.authority.drop_bridge,
                        "deadline": lambda: setattr(clock, "return_value", clock.return_value + 1),
                    }[end]
                    reply = self.execute(public_id)
                self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
                self.assertFalse(self.marker.exists())
                self.assertFalse(self.marker.with_suffix(".tmp").exists())
                if end in ("logout", "epoch", "lock", "disconnect"):
                    self.assertFalse(self.authority._work_shop_elevations)

    def test_audit_must_succeed_and_live_checks_precede_prepare_and_write(self):
        public_id = self.elevate()
        record = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError("bank_before secret")
            record(event, *args)

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start):
            with self.assertLogs(control.__name__, level="ERROR") as logs:
                reply = self.execute(public_id)
        self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
        self.assertNotIn("bank_before", "\n".join(logs.output))
        self.preparer.assert_not_called()

        def revoke_after_start(event, *args):
            record(event, *args)
            if event == "execute_start":
                worker = Thread(target=lambda: self.call("revoke_work_shop_elevation", {"token": self.token}))
                worker.start()
                worker.join(1)
                self.assertFalse(worker.is_alive(), "Initial audit held the authority or Vault lock")

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_after_start):
            self.assertEqual(self.execute(public_id)["reason"], "denied")
        self.preparer.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_strict_execute_fields_and_missing_adapter_or_target(self):
        public_id = self.elevate()
        for fields in ({"operation": "recover"}, {"target_id": "../.shop_transaction.json"},
                       {"target_id": [TARGET]}, {"target_id": "SHOP-1234"}, {"vault_epoch": True},
                       {"work_shop_elevation_id": ""}, {"commit_deadline": self.deadline() + 5}):
            with self.subTest(fields=fields):
                self.assertEqual(self.execute(public_id, **fields), {"ok": False})
        self.preparer.assert_not_called()
        self.assertEqual(self.execute(public_id, target_id="SHOP-" + uuid4().hex)["reason"], "target")
        self.reset_authority(None)
        with self.assertLogs(control.__name__, level="ERROR"):
            reply = self.execute(self.elevate())
        self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
        self.assertFalse(self.marker.exists())

    def test_idempotency_replays_and_conflicts_share_session_budget(self):
        public_id = self.elevate()
        key = uuid4().hex
        conflicts = []
        self.after_stage.side_effect = lambda: conflicts.append(self.execute(public_id, idempotency_key=key))
        reply = self.execute(public_id, idempotency_key=key)
        self.assertTrue(reply["ok"])
        self.assertEqual(conflicts, [{"ok": False, "reason": "conflict"}])
        self.assertEqual(self.execute(public_id, idempotency_key=key), reply)
        self.assertEqual(self.execute(public_id, target_id=TRANSACTION_ID, idempotency_key=key)["reason"], "conflict")
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "vault_epoch": self.authority.vault_epoch,
            "capability": control.WORK_SUSPEND, "target_id": TARGET,
            "idempotency_key": key, "commit_deadline": self.deadline(),
        })["reason"], "conflict")
        self.preparer.assert_called_once_with(TARGET)
        executions = self.authority._executions[self.session_id]
        for _ in range(127):
            action_key = uuid4().hex
            executions[action_key] = control.Execution(action_key, TARGET, control.WORK_SUSPEND, 0, outcome="succeeded")
        self.assertEqual(self.execute(public_id)["reason"], "limit")

    def test_audit_allowlist_and_redaction(self):
        public_id, key = self.elevate(), uuid4().hex
        reply = self.execute(public_id, target_id=TRANSACTION_ID, idempotency_key=key)
        self.assertTrue(reply["ok"])
        self.assertTrue(self.decide("revoke", public_id))
        raw = self.audit.read_text(encoding="utf-8")
        for value in (self.token, self.vault_token, self.session_id, key, TRANSACTION_ID,
                      "bank_before", "work_before", "username", "amount_rp"):
            self.assertNotIn(value, raw)
        entries = [json.loads(line) for line in raw.splitlines()][2:]
        expected = [
            ("CONTROL_WORK_SHOP_ELEVATION_REQUEST", "requested", public_id),
            ("CONTROL_WORK_SHOP_ELEVATION_APPROVE", "approved", public_id),
            ("CONTROL_EXECUTE_START", "started", reply["execution_id"]),
            ("CONTROL_EXECUTE", "succeeded", reply["execution_id"]),
            ("CONTROL_WORK_SHOP_ELEVATION_END", "revoked", public_id),
        ]
        self.assertEqual(len(entries), len(expected))
        for entry, (event, outcome, correlation_id) in zip(entries, expected):
            self.assertEqual(entry["action"], event)
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"], {
                "outcome": outcome, "capability": CAPABILITY, "correlation_id": correlation_id,
            })
            self.assertEqual(UUID(correlation_id).version, 4)
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("work_shop_elevation_approve", "approved", control.WORK_SESSION_REVOKE, uuid4())
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("approve", "approved", CAPABILITY, uuid4())

    def test_vault_import_isolation(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        modules.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {"auth", "bank_service", "billing", "settings_store", "credit_system", "generator", "ui",
                     "bank_portal", "work_portal", "work_service", "shop_service", "main", "vault"}
        self.assertFalse(modules & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in modules if name))

    def test_vault_card_uses_inline_countdown_and_protects_decision_posts(self):
        app = FastAPI()
        web.install_vault_control_panel(app, self.authority, "127.0.0.1:7861")

        @app.get("/")
        def root():
            return {}

        @app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.assertTrue(self.request()["ok"])
        public_id = self.status()["public_id"]
        headers = {"Origin": ORIGIN}
        with TestClient(app, base_url=ORIGIN.replace("http:", "https:"), follow_redirects=False,
                        client=("127.0.0.1", 12345)) as vault:
            vault.get("/")
            vault.post("/test-bind", headers=headers)
            panel = vault.get(web.PANEL_PATH)
            self.assertEqual(panel.status_code, 200)
            script = re.search(r"<script>(.*?)</script>", panel.text, re.S)[1]
            digest = b64encode(sha256(script.encode()).digest()).decode("ascii")
            self.assertIn(f"script-src 'sha256-{digest}'", panel.headers["Content-Security-Policy"])
            self.assertIn("padStart(2, '0')", script)
            self.assertIn("connect-src 'self'", panel.headers["Content-Security-Policy"])
            card = re.search(r'<li class="entry work-shop-card" data-elevation="work-shop"[^>]*>.*?</div></li>',
                             panel.text, re.S)[0]
            for text in ("Elevasi Pemulihan Jurnal Shop /work", CAPABILITY, ".shop_transaction.json",
                         "bank_ledger.json", "work_profiles.json", '<svg', 'data-remaining=', public_id):
                self.assertIn(text, card)
            self.assertNotIn("<script src=", panel.text)
            self.assertRegex(card, r'class="countdown[^\"]*">0[45]:[0-5][0-9]')
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', card)[1]
            approve = web.PANEL_PATH + "work-shop-approve"
            form = {"csrf": csrf, "request_id": public_id}
            self.assertEqual(vault.post(approve, data={"request_id": public_id}, headers=headers).status_code, 403)
            self.assertEqual(vault.post(approve, data=form, headers={"Origin": "http://localhost:7861"}).status_code, 403)
            self.assertEqual(vault.post(approve, data={**form, "extra": "x"}, headers=headers).status_code, 403)
            self.assertFalse(self.authorize()["ok"])
            self.assertEqual(vault.post(approve, data=form, headers=headers).status_code, 303)
            active_panel = vault.get(web.PANEL_PATH).text
            self.assertIn("Cabut Elevasi Pemulihan Jurnal Shop", active_panel)
            self.assertRegex(active_panel, r'class="countdown[^\"]*">0[12]:[0-5][0-9]')
            revoke = web.PANEL_PATH + "work-shop-revoke"
            self.assertEqual(vault.post(revoke, data=form, headers=headers).status_code, 303)
            self.assertFalse(self.authorize()["ok"])
            self.assertTrue(self.request()["ok"])
            form["request_id"] = self.status()["public_id"]
            reject = web.PANEL_PATH + "work-shop-reject"
            self.assertEqual(vault.post(reject, data=form, headers=headers).status_code, 303)
            self.assertEqual(self.status(), {"state": "inactive"})

    def test_websocket_loopback_clamps_commit_and_replies_after_lock_release(self):
        self.authority = control.ControlAuthority(prepare_work_shop_recover=self.preparer)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        limits = {}
        original_sign = ipc.sign_frame

        def trace(creds, kind, op, seq, nonce, body):
            if kind == "request" and op in ("request_work_shop_elevation", "execute_work_shop_recover"):
                limits[op] = body["commit_deadline"] - ipc.monotonic()
            if kind == "reply" and op == "execute_work_shop_recover":
                self.lock_events.append(("reply", op))
            return original_sign(creds, kind, op, seq, nonce, body)

        with socket.socket() as listener, patch.object(ipc, "sign_frame", side_effect=trace):
            listener.bind((ipc.HOST, 0))
            port = listener.getsockname()[1]
            listener.listen()
            app = FastAPI()
            ipc.BridgeServer(self.authority, credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            try:
                bridge = ipc.BridgeClient.connect(credentials, port=port, startup_timeout=5)
                try:
                    self.call = bridge.call
                    self.session_id, self.token = self.issue()
                    far_future = self.deadline() + 60
                    self.assertTrue(bridge.request_work_shop_elevation(token=self.token, commit_deadline=far_future)["ok"])
                    self.assertFalse(bridge.allows(self.token, CAPABILITY))
                    pending = bridge.check_work_shop_elevation(token=self.token)["work_shop_elevation"]
                    self.assertEqual(pending["state"], "pending")
                    self.assertTrue(self.decide("approve", pending["public_id"]))
                    access = self.authorize()
                    self.assertTrue(bridge.allows(self.token, CAPABILITY))
                    bridge._timeout = 0.875
                    result = bridge.execute_work_shop_recover(
                        token=self.token, vault_epoch=access["vault_epoch"],
                        work_shop_elevation_id=access["work_shop_elevation_id"], target_id=TRANSACTION_ID,
                        idempotency_key=uuid4().hex, commit_deadline=far_future,
                    )
                    self.assertTrue(result["ok"])
                    self.assertTrue(bridge.revoke_work_shop_elevation(token=self.token)["ok"])
                    self.assertFalse(bridge.allows(self.token, CAPABILITY))
                    self.assertTrue(self.request()["ok"])
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertFalse(self.authority._work_shop_elevations)
        self.assertEqual(self.lock_events, [
            ("acquire", ".bank.lock"), ("acquire", ".work.lock"), ("release", ".work.lock"),
            ("release", ".bank.lock"), ("reply", "execute_work_shop_recover"),
        ])
        self.assertEqual(json.loads(self.marker.read_bytes()), {"target": TRANSACTION_ID})
        self.assertGreater(limits["request_work_shop_elevation"], 0)
        self.assertLessEqual(limits["request_work_shop_elevation"], 1)
        self.assertGreater(limits["execute_work_shop_recover"], 0)
        self.assertLessEqual(limits["execute_work_shop_recover"], 0.875)


class ShopAdapterAuthority(actions.WorkShopRecoverRequests, control.ControlAuthority):
    pass


class _WorkShopStoreTestCase(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-shop-adapter-")))
        self.bank = self.root / "bank_ledger.json"
        self.work = self.root / "work_profiles.json"
        self.journal = self.root / ".shop_transaction.json"
        self.bank_before = b'{ "accounts": {"private_worker": {"balance_rp": 7654321}} }\n'
        self.work_before = b'{ "profiles": {"private_worker": {"celeste_coin": 4321}} }\n'
        self.bank.write_bytes(b'{"accounts": {"private_worker": {"balance_rp": 7654000}}}\n')
        self.work.write_bytes(b'{"profiles": {"private_worker": {"celeste_coin": 4350}}}\n')
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.root / "audit.jsonl"), _vault_sessions={},
            BANK_LEDGER_PATH=str(self.bank), WORK_PROFILES_PATH=str(self.work),
        ))
        stack.enter_context(patch.object(cp_status, "DATA_FOLDER", str(self.root)))
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))

    def pending(self, **fields):
        return {
            "version": 1, "phase": "pending", "transaction_id": TRANSACTION_ID,
            "created_at": "2026-12-26T08:15:00+00:00", "username": "private_worker",
            "account_number": "219998877665", "token": "WRKS-private-token", "amount_rp": 7654321,
            "bank_before": b64encode(self.bank_before).decode("ascii"),
            "work_before": b64encode(self.work_before).decode("ascii"), **fields,
        }

    def store_state(self):
        return {
            path.name: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in (self.bank, self.work, self.journal) if path.exists()
        }

    def assert_rolled_back(self):
        self.assertEqual(self.bank.read_bytes(), self.bank_before)
        self.assertEqual(self.work.read_bytes(), self.work_before)
        self.assertEqual(json.loads(self.journal.read_bytes()), {
            "version": 1, "transaction_id": TRANSACTION_ID, "phase": "rolled_back",
        })
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class WorkShopRecoverAdapterTests(_WorkShopStoreTestCase):
    def elevate(self, authority, call):
        request = call("request", {"bundle": control.OPERATOR})
        request_id = request["request_id"]
        self.assertTrue(authority.approve(self.vault_token, request_id, request["pairing_code"]))
        grant = call("poll", {"request_id": request_id})["grant_id"]
        token = call("redeem", {"grant_id": grant})["token"]
        self.assertTrue(call("request_work_shop_elevation", {
            "token": token, "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        })["ok"])
        elevation_id = call("check_work_shop_elevation", {"token": token})["work_shop_elevation"]["public_id"]
        self.assertTrue(authority.operator_work_shop_elevation(self.vault_token, "work-shop-approve", elevation_id))
        access = call("authorize_action", {"token": token, "capability": CAPABILITY})
        self.assertTrue(access["ok"])
        return {
            "token": token, "vault_epoch": access["vault_epoch"],
            "work_shop_elevation_id": access["work_shop_elevation_id"],
        }

    @staticmethod
    def payload(access, target=TARGET):
        return dict(access, target_id=target, idempotency_key=uuid4().hex,
                    commit_deadline=control.monotonic() + control.ACTION_COMMIT_SECONDS)

    def test_inspection_is_read_only_and_redacted(self):
        empty = dict(present=False, state="none", phase=None, version=None,
                     created_at=None, recoverable=False, target_id=None)
        cases = (
            (None, empty),
            (self.pending(), dict(present=True, state="pending", phase="pending", version=1,
                                  created_at="2026-12-26T08:15:00+00:00", recoverable=True, target_id=TARGET)),
            (self.pending(phase="committed", created_at="WRKS-private-token"),
             dict(empty, present=True, state="committed", phase="committed", version=1, target_id=TARGET)),
            (dict(version=1, phase="rolled_back", transaction_id=TRANSACTION_ID),
             dict(empty, present=True, state="rolled_back", phase="rolled_back", version=1, target_id=TARGET)),
            (self.pending(work_before="!"),
             dict(empty, present=True, state="pending", phase="pending", version=1,
                  created_at="2026-12-26T08:15:00+00:00", target_id=TARGET)),
            (b"{", dict(empty, present=True, state="corrupt")),
            (self.pending(version=True), dict(empty, present=True, state="corrupt")),
            (self.pending(phase="unknown"), dict(empty, present=True, state="corrupt")),
        )
        for data, expected in cases:
            with self.subTest(state=expected["state"], recoverable=expected["recoverable"]):
                if isinstance(data, dict):
                    self.journal.write_text(json.dumps(data), encoding="utf-8")
                elif isinstance(data, bytes):
                    self.journal.write_bytes(data)
                before = self.store_state()
                filenames = set(self.root.iterdir())
                actual = cp_status.collect_work_shop_journal_status()
                self.assertEqual(actual, expected)
                for sensitive in ("bank_before", "work_before", "private_worker", "219998877665",
                                  "WRKS-private-token", "7654321", TRANSACTION_ID):
                    self.assertNotIn(sensitive, json.dumps(actual))
                self.assertEqual(self.store_state(), before)
                self.assertEqual(set(self.root.iterdir()), filenames)
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertIsNone(cp_status.collect_work_shop_journal_status())

    def test_pending_recovery_stages_three_files_then_commits(self):
        self.journal.write_text(json.dumps(self.pending()), encoding="utf-8")
        before = self.store_state()
        summary = {}
        with patch.object(actions.os, "fsync", wraps=os.fsync) as fsync:
            with actions.prepare_work_shop_recover(TARGET, summary=summary) as (found, write):
                self.assertTrue(found)
                self.assertEqual(summary, {"committed": False})
                self.assertEqual(self.store_state(), before)
                for path in (self.bank, self.work, self.journal):
                    stages = list(self.root.glob(f"{path.name}.{os.getpid()}.*.tmp"))
                    self.assertEqual(len(stages), 1)
                    self.assertRegex(stages[0].name, r"\.[0-9a-f]{12}\.tmp$")
                self.assertEqual(fsync.call_count, 3)
                write()
                self.assertEqual(fsync.call_count, 3)
        self.assertEqual(summary, {"committed": True})
        self.assert_rolled_back()

    def test_missing_final_wrong_target_and_corrupt_journals_fail_safely(self):
        authority = ShopAdapterAuthority()
        self.assertTrue(authority.bind_bridge())
        call = authority.peer_call
        access = self.elevate(authority, call)
        cases = (
            (None, TARGET, "target"),
            (dict(version=1, phase="committed"), TARGET, "target"),
            (dict(version=1, phase="rolled_back"), TARGET, "target"),
            (self.pending(), f"SHOP-{uuid4().hex}", "target"),
            (b"{", TARGET, "storage"),
            (self.pending(version=2), TARGET, "storage"),
            (self.pending(phase="unknown"), TARGET, "storage"),
            (self.pending(bank_before="!"), TARGET, "storage"),
            (self.pending(work_before=b64encode(b"bad json").decode("ascii")), TARGET, "storage"),
            (self.pending(work_before=b64encode(b'{"profiles": NaN}').decode("ascii")), TARGET, "storage"),
            (self.pending(work_before=b64encode(b"null").decode("ascii")), TARGET, "storage"),
            (self.pending(work_before=None), TARGET, "storage"),
            (self.pending(transaction_id=None), TARGET, "storage"),
        )
        for index, (data, target, reason) in enumerate(cases):
            with self.subTest(case=index, reason=reason):
                if data is not None:
                    raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
                    self.journal.write_bytes(raw)
                before = self.store_state()
                if reason == "storage":
                    with self.assertRaises(ValueError), actions.prepare_work_shop_recover(target):
                        self.fail("Corrupt journal reached staging")
                    with self.assertLogs(control.__name__, level="ERROR"):
                        reply = call("execute_work_shop_recover", self.payload(access, target))
                else:
                    reply = call("execute_work_shop_recover", self.payload(access, target))
                self.assertEqual((reply["outcome"], reply["reason"]),
                                 ("failed" if reason == "storage" else "rejected", reason))
                self.assertEqual(self.store_state(), before)
                self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_cancellation_after_staging_discards_all_temp_files(self):
        self.journal.write_text(json.dumps(self.pending()), encoding="utf-8")
        before = self.store_state()
        for cancel in ("revoke", "logout", "disconnect"):
            with self.subTest(cancel=cancel):
                @contextmanager
                def prepare(target):
                    with actions.prepare_work_shop_recover(target) as staged:
                        self.assertTrue(staged[0])
                        self.assertEqual(len(list(self.root.glob("*.tmp"))), 3)
                        if cancel == "revoke":
                            self.assertTrue(authority.operator_work_shop_elevation(
                                self.vault_token, "work-shop-revoke", access["work_shop_elevation_id"],
                            ))
                        elif cancel == "logout":
                            call("logout", {"token": access["token"], "capability": control.STATUS_READ})
                        else:
                            authority.drop_bridge()
                        yield staged

                authority = ShopAdapterAuthority(prepare_work_shop_recover=prepare)
                self.assertTrue(authority.bind_bridge())
                call = authority.peer_call
                access = self.elevate(authority, call)
                reply = call("execute_work_shop_recover", self.payload(access))
                self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
                self.assertEqual(self.store_state(), before)
                self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_replace_failure_restores_precommit_bytes(self):
        self.journal.write_text(json.dumps(self.pending()), encoding="utf-8")
        before = {name: state[0] for name, state in self.store_state().items()}
        replace = os.replace
        for fail_path in (self.work, self.journal):
            with self.subTest(fail_path=fail_path.name):
                def fail_replace(stage, target):
                    if Path(target) == fail_path:
                        raise OSError("injected rename failure")
                    return replace(stage, target)

                summary = {}
                with patch.object(actions.os, "replace", side_effect=fail_replace):
                    with self.assertRaises(OSError), actions.prepare_work_shop_recover(TARGET, summary=summary) as staged:
                        self.assertTrue(staged[0])
                        staged[1]()
                self.assertEqual(summary, {"committed": False})
                self.assertEqual({name: state[0] for name, state in self.store_state().items()}, before)
                self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_websocket_loopback_releases_real_bank_and_work_locks_before_reply(self):
        self.journal.write_text(json.dumps(self.pending()), encoding="utf-8")
        authority = ShopAdapterAuthority()
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        sign_frame = ipc.sign_frame

        @contextmanager
        def trace_lock(path):
            name = Path(path).name
            with get_process_file_lock(path):
                events.append(("acquire", name))
                yield
            events.append(("release", name))

        def trace_frame(creds, kind, op, seq, nonce, body):
            if kind == "reply" and op == "execute_work_shop_recover":
                events.append(("reply", op))
            return sign_frame(creds, kind, op, seq, nonce, body)

        with (socket.socket() as listener,
              patch.object(actions, "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame)):
            listener.bind((ipc.HOST, 0))
            port = listener.getsockname()[1]
            listener.listen()
            app = FastAPI()
            ipc.BridgeServer(authority, credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()
            try:
                bridge = ipc.BridgeClient.connect(credentials, port=port, startup_timeout=5)
                try:
                    access = self.elevate(authority, bridge.call)
                    reply = bridge.execute_work_shop_recover(**self.payload(access, TRANSACTION_ID))
                    self.assertEqual(reply["outcome"], "succeeded")
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertEqual(events, [
            ("acquire", ".bank.lock"), ("acquire", ".work.lock"), ("release", ".work.lock"),
            ("release", ".bank.lock"), ("reply", "execute_work_shop_recover"),
        ])
        self.assert_rolled_back()

    def test_vault_wires_shop_request_mixin_and_adapter(self):
        vault_path = Path(__file__).resolve().parents[1] / "vault.py"
        tree = ast.parse(vault_path.read_text(encoding="utf-8"))
        factory = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == "create_paired_vault_app")
        imported = {alias.name for node in factory.body if isinstance(node, ast.ImportFrom)
                    and node.module == "control_plane_actions" for alias in node.names}
        self.assertTrue({"WorkShopRecoverRequests", "prepare_work_shop_recover"} <= imported)
        paired = next(node for node in factory.body if isinstance(node, ast.ClassDef)
                      and node.name == "PairedVaultAuthority")
        self.assertIn("WorkShopRecoverRequests", [base.id for base in paired.bases])
        constructor = next(node for node in ast.walk(factory) if isinstance(node, ast.Call)
                           and isinstance(node.func, ast.Name) and node.func.id == paired.name)
        keywords = {keyword.arg: keyword.value for keyword in constructor.keywords}
        self.assertEqual(keywords["prepare_work_shop_recover"].id, "prepare_work_shop_recover")


class WorkShopRecoverWebTests(_WorkShopStoreTestCase):
    def setUp(self):
        super().setUp()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.journal.write_text(json.dumps(self.pending()), encoding="utf-8")
        self.authority = ShopAdapterAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.gateway = web.ControlBrowser()
        self.inspect = stack.enter_context(patch.object(
            web, "collect_work_shop_journal_status", wraps=cp_status.collect_work_shop_journal_status,
        ))
        stack.enter_context(patch.object(web, "list_targets", return_value={"work": [], "bank": []}))

        app = FastAPI()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(app, 7860)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = app.state.control_plane_client = ipc.BridgeClient(credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        self.browser = stack.enter_context(TestClient(
            app, base_url="https://control.localhost:7860", client=("127.0.0.1", 12345),
            follow_redirects=False,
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
            vault_app, base_url="https://127.0.0.1:7861", client=("127.0.0.1", 12345),
            follow_redirects=False,
        ))
        self.vault.get("/")
        self.assertEqual(self.vault.post("/test-bind", headers={"Origin": ORIGIN}).status_code, 200)

    def issue(self, bundle=control.OPERATOR):
        call = self.authority.peer_call
        request = call("request", {"bundle": bundle})
        poll = {"request_id": request["request_id"]}
        if bundle == control.SOVEREIGN:
            public_id = call("poll", poll)["public_id"]
            self.assertTrue(self.authority.operator_action(self.vault_token, "approve", public_id))
        else:
            self.assertTrue(self.authority.approve(self.vault_token, request["request_id"], request["pairing_code"]))
        grant = call("poll", poll)["grant_id"]
        self.token = call("redeem", {"grant_id": grant})["token"]
        self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")

    @staticmethod
    def shop_card(response):
        return response.text.split('id="work-shop-recovery"', 1)[1].split("</article>", 1)[0]

    @staticmethod
    def form_fields(html):
        return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html))

    def request_access(self, data=None, **headers):
        if data is None:
            data = {"csrf": web._nonce(self.gateway.key, self.token, "request-work-shop-access")}
        return self.browser.post(web.WORK_SHOP_ACCESS_PATH, data=data, headers={"Origin": CONTROL_ORIGIN, **headers})

    def approve(self):
        html = self.vault.get(web.PANEL_PATH).text
        form = re.search(r'<form method="post" action="/control-access/work-shop-approve">(.*?)</form>', html, re.S)
        self.assertIsNotNone(form)
        fields = self.form_fields(form[1])
        response = self.vault.post(web.PANEL_PATH + "work-shop-approve", data=fields, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 303)
        return fields["request_id"]

    def elevate_shop(self):
        self.assertEqual(self.request_access().status_code, 303)
        return self.approve()

    def action_form(self, **fields):
        return {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": CAPABILITY,
            "target_id": TARGET,
            "idempotency_key": uuid4().hex,
            "confirmation": "confirmed",
            **fields,
        }

    def post_action(self, data=None, **headers):
        return self.browser.post(
            web.ACTIONS_PATH, data=self.action_form() if data is None else data,
            headers={"Origin": CONTROL_ORIGIN, **headers},
        )

    def assert_denied(self, response, *, status=403, clear_cookie=False):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        if clear_cookie:
            self.assertIn("Max-Age=0", response.headers["set-cookie"])
            self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        else:
            self.assertNotIn("set-cookie", response.headers)

    def test_cross_role_inactive_and_pending_are_denied_without_inspection(self):
        before = self.store_state()
        for bundle in (control.OBSERVER, control.SOVEREIGN, control.OPERATOR):
            with self.subTest(bundle=bundle):
                self.issue(bundle)
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                self.assertEqual('id="work-shop-recovery"' in page.text, bundle == control.OPERATOR)
                self.assertEqual('id="work-shop-details"' in page.text, bundle == control.OPERATOR)
                self.assert_denied(self.post_action())
                if bundle == control.OPERATOR:
                    self.assertIn("Minta Akses Pemulihan Jurnal Shop", self.shop_card(page))
                    self.assertEqual(self.request_access().status_code, 303)
                    self.assert_denied(self.post_action())
                    self.assertIn("Vault 7861", self.shop_card(self.browser.get(web.CONTROL_PATH)))
                else:
                    self.assert_denied(self.request_access())
        self.inspect.assert_not_called()
        self.assertEqual(self.store_state(), before)

    def test_host_origin_csrf_confirmation_and_form_validation(self):
        self.issue()
        before = self.store_state()
        request_csrf = web._nonce(self.gateway.key, self.token, "request-work-shop-access")
        invalid_headers = ({"Host": "localhost:7860"}, {"Origin": "http://localhost:7860"})
        for headers in invalid_headers:
            with self.subTest(headers=headers):
                self.assertEqual(self.request_access(**headers).status_code, 403)
        for data in ({"csrf": request_csrf, "extra": "1"}, {"csrf": self.action_form()["csrf"]}, {}):
            self.assert_denied(self.request_access(data))
        self.assertEqual(self.authority.peer_call(
            "check_work_shop_elevation", {"token": self.token},
        )["work_shop_elevation"], {"state": "inactive"})
        self.elevate_shop()
        for headers in invalid_headers:
            with self.subTest(headers=headers):
                self.assertEqual(self.post_action(**headers).status_code, 403)
        self.assert_denied(self.post_action(self.action_form(csrf=request_csrf)))
        self.assert_denied(self.post_action(self.action_form(confirmation="Confirmed")), status=400)
        form = self.action_form()
        del form["confirmation"]
        self.assert_denied(self.post_action(form), status=400)
        for invalid in ({"target_id": "alice"}, {"target_id": "SHOP-" + "A" * 32},
                        {"idempotency_key": "invalid"}, {"extra": "1"}):
            self.assert_denied(self.post_action(self.action_form(**invalid)), status=400)
        self.inspect.assert_not_called()
        self.assertEqual(self.store_state(), before)

    def test_full_flow_through_vault_panel_rollback_and_conflict(self):
        self.issue()
        inactive = self.shop_card(self.browser.get(web.CONTROL_PATH))
        self.assertEqual(self.request_access(self.form_fields(inactive)).status_code, 303)
        pending = self.shop_card(self.browser.get(web.CONTROL_PATH))
        self.assertIn("Vault 7861", pending)
        self.assertIn(self.approve(), pending)
        self.inspect.assert_not_called()

        page = self.browser.get(web.CONTROL_PATH)
        card = self.shop_card(page)
        self.assertLess(page.text.index('id="work-sessions"'), page.text.index('id="work-shop-recovery"'))
        self.assertIn("Aksi Reversibel", page.text)
        self.assertIn("Sesi Aktif Pekerja", page.text)
        self.assertIn("Pending (Dapat Dipulihkan)", card)
        self.assertRegex(card, r'data-elevation-seconds="work-shop" data-elevation-format="mmss"')
        self.assertRegex(page.text, r'id="work-shop-details"[^>]*><div class="impact-callout impact-danger"')
        self.assertIn("data-work-shop-confirm required", page.text)
        journal = self.pending()
        for secret in (journal["bank_before"], journal["work_before"],
                       "private_worker", "219998877665", "WRKS-private-token", TRANSACTION_ID):
            self.assertNotIn(secret, card)
        self.inspect.assert_called_once_with()
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        csp = page.headers["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn(b64encode(sha256(web._DASHBOARD_SCRIPT.encode()).digest()).decode(), csp)

        form = self.form_fields(card)
        form["confirmation"] = "confirmed"
        response = self.post_action(form)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["outcome"], "succeeded")
        self.assert_rolled_back()
        self.assertEqual(self.post_action(form).json(), response.json())
        self.assert_denied(self.post_action(dict(form, target_id=TRANSACTION_ID)), status=409)
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertIn('id="tab-work"', fragment.text)
        self.assertIn("Rolled Back", self.shop_card(fragment))
        self.assertNotIn("data-work-shop-action", self.shop_card(fragment))

    def test_unavailable_and_all_nonrecoverable_statuses(self):
        self.issue()
        self.elevate_shop()
        with patch.object(web, "collect_work_shop_journal_status", return_value=None):
            self.assertIn("Tidak tersedia.", self.shop_card(self.browser.get(web.CONTROL_PATH)))
        self.journal.unlink()
        cases = (
            (None, "Tidak Ada"),
            (json.dumps(self.pending(phase="committed")), "Committed"),
            (json.dumps(self.pending(phase="rolled_back")), "Rolled Back"),
            ("{", "Korup / Perlu Cek Manual"),
            (json.dumps(self.pending(work_before="!")), "Korup / Perlu Cek Manual"),
        )
        for raw, label in cases:
            with self.subTest(label=label):
                if raw is not None:
                    self.journal.write_text(raw, encoding="utf-8")
                card = self.shop_card(self.browser.get(web.CONTROL_PATH))
                self.assertIn(label, card)
                self.assertIn('disabled>Rollback Jurnal Pending', card)
                self.assertNotIn("data-work-shop-action", card)

    def test_rechecks_elevation_after_inspection_and_discards_snapshot(self):
        self.issue()
        self.elevate_shop()

        def revoke_during_read():
            result = cp_status.collect_work_shop_journal_status()
            self.assertTrue(self.authority.peer_call("revoke_work_shop_elevation", {"token": self.token})["ok"])
            return result

        self.inspect.side_effect = revoke_during_read
        card = self.shop_card(self.browser.get(web.CONTROL_PATH))
        self.assertIn("Minta Akses Pemulihan Jurnal Shop", card)
        self.assertNotIn("Pending (Dapat Dipulihkan)", card)
        self.inspect.assert_called_once_with()
        self.assert_denied(self.post_action())

    def test_session_vault_and_ipc_loss_after_staging_cancel_and_clear_cookie(self):
        before = self.store_state()
        for reason in ("session", "vault", "ipc"):
            with self.subTest(reason=reason):
                self.issue()
                self.elevate_shop()

                @contextmanager
                def prepare(target):
                    with actions.prepare_work_shop_recover(target) as staged:
                        self.assertTrue(staged[0])
                        self.assertEqual(len(list(self.root.glob("*.tmp"))), 3)
                        if reason == "session":
                            self.authority.peer_call("logout", {"token": self.token, "capability": control.STATUS_READ})
                        elif reason == "vault":
                            self.authority.lock_vault(self.vault_token)
                        else:
                            self.authority.drop_bridge()
                        yield staged

                self.authority._prepare_work_shop_recover = prepare
                self.assert_denied(self.post_action(), clear_cookie=True)
                self.assertEqual(self.store_state(), before)
                self.assertEqual(list(self.root.glob("*.tmp")), [])
                if reason == "vault":
                    with dev_vault._vault_lock:
                        self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
                    self.assertEqual(self.vault.post("/test-bind", headers={"Origin": ORIGIN}).status_code, 200)
        self.inspect.assert_not_called()

    def test_unavailable_ipc_clears_session_cookie(self):
        self.issue()
        self.elevate_shop()
        before = self.store_state()
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        self.assert_denied(self.post_action(), clear_cookie=True)
        self.assertEqual(self.store_state(), before)
        self.inspect.assert_not_called()
