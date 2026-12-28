"""Audit Keamanan & Uji Skenario Ekstrem (Edge Cases) Lintas Modul — CelesteImperia.

Seluruh pengujian berjalan 100% terisolasi pada direktori sementara
(`tempfile.TemporaryDirectory`) dengan data sintetis. Tidak menyentuh
`D:\\CelesteImperia\\data\\` maupun `D:\\CelesteImperia\\users\\`.

Konvensi:
- `test_s*`: memverifikasi kontrak keamanan & invarian yang seharusnya lulus.
- `test_finding_*`: membuktikan bug/celah nyata pada kode produksi tanpa
  memodifikasi kode produksi (sengaja gagal bila celah masih ada).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import importlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gradio as gr
from fastapi.testclient import TestClient

from vault_backup import MAX_ARCHIVE_SIZE


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "SyntheticPassword123!"
MASTER = "SyntheticMasterVault123!"
ARCHIVE_PASSWORD = "SyntheticArchivePass123!"

DELETE_PREVIEW = "/vault/api/account-deletion/preview"
DELETE_EXECUTE = "/vault/api/account-deletion/execute"
BACKUP_EXPORT = "/vault/api/backup/export"
BACKUP_PREVIEW = "/vault/api/backup/restore/preview"
BACKUP_RESTORE = "/vault/api/backup/restore/execute"

FORBIDDEN_SECRET_KEYS = (
    "correct_answer",
    "wave_schedule",
    "server_target",
    "server_anomalies",
    "server_expected_number",
    "server_expected_cell_index",
    "fast_click_count",
    "click_intervals_ms",
)

EXTREME_INT_VALUES = (
    0,
    -1,
    -50_000,
    1.5,
    "1.5",
    float("nan"),
    float("inf"),
    -float("inf"),
    "NaN",
    "Infinity",
    True,
    False,
    "",
    "   ",
    "100abc\x00",
    10**25,
)


class _FakeControlPlaneClient:
    """Stub klien IPC Control Plane untuk pengujian Freeze lintas modul."""

    def __init__(
        self,
        *,
        global_allowed: bool = True,
        app_allowed: bool = True,
        work_allowed: bool = True,
        bank_web_allowed: bool = True,
        bank_gateway_allowed: bool = True,
    ) -> None:
        self.global_allowed = global_allowed
        self.app_allowed = app_allowed
        self.work_allowed = work_allowed
        self.bank_web_allowed = bank_web_allowed
        self.bank_gateway_allowed = bank_gateway_allowed

    def portal_requests_allowed(self, *, scope: str = "global") -> bool:
        if not self.global_allowed:
            return False
        if scope == "/app":
            return self.app_allowed
        if scope == "/work":
            return self.work_allowed
        return True

    def bank_requests_allowed(self, *, surface: str = "web") -> bool:
        if not self.global_allowed:
            return False
        if surface == "gateway":
            return self.bank_gateway_allowed
        return self.bank_web_allowed


class SystemEdgeCaseAuditBase(unittest.TestCase):
    """Fixture terisolasi penuh untuk seluruh modul /app, /bank, /work, /work/office, /vault."""

    def setUp(self) -> None:
        temp = TemporaryDirectory(prefix="celeste-sys-audit-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.data = self.root / "data"
        self.users = self.root / "users"
        self.exports = self.root / "exports"
        self.data.mkdir(parents=True, exist_ok=True)
        self.users.mkdir(parents=True, exist_ok=True)
        self.exports.mkdir(parents=True, exist_ok=True)

        fake_config = SimpleNamespace(
            DATA_FOLDER=str(self.data),
            USERS_FOLDER=str(self.users),
            USERS_PATH=str(self.data / "users.json"),
            SETTINGS_PATH=str(self.data / "app_settings.json"),
            ENABLE_LAN=False,
            SERVER_PORT=7860,
            RENDER_IDLE_UNLOAD_SECONDS=0,
            ASPECT_RATIOS=[],
            MODELS={},
            DEFAULT_SETTINGS={
                "subscription_plans": {
                    "pro": {"price_7d": 190_000, "price_30d": 49_000},
                    "ultra": {"price_7d": 270_000, "price_30d": 99_000},
                },
                "subscription_30d_bonus_pct": 20,
                "checkout_require_otp": False,
                "merchant_bank_account": "",
                "allow_registration": True,
                "default_user_tier": "free",
                "size_tiers": [[1, 1]],
                "above_max_cost": 1,
                "img2img_cost_multiplier": 1,
                "model_multipliers": {},
                "tiers": {
                    "free": {"daily_quota": 10},
                    "pro": {"daily_quota": 100},
                    "ultra": {"daily_quota": 200},
                    "admin": {"daily_quota": 100},
                },
            },
        )
        dummy_demo = SimpleNamespace(queue=lambda: None)
        stubs = {
            "config": fake_config,
            "ui": SimpleNamespace(demo=dummy_demo),
            "work_portal": SimpleNamespace(WORK_JS="", work_demo=dummy_demo),
            "vault": SimpleNamespace(VAULT_CSS="", VAULT_JS="", vault_demo=dummy_demo),
            "bank_portal": SimpleNamespace(bank_demo=dummy_demo),
        }
        modules = self._enter_patch(patch.dict(sys.modules, stubs))
        self._reload_targets = (
            "settings_store",
            "auth",
            "bank_service",
            "bank_premium_features",
            "bank_priority_features",
            "credit_system",
            "work_service",
            "shop_service",
            "billing",
            "dev_vault",
            "work_office_service",
            "work_office_payroll",
            "work_office_promotion",
            "work_office_portal",
            "main",
        )
        for mod_name in self._reload_targets:
            modules.pop(mod_name, None)

        self.settings = importlib.import_module("settings_store")
        self.auth = importlib.import_module("auth")
        self.bank = importlib.import_module("bank_service")
        self.bank_prem = importlib.import_module("bank_premium_features")
        self.bank_prem.STATEMENT_EXPORT_DIR = str(self.exports)
        self.bank_prio = importlib.import_module("bank_priority_features")
        self.credit = importlib.import_module("credit_system")
        self.work = importlib.import_module("work_service")
        self.shop = importlib.import_module("shop_service")
        self.billing = importlib.import_module("billing")
        self.vault = importlib.import_module("dev_vault")
        self.wos = importlib.import_module("work_office_service")
        self.wop = importlib.import_module("work_office_payroll")
        self.wopromo = importlib.import_module("work_office_promotion")
        self.wop_ui = importlib.import_module("work_office_portal")

        with patch.object(gr, "mount_gradio_app", side_effect=lambda app, *_a, **_kw: app):
            self.main = importlib.import_module("main")
            self.app = self.main.app

        self.vault._vault_sessions.clear()
        self.shop._windows.clear()
        self.main._vault_backup_attempts = self.main._VaultBackupAttemptLimit()
        self.bank.set_control_plane_client(None)
        self.addCleanup(lambda: self.bank.set_control_plane_client(None))
        self.addCleanup(self.vault._vault_sessions.clear)
        self.addCleanup(self.shop._windows.clear)

        # Pastikan seluruh path penyimpanan berada di dalam TemporaryDirectory.
        for label, target_path in (
            ("settings", self.settings.SETTINGS_PATH),
            ("users", self.auth.USERS_PATH),
            ("app_sessions", self.auth.SESSIONS_PATH),
            ("credits", self.credit.LEDGER_PATH),
            ("billing", self.billing.APP_BILLING_PATH),
            ("bank_users", self.bank.BANK_USERS_PATH),
            ("bank_sessions", self.bank.BANK_SESSIONS_PATH),
            ("bank_ledger", self.bank.BANK_LEDGER_PATH),
            ("work_users", self.work.WORK_USERS_PATH),
            ("work_sessions", self.work.WORK_SESSIONS_PATH),
            ("work_profiles", self.work.WORK_PROFILES_PATH),
            ("work_office", self.wos.WORK_OFFICE_PATH),
            ("vault", self.vault.VAULT_PATH),
        ):
            resolved = str(Path(target_path).resolve())
            self.assertTrue(
                resolved.startswith(str(self.root)),
                f"Isolasi gagal untuk {label}: {resolved} di luar {self.root}",
            )

        self.client = TestClient(self.app, client=("127.0.0.1", 8080))
        self.addCleanup(self.client.close)

    def _enter_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def _ok(self, res):
        self.assertTrue(res[0], f"Operasi gagal: {res}")
        return res[2] if len(res) >= 3 else None

    def _read_json(self, path) -> dict:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def _assert_all_json_valid_and_no_tmp(self) -> None:
        tmp_files = [
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*")
            if p.is_file() and (".tmp" in p.name or p.name.startswith(".__del_staging_"))
        ]
        self.assertEqual(tmp_files, [], f"File sementara tersisa: {tmp_files}")
        for jf in self.root.rglob("*.json"):
            try:
                json.loads(jf.read_text(encoding="utf-8"))
            except Exception as exc:
                self.fail(f"File JSON korup {jf.relative_to(self.root)}: {exc}")

    def _snapshot(self, *, ignore=()) -> dict:
        return {
            p.relative_to(self.root).as_posix(): p.read_bytes()
            for p in self.root.rglob("*")
            if p.is_file() and p.suffix not in (".lock", ".jsonl") and p.name not in ignore
        }

    def _assert_snapshot(self, before: dict, *, ignore=()) -> None:
        after = self._snapshot(ignore=ignore)
        diff = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        self.assertEqual(diff, [], f"Perubahan file tak terduga: {diff}")

    def _assert_no_secret_leak(self, text: str, *, context: str = "") -> None:
        for key in FORBIDDEN_SECRET_KEYS:
            self.assertNotIn(f'"{key}"', text, f"Field rahasia '{key}' bocor ({context})")
            self.assertNotIn(f"'{key}'", text, f"Field rahasia '{key}' bocor ({context})")

    def _assert_generic_error(self, text: str, *, extra_secrets=()) -> None:
        self.assertTrue(text)
        lowered = text.lower()
        for forbidden in ("traceback", 'file "', str(self.root).lower(), str(ROOT).lower(), "pbkdf2"):
            self.assertNotIn(forbidden, lowered, f"Pesan error membocorkan '{forbidden}': {text}")
        for secret in extra_secrets:
            if secret:
                self.assertNotIn(str(secret), text, f"Kredensial/rahasia bocor di error: {text}")

    def _conservation_delta(self, ledger: dict, expected_sim_deposits_rp: int) -> int:
        user_sum = 0
        for uname, acc in ledger.get("accounts", {}).items():
            bal = acc.get("balance_rp")
            self.assertIs(type(bal), int, f"balance_rp {uname} bukan int")
            self.assertGreaterEqual(bal, 0, f"Saldo {uname} negatif: {bal}")
            user_sum += bal
        treasury_bal = ledger["treasury"]["balance_rp"]
        self.assertIs(type(treasury_bal), int)
        self.assertGreaterEqual(treasury_bal, 0, f"Treasury negatif: {treasury_bal}")
        sa = ledger.get("system_accounts") or {}
        cc_bal = sa.get("company_cash", {}).get("balance_rp", 0)
        iss_bal = sa.get("issuance_account", {}).get("balance_rp", 0)
        self.assertGreaterEqual(cc_bal, 0, f"company_cash negatif: {cc_bal}")
        self.assertLessEqual(iss_bal, 0, f"issuance_account positif: {iss_bal}")
        return (user_sum + treasury_bal + cc_bal + iss_bal) - expected_sim_deposits_rp

    def _setup_app(self):
        admin_tok = self._ok(self.auth.setup_first_admin("app_admin", PASSWORD, PASSWORD))
        alice_tok = self._ok(self.auth.register_user_and_login("alice", PASSWORD, PASSWORD))
        return admin_tok, alice_tok

    def _seed_bank_treasury_and_deposit(self, token: str, total_rp: int) -> None:
        remaining = total_rp
        while remaining > 0:
            chunk = min(remaining, self.bank.MAX_DEPOSIT_PER_TX)
            self._ok(self.bank.deposit_wallet(token, chunk, "Seed audit"))
            remaining -= chunk

    def _fund_treasury_via_transfer(self, sender_tok: str, recipient: str, amount_rp: int) -> None:
        # Transfer P2P menghasilkan fee + pajak ke treasury secara double-entry (Δ = 0).
        self._ok(self.bank.transfer_between_users(sender_tok, recipient, amount_rp, "Fund treasury"))

    def _setup_bank(self, balances: dict | None = None):
        admin_tok = self._ok(self.bank.setup_first_bank_admin("bank_admin", PASSWORD, PASSWORD))
        self._ok(self.bank.update_bank_settings(admin_tok, 10, 500, 2.5, True))
        tokens = {}
        for uname, bal in (balances or {"alice": 100_000, "bob": 0}).items():
            tok = self._ok(self.bank.register_bank_customer(uname, PASSWORD, PASSWORD, display_name=uname.title()))
            tokens[uname] = tok
            if bal > 0:
                self._seed_bank_treasury_and_deposit(tok, bal)
        return admin_tok, tokens

    def _issue_card(self, bank_token: str):
        self._ok(self.bank.create_demo_card(bank_token))
        card = self._ok(self.bank.get_revealed_card_details(bank_token))
        return card["card_number_raw"], card["expiry"], card["cvv"]

    def _setup_work_and_office(self, workers=("andi", "budi"), bank_balances: dict | None = None):
        b_map = bank_balances if bank_balances is not None else {w: 0 for w in workers}
        bank_admin_tok, bank_tokens = self._setup_bank(b_map)
        work_admin_tok = self._ok(
            self.work.setup_first_work_admin("work_admin", PASSWORD, PASSWORD, display_name="Work Admin")
        )
        worker_tokens = {}
        cards = {}
        for w in workers:
            card_num, exp, cvv = self._issue_card(bank_tokens[w])
            cards[w] = (card_num, exp, cvv)
            worker_tokens[w] = self._ok(self.work.login_worker_with_card(card_num, exp, cvv))
        return bank_admin_tok, bank_tokens, work_admin_tok, worker_tokens, cards

    def _office_headers(self, token: str, *, csrf: bool = True, origin: str | None = None, cookie: bool = False) -> dict:
        headers = {}
        if not cookie:
            headers[self.wop_ui.OFFICE_SESSION_HEADER] = token
        if csrf:
            headers[self.wop_ui.OFFICE_CSRF_HEADER] = self.wop_ui.compute_office_csrf_token(token)
        if origin is not None:
            headers["Origin"] = origin
        return headers

    def _hire_worker_probation(self, worker_id: str, worker_tok: str, admin_tok: str, *, tier_id: str = "junior_1"):
        r = self.client.post(
            "/work/office/api/apply",
            headers=self._office_headers(worker_tok),
            json={"tier_id": tier_id},
        )
        self.assertEqual(r.status_code, 200, r.text)
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        et_ans = {q["id"]: q["correct_answer"] for q in raw["employees"][worker_id]["entrance_test"]["questions"]}
        rs = self.client.post(
            "/work/office/api/test/submit",
            headers=self._office_headers(worker_tok),
            json={"answers": et_ans},
        )
        self.assertEqual(rs.status_code, 200, rs.text)
        ra = self.client.post(
            "/work/office/api/admin/applications/approve",
            headers=self._office_headers(admin_tok),
            json={"worker_id": worker_id, "tier_id": tier_id},
        )
        self.assertEqual(ra.status_code, 200, ra.text)

    def _enable_debug(self, admin_tok: str, enabled: bool = True):
        r = self.client.post(
            "/work/office/api/admin/debug/toggle",
            headers=self._office_headers(admin_tok),
            json={"enabled": enabled},
        )
        self.assertEqual(r.status_code, 200, r.text)

    def _init_vault(self):
        res = self.vault.initialize_vault(MASTER, MASTER)
        self.assertTrue(res[0], res[1])
        return res[2], res[3]


class SystemEdgeCaseAuditTests(SystemEdgeCaseAuditBase):
    # ═══════════════════════════════════════════════════════════
    # SKENARIO 1: CONCURRENCY / RACE CONDITION (DOUBLE-SUBMIT)
    # ═══════════════════════════════════════════════════════════

    def test_s1_bank_concurrent_transfers_and_idempotency_atomic(self) -> None:
        # 5 transfer bersamaan tanpa idempotency_key dengan saldo pas untuk tepat 1 transfer.
        # 10_000 + fee 500 + pajak 2.5% (250) = 10_750 Rp.
        _, toks = self._setup_bank({"alice": 10_750, "bob": 0})
        alice_tok = toks["alice"]

        orig_auth = self.bank.require_bank_session
        barrier = Barrier(5)

        def sync_auth(tok):
            user = orig_auth(tok)
            barrier.wait(timeout=10)
            return user

        def do_transfer():
            return self.bank.transfer_between_users(alice_tok, "bob", 10_000, "race-no-key")

        with patch.object(self.bank, "require_bank_session", side_effect=sync_auth):
            with ThreadPoolExecutor(max_workers=5) as pool:
                outcomes = [f.result(timeout=20) for f in [pool.submit(do_transfer) for _ in range(5)]]

        self.assertEqual(sum(1 for ok, _ in outcomes if ok), 1, outcomes)
        self.assertEqual(sum(1 for ok, _ in outcomes if not ok), 4, outcomes)
        ledger = self._read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["transfer_log"]), 1)
        self.assertEqual(ledger["accounts"]["alice"]["balance_rp"], 0)
        self.assertEqual(ledger["accounts"]["bob"]["balance_rp"], 10_000)
        self.assertEqual(ledger["treasury"]["balance_rp"], 750)
        self.assertEqual(self._conservation_delta(ledger, 10_750), 0)

        # 5 transfer bersamaan dengan idempotency_key sama -> hanya terdebit sekali.
        self._ok(self.bank.deposit_wallet(alice_tok, 100_000, "Topup race"))
        barrier2 = Barrier(5)

        def sync_auth2(tok):
            user = orig_auth(tok)
            barrier2.wait(timeout=10)
            return user

        def do_idem():
            return self.bank.transfer_between_users(
                alice_tok, "bob", 10_000, "race-idem", idempotency_key="idem-5x"
            )

        with patch.object(self.bank, "require_bank_session", side_effect=sync_auth2):
            with ThreadPoolExecutor(max_workers=5) as pool:
                idem_outcomes = [f.result(timeout=20) for f in [pool.submit(do_idem) for _ in range(5)]]

        self.assertTrue(all(ok for ok, _ in idem_outcomes), idem_outcomes)
        ledger2 = self._read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger2["transfer_log"]), 2)
        self.assertEqual(ledger2["accounts"]["alice"]["balance_rp"], 89_250)
        self.assertEqual(ledger2["accounts"]["bob"]["balance_rp"], 20_000)
        self.assertEqual(ledger2["treasury"]["balance_rp"], 1_500)
        self.assertEqual(self._conservation_delta(ledger2, 110_750), 0)
        self._assert_all_json_valid_and_no_tmp()

    def test_s1_app_concurrent_credit_charge_and_non_otp_checkout_atomic(self) -> None:
        _, app_tok = self._setup_app()
        _, bank_toks = self._setup_bank({"alice": 200_000, "bob": 0})
        card = self._issue_card(bank_toks["alice"])
        self.settings.update_subscription_settings(
            5_000, 20_000, 10_000, 40_000, 25,
            checkout_require_otp=False, merchant_bank_account="bob",
        )

        # 5 concurrent charge_credits(8) dari saldo 10 -> tepat 1 berhasil.
        orig_charge = self.credit.charge_credits
        c_barrier = Barrier(5)

        def sync_charge(*args, **kwargs):
            c_barrier.wait(timeout=10)
            return orig_charge(*args, **kwargs)

        with patch.object(self.credit, "charge_credits", side_effect=sync_charge):
            with ThreadPoolExecutor(max_workers=5) as pool:
                charge_res = [
                    f.result(timeout=20)
                    for f in [pool.submit(self.credit.charge_credits, "alice", 8, "free") for _ in range(5)]
                ]

        self.assertEqual(sum(1 for r in charge_res if r["ok"]), 1, charge_res)
        self.assertEqual(self.credit.get_balances("alice", "free")["balance"], 2)

        # 3 concurrent non-OTP checkout -> gateway hanya terpanggil 1x, 1 invoice, bonus 1x.
        arrived = Event()
        release = Event()
        real_gw = self.billing.gateway_initiate_payment

        def paused_gw(**kwargs):
            arrived.set()
            if not release.wait(timeout=15):
                raise TimeoutError("Gateway release timeout")
            return real_gw(**kwargs)

        with patch.object(self.billing, "gateway_initiate_payment", side_effect=paused_gw) as mock_gw:
            with ThreadPoolExecutor(max_workers=3) as pool:
                f1 = pool.submit(self.billing.initiate_subscription_checkout, app_tok, "pro", 30, *card)
                try:
                    self.assertTrue(arrived.wait(timeout=10))
                    f2 = pool.submit(self.billing.initiate_subscription_checkout, app_tok, "pro", 30, *card)
                    f3 = pool.submit(self.billing.initiate_subscription_checkout, app_tok, "pro", 30, *card)
                    r2, r3 = f2.result(timeout=10), f3.result(timeout=10)
                    self.assertFalse(r2[0], r2)
                    self.assertFalse(r3[0], r3)
                finally:
                    release.set()
                r1 = f1.result(timeout=15)
            self.assertEqual(mock_gw.call_count, 1)

        self.assertTrue(r1[0], r1[1])
        self.assertEqual(len(self.billing.list_user_invoices(app_tok)), 1)
        self.assertEqual(self.credit.get_balances("alice", "pro")["bonus_balance"], 25)
        ledger = self._read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["payments"]), 1)
        self.assertEqual(self._conservation_delta(ledger, 200_000), 0)
        self._assert_all_json_valid_and_no_tmp()

    def test_s1_office_concurrent_start_and_submit_daily_shift_same_worker(self) -> None:
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        andi_tok = w_toks["andi"]
        self._hire_worker_probation("andi", andi_tok, w_admin)
        self.assertEqual(
            self.client.post("/work/office/api/admin/cash/topup", headers=self._office_headers(w_admin), json={}).status_code,
            200,
        )

        # 5 concurrent start_daily_shift untuk andi pada hari WIB sama -> 1 shift_id idempoten.
        s_barrier = Barrier(5)
        orig_start = self.wos.start_daily_shift

        def sync_start(wid, **kw):
            s_barrier.wait(timeout=10)
            return orig_start(wid, **kw)

        def call_start():
            return self.client.post("/work/office/api/shift/start", headers=self._office_headers(andi_tok), json={})

        with patch.object(self.wos, "start_daily_shift", side_effect=sync_start):
            with ThreadPoolExecutor(max_workers=5) as pool:
                starts = [f.result(timeout=20) for f in [pool.submit(call_start) for _ in range(5)]]

        self.assertTrue(all(r.status_code == 200 for r in starts), [(r.status_code, r.text) for r in starts])
        shift_ids = {r.json()["shift"]["shift_id"] for r in starts}
        self.assertEqual(len(shift_ids), 1, f"Terbuat shift ganda: {shift_ids}")
        shift_id = next(iter(shift_ids))

        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        self.assertEqual(len(raw["shifts"]), 1)
        answers = {t["id"]: t["correct_answer"] for t in raw["shifts"][shift_id]["tasks"]}

        # 5 concurrent submit_daily_shift + 1 admin payroll/pay -> dibayar tepat 1 kali.
        sub_barrier = Barrier(6)

        def call_submit():
            sub_barrier.wait(timeout=10)
            return self.client.post(
                "/work/office/api/shift/submit",
                headers=self._office_headers(andi_tok),
                json={"shift_id": shift_id, "answers": answers},
            )

        def call_admin_pay():
            sub_barrier.wait(timeout=10)
            return self.client.post(
                "/work/office/api/admin/payroll/pay",
                headers=self._office_headers(w_admin),
                json={"shift_id": shift_id, "bank_username": "andi"},
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(call_submit) for _ in range(5)] + [pool.submit(call_admin_pay)]
            responses = [f.result(timeout=20) for f in futs]

        sub_ok = [r for r in responses[:5] if r.status_code == 200]
        self.assertEqual(len(sub_ok), 1, [(r.status_code, r.text) for r in responses[:5]])
        ledger = self._read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(len(ledger["payroll_idempotency"]), 1)
        self.assertIn(f"payroll:{shift_id}", ledger["payroll_idempotency"])
        office_after = self._read_json(self.wos.WORK_OFFICE_PATH)
        self.assertEqual(office_after["employees"]["andi"]["total_shifts_completed"], 1)
        self.assertEqual(office_after["shifts"][shift_id]["payroll_estimate"]["payout_status"], "PAID")
        self.assertEqual(self._conservation_delta(ledger, 0), 0)
        self._assert_all_json_valid_and_no_tmp()

    def test_s1_office_concurrent_topup_cash_and_hrd_appointment_quota(self) -> None:
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("emp1", "emp2", "emp3"))
        self._enable_debug(w_admin, True)
        for wid in ("emp1", "emp2", "emp3"):
            r = self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._office_headers(w_admin),
                json={"worker_id": wid, "preset": "senior_3_hrd"},
            )
            self.assertEqual(r.status_code, 200, r.text)
        self._enable_debug(w_admin, False)

        # 5 concurrent topup_company_cash_to_cap -> tepat 1 real top-up, 4 noop, Δ = 0.
        t_barrier = Barrier(5)

        def call_topup():
            t_barrier.wait(timeout=10)
            return self.client.post("/work/office/api/admin/cash/topup", headers=self._office_headers(w_admin), json={})

        with ThreadPoolExecutor(max_workers=5) as pool:
            topups = [f.result(timeout=20) for f in [pool.submit(call_topup) for _ in range(5)]]

        self.assertTrue(all(r.status_code == 200 for r in topups), [(r.status_code, r.text) for r in topups])
        real_topups = [r.json()["result"] for r in topups if not r.json()["result"]["idempotent_noop"]]
        noops = [r.json()["result"] for r in topups if r.json()["result"]["idempotent_noop"]]
        self.assertEqual(len(real_topups), 1, topups)
        self.assertEqual(len(noops), 4, topups)
        ledger = self._read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(self._conservation_delta(ledger, 0), 0)
        cc_after = ledger["system_accounts"]["company_cash"]["balance_rp"]
        self.assertEqual(cc_after, real_topups[0]["cap_rp"])

        # Buka slot HRD (max_hrd_quota = 1), 3 concurrent appoint -> tepat 1x 200 & 2x 409.
        lock_r = self.client.post(
            "/work/office/api/admin/hrd-slot/lock",
            headers=self._office_headers(w_admin),
            json={"locked": False},
        )
        self.assertEqual(lock_r.status_code, 200, lock_r.text)

        h_barrier = Barrier(3)

        def call_appoint(wid: str):
            h_barrier.wait(timeout=10)
            return self.client.post(
                "/work/office/api/admin/hrd/appoint",
                headers=self._office_headers(w_admin),
                json={"worker_id": wid},
            )

        with ThreadPoolExecutor(max_workers=3) as pool:
            app_res = [f.result(timeout=20) for f in [pool.submit(call_appoint, w) for w in ("emp1", "emp2", "emp3")]]

        codes = sorted(r.status_code for r in app_res)
        self.assertEqual(codes, [200, 409, 409], [(r.status_code, r.text) for r in app_res])
        self.assertEqual(self.wos.get_quota_status()["hrd"]["used"], 1)
        self.assertEqual(self.wos.get_quota_status()["hrd"]["max"], 1)
        self._assert_all_json_valid_and_no_tmp()

    def test_finding_high_concurrent_multi_worker_shift_start_overcommits_company_cash(self) -> None:
        """[FINDING #1 - HIGH] start_daily_shift tidak mereservasi liabilitas shift IN_PROGRESS/PENDING_PHASE2."""
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi", "budi"))
        self._hire_worker_probation("andi", w_toks["andi"], w_admin, tier_id="junior_1")
        self._hire_worker_probation("budi", w_toks["budi"], w_admin, tier_id="junior_1")

        # Isi kas perusahaan tepat sebesar maks 1 shift junior_1 (35.000 + 20% = 42.000 Rp).
        one_shift_max = self.wos.compute_max_possible_shift_gross_rp(35_000, 20)
        self.assertEqual(one_shift_max, 42_000)

        def fund_company_cash(amount_rp: int) -> None:
            with self.bank._bank_lock:
                ledger = self.bank._load_ledger_unlocked(strict=True)
                self.bank._append_system_account_mutation(
                    ledger, self.bank.SYSTEM_ACCOUNT_COMPANY_CASH, "PAYROLL_COMPANY_TOPUP", "Fund shift", amount_rp
                )
                self.bank._append_system_account_mutation(
                    ledger, self.bank.SYSTEM_ACCOUNT_ISSUANCE, "PAYROLL_COMPANY_TOPUP", "Kontra shift", -amount_rp
                )
                self.bank._save_ledger_unlocked(ledger)

        fund_company_cash(one_shift_max)

        barrier = Barrier(2)

        def start_for(tok: str):
            barrier.wait(timeout=10)
            return self.client.post("/work/office/api/shift/start", headers=self._office_headers(tok), json={})

        with ThreadPoolExecutor(max_workers=2) as pool:
            res = [f.result(timeout=20) for f in [pool.submit(start_for, w_toks["andi"]), pool.submit(start_for, w_toks["budi"])]]

        self.assertCountEqual([r.status_code for r in res], [200, 409])
        winner, loser = ("andi", "budi") if res[0].status_code == 200 else ("budi", "andi")
        started = next(r.json()["shift"] for r in res if r.status_code == 200)
        started_at = datetime.fromisoformat(started["started_at_wib"])
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        tasks = raw["shifts"][started["shift_id"]]["tasks"]
        wrong_answers = {
            task["id"]: next(key for key in self.wos.VALID_OPTION_KEYS if key != task["correct_answer"])
            for task in tasks
        }
        completed = self.wos.submit_daily_shift(winner, started["shift_id"], wrong_answers, now=started_at)
        self.assertEqual(completed["payroll_estimate"]["payout_status"], self.wos.PAYOUT_STATUS_PENDING_PHASE2)
        with self.assertRaises(self.wos.WorkOfficeInsufficientCashError):
            self.wos.start_daily_shift(loser, now=started_at)

        # Setelah selesai, reservasi turun ke bruto aktual tanpa bonus.
        fund_company_cash(35_000)
        active = self.wos.start_daily_shift(loser, now=started_at)
        tomorrow = started_at + timedelta(days=1)
        with self.assertRaises(self.wos.WorkOfficeStateError):
            self.wos.submit_daily_shift(loser, active["shift_id"], {}, now=tomorrow)
        self.wos.start_daily_shift(winner, now=tomorrow)

    # ═══════════════════════════════════════════════════════════
    # SKENARIO 2: INVARIAN EKONOMI (Δ = 0) & INPUT EKSTREM
    # ═══════════════════════════════════════════════════════════

    def test_s2_extreme_inputs_rejected_and_accounting_conservation_zero_delta(self) -> None:
        app_admin, app_tok = self._setup_app()
        bank_admin, bank_toks = self._setup_bank({"alice": 200_000_000, "bob": 50_000_000})
        alice_bank = bank_toks["alice"]
        card = self._issue_card(alice_bank)
        work_admin = self._ok(self.work.setup_first_work_admin("work_admin", PASSWORD, PASSWORD))
        alice_work = self._ok(self.work.login_worker_with_card(*card))
        self.settings.update_subscription_settings(
            5_000, 20_000, 10_000, 40_000, 20,
            checkout_require_otp=False, merchant_bank_account="bob",
        )
        expected_deposits = 250_000_000

        ledger_before = self._read_json(self.bank.BANK_LEDGER_PATH)
        self.assertEqual(self._conservation_delta(ledger_before, expected_deposits), 0)

        # Input ekstrem pada mutasi bank, term deposit, shop, kredit, dan konfigurasi kantor.
        for bad in EXTREME_INT_VALUES:
            with self.subTest(bad=repr(bad)):
                ok_d, _ = self.bank.deposit_wallet(alice_bank, bad, "bad")
                self.assertFalse(ok_d, f"deposit_wallet menerima {bad!r}")

                ok_t, _ = self.bank.transfer_between_users(alice_bank, "bob", bad, "bad")
                self.assertFalse(ok_t, f"transfer_between_users menerima {bad!r}")

                ok_td, _, _ = self.bank.open_term_deposit("alice", bad, 30, session_token=alice_bank)
                self.assertFalse(ok_td, f"open_term_deposit menerima principal={bad!r}")

                ok_sh1, _, _ = self.shop.preview_shop(alice_work, "topup", bad)
                self.assertFalse(ok_sh1, f"preview_shop(topup) menerima {bad!r}")

                ok_sh2, _, _ = self.shop.preview_shop(alice_work, "cashout", bad)
                self.assertFalse(ok_sh2, f"preview_shop(cashout) menerima {bad!r}")

                with self.assertRaises((ValueError, TypeError)):
                    self.credit.top_up("alice", bad, "free", session_token=app_admin)

                ded = self.credit.deduct_credits_admin("alice", bad, "free", session_token=app_admin)
                self.assertFalse(ded["ok"], f"deduct_credits_admin menerima {bad!r}")

                for cfg_key in (
                    "max_regular_quota",
                    "max_hrd_quota",
                    "payroll_tax_pct",
                    "probation_shifts_required",
                    "max_accuracy_bonus_pct",
                    "promotion_cooldown_days",
                ):
                    if type(bad) is int and bad == 0 and cfg_key in (
                        "max_regular_quota", "max_hrd_quota", "payroll_tax_pct", "max_accuracy_bonus_pct"
                    ):
                        continue
                    with self.assertRaises(self.wos.WorkOfficeValidationError):
                        self.wos.update_office_config(work_admin, {cfg_key: bad})

                # `wop.check_company_cash_sufficient` memang memperbolehkan required_rp == 0 (termasuk string "0" via parse_whole_number).
                # Catatan: di Python `False in (0, "0")` bernilai True, jadi periksa tipe bool secara eksplisit!
                if isinstance(bad, bool) or bad not in (0, "0"):
                    with self.assertRaises(self.wos.WorkOfficeValidationError):
                        self.wop.check_company_cash_sufficient(bad)

        # Tier gaji terbalik & key tak dikenal & karakter kontrol ditolak.
        with self.assertRaises(self.wos.WorkOfficeValidationError):
            self.wos.update_office_config(
                work_admin, {"tiers": {"junior_1": {"min_salary_rp": 100_000, "daily_salary_rp": 50_000, "max_salary_rp": 80_000}}}
            )
        with self.assertRaises(self.wos.WorkOfficeValidationError):
            self.wos.update_office_config(work_admin, {"unknown_key": 1})
        with self.assertRaises(self.wos.WorkOfficeValidationError):
            self.wos.apply_for_office("bad\x00user", "junior_1")

        # Pastikan state bank tidak berubah sama sekali akibat seluruh input ekstrem di atas.
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)

        # Alur ekonomi normal & gagal -> verifikasi Δ = 0 di setiap langkah.
        self._ok(self.bank.transfer_between_users(alice_bank, "bob", 100_000, "normal-p2p"))
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)

        # Reset window rate limit setelah loop input ekstrem sebelum menguji alur normal Shop.
        self.shop._windows.clear()
        quote_topup = self._ok(self.shop.preview_shop(alice_work, "topup", 100_000))
        self._ok(self.shop.confirm_shop(alice_work, quote_topup, 100_000))
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)

        quote_co = self._ok(self.shop.preview_shop(alice_work, "cashout", 100))
        self._ok(self.shop.confirm_shop(alice_work, quote_co, 100))
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)

        dep = self._ok(self.bank.open_term_deposit("alice", 1_000_000, 30, session_token=alice_bank))
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)
        self._ok(self.bank.break_term_deposit_early("alice", dep["deposit_id"], session_token=alice_bank))
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)

        _, _, _, inv = self.billing.initiate_subscription_checkout(app_tok, "pro", 30, *card)
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)
        self.assertTrue(self.bank.gateway_refund_payment(inv["bank_payment_id"], "Audit refund")[0])
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), expected_deposits), 0)

        # Bank portal AUTH_OUTPUT_COUNT tetap 71 dan endpoint legacy tetap fail-closed.
        self.assertFalse(self.bank.claim_work_job(alice_bank, "review_prompt")[0])
        self.assertFalse(self.bank.gateway_credit_work_reward("alice", "fp", 1000, "WORK", "x")[0])
        self.assertFalse(self.bank.gateway_execute_slot_wager("alice", "fp", 1000, 0, "b", "w")[0])
        with patch.dict(sys.modules):
            for m in ("bank_portal", "bank_admin_features", "bank_premium_features", "bank_priority_features"):
                sys.modules.pop(m, None)
            bp = importlib.import_module("bank_portal")
            self.assertEqual(bp.AUTH_OUTPUT_COUNT, 71)
        self._assert_all_json_valid_and_no_tmp()

    def test_finding_high_bank_settings_and_app_tier_bypass_strict_numeric_validation(self) -> None:
        """[FINDING #2 - HIGH] Validasi numerik menolak input tanpa mengubah penyimpanan."""
        bank_admin, _ = self._setup_bank({"alice": 100_000})
        app_admin, _ = self._setup_app()
        before = self._snapshot()
        before_settings = self.bank.get_bank_settings()

        for sub_tax, fee, transfer_tax in (
            (True, 2500, 0), (10, True, 0), (10, 2500, False),
            (float("nan"), 2500, 0), (10, 2500, float("inf")),
            (10, 2500.0, 0), (10, 2500.75, 0), (10, "2500.75", 0), (10, float("inf"), 0),
            (10, self.bank.MAX_MONTHLY_ADMIN_FEE_RP + 1, 0), (10, 10**400, 0),
        ):
            with self.subTest(sub_tax=sub_tax, fee=fee, transfer_tax=transfer_tax):
                ok, message, settings = self.bank.update_bank_settings(bank_admin, sub_tax, fee, transfer_tax, True)
                self.assertFalse(ok, message)
                self.assertTrue(message)
                self.assertEqual(settings, before_settings)

        for days in (True, 7.0, 7.5, "7.5", float("nan"), float("inf"), 0, 366, 10**400):
            with self.subTest(days=days):
                ok, message = self.auth.update_user_tier(app_admin, "alice", "pro", duration_days=days)
                self.assertFalse(ok, message)
                self.assertTrue(message)

        self._assert_snapshot(before)
        settings = self._ok(self.bank.update_bank_settings(bank_admin, 10.5, "2500", 2.5, True))
        self.assertEqual(settings["transfer_fee_rp"], 2500)
        self._ok(self.auth.update_user_tier(app_admin, "alice", "pro", duration_days="30"))
        self.assertIsNotNone(self.auth.get_user_record("alice")["tier_expires_at"])

    def test_finding_low_office_admin_approve_accepts_float_salary(self) -> None:
        """[FINDING #3 - LOW] /api/admin/applications/approve menerima float 35000.0 karena tidak pakai _parse_optional_strict_int."""
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        self.assertEqual(
            self.client.post("/work/office/api/apply", headers=self._office_headers(w_toks["andi"]), json={"tier_id": "junior_1"}).status_code,
            200,
        )
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        et_ans = {q["id"]: q["correct_answer"] for q in raw["employees"]["andi"]["entrance_test"]["questions"]}
        self.assertEqual(
            self.client.post("/work/office/api/test/submit", headers=self._office_headers(w_toks["andi"]), json={"answers": et_ans}).status_code,
            200,
        )

        resp = self.client.post(
            "/work/office/api/admin/applications/approve",
            headers=self._office_headers(w_admin),
            json={"worker_id": "andi", "tier_id": "junior_1", "daily_salary_rp": 35000.0},
        )
        self.assertEqual(
            resp.status_code,
            400,
            f"Seharusnya menolak float 35000.0 dengan HTTP 400, tetapi mendapat HTTP {resp.status_code}: {resp.text[:160]}",
        )

    # ═══════════════════════════════════════════════════════════
    # SKENARIO 3: OTORISASI LINTAS PERAN, IDOR, CSRF, & FREEZE
    # ═══════════════════════════════════════════════════════════

    def test_s3_privilege_escalation_blocked_for_worker_and_simulated_hrd_tier(self) -> None:
        app_admin, app_user = self._setup_app()
        bank_admin, bank_toks, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi", "budi"))

        # Angkat andi ke tier simulasi hrd.
        self._enable_debug(w_admin, True)
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._office_headers(w_admin),
                json={"worker_id": "andi", "preset": "senior_3_hrd"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/hrd-slot/lock",
                headers=self._office_headers(w_admin),
                json={"locked": False},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/hrd/appoint",
                headers=self._office_headers(w_admin),
                json={"worker_id": "andi"},
            ).status_code,
            200,
        )

        admin_endpoints = (
            ("GET", "/work/office/api/admin/overview", None),
            ("POST", "/work/office/api/admin/applications/approve", {"worker_id": "budi"}),
            ("POST", "/work/office/api/admin/applications/reject", {"worker_id": "budi", "reason": "x"}),
            ("POST", "/work/office/api/admin/employees/remove", {"worker_id": "budi"}),
            ("POST", "/work/office/api/admin/cash/topup", {}),
            ("POST", "/work/office/api/admin/config", {"payroll_tax_pct": 1}),
            ("POST", "/work/office/api/admin/payroll/pay", {"shift_id": "SHF-X"}),
            ("POST", "/work/office/api/admin/promotions/approve", {"worker_id": "budi"}),
            ("POST", "/work/office/api/admin/promotions/reject", {"worker_id": "budi", "reason": "x"}),
            ("POST", "/work/office/api/admin/hrd-slot/lock", {"locked": False}),
            ("POST", "/work/office/api/admin/hrd/appoint", {"worker_id": "budi"}),
            ("POST", "/work/office/api/admin/hrd/demote", {"worker_id": "andi"}),
            ("POST", "/work/office/api/admin/debug/toggle", {"enabled": False}),
            ("POST", "/work/office/api/admin/debug/employee-state", {"worker_id": "budi", "preset": "promo_junior"}),
            ("POST", "/work/office/api/admin/debug/promotion/force-exam", {"worker_id": "budi", "forced_mode": "advanced_quiz"}),
            ("POST", "/work/office/api/admin/debug/shift/reset", {"worker_id": "budi", "mode": "today"}),
        )
        for role_label, tok in (("worker", w_toks["budi"]), ("hrd_tier", w_toks["andi"])):
            for method, path, body in admin_endpoints:
                fn = self.client.get if method == "GET" else self.client.post
                kw = {"headers": self._office_headers(tok)}
                if body is not None:
                    kw["json"] = body
                r = fn(path, **kw)
                self.assertEqual(r.status_code, 403, f"{role_label} tidak tertolak di {method} {path}: {r.status_code}")

        # work_admin tidak boleh memanggil endpoint khusus pekerja.
        for path in ("/work/office/api/apply", "/work/office/api/shift/start", "/work/office/api/promotion/exam/start"):
            r = self.client.post(path, headers=self._office_headers(w_admin), json={})
            self.assertEqual(r.status_code, 403, path)

        # User biasa di /bank & /app ditolak dari fungsi admin.
        self.assertFalse(self.bank_prio.advance_market_simulation_day(bank_toks["andi"], step_days=1)[0])
        mkt_ok, mkt_msg, mkt_meta = self.bank_prio.get_admin_market_overview(bank_toks["andi"])
        self.assertFalse(mkt_ok)
        self.assertEqual(mkt_meta.get("allowed"), False)
        self.assertIn("ditolak", mkt_msg.lower())
        with self.assertRaises(gr.Error):
            self.auth.require_admin(app_user)
        with self.assertRaises(gr.Error):
            self.bank.update_bank_settings(bank_toks["andi"], 1, 0, 0, True)

    def test_s3_idor_prevention_across_shifts_exams_and_term_deposits(self) -> None:
        _, bank_toks, w_admin, w_toks, _ = self._setup_work_and_office(
            workers=("andi", "budi"), bank_balances={"andi": 500_000, "budi": 500_000}
        )
        self._hire_worker_probation("andi", w_toks["andi"], w_admin)
        self._hire_worker_probation("budi", w_toks["budi"], w_admin)
        self.assertEqual(
            self.client.post("/work/office/api/admin/cash/topup", headers=self._office_headers(w_admin), json={}).status_code,
            200,
        )

        budi_shift_r = self.client.post(
            "/work/office/api/shift/start",
            headers=self._office_headers(w_toks["budi"]),
            json={},
        )
        self.assertEqual(budi_shift_r.status_code, 200)
        budi_shift_id = budi_shift_r.json()["shift"]["shift_id"]
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        budi_ans = {t["id"]: t["correct_answer"] for t in raw["shifts"][budi_shift_id]["tasks"]}

        # andi mencoba submit shift milik budi dengan manipulasi worker_id.
        idor_sub = self.client.post(
            "/work/office/api/shift/submit",
            headers=self._office_headers(w_toks["andi"]),
            json={"worker_id": "budi", "shift_id": budi_shift_id, "answers": budi_ans},
        )
        self.assertEqual(idor_sub.status_code, 400, idor_sub.text)
        raw_after = self._read_json(self.wos.WORK_OFFICE_PATH)
        self.assertEqual(raw_after["shifts"][budi_shift_id]["status"], "IN_PROGRESS")

        # andi mencoba membaca state & promosi budi via query parameter worker_id.
        st = self.client.get("/work/office/api/state?worker_id=budi", headers=self._office_headers(w_toks["andi"], csrf=False))
        self.assertEqual(st.status_code, 200)
        self.assertEqual(st.json()["state"]["worker_id"], "andi")

        # Ujian promosi milik budi tidak bisa disubmit oleh andi.
        self._enable_debug(w_admin, True)
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._office_headers(w_admin),
                json={"worker_id": "budi", "preset": "promo_junior"},
            ).status_code,
            200,
        )
        fe = self.client.post(
            "/work/office/api/admin/debug/promotion/force-exam",
            headers=self._office_headers(w_admin),
            json={"worker_id": "budi", "forced_mode": "advanced_quiz"},
        )
        self.assertEqual(fe.status_code, 200)
        raw_exam = self._read_json(self.wos.WORK_OFFICE_PATH)
        budi_q_ans = {
            q["id"]: q["correct_answer"]
            for q in raw_exam["employees"]["budi"]["promotion_exam"]["current_exam"]["questions"]
        }
        budi_nonce = raw_exam["employees"]["budi"]["promotion_exam"]["current_exam"]["nonce"]
        idor_quiz = self.client.post(
            "/work/office/api/promotion/exam/quiz/submit",
            headers=self._office_headers(w_toks["andi"]),
            json={"worker_id": "budi", "nonce": budi_nonce, "answers": budi_q_ans},
        )
        self.assertEqual(idor_quiz.status_code, 400, idor_quiz.text)
        self.assertEqual(
            self._read_json(self.wos.WORK_OFFICE_PATH)["employees"]["budi"]["promotion_status"],
            "EXAM_IN_PROGRESS",
        )

        # Deposito berjangka milik budi tidak boleh dicairkan memakai sesi andi.
        self._fund_treasury_via_transfer(bank_toks["budi"], "andi", 100_000)
        dep = self._ok(self.bank.open_term_deposit("budi", 200_000, 30, session_token=bank_toks["budi"]))
        self.assertFalse(self.bank.mature_or_settle_term_deposit("budi", dep["deposit_id"], session_token=bank_toks["andi"])[0])
        self.assertFalse(self.bank.break_term_deposit_early("budi", dep["deposit_id"], session_token=bank_toks["andi"])[0])

    def test_s3_csrf_and_mismatched_origin_rejected(self) -> None:
        # Validasi sesi memperbarui last_seen saat detik berganti.
        clock = self._enter_patch(patch.object(self.work, "datetime", wraps=datetime))
        clock.now.return_value = datetime.now()
        _, _, _, w_toks, _ = self._setup_work_and_office(workers=("andi", "budi"))
        andi_tok, budi_tok = w_toks["andi"], w_toks["budi"]
        # Pastikan secret CSRF lazy sudah terbentuk sebelum snapshot state.
        budi_csrf = self.wop_ui.compute_office_csrf_token(budi_tok)
        before = self._snapshot()

        cases = (
            ("missing_csrf", {self.wop_ui.OFFICE_SESSION_HEADER: andi_tok}),
            ("forged_csrf", {self.wop_ui.OFFICE_SESSION_HEADER: andi_tok, self.wop_ui.OFFICE_CSRF_HEADER: "deadbeef"}),
            (
                "other_session_csrf",
                {
                    self.wop_ui.OFFICE_SESSION_HEADER: andi_tok,
                    self.wop_ui.OFFICE_CSRF_HEADER: budi_csrf,
                },
            ),
            ("evil_origin", self._office_headers(andi_tok, origin="https://evil.example")),
            ("null_origin", self._office_headers(andi_tok, origin="null")),
        )
        for label, headers in cases:
            with self.subTest(case=label):
                r = self.client.post("/work/office/api/apply", headers=headers, json={"tier_id": "junior_1"})
                self.assertEqual(r.status_code, 403, f"{label} seharusnya 403: {r.status_code}")

        self._assert_snapshot(before)

    def test_finding_medium_office_origin_accepts_non_http_scheme_and_path(self) -> None:
        """[FINDING #4 - MEDIUM] _verify_origin hanya membandingkan parsed.netloc tanpa cek scheme/path."""
        _, _, _, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        tok = w_toks["andi"]
        self.client.cookies.set(self.wop_ui.OFFICE_SESSION_COOKIE, tok, path="/work")
        try:
            for origin in (
                None,
                "ftp://testserver",
                "http://testserver/work",
                "http://testserver/;x",
                "http://testserver?x=1",
                "http://testserver#x",
                "http://user:password@testserver",
                "http://[invalid",
            ):
                with self.subTest(origin=origin):
                    response = self.client.post(
                        "/work/office/api/apply",
                        headers=self._office_headers(tok, cookie=True, origin=origin),
                        json={"tier_id": "junior_1"},
                    )
                    self.assertEqual(response.status_code, 403, response.text)
            response = self.client.post(
                "/work/office/api/apply",
                headers=self._office_headers(tok, cookie=True, origin="http://testserver/"),
                json={"tier_id": "junior_1"},
            )
            self.assertEqual(response.status_code, 200, response.text)
        finally:
            self.client.cookies.clear()

    def test_s3_work_freeze_and_global_freeze_block_mutations(self) -> None:
        _, app_tok = self._setup_app()
        _, _, w_admin, w_toks, cards = self._setup_work_and_office(workers=("andi",), bank_balances={"andi": 200_000})
        self.settings.update_subscription_settings(
            5_000, 20_000, 10_000, 40_000, 20, checkout_require_otp=False, merchant_bank_account="andi"
        )

        # 1) Work Freeze: /work/office & payroll gagal fail-closed (503).
        cp = _FakeControlPlaneClient(work_allowed=False, global_allowed=True)
        self.app.state.control_plane_client = cp
        self.bank.set_control_plane_client(cp)
        try:
            for m, p in (
                ("GET", "/work/office/api/state"),
                ("POST", "/work/office/api/apply"),
                ("POST", "/work/office/api/shift/start"),
                ("POST", "/work/office/api/admin/cash/topup"),
                ("POST", "/work/office/api/admin/debug/toggle"),
            ):
                fn = self.client.get if m == "GET" else self.client.post
                r = fn(p, headers={**self._office_headers(w_admin), "Accept": "application/json"})
                self.assertEqual(r.status_code, 503, f"Work Freeze harus blokir {m} {p}")
                self.assertEqual(r.headers.get("cache-control"), "no-store")
                self.assertEqual(r.json(), {"error": "service_frozen"})

            with self.assertRaises(self.wop.WorkOfficeFreezeError):
                self.wop.topup_company_cash_to_cap(actor="work_admin")

            # 2) Global Freeze: seluruh /app, /bank, /work, & gateway diblokir; /vault tetap terbuka.
            cp.global_allowed = False
            self.assertEqual(self.client.get("/app/", headers={"Accept": "application/json"}).status_code, 503)
            self.assertEqual(self.client.get("/bank/", headers={"Accept": "application/json"}).status_code, 503)
            self.assertEqual(self.client.get("/api/bank/tax-info").status_code, 503)
            self.assertEqual(self.client.get("/work/", headers={"Accept": "application/json"}).status_code, 503)
            self.assertEqual(self.client.get("/work/office/api/state").status_code, 503)
            ok_chk, msg_chk, _, _ = self.billing.initiate_subscription_checkout(app_tok, "pro", 30, *cards["andi"])
            self.assertFalse(ok_chk)
            self.assertIn("tidak tersedia", msg_chk.lower())
            ok_sh, _, _ = self.shop.preview_shop(w_toks["andi"], "topup", 10_000)
            self.assertFalse(ok_sh)
            # /vault di luar Freeze middleware (akan 401 karena tanpa token, bukan 503).
            self.assertEqual(self.client.post(DELETE_PREVIEW, json={"username": "andi"}).status_code, 401)
        finally:
            self.app.state.control_plane_client = None
            self.bank.set_control_plane_client(None)

    def test_finding_medium_shift_submit_mutates_state_during_bank_full_freeze(self) -> None:
        """[FINDING #5 - MEDIUM] submit_daily_shift (dan api_submit_shift tanpa pre-check) tidak memeriksa gate Freeze bank sebelum mutasi shift."""
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        self._hire_worker_probation("andi", w_toks["andi"], w_admin)
        self.client.post("/work/office/api/admin/cash/topup", headers=self._office_headers(w_admin), json={})
        st = self.client.post("/work/office/api/shift/start", headers=self._office_headers(w_toks["andi"]), json={})
        self.assertEqual(st.status_code, 200)
        shift_id = st.json()["shift"]["shift_id"]
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        answers = {t["id"]: t["correct_answer"] for t in raw["shifts"][shift_id]["tasks"]}

        office_before = Path(self.wos.WORK_OFFICE_PATH).read_bytes()
        cp = _FakeControlPlaneClient(work_allowed=True, bank_web_allowed=False, bank_gateway_allowed=False)
        self.app.state.control_plane_client = cp
        self.bank.set_control_plane_client(cp)
        try:
            self.assertEqual(
                self.client.post(
                    "/work/office/api/admin/payroll/pay",
                    headers=self._office_headers(w_admin),
                    json={"shift_id": shift_id},
                ).status_code,
                503,
            )
            response = self.client.post(
                "/work/office/api/shift/submit",
                headers=self._office_headers(w_toks["andi"]),
                json={"shift_id": shift_id, "answers": answers},
            )
            self.assertEqual(response.status_code, 503, response.text)
            with self.assertRaises(self.wop.WorkOfficeFreezeError):
                self.wos.submit_daily_shift("andi", shift_id, answers)
            self.assertEqual(Path(self.wos.WORK_OFFICE_PATH).read_bytes(), office_before)
        finally:
            self.app.state.control_plane_client = None
            self.bank.set_control_plane_client(None)

    # ═══════════════════════════════════════════════════════════
    # SKENARIO 4: INTEGRITAS ANTI-CHEAT & STATE MACHINE
    # ═══════════════════════════════════════════════════════════

    def test_s4_anticheat_nonce_step_deadline_speed_and_payload_tampering(self) -> None:
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        andi_tok = w_toks["andi"]
        self._enable_debug(w_admin, True)

        def reset_eligible():
            self.assertEqual(
                self.client.post(
                    "/work/office/api/admin/debug/employee-state",
                    headers=self._office_headers(w_admin),
                    json={"worker_id": "andi", "preset": "promo_junior"},
                ).status_code,
                200,
            )

        # 1) advanced_quiz: wrong nonce -> 403; melewati deadline -> timed_out + COOLDOWN.
        reset_eligible()
        fe_q = self.client.post(
            "/work/office/api/admin/debug/promotion/force-exam",
            headers=self._office_headers(w_admin),
            json={"worker_id": "andi", "forced_mode": "advanced_quiz"},
        )
        self.assertEqual(fe_q.status_code, 200)
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        q_cur = raw["employees"]["andi"]["promotion_exam"]["current_exam"]
        q_ans = {q["id"]: q["correct_answer"] for q in q_cur["questions"]}

        bad_nonce = self.client.post(
            "/work/office/api/promotion/exam/quiz/submit",
            headers=self._office_headers(andi_tok),
            json={"nonce": "wrong-nonce-123", "answers": q_ans},
        )
        self.assertEqual(bad_nonce.status_code, 403)

        expired_now = datetime.fromisoformat(q_cur["deadline_at_wib"]) + timedelta(seconds=5)
        late = self.wopromo.submit_advanced_quiz("andi", q_ans, nonce=q_cur["nonce"], now=expired_now)
        self.assertTrue(late["timed_out"])
        self.assertFalse(late["passed"])
        self.assertEqual(late["promotion_status"], "COOLDOWN")

        # 2) vault_defense: lompat step_index, replay nonce, AP overflow, out-of-bounds lane/row.
        reset_eligible()
        fe_v = self.client.post(
            "/work/office/api/admin/debug/promotion/force-exam",
            headers=self._office_headers(w_admin),
            json={"worker_id": "andi", "forced_mode": "vault_defense"},
        )
        self.assertEqual(fe_v.status_code, 200)
        v_cur = fe_v.json()["result"]["promotion_exam"]["current_exam"]
        old_nonce = v_cur["nonce"]

        skip_step = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._office_headers(andi_tok),
            json={"step_index": 2, "nonce": old_nonce, "actions": [{"type": "pass"}]},
        )
        self.assertEqual(skip_step.status_code, 403)

        over_ap = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._office_headers(andi_tok),
            json={
                "step_index": 0,
                "nonce": old_nonce,
                "actions": [{"type": "strike", "lane": 0}, {"type": "strike", "lane": 1}, {"type": "strike", "lane": 2}],
            },
        )
        self.assertEqual(over_ap.status_code, 400)

        oob_lane = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._office_headers(andi_tok),
            json={"step_index": 0, "nonce": old_nonce, "actions": [{"type": "strike", "lane": 9}]},
        )
        self.assertEqual(oob_lane.status_code, 400)

        ok_turn = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._office_headers(andi_tok),
            json={"step_index": 0, "nonce": old_nonce, "actions": [{"type": "repair"}]},
        )
        self.assertEqual(ok_turn.status_code, 200)
        new_nonce = ok_turn.json()["result"]["promotion_exam"]["current_exam"]["nonce"]
        replay = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._office_headers(andi_tok),
            json={"step_index": 1, "nonce": old_nonce, "actions": [{"type": "pass"}]},
        )
        self.assertEqual(replay.status_code, 403)
        dup_repair = self.client.post(
            "/work/office/api/promotion/exam/vault/turn",
            headers=self._office_headers(andi_tok),
            json={"step_index": 1, "nonce": new_nonce, "actions": [{"type": "repair"}]},
        )
        self.assertEqual(dup_repair.status_code, 400)

        # 3) rapid_validation: float/bool step_index, < 80 ms speed detection, & PERMANENT tetap utuh.
        reset_eligible()
        fe_r = self.client.post(
            "/work/office/api/admin/debug/promotion/force-exam",
            headers=self._office_headers(w_admin),
            json={"worker_id": "andi", "forced_mode": "rapid_validation", "forced_rapid_variant": "moving_target"},
        )
        self.assertEqual(fe_r.status_code, 200)
        raw_r = self._read_json(self.wos.WORK_OFFICE_PATH)
        r_cur = raw_r["employees"]["andi"]["promotion_exam"]["current_exam"]
        r_row, r_col = r_cur["server_target"]

        for bad_step in (0.0, True, "0.5"):
            br = self.client.post(
                "/work/office/api/promotion/exam/rapid/action",
                headers=self._office_headers(andi_tok),
                json={"step_index": bad_step, "nonce": r_cur["nonce"], "row": r_row, "col": r_col},
            )
            self.assertEqual(br.status_code, 400, f"step_index={bad_step!r} harus 400")

        t0 = datetime.fromisoformat(r_cur["started_at_wib"])
        res1 = self.wopromo.submit_rapid_validation_action(
            "andi", step_index=0, nonce=r_cur["nonce"], row=r_row, col=r_col, now=t0 + timedelta(milliseconds=10)
        )
        cur2 = self._read_json(self.wos.WORK_OFFICE_PATH)["employees"]["andi"]["promotion_exam"]["current_exam"]
        r2, c2 = cur2["server_target"]
        with self.assertRaises(self.wos.WorkOfficeAntiCheatError):
            self.wopromo.submit_rapid_validation_action(
                "andi", step_index=1, nonce=cur2["nonce"], row=r2, col=c2, now=t0 + timedelta(milliseconds=20)
            )
        emp_after = self.wos.get_employee_profile("andi")
        self.assertEqual(emp_after["status"], "PERMANENT")
        self.assertEqual(emp_after["promotion_status"], "COOLDOWN")

    def test_finding_medium_advanced_quiz_empty_or_omitted_nonce_bypasses_verification(self) -> None:
        """[FINDING #6 - MEDIUM] submit_advanced_quiz melewati cek nonce saat nonce kosong/dihilangkan."""
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        self._enable_debug(w_admin, True)
        self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._office_headers(w_admin),
            json={"worker_id": "andi", "preset": "promo_junior"},
        )
        fe = self.client.post(
            "/work/office/api/admin/debug/promotion/force-exam",
            headers=self._office_headers(w_admin),
            json={"worker_id": "andi", "forced_mode": "advanced_quiz"},
        )
        self.assertEqual(fe.status_code, 200)
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        q_ans = {q["id"]: q["correct_answer"] for q in raw["employees"]["andi"]["promotion_exam"]["current_exam"]["questions"]}

        for nonce_payload in ({}, {"nonce": ""}, {"nonce": " "}, {"nonce": None}, {"nonce": 123}, {"nonce": "é"}):
            with self.subTest(nonce_payload=nonce_payload):
                response = self.client.post(
                    "/work/office/api/promotion/exam/quiz/submit",
                    headers=self._office_headers(w_toks["andi"]),
                    json={"answers": q_ans, **nonce_payload},
                )
                self.assertEqual(response.status_code, 403, response.text)
        with self.assertRaises(self.wos.WorkOfficeAntiCheatError):
            self.wopromo.submit_advanced_quiz("andi", q_ans)
        current = self._read_json(self.wos.WORK_OFFICE_PATH)["employees"]["andi"]
        self.assertEqual(current["promotion_status"], self.wos.PROMOTION_STATUS_EXAM_IN_PROGRESS)

    def test_s4_zero_secret_leakage_in_html_and_json_responses_and_errors(self) -> None:
        _, _, w_admin, w_toks, _ = self._setup_work_and_office(workers=("andi",))
        andi_tok = w_toks["andi"]
        self._enable_debug(w_admin, True)

        for mode, variant in (
            ("advanced_quiz", None),
            ("vault_defense", None),
            ("rapid_validation", "moving_target"),
            ("rapid_validation", "number_sequence"),
        ):
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._office_headers(w_admin),
                json={"worker_id": "andi", "preset": "promo_junior"},
            )
            payload = {"worker_id": "andi", "forced_mode": mode}
            if variant:
                payload["forced_rapid_variant"] = variant
            fe = self.client.post(
                "/work/office/api/admin/debug/promotion/force-exam",
                headers=self._office_headers(w_admin),
                json=payload,
            )
            self.assertEqual(fe.status_code, 200)
            self._assert_no_secret_leak(fe.text, context=f"force-exam {mode}/{variant}")

            for url, hdr in (
                ("/work/office/", self._office_headers(andi_tok, csrf=False)),
                ("/work/office/api/state", self._office_headers(andi_tok, csrf=False)),
                ("/work/office/api/promotion/status", self._office_headers(andi_tok, csrf=False)),
                ("/work/office/api/admin/overview", self._office_headers(w_admin, csrf=False)),
            ):
                r = self.client.get(url, headers=hdr)
                self.assertEqual(r.status_code, 200)
                self._assert_no_secret_leak(r.text, context=f"{url} {mode}/{variant}")

            # Respons error 403/400 juga tidak boleh membocorkan state rahasia.
            err_r = self.client.post(
                "/work/office/api/promotion/exam/rapid/action",
                headers=self._office_headers(andi_tok),
                json={"step_index": 99, "nonce": "bad"},
            )
            self._assert_no_secret_leak(err_r.text, context=f"error {mode}/{variant}")

    def test_s4_debug_endpoints_fail_closed_when_disabled_and_never_mutate_ledger(self) -> None:
        _, _, w_admin, _, _ = self._setup_work_and_office(workers=("andi",))
        self.assertFalse(self.wos.is_debug_mode_enabled())
        ledger_bytes_before = Path(self.bank.BANK_LEDGER_PATH).read_bytes()

        for path, body in (
            ("/work/office/api/admin/debug/employee-state", {"worker_id": "andi", "preset": "promo_junior"}),
            ("/work/office/api/admin/debug/promotion/force-exam", {"worker_id": "andi", "forced_mode": "advanced_quiz"}),
            ("/work/office/api/admin/debug/shift/reset", {"worker_id": "andi", "mode": "today"}),
        ):
            r = self.client.post(path, headers=self._office_headers(w_admin), json=body)
            self.assertEqual(r.status_code, 403, path)

        self._enable_debug(w_admin, True)
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/employee-state",
                headers=self._office_headers(w_admin),
                json={"worker_id": "andi", "preset": "promo_junior"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/work/office/api/admin/debug/shift/reset",
                headers=self._office_headers(w_admin),
                json={"worker_id": "andi", "mode": "debug_only"},
            ).status_code,
            200,
        )
        self._enable_debug(w_admin, False)
        self.assertEqual(Path(self.bank.BANK_LEDGER_PATH).read_bytes(), ledger_bytes_before)

    # ═══════════════════════════════════════════════════════════
    # SKENARIO 5: ATOMIC ROLLBACK & KEGAGALAN DI TENGAH PROSES
    # ═══════════════════════════════════════════════════════════

    def test_s5_atomic_json_write_and_payroll_shop_rollback_on_io_failure(self) -> None:
        _, bank_toks, w_admin, w_toks, cards = self._setup_work_and_office(
            workers=("andi",), bank_balances={"andi": 500_000}
        )
        self._hire_worker_probation("andi", w_toks["andi"], w_admin)

        # 1) Kegagalan replace saat update_office_config -> file lama utuh, tanpa .tmp.
        office_before = Path(self.wos.WORK_OFFICE_PATH).read_bytes()
        with patch("file_lock.atomic_replace_with_retry", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.wos.update_office_config(w_admin, {"payroll_tax_pct": 33})
        self.assertEqual(Path(self.wos.WORK_OFFICE_PATH).read_bytes(), office_before)
        self._assert_all_json_valid_and_no_tmp()

        # 2) Kegagalan simpan work_office.json setelah bank_ledger.json tertulis pada topup_company_cash_to_cap.
        ledger_before = Path(self.bank.BANK_LEDGER_PATH).read_bytes()
        with patch.object(self.wos, "_save_unlocked", side_effect=OSError("office save failed")):
            with self.assertRaises(OSError):
                self.wop.topup_company_cash_to_cap(actor="work_admin")
        self.assertEqual(Path(self.bank.BANK_LEDGER_PATH).read_bytes(), ledger_before)
        self._assert_all_json_valid_and_no_tmp()

        # 3) Kegagalan simpan work_office.json setelah bank_ledger.json tertulis pada pay_completed_shift.
        self.wop.topup_company_cash_to_cap(actor="work_admin")
        sh = self.wos.start_daily_shift("andi")
        raw = self._read_json(self.wos.WORK_OFFICE_PATH)
        ans = {t["id"]: t["correct_answer"] for t in raw["shifts"][sh["shift_id"]]["tasks"]}
        self.wos.submit_daily_shift("andi", sh["shift_id"], ans)

        ledger_before_pay = Path(self.bank.BANK_LEDGER_PATH).read_bytes()
        with patch.object(self.wos, "_save_unlocked", side_effect=OSError("office write failed mid-payout")):
            with self.assertRaises(OSError):
                self.wop.pay_completed_shift(sh["shift_id"], actor="work_admin", bank_username="andi")
        self.assertEqual(Path(self.bank.BANK_LEDGER_PATH).read_bytes(), ledger_before_pay)
        self.assertEqual(self._conservation_delta(self._read_json(self.bank.BANK_LEDGER_PATH), 500_000), 0)
        self._assert_all_json_valid_and_no_tmp()

        # 4) Kegagalan tulis work_profiles.json saat confirm_shop -> rollback penuh via .shop_transaction.json.
        bank_before_shop = Path(self.bank.BANK_LEDGER_PATH).read_bytes()
        work_before_shop = Path(self.work.WORK_PROFILES_PATH).read_bytes()
        quote = self._ok(self.shop.preview_shop(w_toks["andi"], "topup", 50_000))
        real_write_json = importlib.import_module("shop_journal").write_json_atomic

        def fail_on_profiles(path, payload):
            if str(path) == str(self.work.WORK_PROFILES_PATH):
                raise OSError("work_profiles write failed")
            return real_write_json(path, payload)

        with patch("shop_journal.write_json_atomic", side_effect=fail_on_profiles):
            ok_sh, msg_sh, _ = self.shop.confirm_shop(w_toks["andi"], quote, 50_000)
        self.assertFalse(ok_sh)
        self._assert_generic_error(msg_sh)
        self.assertEqual(Path(self.bank.BANK_LEDGER_PATH).read_bytes(), bank_before_shop)
        self.assertEqual(Path(self.work.WORK_PROFILES_PATH).read_bytes(), work_before_shop)
        self._assert_all_json_valid_and_no_tmp()

    def test_s5_vault_permanent_account_deletion_atomic_rollback_and_crash_recovery(self) -> None:
        self._setup_app()
        _, bank_toks, _, _, _ = self._setup_work_and_office(
            workers=("alice", "bob"), bank_balances={"alice": 500_000, "bob": 0}
        )
        self._fund_treasury_via_transfer(bank_toks["alice"], "bob", 100_000)
        self._ok(self.bank.open_term_deposit("alice", 150_000, 30, session_token=bank_toks["alice"]))
        user_img = self.users / "alice" / "sample.png"
        user_img.parent.mkdir(parents=True, exist_ok=True)
        user_img.write_bytes(b"synthetic-png")
        vault_tok, _ = self._init_vault()
        self.assertTrue(self.vault.save_credential_note(vault_tok, "app:alice", "SecretAppPw")[0])

        before = self._snapshot()
        real_commit = self.vault._commit_account_deletion_unlocked
        triggered = {"hit": False}

        def fault_after_bank(target):
            if str(target) == str(self.vault.BANK_LEDGER_PATH) and not triggered["hit"]:
                triggered["hit"] = True
                raise OSError("Simulated mid-delete I/O crash")

        with patch.object(
            self.vault,
            "_commit_account_deletion_unlocked",
            side_effect=lambda fw, *, output_user=None, fault_hook=None: real_commit(
                fw, output_user=output_user, fault_hook=fault_after_bank
            ),
        ):
            resp = self.client.post(
                DELETE_EXECUTE,
                headers={"X-Vault-Token": vault_tok},
                json={"username": "alice", "confirm_username": "alice", "reason": "Audit rollback"},
            )

        self.assertTrue(triggered["hit"], "fault_hook tidak terpicu")
        self.assertEqual(resp.status_code, 500, resp.text)
        self._assert_generic_error(resp.text, extra_secrets=("SecretAppPw", vault_tok))
        self._assert_snapshot(before)
        self.assertFalse(self.vault._account_deletion_journal_path().exists())
        self.assertTrue(user_img.exists())
        self.assertEqual(user_img.read_bytes(), b"synthetic-png")
        self._assert_all_json_valid_and_no_tmp()

    def test_finding_low_vault_account_deletion_leaves_orphan_office_employee_and_quota(self) -> None:
        """[FINDING #7 - LOW] Hapus Permanen Akun di /vault belum memanggil remove_employee_data di /work/office."""
        self._setup_app()
        _, _, w_admin, _, _ = self._setup_work_and_office(workers=("alice",), bank_balances={"alice": 100_000})
        vault_tok, _ = self._init_vault()

        self._enable_debug(w_admin, True)
        self.client.post(
            "/work/office/api/admin/debug/employee-state",
            headers=self._office_headers(w_admin),
            json={"worker_id": "alice", "preset": "senior_3_hrd"},
        )
        self.client.post("/work/office/api/admin/hrd-slot/lock", headers=self._office_headers(w_admin), json={"locked": False})
        self.client.post("/work/office/api/admin/hrd/appoint", headers=self._office_headers(w_admin), json={"worker_id": "alice"})
        self.assertEqual(self.wos.get_quota_status()["hrd"]["used"], 1)
        shift = self.wos.start_daily_shift("alice", check_company_cash=False)

        del_r = self.client.post(
            DELETE_EXECUTE,
            headers={"X-Vault-Token": vault_tok},
            json={"username": "alice", "confirm_username": "alice", "reason": "Hapus permanen"},
        )
        self.assertEqual(del_r.status_code, 200, del_r.text)

        self.assertIsNone(
            self.wos.get_employee_profile("alice"),
            f"Profil 'alice' masih yatim di work_office.json dan menahan kuota HRD ({self.wos.get_quota_status()['hrd']})!",
        )
        self.assertEqual(self.wos.get_quota_status()["hrd"]["used"], 0)
        self.assertNotIn(shift["shift_id"], self._read_json(self.wos.WORK_OFFICE_PATH)["shifts"])

    def test_s5_vault_permanent_account_deletion_restores_office_after_write_error(self) -> None:
        self._setup_app()
        _, _, w_admin, worker_tokens, _ = self._setup_work_and_office(
            workers=("alice",), bank_balances={"alice": 100_000},
        )
        self._hire_worker_probation("alice", worker_tokens["alice"], w_admin)
        shift = self.wos.start_daily_shift("alice", check_company_cash=False)
        vault_tok, _ = self._init_vault()
        office_path = Path(self.wos.WORK_OFFICE_PATH)
        journal_path = self.vault._account_deletion_journal_path()
        before = self._snapshot()
        write_bytes = self.vault.write_bytes_atomic
        written_office = written_journal = None

        def fail_after_office_write(target, content, **kwargs):
            nonlocal written_office, written_journal
            write_bytes(target, content, **kwargs)
            if Path(target) == office_path and written_office is None:
                written_office = office_path.read_bytes()
                written_journal = journal_path.read_bytes()
                raise OSError("Simulated I/O crash after work_office.json replacement")

        with patch.object(self.vault, "write_bytes_atomic", side_effect=fail_after_office_write):
            response = self.client.post(
                DELETE_EXECUTE,
                headers={"X-Vault-Token": vault_tok},
                json={"username": "alice", "confirm_username": "alice", "reason": "Audit rollback Kantor"},
            )

        self.assertIsNotNone(written_office)
        staged_office = json.loads(written_office)
        self.assertNotIn("alice", staged_office["employees"])
        self.assertNotIn(shift["shift_id"], staged_office["shifts"])
        journal = json.loads(written_journal)
        self.assertEqual(journal["phase"], "prepared")
        self.assertIn(office_path.name, journal["originals"])
        self.assertEqual(response.status_code, 500, response.text)
        self._assert_generic_error(response.text, extra_secrets=(vault_tok,))
        self._assert_snapshot(before)
        self.assertFalse(journal_path.exists())
        self._assert_all_json_valid_and_no_tmp()

    # ═══════════════════════════════════════════════════════════
    # SKENARIO 6: SESI TIDAK SAH & KEBOCORAN ERROR
    # ═══════════════════════════════════════════════════════════

    def test_s6_revoked_and_ttl_expired_sessions_rejected_across_all_portals_without_leaks(self) -> None:
        _, app_tok = self._setup_app()
        _, bank_toks, w_admin, w_toks, cards = self._setup_work_and_office(workers=("alice",), bank_balances={"alice": 100_000})
        bank_tok = bank_toks["alice"]
        work_tok = w_toks["alice"]
        vault_tok, _ = self._init_vault()

        # 1) Logout/revoke semua sesi.
        self.auth.logout_user(app_tok)
        self.bank.logout_bank_user(bank_tok)
        self.work.logout_work_session(work_tok)
        self.vault.lock_vault(vault_tok)

        with self.assertRaises(gr.Error):
            self.auth.require_session(app_tok)
        with self.assertRaises(gr.Error):
            self.bank.require_bank_session(bank_tok)
        self.assertIsNone(self.work.resolve_work_session(work_tok)[0])
        self.assertFalse(self.shop.get_shop_snapshot(work_tok)[0])
        self.assertEqual(self.client.get("/work/office/api/state", headers=self._office_headers(work_tok, csrf=False)).status_code, 401)
        self.assertEqual(
            self.client.post(DELETE_PREVIEW, headers={"X-Vault-Token": vault_tok}, json={"username": "alice"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(BACKUP_EXPORT, headers={"X-Vault-Token": vault_tok}, json={"backup_password": ARCHIVE_PASSWORD}).status_code,
            401,
        )
        self.assertFalse(self.vault.list_active_sessions(vault_tok)[0])

        # 2) TTL kedaluwarsa (> 30 hari di disk, > 600s idle di Vault RAM).
        app_tok2 = self._ok(self.auth.login_user("alice", PASSWORD))
        bank_tok2 = self._ok(self.bank.login_bank_user("alice", PASSWORD))
        work_tok2 = self._ok(self.work.login_worker_with_card(*cards["alice"]))
        _, _, vault_tok2 = self.vault.unlock_vault(MASTER)
        past = (datetime.now() - timedelta(days=31)).isoformat(timespec="seconds")

        for path, tok in (
            (self.auth.SESSIONS_PATH, app_tok2),
            (self.bank.BANK_SESSIONS_PATH, bank_tok2),
            (self.work.WORK_SESSIONS_PATH, work_tok2),
        ):
            data = self._read_json(path)
            data["sessions"][tok]["expires_at"] = past
            Path(path).write_text(json.dumps(data), encoding="utf-8")

        self.vault._vault_sessions[vault_tok2]["last_activity"] -= self.vault.AUTO_LOCK_SECONDS + 5

        self.assertIsNone(self.auth.get_session_user(app_tok2))
        self.assertIsNone(self.bank.get_bank_session_user(bank_tok2))
        self.assertIsNone(self.work.resolve_work_session(work_tok2)[0])
        self.assertFalse(self.shop.preview_shop(work_tok2, "topup", 10_000)[0])
        self.assertEqual(self.client.get("/work/office/api/state", headers=self._office_headers(work_tok2, csrf=False)).status_code, 401)
        self.assertEqual(
            self.client.post(DELETE_PREVIEW, headers={"X-Vault-Token": vault_tok2}, json={"username": "alice"}).status_code,
            401,
        )

        # 3) Error internal (500) harus generik tanpa bocor path/traceback/secret.
        _, _, vault_tok3 = self.vault.unlock_vault(MASTER)
        secret_exc = RuntimeError(f"INTERNAL LEAK {self.root}/users.json PBKDF2 token={vault_tok3}")
        with patch.object(self.wop_ui, "_build_admin_state", side_effect=secret_exc):
            r500 = self.client.get("/work/office/api/admin/overview", headers=self._office_headers(w_admin, csrf=False))
        self.assertEqual(r500.status_code, 500)
        self._assert_generic_error(r500.text, extra_secrets=(vault_tok3,))

        with patch.object(self.main, "preview_permanent_account_deletion", side_effect=secret_exc):
            v500 = self.client.post(DELETE_PREVIEW, headers={"X-Vault-Token": vault_tok3}, json={"username": "alice"})
        self.assertEqual(v500.status_code, 500)
        self._assert_generic_error(v500.text, extra_secrets=(vault_tok3,))

        with patch.object(self.main, "export_vault_backup", side_effect=secret_exc):
            b500 = self.client.post(
                BACKUP_EXPORT,
                headers={"X-Vault-Token": vault_tok3},
                json={"backup_password": ARCHIVE_PASSWORD},
            )
        self.assertEqual(b500.status_code, 500)
        self._assert_generic_error(b500.text, extra_secrets=(vault_tok3, ARCHIVE_PASSWORD))

        # 4) Akses /vault dari non-loopback ditolak 403.
        with TestClient(self.app, client=("192.168.1.99", 54321)) as lan_client:
            self.assertEqual(lan_client.get("/vault/").status_code, 403)
            self.assertEqual(lan_client.post(DELETE_PREVIEW, json={"username": "alice"}).status_code, 403)

    # ═══════════════════════════════════════════════════════════
    # SKENARIO 7: BATAS BACKUP & RESTORE .CVAULT & RATE LIMIT 429
    # ═══════════════════════════════════════════════════════════

    def test_s7_cvault_corrupt_non_cvault_wrong_password_rate_limit_429_preserves_db(self) -> None:
        vault_tok, _ = self._init_vault()
        self.assertTrue(self.vault.save_credential_note(vault_tok, "app:alice", "VaultSecretPw")[0])
        exp = self.client.post(
            BACKUP_EXPORT,
            headers={"X-Vault-Token": vault_tok},
            json={"backup_password": ARCHIVE_PASSWORD},
        )
        self.assertEqual(exp.status_code, 200, exp.text)
        archive = exp.content
        before = self._snapshot()

        def upload(endpoint: str, payload: bytes, password: str = ARCHIVE_PASSWORD, *, confirm: bool = True, token=vault_tok):
            headers = {}
            if token is not None:
                headers["X-Vault-Token"] = token
            if endpoint == BACKUP_RESTORE and confirm:
                headers["X-Vault-Confirm-Restore"] = "true"
            return self.client.post(
                endpoint,
                headers=headers,
                data={"backup_password": password},
                files={"file": ("backup.cvault", payload, "application/octet-stream")},
            )

        bad_payloads = (
            ("empty", b""),
            ("short_header", b"CVLT\x01short"),
            ("truncated_ct", archive[:-10]),
            ("flipped_tag", archive[:-1] + bytes([archive[-1] ^ 0xFF])),
            ("json_not_cvault", b'{"not":"a cvault"}'),
            ("png_bytes", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64),
            ("unsupported_v2", b"CVLT\x02" + archive[5:]),
        )
        for label, payload in bad_payloads:
            with self.subTest(payload=label):
                self.main._vault_backup_attempts = self.main._VaultBackupAttemptLimit()
                r_prev = upload(BACKUP_PREVIEW, payload)
                r_rest = upload(BACKUP_RESTORE, payload)
                self.assertEqual(r_prev.status_code, 400, f"{label} preview: {r_prev.status_code}")
                self.assertEqual(r_rest.status_code, 400, f"{label} restore: {r_rest.status_code}")
                self._assert_generic_error(r_prev.text, extra_secrets=(ARCHIVE_PASSWORD, vault_tok))

        # Tanpa konfirmasi eksplisit -> 400.
        self.assertEqual(upload(BACKUP_RESTORE, archive, confirm=False).status_code, 400)
        # Ukuran melebihi batas MAX_ARCHIVE_SIZE -> 413.
        self.assertEqual(upload(BACKUP_PREVIEW, b"X" * (MAX_ARCHIVE_SIZE + 1)).status_code, 413)
        self._assert_snapshot(before)

        # Rate-limit bersama: 5 password salah -> percobaan ke-6 (bahkan password benar!) harus 429 + Retry-After.
        self.main._vault_backup_attempts = self.main._VaultBackupAttemptLimit()
        with patch.object(self.main, "monotonic", return_value=1000.0) as clock:
            for i in range(5):
                r = upload(BACKUP_PREVIEW, archive, password=f"wrong-pass-{i}")
                self.assertEqual(r.status_code, 400)
                self._assert_generic_error(r.text, extra_secrets=(f"wrong-pass-{i}", ARCHIVE_PASSWORD))

            r429_prev = upload(BACKUP_PREVIEW, archive, password=ARCHIVE_PASSWORD)
            self.assertEqual(r429_prev.status_code, 429)
            self.assertEqual(r429_prev.headers.get("retry-after"), "60")
            self.assertEqual(r429_prev.headers.get("cache-control"), "no-store")

            clock.return_value = 1020.0
            r429_rest = upload(BACKUP_RESTORE, archive, password=ARCHIVE_PASSWORD)
            self.assertEqual(r429_rest.status_code, 429)
            self.assertEqual(r429_rest.headers.get("retry-after"), "40")

            # Database aktif tetap utuh byte-for-byte selama seluruh percobaan gagal.
            self._assert_snapshot(before)
            self.assertTrue(self.vault.is_vault_unlocked(vault_tok))

            # Setelah cooldown 60s berlalu -> preview & restore valid berhasil, sesi lama dicabut.
            clock.return_value = 1060.0
            ok_prev = upload(BACKUP_PREVIEW, archive, password=ARCHIVE_PASSWORD)
            self.assertEqual(ok_prev.status_code, 200, ok_prev.text)
            ok_rest = upload(BACKUP_RESTORE, archive, password=ARCHIVE_PASSWORD)
            self.assertEqual(ok_rest.status_code, 200, ok_rest.text)
            self.assertFalse(self.vault.is_vault_unlocked(vault_tok))

        # Audit log tidak pernah memuat password/DEK/token.
        audit_text = Path(self.vault._get_audit_log_path()).read_text(encoding="utf-8")
        for secret in (MASTER, ARCHIVE_PASSWORD, vault_tok, "VaultSecretPw", "wrong-pass-0"):
            self.assertNotIn(secret, audit_text)
        self._assert_all_json_valid_and_no_tmp()


if __name__ == "__main__":
    unittest.main()
