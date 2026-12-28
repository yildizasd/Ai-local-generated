"""Tahap 4A–4C Work Coin authority, storage, IPC, and browser tests."""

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
import control_plane_status as status
import control_plane_web as web
import dev_vault
from file_lock import get_process_file_lock, write_json_atomic


CAPABILITY = "work.coin.adjust"
TARGET = "private-worker"
REASON = "Koreksi saldo pekerja"
AMOUNT = 3141592653589
ORIGIN = "http://127.0.0.1:7861"
CONTROL_ORIGIN = "http://control.localhost:7860"


class WorkCoinTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-coin-")))
        self.audit = self.root / "dev_vault_audit.jsonl"
        self.marker = self.root / "commit.json"
        self.stage = self.root / "commit.tmp"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        self.preparer = Mock(side_effect=self.prepare)
        self.after_stage = Mock()
        self.events = []
        self.start_authority()

    def start_authority(self):
        with dev_vault._vault_lock:
            dev_vault._vault_sessions.clear()
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        self.authority = control.ControlAuthority(prepare_work_coin_adjust=self.preparer)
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
    def prepare(self, target, direction, amount, reason):
        if target != TARGET:
            yield False, None
            return
        # Stage a synthetic change under the Work lock.
        with get_process_file_lock(str(self.root / ".work.lock")):
            self.events.append("lock")
            try:
                write_json_atomic(str(self.stage), {"direction": direction, "amount": amount})
                self.after_stage()
                yield True, lambda: os.replace(self.stage, self.marker)
            finally:
                self.stage.unlink(missing_ok=True)
        self.events.append("unlock")

    @staticmethod
    def deadline():
        return control.monotonic() + control.ACTION_COMMIT_SECONDS

    def request(self, token=None):
        return self.call("request_work_coin_elevation", {
            "token": token or self.token, "commit_deadline": self.deadline(),
        })

    def status(self, token=None):
        return self.call("check_work_coin_elevation", {"token": token or self.token})["work_coin_elevation"]

    def decide(self, action, public_id):
        return self.authority.operator_work_coin_elevation(self.vault_token, f"work-coin-{action}", public_id)

    def authorize(self, token=None, capability=CAPABILITY):
        return self.call("authorize_action", {"token": token or self.token, "capability": capability})

    def elevate(self):
        self.assertEqual(self.request(), {"ok": True})
        public_id = self.status()["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(), {
            "ok": True, "vault_epoch": self.authority.vault_epoch, "work_coin_elevation_id": public_id,
        })
        return public_id

    def execute(self, public_id, **fields):
        return self.call("execute_work_coin_adjust", {
            "token": self.token, "vault_epoch": self.authority.vault_epoch,
            "work_coin_elevation_id": public_id, "target_id": TARGET, "direction": "credit",
            "amount_coin": AMOUNT, "reason": REASON, "idempotency_key": uuid4().hex,
            "commit_deadline": self.deadline(), **fields,
        })

    def test_elevation_is_operator_only_and_separate_from_other_approvals(self):
        self.assertEqual(self.authorize(), {"ok": False, "session_active": True})
        self.assertEqual(self.execute(uuid4().hex), {"ok": False})
        other_elevations = (
            ("app", "app", "app_elevations", self.authority.operator_app_elevation, None),
            ("billing", "billing", "billing_elevations", self.authority.operator_billing_elevation, None),
            ("app_override", "override", "override_elevations", self.authority.operator_app_override_elevation,
             control.APP_CREDIT_OVERRIDE),
            ("app_override", "override", "override_elevations", self.authority.operator_app_override_elevation,
             control.APP_SUBSCRIPTION_OVERRIDE),
            ("bank_session", "bank-session", "bank_session_elevations",
             self.authority.operator_bank_session_elevation, None),
            ("bank_payment", "bank-payment", "bank_payment_elevations",
             self.authority.operator_bank_payment_elevation, None),
            ("bank_balance", "bank-balance", "bank_balance_elevations",
             self.authority.operator_bank_balance_elevation, None),
            ("work_session", "work-session", "work_session_elevations",
             self.authority.operator_work_session_elevation, None),
            ("work_shop", "work-shop", "work_shop_elevations", self.authority.operator_work_shop_elevation, None),
        )
        for operation, prefix, panel_field, decide, capability in other_elevations:
            with self.subTest(operation=operation, capability=capability):
                body = {"token": self.token, "commit_deadline": self.deadline()}
                if capability:
                    body["capability"] = capability
                self.assertTrue(self.call(f"request_{operation}_elevation", body)["ok"])
                entries = self.authority.operator_panel(self.vault_token)[panel_field]
                [pending] = [entry for entry in entries if entry["state"] == "pending"]
                public_id = pending["public_id"]
                self.assertTrue(decide(self.vault_token, f"{prefix}-approve", public_id))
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
            self.assertFalse(self.execute(public_id, token=token)["ok"])
            for operation in ("check_work_coin_elevation", "revoke_work_coin_elevation"):
                self.assertFalse(self.call(operation, {"token": token})["ok"])
        self.assertTrue(self.call("revoke_work_coin_elevation", {"token": self.token})["ok"])
        for capability in (control.WORK_SESSION_REVOKE, control.WORK_SHOP_RECOVER, control.BANK_BALANCE_ADJUST):
            self.assertTrue(self.authorize(capability=capability)["ok"])
        self.preparer.assert_not_called()

    def test_pending_and_active_ttl_with_session_and_vault_caps(self):
        now = control.monotonic()
        self.assertEqual(dev_vault.AUTO_LOCK_SECONDS, 600)
        with patch.object(control, "monotonic", return_value=now) as clock:
            self.assertTrue(self.request()["ok"])
            pending = self.status()
            self.assertEqual((pending["state"], pending["remaining_seconds"]), ("pending", 300))
            self.assertFalse(self.execute(pending["public_id"])["ok"])
            clock.return_value = now + 300
            self.assertFalse(self.decide("approve", pending["public_id"]))
            self.assertEqual(self.status(), {"state": "inactive"})

            self.assertTrue(self.request()["ok"])
            public_id = self.status()["public_id"]
            clock.return_value += 60
            self.assertTrue(self.decide("approve", public_id))
            self.assertEqual(self.status()["remaining_seconds"], 120)
            clock.return_value += 120
            self.assertFalse(self.execute(public_id)["ok"])
            self.assertEqual(self.status(), {"state": "inactive"})

            clock.return_value = now
            with dev_vault._vault_lock:
                dev_vault._vault_sessions[self.vault_token]["last_activity"] = now - 600 + 25
            self.elevate()
            self.assertEqual(self.status()["remaining_seconds"], 25)
            self.assertTrue(self.call("revoke_work_coin_elevation", {"token": self.token})["ok"])
            self.authority._sessions[self.session_id].deadline = now + 9
            self.elevate()
            self.assertEqual(self.status()["remaining_seconds"], 9)
            clock.return_value += 9
            self.authority.expire()
            self.assertFalse(self.authority._work_coin_elevations)

    def test_final_live_check_cancels_staged_write(self):
        def reapprove():
            self.assertTrue(self.decide("revoke", public_id))
            self.assertNotEqual(self.elevate(), public_id)

        for end in ("reapprove", "logout", "revoke_session", "epoch", "lock", "disconnect", "deadline"):
            with self.subTest(end=end):
                self.start_authority()
                with patch.object(control, "monotonic", return_value=control.monotonic()) as clock:
                    public_id = self.elevate()
                    self.after_stage.side_effect = {
                        "reapprove": reapprove,
                        "logout": lambda: self.call("logout", {"token": self.token, "capability": control.STATUS_READ}),
                        "revoke_session": lambda: self.authority.revoke(self.vault_token, self.session_id),
                        "epoch": lambda: setattr(self.authority, "vault_epoch", self.authority.vault_epoch + 1),
                        "lock": lambda: self.authority.lock_vault(self.vault_token),
                        "disconnect": self.authority.mark_bridge_lost,
                        "deadline": lambda: setattr(clock, "return_value", clock.return_value + 1),
                    }[end]
                    reply = self.execute(public_id)
                self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
                self.assertFalse(self.marker.exists())
                self.assertFalse(self.stage.exists())
                if end not in ("reapprove", "deadline"):
                    self.assertFalse(self.authority._work_coin_elevations)

    def test_audit_start_is_required_and_precedes_staging_live_check(self):
        public_id = self.elevate()
        record = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(REASON)
            return record(event, *args)

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start):
            with self.assertLogs(control.__name__, level="ERROR") as logs:
                reply = self.execute(public_id)
        self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
        self.assertNotIn(REASON, "\n".join(logs.output))
        self.preparer.assert_not_called()

        def revoke_after_start(event, *args):
            record(event, *args)
            if event == "execute_start":
                worker = Thread(target=lambda: self.call("revoke_work_coin_elevation", {"token": self.token}))
                worker.start()
                worker.join(1)
                self.assertFalse(worker.is_alive(), "Initial audit held an authority or Vault lock")

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_after_start):
            self.assertEqual(self.execute(public_id)["reason"], "denied")
        self.preparer.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_execute_validates_all_fields_and_requires_atomic_adapter(self):
        public_id = self.elevate()
        invalid = (
            {"amount_coin": True}, {"amount_coin": 1.0}, {"amount_coin": "1"},
            {"amount_coin": 0}, {"amount_coin": -1}, {"amount_coin": 1 << 53},
            {"reason": False}, {"reason": " "}, {"reason": "x" * 201}, {"reason": "line\nbreak"},
            {"direction": "Credit"}, {"direction": ["credit"]}, {"direction": "other"},
            {"target_id": ["worker"]}, {"target_id": "../worker"}, {"vault_epoch": True},
            {"work_coin_elevation_id": ""}, {"idempotency_key": "bad"},
            {"commit_deadline": 1}, {"commit_deadline": self.deadline() + 10},
            {"capability": CAPABILITY}, {"amount_rp": 1},
        )
        for fields in invalid:
            with self.subTest(fields=fields):
                self.assertEqual(self.execute(public_id, **fields), {"ok": False})
        self.assertEqual(self.call("execute_work_coin_adjust", {"token": self.token}), {"ok": False})
        self.preparer.assert_not_called()
        self.assertEqual(self.execute(public_id, target_id="unknown-worker")["reason"], "target")
        for amount, reason in ((1, "é"), ((1 << 53) - 1, "x" * 200)):
            self.assertTrue(self.execute(public_id, direction="debit", amount_coin=amount, reason=f" {reason} ")["ok"])
            self.preparer.assert_called_with(TARGET, "debit", amount, reason)
        self.marker.unlink()
        for preparer in (None, lambda *_: self.unwritable()):
            with self.subTest(preparer=preparer):
                self.authority._prepare_work_coin_adjust = preparer
                with self.assertLogs(control.__name__, level="ERROR"):
                    reply = self.execute(public_id)
                self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
                self.assertFalse(self.marker.exists())

    @contextmanager
    def unwritable(self):
        yield True, None

    def test_idempotency_conflicts_pending_and_cross_action_budget(self):
        public_id, key = self.elevate(), uuid4().hex
        conflicts = []
        self.after_stage.side_effect = lambda: conflicts.append(self.execute(public_id, idempotency_key=key))
        reply = self.execute(public_id, idempotency_key=key)
        self.assertTrue(reply["ok"])
        self.assertEqual(conflicts, [{"ok": False, "reason": "conflict"}])
        self.assertEqual(self.execute(public_id, idempotency_key=key, reason=f" {REASON} "), reply)
        for fields in ({"target_id": "other-worker"}, {"direction": "debit"}, {"amount_coin": 2}, {"reason": "Berbeda"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.execute(public_id, idempotency_key=key, **fields)["reason"], "conflict")
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.WORK_SUSPEND, "vault_epoch": self.authority.vault_epoch,
            "target_id": TARGET, "idempotency_key": key, "commit_deadline": self.deadline(),
        })["reason"], "conflict")
        self.preparer.assert_called_once_with(TARGET, "credit", AMOUNT, REASON)
        executions = self.authority._executions[self.session_id]
        self.assertEqual(executions[key].value, ("credit", AMOUNT, sha256(REASON.encode()).hexdigest()))
        self.assertNotIn(REASON, repr(vars(executions[key])))
        self.assertEqual(control.MAX_SESSION_EXECUTIONS, 128)
        for _ in range(127):
            other = uuid4().hex
            executions[other] = control.Execution(other, TARGET, control.WORK_SUSPEND, 0, outcome="succeeded")
        self.assertEqual(self.execute(public_id)["reason"], "limit")
        self.assertEqual(self.execute(public_id, idempotency_key=key), reply)

    def test_audit_allowlist_and_redaction(self):
        public_id, key = self.elevate(), uuid4().hex
        reply = self.execute(public_id, idempotency_key=key)
        self.assertTrue(reply["ok"])
        self.assertTrue(self.decide("revoke", public_id))
        raw = self.audit.read_text(encoding="utf-8")
        entries = [json.loads(line) for line in raw.splitlines()]
        entries = [entry for entry in entries if entry["details"]["capability"] == CAPABILITY]
        expected = (
            ("CONTROL_WORK_COIN_ELEVATION_REQUEST", "requested", public_id),
            ("CONTROL_WORK_COIN_ELEVATION_APPROVE", "approved", public_id),
            ("CONTROL_EXECUTE_START", "started", reply["execution_id"]),
            ("CONTROL_EXECUTE", "succeeded", reply["execution_id"]),
            ("CONTROL_WORK_COIN_ELEVATION_END", "revoked", public_id),
        )
        self.assertEqual(len(entries), len(expected))
        for entry, (event, outcome, correlation_id) in zip(entries, expected):
            self.assertEqual(entry["action"], event)
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"], {
                "outcome": outcome, "capability": CAPABILITY, "correlation_id": correlation_id,
            })
            self.assertEqual(UUID(correlation_id).version, 4)
        for private in (self.token, self.vault_token, self.session_id, key, TARGET, REASON, str(AMOUNT), '"credit"'):
            self.assertNotIn(private, raw)
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit(
                "work_coin_elevation_approve", "approved", control.WORK_SHOP_RECOVER, uuid4(),
            )
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("approve", "approved", CAPABILITY, uuid4())
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("execute", "succeeded", CAPABILITY, UUID(int=0))

    def test_dev_vault_import_isolation(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        modules.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {"auth", "bank_service", "billing", "settings_store", "credit_system", "generator", "ui",
                     "bank_portal", "work_portal", "work_service", "shop_service", "main", "vault"}
        self.assertFalse(modules & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in modules if name))

    def test_vault_panel_countdown_and_origin_csrf_protected_decisions(self):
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
        for operation in ("app", "bank_balance"):
            self.assertTrue(self.call(f"request_{operation}_elevation", {
                "token": self.token, "commit_deadline": self.deadline(),
            })["ok"])
        [balance] = self.authority.operator_panel(self.vault_token)["bank_balance_elevations"]
        self.assertTrue(self.authority.operator_bank_balance_elevation(
            self.vault_token, "bank-balance-approve", balance["public_id"],
        ))
        headers = {"Origin": ORIGIN}
        card_pattern = (r'<li class="entry work-coin-card" data-elevation="work-coin"[^>]*>'
                        r'.*?(?:</div>|</form>)</li>')
        with TestClient(app, base_url=ORIGIN.replace("http:", "https:"), follow_redirects=False,
                        client=("127.0.0.1", 12345)) as vault:
            vault.get("/")
            vault.post("/test-bind", headers=headers)
            panel = vault.get(web.PANEL_PATH)
            self.assertEqual(panel.status_code, 200)
            queue = panel.text.split('id="approval-queue"', 1)[1].split("</section>", 1)[0]
            active_elevations = panel.text.split('id="active-elevations"', 1)[1].split("</section>", 1)[0]
            catalog = panel.text.split('id="elevation-catalog"', 1)[1].split("</main>", 1)[0]
            self.assertIn("2 tertunda", panel.text)
            self.assertNotIn('id="approval-picker"', panel.text)
            self.assertEqual(re.findall(r'data-elevation="([^"]+)"', queue), ["app", "work-coin"])
            self.assertIn('data-elevation="bank-balance"', active_elevations)
            self.assertEqual(catalog.count('class="card '), 9)
            self.assertEqual(catalog.count('<details class="impact-details">'), 6)
            self.assertNotRegex(catalog, r"<details[^>]*\bopen\b")
            self.assertEqual(catalog.count("data-queue-link"), 2)
            self.assertIn(f'href="#request-{public_id}" data-queue-link', catalog)
            self.assertNotIn("Peringatan perubahan suplai Celeste Coin", catalog)
            self.assertNotIn('<form method="post"', catalog)
            card = re.search(card_pattern, queue, re.S)[0]
            for content in ("Elevasi Penyesuaian Celeste Coin /work", CAPABILITY, "celeste_coin", "suplai",
                            "<svg", "data-remaining=", public_id, "Setujui", "Tolak"):
                self.assertIn(content, card)
            self.assertRegex(card, r'class="countdown[^"]*">0[45]:[0-5][0-9]')
            self.assertIn('max="300"', card)
            self.assertNotIn("<script src=", panel.text)
            script = re.search(r"<script>(.*?)</script>", panel.text, re.S)[1]
            script_hash = b64encode(sha256(script.encode()).digest()).decode("ascii")
            self.assertIn(f"script-src 'sha256-{script_hash}'", panel.headers["Content-Security-Policy"])
            self.assertIn("padStart(2, '0')", script)
            self.assertIn("connect-src 'self'", panel.headers["Content-Security-Policy"])
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', card)[1]
            form = {"csrf": csrf, "request_id": public_id}
            approval = web.PANEL_PATH + "work-coin-approve"
            for data, origin in ((form, {}), (form, {"Origin": "http://localhost:7861"}),
                                 ({"request_id": public_id}, headers), ({**form, "extra": "x"}, headers)):
                self.assertEqual(vault.post(approval, data=data, headers=origin).status_code, 403)
            self.assertEqual(self.status()["state"], "pending")
            self.assertEqual(vault.post(approval, data=form, headers=headers).status_code, 303)
            active = re.search(card_pattern, vault.get(web.PANEL_PATH).text, re.S)[0]
            self.assertIn("Cabut Elevasi Penyesuaian Celeste Coin", active)
            self.assertRegex(active, r'class="countdown[^"]*">0[12]:[0-5][0-9]')
            self.assertIn('max="120"', active)
            self.assertTrue(self.authorize()["ok"])
            self.assertEqual(vault.post(web.PANEL_PATH + "work-coin-revoke", data=form, headers=headers).status_code, 303)
            self.assertFalse(self.authorize()["ok"])
            self.assertTrue(self.request()["ok"])
            form["request_id"] = self.status()["public_id"]
            self.assertEqual(vault.post(web.PANEL_PATH + "work-coin-reject", data=form, headers=headers).status_code, 303)
            self.assertEqual(self.status(), {"state": "inactive"})

    def test_websocket_loopback_clamps_deadlines_and_replies_after_unlock(self):
        self.authority = control.ControlAuthority(prepare_work_coin_adjust=self.preparer)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        limits = {}
        sign = ipc.sign_frame

        def trace(creds, kind, op, seq, nonce, body):
            if kind == "request" and op in ("request_work_coin_elevation", "execute_work_coin_adjust"):
                limits.setdefault(op, body["commit_deadline"] - ipc.monotonic())
            if kind == "reply" and op == "execute_work_coin_adjust":
                self.events.append("reply")
            return sign(creds, kind, op, seq, nonce, body)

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
                    future = self.deadline() + 60
                    self.assertTrue(bridge.request_work_coin_elevation(token=self.token, commit_deadline=future)["ok"])
                    self.assertFalse(bridge.allows(self.token, CAPABILITY))
                    pending = bridge.check_work_coin_elevation(token=self.token)["work_coin_elevation"]
                    self.assertEqual(pending["state"], "pending")
                    self.assertTrue(self.decide("approve", pending["public_id"]))
                    self.assertTrue(bridge.allows(self.token, CAPABILITY))
                    access = self.authorize()
                    bridge._timeout = 0.875
                    reply = bridge.execute_work_coin_adjust(
                        token=self.token, vault_epoch=access["vault_epoch"],
                        work_coin_elevation_id=access["work_coin_elevation_id"], target_id=TARGET,
                        direction="credit", amount_coin=3, reason=REASON, idempotency_key=uuid4().hex,
                        commit_deadline=future,
                    )
                    self.assertTrue(reply["ok"])
                    self.assertTrue(bridge.revoke_work_coin_elevation(token=self.token)["ok"])
                    self.assertFalse(bridge.allows(self.token, CAPABILITY))
                    self.elevate()
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertFalse(self.authority._work_coin_elevations)
        self.assertEqual(self.events, ["lock", "unlock", "reply"])
        self.assertEqual(json.loads(self.marker.read_bytes()), {"direction": "credit", "amount": 3})
        self.assertTrue(0 < limits["request_work_coin_elevation"] <= 1)
        self.assertTrue(0 < limits["execute_work_coin_adjust"] <= 0.875)


