"""Browser-facing Control Plane routes and the paired Vault's real unlock callback."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import importlib.util
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import time, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import gradio as gr
import uvicorn

import account_dropdown  # Keep the custom Gradio component importable during isolated mounts.


ROOT = Path(__file__).resolve().parents[1]
CONTROL_ORIGIN = "http://control.localhost:7860"
VAULT_ORIGIN = "http://127.0.0.1:7861"
CONTROL = "/control/"
PANEL = "/control-access/"
STATUS = CONTROL + "api/status"
MASTER = "synthetic browser Vault password"


def hidden(response, name):
    match = re.search(rf'name="{name}" value="([a-f0-9]+)"', response.text)
    if match is None:
        raise AssertionError(f"Missing field {name} (HTTP {response.status_code})")
    return match.group(1)


class BrowserAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory(prefix="celeste-web-import-")
        cls.addClassCleanup(temporary.cleanup)
        config = SimpleNamespace(DATA_FOLDER=temporary.name, USERS_FOLDER=temporary.name,
                                 ENABLE_LAN=False, SERVER_PORT=7860)
        demo = SimpleNamespace(queue=lambda: None)
        stubs = {
            "config": config,
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=temporary.name),
            "bank_service": SimpleNamespace(gateway_get_tax_info=lambda: {}),
            "ui": SimpleNamespace(demo=demo),
            "work_portal": SimpleNamespace(work_demo=demo, WORK_JS=""),
        }
        names = ("dev_vault", "vault", "control_plane", "control_plane_web")
        with patch.dict(sys.modules, stubs):
            for name in names:
                sys.modules.pop(name, None)
            import control_plane
            import control_plane_ipc
            import control_plane_web
            import dev_vault
            import vault

            cls.modules = {**stubs, **{name: sys.modules[name] for name in names}}
            cls.authority_module = control_plane
            cls.ipc = control_plane_ipc
            cls.web = control_plane_web
            cls.backend = dev_vault
            cls.vault_ui = vault

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, self.modules))
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-web-")))
        stack.enter_context(patch.multiple(
            self.backend, _vault_sessions={}, VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_INBOX_PATH=str(root / "dev_vault_inbox.enc.json"),
            VAULT_INBOX_KEY_PATH=str(root / ".dev_vault_inbox.key"),
            VAULT_INBOX_PUBKEY_PATH=str(root / "dev_vault_inbox.pub.json"),
            VAULT_AUDIT_LOG_PATH=str(root / "dev_vault_audit.jsonl"),
        ))
        self.now = 10_000.0
        stack.enter_context(patch.object(self.backend, "time", SimpleNamespace(
            monotonic=lambda: self.now, time=time, sleep=sleep,
        )))
        for module in (self.authority_module, self.web):
            stack.enter_context(patch.object(module, "monotonic", side_effect=lambda: self.now))
        stack.enter_context(patch.object(self.vault_ui, "_control_authority", None))
        ok, _, initial, _ = self.backend.initialize_vault(MASTER, MASTER)
        self.assertTrue(ok)
        self.backend.lock_vault(initial)

        spec = importlib.util.spec_from_file_location("browser_test_main", ROOT / "main.py")
        main = importlib.util.module_from_spec(spec)
        with (patch.object(gr, "mount_gradio_app", side_effect=lambda app, *_a, **_kw: app),
              patch.object(self.vault_ui.vault_demo, "queue")):
            spec.loader.exec_module(main)
            self.main_app = main.app
        self.credentials = self.ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.vault_app = self.vault_ui.create_paired_vault_app(self.credentials)
        self.authority = self.vault_app.state.control_plane_authority
        self.assertTrue(self.authority.bind_bridge())
        # Use the real BridgeClient.allows implementation with a deterministic authority clock.
        bridge = self.ipc.BridgeClient(self.credentials, None, None, 2)
        bridge.call = Mock(side_effect=self.authority.peer_call)
        self.bridge = bridge
        self.main_app.state.control_plane_client = bridge
        self.browser = self.client(self.main_app, CONTROL_ORIGIN)
        self.operator = self.client(self.vault_app, VAULT_ORIGIN)

    def client(self, app, origin, peer="127.0.0.1"):
        browser = TestClient(app, base_url=origin, client=(peer, 12345), follow_redirects=False)
        # HTTPX does not apply the browser's Secure-cookie exception for loopback HTTP.
        # Send the same cookie jar over a simulated secure transport while keeping Origin literal.
        browser.base_url = origin.replace("http:", "https:")
        self.addCleanup(browser.close)
        return browser

    def post(self, browser, path, fields, **headers):
        origin = VAULT_ORIGIN if browser is self.operator else CONTROL_ORIGIN
        return browser.post(path, data=fields, headers={"Origin": origin, **headers})

    def unlock(self):
        response = self.operator.get("/")
        self.assertEqual(response.status_code, 200)
        if "set-cookie" in response.headers:
            self.assertIn("Secure", response.headers["set-cookie"])
        self.assertIn(self.web.VAULT_COOKIE, self.operator.cookies)
        response = self.operator.post("/gradio_api/run/handle_unlock", headers={"Origin": VAULT_ORIGIN},
                                      json={"data": [MASTER, "Semua", ""], "session_hash": token_hex(16)})
        self.assertEqual(response.status_code, 200)
        self.assertIn("Buka panel persetujuan", response.json()["data"][-1])
        self.assertEqual(self.operator.get(PANEL).status_code, 200)

    def new_request(self, browser=None):
        browser = self.browser if browser is None else browser
        page = browser.get(CONTROL)
        response = self.post(browser, CONTROL + "request", {"csrf": hidden(page, "csrf")})
        self.assertEqual(response.status_code, 303)
        return browser.get(CONTROL)

    def operator_action(self, action, *, status=303):
        page = self.operator.get(PANEL)
        fields = {"csrf": hidden(page, "csrf"), "request_id": hidden(page, "request_id")}
        response = self.post(self.operator, PANEL + action, fields)
        self.assertEqual(response.status_code, status)
        return fields

    def redeem(self):
        approved = self.browser.get(CONTROL)
        self.assertIn("Tukar Persetujuan", approved.text)
        return self.post(self.browser, CONTROL + "redeem", {"csrf": hidden(approved, "csrf")})

    def issue(self):
        self.new_request()
        fields = self.operator_action("approve")
        self.assertEqual(self.redeem().status_code, 303)
        return fields

    def assert_session_cleared(self, path=STATUS):
        denied = self.browser.get(path)
        self.assertEqual(denied.status_code, 403)
        self.assertIn("Max-Age=0", denied.headers["set-cookie"])
        self.assertNotIn(self.web.SESSION_COOKIE, self.browser.cookies)
        return denied

    def test_unrestricted_content_stays_out_of_denied_responses_and_legacy_vault(self):
        page = self.browser.get(CONTROL)
        self.assertEqual(page.status_code, 403)
        self.assertIn("Access Restricted", page.text)
        self.assertIn("Request Access", page.text)
        self.assertIn('href="http://127.0.0.1:7861/"', page.text)
        self.assertIn("cocokkan kode pairing", page.text)
        self.assertIn("Tukar Persetujuan", page.text)
        self.assertNotIn("Observer", page.text)
        self.assertEqual(self.browser.get(STATUS).status_code, 403)
        self.assertEqual(self.browser.get(CONTROL + "pairing.txt").status_code, 403)
        self.assertEqual(self.operator.get(PANEL).status_code, 403)
        legacy = self.client(self.main_app, "http://127.0.0.1:7860")
        self.assertEqual(legacy.get(PANEL).status_code, 404)
        self.assertEqual(legacy.post(PANEL + "approve").status_code, 404)
        self.assertEqual(legacy.get(CONTROL).status_code, 403)

    def test_full_observer_flow_and_live_check_on_both_protected_routes(self):
        self.unlock()
        page = self.new_request()
        png = self.browser.get(CONTROL + "pairing.png")
        code = self.browser.get(CONTROL + "pairing.txt").text
        self.assertTrue(png.content.startswith(b"\x89PNG"))
        self.assertEqual(png.headers["cache-control"], "no-store")
        self.assertRegex(code, r"^[0-9a-f]{16}$")
        self.assertNotIn(code, page.text)
        self.assertIn("300 detik", page.text)
        self.assertIn("Cara mendapatkan akses", page.text)
        panel_page = self.operator.get(PANEL)
        self.assertIn("Vault Otoritas Control Plane", panel_page.text)
        self.assertIn('href="http://127.0.0.1:7860/vault/"', panel_page.text)
        public_id = hidden(panel_page, "request_id")
        self.assertIn(public_id[:8], panel_page.text)
        self.assertNotIn(code, panel_page.text)
        self.assertEqual(self.operator.get(PANEL + f"pairing/{public_id}.txt").text, code)
        self.operator_action("approve")
        self.assertEqual(self.browser.get(CONTROL + "pairing.txt").status_code, 403)
        self.assertIn("Grant", self.operator.get(PANEL).text)
        self.assertEqual(self.redeem().status_code, 303)
        self.bridge.call.reset_mock()
        self.assertIn("Batas waktu efektif", self.browser.get(CONTROL).text)
        data = self.browser.get(STATUS).json()
        self.assertEqual(data["bundle"], "Observer")
        self.assertEqual(data["capability"], "control.status.read")
        self.assertEqual(data["remaining_seconds"], 600)
        self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list],
                         ["check", "freeze_status", "session_status", "check", "session_status"])
        self.assertIn("Cabut Sesi", self.operator.get(PANEL).text)

    def test_real_bridge_can_wait_for_an_operator_longer_than_the_ipc_timeout(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            app = FastAPI()
            authority = self.authority_module.ControlAuthority()
            self.ipc.BridgeServer(authority, self.credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False, log_level="warning"))
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                bridge = self.ipc.BridgeClient.connect(self.credentials, port=port, startup_timeout=5)
                self.addCleanup(bridge.close)
                request = bridge.call("request", {"bundle": "Observer"})
                self.assertTrue(request["ok"])
                sleep(self.ipc.TIMEOUT + 0.5)
                response = bridge.call("poll", {"request_id": request["request_id"]})
                self.assertEqual(response["state"], "pending")
            finally:
                server.should_exit = True
                thread.join(5)
                self.assertFalse(thread.is_alive())

    def test_reject_and_exact_pending_and_grant_expiry(self):
        self.unlock()
        self.new_request()
        self.operator_action("reject")
        self.assertEqual(self.browser.get(CONTROL).status_code, 403)
        self.new_request()
        page = self.operator.get(PANEL)
        fields = {"csrf": hidden(page, "csrf"), "request_id": hidden(page, "request_id")}
        self.now += 300
        self.assertEqual(self.post(self.operator, PANEL + "approve", fields).status_code, 403)
        self.assertEqual(self.browser.get(CONTROL + "pairing.txt").status_code, 403)
        self.assertEqual(self.browser.get(CONTROL).status_code, 403)
        self.new_request()
        self.operator_action("approve")
        csrf = hidden(self.browser.get(CONTROL), "csrf")
        self.now += 60
        self.assertEqual(self.post(self.browser, CONTROL + "redeem", {"csrf": csrf}).status_code, 403)
        self.assertEqual(self.browser.get(STATUS).status_code, 403)

    def test_redeem_requires_same_browser_and_only_one_concurrent_call_wins(self):
        self.unlock()
        self.new_request()
        self.operator_action("approve")
        csrf = hidden(self.browser.get(CONTROL), "csrf")
        pending_cookie = self.browser.cookies[self.web.PENDING_COOKIE]
        other = self.client(self.main_app, CONTROL_ORIGIN)
        other.get(CONTROL)
        self.assertEqual(self.post(other, CONTROL + "redeem", {"csrf": csrf}).status_code, 403)
        headers = {"Cookie": f"{self.web.PENDING_COOKIE}={pending_cookie}"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: self.post(
                self.browser, CONTROL + "redeem", {"csrf": csrf}, **headers,
            ).status_code, range(2)))
        self.assertEqual(sorted(statuses), [303, 403])
        self.assertEqual(self.post(other, CONTROL + "redeem", {"csrf": csrf}, **headers).status_code, 403)

    def test_cookie_rotation_security_headers_and_local_logout(self):
        self.unlock()
        self.new_request()
        pending_cookie = self.browser.cookies[self.web.PENDING_COOKIE]
        self.operator_action("approve")
        response = self.redeem()
        session = self.browser.cookies[self.web.SESSION_COOKIE]
        self.assertTrue(session and session != pending_cookie)
        self.assertNotIn(self.web.PENDING_COOKIE, self.browser.cookies)
        for header in response.headers.get_list("set-cookie"):
            self.assertIn("HttpOnly", header)
            self.assertIn("SameSite=strict", header)
            self.assertIn("Secure", header)
            self.assertNotIn("Domain=", header)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        page = self.browser.get(CONTROL)
        self.assertNotIn(session, page.text)
        self.assertEqual(self.post(self.browser, CONTROL + "logout", {}).status_code, 403)
        logout = self.post(self.browser, CONTROL + "logout", {"csrf": hidden(page, "csrf")})
        self.assertEqual(logout.status_code, 303)
        self.assertNotIn(self.web.SESSION_COOKIE, self.browser.cookies)
        self.assertEqual(self.browser.get(STATUS, headers={"Cookie": f"{self.web.SESSION_COOKIE}={session}"})
                         .status_code, 403)

    def test_host_origin_csrf_cors_and_loopback_on_both_servers(self):
        self.unlock()
        csrf = hidden(self.browser.get(CONTROL), "csrf")
        for headers, data in (({}, {"csrf": csrf}), ({"Origin": VAULT_ORIGIN}, {"csrf": csrf}),
                              ({"Origin": CONTROL_ORIGIN, "Host": "evil.test:7860"}, {"csrf": csrf}),
                              ({"Origin": CONTROL_ORIGIN}, {"csrf": "é" * 64}), ({"Origin": CONTROL_ORIGIN}, {})):
            self.assertEqual(self.browser.post(CONTROL + "request", data=data, headers=headers).status_code, 403)
        self.assertEqual(self.browser.options(STATUS, headers={"Origin": VAULT_ORIGIN}).status_code, 403)
        self.assertNotIn("access-control-allow-credentials", self.browser.get(STATUS).headers)
        for peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "10.0.0.7"):
            other = self.client(self.main_app, CONTROL_ORIGIN, peer)
            response = other.get(CONTROL, headers={"X-Forwarded-For": "127.0.0.1"})
            self.assertEqual(self.web.PENDING_COOKIE in response.cookies, peer != "10.0.0.7")
        self.new_request()
        page = self.operator.get(PANEL)
        fields = {"csrf": hidden(page, "csrf"), "request_id": hidden(page, "request_id")}
        wrong_operator = self.client(self.vault_app, VAULT_ORIGIN)
        wrong_operator.get("/")
        for browser, headers, data in (
            (wrong_operator, {"Origin": VAULT_ORIGIN}, fields), (self.operator, {}, fields),
            (self.operator, {"Origin": CONTROL_ORIGIN}, fields),
            (self.operator, {"Origin": VAULT_ORIGIN, "Host": "evil.test:7861"}, fields),
            (self.operator, {"Origin": VAULT_ORIGIN}, {"request_id": fields["request_id"]}),
        ):
            self.assertEqual(browser.post(PANEL + "approve", data=data, headers=headers).status_code, 403)
        self.operator_action("approve")

    def test_revocation_manual_lock_and_exact_idle_boundary(self):
        self.unlock()
        self.issue()
        self.operator_action("revoke")
        self.assertIn("Access Restricted", self.assert_session_cleared(CONTROL).text)
        self.issue()
        admin_token = next(iter(self.backend._vault_sessions))
        with patch.object(gr, "Info"):
            self.vault_ui.handle_lock(admin_token)
        self.assertEqual(self.operator.get(PANEL).status_code, 403)
        self.assert_session_cleared()
        self.unlock()
        self.issue()
        self.now += 599.99
        self.assertEqual(self.browser.get(STATUS).json()["remaining_seconds"], 1)
        self.assertEqual(self.operator.get(PANEL).status_code, 200)
        self.now += 0.01
        self.assert_session_cleared()
        self.assertEqual(self.operator.get(PANEL).status_code, 403)

    def test_ttl_form_strict_syntax_and_exact_absolute_boundaries(self):
        self.unlock()
        csrf = hidden(self.operator.get(PANEL), "csrf")
        for value in ("true", "false", "True", "False", "15.0", "15.5", "15e0", "1.5e1", "14", "31", "１５"):
            self.assertEqual(self.post(self.operator, PANEL + "ttl", {"csrf": csrf, "minutes": value}).status_code, 400)
        for minutes in (15, 30):
            self.assertTrue(self.backend.is_vault_unlocked(next(iter(self.backend._vault_sessions))))
            self.assertEqual(self.post(self.operator, PANEL + "ttl", {"csrf": csrf, "minutes": minutes}).status_code, 303)
            self.issue()
            for _ in range(minutes // 5 - 1):
                self.now += 300
                self.assertTrue(self.backend.is_vault_unlocked(next(iter(self.backend._vault_sessions))))
            self.now += 299.99
            self.assertEqual(self.browser.get(STATUS).json()["remaining_seconds"], 1)
            self.now += 0.01
            self.assert_session_cleared()

    def test_request_and_failed_redeem_limits_and_pending_capacity(self):
        self.unlock()
        for _ in range(self.web.REQUEST_LIMIT):
            self.new_request(self.client(self.main_app, CONTROL_ORIGIN))
        page = self.browser.get(CONTROL)
        request_form = {"csrf": hidden(page, "csrf")}
        limited = self.post(self.browser, CONTROL + "request", request_form)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers["retry-after"], "60")
        self.now += 60
        with patch.object(self.web, "MAX_BROWSER_PENDING", self.web.REQUEST_LIMIT):
            self.assertEqual(self.post(self.browser, CONTROL + "request", request_form).status_code, 429)
        self.assertEqual(self.post(self.browser, CONTROL + "request", request_form).status_code, 303)
        page = self.operator.get(PANEL)
        pending_id = re.findall(r'name="request_id" value="([a-f0-9]+)"', page.text)[-1]
        fields = {"csrf": hidden(page, "csrf"), "request_id": pending_id}
        self.assertEqual(self.post(self.operator, PANEL + "approve", fields).status_code, 303)
        redeem_form = {"csrf": hidden(self.browser.get(CONTROL), "csrf")}
        self.assertEqual(self.post(self.operator, PANEL + "revoke", fields).status_code, 303)
        for _ in range(self.web.REDEEM_LIMIT):
            self.assertEqual(self.post(self.browser, CONTROL + "redeem", redeem_form).status_code, 403)
        self.assertEqual(self.post(self.browser, CONTROL + "redeem", redeem_form).status_code, 429)
        self.now += 60
        self.assertEqual(self.post(self.browser, CONTROL + "redeem", redeem_form).status_code, 403)

    def test_missing_ipc_and_disconnect_fail_closed_and_audit_excludes_secrets(self):
        del self.main_app.state.control_plane_client
        csrf = hidden(self.browser.get(CONTROL), "csrf")
        self.assertEqual(self.post(self.browser, CONTROL + "request", {"csrf": csrf}).status_code, 403)
        self.main_app.state.control_plane_client = self.bridge
        self.unlock()
        self.new_request()
        code = self.browser.get(CONTROL + "pairing.txt").text
        pending = self.browser.cookies[self.web.PENDING_COOKIE]
        vault_cookie = self.operator.cookies[self.web.VAULT_COOKIE]
        self.operator_action("approve")
        self.assertEqual(self.redeem().status_code, 303)
        session = self.browser.cookies[self.web.SESSION_COOKIE]
        self.authority.drop_bridge()
        self.bridge.call.side_effect = self.ipc.BridgeUnavailable
        self.assert_session_cleared()
        audit = Path(self.backend.VAULT_AUDIT_LOG_PATH).read_text(encoding="utf-8")
        for value in (code, pending, vault_cookie, session, self.credentials.secret.hex(), MASTER,
                      next(iter(self.backend._vault_sessions))):
            self.assertNotIn(value, audit)
        for event in ("CONTROL_APPROVE", "CONTROL_ISSUE", "CONTROL_BRIDGE_LOST"):
            self.assertIn(event, audit)


if __name__ == "__main__":
    unittest.main()
