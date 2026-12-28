"""Integration & security tests for Tahap 3 /work/office UI, HRD/Admin panel, Freeze middleware, and /bank analytics."""

from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import bank_admin_features
import bank_portal
import bank_premium_features
import bank_service
import main as main_mod
import work_office_portal as wop_ui
import work_office_service as wos
import work_portal
import work_service


class _FakeControlPlaneClient:
    def __init__(self, *, work_allowed: bool = True, bank_gateway_allowed: bool = True) -> None:
        self.work_allowed = work_allowed
        self.bank_gateway_allowed = bank_gateway_allowed

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if scope == "/work":
            return self.work_allowed
        return True

    def bank_requests_allowed(self, *, surface: str = "web") -> bool:
        if surface == "gateway":
            return self.bank_gateway_allowed
        return True


class WorkOfficeStage3UITests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.data_dir = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-office-stage3-")))

        self.bank_users_path = self.data_dir / "bank_users.json"
        self.bank_sessions_path = self.data_dir / "bank_sessions.json"
        self.bank_secret_path = self.data_dir / ".bank_browser_secret"
        self.bank_ledger_path = self.data_dir / "bank_ledger.json"
        self.billing_key_path = self.data_dir / ".billing_card_key"
        self.work_users_path = self.data_dir / "work_users.json"
        self.work_sessions_path = self.data_dir / "work_sessions.json"
        self.work_profiles_path = self.data_dir / "work_profiles.json"
        self.work_secret_path = self.data_dir / ".work_browser_secret"
        self.office_path = self.data_dir / "work_office.json"

        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.data_dir),
            BANK_USERS_PATH=str(self.bank_users_path),
            BANK_SESSIONS_PATH=str(self.bank_sessions_path),
            BANK_SECRET_PATH=str(self.bank_secret_path),
            BANK_LEDGER_PATH=str(self.bank_ledger_path),
            BILLING_KEY_PATH=str(self.billing_key_path),
        ))
        stack.enter_context(patch.multiple(
            work_service,
            WORK_USERS_PATH=str(self.work_users_path),
            WORK_SESSIONS_PATH=str(self.work_sessions_path),
            WORK_PROFILES_PATH=str(self.work_profiles_path),
            WORK_SECRET_PATH=str(self.work_secret_path),
        ))
        stack.enter_context(patch.multiple(
            wos,
            DATA_FOLDER=str(self.data_dir),
            WORK_OFFICE_PATH=str(self.office_path),
        ))

        bank_service.set_control_plane_client(None)
        self.addCleanup(lambda: bank_service.set_control_plane_client(None))

        ok, msg, _ = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank"
        )
        self.assertTrue(ok, msg)
        ok, msg, _ = bank_service.register_bank_customer(
            "andi", "UserPass123!", "UserPass123!", display_name="Andi"
        )
        self.assertTrue(ok, msg)
        ok, msg, _ = bank_service.register_bank_customer(
            "budi", "UserPass123!", "UserPass123!", display_name="Budi"
        )
        self.assertTrue(ok, msg)

        self.cards = {
            "andi": {
                "bank_username": "andi",
                "account_number": "1000000001",
                "card_last4": "1111",
                "card_fingerprint": "fp-andi-1111",
            },
            "budi": {
                "bank_username": "budi",
                "account_number": "1000000002",
                "card_last4": "2222",
                "card_fingerprint": "fp-budi-2222",
            },
        }
        stack.enter_context(
            patch.object(
                work_service,
                "gateway_check_card_binding",
                side_effect=lambda uname, fp: (
                    (True, "", self.cards[uname])
                    if uname in self.cards and self.cards[uname]["card_fingerprint"] == fp
                    else (False, "Kartu tidak cocok.", None)
                ),
            )
        )

        with patch.object(
            work_service,
            "gateway_verify_debit_card",
            return_value=(True, "", self.cards["andi"]),
        ):
            ok, msg, self.andi_token = work_service.login_worker_with_card("9999000000001111", "12/35", "111")
            self.assertTrue(ok, msg)

        with patch.object(
            work_service,
            "gateway_verify_debit_card",
            return_value=(True, "", self.cards["budi"]),
        ):
            ok, msg, self.budi_token = work_service.login_worker_with_card("9999000000002222", "12/35", "222")
            self.assertTrue(ok, msg)

        ok, msg, self.admin_token = work_service.setup_first_work_admin(
            "hrd_admin", "WorkAdmin123!", "WorkAdmin123!", display_name="HRD Admin"
        )
        self.assertTrue(ok, msg)

        self.app = FastAPI()
        self.app.add_middleware(main_mod._GlobalFreezeMiddleware)
        wop_ui.install_work_office_routes(self.app)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def _read_office(self) -> dict:
        return json.loads(self.office_path.read_text(encoding="utf-8"))

    def _auth_headers(self, token: str, *, with_csrf: bool = False) -> dict:
        headers = {wop_ui.OFFICE_SESSION_HEADER: token}
        if with_csrf:
            headers[wop_ui.OFFICE_CSRF_HEADER] = wop_ui.compute_office_csrf_token(token)
        return headers

    def test_work_portal_topbar_has_masuk_kantor_button(self) -> None:
        html = work_portal._render_topbar_html({"portal_title": "CELESTE WORK HUB", "portal_tagline": "Uji"})
        self.assertIn("Masuk Kantor", html)
        self.assertIn('href="/work/office"', html)
        self.assertEqual(bank_portal.AUTH_OUTPUT_COUNT, 71)

    def test_unauthenticated_requests_fail_closed(self) -> None:
        resp_html = self.client.get("/work/office", follow_redirects=False)
        self.assertEqual(resp_html.status_code, 303)
        self.assertEqual(resp_html.headers.get("location"), "/work/")
        self.assertEqual(resp_html.headers.get("cache-control"), "no-store")

        resp_slash = self.client.get("/work/office/", follow_redirects=False)
        self.assertEqual(resp_slash.status_code, 303)
        self.assertEqual(resp_slash.headers.get("location"), "/work/")

        resp_json_page = self.client.get("/work/office", headers={"Accept": "application/json"})
        self.assertEqual(resp_json_page.status_code, 401)
        self.assertEqual(resp_json_page.headers.get("cache-control"), "no-store")

        for method, path in (
            ("GET", "/work/office/api/state"),
            ("POST", "/work/office/api/apply"),
            ("POST", "/work/office/api/shift/start"),
            ("GET", "/work/office/api/admin/overview"),
            ("POST", "/work/office/api/admin/cash/topup"),
        ):
            fn = self.client.get if method == "GET" else self.client.post
            r = fn(path, headers={wop_ui.OFFICE_SESSION_HEADER: "WRKS-invalid"})
            self.assertEqual(r.status_code, 401, f"{method} {path}")
            self.assertEqual(r.headers.get("cache-control"), "no-store")

    def test_full_user_flow_never_leaks_answer_keys_and_enforces_csrf(self) -> None:
        # POST tanpa CSRF ditolak 403
        bad_csrf = self.client.post(
            "/work/office/api/apply",
            headers=self._auth_headers(self.andi_token, with_csrf=False),
            json={"tier_id": "junior_1"},
        )
        self.assertEqual(bad_csrf.status_code, 403)

        # Apply -> tes masuk 3 soal tanpa bocor correct_answer di JSON maupun HTML
        apply_resp = self.client.post(
            "/work/office/api/apply",
            headers=self._auth_headers(self.andi_token, with_csrf=True),
            json={"tier_id": "junior_1"},
        )
        self.assertEqual(apply_resp.status_code, 200, apply_resp.text)
        self.assertNotIn("correct_answer", apply_resp.text)

        html_page = self.client.get("/work/office/", headers=self._auth_headers(self.andi_token))
        self.assertEqual(html_page.status_code, 200)
        self.assertNotIn("correct_answer", html_page.text)
        self.assertEqual(html_page.headers.get("cache-control"), "no-store")

        raw = self._read_office()
        et_answers = {
            q["id"]: q["correct_answer"]
            for q in raw["employees"]["andi"]["entrance_test"]["questions"]
        }
        submit_et = self.client.post(
            "/work/office/api/test/submit",
            headers=self._auth_headers(self.andi_token, with_csrf=True),
            json={"answers": et_answers},
        )
        self.assertEqual(submit_et.status_code, 200, submit_et.text)
        self.assertEqual(submit_et.json()["result"]["status"], wos.STATUS_PENDING_HRD)

        # Admin approve & top-up kas bulanan
        app_resp = self.client.post(
            "/work/office/api/admin/applications/approve",
            headers=self._auth_headers(self.admin_token, with_csrf=True),
            json={"worker_id": "andi", "tier_id": "junior_1"},
        )
        self.assertEqual(app_resp.status_code, 200, app_resp.text)
        self.assertEqual(app_resp.json()["employee"]["status"], wos.STATUS_PROBATION)

        # Tanpa kas cukup, start shift ditolak 409 fail-closed
        blocked_shift = self.client.post(
            "/work/office/api/shift/start",
            headers=self._auth_headers(self.andi_token, with_csrf=True),
            json={},
        )
        self.assertEqual(blocked_shift.status_code, 409)

        topup_resp = self.client.post(
            "/work/office/api/admin/cash/topup",
            headers=self._auth_headers(self.admin_token, with_csrf=True),
            json={},
        )
        self.assertEqual(topup_resp.status_code, 200, topup_resp.text)
        self.assertGreater(topup_resp.json()["result"]["company_cash_after_rp"], 0)

        # Start shift -> JSON & HTML tidak pernah bocor correct_answer
        start_resp = self.client.post(
            "/work/office/api/shift/start",
            headers=self._auth_headers(self.andi_token, with_csrf=True),
            json={},
        )
        self.assertEqual(start_resp.status_code, 200, start_resp.text)
        self.assertNotIn("correct_answer", start_resp.text)
        shift_id = start_resp.json()["shift"]["shift_id"]

        shift_html = self.client.get("/work/office/", headers=self._auth_headers(self.andi_token))
        self.assertEqual(shift_html.status_code, 200)
        self.assertNotIn("correct_answer", shift_html.text)

        raw = self._read_office()
        shift_answers = {
            t["id"]: t["correct_answer"]
            for t in raw["shifts"][shift_id]["tasks"]
        }
        submit_shift = self.client.post(
            "/work/office/api/shift/submit",
            headers=self._auth_headers(self.andi_token, with_csrf=True),
            json={"shift_id": shift_id, "answers": shift_answers},
        )
        self.assertEqual(submit_shift.status_code, 200, submit_shift.text)
        payload = submit_shift.json()
        self.assertEqual(payload["payroll"]["payout_status"], wos.PAYOUT_STATUS_PAID)
        slip = payload["state"]["shifts"][0]["payroll_estimate"]
        self.assertEqual(slip["gross_rp"], slip["tax_rp"] + slip["net_rp"])
        self.assertEqual(slip["payout_status"], wos.PAYOUT_STATUS_PAID)

        # Cookie sesi /work juga harus bekerja
        self.client.cookies.set(wop_ui.OFFICE_SESSION_COOKIE, self.andi_token, path="/work")
        state_via_cookie = self.client.get("/work/office/api/state")
        self.assertEqual(state_via_cookie.status_code, 200)
        self.assertNotIn("correct_answer", state_via_cookie.text)
        self.client.cookies.clear()

    def test_admin_panel_denied_for_regular_worker_and_works_for_admin(self) -> None:
        admin_endpoints = (
            ("GET", "/work/office/api/admin/overview", None),
            ("POST", "/work/office/api/admin/applications/approve", {"worker_id": "andi"}),
            ("POST", "/work/office/api/admin/applications/reject", {"worker_id": "andi", "reason": "No"}),
            ("POST", "/work/office/api/admin/employees/remove", {"worker_id": "andi"}),
            ("POST", "/work/office/api/admin/cash/topup", {}),
            ("POST", "/work/office/api/admin/config", {"payroll_tax_pct": 15}),
            ("POST", "/work/office/api/admin/payroll/pay", {"shift_id": "SHF-X"}),
        )
        for method, path, body in admin_endpoints:
            fn = self.client.get if method == "GET" else self.client.post
            kwargs = {"headers": self._auth_headers(self.andi_token, with_csrf=True)}
            if body is not None:
                kwargs["json"] = body
            r = fn(path, **kwargs)
            self.assertEqual(r.status_code, 403, f"Worker should be denied: {method} {path}")

        # Admin bisa ubah config & baca overview
        cfg_resp = self.client.post(
            "/work/office/api/admin/config",
            headers=self._auth_headers(self.admin_token, with_csrf=True),
            json={"pay_period_mode": "weekly", "payroll_tax_pct": 12, "max_regular_quota": 2},
        )
        self.assertEqual(cfg_resp.status_code, 200, cfg_resp.text)
        self.assertEqual(cfg_resp.json()["config"]["pay_period_mode"], "weekly")
        self.assertEqual(cfg_resp.json()["config"]["payroll_tax_pct"], 12)

        # Admin reject & remove karyawan membebaskan kuota
        self.client.post(
            "/work/office/api/apply",
            headers=self._auth_headers(self.budi_token, with_csrf=True),
            json={"tier_id": "junior_1"},
        )
        rej = self.client.post(
            "/work/office/api/admin/applications/reject",
            headers=self._auth_headers(self.admin_token, with_csrf=True),
            json={"worker_id": "budi", "reason": "Berkas belum lengkap"},
        )
        self.assertEqual(rej.status_code, 200, rej.text)
        self.assertEqual(rej.json()["employee"]["status"], wos.STATUS_TERMINATED)

        rm = self.client.post(
            "/work/office/api/admin/employees/remove",
            headers=self._auth_headers(self.admin_token, with_csrf=True),
            json={"worker_id": "budi"},
        )
        self.assertEqual(rm.status_code, 200, rm.text)
        self.assertTrue(rm.json()["result"]["removed"])

        ov = self.client.get(
            "/work/office/api/admin/overview",
            headers=self._auth_headers(self.admin_token),
        )
        self.assertEqual(ov.status_code, 200)
        self.assertNotIn("correct_answer", ov.text)

    def test_work_freeze_and_global_freeze_block_office_routes(self) -> None:
        cp_client = _FakeControlPlaneClient(work_allowed=False, bank_gateway_allowed=True)
        self.app.state.control_plane_client = cp_client
        bank_service.set_control_plane_client(cp_client)

        r_html = self.client.get("/work/office", headers=self._auth_headers(self.andi_token))
        self.assertEqual(r_html.status_code, 503)
        self.assertEqual(r_html.headers.get("cache-control"), "no-store")

        r_api = self.client.get(
            "/work/office/api/state",
            headers={**self._auth_headers(self.andi_token), "Accept": "application/json"},
        )
        self.assertEqual(r_api.status_code, 503)
        self.assertEqual(r_api.json(), {"error": "service_frozen"})
        self.assertEqual(r_api.headers.get("cache-control"), "no-store")

        # Buka kembali Freeze -> akses normal
        cp_client.work_allowed = True
        r_ok = self.client.get("/work/office/api/state", headers=self._auth_headers(self.andi_token))
        self.assertEqual(r_ok.status_code, 200)

    def test_bank_analytics_and_labels_recognize_payroll_salary_and_tax(self) -> None:
        account = {
            "balance_rp": 500_000,
            "mutations": [
                {"time": "2026-12-01T09:00:00", "type": "DEPOSIT", "amount_rp": 200_000, "description": "Simulasi"},
                {"time": "2026-12-02T09:00:00", "type": "PAYROLL_SALARY", "amount_rp": 90_000, "description": "Gaji shift"},
                {"time": "2026-12-03T09:00:00", "type": "WORK_REWARD", "amount_rp": 10_000, "description": "Misi"},
            ],
        }
        report = bank_premium_features.compute_financial_analytics(
            account, payments=[], username="andi", month_key="2026-12"
        )
        self.assertEqual(report["deposit_simulation_rp"], 200_000)
        self.assertEqual(report["payroll_salary_rp"], 90_000)
        self.assertEqual(report["work_income_rp"], 10_000)
        self.assertEqual(report["total_inflow_rp"], 300_000)

        cats = {c["key"]: c for c in report["inflow_categories"]}
        self.assertIn("payroll_salary", cats)
        self.assertEqual(cats["payroll_salary"]["amount_rp"], 90_000)
        self.assertEqual(sum(c["amount_rp"] for c in report["inflow_categories"]), report["total_inflow_rp"])

        mut_rows = bank_portal._format_mutations([
            {"time": "2026-12-02T09:00:00", "type": "PAYROLL_SALARY", "description": "Gaji shift", "amount_rp": 90_000, "balance_after_rp": 90_000},
            {"time": "2026-12-02T09:00:00", "type": "PAYROLL_TAX", "description": "Pajak payroll", "amount_rp": 10_000, "balance_after_rp": 10_000},
        ])
        self.assertIn("Gaji Kantor", mut_rows[0][1])
        self.assertIn("Pajak Payroll", mut_rows[1][1])

        analytics_rows = bank_portal._format_analytics_table_rows(report)
        self.assertTrue(any("PAYROLL_SALARY" in r[3] for r in analytics_rows))

        treasury_md = bank_portal._render_treasury_summary_md({"payroll_tax_total_rp": 10_000})
        self.assertIn("Pajak Payroll", treasury_md)

        self.assertIn("PAYROLL_SALARY", bank_admin_features._ACTION_LABELS)
        self.assertIn("PAYROLL_TAX", bank_admin_features._ACTION_LABELS)
        self.assertEqual(bank_portal.AUTH_OUTPUT_COUNT, 71)


if __name__ == "__main__":
    unittest.main()