class _WorkCoinStoreTestCase(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-coin-adapter-")))
        self.work = self.root / "work_profiles.json"
        self.bank = self.root / "bank_ledger.json"
        self.sessions = self.root / "work_sessions.json"
        self.journal = self.root / ".shop_transaction.json"
        self.bank.write_bytes(b'{"accounts": {}}\n')
        self.sessions.write_bytes(b'{"sessions": {}}\n')
        self.store = {
            "version": 1, "stats": {"total_reward_coin": 7}, "audit_log": [],
            "profiles": {
                TARGET: {"bank_username": TARGET, "celeste_coin": 12, "last_seen": "2026-01-01T12:10:00"},
                "another-worker": {"celeste_coin": 5, "suspended": True},
            },
        }
        self.write_profiles(self.store)
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.root / "audit.jsonl"), _vault_sessions={},
            WORK_PROFILES_PATH=str(self.work), BANK_LEDGER_PATH=str(self.bank),
        ))
        stack.enter_context(patch.object(status, "DATA_FOLDER", str(self.root)))

    def write_profiles(self, store):
        self.work.write_text(json.dumps(store, indent=2), encoding="utf-8")

    def snapshots(self, *paths):
        return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths if path.exists()}

    def assert_no_stages(self):
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def new_authority(self, prepare=actions.prepare_work_coin_adjust):
        class PairedAuthority(actions.WorkCoinAdjustRequests, control.ControlAuthority):
            pass

        with dev_vault._vault_lock:
            dev_vault._vault_sessions.clear()
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        return PairedAuthority(prepare_work_coin_adjust=prepare)

    def elevate(self, authority, call):
        request = call("request", {"bundle": control.OPERATOR})
        request_id = request["request_id"]
        self.assertTrue(authority.approve(self.vault_token, request_id, request["pairing_code"]))
        grant = call("poll", {"request_id": request_id})["grant_id"]
        token = call("redeem", {"grant_id": grant})["token"]
        self.assertTrue(call("request_work_coin_elevation", {
            "token": token, "commit_deadline": WorkCoinTests.deadline(),
        })["ok"])
        elevation = call("check_work_coin_elevation", {"token": token})["work_coin_elevation"]
        self.assertTrue(authority.operator_work_coin_elevation(
            self.vault_token, "work-coin-approve", elevation["public_id"],
        ))
        return {"token": token, "vault_epoch": authority.vault_epoch, "work_coin_elevation_id": elevation["public_id"]}

    def local_access(self, authority):
        self.assertTrue(authority.bind_bridge())
        call = authority.peer_call
        return call, self.elevate(authority, call)

    @staticmethod
    def payload(access, **fields):
        return {
            **access, "target_id": TARGET, "direction": "credit", "amount_coin": 3, "reason": REASON,
            "idempotency_key": uuid4().hex, "commit_deadline": WorkCoinTests.deadline(), **fields,
        }

    def pending_journal(self):
        return {
            "version": 1, "phase": "pending", "transaction_id": "SHOP-journal",
            "bank_before": b64encode(b'{"rollback_bank":true}').decode(),
            "work_before": b64encode(b'{"rollback_work":true}').decode(),
        }


