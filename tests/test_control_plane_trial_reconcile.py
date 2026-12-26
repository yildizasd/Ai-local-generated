"""Trial reconciliation through the Vault authority with temporary data."""

import ast
from contextlib import ExitStack, contextmanager
import json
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
from control_plane_ipc import BridgeClient, BridgeCredentials, BridgeServer
import control_plane_status as status_summary
import control_plane_web as web
import dev_vault
from file_lock import get_process_file_lock, write_json_atomic


CAPABILITY = control.APP_BILLING_RECONCILE
TARGET = "trial-fixture-account"
CHECKOUT = "CHK-ABCDEF12"
INTENT = "private-bank-intent-fixture"
CREATED = "2026-11-01T09:00:00"
ORIGIN = "http://127.0.0.1:7861"
CONTROL_ORIGIN = "http://control.localhost:7860"


class TrialReconcileTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-trial-reconcile-")))
        self.billing, self.audit = root / "app_billing.json", root / "dev_vault_audit.jsonl"
        stack.enter_context(patch.object(status_summary, "DATA_FOLDER", root))
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(root), VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), APP_BILLING_PATH=str(self.billing), _vault_sessions={},
        ))
        self.seed_billing({
            "trial_settlements": {TARGET: {"checkout_id": CHECKOUT, "bank_intent_id": INTENT, "created_at": CREATED}},
            "invoices": [{"amount": 25000}], "pending_checkouts": {},
        })
        self.dek = token_bytes(64)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(self.dek)
        self.after_stage = Mock()
        self.preparer = Mock(side_effect=self.observe_preparation)
        self.authority = control.ControlAuthority(prepare_billing_reconcile=self.preparer)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()

    def seed_billing(self, payload):
        write_json_atomic(str(self.billing), payload)
        self.before = self.billing.read_bytes()

    @staticmethod
    def otp_checkout(status):
        return {"username": TARGET, "checkout_id": CHECKOUT, "is_trial": True, "status": status,
                "bank_intent_id": INTENT, "total_paid_rp": 25000}

    @contextmanager
    def observe_preparation(self, target, checkout):
        with actions.prepare_billing_reconcile(target, checkout) as change:
            if change[1] is not None:
                self.after_stage()
            yield change

    def issue(self, bundle=control.OPERATOR):
        request = self.call("request", {"bundle": bundle})
        session_id = request["request_id"]
        pairing = request.get("pairing_code")
        if bundle == control.SOVEREIGN:
            public_id = self.call("poll", {"request_id": session_id})["public_id"]
            self.assertTrue(self.authority.operator_action(self.vault_token, "approve", public_id))
        else:
            self.assertTrue(self.authority.approve(self.vault_token, session_id, pairing))
        grant = self.call("poll", {"request_id": session_id})["grant_id"]
        return session_id, self.call("redeem", {"grant_id": grant})["token"], pairing

    def request_step_up(self, operation="request_billing_elevation", token=None):
        return self.call(operation, {"token": token or self.token, "commit_deadline": control.monotonic() + 1.0})

    def status(self, token=None):
        return self.call("check_billing_elevation", {"token": token or self.token})

    def authorize(self, token=None):
        return self.call("authorize_action", {"capability": CAPABILITY, "token": token or self.token})

    def elevate(self):
        self.assertEqual(self.request_step_up(), {"ok": True})
        status = self.status()["billing_elevation"]
        self.assertEqual(status["state"], "pending")
        public_id = status["public_id"]
        self.assertTrue(self.authority.operator_billing_elevation(self.vault_token, "billing-approve", public_id))
        self.assertEqual(self.authorize(), {"ok": True, "vault_epoch": self.authority.vault_epoch,
                                           "billing_elevation_id": public_id})
        return public_id

    def execute(self, elevation_id, **overrides):
        return self.call("execute_billing_reconcile", {
            "token": self.token, "vault_epoch": self.authority.vault_epoch, "billing_elevation_id": elevation_id,
            "target_id": TARGET, "checkout_id": CHECKOUT, "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + 1.0, **overrides,
        })

    def assert_billing_unchanged(self):
        self.assertEqual(self.billing.read_bytes(), self.before)
        self.assertEqual(list(self.billing.parent.glob("*.tmp")), [])

    def web_browser(self, token=None):
        app = FastAPI()
        gateway = web.ControlBrowser()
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
        browser = TestClient(app, base_url=CONTROL_ORIGIN.replace("http:", "https:"), follow_redirects=False,
                             client=("127.0.0.1", 12345))
        self.addCleanup(browser.close)
        browser.cookies.set(web.SESSION_COOKIE, token or self.token, domain="control.localhost", path="/")
        return browser, gateway, bridge

    def vault_browser(self):
        app = FastAPI()
        web.install_vault_control_panel(app, self.authority, "127.0.0.1:7861")

        @app.get("/")
        def root():
            return {}

        @app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        vault = TestClient(app, base_url=ORIGIN.replace("http:", "https:"), follow_redirects=False,
                           client=("127.0.0.1", 12345))
        self.addCleanup(vault.close)
        vault.get("/")
        self.assertEqual(vault.post("/test-bind", headers={"Origin": ORIGIN}).status_code, 200)
        return vault

    def web_form(self, gateway, token=None):
        return {"csrf": web._nonce(gateway.key, token or self.token, "execute"), "capability": CAPABILITY,
                "target_id": TARGET, "checkout_id": CHECKOUT, "idempotency_key": uuid4().hex,
                "confirmation": "confirmed"}

    @staticmethod
    def web_post(browser, form, **headers):
        return browser.post(web.ACTIONS_PATH, data=form, headers={"Origin": CONTROL_ORIGIN, **headers})

    def assert_web_denied(self, response, *, clear=False):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        cookie = response.headers.get("Set-Cookie", "")
        if clear:
            for value in (web.SESSION_COOKIE + "=", "Max-Age=0", "HttpOnly", "Secure", "SameSite=strict"):
                self.assertIn(value, cookie)
        else:
            self.assertEqual(cookie, "")

    def test_web_denies_nonoperators_and_operator_without_billing_elevation(self):
        for bundle in (control.OBSERVER, control.SOVEREIGN, control.OPERATOR):
            with self.subTest(bundle=bundle):
                _, token, _ = self.issue(bundle)
                browser, gateway, _ = self.web_browser(token)
                response = self.web_post(browser, self.web_form(gateway, token))
                self.assert_web_denied(response)
                self.assertEqual(response.json(), {"detail": "Akses ditolak."})
                page = browser.get(web.CONTROL_PATH).text
                self.assertEqual("Rekonsiliasi Trial Settlements" in page, bundle == control.OPERATOR)
                self.assertEqual("Elevasi /app" in page, bundle == control.OPERATOR)
                self.assertNotIn(CHECKOUT, page)
                request = browser.post(
                    web.BILLING_ACCESS_PATH, headers={"Origin": CONTROL_ORIGIN},
                    data={"csrf": web._nonce(gateway.key, token, "request-billing-access")},
                )
                if bundle == control.OPERATOR:
                    self.assertEqual(request.status_code, 303)
                    self.assert_web_denied(self.web_post(browser, self.web_form(gateway, token)))
                else:
                    self.assert_web_denied(request)
        self.preparer.assert_not_called()
        self.assert_billing_unchanged()

    def test_web_validates_host_origin_csrf_confirmation_and_execution_fields(self):
        browser, gateway, _ = self.web_browser()
        fields = self.web_form(gateway)
        for headers, csrf in (({"Host": "127.0.0.1:7860"}, fields["csrf"]),
                              ({"Origin": ORIGIN}, fields["csrf"]), ({"Origin": ""}, fields["csrf"]),
                              ({}, "invalid")):
            with self.subTest(headers=headers, csrf_valid=csrf == fields["csrf"]):
                self.assert_web_denied(self.web_post(browser, {**fields, "csrf": csrf}, **headers))
                self.assert_web_denied(browser.post(
                    web.BILLING_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN, **headers},
                ))
        self.assertEqual(self.status()["billing_elevation"], {"state": "inactive"})
        self.elevate()
        for field, value in (("confirmation", ""), ("confirmation", "yes"), ("idempotency_key", "invalid key"),
                             ("checkout_id", "CHK-invalid"), ("target_id", "<x>")):
            with self.subTest(field=field, value=value):
                response = self.web_post(browser, {**fields, field: value})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        without_confirmation = {name: value for name, value in fields.items() if name != "confirmation"}
        self.assertEqual(self.web_post(browser, without_confirmation).status_code, 400)
        self.preparer.assert_not_called()
        self.assert_billing_unchanged()

    def test_web_request_approve_reconcile_and_replay(self):
        payload = json.loads(self.before)
        payload["trial_settlements"]['<script>alert("account")</script>'] = {"checkout_id": "CHK-00000001"}
        self.seed_billing(payload)
        browser, _, _ = self.web_browser()
        page = browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Minta Akses Rekonsiliasi", page.text)
        csrf = re.search(r'id="billing-access-request"[^>]+><input[^>]+name="csrf" value="([a-f0-9]{64})"', page.text)[1]
        request = browser.post(web.BILLING_ACCESS_PATH, data={"csrf": csrf}, headers={"Origin": CONTROL_ORIGIN})
        self.assertEqual(request.status_code, 303)
        pending = browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        public_id = self.status()["billing_elevation"]["public_id"]
        self.assertIn(public_id, pending.text)
        self.assertIn("Menunggu persetujuan", pending.text)
        self.assertNotIn(CHECKOUT, pending.text)

        vault = self.vault_browser()
        panel = vault.get(web.PANEL_PATH)
        self.assertEqual(panel.status_code, 200)
        self.assertIn(public_id, panel.text)
        vault_csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
        approval = vault.post(web.PANEL_PATH + "billing-approve", headers={"Origin": ORIGIN},
                              data={"csrf": vault_csrf, "request_id": public_id})
        self.assertEqual(approval.status_code, 303)
        active = browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(active.status_code, 200)
        self.assertIn("Perlu rekonsiliasi", active.text)
        self.assertIn('data-elevation-seconds="billing"', active.text)
        self.assertIn(CREATED, active.text)
        self.assertNotIn("CHK-00000001", active.text)
        self.assertNotIn("alert(", active.text)
        self.assertNotIn(INTENT, active.text)
        self.assertNotIn(TARGET, browser.get(web.STATUS_SUMMARY_PATH).text)
        self.assertNotIn(INTENT, browser.get(web.STATUS_SUMMARY_PATH).text)
        action = re.search(r'<form[^>]+>(?:(?!</form>).)*data-billing-action.*?</form>', active.text)[0]
        form = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]+)"', action))
        self.assertEqual(form["target_id"], TARGET)
        self.assertEqual(form["checkout_id"], CHECKOUT)
        self.assertNotIn("confirmation", form)
        form["confirmation"] = "confirmed"
        first = self.web_post(browser, form)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(self.web_post(browser, form).json(), first.json())
        self.assertEqual(self.web_post(browser, {**form, "checkout_id": "CHK-01234567"}).status_code, 409)
        self.preparer.assert_called_once_with(TARGET, CHECKOUT)
        refreshed = browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertIn("Tidak ada settlement yang perlu direkonsiliasi.", refreshed.text)
        self.assertNotIn(CHECKOUT, refreshed.text)

    def test_web_denies_and_deletes_cookie_if_session_changes_before_commit(self):
        def logout():
            self.call("logout", {"token": self.token, "capability": control.STATUS_READ})

        def disconnect():
            self.authority.mark_bridge_lost()

        def lock():
            self.authority.lock_vault(self.vault_token)

        for interrupt in (logout, disconnect, lock):
            with self.subTest(interrupt=interrupt.__name__):
                self.authority = control.ControlAuthority(prepare_billing_reconcile=self.preparer)
                self.authority.bind_bridge()
                self.call = self.authority.peer_call
                self.session_id, self.token, self.pairing = self.issue()
                browser, gateway, bridge = self.web_browser()
                self.elevate()
                self.after_stage.reset_mock(side_effect=True)

                def cancel():
                    interrupt()
                    if interrupt is disconnect:
                        bridge.call.side_effect = ipc.BridgeUnavailable()

                self.after_stage.side_effect = cancel
                self.assert_web_denied(self.web_post(browser, self.web_form(gateway)), clear=True)
                self.after_stage.assert_called_once_with()
                self.assert_web_denied(browser.get(web.STATUS_SUMMARY_PATH), clear=True)
                self.assert_billing_unchanged()

    def test_web_drops_targets_if_elevation_ends_during_snapshot(self):
        browser, _, _ = self.web_browser()
        self.elevate()
        collect = web.collect_trial_reconcile_targets

        def read_then_revoke():
            rows = collect()
            self.call("revoke_billing_elevation", {"token": self.token})
            return rows

        with patch.object(web, "collect_trial_reconcile_targets", side_effect=read_then_revoke):
            response = browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(TARGET, response.text)
        self.assertNotIn(CHECKOUT, response.text)
        self.assertIn("Minta Akses Rekonsiliasi", response.text)

    def test_summary_reads_only_allowlisted_unresolved_checkout_data(self):
        payload = json.loads(self.before)
        payload["trial_settlements"][TARGET].update(
            password="private-password", token="private-token", cookie="private-cookie", card_number="9999111122223333",
        )
        payload["trial_settlements"].update({
            "malformed-timestamp": {"checkout_id": "CHK-00000001", "created_at": "private-cookie"},
            "malformed-reference": {"checkout_id": "private-token", "created_at": CREATED},
            "already-final": {"checkout_id": "CHK-00000002", "status": "completed"},
            "invalid-status": {"checkout_id": "CHK-00000003", "status": "private-status"},
            "invalid-record": "private-password",
        })
        self.seed_billing(payload)

        def snapshot():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.billing.parent.iterdir()}

        before = snapshot()
        summary = status_summary.collect_status_summary()
        self.assertEqual(summary["portals"]["app"]["billing"]["trial_settlements"], [
            {"checkout_id": "CHK-00000001", "status": "needs_reconciliation", "created_at": None},
            {"checkout_id": CHECKOUT, "status": "needs_reconciliation", "created_at": CREATED},
        ])
        for private in (TARGET, INTENT, "password", "token", "cookie", "card_number", "9999111122223333",
                        "private-status", "25000"):
            self.assertNotIn(private, json.dumps(summary))
        self.assertEqual(snapshot(), before)

    def test_otp_reconciliation_replaces_billing_once_and_replays_result(self):
        payload = json.loads(self.before)
        payload["pending_checkouts"][CHECKOUT] = self.otp_checkout("refund_reconciliation")
        payload["trial_settlements"]["another-account"] = {"checkout_id": "CHK-00000001"}
        self.seed_billing(payload)
        expected = json.loads(self.before)
        del expected["trial_settlements"][TARGET]
        expected["pending_checkouts"][CHECKOUT]["status"] = "failed"
        elevation_id, key = self.elevate(), uuid4().hex
        replace = actions.os.replace
        commits = Mock()

        def check_replace(source, destination):
            if Path(destination) == self.billing:
                self.assertEqual(self.billing.read_bytes(), self.before)
                self.assertEqual(Path(source).parent, self.billing.parent)
                self.assertEqual(json.loads(Path(source).read_bytes()), expected)
                commits()
            return replace(source, destination)

        with patch.object(actions.os, "replace", side_effect=check_replace):
            result = self.execute(elevation_id, idempotency_key=key)
            self.assertTrue(result["ok"])
            self.assertEqual(self.execute(elevation_id, idempotency_key=key), result)
            self.assertEqual(self.execute(elevation_id)["reason"], "target")
        commits.assert_called_once_with()
        self.assertEqual(json.loads(self.billing.read_bytes()), expected)
        self.assertEqual(list(self.billing.parent.glob("*.tmp")), [])

    def test_resolves_otp_marker_after_failed_confirmation_or_terminal_checkout(self):
        original = json.loads(self.before)
        elevation_id = self.elevate()
        for status in ("pending", "failed", "cancelled", "expired"):
            with self.subTest(status=status):
                original["pending_checkouts"][CHECKOUT] = self.otp_checkout(status)
                self.seed_billing(original)
                self.assertTrue(self.execute(elevation_id)["ok"])
                result = json.loads(self.billing.read_bytes())
                self.assertEqual(result["trial_settlements"], {})
                self.assertEqual(result["pending_checkouts"][CHECKOUT]["status"],
                                 "failed" if status == "pending" else status)

    def test_missing_final_and_invalid_entries_are_rejected_without_writes(self):
        marker = json.loads(self.before)["trial_settlements"][TARGET]
        elevation_id = self.elevate()
        for changes in (
            {"trial_settlements": {}},
            {"trial_settlements": {TARGET: {**marker, "checkout_id": "CHK-00000001"}}},
            {"trial_settlements": {TARGET: {**marker, "status": "reconciled"}}},
            {"trial_settlements": {TARGET: {**marker, "status": {"token": "private-token"}}}},
            {"pending_checkouts": {CHECKOUT: self.otp_checkout("completed")}},
            {"pending_checkouts": {CHECKOUT: self.otp_checkout("invalid")}},
            {"pending_checkouts": {CHECKOUT: {**self.otp_checkout("pending"), "username": "another-account"}}},
            {"invoices": [{"checkout_id": CHECKOUT, "username": TARGET, "status": "LUNAS"}]},
        ):
            with self.subTest(changes=changes):
                self.seed_billing({"trial_settlements": {TARGET: marker}, "pending_checkouts": {}, "invoices": [],
                                   **changes})
                self.assertEqual(self.execute(elevation_id)["reason"], "target")
                self.assert_billing_unchanged()
        self.after_stage.assert_not_called()

    def test_missing_billing_file_is_not_created_by_reconciliation(self):
        self.billing.unlink()
        self.assertEqual(self.execute(self.elevate())["reason"], "target")
        self.assertFalse(self.billing.exists())
        self.assertEqual(list(self.billing.parent.glob("*.tmp")), [])

    def test_disconnect_after_staging_discards_checkout_update_and_marker_removal(self):
        payload = json.loads(self.before)
        payload["pending_checkouts"][CHECKOUT] = self.otp_checkout("pending")
        self.seed_billing(payload)

        def disconnect():
            [stage] = self.billing.parent.glob("*.control.tmp")
            staged = json.loads(stage.read_bytes())
            self.assertEqual(staged["pending_checkouts"][CHECKOUT]["status"], "failed")
            self.assertEqual(staged["trial_settlements"], {})
            self.assertEqual(self.billing.read_bytes(), self.before)
            self.authority.mark_bridge_lost()

        self.after_stage.side_effect = disconnect
        self.assertEqual(self.execute(self.elevate())["outcome"], "rejected")
        self.after_stage.assert_called_once_with()
        self.assert_billing_unchanged()

    def test_only_operator_with_separate_approved_elevation_can_reconcile(self):
        for bundle in (control.OBSERVER, control.SOVEREIGN):
            with self.subTest(bundle=bundle):
                _, token, _ = self.issue(bundle)
                self.assertFalse(self.request_step_up(token=token)["ok"])
                self.assertFalse(self.authorize(token)["ok"])
        self.assertFalse(self.authorize()["ok"])
        self.assertFalse(self.execute(uuid4().hex)["ok"])
        self.assertTrue(self.request_step_up("request_app_elevation")["ok"])
        [entry] = self.authority.operator_panel(self.vault_token)["app_elevations"]
        self.assertTrue(self.authority.operator_app_elevation(self.vault_token, "app-approve", entry["public_id"]))
        self.assertFalse(self.execute(entry["public_id"])["ok"])
        self.assertTrue(self.request_step_up()["ok"])
        pending = self.status()
        self.assertTrue(self.request_step_up()["ok"])
        self.assertEqual(self.status()["billing_elevation"]["public_id"], pending["billing_elevation"]["public_id"])
        self.assertFalse(self.authorize()["ok"])
        self.preparer.assert_not_called()
        self.assert_billing_unchanged()
        self.assertTrue(self.execute(self.elevate())["ok"])

    def test_elevation_is_bound_to_its_session_and_scope(self):
        public_id = self.elevate()
        _, other_token, _ = self.issue()
        self.assertFalse(self.authorize(other_token)["ok"])
        self.assertFalse(self.execute(public_id, token=other_token)["ok"])
        self.assertEqual(self.call("revoke_billing_elevation", {"token": other_token}), {"ok": True})
        self.assertTrue(self.authorize()["ok"])
        self.assertFalse(self.call("check", {"token": self.token, "capability": control.APP_SUSPEND})["ok"])
        self.assert_billing_unchanged()

    def test_approval_ttl_is_bounded_by_session_and_vault_auto_lock(self):
        public_id = self.elevate()
        state = self.status()["billing_elevation"]
        self.assertEqual(state["public_id"], public_id)
        self.assertLessEqual(state["remaining_seconds"], 120)
        self.call("revoke_billing_elevation", {"token": self.token})
        session = self.authority._sessions[self.session_id]
        session.deadline = control.monotonic() + 30
        self.elevate()
        self.assertLessEqual(self.status()["billing_elevation"]["remaining_seconds"], 30)
        self.call("revoke_billing_elevation", {"token": self.token})
        with dev_vault._vault_lock:
            dev_vault._vault_sessions[self.vault_token]["last_activity"] -= dev_vault.AUTO_LOCK_SECONDS - 15
        self.elevate()
        self.assertLessEqual(self.status()["billing_elevation"]["remaining_seconds"], 15)

    def test_expiry_and_epoch_change_cancel_staged_commit(self):
        public_id = self.elevate()
        elevation = self.authority._billing_elevations[self.session_id]
        self.after_stage.side_effect = lambda: setattr(elevation, "deadline", control.monotonic())
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertEqual(self.status()["billing_elevation"], {"state": "inactive"})
        self.assert_billing_unchanged()

        public_id = self.elevate()
        epoch = self.authority.vault_epoch
        self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertGreater(self.authority.vault_epoch, epoch)
        self.assertFalse(self.status()["ok"])
        self.assertFalse(self.authority._billing_elevations)
        self.assert_billing_unchanged()

    def test_manual_revoke_and_reapproval_cannot_commit_a_stale_execution(self):
        public_id = self.elevate()

        def replace_approval():
            self.assertTrue(self.authority.operator_billing_elevation(self.vault_token, "billing-revoke", public_id))
            self.assertNotEqual(self.elevate(), public_id)

        self.after_stage.side_effect = replace_approval
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assert_billing_unchanged()
        self.assertEqual(self.call("revoke_billing_elevation", {"token": self.token}), {"ok": True})
        self.assertEqual(self.status()["billing_elevation"], {"state": "inactive"})
        self.assertTrue(self.call("check", {"token": self.token, "capability": control.STATUS_READ})["ok"])

    def test_logout_revokes_elevation_during_commit(self):
        public_id = self.elevate()
        self.after_stage.side_effect = lambda: self.call("logout", {"token": self.token, "capability": control.STATUS_READ})
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.authority._billing_elevations)
        self.assert_billing_unchanged()

    def test_commit_deadline_and_bridge_liveness_are_rechecked_after_staging(self):
        public_id = self.elevate()
        clock = control.monotonic
        with patch.object(control, "monotonic", side_effect=clock) as mocked:
            self.after_stage.side_effect = lambda: setattr(mocked, "side_effect", lambda: clock() + 1.1)
            self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assert_billing_unchanged()
        self.after_stage.side_effect = self.authority.mark_bridge_lost
        self.assertEqual(self.execute(public_id)["outcome"], "rejected")
        self.assertFalse(self.status()["ok"])
        self.assert_billing_unchanged()

    def test_idempotency_replays_and_rejects_different_checkout_account_or_action(self):
        public_id, key = self.elevate(), uuid4().hex
        first = self.execute(public_id, idempotency_key=key)
        self.assertTrue(first["ok"])
        self.assertEqual(self.execute(public_id, idempotency_key=key), first)
        for changed in ({"checkout_id": "CHK-01234567"}, {"target_id": "another-account"}):
            self.assertEqual(self.execute(public_id, idempotency_key=key, **changed),
                             {"ok": False, "reason": "conflict"})
        self.assertEqual(self.call("execute_action", {
            "capability": control.BANK_BLOCK, "token": self.token, "vault_epoch": self.authority.vault_epoch,
            "target_id": TARGET, "idempotency_key": key, "commit_deadline": control.monotonic() + 1.0,
        }), {"ok": False, "reason": "conflict"})
        self.preparer.assert_called_once_with(TARGET, CHECKOUT)
        self.assertEqual(json.loads(self.billing.read_bytes()), {
            "trial_settlements": {}, "invoices": [{"amount": 25000}], "pending_checkouts": {},
        })

    def test_idempotency_limit_is_shared_with_other_actions(self):
        public_id = self.elevate()
        executions = self.authority._executions.setdefault(self.session_id, {})
        for _ in range(128):
            key = uuid4().hex
            executions[key] = control.Execution(key, TARGET, control.BANK_BLOCK, self.authority.vault_epoch)
        self.assertEqual(self.execute(public_id), {"ok": False, "reason": "limit"})
        self.preparer.assert_not_called()
        self.assert_billing_unchanged()

    def test_required_audit_failure_denies_preparation_and_mutation(self):
        public_id = self.elevate()
        audit = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(INTENT)
            return audit(event, *args)

        with patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start):
            result = self.execute(public_id)
        self.assertEqual(result["reason"], "storage")
        self.assertNotIn(INTENT, str(result))
        self.preparer.assert_not_called()
        self.assert_billing_unchanged()

    def test_unconfigured_authority_fails_closed(self):
        self.authority = control.ControlAuthority()
        self.authority.bind_bridge()
        self.call = self.authority.peer_call
        self.session_id, self.token, self.pairing = self.issue()
        self.assertEqual(self.execute(self.elevate())["reason"], "storage")
        self.assert_billing_unchanged()

    def test_allowlisted_audit_contains_only_capability_outcome_and_correlation(self):
        public_id, key = self.elevate(), uuid4().hex
        result = self.execute(public_id, idempotency_key=key)
        self.assertTrue(result["ok"])
        self.call("revoke_billing_elevation", {"token": self.token})
        audit = self.audit.read_text(encoding="utf-8")
        for private in (TARGET, CHECKOUT, INTENT, key, self.session_id, self.vault_token,
                        self.token, self.pairing, self.dek.hex()):
            self.assertNotIn(private, audit)
        entries = [json.loads(line) for line in audit.splitlines()][2:]
        self.assertEqual([entry["action"] for entry in entries], [
            "CONTROL_BILLING_ELEVATION_REQUEST", "CONTROL_BILLING_ELEVATION_APPROVE",
            "CONTROL_EXECUTE_START", "CONTROL_EXECUTE", "CONTROL_BILLING_ELEVATION_END",
        ])
        for entry, correlation in zip(entries, (public_id, public_id, result["execution_id"],
                                               result["execution_id"], public_id)):
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"].keys(), {"outcome", "capability", "correlation_id"})
            self.assertEqual(entry["details"]["capability"], CAPABILITY)
            self.assertEqual(entry["details"]["correlation_id"], correlation)
        for capability in (control.STATUS_READ, TARGET):
            with self.assertRaises(ValueError):
                dev_vault.record_control_plane_audit("billing_elevation_approve", "approved", capability, uuid4())

    def test_dev_vault_preserves_import_isolation(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        modules.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        forbidden = {"main", "auth", "ui", "vault", "billing", "bank_service", "bank_portal", "work_service", "work_portal"}
        self.assertFalse(modules & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in modules if name))

    def test_vault_panel_warns_and_requires_csrf_for_billing_decision(self):
        app = FastAPI()
        web.install_vault_control_panel(app, self.authority, "127.0.0.1:7861")

        @app.get("/")
        def root():
            return {}

        @app.post("/test-bind")
        def bind(request: Request):
            return request.state.control_vault_panel.bind(request, self.vault_token)

        self.assertTrue(self.request_step_up()["ok"])
        public_id = self.status()["billing_elevation"]["public_id"]
        with TestClient(app, base_url=ORIGIN.replace("http:", "https:"), follow_redirects=False,
                        client=("127.0.0.1", 12345)) as vault:
            vault.get("/")
            vault.post("/test-bind", headers={"Origin": ORIGIN})
            panel = vault.get(web.PANEL_PATH)
            self.assertEqual(panel.status_code, 200)
            for label in ("trial_settlements", CAPABILITY, "Peringatan dampak finansial", public_id):
                self.assertIn(label, panel.text)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', panel.text)[1]
            approval = web.PANEL_PATH + "billing-approve"
            bad = vault.post(approval, data={"request_id": public_id}, headers={"Origin": ORIGIN})
            self.assertEqual(bad.status_code, 403)
            self.assertFalse(self.authorize()["ok"])
            fields = {"request_id": public_id, "csrf": csrf}
            self.assertEqual(vault.post(approval, data=fields, headers={"Origin": ORIGIN}).status_code, 303)
            self.assertTrue(self.authorize()["ok"])
            revoke = web.PANEL_PATH + "billing-revoke"
            self.assertEqual(vault.post(revoke, data=fields, headers={"Origin": ORIGIN}).status_code, 303)
            self.assertFalse(self.authorize()["ok"])

    def test_websocket_ipc_replies_after_releasing_billing_locks_in_reverse_order(self):
        self.authority = control.ControlAuthority(prepare_billing_reconcile=self.preparer)
        credentials = BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        events = []
        sign_frame = ipc.sign_frame

        @contextmanager
        def trace_lock(path):
            with get_process_file_lock(path):
                events.append(("acquire", Path(path).name))
                yield
            events.append(("release", Path(path).name))

        def trace_frame(credentials, direction, operation, sequence, nonce, body):
            if direction == "reply" and operation == "execute_billing_reconcile":
                events.append(("reply", operation))
            return sign_frame(credentials, direction, operation, sequence, nonce, body)

        with socket.socket() as listener, ExitStack() as stack:
            stack.enter_context(patch.object(control, "get_process_file_lock", side_effect=trace_lock))
            stack.enter_context(patch.object(ipc, "sign_frame", side_effect=trace_frame))
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen()
            app = FastAPI()
            BridgeServer(self.authority, credentials, port=port).install(app)
            server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
            worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            worker.start()

            def stop_server():
                server.should_exit = True
                worker.join(5)
                self.assertFalse(worker.is_alive())

            stack.callback(stop_server)
            bridge = BridgeClient.connect(credentials, port=port, startup_timeout=5)
            stack.callback(bridge.close)
            self.call = bridge.call
            self.session_id, self.token, self.pairing = self.issue()
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
            public_id = self.elevate()
            self.assertTrue(bridge.allows(self.token, CAPABILITY))
            self.after_stage.side_effect = lambda: events.append(("stage", "app_billing.json"))
            self.assertTrue(self.execute(public_id)["ok"])
            self.assertEqual(events, [
                ("acquire", "app_billing.json.checkout.lock"),
                ("acquire", "app_billing.json.lock"),
                ("stage", "app_billing.json"),
                ("release", "app_billing.json.lock"),
                ("release", "app_billing.json.checkout.lock"),
                ("reply", "execute_billing_reconcile"),
            ])
            self.assertTrue(self.call("revoke_billing_elevation", {"token": self.token})["ok"])
            self.assertFalse(bridge.allows(self.token, CAPABILITY))
