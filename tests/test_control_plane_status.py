"""Authorization and read-only portal snapshots through the browser gateway."""

from contextlib import ExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex, token_urlsafe
from tempfile import TemporaryDirectory
from time import sleep, time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import control_plane
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeUnavailable
import control_plane_status
import control_plane_web as web
import dev_vault


ORIGIN = "http://control.localhost:7860"
MASTER = "synthetic status test Vault password"
SENSITIVE = {
    "password": "fixture-plaintext-value",
    "password_hash": "fixture-hash-value",
    "token": "fixture-session-value",
    "cookie": "fixture-cookie-value",
    "pairing_code": "fixture-pairing-value",
    "dek": "fixture-dek-value",
    "api_key": "fixture-api-key-value",
    "cvv": "fixture-cvv-value",
    "bridge_secret": "fixture-bridge-secret-value",
    "account_number": "fixture-account-number-value",
}


class ControlPlaneStatusTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-status-")))
        self.portal_root = root / "portals"
        self.portal_root.mkdir()
        self.audit = root / "dev_vault_audit.jsonl"
        self.now = 10_000.0
        stack.enter_context(patch.multiple(
            dev_vault, _vault_sessions={}, VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_INBOX_PATH=str(root / "dev_vault_inbox.enc.json"),
            VAULT_INBOX_PUBKEY_PATH=str(root / "dev_vault_inbox.pub.json"),
            VAULT_INBOX_KEY_PATH=str(root / ".dev_vault_inbox.key"),
            VAULT_AUDIT_LOG_PATH=str(self.audit),
            time=SimpleNamespace(monotonic=lambda: self.now, time=time, sleep=sleep),
        ))
        stack.enter_context(patch.object(control_plane, "monotonic", side_effect=lambda: self.now))
        stack.enter_context(patch.object(web, "monotonic", side_effect=lambda: self.now))
        stack.enter_context(patch.object(control_plane_status, "DATA_FOLDER", self.portal_root))
        self.seed_portals()

        self.authority = control_plane.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        app = FastAPI()
        web.install_control_browser(app, 7860)
        app.state.control_plane_client = self.bridge
        # HTTPX needs HTTPS to send the loopback browser's Secure cookie.
        self.browser = stack.enter_context(TestClient(app, base_url=ORIGIN.replace("http:", "https:"),
                                                     client=("127.0.0.1", 12345), follow_redirects=False))

    def write(self, filename, data):
        (self.portal_root / filename).write_text(json.dumps(data), encoding="utf-8")

    def seed_portals(self):
        self.write("users.json", {"users": {"alice": SENSITIVE, "admin": {"role": "admin"}}})
        self.write("credit_ledger.json", {"version": 3, "users": {
            "alice": {"daily_balance": 7, "bonus_balance": 2, **SENSITIVE},
            "other": {"daily_balance": 1, "bonus_balance": 3},
        }})
        self.write("app_billing.json", {
            "invoices": [{"status": "LUNAS", **SENSITIVE}],
            "pending_checkouts": {"one": {"status": "pending", **SENSITIVE}, "two": {"status": "expired"}},
        })
        self.write("bank_users.json", {"users": {"alice": {"blocked": True, **SENSITIVE}, "admin": {}}})
        self.write("bank_ledger.json", {"accounts": {"alice": {"balance_rp": 123, **SENSITIVE}}})
        self.write("work_profiles.json", {"profiles": {"alice": {"suspended": True, **SENSITIVE}, "other": {}}})
        self.write("work_users.json", {"users": {"admin": SENSITIVE}})

    def post_control(self, action):
        page = self.browser.get(web.CONTROL_PATH)
        csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', page.text)
        self.assertIsNotNone(csrf)
        response = self.browser.post(web.CONTROL_PATH + action, data={"csrf": csrf.group(1)},
                                     headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 303)

    def issue(self):
        ok, _, self.vault_session, _ = dev_vault.initialize_vault(MASTER, MASTER)
        self.assertTrue(ok)
        self.post_control("request")
        self.public_id = self.authority.operator_panel(self.vault_session)["pending"][0][0]
        self.pairing = self.authority.operator_pairing_code(self.vault_session, self.public_id)
        self.assertTrue(self.authority.operator_action(self.vault_session, "approve", self.public_id))
        self.post_control("redeem")
        self.assertIn(web.SESSION_COOKIE, self.browser.cookies)

    def assert_denied(self, *, accept="application/json"):
        with patch.object(web, "collect_status_summary") as read:
            response = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": accept})
        read.assert_not_called()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)

    def test_denies_absent_malformed_and_unknown_sessions_without_portal_reads(self):
        self.assert_denied()
        for cookie in ("malformed", token_urlsafe(32)):
            self.browser.cookies.set(web.SESSION_COOKIE, cookie, domain="control.localhost", path="/")
            self.assert_denied()

    def test_authorized_observer_sees_aggregates_and_can_refresh(self):
        self.issue()
        self.bridge.call.reset_mock()
        response = self.browser.get(web.STATUS_SUMMARY_PATH)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list], ["check", "session_status"])
        self.assertEqual(self.bridge.call.call_args_list[0].args[1]["capability"], "control.status.read")
        summary = response.json()
        self.assertEqual(datetime.fromisoformat(summary["fetched_at"]).utcoffset(), timedelta(0))
        self.assertEqual(summary["portals"], {
            "app": {
                "auth": {"status": "ok", "registered_accounts": 2},
                "credits": {"status": "ok", "credit_accounts": 2, "daily_balance_total": 8, "bonus_balance_total": 5},
                "billing": {"status": "ok", "invoices": 1, "paid_invoices": 1, "recorded_pending_checkouts": 1},
            },
            "bank": {
                "users": {"status": "ok", "registered_accounts": 2, "blocked_accounts": 1, "unblocked_accounts": 1},
                "ledger": {"status": "ok", "ledger_accounts": 1},
            },
            "work": {
                "profiles": {"status": "ok", "worker_profiles": 2, "suspended_workers": 1},
                "admins": {"status": "ok", "admin_accounts": 1},
            },
        })
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["cache-control"], "no-store")
        for label in ("Batas waktu efektif sesi", "Muat Ulang Ringkasan", "AI Image Studio",
                      "Celeste Bank", "Celeste Work"):
            self.assertIn(label, page.text)
        self.assertEqual(page.text.count('class="portal-card"'), 3)
        self.assertEqual(page.text.count('class="availability availability-ok">OK'), 7)
        timestamps = re.findall(r'<time datetime="([^"]+)" title="\1">([^<]+) WIB</time>', page.text)
        self.assertEqual(len(timestamps), 2)
        for iso, display in timestamps:
            local = datetime.fromisoformat(iso).astimezone(web._WIB)
            self.assertTrue(display.endswith(local.strftime("%H.%M.%S")))

        self.write("work_profiles.json", {"profiles": {}})
        self.bridge.call.reset_mock()
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        self.assertTrue(fragment.headers["content-type"].startswith("text/html"))
        self.assertEqual(fragment.headers["cache-control"], "no-store")
        self.assertEqual([call.args[0] for call in self.bridge.call.call_args_list],
                         ["check", "freeze_status", "session_status"])
        self.assertIn("<dt>Total profil pekerja</dt><dd>0</dd>", fragment.text)
        self.assertNotIn("<script>", fragment.text)

    def test_summary_responses_and_audit_exclude_sensitive_fields_and_values(self):
        self.issue()
        audit_before = self.audit.read_bytes()
        api = self.browser.get(web.STATUS_SUMMARY_PATH)
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual((api.status_code, page.status_code), (200, 200))
        for field in SENSITIVE:
            self.assertNotIn(field, api.text.lower())
            self.assertNotIn(field, page.text.lower())
        secrets = (*SENSITIVE.values(), MASTER, self.pairing, self.vault_session, self.credentials.secret.hex(),
                   self.browser.cookies[web.SESSION_COOKIE])
        audit_after = self.audit.read_bytes()
        self.assertEqual(audit_before, audit_after)
        for secret in secrets:
            for output in (api.text, page.text, audit_after.decode("utf-8")):
                self.assertNotIn(secret, output)

    def test_missing_corrupt_and_invalid_sources_are_independent(self):
        self.issue()
        (self.portal_root / "bank_ledger.json").unlink()
        (self.portal_root / "app_billing.json").write_text('{"cvv":"fixture-bad-json"', encoding="utf-8")
        self.write("work_profiles.json", {"profiles": {"bad": []}})
        with self.assertLogs("control_plane_status", level="DEBUG") as logs:
            response = self.browser.get(web.STATUS_SUMMARY_PATH)
        self.assertEqual(response.status_code, 200)
        portals = response.json()["portals"]
        for portal, source in (("bank", "ledger"), ("app", "billing"), ("work", "profiles")):
            self.assertEqual(portals[portal][source], {"status": "unavailable"})
        self.assertEqual(portals["bank"]["users"]["blocked_accounts"], 1)
        self.assertEqual(portals["app"]["auth"]["registered_accounts"], 2)
        self.assertEqual(portals["work"]["admins"]["admin_accounts"], 1)
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.text.count("Data tidak tersedia."), 3)
        self.assertEqual(page.text.count('class="availability availability-unavailable">Unavailable'), 3)
        self.assertEqual(page.text.count('class="availability availability-ok">OK'), 4)
        for output in (response.text, page.text, "\n".join(logs.output)):
            self.assertNotIn("fixture-bad-json", output)
            self.assertNotIn("Traceback", output)

    def test_manual_vault_lock_revokes_status_access(self):
        self.issue()
        self.authority.lock_vault(self.vault_session)
        self.assert_denied()

    def test_operator_revocation_denies_status_access(self):
        self.issue()
        self.assertTrue(self.authority.operator_action(self.vault_session, "revoke", self.public_id))
        self.assert_denied(accept="text/html")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 403)
        self.assertIn("Access Restricted", page.text)

    def test_idle_deadline_denies_status_access(self):
        self.issue()
        self.now += dev_vault.AUTO_LOCK_SECONDS
        self.assert_denied()

    def test_absolute_session_expiry_denies_status_access(self):
        self.issue()
        self.now += 450
        self.assertTrue(dev_vault.is_vault_unlocked(self.vault_session))
        self.now += 450
        self.assert_denied()

    def test_ipc_disconnect_denies_status_access(self):
        self.issue()
        self.bridge.call.side_effect = BridgeUnavailable
        self.assert_denied()

    def test_revocation_during_source_read_discards_collected_data(self):
        self.issue()
        collect = web.collect_status_summary

        def revoke_during_read():
            summary = collect()
            self.assertTrue(self.authority.operator_action(self.vault_session, "revoke", self.public_id))
            return summary

        with patch.object(web, "collect_status_summary", side_effect=revoke_during_read):
            response = self.browser.get(web.STATUS_SUMMARY_PATH)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertNotIn(web.SESSION_COOKIE, self.browser.cookies)

    def test_reading_preserves_files_mtime_and_legacy_credit_records(self):
        self.issue()
        self.write("credit_ledger.json", {"version": 2, "users": {"alice": {"balance": 9}}})
        self.write("sessions.json", {"sessions": SENSITIVE})

        def snapshot_files():
            return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.portal_root.iterdir()}

        before = snapshot_files()
        response = self.browser.get(web.STATUS_SUMMARY_PATH)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["portals"]["app"]["credits"],
                         {"status": "ok", "credit_accounts": 1, "legacy_balance_total": 9})
        self.assertEqual(self.browser.get(web.CONTROL_PATH).status_code, 200)
        self.assertEqual(snapshot_files(), before)


if __name__ == "__main__":
    unittest.main()
