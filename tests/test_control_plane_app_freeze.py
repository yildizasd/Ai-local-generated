"""Freeze /app authority, paired IPC, audit, portal admission, and web controls."""

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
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

from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
import gradio
from starlette.testclient import WebSocketDenialResponse
import uvicorn

import control_plane as control
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeServer, BridgeUnavailable
import control_plane_web as web


CONTROL_ORIGIN = "http://control.localhost:7860"


class AppFreezeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-app-freeze-")))
        self.vault = control.dev_vault
        self.audit = root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.multiple(
            self.vault, DATA_FOLDER=str(root), VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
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

    def freeze_body(self, capability, **overrides):
        return {"capability": capability, "token": self.token, "vault_epoch": self.authority.vault_epoch,
                "idempotency_key": uuid4().hex, "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
                **overrides}

    def execute(self, capability, **overrides):
        return self.bridge.call("execute_freeze", self.freeze_body(capability, **overrides))

    def status(self):
        return self.bridge.call("freeze_status", {})

    def audit_events(self):
        events = [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()]
        return [event for event in events if event["action"] in ("CONTROL_EXECUTE_START", "CONTROL_EXECUTE")]

    def open_browser(self):
        app = FastAPI()
        app.state.control_plane_client = self.bridge
        self.gateway = web.ControlBrowser()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(app, 7860)
        # HTTPX needs HTTPS to send Secure cookies. The gateway checks its loopback HTTP Origin.
        browser = TestClient(app, base_url="https://control.localhost:7860", client=("127.0.0.1", 12345))
        self.addCleanup(browser.close)
        browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost", path="/")
        return browser

    def web_form(self, capability=control.APP_FREEZE_ENABLE, *, token=None):
        return {"csrf": web._nonce(self.gateway.key, token or self.token, "freeze-app"),
                "capability": capability, "idempotency_key": uuid4().hex,
                "confirmation": "FREEZE APP" if capability == control.APP_FREEZE_ENABLE else "UNFREEZE APP"}

    @staticmethod
    def post_app_freeze(browser, form, **headers):
        return browser.post(web.APP_FREEZE_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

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

    def test_web_app_freeze_denies_observer_and_operator(self):
        browser = self.open_browser()
        before = self.status()
        for bundle in (control.OBSERVER, control.OPERATOR):
            _, token = self.issue(self.authority, self.bridge, bundle)
            browser.cookies.set(web.SESSION_COOKIE, token, domain="control.localhost", path="/")
            page = browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('id="tab-system"', page.text)
            self.assertNotIn('id="app-freeze-form"', page.text)
            for capability in control.APP_FREEZE_CAPABILITIES:
                with self.subTest(bundle=bundle, capability=capability):
                    self.bridge.call.reset_mock()
                    self.assert_web_denied(self.post_app_freeze(browser, self.web_form(capability, token=token)))
                    self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list], ["authorize_action"])
                    self.assertEqual(browser.cookies[web.SESSION_COOKIE], token)
        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_web_app_freeze_validates_request_and_separates_scopes(self):
        browser = self.open_browser()
        before = self.status()
        form = self.web_form()
        global_csrf = web._nonce(self.gateway.key, self.token, "freeze")
        self.bridge.call.reset_mock()
        self.assert_web_denied(self.post_app_freeze(browser, form, Host="wrong.localhost:7860"))
        self.assert_web_denied(self.post_app_freeze(browser, form, Origin="http://wrong.localhost:7860"))
        self.assert_web_denied(browser.post(web.APP_FREEZE_PATH, data=form))
        self.assert_web_denied(self.post_app_freeze(browser, {**form, "csrf": "0" * 64}))
        self.assert_web_denied(self.post_app_freeze(browser, {**form, "csrf": global_csrf}))
        self.assert_web_denied(self.post_app_freeze(browser, {**form, "capability": control.FREEZE_ENABLE}))
        self.assert_web_denied(browser.post(web.FREEZE_PATH, data={**form, "csrf": global_csrf},
                                            headers={"Origin": CONTROL_ORIGIN}))
        self.bridge.call.assert_not_called()
        for fields in ({"confirmation": "FREEZE"}, {"confirmation": "freeze app"}, {"confirmation": "FREEZE APP "},
                       {"idempotency_key": "bad"}):
            self.assert_web_denied(self.post_app_freeze(browser, {**form, **fields}), 400)
        self.assertEqual(self.status(), before)
        self.assertEqual(self.audit_events(), [])

    def test_web_app_freeze_and_unfreeze_are_idempotent(self):
        browser = self.open_browser()
        before = self.status()
        form = self.web_form()
        enabled = self.post_app_freeze(browser, form)
        self.assertEqual(enabled.status_code, 200)
        self.assertEqual(enabled.json()["outcome"], "succeeded")
        frozen = self.status()
        self.assertTrue(frozen["app_freeze"]["frozen"])
        self.assertEqual(frozen["changed_at"], before["changed_at"])
        self.assertFalse(frozen["frozen"])
        disable = self.web_form(control.APP_FREEZE_DISABLE)
        self.assert_web_denied(self.post_app_freeze(browser, {**disable, "idempotency_key": form["idempotency_key"]}), 409)
        global_form = {**form, "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
                       "capability": control.FREEZE_ENABLE, "confirmation": "FREEZE"}
        self.assert_web_denied(browser.post(web.FREEZE_PATH, data=global_form, headers={"Origin": CONTROL_ORIGIN}), 409)
        disabled = self.post_app_freeze(browser, disable)
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(disabled.json()["outcome"], "succeeded")
        normal = self.status()
        self.assertFalse(normal["app_freeze"]["frozen"])
        self.assertEqual(normal["changed_at"], before["changed_at"])
        for original, response in ((form, enabled), (disable, disabled)):
            replay = self.post_app_freeze(browser, original)
            self.assertEqual(replay.status_code, 200)
            self.assertEqual(replay.json(), response.json())
        self.assertEqual(self.status(), normal)
        self.assertEqual(len(self.audit_events()), 4)

    def test_web_app_freeze_cancels_at_commit_and_deletes_cookie(self):
        self.assertTrue(self.execute(control.APP_FREEZE_ENABLE)["ok"])
        for invalidate in ("expire", "revoke", "lock", "disconnect"):
            with self.subTest(invalidate=invalidate):
                self.vault_token = self.open_vault()
                request_id, self.token = self.issue(self.authority, self.bridge)
                browser = self.open_browser()
                before = self.status()["app_freeze"]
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
                        # A disconnected caller cannot receive the rejection from the authority.
                        raise BridgeUnavailable("synthetic disconnect before commit")
                    return reply

                with (patch.object(self.vault, "record_control_plane_audit", side_effect=interrupt),
                      patch.object(self.bridge, "call", side_effect=call)):
                    response = self.post_app_freeze(browser, self.web_form(control.APP_FREEZE_DISABLE))
                self.assert_web_denied(response, clear=True)
                self.assertNotIn(web.SESSION_COOKIE, browser.cookies)
                self.assertTrue(self.authority._app_frozen)
                self.assertEqual(self.authority._app_freeze_changed_at, before["changed_at"])
                self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_web_app_freeze_dashboard_and_refresh_use_same_scope_status(self):
        browser = self.open_browser()
        for global_frozen, app_frozen in ((False, False), (False, True), (True, True), (True, False)):
            with self.subTest(global_frozen=global_frozen, app_frozen=app_frozen):
                self.assertTrue(self.execute(control.FREEZE_ENABLE if global_frozen else control.FREEZE_DISABLE)["ok"])
                self.assertTrue(self.execute(control.APP_FREEZE_ENABLE if app_frozen else control.APP_FREEZE_DISABLE)["ok"])
                status = self.status()
                for path in (web.CONTROL_PATH, web.STATUS_SUMMARY_PATH):
                    response = browser.get(path, headers={"Accept": "text/html"})
                    self.assertEqual(response.status_code, 200)
                    page = response.text
                    self.assertIn('id="tab-system"', page)
                    self.assertIn('id="global-freeze-form"', page)
                    self.assertIn("app.freeze.enable, app.freeze.disable", page)
                    self.assertNotIn('class="session-elevation"', page)
                    app = re.search(r'<article[^>]*><div class="card-heading"><h3>Status Portal AI Image Studio '
                                    r'\(/app\)</h3>(.*?)</article>', page, re.S)
                    self.assertIsNotNone(app)
                    card = app[1]
                    self.assertIn(">FROZEN<" if app_frozen else ">NORMAL<", card)
                    self.assertIn(f'datetime="{status["app_freeze"]["changed_at"]}"', card)
                    self.assertIn(" WIB</time>", card)
                    self.assertEqual("ditahan oleh Freeze Global" in card, global_frozen)
                    form = re.search(r'<form id="app-freeze-form"[^>]*>(.*?)</form>', card, re.S)
                    self.assertIsNotNone(form)
                    self.assertIn(f'action="{web.APP_FREEZE_PATH}"', form[0])
                    fields = dict(re.findall(r'name="(\w+)" value="([^"]+)"', form[1]))
                    fields["confirmation"] = re.search(r'pattern="([A-Z ]+)"', form[1])[1]
                    capability = control.APP_FREEZE_DISABLE if app_frozen else control.APP_FREEZE_ENABLE
                    self.assertEqual({**fields, "idempotency_key": ""},
                                     {**self.web_form(capability), "idempotency_key": ""})
                    self.assertTrue(control.valid_execution_key(fields["idempotency_key"]))
                    summary = page.split('id="panel-summary"', 1)[1].split('id="panel-system"', 1)[0]
                    self.assertEqual(">FROZEN<" in summary, app_frozen and not global_frozen)

    def test_app_freeze_survives_session_expiry_and_vault_lock_until_restart(self):
        initial = self.status()
        self.assertFalse(initial["app_freeze"]["frozen"])
        self.assertEqual(datetime.fromisoformat(initial["app_freeze"]["changed_at"]).utcoffset(), timedelta(0))
        changed_at = datetime.fromisoformat(initial["app_freeze"]["changed_at"]) + timedelta(seconds=1)
        with patch.object(control, "datetime", wraps=datetime) as clock:
            clock.now.return_value = changed_at
            self.assertTrue(self.execute(control.APP_FREEZE_ENABLE)["ok"])
        frozen = self.status()
        self.assertEqual(frozen["app_freeze"], {
            "frozen": True, "changed_at": changed_at.isoformat(), "effective_frozen": True,
        })
        self.assertEqual({key: frozen[key] for key in ("frozen", "changed_at")},
                         {key: initial[key] for key in ("frozen", "changed_at")})
        self.assertTrue(self.execute(control.APP_FREEZE_ENABLE)["ok"])
        self.assertEqual(self.status(), frozen)

        self.authority._sessions[self.request_id].deadline = control.monotonic()
        self.authority.expire()
        self.assertFalse(self.bridge.allows(self.token, control.STATUS_READ))
        self.assertTrue(self.vault.is_vault_unlocked(self.vault_token))
        self.assertEqual(self.status(), frozen)
        self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.status(), frozen)

        restarted = control.ControlAuthority()
        self.assertTrue(restarted.bind_bridge())
        self.bridge.call.side_effect = restarted.peer_call
        status = self.status()
        self.assertIs(status["frozen"], False)
        self.assertEqual(status["app_freeze"], {
            "frozen": False, "changed_at": status["changed_at"], "effective_frozen": False,
        })
        self.assertTrue(self.bridge.portal_requests_allowed(scope="/app"))
        self.assertFalse(self.bridge.allows(self.token, control.APP_FREEZE_ENABLE))

    def test_effective_app_state_requires_both_scopes_to_be_normal(self):
        for capability, global_frozen, app_frozen in (
            (control.FREEZE_ENABLE, True, False),
            (control.APP_FREEZE_ENABLE, True, True),
            (control.APP_FREEZE_DISABLE, True, False),
            (control.APP_FREEZE_ENABLE, True, True),
            (control.FREEZE_DISABLE, False, True),
            (control.APP_FREEZE_DISABLE, False, False),
        ):
            with self.subTest(capability=capability):
                before = self.status()
                self.assertTrue(self.execute(capability)["ok"])
                status = self.status()
                self.assertIs(status["frozen"], global_frozen)
                self.assertIs(status["app_freeze"]["frozen"], app_frozen)
                self.assertIs(status["app_freeze"]["effective_frozen"], global_frozen or app_frozen)
                self.assertIs(self.bridge.portal_requests_allowed(), not global_frozen)
                self.assertIs(self.bridge.portal_requests_allowed(scope="/app"), not (global_frozen or app_frozen))
                if capability in control.FREEZE_CAPABILITIES:
                    self.assertEqual(status["app_freeze"]["changed_at"], before["app_freeze"]["changed_at"])
                else:
                    self.assertEqual(status["changed_at"], before["changed_at"])

    def test_app_freeze_idempotency_rejects_action_and_scope_reuse_within_session(self):
        key = uuid4().hex
        enabled = self.execute(control.APP_FREEZE_ENABLE, idempotency_key=key)
        self.assertTrue(enabled["ok"])
        frozen = self.status()
        self.assertEqual(self.execute(control.APP_FREEZE_ENABLE, idempotency_key=key), enabled)
        self.assertEqual(self.status(), frozen)
        for capability in (control.APP_FREEZE_DISABLE, control.FREEZE_ENABLE):
            self.assertEqual(self.execute(capability, idempotency_key=key), {"ok": False, "reason": "conflict"})
        self.assertTrue(self.execute(control.APP_FREEZE_DISABLE)["ok"])
        normal = self.status()
        self.assertEqual(self.execute(control.APP_FREEZE_ENABLE, idempotency_key=key), enabled)
        self.assertEqual(self.status(), normal)
        self.assertEqual(len(self.audit_events()), 4)

        _, other_token = self.issue(self.authority, self.bridge)
        self.assertTrue(self.execute(control.FREEZE_ENABLE, idempotency_key=key, token=other_token)["ok"])
        self.assertEqual(self.execute(control.APP_FREEZE_ENABLE, idempotency_key=key, token=other_token),
                         {"ok": False, "reason": "conflict"})

    def test_app_freeze_requires_sovereign_and_current_epoch(self):
        for bundle in (control.OBSERVER, control.OPERATOR):
            _, token = self.issue(self.authority, self.bridge, bundle)
            for capability in control.APP_FREEZE_CAPABILITIES:
                with self.subTest(bundle=bundle, capability=capability):
                    self.assertFalse(self.bridge.allows(token, capability))
                    self.assertEqual(self.bridge.call("authorize_action", {"token": token, "capability": capability}),
                                     {"ok": False, "session_active": True})
                    self.assertEqual(self.execute(capability, token=token), {"ok": False})
        self.assertEqual(self.execute(control.APP_FREEZE_ENABLE, vault_epoch=self.authority.vault_epoch + 1),
                         {"ok": False})
        self.assertEqual(self.audit_events(), [])

    def test_lock_and_revoke_cancel_app_freeze_after_start_audit(self):
        for invalidate in ("revoke", "lock"):
            with self.subTest(invalidate=invalidate):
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
                    result = pool.submit(self.execute, control.APP_FREEZE_ENABLE, idempotency_key=key)
                    try:
                        self.assertTrue(started.wait(5))
                        self.assertEqual(self.execute(control.APP_FREEZE_ENABLE, idempotency_key=key),
                                         {"ok": False, "reason": "conflict"})
                        if invalidate == "revoke":
                            self.assertTrue(pool.submit(self.authority.revoke, self.vault_token, request_id).result(3))
                        else:
                            pool.submit(self.authority.lock_vault, self.vault_token).result(3)
                    finally:
                        resume.set()
                    decision = result.result(5)
                self.assertEqual(decision["outcome"], "rejected")
                self.assertEqual(decision["reason"], "denied")
                self.assertEqual(self.status(), before)
                self.assertEqual(self.audit_events()[-1]["details"]["outcome"], "rejected")

    def test_elapsed_commit_deadline_and_ipc_loss_cancel_app_unfreeze(self):
        self.assertTrue(self.execute(control.APP_FREEZE_ENABLE)["ok"])
        before = self.status()
        record = self.vault.record_control_plane_audit
        body = self.freeze_body(control.APP_FREEZE_DISABLE)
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
            self.assertEqual(self.execute(control.APP_FREEZE_DISABLE)["outcome"], "rejected")
        self.assertTrue(self.authority._app_frozen)
        self.assertEqual(self.status(), {"ok": False})
        self.assertFalse(self.bridge.portal_requests_allowed(scope="/app"))

    def test_failed_start_audit_prevents_mutation_and_redacts_errors(self):
        record = self.vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(self.vault_token)
            record(event, *args)

        before = self.status()
        with (patch.object(self.vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs("control_plane", level="ERROR") as logged):
            decision = self.execute(control.APP_FREEZE_ENABLE)
        self.assertEqual(decision["outcome"], "failed")
        self.assertEqual(decision["reason"], "storage")
        self.assertNotIn(self.vault_token, str(decision) + "\n".join(logged.output))
        self.assertEqual(self.status(), before)
        self.assertEqual([event["action"] for event in self.audit_events()], ["CONTROL_EXECUTE"])

    def test_audit_records_only_allowlisted_app_freeze_details(self):
        expected, keys = [], []
        for capability in control.APP_FREEZE_CAPABILITIES:
            key = uuid4().hex
            keys.append(key)
            result = self.execute(capability, idempotency_key=key)
            self.assertTrue(result["ok"])
            for action, outcome in (("CONTROL_EXECUTE_START", "started"), ("CONTROL_EXECUTE", "succeeded")):
                expected.append((action, {"outcome": outcome, "capability": capability,
                                          "correlation_id": result["execution_id"]}))
        self.assertEqual([(event["action"], event["details"]) for event in self.audit_events()], expected)
        log = self.audit.read_text(encoding="utf-8")
        for secret in (self.token, self.vault_token, self.credentials.secret.hex(), *keys):
            self.assertNotIn(secret, log)
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("approve", "approved", control.APP_FREEZE_ENABLE, uuid4())
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("execute_start", "started", self.token, uuid4())

    def test_dev_vault_preserves_import_isolation(self):
        tree = ast.parse(Path(self.vault.__file__).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        imported.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {"main", "auth", "bank_service", "billing", "settings_store", "credit_system", "generator",
                     "ui", "bank_portal", "work_portal", "work_service", "vault"}
        self.assertFalse({name.split(".")[0] for name in imported} & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in imported))

    def test_real_ipc_transports_app_freeze_actions_and_combined_status(self):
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
                    for capability in control.APP_FREEZE_CAPABILITIES:
                        self.assertTrue(bridge.allows(token, capability))
                        authorization = bridge.call("authorize_action", {"token": token, "capability": capability})
                        self.assertTrue(authorization["ok"])
                        body = self.freeze_body(capability, token=token, vault_epoch=authorization["vault_epoch"])
                        self.assertTrue(bridge.call("execute_freeze", body)["ok"])
                        status = bridge.call("freeze_status", {})
                        expected = capability == control.APP_FREEZE_ENABLE
                        self.assertIs(status["frozen"], False)
                        self.assertIs(status["app_freeze"]["frozen"], expected)
                        self.assertIs(status["app_freeze"]["effective_frozen"], expected)
                        self.assertTrue(bridge.portal_requests_allowed())
                        self.assertIs(bridge.portal_requests_allowed(scope="/app"), not expected)
                finally:
                    bridge.close()
            finally:
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())