class WorkCoinAdjustAdapterTests(_WorkCoinStoreTestCase):
    def test_read_only_inspection_returns_allowlist_and_counts_only_valid_coin(self):
        private = {
            key: f"private-{key}" for key in (
                "account_number", "holder_name", "suspend_reason", "inbox_messages", "inbox_read_ids",
                "active_challenges", "audit_log", "token", "password", "password_hash",
            )
        }
        self.store["profiles"][TARGET].update(private)
        for name, value in (("boolean", True), ("float", 1.0), ("negative", -1), ("string", "3"), ("zero", 0)):
            self.store["profiles"][name] = {"celeste_coin": value}
        self.store["profiles"]["missing"] = {}
        self.write_profiles(self.store)
        for raw, pending in (
            (None, False), (json.dumps(self.pending_journal()).encode(), True), (b"{", True),
            (b'{"version":1,"phase":"unknown"}', True), (b'{"version":true,"phase":"committed"}', True),
            (b'{"version":1,"phase":"committed"}', False), (b'{"version":1,"phase":"rolled_back"}', False),
        ):
            with self.subTest(journal=raw):
                if raw is not None:
                    self.journal.write_bytes(raw)
                paths = (self.work, self.bank, self.sessions, self.journal)
                original = self.snapshots(*paths)
                self.assertEqual(status.collect_work_coin_targets(), {
                    "targets": [
                        {"username": name, "suspended": name == "another-worker", "celeste_coin": balance}
                        for name, balance in (
                            ("another-worker", 5), ("boolean", None), ("float", None), ("missing", None),
                            ("negative", None), (TARGET, 12), ("string", None), ("zero", 0),
                        )
                    ],
                    "total_coin": 17, "shop_journal_pending": pending,
                })
                self.assertEqual(self.snapshots(*paths), original)
                self.assertFalse(list(self.root.glob("*.lock")))
                self.assert_no_stages()

    def test_inspection_returns_none_for_missing_or_malformed_profiles(self):
        self.work.unlink()
        self.assertIsNone(status.collect_work_coin_targets())
        for raw in (b"{", b"[]", b"{}", b'{"profiles":[]}', b'{"profiles":{"worker":[]}}',
                    b'{"profiles":{"invalid worker":{}}}', b'{"profiles":{"worker":{"suspended":"true"}}}'):
            with self.subTest(raw=raw):
                self.work.write_bytes(raw)
                original = self.snapshots(self.work)
                self.assertIsNone(status.collect_work_coin_targets())
                self.assertEqual(self.snapshots(self.work), original)

    def test_credit_stages_synced_profiles_and_commits_portal_activity_and_private_inbox(self):
        self.journal.write_bytes(b'{"version":1,"phase":"committed"}')
        side_stores = self.snapshots(self.bank, self.sessions, self.journal)
        original = self.snapshots(self.work)
        with (patch.object(os, "fsync", wraps=os.fsync) as sync,
              patch.object(os, "replace", wraps=os.replace) as replace,
              actions.prepare_work_coin_adjust(TARGET, "credit", 100_000, f" {REASON} ") as (found, write)):
            self.assertTrue(found)
            sync.assert_called_once()
            replace.assert_not_called()
            stage, = self.root.glob("*.tmp")
            self.assertRegex(stage.name, rf"^work_profiles\.json\.{os.getpid()}\.[0-9a-f]+\.tmp$")
            self.assertEqual(self.snapshots(self.work), original)
            staged_bytes = stage.read_bytes()
            write()
            replace.assert_called_once_with(stage, self.work)
        self.assertEqual(self.work.read_bytes(), staged_bytes)
        updated = json.loads(staged_bytes)
        profile = updated["profiles"][TARGET]
        self.assertEqual(profile["celeste_coin"], 100_012)
        self.assertEqual(profile["last_seen"], self.store["profiles"][TARGET]["last_seen"])
        self.assertEqual(updated["profiles"]["another-worker"], self.store["profiles"]["another-worker"])
        self.assertEqual(updated["stats"], self.store["stats"])
        entry, = profile["recent_activity"]
        self.assertEqual(entry, {
            "time": entry["time"], "category": "admin_adjust", "title": "Penyesuaian saldo oleh admin",
            "net_coin": 100_000, "xp": 0, "admin_username": "Control Plane", "reason": REASON,
            "balance_before_coin": 12, "balance_after_coin": 100_012,
        })
        self.assertEqual(updated["audit_log"], [{**entry, "worker": TARGET}])
        message, = profile["inbox_messages"]
        self.assertEqual(message, {
            "id": message["id"], "created_at": message["created_at"], "target_type": "private",
            "target_username": TARGET, "title": "Penyesuaian Saldo Celeste Coin",
            "body": f"+100.000 Coin\nAlasan: {REASON}\nSaldo: 12 → 100.012 Coin",
            "category": "coin_adjust", "sender_admin": "Control Plane",
        })
        self.assertEqual(self.snapshots(self.bank, self.sessions, self.journal), side_stores)
        self.assert_no_stages()

    def test_debit_reaches_zero_and_insufficient_balance_or_missing_worker_is_rejected(self):
        self.journal.write_bytes(b'{"version":1,"phase":"rolled_back"}')
        side_stores = self.snapshots(self.bank, self.sessions, self.journal)
        call, access = self.local_access(self.new_authority())
        for target, amount in ((TARGET, 13), ("missing-worker", 1)):
            original = self.snapshots(self.work)
            reply = call("execute_work_coin_adjust", self.payload(
                access, direction="debit", amount_coin=amount, target_id=target,
            ))
            self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "target"))
            self.assertEqual(self.snapshots(self.work), original)
            self.assert_no_stages()
        for amount, expected in ((5, 7), (7, 0)):
            reply = call("execute_work_coin_adjust", self.payload(access, direction="debit", amount_coin=amount))
            self.assertTrue(reply["ok"])
            store = json.loads(self.work.read_bytes())
            self.assertEqual(store["profiles"][TARGET]["celeste_coin"], expected)
            audit = store["audit_log"][0]
            self.assertEqual((audit["net_coin"], audit["balance_before_coin"], audit["balance_after_coin"]),
                             (-amount, expected + amount, expected))
        self.assertEqual(self.snapshots(self.bank, self.sessions, self.journal), side_stores)
        self.assert_no_stages()

    def test_pending_or_corrupt_journal_fails_closed_without_recovery(self):
        call, access = self.local_access(self.new_authority())
        for raw in (json.dumps(self.pending_journal()).encode(), b"{", b"[]",
                    b'{"version":1,"phase":"unknown"}', b'{"version":true,"phase":"committed"}'):
            with self.subTest(journal=raw):
                self.journal.write_bytes(raw)
                paths = (self.work, self.bank, self.sessions, self.journal)
                original = self.snapshots(*paths)
                with self.assertLogs(control.__name__, level="ERROR"):
                    reply = call("execute_work_coin_adjust", self.payload(access))
                self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
                self.assertEqual(self.snapshots(*paths), original)
                self.assert_no_stages()

    def test_invalid_fields_are_rejected_by_the_adapter_and_the_paired_authority(self):
        call, access = self.local_access(self.new_authority())
        cases = {
            "direction": (None, ["credit"], "Credit", "other"),
            "amount_coin": (True, 1.0, "1", 0, -1, 100_001),
            "reason": (None, " ", "x" * 201, "line\nbreak", "x\x1b[0m", "x\u202ey"),
        }
        original = self.snapshots(self.work, self.bank, self.sessions)
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    payload = self.payload(access, **{field: value})
                    self.assertEqual(call("execute_work_coin_adjust", payload), {"ok": False})
                    params = {key: payload[key] for key in ("target_id", "direction", "amount_coin", "reason")}
                    with self.assertRaises(ValueError), actions.prepare_work_coin_adjust(**params):
                        self.fail("Invalid input reached staging")
        self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), original)
        self.assert_no_stages()

    def test_cancellation_after_staging_discards_temp_and_preserves_original(self):
        original = self.snapshots(self.work, self.bank, self.sessions)

        @contextmanager
        def prepare(*args):
            with actions.prepare_work_coin_adjust(*args) as result:
                self.assertTrue(result[0])
                self.assertEqual(len(list(self.root.glob("*.tmp"))), 1)
                self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), original)
                cancel()
                yield result

        for cause in ("revoke", "lock", "disconnect"):
            with self.subTest(cause=cause):
                authority = self.new_authority(prepare)
                call, access = self.local_access(authority)
                cancel = {
                    "revoke": lambda: call("revoke_work_coin_elevation", {"token": access["token"]}),
                    "lock": lambda: authority.lock_vault(self.vault_token),
                    "disconnect": authority.mark_bridge_lost,
                }[cause]
                reply = call("execute_work_coin_adjust", self.payload(access))
                self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
                self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), original)
                self.assert_no_stages()

    def test_failed_fsync_discards_stage_without_commit(self):
        original = self.snapshots(self.work, self.bank, self.sessions)
        with (patch.object(os, "fsync", side_effect=OSError("sync failed")),
              self.assertRaises(OSError),
              actions.prepare_work_coin_adjust(TARGET, "credit", 1, REASON)):
            self.fail("Failed fsync returned a commit callback")
        self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), original)
        self.assert_no_stages()

    def test_websocket_ipc_releases_real_locks_in_reverse_order_before_reply(self):
        authority = self.new_authority()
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
            if kind == "reply" and op == "execute_work_coin_adjust":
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
                    reply = bridge.execute_work_coin_adjust(**self.payload(access))
                    self.assertEqual(reply["outcome"], "succeeded")
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())
        self.assertEqual(events, [
            ("acquire", ".bank.lock"), ("acquire", ".work.lock"), ("release", ".work.lock"),
            ("release", ".bank.lock"), ("reply", "execute_work_coin_adjust"),
        ])
        self.assertEqual(json.loads(self.work.read_bytes())["profiles"][TARGET]["celeste_coin"], 15)
        self.assert_no_stages()

    def test_vault_wires_coin_request_mixin_and_adapter(self):
        vault_path = Path(__file__).resolve().parents[1] / "vault.py"
        tree = ast.parse(vault_path.read_text(encoding="utf-8"))
        factory = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == "create_paired_vault_app")
        imported = {alias.name for node in factory.body if isinstance(node, ast.ImportFrom)
                    and node.module == "control_plane_actions" for alias in node.names}
        self.assertTrue({"WorkCoinAdjustRequests", "prepare_work_coin_adjust"} <= imported)
        paired = next(node for node in factory.body if isinstance(node, ast.ClassDef)
                      and node.name == "PairedVaultAuthority")
        self.assertIn("WorkCoinAdjustRequests", [base.id for base in paired.bases])
        constructor = next(node for node in ast.walk(factory) if isinstance(node, ast.Call)
                           and isinstance(node.func, ast.Name) and node.func.id == paired.name)
        keywords = {keyword.arg: keyword.value for keyword in constructor.keywords}
        self.assertEqual(keywords["prepare_work_coin_adjust"].id, "prepare_work_coin_adjust")


