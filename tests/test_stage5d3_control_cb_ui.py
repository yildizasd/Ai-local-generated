"""Tests for Tahap 5D-3: Central Bank UI & routes under /control/ (Sovereign only)."""

from base64 import b64encode
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import bank_service
import central_bank_service as cb
import config
import control_plane as control
import control_plane_ipc as ipc
import control_plane_web as web
import dev_vault
import work_coin_pool
import work_service

WIB_TZ = timezone(timedelta(hours=7))


def _issue_sovereign(case, authority, call, vault_token):
    request_id = call("request", {"bundle": control.SOVEREIGN})["request_id"]
    public_id = call("poll", {"request_id": request_id})["public_id"]
    case.assertTrue(authority.operator_action(vault_token, "approve", public_id))
    grant = call("poll", {"request_id": request_id})["grant_id"]
    return request_id, call("redeem", {"grant_id": grant})["token"]


def _seed_bank_ledger(path: Path, balance_rp: int = 0) -> None:
    ledger = bank_service._empty_ledger_store()
    ledger["treasury"]["balance_rp"] = balance_rp
    path.write_text(json.dumps(ledger), encoding="utf-8")


class Stage5D3ControlCentralBankUITests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-cb-ui-")))
        self.stack.enter_context(patch.object(config, "DATA_FOLDER", str(self.root)))
        self.cb_file = self.root / cb.CENTRAL_BANK_FILENAME
        self.cb_lock = self.root / cb.CENTRAL_BANK_LOCK_FILENAME
        self.pool_file = self.root / work_coin_pool.WORK_COIN_POOL_FILENAME
        self.pool_lock = self.root / work_coin_pool.WORK_COIN_POOL_LOCK_FILENAME
        self.ledger_file = self.root / "bank_ledger.json"
        self.profiles_file = self.root / "work_profiles.json"

        self.stack.enter_context(patch.multiple(
            cb,
            DATA_FOLDER=str(self.root),
            CENTRAL_BANK_PATH=str(self.cb_file),
            CENTRAL_BANK_LOCK_PATH=str(self.cb_lock),
        ))
        self.stack.enter_context(patch.object(bank_service, "BANK_LEDGER_PATH", str(self.ledger_file)))
        self.stack.enter_context(patch.multiple(
            work_coin_pool,
            DATA_FOLDER=str(self.root),
            WORK_COIN_POOL_PATH=str(self.pool_file),
            WORK_COIN_POOL_LOCK_PATH=str(self.pool_lock),
        ))
        self.stack.enter_context(patch.object(work_service, "WORK_PROFILES_PATH", str(self.profiles_file)))
        self.stack.enter_context(patch.object(bank_service, "is_bank_gateway_available", return_value=True))
        self.stack.enter_context(patch.object(work_service, "is_work_portal_available", return_value=True))
        self.stack.enter_context(patch.object(
            dev_vault,
            "VAULT_AUDIT_LOG_PATH",
            str(self.root / "dev_vault_audit.jsonl"),
        ))

        self.authority = control.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = ipc.BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        self.session_id, self.token = _issue_sovereign(self, self.authority, self.bridge.call, self.vault_token)

        app = FastAPI()
        app.state.control_plane_client = self.bridge
        self.gateway = web.ControlBrowser()
        with patch.object(web, "ControlBrowser", return_value=self.gateway):
            web.install_control_browser(app, 7860)
        self.origin = "http://control.localhost:7860"
        self.browser = self.stack.enter_context(TestClient(
            app, base_url=self.origin.replace("http:", "https:"), client=("127.0.0.1", 12345),
        ))
        self.set_session(self.token)

    def set_session(self, token):
        self.browser.cookies.clear()
        if token is not None:
            self.browser.cookies.set(web.SESSION_COOKIE, token, domain="control.localhost", path="/")

    def issue(self, bundle):
        req = self.bridge.call("request", {"bundle": bundle})
        request_id = req["request_id"]
        self.assertTrue(self.authority.approve(self.vault_token, request_id, req["pairing_code"]))
        grant = self.bridge.call("poll", {"request_id": request_id})["grant_id"]
        return self.bridge.call("redeem", {"grant_id": grant})["token"]

    def csrf(self, purpose, token=None):
        return web._nonce(self.gateway.key, token or self.token, purpose)

    def post_cb(self, path, form, **headers):
        return self.browser.post(path, data=form, headers={"Origin": self.origin, **headers})

    def assert_csp_and_headers(self, response, *, is_document=False):
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        csp = response.headers["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        if is_document:
            for tag, expected_count in (("script", 2), ("style", 2)):
                blocks = re.findall(fr"<{tag}>(.*?)</{tag}>", response.text, re.S)
                self.assertEqual(len(blocks), expected_count)
                allowed = re.search(fr"(?:^|; ){tag}-src ([^;]+)", csp)[1].split()
                self.assertCountEqual(allowed, [
                    f"'sha256-{b64encode(sha256(block.encode()).digest()).decode('ascii')}'"
                    for block in blocks
                ])
            self.assertNotIn("'unsafe-inline'", re.search(r"(?:^|; )style-src ([^;]+)", csp)[1])
            self.assertNotIn("'unsafe-inline'", re.search(r"(?:^|; )script-src ([^;]+)", csp)[1])
            self.assertIn("connect-src 'self'", csp)

    def test_panel_is_read_only_when_central_bank_file_missing(self):
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        for marker in (
            'id="central-bank-panel"',
            "Belum diinisialisasi (baca-saja)",
            "Kas Seimbang",
            "Kurs Aktif",
            "Total Kewajiban Gabungan",
            "Utang Pokok /bank",
            "Utang Pokok /work",
            "Total Pinjaman Bank Sentral",
            "Beredar Bersih",
            "Kas Cadangan /bank",
            "Kas Bandar Slot /work",
            "Nilai Setara Rupiah (Kurs Aktif)",
            "Total Bunga Coin Terbakar (Historis)",
            "Kebijakan &amp; Pemeliharaan",
            'id="cb-fx-rate-form"',
            'id="cb-interest-rates-form"',
            'id="cb-loan-bank-form"',
            'id="cb-loan-work-form"',
            'id="cb-repay-bank-form"',
            'id="cb-repay-work-form"',
            'id="cb-run-interest-form"',
            'id="cb-reconcile-form"',
        ):
            self.assertIn(marker, page.text)
        for removed_badge in (
            "Buku Rp: Δ = 0",
            "Lintas /bank: Δ = 0",
            "Buku Coin: Δ = 0",
            "Lintas /work: Δ = 0",
            "Pool: Δ = 0",
        ):
            self.assertNotIn(removed_badge, page.text)

        summary_json = self.browser.get(web.STATUS_SUMMARY_PATH)
        summary_html = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(summary_json.status_code, 200)
        self.assertEqual(summary_html.status_code, 200)
        self.assertIn('id="central-bank-panel"', summary_html.text)
        for document in (page, summary_html):
            for label in ("Aksi Bank Sentral hari ini (WIB)", "Transaksi Bank Sentral tercatat",
                          "Transaksi Bank Sentral tertunda", "Persetujuan sesi menunggu"):
                self.assertIn(f"<dt>{label}</dt><dd>0</dd>", document.text)
            self.assertIn("Menampilkan 0 dari 0 entri", document.text)
            self.assertIn('class="cb-interest-reminder" data-tone="muted"', document.text)
            self.assertEqual(document.text.count('cb-badge-muted">Belum diinisialisasi</span>'), 4)
            self.assertNotIn("Periode sebelumnya belum tercatat", document.text)
            self.assertNotIn('data-cb-interest-period="', document.text)

        self.assertFalse(self.cb_file.exists())
        self.assertFalse(self.cb_lock.exists())
        self.assertFalse(self.pool_file.exists())
        self.assertFalse(self.pool_lock.exists())
        self.assertFalse(self.ledger_file.exists())

    def test_daily_audit_counts_full_log_across_wib_midnight(self):
        now = datetime(2026, 12, 28, 0, 30, tzinfo=WIB_TZ)
        current = {"event": "FX_RATE_CHANGED", "timestamp_wib": "2026-12-27T17:00:00Z"}
        state = cb._default_cb_state(now=now)
        state["audit_log"] = [current] * 51 + [
            {"event": "PREVIOUS_DAY", "timestamp_wib": "2026-12-27T16:59:59+00:00"},
            {"event": "NEXT_DAY", "timestamp_wib": "2026-12-28T17:00:00+00:00"},
            {"event": "INVALID_TIMESTAMP", "timestamp_wib": "invalid"},
            {"event": "LOCAL_TIME", "timestamp_wib": "2026-12-28T00:00:00"},
        ]
        self.cb_file.write_text(json.dumps(state), encoding="utf-8")
        original = self.cb_file.read_bytes()
        with patch.object(web, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda tz=None: now.astimezone(tz)
            page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertIn("<dt>Aksi Bank Sentral hari ini (WIB)</dt><dd>52</dd>", page.text)
        self.assertIn("Menampilkan 50 dari 50 entri", page.text)
        self.assertEqual(self.cb_file.read_bytes(), original)
        self.assertFalse(self.pool_file.exists())
        self.assertFalse(self.pool_lock.exists())

    def test_session_stats_count_pending_elevation_in_operator_dashboard(self):
        token = self.issue(control.OPERATOR)
        self.set_session(token)
        response = self.browser.post(web.APP_ACCESS_PATH, data={"csrf": self.csrf("request-app-access", token)},
                                     headers={"Origin": self.origin}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        fragment = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(fragment.status_code, 200)
        self.assertIn("<dt>Persetujuan sesi menunggu</dt><dd>1</dd>", fragment.text)
        self.assertNotIn("Aksi Bank Sentral hari ini", fragment.text)
        self.assertFalse(self.cb_file.exists())
        self.assertFalse(self.cb_lock.exists())

    @unittest.skipUnless(which("node"), "Node.js is needed to run the dashboard script tests")
    def test_audit_filter_navigation_and_interest_shortcuts_in_javascript(self):
        fixture = Path(__file__).with_name("control_dashboard_interactions.js")
        result = subprocess.run(
            ["node", str(fixture)], input=web._DASHBOARD_SCRIPT, encoding="utf-8",
            capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_interest_reminder_finds_per_target_gaps_at_wib_month_boundary(self):
        state = cb._default_cb_state(now=datetime(2025, 12, 1, tzinfo=WIB_TZ))
        self.cb_file.write_text(json.dumps(state), encoding="utf-8")
        boundary = datetime(2026, 3, 31, 17, tzinfo=timezone.utc)
        result = cb.run_monthly_interest(
            "Sovereign", "2026-01", now=boundary, target="bank",
            auth_verifier=lambda actor: True, data_folder=self.root,
        )
        self.assertEqual(result["results"]["bank"]["status"], cb.RUN_STATUS_ZERO_PRINCIPAL)

        with patch.object(web, "datetime", wraps=datetime) as clock:
            clock.now.return_value = (boundary - timedelta(seconds=1)).astimezone(WIB_TZ)
            march = self.browser.get(web.CONTROL_PATH)
            clock.now.return_value = boundary.astimezone(WIB_TZ)
            april = self.browser.get(web.CONTROL_PATH)

        self.assertEqual(march.status_code, 200)
        self.assertEqual(april.status_code, 200)
        self.assertIn("Bunga bulanan 2026-03 WIB", march.text)
        self.assertIn("Bunga bulanan 2026-04 WIB", april.text)
        self.assertIn('value="2026-04" maxlength="7" required', april.text)
        self.assertIn('class="cb-interest-reminder" data-tone="warn"', april.text)
        self.assertIn('cb-badge-muted">Tidak Ada Kewajiban</span>', april.text)
        self.assertIn("Periode sebelumnya belum tercatat: <strong>3</strong> (2025-12, 2026-02, 2026-03)", april.text)
        self.assertIn("Periode sebelumnya belum tercatat: <strong>4</strong> (2025-12, 2026-01, 2026-02 …)", april.text)
        self.assertIn("Periode sebelumnya belum tercatat: 7 (per target)", april.text)
        self.assertEqual(april.text.count('data-cb-interest-period="2026-01"'), 1)
        self.assertNotIn('data-cb-interest-period="2026-04"', april.text)
        self.assertFalse(self.pool_file.exists())
        self.assertFalse(self.pool_lock.exists())

    def test_work_pool_capital_displays_signed_manual_adjustments_read_only(self):
        def assert_pool_capital(adjustment, total):
            page = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
            self.assertEqual(page.status_code, 200)
            self.assertIn(f"<dt>Penyesuaian Manual /work</dt><dd>{adjustment}\u00a0Coin</dd>", page.text)
            self.assertIn(f"<dt>Total Modal Masuk Pool</dt><dd>{total}\u00a0Coin</dd>", page.text)

        assert_pool_capital("0", "0")
        for path in (self.cb_file, self.cb_lock, self.pool_file, self.pool_lock):
            self.assertFalse(path.exists())

        actor = {"role": "work_admin", "username": "admin_tes"}
        work_coin_pool.admin_adjust_work_coin_pool(
            actor, 250, "Modal manual awal", "ui-pool-add", data_folder=self.root,
        )
        pool_before = self.pool_file.read_bytes()
        self.pool_lock.unlink(missing_ok=True)
        assert_pool_capital("+250", "250")
        self.assertEqual(self.pool_file.read_bytes(), pool_before)
        for path in (self.cb_file, self.cb_lock, self.pool_lock):
            self.assertFalse(path.exists())

        loan = self.post_cb(web.CENTRAL_BANK_LOAN_PATH, {
            "csrf": self.csrf("cb-loan"),
            "target": "work",
            "amount": "1000",
            "reason": "Modal dari Bank Sentral",
            "idempotency_key": "ui-pool-loan",
        })
        self.assertEqual(loan.status_code, 200)
        assert_pool_capital("+250", "1.250")
        work_coin_pool.admin_adjust_work_coin_pool(
            actor, -400, "Tarik sebagian modal", "ui-pool-remove", data_folder=self.root,
        )
        assert_pool_capital("-150", "850")

    def test_fail_closed_authorization_host_origin_and_csrf(self):
        endpoints = [
            (web.CENTRAL_BANK_FX_PATH, "cb-fx-rate", {"new_rate_rp": "1100", "reason": "Uji otorisasi"}),
            (web.CENTRAL_BANK_RATES_PATH, "cb-interest-rates", {"bank_bps": "150", "work_bps": "200", "reason": "Uji"}),
            (web.CENTRAL_BANK_LOAN_PATH, "cb-loan", {"target": "bank", "amount": "10000", "reason": "Uji loan", "idempotency_key": "k-loan-1"}),
            (web.CENTRAL_BANK_REPAY_PATH, "cb-repay", {"target": "bank", "amount": "1000", "reason": "Uji repay", "idempotency_key": "k-repay-1"}),
            (web.CENTRAL_BANK_INTEREST_RUN_PATH, "cb-run-interest", {"target_period_ym": "2026-12", "target": "all"}),
            (web.CENTRAL_BANK_RECONCILE_PATH, "cb-reconcile", {}),
        ]

        # 1. Belum login / token rusak -> 403 & clear cookie
        for bad_token in (None, "invalid-token"):
            self.set_session(bad_token)
            for path, purpose, extra in endpoints:
                res = self.post_cb(path, {"csrf": self.csrf(purpose, token=bad_token or ""), **extra})
                self.assertEqual(res.status_code, 403, f"{path} should deny {bad_token!r}")
                self.assertIn("Max-Age=0", res.headers["set-cookie"])

        # 2. Observer & Operator tidak melihat panel dan ditolak 403 di seluruh endpoint
        for bundle in (control.OBSERVER, control.OPERATOR):
            tok = self.issue(bundle)
            self.set_session(tok)
            page = self.browser.get(web.CONTROL_PATH)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn('id="central-bank-panel"', page.text)
            for path, purpose, extra in endpoints:
                res = self.post_cb(path, {"csrf": self.csrf(purpose, token=tok), **extra})
                self.assertEqual(res.status_code, 403, f"{bundle} must be denied on {path}")

        # 3. Sovereign dengan Host salah, Origin salah/hilang, CSRF salah, field ekstra -> ditolak
        self.set_session(self.token)
        valid_fx = {"csrf": self.csrf("cb-fx-rate"), "new_rate_rp": "1100", "reason": "Validasi header"}
        self.assertEqual(self.post_cb(web.CENTRAL_BANK_FX_PATH, valid_fx, Host="evil.localhost:7860").status_code, 403)
        self.assertEqual(self.post_cb(web.CENTRAL_BANK_FX_PATH, valid_fx, Origin="http://evil.localhost:7860").status_code, 403)
        self.assertEqual(self.browser.post(web.CENTRAL_BANK_FX_PATH, data=valid_fx).status_code, 403)
        self.assertEqual(self.post_cb(web.CENTRAL_BANK_FX_PATH, {**valid_fx, "csrf": self.csrf("cb-loan")}).status_code, 403)
        self.assertEqual(self.post_cb(web.CENTRAL_BANK_FX_PATH, {**valid_fx, "csrf": "0" * 64}).status_code, 403)
        self.assertEqual(self.post_cb(web.CENTRAL_BANK_FX_PATH, {**valid_fx, "extra": "1"}).status_code, 403)
        self.assertFalse(self.cb_file.exists())

    def test_end_to_end_central_bank_flows_via_control_routes(self):
        _seed_bank_ledger(self.ledger_file, balance_rp=0)
        ym_now = datetime.now(WIB_TZ).strftime("%Y-%m")

        # 1. Update kurs valid & tolak langkah > ±25%
        ok_fx = self.post_cb(web.CENTRAL_BANK_FX_PATH, {
            "csrf": self.csrf("cb-fx-rate"),
            "new_rate_rp": "1200",
            "reason": "Penyesuaian kurs awal",
        })
        self.assertEqual(ok_fx.status_code, 200)
        self.assertEqual(ok_fx.json()["result"]["new_rate_rp"], 1200)

        bad_fx = self.post_cb(web.CENTRAL_BANK_FX_PATH, {
            "csrf": self.csrf("cb-fx-rate"),
            "new_rate_rp": "2000",
            "reason": "Lonjakan terlalu besar",
        })
        self.assertEqual(bad_fx.status_code, 400)
        self.assertIn("25%", bad_fx.json()["detail"])

        # 2. Update suku bunga bulanan & validasi rentang > 2000
        ok_rates = self.post_cb(web.CENTRAL_BANK_RATES_PATH, {
            "csrf": self.csrf("cb-interest-rates"),
            "bank_bps": "200",
            "work_bps": "300",
            "reason": "Penyesuaian bunga bulanan",
        })
        self.assertEqual(ok_rates.status_code, 200)
        self.assertEqual(ok_rates.json()["result"]["bank_monthly_interest_bps"], 200)
        self.assertEqual(ok_rates.json()["result"]["work_monthly_interest_bps"], 300)

        bad_rates = self.post_cb(web.CENTRAL_BANK_RATES_PATH, {
            "csrf": self.csrf("cb-interest-rates"),
            "bank_bps": "2500",
            "work_bps": "",
            "reason": "Melebihi batas",
        })
        self.assertEqual(bad_rates.status_code, 400)

        # 3. Suntik pinjaman /bank (Rp) dan /work (Coin)
        loan_bank = self.post_cb(web.CENTRAL_BANK_LOAN_PATH, {
            "csrf": self.csrf("cb-loan"),
            "target": "bank",
            "amount": "100000",
            "reason": "Likuiditas awal bank",
            "idempotency_key": "ui-loan-bank-001",
        })
        self.assertEqual(loan_bank.status_code, 200)
        self.assertEqual(loan_bank.json()["result"]["status"], "COMMITTED")

        loan_work = self.post_cb(web.CENTRAL_BANK_LOAN_PATH, {
            "csrf": self.csrf("cb-loan"),
            "target": "work",
            "amount": "1000",
            "reason": "Likuiditas awal pool work",
            "idempotency_key": "ui-loan-work-001",
        })
        self.assertEqual(loan_work.status_code, 200)
        self.assertEqual(loan_work.json()["result"]["fx_rate_used"], 1200)

        # 4. Jalankan bunga bulanan WIB (PAID lalu ALREADY_RUN)
        due_page = self.browser.get(web.CONTROL_PATH)
        self.assertIn('class="cb-interest-reminder" data-tone="warn"', due_page.text)
        self.assertEqual(due_page.text.count('cb-badge-warn">Perlu Dijalankan</span>'), 4)
        self.assertIn(f'type="button" data-cb-interest-period="{ym_now}"', due_page.text)
        run1 = self.post_cb(web.CENTRAL_BANK_INTEREST_RUN_PATH, {
            "csrf": self.csrf("cb-run-interest"),
            "target_period_ym": ym_now,
            "target": "all",
        })
        self.assertEqual(run1.status_code, 200)
        results1 = run1.json()["result"]["results"]
        self.assertEqual(results1["bank"]["status"], "PAID")
        self.assertEqual(results1["work"]["status"], "PAID")
        self.assertEqual(results1["work"]["fx_rate_used"], 1200)
        self.assertEqual(results1["work"]["equivalent_rp"], 30 * 1200)

        run2 = self.post_cb(web.CENTRAL_BANK_INTEREST_RUN_PATH, {
            "csrf": self.csrf("cb-run-interest"),
            "target_period_ym": ym_now,
            "target": "all",
        })
        self.assertEqual(run2.status_code, 200)
        results2 = run2.json()["result"]["results"]
        self.assertEqual(results2["bank"]["status"], "ALREADY_RUN")
        self.assertEqual(results2["work"]["status"], "ALREADY_RUN")
        paid_page = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertIn('class="cb-interest-reminder" data-tone="muted"', paid_page.text)
        self.assertEqual(paid_page.text.count('cb-badge-ok">Sudah Dijalankan (PAID)</span>'), 4)
        self.assertNotIn('data-cb-interest-period="', paid_page.text)

        # 5. Pelunasan campuran (bunga tunggakan -> pokok) & pisah nilai historis vs berjalan
        with cb.central_bank_lock(data_folder=str(self.root)):
            raw_state = json.loads(self.cb_file.read_text(encoding="utf-8"))
            raw_state["rupiah_book"]["accrued_interest_due_rp"] = 500
            raw_state["coin_book"]["accrued_interest_due_coin"] = 10
            self.cb_file.write_text(json.dumps(raw_state), encoding="utf-8")

        # Saat ada tunggakan bunga, UI menonaktifkan tombol pinjaman dan menampilkan peringatan
        warn_page = self.browser.get(web.CONTROL_PATH)
        self.assertIn("Masih terdapat tunggakan bunga Rupiah", warn_page.text)
        self.assertIn("Masih terdapat tunggakan bunga Coin", warn_page.text)
        self.assertRegex(warn_page.text, r'Suntik Pinjaman /bank</button>')
        self.assertIn('type="submit" disabled>Suntik Pinjaman /bank</button>', warn_page.text)
        self.assertIn('type="submit" disabled>Suntik Pinjaman /work</button>', warn_page.text)

        # Pelunasan campuran bank (500 bunga + 1000 pokok = 1500)
        repay_bank = self.post_cb(web.CENTRAL_BANK_REPAY_PATH, {
            "csrf": self.csrf("cb-repay"),
            "target": "bank",
            "amount": "1500",
            "reason": "Pelunasan campuran bank",
            "idempotency_key": "ui-repay-bank-001",
        })
        self.assertEqual(repay_bank.status_code, 200)
        self.assertEqual(repay_bank.json()["result"]["interest_paid_rp"], 500)
        self.assertEqual(repay_bank.json()["result"]["principal_repaid_rp"], 1000)

        # Pelunasan campuran work (10 bunga + 50 pokok = 60)
        repay_work = self.post_cb(web.CENTRAL_BANK_REPAY_PATH, {
            "csrf": self.csrf("cb-repay"),
            "target": "work",
            "amount": "60",
            "reason": "Pelunasan campuran work",
            "idempotency_key": "ui-repay-work-001",
        })
        self.assertEqual(repay_work.status_code, 200)
        self.assertEqual(repay_work.json()["result"]["interest_paid_coin"], 10)
        self.assertEqual(repay_work.json()["result"]["principal_repaid_coin"], 50)
        self.assertEqual(repay_work.json()["result"]["fx_rate_used"], 1200)

        # Ubah kurs -> pastikan historical_interest_burned_equivalent_rp tetap terkunci di 40*1200=48000
        fx_after = self.post_cb(web.CENTRAL_BANK_FX_PATH, {
            "csrf": self.csrf("cb-fx-rate"),
            "new_rate_rp": "1500",
            "reason": "Kenaikan kurs setelah pelunasan",
        })
        self.assertEqual(fx_after.status_code, 200)

        status_after = cb.get_central_bank_status(data_folder=str(self.root))
        self.assertTrue(status_after["invariant_ok"])
        self.assertEqual(status_after["historical_interest_burned_equivalent_rp"], 40 * 1200)
        self.assertEqual(status_after["equivalent_rp"]["outstanding_principal_coin_rp"], 950 * 1500)

        # 6. Rekonsiliasi pending_txs
        with cb.central_bank_lock(data_folder=str(self.root)):
            raw_state = json.loads(self.cb_file.read_text(encoding="utf-8"))
            raw_state["pending_txs"]["CB-BL-DEAD0001"] = {
                "tx_id": "CB-BL-DEAD0001",
                "idempotency_key": "orphan-key-001",
                "kind": "loan",
                "target": "bank",
                "amount": 5000,
                "interest_part": 0,
                "principal_part": 5000,
                "fx_rate_used": None,
                "status": "PENDING",
                "created_at_wib": datetime.now(WIB_TZ).isoformat(timespec="seconds"),
                "resolved_at_wib": None,
                "meta": {"actor": "control_sovereign", "reason": "Simulasi crash"},
            }
            self.cb_file.write_text(json.dumps(raw_state), encoding="utf-8")

        pending_page = self.browser.get(web.CONTROL_PATH)
        self.assertIn("Pending: 1", pending_page.text)
        self.assertIn("CB-BL-DEAD0001", pending_page.text)
        self.assertIn("<dt>Transaksi Bank Sentral tercatat</dt><dd>7</dd>", pending_page.text)
        self.assertIn("<dt>Transaksi Bank Sentral tertunda</dt><dd>1</dd>", pending_page.text)

        reconcile = self.post_cb(web.CENTRAL_BANK_RECONCILE_PATH, {
            "csrf": self.csrf("cb-reconcile"),
        })
        self.assertEqual(reconcile.status_code, 200)
        rec_data = reconcile.json()["result"]
        self.assertEqual(rec_data["reconciled_aborted"], ["CB-BL-DEAD0001"])
        self.assertEqual(rec_data["pending_remaining"], 0)

        # Verifikasi riwayat bunga menampilkan fx_rate_used & equivalent_rp
        final_page = self.browser.get(web.CONTROL_PATH)
        self.assertIn("Rp\u00a01.200", final_page.text)
        self.assertIn("Rp\u00a036.000", final_page.text)
        self.assertIn("Pending: 0", final_page.text)
        self.assertIn("<dt>Transaksi Bank Sentral tertunda</dt><dd>0</dd>", final_page.text)
        self.assertIn("Kas Seimbang", final_page.text)

    def test_freeze_disables_loan_buttons_and_shows_warning(self):
        from time import monotonic

        state = cb._default_cb_state()
        state["interest_runs"][f'work:{state["system_launch_ym"]}'] = {"status": "ZERO_PRINCIPAL"}
        self.cb_file.write_text(json.dumps(state), encoding="utf-8")

        # Aktifkan freeze /bank FULL dan freeze /work
        bank_req = self.authority.peer_call("authorize_action", {
            "token": self.token, "capability": control.BANK_FREEZE_ENABLE,
        })
        bank_res = self.authority.peer_call("execute_bank_freeze", {
            "token": self.token,
            "capability": control.BANK_FREEZE_ENABLE,
            "vault_epoch": bank_req["vault_epoch"],
            "mode": control.BANK_FREEZE_STATE_FULL,
            "confirmation": control.BANK_FREEZE_CONFIRMATIONS[
                (control.BANK_FREEZE_ENABLE, control.BANK_FREEZE_STATE_FULL)
            ],
            "idempotency_key": uuid4().hex,
            "commit_deadline": monotonic() + control.ACTION_COMMIT_SECONDS,
        })
        self.assertTrue(bank_res.get("ok"), bank_res)
        work_req = self.authority.peer_call("authorize_action", {
            "token": self.token, "capability": control.WORK_FREEZE_ENABLE,
        })
        work_res = self.authority.peer_call("execute_freeze", {
            "token": self.token,
            "capability": control.WORK_FREEZE_ENABLE,
            "vault_epoch": work_req["vault_epoch"],
            "confirmation": control.WORK_FREEZE_CONFIRMATIONS[control.WORK_FREEZE_ENABLE],
            "idempotency_key": uuid4().hex,
            "commit_deadline": monotonic() + control.ACTION_COMMIT_SECONDS,
        })
        self.assertTrue(work_res.get("ok"), work_res)

        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertIn("Freeze /bank mode FULL sedang aktif.", page.text)
        self.assertIn("Freeze /work sedang aktif.", page.text)
        self.assertIn('type="submit" disabled>Suntik Pinjaman /bank</button>', page.text)
        self.assertIn('type="submit" disabled>Suntik Pinjaman /work</button>', page.text)
        self.assertIn('class="cb-interest-reminder" data-tone="err"', page.text)
        self.assertEqual(page.text.count('cb-badge-err">Terblokir Freeze</span>'), 2)
        self.assertEqual(page.text.count('cb-badge-ok">Sudah Dijalankan (ZERO_PRINCIPAL)</span>'), 2)
        self.assertNotIn('data-cb-interest-period="', page.text)

    def test_strict_html_escaping_on_reason_and_audit_log(self):
        _seed_bank_ledger(self.ledger_file, balance_rp=0)
        xss_reason = '<script>alert("xss")</script>\'&<b>bold</b>'

        fx_res = self.post_cb(web.CENTRAL_BANK_FX_PATH, {
            "csrf": self.csrf("cb-fx-rate"),
            "new_rate_rp": "1050",
            "reason": xss_reason,
        })
        self.assertEqual(fx_res.status_code, 200)

        loan_res = self.post_cb(web.CENTRAL_BANK_LOAN_PATH, {
            "csrf": self.csrf("cb-loan"),
            "target": "bank",
            "amount": "10000",
            "reason": xss_reason,
            "idempotency_key": "ui-xss-loan-1",
        })
        self.assertEqual(loan_res.status_code, 200)

        state = json.loads(self.cb_file.read_text(encoding="utf-8"))
        state["audit_log"][-1]["event"] = xss_reason
        state["interest_runs"][f'bank:{state["system_launch_ym"]}'] = {"status": xss_reason}
        self.cb_file.write_text(json.dumps(state), encoding="utf-8")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        self.assertNotIn('<script>alert("xss")</script>', page.text)
        self.assertNotIn("<b>bold</b>", page.text)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;&#x27;&amp;&lt;b&gt;bold&lt;/b&gt;", page.text)
        escaped = "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;&#x27;&amp;&lt;b&gt;bold&lt;/b&gt;"
        self.assertIn(f'data-audit-event="{escaped}"', page.text)
        self.assertIn(f'<option value="{escaped}">{escaped}</option>', page.text)
        self.assertEqual(page.text.count(f'Sudah Dijalankan ({escaped})'), 2)

    def test_control_access_five_themes_remain_intact(self):
        for theme in ("modern", "old", "cyberpunk", "steampunk", "solarpunk"):
            self.assertIn(f"'{theme}'", web._VAULT_PANEL_SCRIPT)
            if theme != "modern":
                self.assertIn(f'data-theme="{theme}"', web._VAULT_PANEL_STYLE)
        self.assertIn("data-theme", web._VAULT_PANEL_STYLE)

    def test_dashboard_theme_toggle_markup_csp_init_script_and_isolation(self):
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        head_html = page.text.split("</head>", 1)[0]
        self.assertIn(f"<script>{web._DASHBOARD_THEME_INIT_SCRIPT}</script>", head_html)
        for marker in (
            'id="control-theme-toggle"',
            'role="group"',
            'aria-label="Pilih tema tampilan"',
            '<button type="button" data-theme-option="system" aria-pressed="true">Sistem</button>',
            '<button type="button" data-theme-option="light" aria-pressed="false">Terang</button>',
            '<button type="button" data-theme-option="dark" aria-pressed="false">Gelap</button>',
            "celeste_control_theme",
        ):
            self.assertIn(marker, page.text)

        # Verify existing palette tokens and strict dashboard scoping.
        for token in (
            "--page: #f2f5f9", "--card: #fff", "--ink: #16243a", "--accent: #1746a2",
            "--page: #101827", "--card: #1a2538", "--ink: #edf3fc", "--accent: #b0caff",
            ':root[data-theme="light"]:has(.dashboard)',
            ':root[data-theme="dark"]:has(.dashboard)',
            ':root:not([data-theme="light"])',
            "color-scheme: light;",
            "color-scheme: dark;",
        ):
            self.assertIn(token, web._DASHBOARD_STYLE)
        self.assertNotIn("control_access_theme", web._DASHBOARD_STYLE)
        self.assertNotIn("control_access_theme", web._DASHBOARD_SCRIPT)
        self.assertNotIn("control_access_theme", web._DASHBOARD_THEME_INIT_SCRIPT)
        self.assertNotIn("celeste_control_theme", web._PAGE_STYLE)

        # Non-dashboard restricted /control/ page must stay isolated.
        self.set_session(None)
        try:
            restricted = self.browser.get(web.CONTROL_PATH)
        finally:
            self.set_session(self.token)
        self.assertEqual(restricted.status_code, 403)
        self.assertEqual(restricted.headers["content-security-policy"], web._HEADERS["Content-Security-Policy"])
        for leak in ("celeste_control_theme", "control-theme-toggle", web._DASHBOARD_THEME_INIT_SCRIPT):
            self.assertNotIn(leak, restricted.text)

        # /control-access/ 403 path must stay isolated with base _HEADERS CSP.
        vault_app = FastAPI()
        web.install_vault_control_panel(vault_app, self.authority, "127.0.0.1:7861")
        with TestClient(vault_app, base_url="https://127.0.0.1:7861",
                        follow_redirects=False, client=("127.0.0.1", 12345)) as vault_client:
            denied_panel = vault_client.get(web.PANEL_PATH)
        self.assertEqual(denied_panel.status_code, 403)
        self.assertEqual(denied_panel.headers["content-security-policy"], web._HEADERS["Content-Security-Policy"])
        for leak in ("celeste_control_theme", "control-theme-toggle", web._DASHBOARD_THEME_INIT_SCRIPT):
            self.assertNotIn(leak, denied_panel.text)

        if which("node"):
            check = subprocess.run(
                [
                    "node", "-e",
                    """
                    const assert = require('node:assert/strict');
                    const fs = require('node:fs');
                    const vm = require('node:vm');
                    const init = fs.readFileSync(0, 'utf8');
                    function run(saved, fail = false) {
                      const attrs = new Map();
                      const doc = { documentElement: {
                        setAttribute: (k, v) => attrs.set(k, String(v)),
                        removeAttribute: (k) => attrs.delete(k),
                      }};
                      const storage = { getItem: () => { if (fail) throw new Error('blocked'); return saved; } };
                      vm.runInNewContext(init, { document: doc, localStorage: storage });
                      return attrs.has('data-theme') ? attrs.get('data-theme') : null;
                    }
                    assert.equal(run('light'), 'light');
                    assert.equal(run('dark'), 'dark');
                    assert.equal(run('system'), null);
                    assert.equal(run('invalid'), null);
                    assert.equal(run(null), null);
                    assert.equal(run('dark', true), null);
                    """,
                ],
                input=web._DASHBOARD_THEME_INIT_SCRIPT,
                encoding="utf-8",
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(check.returncode, 0, check.stderr)


if __name__ == "__main__":
    unittest.main()