class AppFreezeMiddlewareTests(unittest.TestCase):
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
        self.bridge = BridgeClient(BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16)), None, None, 2)
        self.bridge.call = Mock()
        self.app.state.control_plane_client = self.bridge
        self.set_status(app_frozen=True)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 12345),
                                 follow_redirects=False)
        self.addCleanup(self.client.close)

    @staticmethod
    def mount_portal(app, _demo, *, path, **_kwargs):
        portal = FastAPI()

        @portal.get("/")
        def home():
            return {"portal": path}

        if path == "/app":
            @portal.get("/gradio_api/session")
            def session(request: Request):
                from auth import require_session

                return require_session(request.cookies.get("app-session"))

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
            "ok": True, "frozen": global_frozen,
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

    def test_app_paths_are_matched_by_segment_after_normalization(self):
        for path in ("/app", "/app/", "/APP", "/ApP//assets//image.png", "/%61PP%2F%2Fextra", "//ApP///"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(f"http://127.0.0.1:7860{path}").status_code, 503)
        for path in ("/app2", "/application", "/api/app/health", "/api/other/app"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
        root = self.client.get("/")
        self.assertEqual(root.status_code, 307)
        self.assertEqual(root.headers["location"], "/app/")
        self.assertEqual(self.client.get("/", follow_redirects=True).status_code, 503)

    def test_app_api_denials_are_json_without_an_accept_header(self):
        for method, path in (("POST", "/ApP//GrAdIo_ApI///queue/join"), ("POST", "/app/login"),
                             ("GET", "/app/config/"), ("GET", "/app/openapi.json"),
                             ("GET", "/app/manifest.json"), ("GET", "/app/monitoring/summary")):
            with self.subTest(method=method, path=path):
                self.assert_frozen_api(self.client.request(method, path))
        self.assert_frozen_api(self.client.get("/app/", headers={"Accept": "application/json"}))

    def test_app_freeze_leaves_other_portals_and_recovery_routes_available(self):
        for portal in ("bank", "work", "vault"):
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
        deletion = self.client.post("/vault/api/account-deletion/preview", json={"username": "app_admin"})
        self.assertEqual(deletion.status_code, 401)
        with patch.object(self.main, "audit_vault_backup") as audit:
            backup = self.client.post("/vault/api/backup/restore/execute")
        self.assertEqual(backup.status_code, 400)
        audit.assert_called_once_with("VAULT_BACKUP_RESTORE", False, "CONFIRMATION_REQUIRED", required=True)
        self.bridge.call.assert_not_called()

    def test_new_app_websocket_upgrades_are_denied_until_unfreeze(self):
        with self.assertRaises(WebSocketDenialResponse) as denied:
            with self.client.websocket_connect("/APP//QUEUE/join"):
                self.fail("The frozen WebSocket upgrade was accepted")
        self.assert_frozen_api(denied.exception)

        with self.client.websocket_connect("/work/queue/join") as websocket:
            self.assertEqual(websocket.receive_json(), {"portal": "/work"})
        self.set_status()
        with self.client.websocket_connect("/app/queue/join") as websocket:
            self.assertEqual(websocket.receive_json(), {"portal": "/app"})

    def test_global_and_app_freeze_priority_matrix(self):
        for global_frozen, app_frozen in ((False, False), (False, True), (True, True), (True, False)):
            with self.subTest(global_frozen=global_frozen, app_frozen=app_frozen):
                self.set_status(global_frozen=global_frozen, app_frozen=app_frozen)
                self.bridge.call.reset_mock()
                app_status = 503 if global_frozen or app_frozen else 200
                other_status = 503 if global_frozen else 200
                for path, expected in (("/app/", app_status), ("/bank/", other_status), ("/work/", other_status),
                                       ("/api/bank/health", other_status)):
                    self.assertEqual(self.client.get(path).status_code, expected, path)
                self.assertEqual(
                    [call.args for call in self.bridge.call.call_args_list],
                    [("freeze_status", {}), ("bank_freeze_status", {}), ("freeze_status", {}), ("bank_freeze_status", {})],
                )

    def test_app_session_and_files_survive_freeze_and_unfreeze(self):
        import auth

        with TemporaryDirectory(prefix="celeste-app-session-") as data:
            root = Path(data)
            with patch.multiple(auth, USERS_PATH=str(root / "users.json"), USERS_FOLDER=str(root / "users"),
                                SESSIONS_PATH=str(root / "sessions.json"), _sessions={}, _vaults={},
                                _sessions_loaded=False, _sessions_file_sig=None, _sync_to_dev_vault=Mock()):
                password = "synthetic app freeze password"
                ok, message, token = auth.setup_first_admin("app_admin", password, password)
                self.assertTrue(ok, message)
                self.client.cookies.set("app-session", token)
                self.set_status()
                path = "/app/gradio_api/session"
                before = self.client.get(path)
                self.assertEqual(before.status_code, 200)
                self.assertEqual(before.json()["username"], "app_admin")
                (root / "credit_ledger.json").write_text('{"version":3,"users":{}}', encoding="utf-8")
                (root / "app_billing.json").write_text('{"invoices":{}}', encoding="utf-8")
                files = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.glob("*.json")}

                self.set_status(app_frozen=True)
                denied = self.client.get(path)
                self.assert_frozen_api(denied)
                self.assertNotIn("set-cookie", denied.headers)
                self.set_status()
                self.assertEqual(self.client.get(path).json(), before.json())
                self.assertEqual(self.client.cookies["app-session"], token)
                self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.glob("*.json")}, files)

    def test_uncertain_status_and_ipc_disconnect_fail_closed(self):
        for status in ({"ok": False}, {"ok": True, "frozen": None}):
            with self.subTest(status=status):
                self.bridge.call.side_effect = None
                self.bridge.call.return_value = status
                for path in ("/app/", "/bank/", "/work/", "/api/bank/health"):
                    self.assertEqual(self.client.get(path).status_code, 503)
        for app_status in ({}, {"frozen": False}, {"frozen": False, "effective_frozen": True}):
            with self.subTest(app_status=app_status):
                self.set_status()
                default_respond = self.bridge.call.side_effect

                def app_malformed(op, body, _app_status=app_status, _default=default_respond):
                    if op == "freeze_status":
                        return {"ok": True, "frozen": False, "app_freeze": _app_status}
                    return _default(op, body)

                self.bridge.call.side_effect = app_malformed
                self.assertEqual(self.client.get("/app/").status_code, 503)
                self.assertEqual(self.client.get("/api/bank/health").status_code, 200)

        self.set_status()
        self.assertEqual(self.client.get("/app/").status_code, 200)
        self.bridge.call.side_effect = BridgeUnavailable("synthetic IPC disconnect")
        self.assert_frozen_api(self.client.get("/app/gradio_api/queue/status"))
        self.assert_frozen_api(self.client.get("/api/bank/health"))
        self.assertEqual(self.client.get("/work/").status_code, 503)
        self.assertEqual(self.client.get("/vault/").status_code, 200)

    def test_standalone_admits_requests_without_freeze_status_checks(self):
        # --standalone serves the app without attaching an IPC client.
        del self.app.state.control_plane_client
        with (patch.object(self.main, "_get_portal_app", return_value=self.app),
              patch.object(BridgeClient, "connect") as connect, patch.object(uvicorn, "run") as serve,
              patch("builtins.print")):
            self.main._serve_portal(paired=False)
        serve.assert_called_once()
        self.assertIs(serve.call_args.args[0], self.app)
        self.assertEqual(self.client.get("/app/").status_code, 200)
        self.assertEqual(self.client.get("/api/bank/health").status_code, 200)
        connect.assert_not_called()
        self.bridge.call.assert_not_called()

    def test_browser_503_is_dark_and_does_not_expose_internal_terms(self):
        response = self.client.get("/app/", headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertTrue(response.headers["content-type"].startswith("text/html"))
        self.assertIn("<h1>Akses Dihentikan Sementara</h1>", response.text)
        self.assertIn("STATUS · 503", response.text)
        self.assertIn("color-scheme: dark", response.text)
        for term in ("control plane", "sovereign", "vault", "7861", "freeze", "frozen", "ipc", "paired"):
            self.assertNotIn(term, response.text.lower())


if __name__ == "__main__":
    unittest.main()
