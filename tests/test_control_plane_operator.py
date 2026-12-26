"""Operator approvals, portal mutations, and the Vault commit boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import uvicorn

import bank_service
import control_plane as control
import control_plane_actions as actions
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeServer, BridgeUnavailable
import control_plane_status
import control_plane_web as web
import dev_vault
import work_service


CONTROL_ORIGIN = "http://control.localhost:7860"
VAULT_ORIGIN = "http://127.0.0.1:7861"
MASTER = "synthetic Operator Vault password"
OPERATOR_CAPS = (
    "control.status.read", "bank.account.block", "bank.account.unblock", "work.worker.suspend", "work.worker.restore",
)
SENSITIVE = {field: f"fixture-{field}-value" for field in (
    "password", "password_hash", "token", "cookie", "pairing_code", "dek", "api_key", "cvv", "bridge_secret",
)}


class ActionForms(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.forms = {}
        self.current = None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("action") == web.ACTIONS_PATH:
            self.current = {}
        if tag == "input" and self.current is not None:
            self.current[attrs["name"]] = attrs["value"]

    def handle_endtag(self, tag):
        if tag == "form" and self.current is not None:
            self.forms[(self.current["target_id"], self.current["capability"])] = self.current
            self.current = None


class ControlPlaneOperatorTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-operator-")))
        self.audit = root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, _vault_sessions={}, VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_INBOX_PATH=str(root / "dev_vault_inbox.enc.json"),
            VAULT_INBOX_PUBKEY_PATH=str(root / "dev_vault_inbox.pub.json"),
            VAULT_INBOX_KEY_PATH=str(root / ".dev_vault_inbox.key"), VAULT_AUDIT_LOG_PATH=str(self.audit),
        ))
        self.bank_users = root / "bank_users.json"
        bank_ledger = root / "bank_ledger.json"
        bank_sessions = root / "bank_sessions.json"
        self.work_profiles = root / "work_profiles.json"
        work_sessions = root / "work_sessions.json"
        self.paths = (self.bank_users, bank_ledger, bank_sessions, self.work_profiles, work_sessions)
        stack.enter_context(patch.multiple(
            bank_service, BANK_USERS_PATH=str(self.bank_users), BANK_LEDGER_PATH=str(bank_ledger),
            BANK_SESSIONS_PATH=str(bank_sessions),
        ))
        stack.enter_context(patch.multiple(
            work_service, WORK_PROFILES_PATH=str(self.work_profiles), WORK_SESSIONS_PATH=str(work_sessions),
        ))
        stack.enter_context(patch.object(control_plane_status, "DATA_FOLDER", root))
        self.write(self.bank_users, {"version": 1, "users": {
            "alice": {"username": "alice", "role": "customer", "blocked": False, **SENSITIVE,
                      "account_number": "880199999999", "email": "private@example.test"},
            "bank-admin": {"username": "bank-admin", "role": "bank_admin"},
        }})
        self.write(bank_ledger, {"accounts": {"alice": {"balance_rp": 999}},
                                 "payment_intents": {"pending": {"payer_username": "alice", "status": "pending"}}})
        self.write(bank_sessions, {"sessions": {"bank-session-secret": {"username": "alice"}}})
        self.write(self.work_profiles, {"version": 1, "profiles": {
            "worker": {"suspended": False, "celeste_coin": 57, "total_earned_rp": 7000, **SENSITIVE},
        }})
        self.write(work_sessions, {"sessions": {"work-session-secret": {"role": "worker", "bank_username": "worker"}}})

        ok, _, self.vault_token, _ = dev_vault.initialize_vault(MASTER, MASTER)
        self.assertTrue(ok)
        self.authority = control.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)

        self.app = FastAPI()
        self.gateway = web.ControlBrowser()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(self.app, 7860)
        self.app.state.control_plane_client = self.bridge
        self.browser = self.client(stack, self.app, CONTROL_ORIGIN)

        vault_app = FastAPI()
        web.install_vault_control_panel(vault_app, self.authority, "127.0.0.1:7861")

        @vault_app.get("/")
        def vault_root():
            return {}

        @vault_app.post("/test-bind")
        def vault_bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.operator = self.client(stack, vault_app, VAULT_ORIGIN)
        self.operator.get("/")
        self.assertIn("Buka panel persetujuan", self.operator.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).text)

    @staticmethod
    def client(stack, app, origin):
        # HTTPX needs HTTPS to send Secure cookies. The browser's Origin remains loopback HTTP.
        return stack.enter_context(TestClient(app, base_url=origin.replace("http:", "https:"),
                                              client=("127.0.0.1", 12345), follow_redirects=False))

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    @staticmethod
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    def snapshot(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.paths}

    def hidden(self, response, name):
        field = re.search(rf'name="{name}" value="([a-f0-9]+)"', response.text)
        self.assertIsNotNone(field, f"Field {name} missing (HTTP {response.status_code})")
        return field[1]

    def request_access(self, bundle=None):
        csrf = self.hidden(self.browser.get(web.CONTROL_PATH), "csrf")
        selection = self.browser.post(web.CONTROL_PATH + "request-access", data={"csrf": csrf},
                                      headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(selection.status_code, 200)
        self.assertIn('<option value="Observer" selected>Observer</option>', selection.text)
        self.assertIn('<option value="Operator">Operator</option>', selection.text)
        data = {"csrf": self.hidden(selection, "csrf")}
        if bundle is not None:
            data["bundle"] = bundle
        response = self.browser.post(web.CONTROL_PATH + "request", data=data, headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(response.status_code, 303)
        panel = self.operator.get(web.PANEL_PATH)
        self.assertEqual(panel.status_code, 200)
        self.public_id = self.hidden(panel, "request_id")
        self.pairing = self.browser.get(web.CONTROL_PATH + "pairing.txt").text
        self.pending_cookie = self.browser.cookies[web.PENDING_COOKIE]
        return panel

    def operator_action(self, action):
        panel = self.operator.get(web.PANEL_PATH)
        return self.operator.post(web.PANEL_PATH + action, headers={"Origin": VAULT_ORIGIN},
                                  data={"csrf": self.hidden(panel, "csrf"), "request_id": self.public_id})

    def issue(self, bundle=control.OPERATOR):
        self.request_access(bundle)
        self.redeem_approval()

    def redeem_approval(self):
        self.assertEqual(self.operator_action("approve").status_code, 303)
        csrf = self.hidden(self.browser.get(web.CONTROL_PATH), "csrf")
        response = self.browser.post(web.CONTROL_PATH + "redeem", data={"csrf": csrf},
                                     headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(response.status_code, 303)
        self.token = self.browser.cookies[web.SESSION_COOKIE]

    def form(self, target_id, capability):
        return {"csrf": web._nonce(self.gateway.key, self.token, "execute"), "target_id": target_id,
                "capability": capability, "idempotency_key": uuid4().hex}

    def post(self, form, **headers):
        return self.browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def assert_denied(self, response, *, clears=False):
        self.assertEqual(response.status_code, 403)
        if clears:
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
            self.assertIn("Max-Age=0", response.headers["set-cookie"])
            self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)

    def audit_events(self):
        return [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()]

    def test_observer_is_default_and_cannot_mutate_with_valid_csrf(self):
        self.issue(None)
        before = self.snapshot()
        page = self.browser.get(web.CONTROL_PATH)
        self.assertNotIn("Aksi Reversibel", page.text)
        self.assertEqual(self.browser.get("/control/api/status").json()["capabilities"], [control.STATUS_READ])
        self.bridge.call.reset_mock()
        self.assert_denied(self.post(self.form("alice", control.BANK_BLOCK)))
        self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list], ["authorize_action"])
        self.assertEqual(self.browser.cookies[web.SESSION_COOKIE], self.token)
        self.assertEqual(self.snapshot(), before)

    def test_operator_scope_is_explicit_before_vault_approval(self):
        panel = self.request_access(control.OPERATOR)
        self.assertIn("<strong>Operator</strong>", panel.text)
        for capability in OPERATOR_CAPS:
            self.assertIn(f"<code>{capability}</code>", panel.text.split("Setujui")[0])
        self.assertNotIn(self.pairing, panel.text)
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)
        self.redeem_approval()
        status = self.browser.get("/control/api/status").json()
        self.assertEqual(status["bundle"], "Operator")
        self.assertEqual(status["capabilities"], list(OPERATOR_CAPS))

    def test_bank_block_and_unblock_change_only_bank_status(self):
        self.issue()
        before = self.snapshot()
        page = self.browser.get(web.CONTROL_PATH)
        forms = ActionForms(page.text).forms
        self.assertEqual(page.text.count('class="portal-card"'), 5)
        self.assertIn('data-confirm="Blokir alice?"', page.text)
        self.assertNotIn("bank-admin", page.text)
        self.assertNotIn(("alice", control.BANK_UNBLOCK), forms)
        self.assertEqual(self.post(forms[("alice", control.BANK_BLOCK)]).status_code, 200)
        before_users = json.loads(before[self.bank_users][0])
        blocked = self.read(self.bank_users)["users"]["alice"]
        self.assertTrue(blocked["blocked"])
        self.assertEqual(blocked["blocked_by"], "Control Plane")
        self.assertTrue(blocked["blocked_at"])
        summary = self.browser.get(web.STATUS_SUMMARY_PATH)
        self.assertEqual(summary.json()["portals"]["bank"]["users"]["blocked_accounts"], 1)
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        forms = ActionForms(fragment.text).forms
        self.assertIn("Diblokir", fragment.text)
        self.assertNotIn(("alice", control.BANK_BLOCK), forms)
        self.assertEqual(self.post(forms[("alice", control.BANK_UNBLOCK)]).status_code, 200)
        before_users["users"]["alice"].update(block_reason="", blocked_by=None, blocked_at=None)
        self.assertEqual(self.read(self.bank_users), before_users)
        self.assertEqual({p: value for p, value in self.snapshot().items() if p != self.bank_users},
                         {p: value for p, value in before.items() if p != self.bank_users})

    def test_work_suspend_and_restore_preserve_legacy_profile_and_sessions(self):
        self.issue()
        before = self.snapshot()
        expected = json.loads(before[self.work_profiles][0])
        profile = expected["profiles"]["worker"]
        for capability, state, reason in (
            (control.WORK_SUSPEND, True, "Ditangguhkan melalui Control Plane"),
            (control.WORK_RESTORE, False, ""),
        ):
            page = self.browser.get(web.CONTROL_PATH)
            form = ActionForms(page.text).forms[("worker", capability)]
            self.assertEqual(self.post(form).status_code, 200)
            profile.update(suspended=state, suspend_reason=reason)
            self.assertEqual(self.read(self.work_profiles), expected)
            summary = self.browser.get(web.STATUS_SUMMARY_PATH)
            self.assertEqual(summary.json()["portals"]["work"]["profiles"]["suspended_workers"], int(state))
        self.assertEqual({p: value for p, value in self.snapshot().items() if p != self.work_profiles},
                         {p: value for p, value in before.items() if p != self.work_profiles})
        self.assertFalse(self.work_profiles.with_suffix(".json.pre-v2.bak").exists())

    def test_missing_targets_and_bank_admin_return_a_generic_error(self):
        self.issue()
        before = self.snapshot()
        for target_id, capability in (("missing", control.WORK_SUSPEND), ("bank-admin", control.BANK_BLOCK)):
            response = self.post(self.form(target_id, capability))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertEqual(self.snapshot(), before)
        results = [row["details"]["outcome"] for row in self.audit_events() if row["action"] == "CONTROL_EXECUTE"]
        self.assertEqual(results, ["rejected", "rejected"])

    def test_idempotency_replays_original_result_after_the_opposite_action(self):
        self.issue()
        form = self.form("alice", control.BANK_BLOCK)
        result = self.post(form)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.post(self.form("alice", control.BANK_UNBLOCK)).status_code, 200)
        before = self.snapshot()
        self.assertEqual(self.post(form).json(), result.json())
        self.assertEqual(self.post({**form, "capability": control.BANK_UNBLOCK}).status_code, 409)
        self.assertEqual(self.post({**form, "target_id": "other"}).status_code, 409)
        self.assertEqual(self.snapshot(), before)
        events = [row for row in self.audit_events() if row["action"] == "CONTROL_EXECUTE"
                  and row["details"]["correlation_id"] == result.json()["execution_id"]]
        self.assertEqual(len(events), 1)

    def test_concurrent_retry_reserves_only_one_execution(self):
        self.issue()
        form = self.form("alice", control.BANK_BLOCK)
        waiting, resume = Event(), Event()
        prepare = actions.prepare_action

        @contextmanager
        def pause(*args):
            waiting.set()
            self.assertTrue(resume.wait(5))
            with prepare(*args) as prepared:
                yield prepared

        with patch.object(actions, "prepare_action", pause), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, form)
            try:
                self.assertTrue(waiting.wait(5))
                self.assertEqual(self.post(form).status_code, 409)
            finally:
                resume.set()
            self.assertEqual(pending.result(timeout=5).status_code, 200)
        events = [row for row in self.audit_events() if row["action"] == "CONTROL_EXECUTE"]
        self.assertEqual(len(events), 1)

    def test_manual_vault_lock_returns_403_and_clears_cookie(self):
        self.issue()
        before = self.snapshot()
        self.authority.lock_vault(self.vault_token)
        self.assert_denied(self.post(self.form("alice", control.BANK_BLOCK)), clears=True)
        self.assertEqual(self.snapshot(), before)

    def test_revoke_returns_403_and_clears_cookie(self):
        self.issue()
        before = self.snapshot()
        self.assertEqual(self.operator_action("revoke").status_code, 303)
        self.assert_denied(self.post(self.form("worker", control.WORK_SUSPEND)), clears=True)
        self.assertEqual(self.snapshot(), before)

    def test_ipc_disconnect_returns_403_and_clears_cookie(self):
        self.issue()
        before = self.snapshot()
        self.authority.drop_bridge()
        self.bridge.call.side_effect = BridgeUnavailable
        self.assert_denied(self.post(self.form("worker", control.WORK_SUSPEND)), clears=True)
        self.assertEqual(self.snapshot(), before)

    def test_revoke_during_portal_lock_wait_rejects_execution(self):
        self.issue()
        before = self.snapshot()
        waiting = Event()
        prepare = actions.prepare_action

        @contextmanager
        def announce_wait(*args):
            waiting.set()
            with prepare(*args) as prepared:
                yield prepared

        with (patch.object(actions, "prepare_action", announce_wait),
              ThreadPoolExecutor(max_workers=1) as pool):
            with bank_service._bank_lock:
                pending = pool.submit(self.post, self.form("alice", control.BANK_BLOCK))
                self.assertTrue(waiting.wait(5))
                self.assertEqual(self.operator_action("revoke").status_code, 303)
            self.assert_denied(pending.result(timeout=5), clears=True)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_bridge_loss_at_commit_boundary_aborts_the_write(self):
        self.issue()
        before = self.snapshot()
        record_audit = dev_vault.record_control_plane_audit

        def disconnect(event_type, *args):
            record_audit(event_type, *args)
            if event_type == "execute_start":
                self.authority.mark_bridge_lost()

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=disconnect):
            self.assert_denied(self.post(self.form("worker", control.WORK_SUSPEND)), clears=True)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_manual_lock_after_staging_aborts_atomic_replace(self):
        self.issue()
        before = self.snapshot()
        staged, resume = Event(), Event()
        write = actions.write_json_atomic

        def pause_after_staging(*args):
            write(*args)
            staged.set()
            self.assertTrue(resume.wait(5))

        with (patch.object(actions, "write_json_atomic", side_effect=pause_after_staging),
              ThreadPoolExecutor(max_workers=1) as pool):
            pending = pool.submit(self.post, self.form("worker", control.WORK_SUSPEND))
            try:
                self.assertTrue(staged.wait(5))
                self.authority.lock_vault(self.vault_token)
                self.assertEqual(self.snapshot(), before)
            finally:
                resume.set()
            self.assert_denied(pending.result(timeout=5), clears=True)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(list(self.work_profiles.parent.glob("*.control.tmp")))

    def test_pending_shop_journal_neither_recovers_nor_permits_status_write(self):
        self.issue()
        journal = self.work_profiles.with_name(work_service.JOURNAL_NAME)
        self.write(journal, {"version": 1, "phase": "pending"})
        before = self.snapshot()
        journal_before = journal.read_bytes()
        with self.assertLogs(control.__name__, level="ERROR"):
            response = self.post(self.form("worker", control.WORK_SUSPEND))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(journal.read_bytes(), journal_before)

    def test_csrf_host_and_origin_are_checked_before_ipc(self):
        self.issue()
        before = self.snapshot()
        self.bridge.call.reset_mock()
        form = self.form("alice", control.BANK_BLOCK)
        self.assert_denied(self.post({**form, "csrf": "0" * 64}))
        self.assert_denied(self.post(form, Origin="http://localhost:7860"))
        self.assert_denied(self.post(form, Host="other.localhost:7860"))
        self.assert_denied(self.browser.post(web.ACTIONS_PATH, data=form))
        self.bridge.call.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_audit_and_dashboard_exclude_sensitive_values(self):
        self.issue()
        page = self.browser.get(web.CONTROL_PATH)
        form = ActionForms(page.text).forms[("alice", control.BANK_BLOCK)]
        result = self.post(form)
        self.assertEqual(result.status_code, 200)
        audit = self.audit.read_text(encoding="utf-8")
        for secret in (
            *SENSITIVE.values(), self.pairing, self.pending_cookie, self.operator.cookies[web.VAULT_COOKIE],
            self.token, self.vault_token, MASTER, self.credentials.secret.hex(), "880199999999", "private@example.test",
        ):
            for content in (audit, page.text, result.text):
                self.assertNotIn(secret, content)
        for item in (form["target_id"], form["idempotency_key"], form["csrf"]):
            self.assertNotIn(item, audit)
        events = [row for row in self.audit_events() if row["action"] in ("CONTROL_EXECUTE", "CONTROL_EXECUTE_START")]
        self.assertEqual([event["action"] for event in events], ["CONTROL_EXECUTE_START", "CONTROL_EXECUTE"])
        for event, outcome in zip(events, ("started", "succeeded")):
            self.assertEqual(event["details"], {"capability": control.BANK_BLOCK, "outcome": outcome,
                                                "correlation_id": result.json()["execution_id"]})
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("execute", "succeeded", self.token, uuid4())

    def test_failed_required_audit_leaves_portal_unchanged(self):
        self.issue()
        before = self.snapshot()
        record_audit = dev_vault.record_control_plane_audit

        def fail_start(event_type, *args):
            if event_type == "execute_start":
                raise OSError("synthetic audit failure")
            record_audit(event_type, *args)

        with (patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs(control.__name__, level="ERROR") as logged):
            response = self.post(self.form("alice", control.BANK_BLOCK))
        self.assertNotIn("synthetic audit failure", "\n".join(logged.output))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "failed")

    def test_real_bridge_transports_operator_execution(self):
        authority = control.ControlAuthority()
        with socket.socket() as listener, ExitStack() as stack:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            app = FastAPI()
            BridgeServer(authority, self.credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()

            def stop_server():
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

            stack.callback(stop_server)
            bridge = BridgeClient.connect(self.credentials, port=port, startup_timeout=5)
            stack.callback(bridge.close)
            self.app.state.control_plane_client = bridge
            new_request = bridge.call("request", {"bundle": control.OPERATOR})
            self.assertTrue(authority.approve(self.vault_token, new_request["request_id"], new_request["pairing_code"]))
            grant = bridge.call("poll", {"request_id": new_request["request_id"]})["grant_id"]
            self.token = bridge.call("redeem", {"grant_id": grant})["token"]
            self.browser.cookies.set(web.SESSION_COOKIE, self.token)
            self.assertTrue(bridge.allows(self.token, control.BANK_BLOCK))
            self.assertEqual(self.post(self.form("alice", control.BANK_BLOCK)).status_code, 200)
            self.assertTrue(self.read(self.bank_users)["users"]["alice"]["blocked"])


if __name__ == "__main__":
    unittest.main()
