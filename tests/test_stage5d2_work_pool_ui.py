"""Isolated UI tests for Stage 5D-2: work_coin_pool Admin /work UI & Slot Mini limits."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import gradio
from gradio.state_holder import SessionState

from tests import test_work_v2


class Stage5D2WorkPoolUITests(unittest.TestCase):
    def setUp(self) -> None:
        fixture = test_work_v2.WorkV2Tests("test_config_strict_without_fallback_on_corruption")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.work = fixture.work
        self.data = fixture.data

        sys.modules.pop("work_coin_pool", None)
        sys.modules.pop("central_bank_service", None)
        sys.modules.pop("work_portal", None)

        colab = patch.object(gradio.utils, "colab_check", return_value=False)
        colab.start()
        self.addCleanup(colab.stop)

        self.wcp = importlib.import_module("work_coin_pool")
        self.cb = importlib.import_module("central_bank_service")
        self.portal = importlib.import_module("work_portal")
        self.state = SessionState(self.portal.work_demo)

        self.pool_path = self.data / self.wcp.WORK_COIN_POOL_FILENAME
        self.pool_lock_path = self.data / self.wcp.WORK_COIN_POOL_LOCK_FILENAME
        self.cb_path = self.data / self.cb.CENTRAL_BANK_FILENAME
        self.cb_lock_path = self.data / self.cb.CENTRAL_BANK_LOCK_FILENAME

    def _output(self, components, result, component):
        self.assertEqual(len(components), len(result))
        return result[components.index(component)]

    def _transition_value(self, result, component):
        return self._output(self.portal.transition_outputs, result, component)

    def _run_event(self, handler, inputs):
        demo = self.portal.work_demo
        event = next(fn for fn in demo.fns.values() if fn.fn is handler)
        response = asyncio.run(demo.process_api(event, inputs, state=self.state))
        self.assertEqual(len(response["data"]), len(event.outputs))
        return response["data"]

    def test_admin_pool_card_read_only_when_files_missing(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        boot = self._run_event(p.handle_boot, [admin, None, None])

        stats_html = self._transition_value(boot, p.work_admin_stats_html)
        card_html = self._transition_value(boot, p.adm_pool_status_html)
        audit_html = self._transition_value(boot, p.adm_pool_audit_html)

        for snippet in (
            "Kas Bandar (Likuid)",
            "0 Coin",
            "Utang CB: 0 Coin",
            "Laba/Rugi Slot: 0 Coin",
        ):
            self.assertIn(snippet, stats_html)
        self.assertNotIn("Hasil Bersih Slot Mini", stats_html)

        for snippet in (
            "0 Coin",
            "Rp 0",
            "Kurs Bank Sentral: Rp 1.000 / Coin (read-only · default)",
            "Penyesuaian Manual Bersih",
            "Kewajiban Bank Sentral (Read-Only)",
            "Pokok Pinjaman",
            "Tunggakan Bunga: 0 Coin",
            "Taruhan Masuk: 0 Coin",
            "Hadiah Keluar: 0 Coin",
            "Δ = 0 · Valid",
            "Belum diinisialisasi (read-only)",
        ):
            self.assertIn(snippet, card_html)
        self.assertIn("Belum ada riwayat penyesuaian Pool", audit_html)

        self.assertFalse(self.pool_path.exists())
        self.assertFalse(self.pool_lock_path.exists())
        self.assertFalse(self.cb_path.exists())
        self.assertFalse(self.cb_lock_path.exists())

    def test_admin_pool_card_reads_central_bank_without_modifying_file(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        sovereign = {"role": "Sovereign", "username": "sov_admin", "bundle": "Sovereign"}

        self.cb.update_celeste_fx_rate(
            sovereign, 1_200, "Naikkan kurs untuk pengujian 5D-2", cb_path=self.cb_path, data_folder=self.data
        )
        self.cb.inject_work_coin_loan(
            sovereign,
            500,
            "Pinjaman Coin pengujian 5D-2",
            "cb-loan-5d2-ui",
            cb_path=self.cb_path,
            pool_path=self.pool_path,
            data_folder=self.data,
        )
        # Tambahkan tunggakan bunga langsung di state cb terisolasi untuk verifikasi display read-only.
        cb_raw = json.loads(self.cb_path.read_text(encoding="utf-8"))
        cb_raw["coin_book"]["accrued_interest_due_coin"] = 17
        self.cb_path.write_text(json.dumps(cb_raw), encoding="utf-8")

        before_bytes = self.cb_path.read_bytes()
        before_sha = hashlib.sha256(before_bytes).hexdigest()

        boot = self._run_event(p.handle_boot, [admin, None, None])
        stats_html = self._transition_value(boot, p.work_admin_stats_html)
        card_html = self._transition_value(boot, p.adm_pool_status_html)

        self.assertIn("Kas Bandar (Likuid)", stats_html)
        self.assertIn("500 Coin", stats_html)
        self.assertIn("Utang CB: 517 Coin", stats_html)
        self.assertIn("Laba/Rugi Slot: 0 Coin", stats_html)

        # 500 Coin * Rp 1.200 = Rp 600.000
        self.assertIn("500 Coin", card_html)
        self.assertIn("Rp 600.000", card_html)
        self.assertIn("Kurs Bank Sentral: Rp 1.200 / Coin (read-only)", card_html)
        self.assertIn("Tunggakan Bunga: 17 Coin", card_html)
        self.assertIn("Δ = 0 · Valid", card_html)

        after_bytes = self.cb_path.read_bytes()
        self.assertEqual(hashlib.sha256(after_bytes).hexdigest(), before_sha)
        self.assertEqual(after_bytes, before_bytes)

    def test_admin_adjust_pool_success_and_strict_html_escape(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        self._run_event(p.handle_boot, [admin, None, None])

        res_add = self._run_event(
            p.handle_admin_adjust_work_coin_pool,
            [admin, "Tambah", "500", "<script>alert(1)</script> isi awal", None],
        )
        self.assertIn("+500 Coin", res_add[2])
        self.assertEqual(res_add[3], "")
        self.assertEqual(res_add[4], "")
        self.assertIn("500 Coin", res_add[0])
        self.assertIn("Rp 500.000", res_add[0])
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; isi awal", res_add[1])
        self.assertNotIn("<script>alert(1)</script>", res_add[1])
        self.assertIn("Kas Bandar (Likuid)", res_add[5])
        self.assertIn("500 Coin", res_add[5])

        res_sub = self._run_event(
            p.handle_admin_adjust_work_coin_pool,
            [admin, "Kurang", "120", "<b>uji</b> koreksi saldo", res_add[6]],
        )
        self.assertIn("-120 Coin", res_sub[2])
        self.assertIn("380 Coin", res_sub[0])
        self.assertIn("+380 Coin", res_sub[0])
        self.assertIn("&lt;b&gt;uji&lt;/b&gt; koreksi saldo", res_sub[1])
        self.assertNotIn("<b>uji</b>", res_sub[1])
        self.assertIn("380 Coin", res_sub[5])

        pool_raw = json.loads(self.pool_path.read_text(encoding="utf-8"))
        self.assertEqual(pool_raw["balance_coin"], 380)
        self.assertEqual(pool_raw["manual_adjustment_net_coin"], 380)
        self.assertEqual(self.wcp.compute_pool_invariant_delta(pool_raw), 0)
        self.assertEqual(len(pool_raw["manual_adjust_processed_keys"]), 2)
        self.assertFalse(self.cb_path.exists())

    def test_admin_adjust_pool_validation_and_insufficient_balance(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        self._run_event(p.handle_boot, [admin, None, None])

        invalid_cases = [
            ("Tambah", "100", "", "minimal 3 karakter"),
            ("Tambah", "100", "   ", "minimal 3 karakter"),
            ("Tambah", "100", "ab", "minimal 3 karakter"),
            ("Tambah", "100", "a b", "minimal 3 karakter"),
            ("Tambah", "0", "Alasan valid", "bilangan bulat positif"),
            ("Tambah", "-5", "Alasan valid", "bilangan bulat positif"),
            ("Tambah", "1.5", "Alasan valid", "bilangan bulat positif"),
            ("Tambah", "abc", "Alasan valid", "bilangan bulat positif"),
            ("Tambah", "", "Alasan valid", "bilangan bulat positif"),
            ("Lainnya", "10", "Alasan valid", "Tambah atau Kurang"),
        ]
        for action, amount, reason, expected in invalid_cases:
            with self.subTest(action=action, amount=amount, reason=reason):
                self.state[p.adm_pool_intent_state._id] = "WADM-POOL-TEST-INVALID"
                res = self._run_event(
                    p.handle_admin_adjust_work_coin_pool,
                    [admin, action, amount, reason, None],
                )
                self.assertIn(expected, res[2])
                self.assertEqual(self.state[p.adm_pool_intent_state._id], "WADM-POOL-TEST-INVALID")

        # Direct call checks for Python float / bool rejection.
        for bad_amount in (True, False, 1.5, 0, -3):
            with self.subTest(bad_amount=bad_amount):
                res = p.handle_admin_adjust_work_coin_pool(admin, "Tambah", bad_amount, "Alasan valid")
                self.assertIn("bilangan bulat positif", res[2])

        self.assertFalse(self.pool_path.exists())

        # Seed 50 Coin then reject subtraction > 50 Coin.
        self.state[p.adm_pool_intent_state._id] = "WADM-POOL-SEED-50"
        self._run_event(
            p.handle_admin_adjust_work_coin_pool, [admin, "Tambah", "50", "Seed saldo tes", None]
        )
        self.assertNotEqual(self.state[p.adm_pool_intent_state._id], "WADM-POOL-SEED-50")
        self.state[p.adm_pool_intent_state._id] = "WADM-POOL-OVER"
        res_over = self._run_event(
            p.handle_admin_adjust_work_coin_pool, [admin, "Kurang", "51", "Tarik melebihi saldo", None]
        )
        self.assertIn("tidak mencukupi", res_over[2].lower())
        self.assertEqual(self.state[p.adm_pool_intent_state._id], "WADM-POOL-OVER")
        pool_raw = json.loads(self.pool_path.read_text(encoding="utf-8"))
        self.assertEqual(pool_raw["balance_coin"], 50)

    def test_admin_adjust_pool_intent_token_prevents_double_submit(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        self._run_event(p.handle_boot, [admin, None, None])

        intent = "WADM-POOL-DOUBLE-CLICK-1"
        self.state[p.adm_pool_intent_state._id] = intent
        first = self._run_event(
            p.handle_admin_adjust_work_coin_pool, [admin, "Tambah", "250", "Modal ganda", None]
        )
        self.assertIn("+250 Coin", first[2])
        self.assertNotEqual(self.state[p.adm_pool_intent_state._id], intent)

        # Simulate duplicate submit carrying the exact same stale intent token.
        self.state[p.adm_pool_intent_state._id] = intent
        replay = self._run_event(
            p.handle_admin_adjust_work_coin_pool, [admin, "Tambah", "250", "Modal ganda", None]
        )
        self.assertIn("replay idempoten", replay[2].lower())
        self.assertNotEqual(self.state[p.adm_pool_intent_state._id], intent)

        pool_raw = json.loads(self.pool_path.read_text(encoding="utf-8"))
        self.assertEqual(pool_raw["balance_coin"], 250)
        self.assertEqual(len(pool_raw["manual_adjust_processed_keys"]), 1)

    def test_admin_adjust_pool_rejects_guest_worker_and_hrd_fail_closed(self) -> None:
        p = self.portal
        worker = self.fixture.worker()

        # Simulasikan pekerja yang juga tercatat sebagai tier 'hrd' pada work_office.json.
        office_path = self.data / "work_office.json"
        office_path.write_text(
            json.dumps({"employees": {"alice": {"bank_username": "alice", "tier_id": "hrd"}}}),
            encoding="utf-8",
        )
        hrd_role, hrd_ctx, _ = self.work.resolve_work_session(worker)
        self.assertEqual(hrd_role, "worker")
        self.assertIsNotNone(hrd_ctx)

        for label, tok in (("guest", ""), ("worker", worker), ("hrd_worker", worker)):
            with self.subTest(actor=label):
                with self.assertRaisesRegex(gradio.Error, "Akses Admin Work Hub"):
                    p.handle_admin_adjust_work_coin_pool(tok, "Tambah", "100", "Percobaan tidak sah")

        self.assertFalse(self.pool_path.exists())

    def test_slot_ui_shows_max_allowed_bet_and_refill_warning(self) -> None:
        p = self.portal
        worker = self.fixture.worker()
        admin = self.fixture.admin()

        # 1) Pool belum ada (balance_coin == 0): tampil max_allowed_bet = 0 & peringatan menunggu kas bandar.
        boot = self._run_event(p.handle_boot, [worker, 1, None])
        note_zero = self._transition_value(boot, p.slot_note_html)
        self.assertIn("Batas taruhan maksimum saat ini:", note_zero)
        self.assertIn("0 Coin", note_zero)
        self.assertIn("Meja slot sementara menunggu pengisian kas bandar", note_zero)
        self.assertFalse(self.pool_path.exists())

        # Alur spin_mini_slot() tetap utuh dan menolak fail-closed.
        spin_res = p._make_spin_handler(False)(worker, 1, None, p.MULTI_EXEC_INSTANT)
        self.assertIn(self.work.SLOT_POOL_INSUFFICIENT_MSG, spin_res[-1])
        self.assertFalse(self.pool_path.exists())

        # 2) Seed 50 Coin (max_mult default 27 -> max_allowed_bet = 50 // 27 = 1 Coin).
        self.wcp.admin_adjust_work_coin_pool(
            admin, 50, "Seed parsial kas bandar", "seed-5d2-partial", data_folder=self.data
        )
        choice_safe = p.handle_slot_choice(worker, 1, None)
        note_safe = choice_safe[4]
        self.assertIn("1 Coin", note_safe)
        self.assertIn("kas bandar 50 Coin", note_safe)
        self.assertNotIn("Meja slot sementara menunggu pengisian kas bandar", note_safe)

        # Pastikan nominal 5 Coin tersedia lalu pilih: harus muncul peringatan untuk taruhan 5 Coin.
        self.work.admin_add_bet_option(admin, 5)
        choice_high = p.handle_slot_choice(worker, 5, None)
        note_high = choice_high[4]
        self.assertIn("Meja slot sementara menunggu pengisian kas bandar", note_high)
        self.assertIn("taruhan 5 Coin", note_high)
        self.assertIn("135 Coin", note_high)

    def test_admin_pool_audit_table_shows_cb_coin_debit_amount_and_fallback(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        sovereign = {"role": "Sovereign", "username": "sov_admin", "bundle": "Sovereign"}

        self.cb.inject_work_coin_loan(
            sovereign,
            500,
            "Pinjaman CB untuk uji audit debit",
            "cb-loan-audit-5d2",
            cb_path=self.cb_path,
            pool_path=self.pool_path,
            data_folder=self.data,
        )
        self.wcp.apply_cb_coin_debit(
            "CBTX-DEBIT-AUDIT-1",
            "cb-debit-audit-5d2",
            interest_paid_coin=15,
            principal_repaid_coin=85,
            fx_rate_used=1_000,
            reason="Cicilan CB uji audit",
            actor="sov_admin",
            executed_at_wib=None,
            data_folder=self.data,
            pool_path=self.pool_path,
        )

        boot = self._run_event(p.handle_boot, [admin, None, None])
        audit_html = self._transition_value(boot, p.adm_pool_audit_html)
        self.assertIn("CB_COIN_LOAN", audit_html)
        self.assertIn("+500 Coin", audit_html)
        self.assertIn("CB_COIN_DEBIT", audit_html)
        self.assertIn("-100 Coin", audit_html)

        direct_html = p._render_admin_work_coin_pool_audit_html(
            {
                "audit_log": [
                    {
                        "timestamp_wib": "2026-12-28T20:00:00+07:00",
                        "event": "CB_COIN_DEBIT",
                        "actor": "sov_admin",
                        "details": {
                            "interest_paid_coin": 12,
                            "principal_repaid_coin": 38,
                            "balance_after_coin": 400,
                            "reason": "<img src=x onerror=alert(1)>",
                        },
                    },
                    {
                        "timestamp_wib": "2026-12-28T19:00:00+07:00",
                        "event": "CB_COIN_DEBIT",
                        "actor": "sov_admin",
                        "details": {},
                    },
                ]
            }
        )
        self.assertIn("-50 Coin", direct_html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", direct_html)
        self.assertNotIn("<img src=x onerror=alert(1)>", direct_html)
        self.assertIn('>sov_admin</td><td class="cw-pool-audit-nowrap">-</td>', direct_html)


    def test_work_portal_adaptive_theme_tokens_without_hardcoded_inline_colors(self) -> None:
        p = self.portal
        admin = self.fixture.admin()
        worker = self.fixture.worker()
        boot_admin = self._run_event(p.handle_boot, [admin, None, None])
        pool_card = self._transition_value(boot_admin, p.adm_pool_status_html)
        self.assertIn("cw-pool-stats-grid", pool_card)
        self.assertIn("cw-pool-delta-ok", pool_card)
        self.assertNotIn("#34d399", pool_card)
        self.assertNotIn("#f87171", pool_card)
        self.assertNotIn("margin-bottom: 12px;", pool_card)

        audit_html = p._render_admin_work_coin_pool_audit_html(
            {
                "audit_log": [
                    {
                        "timestamp_wib": "2026-12-29T05:00:00+07:00",
                        "event": "ADMIN_MANUAL_ADJUST",
                        "actor": "admin",
                        "details": {"delta_coin": 10, "balance_after_coin": 10, "reason": "<b>cek</b>"},
                    }
                ]
            }
        )
        self.assertIn('class="cw-pool-audit-wrap"', audit_html)
        self.assertIn('class="cw-pool-audit-table"', audit_html)
        self.assertIn('class="cw-pool-audit-nowrap"', audit_html)
        self.assertIn("&lt;b&gt;cek&lt;/b&gt;", audit_html)
        self.assertNotIn("rgba(15,23,42,0.65)", audit_html)
        self.assertNotIn("border-bottom:1px solid rgba(148,163,184", audit_html)

        boot_worker = self._run_event(p.handle_boot, [worker, 1, None])
        slot_note = self._transition_value(boot_worker, p.slot_note_html)
        self.assertIn('class="cw-slot-warn"', slot_note)
        self.assertNotIn("color:#fbbf24", slot_note)

        for css_name in (
            "_POOL_STATS_CSS",
            "_POOL_AUDIT_TABLE_CSS",
            "_SLOT_NOTE_CSS",
            "_SLOT_CABINET_CONTRAST_CSS",
            "_COIN_DIALOG_CSS",
            "_INBOX_CSS",
        ):
            with self.subTest(css=css_name):
                self.assertIn("--ci-", getattr(p, css_name))

    def test_coin_issuance_monitoring_is_read_only_and_counts_gross_credits(self):
        self.fixture.worker()
        admin = self.fixture.admin()
        self.fixture.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Tambah", 9, '<b title="x">'))
        self.fixture.check_ok(self.work.admin_adjust_coin_balance(admin, "alice", "Kurang", 3, "Koreksi"))
        worker = self.fixture.worker()
        self.fixture.check_ok(self.work.claim_quick_job(worker, test_work_v2.JOBS[0]))
        self.wcp.admin_adjust_work_coin_pool(admin, 17, "Modal awal", "test-credit", data_folder=self.data)
        self.wcp.admin_adjust_work_coin_pool(admin, -4, "Koreksi modal", "test-debit", data_folder=self.data)
        store = self.fixture.read(self.fixture.profiles)
        self.work._append_audit(store, {"category": "SHOP_TOPUP", "net_coin": 8})
        self.work._append_audit(store, {"category": "SHOP_TOPUP", "net_coin": 2, "time": "2000-01-01T12:00:00"})
        self.work._append_audit(store, {"category": "SHOP_CASHOUT", "net_coin": -2})
        self.work._append_audit(store, {"category": "Slot Mini", "net_coin": 40})
        self.fixture.write(self.fixture.profiles, store)

        def snapshot():
            return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.data.iterdir() if path.is_file()}

        self.pool_lock_path.unlink()
        baseline = snapshot()
        p = self.portal
        refreshed = p.handle_admin_refresh_monitoring(admin, "filter yang tidak cocok")
        rendered = refreshed[0]
        self.assertIn("Sumber Emisi Coin Non-CB", rendered)
        self.assertIn("Kumulatif tercatat", rendered)
        self.assertIn('<th scope="row">Total tercatat</th><td>60 Coin</td><td>62 Coin</td>', rendered)
        self.assertNotIn('<b title="x">', rendered)
        self.assertEqual(snapshot(), baseline)

        missing_dir = self.data / "missing"
        with patch.object(self.work, "WORK_PROFILES_PATH", str(missing_dir / "work_profiles.json")):
            empty = p.handle_admin_refresh_monitoring(admin, "")[0]
        self.assertIn('<th scope="row">Total tercatat</th><td>0 Coin</td><td>0 Coin</td>', empty)
        self.assertFalse(missing_dir.exists())
        self.assertEqual(snapshot(), baseline)


if __name__ == "__main__":
    unittest.main()