class WorkCoinAdjustWebTests(_WorkCoinStoreTestCase):
    def setUp(self):
        super().setUp()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.authority = self.new_authority()
        self.assertTrue(self.authority.bind_bridge())
        self.gateway = web.ControlBrowser()
        self.inspect = stack.enter_context(patch.object(
            web, "collect_work_coin_targets", wraps=status.collect_work_coin_targets,
        ))
        stack.enter_context(patch.object(web, "list_targets", return_value={"work": [], "bank": []}))
        workspace = FastAPI()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(workspace, 7860)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = workspace.state.control_plane_client = ipc.BridgeClient(credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        self.browser = stack.enter_context(TestClient(
            workspace, base_url="https://control.localhost:7860", client=("127.0.0.1", 12345),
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
        self.bind_vault_browser()

    def bind_vault_browser(self):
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
    def coin_card(response):
        return response.text.split('id="work-coin-adjust"', 1)[1].split("</article>", 1)[0]

    @staticmethod
    def form_fields(html):
        return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html))

    def request_access(self, data=None, **headers):
        if data is None:
            data = {"csrf": web._nonce(self.gateway.key, self.token, "request-work-coin-access")}
        return self.browser.post(web.WORK_COIN_ACCESS_PATH, data=data, headers={"Origin": CONTROL_ORIGIN, **headers})

    def approve_coin(self):
        html = self.vault.get(web.PANEL_PATH).text
        form = re.search(r'<form method="post" action="/control-access/work-coin-approve">(.*?)</form>', html, re.S)
        self.assertIsNotNone(form)
        fields = self.form_fields(form[1])
        response = self.vault.post(web.PANEL_PATH + "work-coin-approve", data=fields, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 303)
        return fields["request_id"]

    def elevate_coin(self):
        self.assertEqual(self.request_access().status_code, 303)
        return self.approve_coin()

    def action_form(self, **fields):
        return {
            "csrf": web._nonce(self.gateway.key, self.token, "execute"),
            "capability": CAPABILITY,
            "target_id": TARGET,
            "idempotency_key": uuid4().hex,
            "confirmation": "confirmed",
            "direction": "credit",
            "amount_coin": "3",
            "reason": REASON,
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

    def test_role_inactive_and_pending_denials_skip_inspection(self):
        before = self.snapshots(self.work, self.bank, self.sessions)
        for bundle in (control.OBSERVER, control.SOVEREIGN, control.OPERATOR):
            with self.subTest(bundle=bundle):
                self.issue(bundle)
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                for marker in ('id="tab-work"', 'id="work-coin-adjust"', 'id="work-coin-details"'):
                    self.assertEqual(marker in page.text, bundle == control.OPERATOR)
                self.assert_denied(self.post_action())
                if bundle == control.OPERATOR:
                    self.assertIn("Minta Akses Penyesuaian Coin", self.coin_card(page))
                    self.assertEqual(self.request_access().status_code, 303)
                    self.assert_denied(self.post_action())
                    self.assertIn("Vault 7861", self.coin_card(self.browser.get(web.CONTROL_PATH)))
                else:
                    self.assert_denied(self.request_access())
        self.inspect.assert_not_called()
        self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), before)

    def test_host_origin_csrf_and_action_schema(self):
        self.issue()
        before = self.snapshots(self.work, self.bank, self.sessions)
        request_csrf = web._nonce(self.gateway.key, self.token, "request-work-coin-access")
        invalid_headers = ({"Host": "localhost:7860"}, {"Origin": "http://localhost:7860"})
        for headers in invalid_headers:
            self.assertEqual(self.request_access(**headers).status_code, 403)
        for data in ({"csrf": request_csrf, "extra": "1"}, {"csrf": self.action_form()["csrf"]}, {}):
            self.assert_denied(self.request_access(data))
        self.assertEqual(self.authority.peer_call(
            "check_work_coin_elevation", {"token": self.token},
        )["work_coin_elevation"], {"state": "inactive"})
        self.issue()
        self.assert_denied(self.request_access({"csrf": request_csrf}))
        self.elevate_coin()
        for headers in invalid_headers:
            self.assertEqual(self.post_action(**headers).status_code, 403)
        self.assert_denied(self.post_action(self.action_form(csrf=web._nonce(
            self.gateway.key, self.token, "request-work-coin-access",
        ))))
        invalid = {
            "direction": ("Credit", "other", ""),
            "amount_coin": ("", "0", "-1", "+1", "1.0", "1e2", "１２", "100001"),
            "reason": (" ", "x" * 201, "satu\ndua", "x\x1b[0m", "x\u202ey"),
            "confirmation": ("Confirmed", ""),
            "target_id": ("invalid target",),
            "idempotency_key": ("invalid",),
        }
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assert_denied(self.post_action(self.action_form(**{field: value})), status=400)
        missing_confirmation = self.action_form()
        del missing_confirmation["confirmation"]
        self.assert_denied(self.post_action(missing_confirmation), status=400)
        self.assert_denied(self.post_action(self.action_form(extra="1")))
        self.assert_denied(self.post_action(self.action_form(reason=None, extra="1")))
        self.inspect.assert_not_called()
        self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), before)

    def test_vault_approval_credit_debit_idempotency_and_dashboard_security(self):
        self.issue()
        inactive = self.coin_card(self.browser.get(web.CONTROL_PATH))
        self.assertEqual(self.request_access(self.form_fields(inactive)).status_code, 303)
        pending = self.coin_card(self.browser.get(web.CONTROL_PATH))
        self.assertIn(self.approve_coin(), pending)
        self.inspect.assert_not_called()
        page = self.browser.get(web.CONTROL_PATH)
        card = self.coin_card(page)
        markers = ('id="heading-work"', 'id="work-sessions"', 'id="work-shop-recovery"', 'id="work-coin-adjust"')
        positions = [page.text.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertRegex(card, r'data-elevation-seconds="work-coin" data-elevation-format="mmss"')
        self.assertIn("17 Coin", card)
        self.assertRegex(page.text, r'(?s)id="work-coin-impact".*?<svg.*?Peringatan Dampak Ekonomi')
        self.assertIn("data-work-coin-confirm required", page.text)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        csp = page.headers["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn(b64encode(sha256(web._DASHBOARD_SCRIPT.encode()).digest()).decode(), csp)
        self.inspect.assert_called_once_with()

        forms = [self.form_fields(html) for html in re.findall(r'<form[^>]*>(.*?)</form>', card, re.S)]
        form, = [fields for fields in forms if fields["target_id"] == TARGET]
        credit = {**form, "confirmation": "confirmed", "direction": "credit", "amount_coin": "3",
                  "reason": "🪙" * 200}
        response = self.post_action(credit)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["outcome"], "succeeded")
        self.assertEqual(self.post_action(credit).json(), response.json())
        self.assert_denied(self.post_action(dict(credit, amount_coin="4")), status=409)
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertIn('id="tab-work"', fragment.text)
        self.assertIn('data-current-coin="15"', self.coin_card(fragment))
        debit = self.action_form(direction="debit", amount_coin="5")
        self.assertEqual(self.post_action(debit).status_code, 200)
        profile = json.loads(self.work.read_bytes())["profiles"][TARGET]
        self.assertEqual(profile["celeste_coin"], 10)
        self.assertEqual(len(profile["recent_activity"]), 2)

    def test_missing_snapshot_and_pending_shop_journal(self):
        self.issue()
        self.elevate_coin()
        with patch.object(web, "collect_work_coin_targets", return_value=None):
            card = self.coin_card(self.browser.get(web.CONTROL_PATH))
            self.assertIn("Tidak tersedia.", card)
            self.assertNotIn("data-work-coin-action", card)
        self.journal.write_text(json.dumps(self.pending_journal()), encoding="utf-8")
        card = self.coin_card(self.browser.get(web.CONTROL_PATH))
        self.assertIn("Pulihkan jurnal Shop terlebih dahulu", card)
        self.assertEqual(card.count("disabled>Sesuaikan Coin"), len(self.store["profiles"]))
        before = self.snapshots(self.work, self.bank, self.sessions, self.journal)
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assert_denied(self.post_action(), status=500)
        self.assertEqual(self.snapshots(self.work, self.bank, self.sessions, self.journal), before)

    def test_rechecks_and_discards_snapshot_after_elevation_revocation(self):
        self.issue()
        self.elevate_coin()

        def revoke_during_read():
            snapshot = status.collect_work_coin_targets()
            self.assertTrue(self.authority.peer_call("revoke_work_coin_elevation", {"token": self.token})["ok"])
            return snapshot

        self.inspect.side_effect = revoke_during_read
        card = self.coin_card(self.browser.get(web.CONTROL_PATH))
        self.assertIn("Minta Akses Penyesuaian Coin", card)
        self.assertNotIn(TARGET, card)
        self.inspect.assert_called_once_with()
        self.assert_denied(self.post_action())

    def test_session_vault_and_ipc_loss_after_staging_cancel_and_clear_cookie(self):
        before = self.snapshots(self.work, self.bank, self.sessions)
        for cause in ("session", "vault", "ipc"):
            with self.subTest(cause=cause):
                self.issue()
                self.elevate_coin()

                @contextmanager
                def prepare(*args):
                    with actions.prepare_work_coin_adjust(*args) as staged:
                        self.assertTrue(staged[0])
                        self.assertEqual(len(list(self.root.glob("*.tmp"))), 1)
                        if cause == "session":
                            self.authority.peer_call("logout", {"token": self.token, "capability": control.STATUS_READ})
                        elif cause == "vault":
                            self.authority.lock_vault(self.vault_token)
                        else:
                            self.authority.drop_bridge()
                        yield staged

                self.authority._prepare_work_coin_adjust = prepare
                self.assert_denied(self.post_action(), clear_cookie=True)
                self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), before)
                self.assert_no_stages()
                if cause == "vault":
                    with dev_vault._vault_lock:
                        self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
                    self.bind_vault_browser()
        self.inspect.assert_not_called()

    def test_unavailable_ipc_clears_session_cookie(self):
        self.issue()
        self.elevate_coin()
        before = self.snapshots(self.work, self.bank, self.sessions)
        self.bridge.call.side_effect = ipc.BridgeUnavailable
        self.assert_denied(self.post_action(), clear_cookie=True)
        self.assertEqual(self.snapshots(self.work, self.bank, self.sessions), before)
        self.inspect.assert_not_called()
