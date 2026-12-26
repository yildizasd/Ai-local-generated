"""Sovereign approval, paired portal admission, and the Vault's Freeze commit."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from importlib import import_module, util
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

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import gradio as gr
import uvicorn

import config
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeServer, BridgeUnavailable


ROOT = Path(__file__).resolve().parents[1]
CONTROL_ORIGIN = "http://control.localhost:7860"
VAULT_ORIGIN = "http://127.0.0.1:7861"
STATUS = "/control/api/status"
MASTER = "synthetic Sovereign Vault password"
BACKUP_PASSWORD = "synthetic separate backup password"
PORTAL_PASSWORD = "synthetic portal password"


class SovereignTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-sovereign-")))
        isolated_config = SimpleNamespace(**(vars(config) | {
            "DATA_FOLDER": str(self.root), "USERS_FOLDER": str(self.root / "users"),
            "USERS_PATH": str(self.root / "users.json"), "SETTINGS_PATH": str(self.root / "app_settings.json"),
            "ENABLE_LAN": False, "SERVER_PORT": 7860,
        }))
        demo = SimpleNamespace(queue=lambda: None)
        stack.enter_context(patch.dict(sys.modules, {
            "config": isolated_config,
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=str(self.root)),
            "ui": SimpleNamespace(demo=demo),
            "vault": SimpleNamespace(VAULT_CSS="", VAULT_JS="", vault_demo=demo),
            "work_portal": SimpleNamespace(WORK_JS="", work_demo=demo),
        }))
        for name in ("settings_store", "auth", "bank_service", "credit_system", "work_service", "billing",
                     "dev_vault", "control_plane", "control_plane_actions", "control_plane_status", "control_plane_web"):
            sys.modules.pop(name, None)
        self.control = import_module("control_plane")
        self.web = import_module("control_plane_web")
        self.vault = import_module("dev_vault")
        self.audit = self.root / "dev_vault_audit.jsonl"
        self.vault.VAULT_AUDIT_LOG_PATH = str(self.audit)
        self.auth = import_module("auth")
        self.bank = import_module("bank_service")
        self.work = import_module("work_service")

        ok, _, self.vault_token, _ = self.vault.initialize_vault(MASTER, MASTER)
        self.assertTrue(ok)
        self.authority = self.control.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        self.gateway = self.web.ControlBrowser()

        spec = util.spec_from_file_location("sovereign_test_main", ROOT / "main.py")
        main = util.module_from_spec(spec)
        with (patch.object(gr, "mount_gradio_app", side_effect=self.mount_portal),
              patch.object(self.web, "ControlBrowser", return_value=self.gateway),
              patch.object(BridgeClient, "connect") as connect):
            spec.loader.exec_module(main)
            self.app = main.app
            connect.assert_not_called()
        self.app.state.control_plane_client = self.bridge
        self.browser = self.client(stack, self.app, CONTROL_ORIGIN)
        self.portals = self.client(stack, self.app, "http://127.0.0.1:7860")

        vault_app = FastAPI()
        self.web.install_vault_control_panel(vault_app, self.authority, "127.0.0.1:7861")

        @vault_app.get("/")
        def vault_home():
            return {"vault": True}

        @vault_app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.operator = self.client(stack, vault_app, VAULT_ORIGIN)
        self.assertEqual(self.operator.get("/").status_code, 200)
        self.assertIn("Buka panel persetujuan", self.operator.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).text)

    def mount_portal(self, app, _demo, *, path, **_kwargs):
        portal = FastAPI()
        name = path.lstrip("/")
        session_validators = {
            "app": self.auth.get_session_user, "bank": self.bank.get_bank_session_user,
            "work": lambda token: self.work.resolve_work_session(token)[1],
        }

        @portal.get("/")
        def home():
            return {"portal": name}

        @portal.get("/gradio_api/session")
        def session(request: Request):
            valid = bool(session_validators[name](request.cookies.get(f"{name}-session")))
            return JSONResponse({"active": valid}, status_code=200 if valid else 401)

        app.mount(path, portal)
        return app

    @staticmethod
    def client(stack, app, origin):
        # HTTPX sends Secure cookies over HTTPS. The gateway expects a loopback HTTP Origin.
        client = TestClient(app, base_url=origin.replace("http:", "https:"), client=("127.0.0.1", 12345),
                            follow_redirects=False)
        stack.callback(client.close)
        return client

    def hidden(self, markup, name):
        match = re.search(rf'name="{name}" value="([a-f0-9]+)"', markup)
        self.assertIsNotNone(match, f"Field {name} missing")
        return match[1]

    def request_access(self, bundle):
        csrf = self.hidden(self.browser.get(self.web.CONTROL_PATH).text, "csrf")
        response = self.browser.post("/control/request-access", data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN})
        self.assertIn('<option value="Sovereign">Sovereign</option>', response.text)
        pending = self.browser.post("/control/request", data={"csrf": csrf, "bundle": bundle},
                                    headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(pending.status_code, 303)
        self.pending_cookie = self.browser.cookies[self.web.PENDING_COOKIE]
        panel = self.operator.get(self.web.PANEL_PATH)
        self.assertEqual(panel.status_code, 200)
        approve_path = re.escape(self.web.PANEL_PATH + "approve")
        approval = re.search(rf'<form method="post" action="{approve_path}">(.*?)</form>', panel.text, re.S)
        self.assertIsNotNone(approval, "Approval form missing")
        self.public_id = self.hidden(approval[1], "request_id")
        return panel

    def operator_action(self, action):
        panel = self.operator.get(self.web.PANEL_PATH)
        fields = {"csrf": self.hidden(panel.text, "csrf"), "request_id": self.public_id}
        return self.operator.post(self.web.PANEL_PATH + action, data=fields, headers={"Origin": VAULT_ORIGIN})

    def issue(self, bundle="Sovereign"):
        self.request_access(bundle)
        self.assertEqual(self.operator_action("approve").status_code, 303)
        csrf = self.hidden(self.browser.get(self.web.CONTROL_PATH).text, "csrf")
        response = self.browser.post("/control/redeem", data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(response.status_code, 303)
        self.token = self.browser.cookies[self.web.SESSION_COOKIE]

    def form(self, capability=None):
        if capability is not None:
            return {"csrf": self.web._nonce(self.gateway.key, self.token, "freeze"),
                    "idempotency_key": uuid4().hex, "capability": capability,
                    "confirmation": "FREEZE" if capability == self.control.FREEZE_ENABLE else "UNFREEZE"}
        page = self.browser.get(self.web.CONTROL_PATH)
        form = re.search(r'<form id="global-freeze-form"[^>]*>(.*?)</form>', page.text, re.S)
        self.assertIsNotNone(form)
        fields = dict(re.findall(r'name="(\w+)" value="([^"]+)"', form[1]))
        fields["confirmation"] = re.search(r'pattern="(UNFREEZE|FREEZE)"', form[1])[1]
        return fields

    def post(self, form, **headers):
        return self.browser.post(self.web.FREEZE_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def assert_invalidated(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(self.web.SESSION_COOKIE, self.browser.cookies)

    def events(self):
        return [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()
                if "CONTROL_EXECUTE" in line]

    def test_observer_and_operator_denied_both_actions(self):
        for bundle in (self.control.OBSERVER, self.control.OPERATOR):
            with self.subTest(bundle=bundle):
                self.issue(bundle)
                self.assertNotIn('id="global-freeze-form"', self.browser.get(self.web.CONTROL_PATH).text)
                for capability in self.control.FREEZE_CAPABILITIES:
                    self.assertEqual(self.post(self.form(capability)).status_code, 403)
                    decision = self.authority.peer_call("execute_freeze", {
                        "token": self.token, "capability": capability, "vault_epoch": self.authority.vault_epoch,
                        "idempotency_key": uuid4().hex, "commit_deadline": self.control.monotonic() + 0.5,
                    })
                    self.assertFalse(decision["ok"])
                self.assertEqual(self.browser.cookies[self.web.SESSION_COOKIE], self.token)
                self.browser.cookies.delete(self.web.SESSION_COOKIE)
        self.assertTrue(self.bridge.portal_requests_allowed())
        self.assertEqual(self.events(), [])

    def test_approval_displays_warning_and_all_capabilities_before_approve(self):
        panel = self.request_access(self.control.SOVEREIGN)
        before_approve = panel.text.split("Setujui")[0]
        self.assertIn("Peringatan Sovereign", before_approve)
        self.assertIn('class="sovereign-warning"', before_approve)
        self.assertEqual(re.findall(r"<li><code>([^<]+)</code></li>", before_approve), [
            "control.status.read", "system.freeze.enable", "system.freeze.disable", "app.freeze.enable",
            "app.freeze.disable", "bank.freeze.enable", "bank.freeze.disable", "work.freeze.enable",
            "work.freeze.disable", "work.admin.session.revoke", "work.economy.policy",
        ])
        pending = self.browser.get(self.web.CONTROL_PATH)
        self.assertIn(self.public_id, pending.text)
        self.assertNotIn(self.web.SESSION_COOKIE, self.browser.cookies)
        self.assertEqual(self.browser.get("/control/pairing.txt").status_code, 403)
        self.assertEqual(self.operator.get(f"/control-access/pairing/{self.public_id}.txt").status_code, 403)

    def test_freeze_and_unfreeze_gate_portals_with_valid_sessions(self):
        self.issue()
        self.assertIn("Aktifkan Freeze Global", self.browser.get(self.web.CONTROL_PATH).text)
        for portal, create_account in (("app", self.auth.setup_first_admin), ("bank", self.bank.setup_first_bank_admin),
                                       ("work", self.work.setup_first_work_admin)):
            ok, message, token = create_account(f"{portal}_admin", PORTAL_PASSWORD, PORTAL_PASSWORD)
            self.assertTrue(ok, message)
            self.portals.cookies.set(f"{portal}-session", token)
            self.assertEqual(self.portals.get(f"/{portal}/gradio_api/session").json(), {"active": True})
        for path, contents in (("credit_ledger.json", {"version": 3, "users": {}}),
                               ("bank_ledger.json", {"accounts": {"bank_admin": {"balance_rp": 41000}}})):
            (self.root / path).write_text(json.dumps(contents), encoding="utf-8")

        def state_files():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.glob("*.json")}

        before = state_files()
        initial = self.browser.get(STATUS).json()["freeze"]
        self.assertFalse(initial["frozen"])
        self.assertEqual(self.post(self.form()).status_code, 200)
        self.assertTrue(self.browser.get(STATUS).json()["freeze"]["frozen"])
        dashboard = self.browser.get(self.web.CONTROL_PATH).text
        for label in ("FROZEN", "Terakhir diubah", "WIB", "Pulihkan Layanan (Unfreeze)"):
            self.assertIn(label, dashboard)
        for portal in ("app", "bank", "work"):
            for path in (f"/{portal}", f"/{portal}/"):
                response = self.portals.get(path)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertTrue(response.headers["content-type"].startswith("text/html"))
                self.assertIn("<h1>Akses Dihentikan Sementara</h1>", response.text)
                self.assertIn("STATUS · 503", response.text)
                for internal in ("control plane", "sovereign", "vault", "7861", "freeze"):
                    self.assertNotIn(internal, response.text.lower())
            self.assert_frozen_api(f"/{portal}/gradio_api/session")
        self.assert_frozen_api("/api/bank/health")
        self.assert_frozen_api("/api/bank/tax-info")
        self.assertEqual(state_files(), before)
        self.assertEqual(self.post(self.form()).status_code, 200)
        self.assertIn("NORMAL", self.browser.get(self.web.CONTROL_PATH).text)
        self.assertEqual(state_files(), before)
        for portal in ("app", "bank", "work"):
            self.assertEqual(self.portals.get(f"/{portal}/").status_code, 200)
            self.assertEqual(self.portals.get(f"/{portal}/gradio_api/session").json(), {"active": True})
        self.assertEqual(self.portals.get("/api/bank/health").status_code, 200)

    def assert_frozen_api(self, path):
        response = self.portals.get(path)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {"error": "service_frozen"})

    def test_control_vault_and_backup_bypass_freeze(self):
        self.issue()
        self.assertEqual(self.post(self.form()).status_code, 200)
        self.assertEqual(self.browser.get(self.web.CONTROL_PATH).status_code, 200)
        self.assertEqual(self.browser.get(self.web.STATUS_SUMMARY_PATH).status_code, 200)
        self.assertEqual(self.operator.get(self.web.PANEL_PATH).status_code, 200)
        self.assertEqual(self.operator.get("/").status_code, 200)
        self.bridge.call.reset_mock()
        self.assertEqual(self.portals.get("/vault/").status_code, 200)
        for name in ("preview", "execute"):
            response = self.portals.post(f"/vault/api/account-deletion/{name}",
                                         json={"username": "example", "confirm_username": "example"})
            self.assertEqual(response.status_code, 401)
        export = self.portals.post("/vault/api/backup/export", json={"backup_password": BACKUP_PASSWORD},
                                   headers={"X-Vault-Token": self.vault_token})
        self.assertEqual(export.status_code, 200)
        preview = self.portals.post("/vault/api/backup/restore/preview", data={"backup_password": BACKUP_PASSWORD},
                                    files={"file": ("backup.cvault", export.content)})
        self.assertEqual(preview.status_code, 200)
        self.bridge.call.assert_not_called()

    def test_replay_does_not_change_status_timestamp_or_duplicate_audit(self):
        self.issue()
        enable = self.form()
        first = self.post(enable)
        self.assertEqual(first.status_code, 200)
        frozen = self.browser.get(STATUS).json()["freeze"]
        self.assertEqual(self.post(enable).json(), first.json())
        self.assertEqual(self.browser.get(STATUS).json()["freeze"], frozen)
        disable = self.form()
        self.assertEqual(self.post({**disable, "idempotency_key": enable["idempotency_key"]}).status_code, 409)
        self.assertEqual(self.post(disable).status_code, 200)
        normal = self.browser.get(STATUS).json()["freeze"]
        self.assertNotEqual(frozen["changed_at"], normal["changed_at"])
        self.assertEqual(self.post(enable).json(), first.json())
        self.assertEqual(self.browser.get(STATUS).json()["freeze"], normal)
        self.assertEqual(len(self.events()), 4)

    def test_lock_and_revoke_between_audit_start_and_commit_abort(self):
        for invalidate in ("revoke", "lock"):
            with self.subTest(invalidate=invalidate):
                self.issue()
                form = self.form()
                started, resume = Event(), Event()
                record = self.vault.record_control_plane_audit

                def pause(event, *args):
                    record(event, *args)
                    if event == "execute_start":
                        started.set()
                        self.assertTrue(resume.wait(5))

                with (patch.object(self.vault, "record_control_plane_audit", side_effect=pause),
                      ThreadPoolExecutor(max_workers=1) as pool):
                    result = pool.submit(self.post, form)
                    try:
                        self.assertTrue(started.wait(5))
                        if invalidate == "lock":
                            self.authority.lock_vault(self.vault_token)
                        else:
                            self.assertEqual(self.operator_action("revoke").status_code, 303)
                    finally:
                        resume.set()
                    self.assert_invalidated(result.result(timeout=5))
                self.assertTrue(self.bridge.portal_requests_allowed())
                self.assertEqual(self.events()[-1]["details"]["outcome"], "rejected")

    def test_ipc_loss_denies_unfreeze_and_fails_closed(self):
        self.issue()
        self.assertEqual(self.post(self.form()).status_code, 200)
        disable = self.form()
        stale_cookie = next(cookie for cookie in self.browser.cookies.jar if cookie.name == self.web.SESSION_COOKIE)
        record = self.vault.record_control_plane_audit

        def disconnect(event, *args):
            record(event, *args)
            if event == "execute_start":
                self.authority.mark_bridge_lost()

        with patch.object(self.vault, "record_control_plane_audit", side_effect=disconnect):
            self.assert_invalidated(self.post(disable))
        self.assertTrue(self.authority._frozen)
        self.assertEqual(self.events()[-1]["details"]["outcome"], "rejected")
        self.bridge.call.side_effect = BridgeUnavailable
        self.browser.cookies.jar.set_cookie(stale_cookie)
        self.assert_invalidated(self.post(disable))
        self.assert_frozen_api("/api/bank/health")
        self.assertEqual(self.portals.get("/vault/").status_code, 200)

    def test_csrf_host_origin_and_confirmation_validation(self):
        self.issue()
        form = self.form()
        self.bridge.call.reset_mock()
        self.assertEqual(self.post({**form, "csrf": "0" * 64}).status_code, 403)
        self.assertEqual(self.post(form, Host="other.localhost:7860").status_code, 403)
        self.assertEqual(self.post(form, Origin="http://localhost:7860").status_code, 403)
        self.assertEqual(self.browser.post(self.web.FREEZE_PATH, data=form).status_code, 403)
        self.bridge.call.assert_not_called()
        self.assertEqual(self.post({**form, "confirmation": "UNFREEZE"}).status_code, 400)
        self.assertEqual(self.post({k: v for k, v in form.items() if k != "idempotency_key"}).status_code, 400)
        self.assertTrue(self.bridge.portal_requests_allowed())
        self.assertEqual(self.events(), [])

    def test_audit_allowlist_and_redaction(self):
        pairing_code = token_hex(8)
        with patch.object(self.control, "token_hex", return_value=pairing_code):
            self.issue()
        form = self.form()
        dashboard = self.browser.get(self.web.CONTROL_PATH).text
        response = self.post(form)
        self.assertEqual(response.status_code, 200)
        disable = self.post(self.form())
        self.assertEqual(disable.status_code, 200)
        audit = self.audit.read_text(encoding="utf-8")
        for secret in (self.token, self.vault_token, pairing_code, self.pending_cookie,
                       self.operator.cookies[self.web.VAULT_COOKIE], self.credentials.secret.hex(), MASTER):
            for content in (audit, dashboard, response.text, disable.text):
                self.assertNotIn(secret, content)
        for secret in (form["idempotency_key"], form["csrf"]):
            self.assertNotIn(secret, audit)
        expected = [(capability, result.json()["execution_id"], outcome)
                    for capability, result in zip(self.control.FREEZE_CAPABILITIES, (response, disable), strict=True)
                    for outcome in ("started", "succeeded")]
        for event, (capability, execution_id, outcome) in zip(self.events(), expected, strict=True):
            self.assertEqual(event["details"], {"outcome": outcome, "capability": capability,
                                                "correlation_id": execution_id})
        with self.assertRaises(ValueError):
            self.vault.record_control_plane_audit("execute", "succeeded", self.token, uuid4())

    def test_audit_start_failure_leaves_system_normal(self):
        self.issue()
        form = self.form()
        record = self.vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(MASTER)
            return record(event, *args)

        with (patch.object(self.vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs("control_plane", level="ERROR") as logged):
            response = self.post(form)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(MASTER, "\n".join(logged.output) + response.text)
        self.assertTrue(self.bridge.portal_requests_allowed())

    def test_standalone_and_paired_restart_start_normal(self):
        self.issue()
        self.assertEqual(self.post(self.form()).status_code, 200)
        del self.app.state.control_plane_client
        for portal in ("app", "bank", "work"):
            self.assertEqual(self.portals.get(f"/{portal}/").status_code, 200)
        restarted = self.control.ControlAuthority()
        self.assertTrue(restarted.bind_bridge())
        self.bridge.call.side_effect = restarted.peer_call
        self.app.state.control_plane_client = self.bridge
        self.assertEqual(self.portals.get("/api/bank/health").status_code, 200)
        self.assert_invalidated(self.browser.get(STATUS))

    def test_real_ipc_transports_freeze_status_and_mutation(self):
        authority = self.control.ControlAuthority()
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
            bridge.call("request", {"bundle": "Sovereign"})
            public_id, _ = authority.operator_panel(self.vault_token)["pending"][0]
            self.assertTrue(authority.operator_action(self.vault_token, "approve", public_id))
            request_id = authority._operator_request_id(public_id)
            grant = bridge.call("poll", {"request_id": request_id})["grant_id"]
            self.token = bridge.call("redeem", {"grant_id": grant})["token"]
            self.browser.cookies.set(self.web.SESSION_COOKIE, self.token)
            self.assertTrue(bridge.allows(self.token, self.control.FREEZE_ENABLE))
            self.assertTrue(bridge.portal_requests_allowed())
            self.assertEqual(self.post(self.form()).status_code, 200)
            self.assert_frozen_api("/api/bank/health")
            self.assertEqual(self.post(self.form()).status_code, 200)
            self.assertTrue(bridge.portal_requests_allowed())


if __name__ == "__main__":
    unittest.main()
