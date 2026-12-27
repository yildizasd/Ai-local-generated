"""Coverage of emergency overrides through the browser gateway and Vault."""

import ast
from contextlib import ExitStack, contextmanager
from datetime import date, datetime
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
from uuid import uuid4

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


CREDIT = control.APP_CREDIT_OVERRIDE
SUBSCRIPTION = control.APP_SUBSCRIPTION_OVERRIDE
TARGET = "private-override-account"
VALUE = 483726159
ORIGIN = "http://127.0.0.1:7861"
CONTROL_ORIGIN = "http://control.localhost:7860"


class AdapterAuthority(actions.AppOverrideRequests, control.ControlAuthority):
    pass


class AppOverrideTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-app-override-")))
        self.store = self.root / "credit_ledger.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), VAULT_PATH=str(self.root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), APP_CREDIT_LEDGER_PATH=str(self.store), _vault_sessions={},
        ))
        write_json_atomic(str(self.store), {TARGET: 0})
        self.before = self.store.read_bytes()
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        self.after_stage = Mock()
        self.preparer = Mock(side_effect=self.prepare)
        self.authority = control.ControlAuthority(prepare_app_override=self.preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    @contextmanager
    def prepare(self, capability, target, value):
        # Model a trusted storage adapter using the ledger's production lock.
        staged = self.store.with_suffix(".tmp")
        with dev_vault._credit_file_lock:
            payload = json.loads(self.store.read_bytes())
            if target not in payload:
                yield False, None
                return
            try:
                payload[target] = value
                write_json_atomic(str(staged), payload)
                self.after_stage()
                yield True, lambda: os.replace(staged, self.store)
            finally:
                staged.unlink(missing_ok=True)

    def issue(self, bundle=control.OPERATOR):
        request = self.call("request", {"bundle": bundle})
        session_id, pairing = request["request_id"], request.get("pairing_code")
        if bundle == control.SOVEREIGN:
            public_id = self.call("poll", {"request_id": session_id})["public_id"]
            self.assertTrue(self.authority.operator_action(self.vault_token, "approve", public_id))
        else:
            self.assertTrue(self.authority.approve(self.vault_token, session_id, pairing))
        grant = self.call("poll", {"request_id": session_id})["grant_id"]
        return session_id, self.call("redeem", {"grant_id": grant})["token"], pairing

    def request_step_up(self, capability=CREDIT, **fields):
        return self.call("request_app_override_elevation", {
            "token": self.token, "capability": capability,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS, **fields,
        })

    def status(self, capability=CREDIT):
        return self.call("check_app_override_elevation", {
            "token": self.token, "capability": capability,
        })["override_elevation"]

    def revoke(self, capability=CREDIT, **fields):
        return self.call("revoke_app_override_elevation", {"token": self.token, "capability": capability, **fields})

    def authorize(self, capability=CREDIT, **fields):
        return self.call("authorize_action", {"token": self.token, "capability": capability, **fields})

    def decide(self, action, public_id):
        return self.authority.operator_app_override_elevation(self.vault_token, "override-" + action, public_id)

    def elevate(self, capability=CREDIT):
        self.assertEqual(self.request_step_up(capability), {"ok": True})
        status = self.status(capability)
        self.assertEqual(status["state"], "pending")
        public_id = status["public_id"]
        self.assertTrue(self.decide("approve", public_id))
        self.assertEqual(self.authorize(capability), {"ok": True, "vault_epoch": self.authority.vault_epoch,
                                                      "override_elevation_id": public_id})
        return public_id

    def execute(self, elevation_id, capability=CREDIT, **fields):
        return self.call("execute_app_override", {
            "token": self.token, "capability": capability, "vault_epoch": self.authority.vault_epoch,
            "override_elevation_id": elevation_id, "target_id": TARGET,
            "value": VALUE if capability == CREDIT else True, "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS, **fields,
        })

    def assert_unchanged(self):
        self.assertEqual(self.store.read_bytes(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def install_app_adapter(self):
        self.users = self.root / "users.json"
        self.billing = self.root / "app_billing.json"
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.multiple(
            dev_vault, APP_USERS_PATH=str(self.users), APP_BILLING_PATH=str(self.billing),
        ))
        stack.enter_context(patch.object(status, "DATA_FOLDER", self.root))
        write_json_atomic(str(self.users), {"users": {
            TARGET: {"password_hash": "private-hash", "role": "user", "tier": "pro",
                     "pro_trial_used": True, "pro_trial_used_at": "2026-09-01T10:00:00",
                     "has_paid_subscription": True},
            "another-account": {"password": "private-password"},
        }})
        write_json_atomic(str(self.store), {"version": 3, "users": {
            TARGET: {"daily_balance": 8, "bonus_balance": 13, "last_refill": date.today().isoformat(),
                     "used_today": 3, "token": "private-token"},
            "orphan-account": {"daily_balance": 1, "bonus_balance": 2},
        }})
        write_json_atomic(str(self.billing), {"invoices": [{"card_number": "private-card"}]})
        self.authority = AdapterAuthority(prepare_app_override=actions.prepare_app_override)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def app_snapshots(self):
        return {path: path.read_bytes() for path in (self.users, self.store, self.billing)}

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

    def web_browser(self, token=None, bridge=None):
        app = FastAPI()
        gateway = web.ControlBrowser()
        if bridge is None:
            bridge = Mock()
            bridge.call.side_effect = self.authority.peer_call
            bridge.allows.side_effect = lambda token, capability: bridge.call(
                "check", {"token": token, "capability": capability},
            )["ok"]
        app.state.control_plane_client = bridge
        with patch.object(web, "ControlBrowser", return_value=gateway):
            web.install_control_browser(app, 7860)
        targets = patch.object(web, "list_targets", return_value={"app": [], "bank": [], "work": []})
        targets.start()
        self.addCleanup(targets.stop)
        browser = TestClient(app, base_url="https://control.localhost:7860", follow_redirects=False,
                             client=("127.0.0.1", 12345))
        self.addCleanup(browser.close)
        browser.cookies.set(web.SESSION_COOKIE, token or self.token, domain="control.localhost", path="/")
        return browser, gateway, bridge

    def web_form(self, gateway, capability=CREDIT, token=None):
        values = {"bonus_balance": "21"} if capability == CREDIT else {"pro_trial_used": "false"}
        return {
            "csrf": web._nonce(gateway.key, token or self.token, "execute"), "capability": capability,
            "target_id": TARGET, "idempotency_key": uuid4().hex, "confirmation": "confirmed", "reason": "Koreksi",
            **values,
        }

    @staticmethod
    def web_post(browser, form, path=web.ACTIONS_PATH, **headers):
        return browser.post(path, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def assert_web_denied(self, response, *, clear=False):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        cookie = response.headers.get("Set-Cookie", "")
        if clear:
            for field in (web.SESSION_COOKIE + "=", "Max-Age=0", "HttpOnly", "Secure", "SameSite=strict"):
                self.assertIn(field, cookie)
        else:
            self.assertEqual(cookie, "")

    def test_web_denies_nonoperators_and_operator_without_matching_elevation(self):
        with patch.object(web, "collect_app_override_targets") as collect:
            for bundle in (control.OBSERVER, control.SOVEREIGN, control.OPERATOR):
                _, token, _ = self.issue(bundle)
                browser, gateway, _ = self.web_browser(token)
                page = browser.get(web.CONTROL_PATH).text
                operator = bundle == control.OPERATOR
                self.assertEqual('id="panel-app"' in page, operator)
                self.assertEqual('id="app-override"' in page, operator)
                self.assertEqual("Elevasi /app" in page, operator)
                self.assertEqual(page.count('class="session-role"'), 1)
                for cap in (CREDIT, SUBSCRIPTION):
                    with self.subTest(bundle=bundle, capability=cap):
                        action = self.web_form(gateway, cap, token)
                        denied = self.web_post(browser, action)
                        self.assert_web_denied(denied)
                        self.assertEqual(denied.json(), {"detail": "Akses ditolak."})
                        access = self.web_post(browser, {
                            "csrf": web._nonce(gateway.key, token, "request-override-access"), "capability": cap,
                        }, web.OVERRIDE_ACCESS_PATH)
                        if operator:
                            self.assertEqual(access.status_code, 303)
                            self.assert_web_denied(self.web_post(browser, action))
                        else:
                            self.assert_web_denied(access)
            collect.assert_not_called()
        self.elevate(CREDIT)
        browser, gateway, _ = self.web_browser()
        self.assert_web_denied(self.web_post(browser, self.web_form(gateway, SUBSCRIPTION)))
        self.preparer.assert_not_called()
        self.assert_unchanged()

    def test_web_override_validates_host_origin_csrf_and_input(self):
        browser, gateway, bridge = self.web_browser()
        access = {"csrf": web._nonce(gateway.key, self.token, "request-override-access"), "capability": CREDIT}
        self.elevate(CREDIT)
        self.elevate(SUBSCRIPTION)
        for headers, bad_csrf in (({"Host": "127.0.0.1:7860"}, False), ({"Origin": ORIGIN}, False),
                                  ({"Origin": ""}, False), ({}, True)):
            with self.subTest(headers=headers, bad_csrf=bad_csrf):
                for path, form in ((web.ACTIONS_PATH, self.web_form(gateway)), (web.OVERRIDE_ACCESS_PATH, access)):
                    data = {**form, "csrf": "invalid"} if bad_csrf else form
                    self.assert_web_denied(self.web_post(browser, data, path, **headers))
        for capability, changes in (
            (CREDIT, (
                {"bonus_balance": "-1"}, {"bonus_balance": "1.0"}, {"bonus_balance": "1e3"},
                {"bonus_balance": "1000001"}, {"bonus_balance": "１"}, {"bonus_balance": ""},
                {"target_id": "con"}, {"confirmation": "yes"}, {"idempotency_key": "invalid key"},
                {"reason": " \t "}, {"reason": "a\nb"}, {"reason": "a" * 201},
                {"has_paid_subscription": "true"},
            )),
            (SUBSCRIPTION, (
                {"pro_trial_used": "0"}, {"pro_trial_used": "True"}, {"reason": ""},
                {"daily_balance": "10"}, {"confirmation": ""},
            )),
        ):
            form = self.web_form(gateway, capability)
            invalid = [{**form, **change} for change in changes]
            field = "bonus_balance" if capability == CREDIT else "pro_trial_used"
            for missing in ("reason", "confirmation", "idempotency_key", field):
                invalid.append({key: value for key, value in form.items() if key != missing})
            for data in invalid:
                with self.subTest(capability=capability, form=data):
                    denied = self.web_post(browser, data)
                    self.assertEqual(denied.status_code, 400)
                    self.assertEqual(denied.json(), {"detail": "Akses ditolak."})
        self.assert_web_denied(self.web_post(browser, {**access, "capability": control.APP_SUSPEND},
                                             web.OVERRIDE_ACCESS_PATH))
        self.assertFalse(any(call.args[0] == "execute_app_override" for call in bridge.call.call_args_list))
        self.preparer.assert_not_called()
        self.assert_unchanged()

    def test_web_requests_approval_in_vault_then_executes_and_replays_overrides(self):
        self.install_app_adapter()
        self.authority = AdapterAuthority(prepare_app_override=actions.prepare_app_override)
        vault_app = FastAPI()
        web.install_vault_control_panel(vault_app, self.authority, "127.0.0.1:7861")

        @vault_app.get("/")
        def root():
            return {}

        @vault_app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        headers = {"Origin": ORIGIN}
        fragment = {"Accept": "text/html"}
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        with (self.websocket_bridge(credentials) as bridge,
              TestClient(vault_app, base_url="https://127.0.0.1:7861", follow_redirects=False,
                         client=("127.0.0.1", 12345)) as vault):
            vault.get("/")
            self.assertEqual(vault.post("/test-bind", headers=headers).status_code, 200)
            browser, gateway, _ = self.web_browser(bridge=bridge)
            page = browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.text.count("Minta Akses Override"), 2)
            self.assertNotIn(TARGET, page.text)
            action_html = ""
            for capability in (CREDIT, SUBSCRIPTION):
                csrf = re.search(
                    r'action="/control/request-override-access"><input type="hidden" name="csrf" value="([a-f0-9]{64})"',
                    page.text,
                )[1]
                requested = self.web_post(browser, {"csrf": csrf, "capability": capability}, web.OVERRIDE_ACCESS_PATH)
                self.assertEqual(requested.status_code, 303)
                public_id = self.status(capability)["public_id"]
                pending = browser.get(web.STATUS_SUMMARY_PATH, headers=fragment)
                self.assertIn(public_id, pending.text)
                self.assertNotIn(f'data-override-action="{capability}"', pending.text)
                panel = vault.get(web.PANEL_PATH)
                self.assertIn(public_id, panel.text)
                vault_csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
                approval = vault.post(web.PANEL_PATH + "override-approve", headers=headers,
                                      data={"csrf": vault_csrf, "request_id": public_id})
                self.assertEqual(approval.status_code, 303)
                active = browser.get(web.STATUS_SUMMARY_PATH, headers=fragment)
                self.assertEqual(active.status_code, 200)
                action_html = active.text
                self.assertIn(f'data-elevation-seconds="{capability}"', action_html)
                self.assertIn(f'data-override-action="{capability}"', action_html)
                self.assertIn(TARGET, action_html)
                form = self.web_form(gateway, capability)
                if capability == CREDIT:
                    form.update(daily_balance="0", reason="🔧" * 200)
                else:
                    form.update(has_paid_subscription="false")
                first = self.web_post(browser, form)
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.json()["outcome"], "succeeded")
                self.assertEqual(self.web_post(browser, form).json(), first.json())
                self.assertEqual(self.web_post(browser, {**form, "target_id": "another-account"}).status_code, 409)
            for private in ("private-password", "private-hash", "private-token", "private-card"):
                self.assertNotIn(private, action_html)
            self.assertNotIn(TARGET, browser.get(web.STATUS_SUMMARY_PATH).text)
            refreshed = browser.get(web.STATUS_SUMMARY_PATH, headers=fragment)
            self.assertIn("<td>0</td><td>21</td>", refreshed.text)
            entry = json.loads(self.store.read_bytes())["users"][TARGET]
            self.assertEqual(len(entry["control_plane_credit_overrides"]), 1)
            user = json.loads(self.users.read_bytes())["users"][TARGET]
            self.assertIs(user["pro_trial_used"], False)
            self.assertIs(user["has_paid_subscription"], False)
            self.assertIsNone(user["pro_trial_used_at"])

    def test_web_drops_snapshot_when_elevation_is_replaced_during_read(self):
        self.install_app_adapter()
        browser, _, _ = self.web_browser()
        self.elevate()
        collect = web.collect_app_override_targets

        def read_then_replace_elevation():
            rows = collect()
            self.revoke()
            self.elevate()
            return rows

        with patch.object(web, "collect_app_override_targets", side_effect=read_then_replace_elevation):
            response = browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(TARGET, response.text)
        self.assertNotIn('data-override-action="app.credit.override"', response.text)

    def test_web_override_cancels_and_deletes_cookie_when_access_ends_before_commit(self):
        self.install_app_adapter()
        before = self.app_snapshots()
        stage_write = actions._stage_write
        for interruption in ("logout", "disconnect", "vault_lock"):
            for capability in (CREDIT, SUBSCRIPTION):
                with self.subTest(interruption=interruption, capability=capability):
                    authority = self.authority = AdapterAuthority(prepare_app_override=actions.prepare_app_override)
                    self.assertTrue(authority.bind_bridge())
                    self.call = authority.peer_call
                    self.session_id, self.token, _ = self.issue()
                    browser, gateway, bridge = self.web_browser()
                    self.elevate(capability)

                    @contextmanager
                    def cancel_after_staging(path, payload):
                        with stage_write(path, payload) as commit:
                            self.assertEqual(self.app_snapshots(), before)
                            self.assertEqual(len(list(self.root.glob("*.control.tmp"))), 1)
                            if interruption == "logout":
                                self.call("logout", {"token": self.token, "capability": control.STATUS_READ})
                            elif interruption == "disconnect":
                                authority.mark_bridge_lost()
                                bridge.call.side_effect = ipc.BridgeUnavailable()
                            else:
                                authority.lock_vault(self.vault_token)
                            yield commit

                    with patch.object(actions, "_stage_write", side_effect=cancel_after_staging) as stage:
                        denied = self.web_post(browser, self.web_form(gateway, capability))
                    stage.assert_called_once()
                    self.assert_web_denied(denied, clear=True)
                    self.assertEqual(denied.json(), {"detail": "Akses ditolak."})
                    self.assertEqual(self.app_snapshots(), before)
                    self.assertEqual(list(self.root.glob("*.tmp")), [])
                    if interruption == "vault_lock":
                        with dev_vault._vault_lock:
                            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))

    def test_step_up_is_separate_by_role_session_capability_and_stage(self):
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            _, token, _ = self.issue(bundle)
            for capability in (CREDIT, SUBSCRIPTION):
                self.assertFalse(self.request_step_up(capability, token=token)["ok"])
                self.assertFalse(self.authorize(capability, token=token)["ok"])
        for operation, panel_field, approve, action in (
            ("request_app_elevation", "app_elevations", self.authority.operator_app_elevation, "app-approve"),
            ("request_billing_elevation", "billing_elevations", self.authority.operator_billing_elevation,
             "billing-approve"),
        ):
            self.assertTrue(self.call(operation, {
                "token": self.token, "commit_deadline": control.monotonic() + 1.0,
            })["ok"])
            [entry] = self.authority.operator_panel(self.vault_token)[panel_field]
            self.assertTrue(approve(self.vault_token, action, entry["public_id"]))
            self.assertFalse(self.execute(entry["public_id"])["ok"])
        self.assertTrue(self.request_step_up()["ok"])
        pending = self.status()
        self.assertTrue(self.request_step_up()["ok"])
        self.assertEqual(self.status()["public_id"], pending["public_id"])
        self.assertFalse(self.authorize()["ok"])
        self.assertFalse(self.execute(pending["public_id"])["ok"])
        self.assertTrue(self.decide("approve", pending["public_id"]))
        _, other_token, _ = self.issue()
        self.assertFalse(self.execute(pending["public_id"], token=other_token)["ok"])
        self.assertFalse(self.execute(pending["public_id"], SUBSCRIPTION)["ok"])
        self.assertFalse(self.authorize(SUBSCRIPTION)["ok"])
        self.preparer.assert_not_called()
        self.assert_unchanged()
        self.assertTrue(self.execute(pending["public_id"])["ok"])

    def test_default_ttl_and_caps_for_session_and_vault_idle(self):
        self.assertEqual(control.APP_OVERRIDE_ELEVATION_SECONDS, 120)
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

    def test_expiry_and_vault_lock_cancel_after_staging(self):
        public_id = self.elevate()
        elevation = self.authority._override_elevations[CREDIT][self.session_id]
        self.after_stage.side_effect = lambda: setattr(elevation, "deadline", control.monotonic())
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assert_unchanged()
        public_id, epoch = self.elevate(), self.authority.vault_epoch
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertGreater(self.authority.vault_epoch, epoch)
        self.assertFalse(self.authorize()["ok"])
        self.assert_unchanged()

    def test_manual_revoke_and_reapproval_cannot_commit_stale_approval(self):
        public_id = self.elevate()
        subscription = self.elevate(SUBSCRIPTION)

        def replace_approval():
            self.assertTrue(self.decide("revoke", public_id))
            self.assertNotEqual(self.elevate(), public_id)

        self.after_stage.side_effect = replace_approval
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertEqual(self.revoke(), {"ok": True})
        self.assertEqual(self.status(), {"state": "inactive"})
        self.assertEqual(self.status(SUBSCRIPTION)["public_id"], subscription)
        self.assert_unchanged()

    def test_logout_clears_both_approvals(self):
        public_id = self.elevate()
        self.elevate(SUBSCRIPTION)
        self.after_stage.side_effect = lambda: self.call("logout", {
            "token": self.token, "capability": control.STATUS_READ,
        })
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(any(self.authority._override_elevations.values()))
        self.assert_unchanged()

    def test_deadline_and_bridge_are_rechecked_after_staging(self):
        public_id = self.elevate()
        clock = control.monotonic
        self.assertFalse(self.execute(public_id, commit_deadline=clock() - 1.0)["ok"])
        self.preparer.assert_not_called()
        with patch.object(control, "monotonic", side_effect=clock) as mocked:
            self.after_stage.side_effect = lambda: setattr(mocked, "side_effect", lambda: clock() + 1.1)
            self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.after_stage.side_effect = self.authority.mark_bridge_lost
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.authorize()["ok"])
        self.assert_unchanged()

    def test_audit_must_succeed_and_approval_still_be_live_before_preparation(self):
        public_id = self.elevate()
        record_audit = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(TARGET)
            return record_audit(event, *args)

        # Assert that even the diagnostic log excludes the exception message.
        with (patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs(control.__name__, level="ERROR") as logs):
            self.assertEqual(self.execute(public_id)["reason"], "storage")
        self.assertNotIn(TARGET, "\n".join(logs.output))

        def revoke_after_start(event, *args):
            record_audit(event, *args)
            if event == "execute_start":
                self.revoke()

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_after_start):
            self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.preparer.assert_not_called()
        self.assert_unchanged()

    def test_idempotency_binds_value_target_and_capability_per_session(self):
        credit, subscription, key = self.elevate(), self.elevate(SUBSCRIPTION), uuid4().hex
        result = self.execute(credit, idempotency_key=key)
        self.assertTrue(result["ok"])
        self.assertEqual(self.execute(credit, idempotency_key=key), result)
        conflict = {"ok": False, "reason": "conflict"}
        for fields in ({"value": VALUE + 1}, {"target_id": "other-account"}):
            self.assertEqual(self.execute(credit, idempotency_key=key, **fields), conflict)
        self.assertEqual(self.execute(subscription, SUBSCRIPTION, idempotency_key=key), conflict)
        self.assertEqual(self.call("execute_action", {
            "token": self.token, "capability": control.BANK_BLOCK, "vault_epoch": self.authority.vault_epoch,
            "target_id": TARGET, "idempotency_key": key, "commit_deadline": control.monotonic() + 1.0,
        }), conflict)
        self.preparer.assert_called_once_with(CREDIT, TARGET, VALUE)
        self.session_id, self.token, _ = self.issue()
        self.assertTrue(self.execute(self.elevate(SUBSCRIPTION), SUBSCRIPTION, idempotency_key=key, value=False)["ok"])

    def test_value_and_request_schema_are_strict_and_missing_adapter_fails_closed(self):
        credit, subscription = self.elevate(), self.elevate(SUBSCRIPTION)
        for capability, public_id, invalid_values in (
            (CREDIT, credit, (True, -1, 1.0, "1", None)),
            (SUBSCRIPTION, subscription, (1, 0, "true", {}, None)),
        ):
            for value in invalid_values:
                with self.subTest(capability=capability, value=value):
                    self.assertEqual(self.execute(public_id, capability, value=value), {"ok": False})
        self.assertFalse(self.request_step_up(extra=True)["ok"])
        self.assertFalse(self.revoke(extra=True)["ok"])
        self.preparer.assert_not_called()
        self.authority = control.ControlAuthority()
        self.authority.bind_bridge()
        self.call = self.authority.peer_call
        self.session_id, self.token, _ = self.issue()
        with self.assertLogs(control.__name__, level="ERROR"):
            self.assertEqual(self.execute(self.elevate())["reason"], "storage")
        self.assert_unchanged()

    def test_audit_only_records_allowlisted_capability_outcome_and_uuid(self):
        key, public_id = uuid4().hex, self.elevate()
        result = self.execute(public_id, idempotency_key=key)
        self.assertTrue(result["ok"])
        self.revoke()
        audit = self.audit.read_text(encoding="utf-8")
        for private in (TARGET, str(VALUE), key, self.session_id, self.token, self.vault_token, self.pairing):
            self.assertNotIn(private, audit)
        entries = [json.loads(line) for line in audit.splitlines()][2:]
        self.assertEqual([entry["action"] for entry in entries], [
            "CONTROL_APP_OVERRIDE_ELEVATION_REQUEST", "CONTROL_APP_OVERRIDE_ELEVATION_APPROVE",
            "CONTROL_EXECUTE_START", "CONTROL_EXECUTE", "CONTROL_APP_OVERRIDE_ELEVATION_END",
        ])
        for entry, outcome, correlation in zip(
            entries, ("requested", "approved", "started", "succeeded", "revoked"),
            (public_id, public_id, result["execution_id"], result["execution_id"], public_id),
        ):
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"], {"outcome": outcome, "capability": CREDIT, "correlation_id": correlation})
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("app_override_elevation_approve", "approved", TARGET, uuid4())
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("approve", "approved", CREDIT, uuid4())

    def test_dev_vault_imports_stay_isolated(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        modules.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {"main", "auth", "ui", "vault", "billing", "credit_system", "bank_service", "bank_portal",
                     "work_service", "work_portal"}
        self.assertFalse(modules & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in modules if name))

    def test_vault_panel_warns_and_applies_only_vault_approved_decisions(self):
        app = FastAPI()
        web.install_vault_control_panel(app, self.authority, "127.0.0.1:7861")

        @app.get("/")
        def root():
            return {}

        @app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.assertTrue(self.request_step_up()["ok"])
        self.assertTrue(self.request_step_up(SUBSCRIPTION)["ok"])
        credit, subscription = self.status()["public_id"], self.status(SUBSCRIPTION)["public_id"]
        headers = {"Origin": ORIGIN}
        with TestClient(app, base_url=ORIGIN.replace("http:", "https:"), follow_redirects=False,
                        client=("127.0.0.1", 12345)) as vault:
            vault.get("/")
            self.assertEqual(vault.post("/test-bind", headers=headers).status_code, 200)
            panel = vault.get(web.PANEL_PATH)
            self.assertEqual(panel.status_code, 200)
            for label in (CREDIT, SUBSCRIPTION, credit, subscription, "Peringatan dampak finansial", "penanda darurat"):
                self.assertIn(label, panel.text)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
            approval = web.PANEL_PATH + "override-approve"
            self.assertEqual(vault.post(approval, data={"request_id": credit}, headers=headers).status_code, 403)
            self.assertFalse(self.authorize()["ok"])
            credit_form = {"request_id": credit, "csrf": csrf}
            self.assertEqual(vault.post(approval, data=credit_form, headers=headers).status_code, 303)
            self.assertTrue(self.authorize()["ok"])
            rejected = vault.post(web.PANEL_PATH + "override-reject", headers=headers,
                                  data={"request_id": subscription, "csrf": csrf})
            self.assertEqual(rejected.status_code, 303)
            self.assertEqual(self.status(SUBSCRIPTION), {"state": "inactive"})
            revoked = vault.post(web.PANEL_PATH + "override-revoke", data=credit_form, headers=headers)
            self.assertEqual(revoked.status_code, 303)
            self.assertFalse(self.authorize()["ok"])

    def test_websocket_ipc_transports_elevation_and_execute_with_deadline_cap(self):
        self.authority = control.ControlAuthority(prepare_app_override=self.preparer)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        signed_deadlines = []
        sign_frame = ipc.sign_frame

        def trace_frame(credentials, kind, op, seq, nonce, body):
            if kind == "request" and op in ("request_app_override_elevation", "execute_app_override"):
                signed_deadlines.append(body["commit_deadline"] - ipc.monotonic())
            return sign_frame(credentials, kind, op, seq, nonce, body)

        with patch.object(ipc, "sign_frame", side_effect=trace_frame), self.websocket_bridge(credentials) as bridge:
            self.assertFalse(bridge.allows(self.token, SUBSCRIPTION))
            public_id = self.elevate(SUBSCRIPTION)
            self.assertTrue(bridge.allows(self.token, SUBSCRIPTION))
            self.assertTrue(self.execute(public_id, SUBSCRIPTION)["ok"])
            self.assertEqual(self.revoke(SUBSCRIPTION), {"ok": True})
            self.assertFalse(bridge.allows(self.token, SUBSCRIPTION))
        self.assertEqual(len(signed_deadlines), 2)
        for remaining in signed_deadlines:
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 0.9 + 1e-6)

    def test_app_adapter_inspection_allowlists_stored_values_without_writes(self):
        self.install_app_adapter()
        before = self.app_snapshots()
        files = set(self.root.iterdir())
        daily_unavailable = {"daily_balance": None, "bonus_balance": None}
        self.assertEqual(status.collect_app_override_targets(), [
            {"username": "another-account", "active_tier": "free", **daily_unavailable,
             "pro_trial_used": False, "has_paid_subscription": False},
            {"username": TARGET, "active_tier": "pro", "daily_balance": 8, "bonus_balance": 13,
             "pro_trial_used": True, "has_paid_subscription": True},
        ])
        self.assertEqual(self.app_snapshots(), before)
        self.assertEqual(set(self.root.iterdir()), files)

        write_json_atomic(str(self.store), {"version": 2, "users": {TARGET: {"balance": 27}}})
        row = status.collect_app_override_targets()[1]
        self.assertEqual(row, {"username": TARGET, "active_tier": "pro", **daily_unavailable, "legacy_balance": 27,
                               "pro_trial_used": True, "has_paid_subscription": True})
        write_json_atomic(str(self.store), {"version": 3, "users": {
            TARGET: {"daily_balance": 0, "bonus_balance": 0, "migrated_pending": True, "raw_legacy_balance": 27},
        }})
        self.assertEqual(status.collect_app_override_targets()[1], row)
        self.store.write_text('{"secret":"broken', encoding="utf-8")
        self.assertEqual(status.collect_app_override_targets()[1], {
            "username": TARGET, "active_tier": "pro", **daily_unavailable,
            "pro_trial_used": True, "has_paid_subscription": True,
        })
        self.users.unlink()
        self.assertIsNone(status.collect_app_override_targets())

    def test_inspection_and_override_table_show_effective_read_only_tiers(self):
        self.install_app_adapter()
        now = datetime(2026, 12, 26, 12)
        past = "2026-12-26T11:59:59"
        future = "2026-12-26T12:00:01"
        cases = {
            "missing-tier": ({}, "free", "Free"),
            "free-account": ({"tier": "free", "has_paid_subscription": True}, "free", "Free"),
            "active-pro": ({"tier": "Pro", "tier_expires_at": future}, "pro", "Pro"),
            "active-ultra": ({"tier": "ultra", "tier_expires_at": future}, "ultra", "Ultra"),
            "permanent-pro": ({"tier": "pro", "tier_expires_at": None}, "pro", "Pro"),
            "expired-pro": ({"tier": "pro", "tier_expires_at": past}, "free", "Free"),
            "expired-ultra": ({"tier": "ultra", "tier_expires_at": now.isoformat()}, "free", "Free"),
            "invalid-tier": ({"tier": ["pro"]}, None, "Tidak tersedia"),
            "null-tier": ({"tier": None}, None, "Tidak tersedia"),
            "unknown-tier": ({"tier": "<script>unknown</script>"}, None, "Tidak tersedia"),
            "invalid-expiry-type": ({"tier": "pro", "tier_expires_at": 123}, None, "Tidak tersedia"),
            "invalid-expiry-text": ({"tier": "ultra", "tier_expires_at": "invalid"}, None, "Tidak tersedia"),
            "offset-expiry": ({"tier": "ultra", "tier_expires_at": f"{future}+07:00"}, None, "Tidak tersedia"),
            "app-admin": ({"role": "admin", "tier": "admin"}, None, "Tidak tersedia"),
        }
        write_json_atomic(str(self.users), {"users": {username: record for username, (record, _, _) in cases.items()}})
        before = self.app_snapshots()
        browser, _, _ = self.web_browser()
        self.elevate(SUBSCRIPTION)
        with patch.object(status, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            rows = status.collect_app_override_targets()
            response = browser.get(web.CONTROL_PATH)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn('<th scope="col">Akun</th><th scope="col">Tier aktif</th>', response.text)
        self.assertIn('title="Penanda riwayat checkout yang dapat berbeda dari tier aktif.">'
                      '<code>has_paid_subscription</code>', response.text)
        self.assertEqual({row["username"]: row["active_tier"] for row in rows},
                         {username: tier for username, (_, tier, _) in cases.items()})
        for username, (_, _, label) in cases.items():
            with self.subTest(username=username):
                self.assertIn(f'<code>{username}</code></div></th><td><span class="tier-badge">{label}</span></td>',
                              response.text)
        for raw in (future, past, "<script>unknown</script>", 'name="active_tier"', 'name="tier_expires_at"'):
            self.assertNotIn(raw, response.text)
        self.assertEqual(self.app_snapshots(), before)

    def test_app_adapter_overrides_commit_atomically_and_replay_idempotently(self):
        self.install_app_adapter()
        credit, subscription = self.elevate(), self.elevate(SUBSCRIPTION)
        previous = self.app_snapshots()
        staged_destinations = []
        replace = os.replace

        def check_commit(src, dst):
            if Path(dst) in previous:
                self.assertEqual(Path(dst).read_bytes(), previous[Path(dst)])
                self.assertEqual(Path(src).parent, Path(dst).parent)
                staged_destinations.append(Path(dst))
            return replace(src, dst)

        with patch.object(actions.os, "replace", side_effect=check_commit):
            credit_key = uuid4().hex
            credit_value = {"daily_balance": 0, "bonus_balance": 1_000_000, "reason": "  Koreksi saldo  "}
            result = self.execute(credit, value=credit_value, idempotency_key=credit_key)
            self.assertTrue(result["ok"])
            self.assertEqual(self.execute(credit, value=credit_value, idempotency_key=credit_key), result)
            self.assertEqual(self.execute(credit, value={**credit_value, "reason": "Alasan lain"},
                                          idempotency_key=credit_key), {"ok": False, "reason": "conflict"})
            self.assertTrue(self.execute(credit, value=credit_value)["ok"])

            subscription_key = uuid4().hex
            flags = {"pro_trial_used": False, "has_paid_subscription": False}
            result_flags = self.execute(subscription, SUBSCRIPTION, value=flags, idempotency_key=subscription_key)
            self.assertTrue(result_flags["ok"])
            self.assertEqual(self.execute(subscription, SUBSCRIPTION, value=flags, idempotency_key=subscription_key),
                             result_flags)
            self.assertTrue(self.execute(subscription, SUBSCRIPTION, value=flags)["ok"])

        self.assertEqual(staged_destinations, [self.store, self.users])
        entry = json.loads(self.store.read_bytes())["users"][TARGET]
        self.assertEqual((entry["daily_balance"], entry["bonus_balance"], entry["used_today"]), (0, 1_000_000, 3))
        [adjustment] = entry["control_plane_credit_overrides"]
        self.assertEqual(adjustment["execution_id"], result["execution_id"])
        self.assertEqual(adjustment["reason"], "Koreksi saldo")
        self.assertEqual(adjustment["before"], {"daily_balance": 8, "bonus_balance": 13})
        self.assertEqual(adjustment["after"], {"daily_balance": 0, "bonus_balance": 1_000_000})
        self.assertNotIn("Koreksi saldo", self.audit.read_text(encoding="utf-8"))
        account = json.loads(self.users.read_bytes())["users"][TARGET]
        self.assertEqual(account, {"password_hash": "private-hash", "role": "user", "tier": "pro",
                                   **flags, "pro_trial_used_at": None})
        self.assertEqual(self.billing.read_bytes(), previous[self.billing])
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_app_adapter_rejects_invalid_inputs_and_accounts_before_writing(self):
        self.install_app_adapter()
        credit, subscription = self.elevate(), self.elevate(SUBSCRIPTION)
        before = self.app_snapshots()
        with patch.object(actions, "_stage_write") as stage:
            for amount in (-1, float("nan"), float("inf"), float("-inf"), 1_000_001, 1.0, True, "1", None):
                with self.subTest(amount=amount):
                    self.assertFalse(self.execute(credit, value={"bonus_balance": amount, "reason": "Koreksi"})["ok"])
            for value in ({"daily_balance": 1}, {"reason": "Koreksi"}, {"daily_balance": 1, "reason": " \t "},
                          {"bonus_balance": 1, "reason": "a" * 201}, {"bonus_balance": 1, "reason": "a\nb"},
                          {"bonus_balance": 1, "reason": 123}, {"balance": 1, "reason": "Koreksi"}, 1):
                with self.subTest(value=value):
                    self.assertFalse(self.execute(credit, value=value)["ok"])
            for flags in (True, {}, {"pro_trial_used": 1}, {"has_paid_subscription": "false"}, {"tier": True}):
                self.assertFalse(self.execute(subscription, SUBSCRIPTION, value=flags)["ok"])
            for capability, elevation, value in (
                (CREDIT, credit, {"bonus_balance": 0, "reason": "Koreksi"}),
                (SUBSCRIPTION, subscription, {"pro_trial_used": False}),
            ):
                for target_id in ("../invalid", "con", "unknown-account", "orphan-account"):
                    self.assertFalse(self.execute(elevation, capability, value=value, target_id=target_id)["ok"])
            self.assertFalse(self.execute(credit, value={"bonus_balance": 0, "reason": "Koreksi"},
                                          target_id="another-account")["ok"])
            stage.assert_not_called()
        self.assertEqual(self.app_snapshots(), before)

    def test_app_adapter_daily_override_survives_portal_rollover(self):
        import credit_system

        self.install_app_adapter()
        payload = json.loads(self.store.read_bytes())
        payload["users"][TARGET]["last_refill"] = "2000-01-01"
        write_json_atomic(str(self.store), payload)
        self.assertTrue(self.execute(self.elevate(), value={"daily_balance": 5, "reason": "Koreksi harian"})["ok"])
        with (patch.object(credit_system, "LEDGER_PATH", str(self.store)),
              patch.object(credit_system, "get_tier_config", return_value={"daily_quota": 10})):
            self.assertEqual(credit_system.get_balances(TARGET, "pro"), {
                "daily_balance": 5, "bonus_balance": 13, "balance": 18, "used_today": 0, "daily_quota": 10,
            })

    def test_app_adapter_cancellation_after_staging_discards_both_kinds_of_override(self):
        self.install_app_adapter()
        credit, subscription = self.elevate(), self.elevate(SUBSCRIPTION)
        before = self.app_snapshots()
        stage_write = actions._stage_write
        for capability, elevation, value, cancel in (
            (CREDIT, credit, {"bonus_balance": 4, "reason": "Koreksi"}, self.revoke),
            (SUBSCRIPTION, subscription, {"pro_trial_used": False}, self.authority.mark_bridge_lost),
        ):
            @contextmanager
            def cancel_after_staging(path, payload):
                with stage_write(path, payload) as commit:
                    self.assertEqual(self.app_snapshots(), before)
                    self.assertEqual(len(list(self.root.glob("*.control.tmp"))), 1)
                    cancel()
                    yield commit

            with patch.object(actions, "_stage_write", side_effect=cancel_after_staging):
                self.assertEqual(self.execute(elevation, capability, value=value)["outcome"], "rejected")
            self.assertEqual(self.app_snapshots(), before)
            self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_app_adapter_releases_portal_locks_before_websocket_reply(self):
        self.install_app_adapter()
        self.authority = AdapterAuthority(prepare_app_override=actions.prepare_app_override)
        credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        sign_frame = ipc.sign_frame

        @contextmanager
        def trace_lock(lock_path):
            name = Path(lock_path).name
            with get_process_file_lock(lock_path):
                events.append(("acquire", name))
                yield
            events.append(("release", name))

        def trace_frame(credentials, direction, operation, sequence, nonce, body):
            if direction == "reply" and operation == "execute_app_override":
                events.append(("reply", operation))
            return sign_frame(credentials, direction, operation, sequence, nonce, body)

        checkout_order = ["app_billing.json.checkout.lock", "users.json.lock"]
        with (patch.object(actions, "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame),
              self.websocket_bridge(credentials)):
            for capability, value, lock_order in (
                (CREDIT, {"bonus_balance": 11, "reason": "Koreksi"}, checkout_order + [".credit_ledger.lock"]),
                (SUBSCRIPTION, {"has_paid_subscription": False}, checkout_order),
            ):
                events.clear()
                self.assertTrue(self.execute(self.elevate(capability), capability, value=value)["ok"])
                self.assertEqual(events, [
                    *(("acquire", name) for name in lock_order),
                    *(("release", name) for name in reversed(lock_order)),
                    ("reply", "execute_app_override"),
                ])


if __name__ == "__main__":
    unittest.main()
