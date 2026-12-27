"""Tests for lightweight daily work economy trend snapshots and SVG dashboard UI."""

from base64 import b64encode
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_bytes, token_hex
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import control_plane as control
import control_plane_ipc as ipc
import control_plane_status as status
import control_plane_web as web
import dev_vault
import work_economy_history as history


def _issue_sovereign(case, authority, call, vault_token):
    request_id = call("request", {"bundle": control.SOVEREIGN})["request_id"]
    public_id = call("poll", {"request_id": request_id})["public_id"]
    case.assertTrue(authority.operator_action(vault_token, "approve", public_id))
    grant = call("poll", {"request_id": request_id})["grant_id"]
    return request_id, call("redeem", {"grant_id": grant})["token"]


def _make_snapshot(
    *,
    policy_version=1,
    idr_per_coin=1000,
    treasury_rp=90_000,
    coin_supply=100,
):
    liability = coin_supply * idr_per_coin
    coverage = round(100 * treasury_rp / liability, 2) if liability else None
    if not liability or treasury_rp >= liability:
        risk = "Rendah"
    elif 100 * treasury_rp >= 75 * liability:
        risk = "Moderat"
    elif 100 * treasury_rp >= 50 * liability:
        risk = "Tinggi"
    else:
        risk = "Kritis"
    return {
        "policy": {
            "idr_per_coin": idr_per_coin,
            "cashout_fee_pct": 10,
            "min_cashout_coin": 100,
            "daily_cap_coin": 50,
            "daily_cashout_cap_coin": 0,
            "topup_spread_pct": 0,
        },
        "policy_version": policy_version,
        "updated_at": "2026-12-27T01:00:00+00:00",
        "total_coin_supply": coin_supply,
        "estimated_liability_rp": liability,
        "treasury_balance_rp": treasury_rp,
        "coverage_ratio_pct": coverage,
        "risk_level": risk,
    }


class WorkEconomyHistoryStorageTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-econ-history-")))
        self.stack.enter_context(patch.object(config, "DATA_FOLDER", str(self.root)))
        self.history_file = self.root / history.HISTORY_FILENAME
        self.lock_file = self.root / history.HISTORY_LOCK_FILENAME

    def test_upsert_same_date_is_idempotent_and_uses_separate_lock(self):
        first_ts = datetime(2026, 12, 27, 2, 0, 0, tzinfo=timezone.utc)
        second_ts = datetime(2026, 12, 27, 9, 30, 0, tzinfo=timezone.utc)
        portal_files = {
            "work_economy_overrides.json": b'{"sentinel":"override"}',
            "work_profiles.json": b'{"sentinel":"profiles"}',
            "bank_ledger.json": b'{"sentinel":"ledger"}',
        }
        for name, content in portal_files.items():
            (self.root / name).write_bytes(content)

        first = history.upsert_work_economy_snapshot(
            _make_snapshot(treasury_rp=80_000, coin_supply=100, policy_version=1),
            local_date="2026-12-27",
            now_utc=first_ts,
        )
        second = history.upsert_work_economy_snapshot(
            _make_snapshot(treasury_rp=105_000, coin_supply=100, policy_version=2, idr_per_coin=1200),
            local_date="2026-12-27",
            now_utc=second_ts,
        )

        self.assertTrue(self.history_file.exists())
        self.assertTrue(self.lock_file.exists())
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        for name, content in portal_files.items():
            self.assertEqual((self.root / name).read_bytes(), content)

        raw = json.loads(self.history_file.read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertEqual(len(raw["records"]), 1)
        saved = raw["records"][0]
        self.assertEqual(saved, second)
        self.assertNotEqual(saved["updated_at"], first["updated_at"])
        self.assertEqual(saved["updated_at"], "2026-12-27T09:30:00+00:00")
        self.assertEqual(saved["formula_version"], history.FORMULA_VERSION)
        self.assertEqual(saved["policy_version"], 2)
        self.assertEqual(saved["idr_per_coin"], 1200)
        self.assertEqual(saved["liability_rp"], 120_000)
        self.assertEqual(saved["coverage_ratio_pct"], 87.5)
        self.assertEqual(saved["risk_level"], "Moderat")
        self.assertEqual(
            set(saved.keys()),
            {
                "date", "updated_at", "formula_version", "policy_version",
                "idr_per_coin", "treasury_rp", "coin_supply", "liability_rp",
                "coverage_ratio_pct", "risk_level",
            },
        )

    def test_retention_trims_to_365_latest_days_in_ascending_order(self):
        start = date(2025, 1, 1)
        total = 370
        for offset in range(total):
            day = (start + timedelta(days=offset)).isoformat()
            history.upsert_work_economy_snapshot(
                _make_snapshot(policy_version=offset % 3, treasury_rp=90_000 + offset),
                local_date=day,
                now_utc=datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc),
            )
        rows = history.collect_work_economy_history()
        self.assertIsInstance(rows, list)
        self.assertEqual(len(rows), history.MAX_HISTORY_DAYS)
        self.assertEqual(rows[0]["date"], (start + timedelta(days=total - 365)).isoformat())
        self.assertEqual(rows[-1]["date"], (start + timedelta(days=total - 1)).isoformat())
        self.assertEqual([r["date"] for r in rows], sorted(r["date"] for r in rows))

    def test_zero_liability_stores_none_coverage_never_zero(self):
        saved = history.upsert_work_economy_snapshot(
            _make_snapshot(coin_supply=0, treasury_rp=50_000),
            local_date="2026-12-27",
            now_utc=datetime(2026, 12, 27, 3, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(saved["liability_rp"], 0)
        self.assertIsNone(saved["coverage_ratio_pct"])
        self.assertEqual(saved["risk_level"], "Rendah")
        rows = history.collect_work_economy_history()
        self.assertIsNone(rows[0]["coverage_ratio_pct"])

    def test_read_is_safe_when_missing_corrupt_or_contains_unexpected_fields(self):
        # Missing file returns [] without creating file or lock.
        self.assertEqual(history.collect_work_economy_history(), [])
        self.assertFalse(self.history_file.exists())
        self.assertFalse(self.lock_file.exists())

        # Corrupt JSON returns None.
        self.history_file.write_text("{broken json", encoding="utf-8")
        self.assertIsNone(history.collect_work_economy_history())

        # Wrong schema version returns None.
        self.history_file.write_text(json.dumps({"version": 99, "records": []}), encoding="utf-8")
        self.assertIsNone(history.collect_work_economy_history())

        # liability_rp == 0 with coverage_ratio_pct == 0 is rejected as invalid.
        bad_zero = _make_snapshot(coin_supply=0, treasury_rp=1000)
        self.history_file.write_text(json.dumps({
            "version": 1,
            "records": [{
                "date": "2026-12-27",
                "updated_at": "2026-12-27T01:00:00+00:00",
                "formula_version": 1,
                "policy_version": 0,
                "idr_per_coin": bad_zero["policy"]["idr_per_coin"],
                "treasury_rp": 1000,
                "coin_supply": 0,
                "liability_rp": 0,
                "coverage_ratio_pct": 0,
                "risk_level": "Rendah",
            }],
        }), encoding="utf-8")
        self.assertIsNone(history.collect_work_economy_history())

        # Extra unexpected keys (e.g., username/token) are stripped by allowlist.
        self.history_file.write_text(json.dumps({
            "version": 1,
            "records": [{
                "date": "2026-12-27",
                "updated_at": "2026-12-27T01:00:00+00:00",
                "formula_version": 1,
                "policy_version": 1,
                "idr_per_coin": 1000,
                "treasury_rp": 90_000,
                "coin_supply": 100,
                "liability_rp": 100_000,
                "coverage_ratio_pct": 90.0,
                "risk_level": "Moderat",
                "username": "private-user",
                "token": "WRKS-secret",
            }],
        }), encoding="utf-8")
        rows = history.collect_work_economy_history()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("username", rows[0])
        self.assertNotIn("token", rows[0])

        # Upsert fails closed on corrupt existing file without clobbering it.
        corrupt_bytes = b"not-json"
        self.history_file.write_bytes(corrupt_bytes)
        with self.assertRaises(ValueError):
            history.upsert_work_economy_snapshot(_make_snapshot(), local_date="2026-12-27")
        self.assertEqual(self.history_file.read_bytes(), corrupt_bytes)

    def test_status_collect_history_reads_without_touching_mtime(self):
        history.upsert_work_economy_snapshot(_make_snapshot(), local_date="2026-12-26")
        stat_before = self.history_file.stat()
        rows = status.collect_work_economy_history()
        stat_after = self.history_file.stat()
        self.assertEqual(len(rows), 1)
        self.assertEqual(stat_after.st_mtime_ns, stat_before.st_mtime_ns)
        self.assertEqual(stat_after.st_size, stat_before.st_size)


class WorkEconomyHistoryWebTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-econ-history-web-")))
        self.profiles = self.root / "work_profiles.json"
        self.profiles.write_text(json.dumps({"profiles": {"worker-a": {"celeste_coin": 100}}}))
        self.ledger = self.root / "bank_ledger.json"
        self.ledger.write_text(json.dumps({"treasury": {"balance_rp": 90_000}}))
        self.history_file = self.root / history.HISTORY_FILENAME
        self.lock_file = self.root / history.HISTORY_LOCK_FILENAME

        self.stack.enter_context(patch.object(config, "DATA_FOLDER", str(self.root)))
        self.stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), WORK_PROFILES_PATH=str(self.profiles),
            VAULT_PATH=str(self.root / "dev_vault.enc.json"), _vault_sessions={},
            VAULT_AUDIT_LOG_PATH=str(self.root / "dev_vault_audit.jsonl"),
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
        request = self.bridge.call("request", {"bundle": bundle})
        request_id = request["request_id"]
        self.assertTrue(self.authority.approve(self.vault_token, request_id, request["pairing_code"]))
        grant = self.bridge.call("poll", {"request_id": request_id})["grant_id"]
        return self.bridge.call("redeem", {"grant_id": grant})["token"]

    def snapshot_form(self, *, token=None, purpose="work-economy-snapshot"):
        return {"csrf": web._nonce(self.gateway.key, token or self.token, purpose)}

    def post_snapshot(self, form, **headers):
        return self.browser.post(web.WORK_ECONOMY_SNAPSHOT_PATH, data=form, headers={"Origin": self.origin, **headers})

    def assert_csp_and_headers(self, response, *, is_document=False):
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        csp = response.headers["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        if is_document:
            script = re.search(r"<script>(.*?)</script>", response.text, re.S)[1]
            script_hash = b64encode(sha256(script.encode()).digest()).decode("ascii")
            self.assertIn(f"'sha256-{script_hash}'", csp)

    def assert_denied(self, response, expected=403, *, clear=False, middleware=False):
        self.assertEqual(response.status_code, expected)
        if middleware:
            self.assertEqual(response.text, "Akses ditolak.")
        else:
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assert_csp_and_headers(response)
        if clear:
            for attr in (web.SESSION_COOKIE, "Max-Age=0", "Secure", "HttpOnly", "SameSite=strict"):
                self.assertIn(attr, response.headers["set-cookie"])
        else:
            self.assertNotIn("set-cookie", response.headers)

    def test_get_status_summary_is_strictly_read_only(self):
        # Missing history file stays missing after GET dashboard & status-summary.
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        self.assertIn('id="work-economy-trend"', page.text)
        self.assertIn("Belum ada snapshot harian tersimpan.", page.text)
        self.assertFalse(self.history_file.exists())
        self.assertFalse(self.lock_file.exists())

        self.assertEqual(self.browser.get(web.STATUS_SUMMARY_PATH).status_code, 200)
        self.assertEqual(self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"}).status_code, 200)
        self.assertFalse(self.history_file.exists())
        self.assertFalse(self.lock_file.exists())

        # Existing history file keeps exact bytes and mtime after GET.
        history.upsert_work_economy_snapshot(_make_snapshot(), local_date="2026-12-26")
        before_bytes = self.history_file.read_bytes()
        before_mtime = self.history_file.stat().st_mtime_ns
        self.assertEqual(self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"}).status_code, 200)
        self.assertEqual(self.history_file.read_bytes(), before_bytes)
        self.assertEqual(self.history_file.stat().st_mtime_ns, before_mtime)

    def test_post_snapshot_authorization_csrf_and_sovereign_success(self):
        # Invalid/missing cookies rejected with 403 and cleared.
        for bad_token in (None, "", "invalid", token_hex(21) + "a"):
            with self.subTest(bad_token=bad_token):
                self.set_session(bad_token)
                self.assert_denied(self.post_snapshot(self.snapshot_form(token=bad_token)), clear=True)

        # Observer and Operator rejected with 403 (cookie preserved) and UI hidden.
        for bundle in (control.OBSERVER, control.OPERATOR):
            with self.subTest(bundle=bundle):
                token = self.issue(bundle)
                self.set_session(token)
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn('id="work-economy-trend"', page.text)
                self.assert_denied(self.post_snapshot(self.snapshot_form(token=token)))

        # Host, Origin, and CSRF checks for Sovereign.
        self.set_session(self.token)
        form = self.snapshot_form()
        self.assert_denied(self.post_snapshot(form, Host="wrong.localhost:7860"), middleware=True)
        self.assert_denied(self.post_snapshot(form, Origin="http://wrong.localhost:7860"), middleware=True)
        self.assert_denied(self.browser.post(web.WORK_ECONOMY_SNAPSHOT_PATH, data=form), middleware=True)
        for bad_form in (
            self.snapshot_form(purpose="work-economy"),
            self.snapshot_form(token="a" * 43),
            {"csrf": "0" * 64},
        ):
            self.assert_denied(self.post_snapshot(bad_form))
        self.assert_denied(self.post_snapshot({**form, "extra": "1"}), 400)
        self.assertFalse(self.history_file.exists())

        # Valid Sovereign POST saves snapshot and returns generic safe response.
        saved = self.post_snapshot(form)
        self.assertEqual(saved.status_code, 200)
        self.assert_csp_and_headers(saved)
        payload = saved.json()
        self.assertEqual(payload["outcome"], "succeeded")
        self.assertEqual(payload["record"]["coverage_ratio_pct"], 90.0)
        self.assertTrue(self.history_file.exists())

        # Second POST on the same day upserts rather than duplicating.
        self.ledger.write_text(json.dumps({"treasury": {"balance_rp": 110_000}}))
        updated = self.post_snapshot(form)
        self.assertEqual(updated.status_code, 200)
        rows = history.collect_work_economy_history()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["coverage_ratio_pct"], 110.0)

        # If collect_work_economy_status() returns None, return generic 503 without writing.
        with patch.object(web, "collect_work_economy_status", return_value=None):
            err = self.post_snapshot(form)
        self.assert_denied(err, 503)
        self.assertEqual(history.collect_work_economy_history(), rows)

    def test_svg_breaks_line_on_null_coverage_and_marks_version_change(self):
        # Day 1: 90% (K0/R1)
        history.upsert_work_economy_snapshot(
            _make_snapshot(policy_version=0, treasury_rp=90_000, coin_supply=100),
            local_date="2026-12-23",
        )
        # Day 2: 80% (K0/R1)
        history.upsert_work_economy_snapshot(
            _make_snapshot(policy_version=0, treasury_rp=80_000, coin_supply=100),
            local_date="2026-12-24",
        )
        # Day 3: liability == 0 -> None (K1/R1, version changed!)
        history.upsert_work_economy_snapshot(
            _make_snapshot(policy_version=1, treasury_rp=50_000, coin_supply=0),
            local_date="2026-12-25",
        )
        # Day 4: 110% (K1/R1)
        history.upsert_work_economy_snapshot(
            _make_snapshot(policy_version=1, treasury_rp=110_000, coin_supply=100),
            local_date="2026-12-26",
        )
        # Day 5: 120% (K1/R2 - manual formula_version bump to verify marker)
        raw = json.loads(self.history_file.read_text(encoding="utf-8"))
        raw["records"].append({
            "date": "2026-12-27",
            "updated_at": "2026-12-27T01:00:00+00:00",
            "formula_version": 2,
            "policy_version": 1,
            "idr_per_coin": 1000,
            "treasury_rp": 120_000,
            "coin_supply": 100,
            "liability_rp": 100_000,
            "coverage_ratio_pct": 120.0,
            "risk_level": "Rendah",
        })
        self.history_file.write_text(json.dumps(raw), encoding="utf-8")

        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        trend = re.search(r'<section[^>]+id="work-economy-trend".*?</section>', page.text, re.S)[0]

        # Line breaks across Day 3 (null coverage): two separate <polyline> segments.
        polylines = re.findall(r"<polyline[^>]+>", trend)
        self.assertEqual(len(polylines), 2)
        # Only 4 non-null data circles (Day 3 is NOT plotted as a 0% circle!).
        circles = re.findall(r'data-coverage-point="true"', trend)
        self.assertEqual(len(circles), 4)
        # Null coverage rendered with dedicated marker & N/A text.
        self.assertIn('data-null-coverage="true"', trend)
        self.assertIn("N/A (Liab. 0)", trend)
        # Value labels shown for all 4 non-null points (<= 7 records), not for None.
        self.assertEqual(len(re.findall(r'data-point-label="true"', trend)), 4)
        # Risk zone labels & bands present on the right margin.
        for zone in ("Aman / Rendah", "Moderat", "Tinggi", "Kritis"):
            self.assertIn(zone, trend)
        # Legend explains K and R abbreviations.
        self.assertIn("policy_version", trend)
        self.assertIn("formula_version", trend)
        # Version changes on Day 3 (K0/R1 -> K1/R1) and Day 5 (K1/R1 -> K1/R2).
        self.assertEqual(len(re.findall(r'data-version-change="true"', trend)), 2)
        self.assertIn("K1/R1", trend)
        self.assertIn("K1/R2", trend)
        # Check table columns and nowrap styling.
        for label in ("Tanggal", "Rasio Cakupan", "Kas Bank", "Suplai Coin",
                      "Liabilitas", "Kurs", "Versi Kebijakan/Rumus"):
            self.assertIn(label, trend)
        self.assertIn(".trend-num { white-space: nowrap;", page.text)
        self.assertNotIn("worker-a", trend)

    def test_single_snapshot_renders_note_headroom_and_point_label(self):
        history.upsert_work_economy_snapshot(
            _make_snapshot(treasury_rp=223_960, coin_supply=100),
            local_date="2026-12-27",
        )
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        trend = re.search(r'<section[^>]+id="work-economy-trend".*?</section>', page.text, re.S)[0]

        self.assertIn(
            "Baru 1 snapshot — butuh minimal 2 tanggal berbeda untuk membentuk garis tren.",
            trend,
        )
        self.assertIn('data-point-label="true">223,96%</text>', trend)
        self.assertIn(">275%</text>", trend)
        self.assertNotIn("<polyline", trend)

    def test_corrupt_history_renders_safe_notice_without_breaking_dashboard(self):
        self.history_file.write_text("{corrupt", encoding="utf-8")
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assert_csp_and_headers(page, is_document=True)
        trend = re.search(r'<section[^>]+id="work-economy-trend".*?</section>', page.text, re.S)[0]
        self.assertIn("Riwayat snapshot tidak tersedia.", trend)
        self.assertIn('id="work-economy-form"', page.text)

    def test_session_loss_after_snapshot_clears_cookie(self):
        original_upsert = web.upsert_work_economy_snapshot

        def revoke_during_write(*args, **kwargs):
            record = original_upsert(*args, **kwargs)
            self.assertTrue(self.authority.revoke(self.vault_token, self.session_id))
            return record

        with patch.object(web, "upsert_work_economy_snapshot", side_effect=revoke_during_write):
            res = self.post_snapshot(self.snapshot_form())
        self.assert_denied(res, clear=True)


if __name__ == "__main__":
    unittest.main()
