"""Isolated coverage of the paired Vault's App access approval and commits."""

import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread, get_ident
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import uvicorn

import auth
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
PASSWORD = "synthetic-app-password"
ALICE_SESSIONS = ("alice-first-session-fixture", "alice-second-session-fixture")
BOB_SESSION = "bob-session-fixture"
ALICE_VAULT = "VLT-alice-browser"
SHARED_VAULT = "VLT-shared-browser"
SENSITIVE = {name: f"fixture-{name}-sensitive" for name in (
    "password", "token", "cookie", "pairing_code", "dek", "cvv", "bridge_secret",
)}


class ControlPlaneAppAccessTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-app-access-")))
        self.users = self.root / "users.json"
        self.sessions = self.root / "sessions.json"
        self.credits = self.root / "credit_ledger.json"
        self.billing = self.root / "app_billing.json"
        self.audit = self.root / "dev_vault_audit.jsonl"
        self.paths = (self.users, self.sessions, self.credits, self.billing)
        self.stack.enter_context(patch.multiple(
            dev_vault, APP_USERS_PATH=str(self.users), APP_SESSIONS_PATH=str(self.sessions),
            APP_CREDIT_LEDGER_PATH=str(self.credits), APP_BILLING_PATH=str(self.billing),
            VAULT_PATH=str(self.root / "dev_vault.enc.json"), VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        self.stack.enter_context(patch.multiple(
            auth, DATA_FOLDER=str(self.root), USERS_PATH=str(self.users), SESSIONS_PATH=str(self.sessions),
            USERS_FOLDER=str(self.root / "output"), _sessions={}, _vaults={}, _sessions_loaded=False,
            _sessions_file_sig=None, _sync_to_dev_vault=Mock(),
        ))
        self.stack.enter_context(patch.object(control_plane_status, "DATA_FOLDER", self.root))
        self.stack.enter_context(patch.object(bank_service, "BANK_USERS_PATH", str(self.root / "bank_users.json")))
        self.stack.enter_context(patch.object(work_service, "WORK_PROFILES_PATH", str(self.root / "work_profiles.json")))

        self.salt, self.password_hash = auth._hash_password(PASSWORD)
        self.expiration = (datetime.now() + timedelta(days=1)).isoformat()
        self.write(self.users, {"users": {
            "alice": {"username": "alice", "role": "user", "tier": "pro", "tier_expires_at": self.expiration,
                      "password_salt": self.salt, "password_hash": self.password_hash, **SENSITIVE},
            "bob": {"username": "bob", "role": "user", "tier": "free"},
        }})
        self.write(self.sessions, {"sessions": {
            **{token: {"username": "alice", "expires_at": self.expiration} for token in ALICE_SESSIONS},
            BOB_SESSION: {"username": "bob", "expires_at": self.expiration},
        }, "vaults": {
            SHARED_VAULT: {"accounts": {"alice": ALICE_SESSIONS[0], "bob": BOB_SESSION},
                           "last_active_app": "alice", "last_active_bank": "bob"},
            ALICE_VAULT: {"accounts": {"alice": ALICE_SESSIONS[1]}, "last_active_app": "alice"},
        }})
        self.write(self.credits, {"alice": {"daily_balance": 47, "bonus_balance": 31}})
        self.write(self.billing, {"invoices": [{"username": "alice", "status": "paid", "tier": "pro"}]})

        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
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
        self.browser = self.client(self.app, CONTROL_ORIGIN)

        vault_app = FastAPI()
        web.install_vault_control_panel(vault_app, self.authority, "127.0.0.1:7861")

        @vault_app.get("/")
        def vault_root():
            return {}

        @vault_app.post("/test-bind")
        def bind_vault(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.vault = self.client(vault_app, VAULT_ORIGIN)
        self.vault.get("/")
        self.assertIn("Control Plane Access", self.vault.post("/test-bind", headers={"Origin": VAULT_ORIGIN}).text)

    def client(self, app, origin):
        return self.stack.enter_context(TestClient(
            app, base_url=origin.replace("http:", "https:"), client=("127.0.0.1", 12345), follow_redirects=False,
        ))

    @staticmethod
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def snapshot(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.paths}

    def issue(self, bundle=control.OPERATOR, bridge=None, authority=None):
        bridge = bridge or self.bridge
        authority = authority or self.authority
        request = bridge.call("request", {"bundle": bundle})
        self.session_id, self.pairing = request["request_id"], request.get("pairing_code", "")
        if bundle == control.SOVEREIGN:
            pending = bridge.call("poll", {"request_id": self.session_id})
            self.assertTrue(authority.operator_action(self.vault_token, "approve", pending["public_id"]))
        else:
            self.assertTrue(authority.approve(self.vault_token, self.session_id, self.pairing))
        grant = bridge.call("poll", {"request_id": self.session_id})["grant_id"]
        self.token = bridge.call("redeem", {"grant_id": grant})["token"]
        self.set_session_cookie()

    def set_session_cookie(self):
        self.browser.cookies.set(web.SESSION_COOKIE, self.token, domain="control.localhost")

    def status(self):
        response = self.browser.get("/control/api/status")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def request_elevation(self, **headers):
        csrf = web._nonce(self.gateway.key, self.token, "request-app-access")
        return self.browser.post(web.APP_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN, **headers})

    def vault_decision(self, action, public_id, **headers):
        panel = self.vault.get(web.PANEL_PATH)
        self.assertEqual(panel.status_code, 200)
        csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)
        self.assertIsNotNone(csrf)
        return self.vault.post(web.PANEL_PATH + action, data={"csrf": csrf[1], "request_id": public_id},
                               headers={"Origin": VAULT_ORIGIN, **headers})

    def elevate(self):
        self.assertEqual(self.request_elevation().status_code, 303)
        public_id = self.status()["app_elevation"]["public_id"]
        self.assertEqual(self.vault_decision("app-approve", public_id).status_code, 303)
        return public_id

    def form(self, capability, target="alice"):
        return {"csrf": web._nonce(self.gateway.key, self.token, "execute"), "capability": capability,
                "target_id": target, "idempotency_key": uuid4().hex, "confirmation": "confirmed"}

    def post(self, form, **headers):
        return self.browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def assert_denied(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)

    def test_dashboard_renders_only_the_active_bundle_tabs_and_status(self):
        summary = ("summary", "Ringkasan Status")
        expected = {
            control.OBSERVER: [summary],
            control.OPERATOR: [summary, ("bank", "Celeste Bank"), ("work", "Celeste Work"),
                               ("app", "AI Image Studio /app")],
            control.SOVEREIGN: [summary, ("system", "Kontrol Sistem"), ("central-bank", "Bank Sentral")],
        }
        for bundle, tabs in expected.items():
            self.issue(bundle)
            for path in (web.CONTROL_PATH, web.STATUS_SUMMARY_PATH):
                with self.subTest(bundle=bundle, path=path):
                    response = self.browser.get(path, headers={"Accept": "text/html"})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertEqual(response.headers["x-frame-options"], "DENY")
                    self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
                    page = response.text
                    self.assertEqual(re.findall(
                        r'aria-keyshortcuts="Alt\+(\d+)" role="tab" id="tab-([\w-]+)" aria-controls="panel-\2">([^<]+)',
                        page,
                    ), [(str(index), key, label) for index, (key, label) in enumerate(tabs, 1)])
                    self.assertEqual(re.findall(r'role="tabpanel" id="panel-([\w-]+)" aria-labelledby="tab-\1"', page),
                                     [key for key, _ in tabs])
                    self.assertEqual(re.findall(r'<strong class="session-role"[^>]*>([^<]+)</strong>', page), [bundle])
                    self.assertNotIn("Capability aktif", page)
                    self.assertNotIn('<ul class="capabilities">', page)
                    self.assertNotIn("Akses hanya baca.", page)
                    self.assertNotIn("<code>control.status.read</code>", page)
                    self.assertEqual('<dt>Elevasi /app</dt>' in page, bundle == control.OPERATOR)
                    self.assertEqual('id="global-freeze-form"' in page, bundle == control.SOVEREIGN)
                    self.assertEqual('id="central-bank-panel"' in page, bundle == control.SOVEREIGN)
                    if bundle == control.SOVEREIGN:
                        self.assertIn('<kbd>Alt+1</kbd>–<kbd>Alt+3</kbd> Pilih tab', page)
                        system, central_bank = page.split('id="panel-system"', 1)[1].split('id="panel-central-bank"', 1)
                        self.assertIn('id="global-freeze-form"', system)
                        self.assertNotIn('id="central-bank-panel"', system)
                        self.assertIn('id="central-bank-panel"', central_bank)
                    if bundle == control.OPERATOR:
                        self.assertIn("Belum aktif", page)
                        self.assertIn('title="control.status.read, bank.account.block', page)

    def test_dashboard_role_tooltip_escapes_capability_text(self):
        self.issue()
        status = self.status()
        status["capabilities"] = ['capability"><img src=x>&']
        self.assertIn('title="capability&quot;&gt;&lt;img src=x&gt;&amp;"', web._render_dashboard_status(status))

    def test_dashboard_bundle_visibility_does_not_grant_direct_api_access(self):
        before = self.snapshot()
        for bundle in (control.OBSERVER, control.OPERATOR, control.SOVEREIGN):
            self.issue(bundle)
            if bundle != control.OPERATOR:
                for capability in (control.BANK_BLOCK, control.WORK_SUSPEND):
                    with self.subTest(bundle=bundle, capability=capability):
                        form = self.form(capability)
                        del form["confirmation"]
                        response = self.post(form)
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
                with self.subTest(bundle=bundle, endpoint=web.APP_ACCESS_PATH):
                    self.assertEqual(self.request_elevation().status_code, 403)
                    self.assert_denied(self.post(self.form(control.APP_SUSPEND)))
            if bundle != control.SOVEREIGN:
                self.set_session_cookie()
                with self.subTest(bundle=bundle, endpoint=web.FREEZE_PATH):
                    response = self.browser.post(web.FREEZE_PATH, headers={"Origin": CONTROL_ORIGIN}, data={
                        "csrf": web._nonce(self.gateway.key, self.token, "freeze"),
                        "capability": control.FREEZE_ENABLE, "confirmation": "FREEZE", "idempotency_key": uuid4().hex,
                    })
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertTrue(self.bridge.portal_requests_allowed())
        self.assertEqual(self.snapshot(), before)

    def test_operator_approval_does_not_enable_app_actions(self):
        self.issue()
        before = self.snapshot()
        self.assertEqual(self.status()["app_elevation"], {"state": "inactive"})
        page = self.browser.get(web.CONTROL_PATH)
        self.assertIn("Minta Akses /app", page.text)
        for capability in control.APP_CAPABILITIES:
            self.assertNotIn(capability, page.text)
            self.set_session_cookie()
            self.assert_denied(self.post(self.form(capability)))
        self.assertEqual(self.snapshot(), before)

    def test_only_operator_can_request_step_up(self):
        self.issue(control.OBSERVER)
        self.assertEqual(self.request_elevation().status_code, 403)
        self.assertNotIn("Minta Akses /app", self.browser.get(web.CONTROL_PATH).text)
        self.assertFalse(self.authority._app_elevations)

    def test_vault_step_up_then_suspend_restore_and_revoke(self):
        self.issue()
        self.assertEqual(self.request_elevation().status_code, 303)
        pending = self.status()["app_elevation"]
        self.assertEqual(pending["state"], "pending")
        self.assertFalse(self.bridge.allows(self.token, control.APP_SUSPEND))
        self.assertIn(pending["public_id"], self.browser.get(web.CONTROL_PATH).text)
        panel = self.vault.get(web.PANEL_PATH).text
        self.assertIn("Peringatan dampak /app", panel)
        for capability in control.APP_CAPABILITIES:
            self.assertIn(f"<code>{capability}</code>", panel)
        self.assertEqual(self.vault_decision("approve", pending["public_id"]).status_code, 403)
        self.assertEqual(self.vault_decision("app-approve", pending["public_id"]).status_code, 303)
        active = self.status()
        self.assertEqual(active["app_elevation"]["state"], "active")
        self.assertGreater(active["app_elevation"]["remaining_seconds"], 0)
        self.assertLessEqual(active["app_elevation"]["remaining_seconds"], control.APP_ELEVATION_SECONDS)
        self.assertTrue(set(control.APP_CAPABILITIES) <= set(active["capabilities"]))
        page = self.browser.get(web.CONTROL_PATH).text
        self.assertRegex(page, r'<dt>Elevasi /app</dt>.*?<span data-elevation-seconds>[1-9]\d*</span>')
        self.assertIn("window.confirm", page)
        self.assertIn("if (completed) refresh.requestSubmit()", page)
        self.assertIn('name="capability" value="app.account.suspend"', page)

        self.assertIsNotNone(auth.get_session_user(ALICE_SESSIONS[0]))
        self.assertEqual(self.post(self.form(control.APP_SUSPEND)).status_code, 200)
        self.assertEqual(auth.login_user("alice", PASSWORD), (False, "Username atau password salah.", None))
        self.assertIsNone(auth.get_session_user(ALICE_SESSIONS[0]))
        self.assertEqual(auth.resolve_vault_boot(ALICE_VAULT), (ALICE_VAULT, None, None))
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"}).text
        self.assertIn('name="capability" value="app.account.restore"', fragment)
        self.assertEqual(self.post(self.form(control.APP_RESTORE)).status_code, 200)
        self.assertEqual(auth.resolve_vault_boot(ALICE_VAULT)[1], ALICE_SESSIONS[1])
        self.assertTrue(auth.login_user("alice", PASSWORD)[0])
        self.assertEqual(self.post(self.form(control.APP_REVOKE)).status_code, 200)
        self.assertIsNone(auth.get_session_user(ALICE_SESSIONS[0]))
        self.assertIsNotNone(auth.get_session_user(BOB_SESSION))

    def test_suspend_and_restore_change_only_status_metadata(self):
        self.issue()
        self.elevate()
        before = self.snapshot()
        self.assertEqual(self.post(self.form(control.APP_SUSPEND)).status_code, 200)
        suspended = self.read(self.users)
        metadata = suspended["users"]["alice"]
        self.assertIs(metadata.pop("app_suspended"), True)
        self.assertEqual(metadata.pop("app_suspended_by"), "Control Plane")
        self.assertIsNotNone(datetime.fromisoformat(metadata.pop("app_suspended_at")).tzinfo)
        self.assertEqual(suspended, json.loads(before[self.users][0]))
        self.assertEqual(self.post(self.form(control.APP_RESTORE)).status_code, 200)
        self.assertEqual(self.read(self.users), suspended)
        for path in (self.credits, self.billing, self.sessions):
            self.assertEqual(self.snapshot()[path], before[path])

    def test_revoke_reload_removes_only_target_and_stale_cache_cannot_restore_it(self):
        self.issue()
        self.elevate()
        before = self.read(self.sessions)
        self.assertIsNotNone(auth.get_session_user(ALICE_SESSIONS[0]))
        self.assertEqual(self.post(self.form(control.APP_REVOKE)).status_code, 200)
        payload = self.read(self.sessions)
        self.assertEqual(payload["sessions"], {BOB_SESSION: before["sessions"][BOB_SESSION]})
        self.assertEqual(payload["vaults"], {SHARED_VAULT: {
            "accounts": {"bob": BOB_SESSION}, "last_active_app": "bob", "last_active_bank": "bob",
        }})
        auth.attach_session_to_vault("VLT-another-browser", BOB_SESSION)
        self.assertEqual(set(self.read(self.sessions)["sessions"]), {BOB_SESSION})
        self.assertTrue(all(auth.get_session_user(token) is None for token in ALICE_SESSIONS))
        self.assertIsNotNone(auth.get_session_user(BOB_SESSION))

    def test_revoke_supports_legacy_flat_sessions(self):
        self.write(self.sessions, self.read(self.sessions)["sessions"])
        self.issue()
        self.elevate()
        self.assertIsNotNone(auth.get_session_user(ALICE_SESSIONS[0]))
        self.assertEqual(self.post(self.form(control.APP_REVOKE)).status_code, 200)
        self.assertEqual(set(self.read(self.sessions)), {BOB_SESSION})
        self.assertIsNone(auth.get_session_user(ALICE_SESSIONS[0]))

    def test_session_validation_serializes_token_and_account_checks(self):
        self.issue()
        self.elevate()
        self.assertEqual(self.post(self.form(control.APP_SUSPEND)).status_code, 200)
        reading_status, resume, waiting_to_revoke = Event(), Event(), Event()
        load_users = auth._load_users_unlocked
        prepare = actions.prepare_action
        reader_id = None

        def validate():
            nonlocal reader_id
            reader_id = get_ident()
            return auth.get_session_user(ALICE_SESSIONS[0])

        def pause_at_account_check():
            if get_ident() == reader_id:
                reading_status.set()
                self.assertTrue(resume.wait(5))
            return load_users()

        @contextmanager
        def announce_revoke(*args):
            waiting_to_revoke.set()
            with prepare(*args) as staged:
                yield staged

        with (patch.object(auth, "_load_users_unlocked", side_effect=pause_at_account_check),
              patch.object(actions, "prepare_action", announce_revoke), ThreadPoolExecutor(max_workers=2) as pool):
            validation = pool.submit(validate)
            try:
                self.assertTrue(reading_status.wait(5))
                revocation = pool.submit(self.post, self.form(control.APP_REVOKE))
                self.assertTrue(waiting_to_revoke.wait(5))
                self.assertIn(ALICE_SESSIONS[0], self.read(self.sessions)["sessions"])
            finally:
                resume.set()
            self.assertIsNone(validation.result(timeout=5))
            self.assertEqual(revocation.result(timeout=5).status_code, 200)
        self.assertEqual(self.post(self.form(control.APP_RESTORE)).status_code, 200)
        self.assertIsNone(auth.get_session_user(ALICE_SESSIONS[0]))

    def test_elevation_is_bound_to_session_and_reject_is_final_for_that_request(self):
        self.issue()
        self.assertEqual(self.request_elevation().status_code, 303)
        first_token = self.token
        public_id = self.status()["app_elevation"]["public_id"]
        self.assertEqual(self.request_elevation().status_code, 303)
        self.assertEqual(self.status()["app_elevation"]["public_id"], public_id)
        self.assertEqual(self.vault_decision("app-reject", public_id).status_code, 303)
        self.assertEqual(self.vault_decision("app-approve", public_id).status_code, 403)
        self.assertEqual(self.status()["app_elevation"]["state"], "inactive")
        self.elevate()
        self.issue()
        self.assertTrue(self.bridge.allows(first_token, control.APP_SUSPEND))
        self.assertFalse(self.bridge.allows(self.token, control.APP_SUSPEND))
        self.assert_denied(self.post(self.form(control.APP_SUSPEND)))

    def test_elevation_deadline_is_clamped_by_session_and_vault_idle(self):
        self.issue()
        session = self.authority._sessions[self.session_id]
        session.deadline = control.monotonic() + 45
        vault_session = dev_vault._vault_sessions[self.vault_token]
        vault_session["last_activity"] -= dev_vault.AUTO_LOCK_SECONDS - 60
        self.elevate()
        entry = self.authority._app_elevations[self.session_id]
        self.assertEqual(entry.deadline, session.deadline)
        self.assertEqual(self.vault_decision("app-revoke", entry.public_id.hex).status_code, 303)
        session.deadline += 300
        self.elevate()
        entry = self.authority._app_elevations[self.session_id]
        self.assertEqual(entry.deadline, vault_session["last_activity"] + dev_vault.AUTO_LOCK_SECONDS)

    def test_expired_elevation_denies_action_and_clears_cookie(self):
        self.issue()
        self.elevate()
        self.authority._app_elevations[self.session_id].deadline = control.monotonic() - 1
        self.assertEqual(self.status()["app_elevation"]["state"], "inactive")
        self.assert_denied(self.post(self.form(control.APP_SUSPEND)))
        self.assertFalse(self.authority._app_elevations)

    def test_lock_increments_epoch_and_invalidates_elevation(self):
        self.issue()
        self.elevate()
        epoch = self.authority.vault_epoch
        self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.authority.vault_epoch, epoch + 1)
        self.assert_denied(self.post(self.form(control.APP_SUSPEND)))
        self.assertFalse(self.authority._app_elevations)

    def test_manual_revoke_ends_elevation_and_preserves_base_authority(self):
        self.issue()
        public_id = self.elevate()
        self.assertEqual(self.vault_decision("app-revoke", public_id).status_code, 303)
        self.assertTrue(self.bridge.allows(self.token, control.BANK_BLOCK))
        self.assert_denied(self.post(self.form(control.APP_SUSPEND)))

    def test_session_revoke_and_ipc_loss_cancel_elevation(self):
        self.issue()
        self.elevate()
        self.assertTrue(self.authority.revoke(self.vault_token, self.session_id))
        self.assertFalse(self.authority._app_elevations)
        self.assert_denied(self.post(self.form(control.APP_REVOKE)))
        self.issue()
        self.elevate()
        self.authority.drop_bridge()
        self.bridge.call.side_effect = BridgeUnavailable
        self.assertFalse(self.authority._app_elevations)
        self.assert_denied(self.post(self.form(control.APP_REVOKE)))

    def test_idempotency_replays_and_shares_128_key_limit(self):
        self.issue()
        self.elevate()
        first = self.form(control.APP_SUSPEND)
        original = self.post(first)
        self.assertEqual(original.status_code, 200)
        restored = self.post(self.form(control.APP_RESTORE))
        self.assertEqual(restored.status_code, 200)
        before = self.snapshot()
        self.assertEqual(self.post(first).json(), original.json())
        self.assertEqual(self.post({**first, "target_id": "bob"}).status_code, 409)
        self.assertEqual(self.snapshot(), before)
        executions = self.authority._executions[self.session_id]
        for _ in range(control.MAX_SESSION_EXECUTIONS - len(executions)):
            key = uuid4().hex
            executions[key] = control.Execution(key, "alice", control.BANK_BLOCK, self.authority.vault_epoch)
        self.assertEqual(self.post(self.form(control.APP_REVOKE)).status_code, 429)
        self.assertEqual(self.post(first).json(), original.json())

    def test_revoke_and_reapprove_before_commit_cannot_authorize_staged_writes(self):
        self.issue()
        before = self.snapshot()
        prepare = actions.prepare_action
        for capability in (control.APP_SUSPEND, control.APP_REVOKE):
            with self.subTest(capability=capability):
                self.set_session_cookie()
                public_id = self.elevate()
                staged, resume = Event(), Event()

                @contextmanager
                def pause_after_staging(*args):
                    with prepare(*args) as prepared:
                        self.assertIsNotNone(prepared[1])
                        staged.set()
                        self.assertTrue(resume.wait(5))
                        yield prepared

                with (patch.object(actions, "prepare_action", pause_after_staging),
                      ThreadPoolExecutor(max_workers=1) as pool):
                    pending = pool.submit(self.post, self.form(capability))
                    try:
                        self.assertTrue(staged.wait(5))
                        self.assertEqual(self.vault_decision("app-revoke", public_id).status_code, 303)
                        self.elevate()
                    finally:
                        resume.set()
                    self.assert_denied(pending.result(timeout=5))
                current = self.authority._app_elevations[self.session_id].public_id.hex
                self.assertTrue(self.authority.operator_app_elevation(self.vault_token, "app-revoke", current))
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(list(self.root.glob("*.control.tmp")))

    def test_disconnect_after_staging_rejects_session_revoke(self):
        self.issue()
        self.elevate()
        before = self.snapshot()
        audit = dev_vault.record_control_plane_audit

        def disconnect(event, *args):
            audit(event, *args)
            if event == "execute_start":
                self.authority.mark_bridge_lost()

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=disconnect):
            self.assert_denied(self.post(self.form(control.APP_REVOKE)))
        self.assertEqual(self.snapshot(), before)

    def test_approval_audit_failure_leaves_request_pending(self):
        self.issue()
        self.assertEqual(self.request_elevation().status_code, 303)
        before = self.snapshot()
        public_id = self.status()["app_elevation"]["public_id"]
        with patch.object(dev_vault, "record_control_plane_audit", side_effect=OSError):
            self.assertEqual(self.vault_decision("app-approve", public_id).status_code, 403)
        self.assertEqual(self.status()["app_elevation"]["state"], "pending")
        self.assert_denied(self.post(self.form(control.APP_SUSPEND)))
        self.assertEqual(self.snapshot(), before)

    def test_app_csrf_host_origin_confirmation_and_key(self):
        self.issue()
        self.assertEqual(self.request_elevation(Origin="http://localhost:7860").status_code, 403)
        self.assertEqual(self.request_elevation().status_code, 303)
        pending = self.status()["app_elevation"]["public_id"]
        self.assertEqual(self.vault_decision("app-approve", pending, Origin=CONTROL_ORIGIN).status_code, 403)
        self.assertEqual(self.vault_decision("app-approve", pending).status_code, 303)
        before = self.snapshot()
        form = self.form(control.APP_SUSPEND)
        self.bridge.call.reset_mock()
        self.assertEqual(self.post(form, Host="localhost:7860").status_code, 403)
        self.assertEqual(self.post(form, Origin=VAULT_ORIGIN).status_code, 403)
        self.assertEqual(self.post({**form, "csrf": "0" * 64}).status_code, 403)
        self.bridge.call.assert_not_called()
        self.assertEqual(self.post({**form, "confirmation": ""}).status_code, 400)
        self.assertEqual(self.post({**form, "idempotency_key": "invalid"}).status_code, 400)
        self.assertEqual(self.snapshot(), before)

    def test_audit_is_allowlisted_and_redacted(self):
        self.issue()
        public_id = self.elevate()
        form = self.form(control.APP_SUSPEND)
        result = self.post(form)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.vault_decision("app-revoke", public_id).status_code, 303)
        audit = self.audit.read_text(encoding="utf-8")
        for value in (*SENSITIVE.values(), PASSWORD, self.salt, self.password_hash, *ALICE_SESSIONS, BOB_SESSION,
                      self.vault_token, self.vault.cookies[web.VAULT_COOKIE], self.token, self.pairing,
                      self.credentials.secret.hex(), self.dek.hex(), self.session_id,
                      form["target_id"], form["csrf"], form["idempotency_key"]):
            self.assertNotIn(value, audit)
        events = [json.loads(line) for line in audit.splitlines()]
        self.assertEqual([entry["action"] for entry in events[2:]], [
            "CONTROL_APP_ELEVATION_REQUEST", "CONTROL_APP_ELEVATION_APPROVE", "CONTROL_EXECUTE_START",
            "CONTROL_EXECUTE", "CONTROL_APP_ELEVATION_END",
        ])
        for entry in events[2:]:
            self.assertEqual(set(entry["details"]), {"capability", "outcome", "correlation_id"})
            self.assertEqual(entry["target"], "Control Plane")
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("app_elevation_approve", "approved", self.token, uuid4())

    def test_dev_vault_preserves_import_isolation(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        imported.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {"main", "auth", "ui", "vault", "billing", "bank_service", "bank_portal", "work_service", "work_portal"}
        self.assertFalse(imported & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in imported if name))

    def test_real_ipc_transports_request_and_requires_approved_elevation(self):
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
            self.issue(bridge=bridge, authority=authority)
            self.assertEqual(self.request_elevation().status_code, 303)
            elevation_id = self.status()["app_elevation"]["public_id"]
            self.assertFalse(bridge.allows(self.token, control.APP_REVOKE))
            self.assertTrue(authority.operator_app_elevation(self.vault_token, "app-approve", elevation_id))
            self.assertEqual(self.post(self.form(control.APP_REVOKE)).status_code, 200)
            self.assertIsNone(auth.get_session_user(ALICE_SESSIONS[1]))


if __name__ == "__main__":
    unittest.main()
