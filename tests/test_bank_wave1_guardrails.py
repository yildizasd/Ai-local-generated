"""Tests for Wave 1 economy fixes and treasury guardrails (/bank)."""

from contextlib import ExitStack
import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bank_admin_features
import bank_priority_features
import bank_service
import config


def _iter_block_components(root):
    """Yield every Gradio component inside `root` (including nested containers)."""
    stack = [root]
    seen = set()
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        for child in getattr(node, "children", ()) or ():
            stack.append(child)


class BankWave1GuardrailsTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-wave1-")))
        self.users_dir = self.root / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)
        self.users_path = self.root / "bank_users.json"
        self.sessions_path = self.root / "bank_sessions.json"
        self.secret_path = self.root / ".bank_browser_secret"
        self.ledger_path = self.root / "bank_ledger.json"
        self.key_path = self.root / ".billing_card_key"

        stack.enter_context(patch.multiple(
            config,
            DATA_FOLDER=str(self.root),
            USERS_FOLDER=str(self.users_dir),
        ))
        stack.enter_context(patch.multiple(
            bank_service,
            DATA_FOLDER=str(self.root),
            BANK_USERS_PATH=str(self.users_path),
            BANK_SESSIONS_PATH=str(self.sessions_path),
            BANK_SECRET_PATH=str(self.secret_path),
            BANK_LEDGER_PATH=str(self.ledger_path),
            BILLING_KEY_PATH=str(self.key_path),
        ))
        stack.enter_context(patch.object(bank_service, "_sync_to_dev_vault", return_value=None))
        bank_service.set_control_plane_client(None)

        ok, msg, self.admin_token = bank_service.setup_first_bank_admin(
            "bank_admin", "AdminPass123!", "AdminPass123!", display_name="Admin Bank",
        )
        self.assertTrue(ok, msg)
        ok, msg, self.reg_token = bank_service.register_bank_customer(
            "reg_user", "UserPass123!", "UserPass123!", display_name="Regular User",
        )
        self.assertTrue(ok, msg)
        ok, msg, self.prio_token = bank_service.register_bank_customer(
            "prio_user", "UserPass123!", "UserPass123!", display_name="Priority User",
        )
        self.assertTrue(ok, msg)

        ok, msg = bank_service.deposit_wallet(self.reg_token, 100_000, "Seed regular")
        self.assertTrue(ok, msg)
        ok, msg = bank_service.deposit_wallet(self.prio_token, 100_000_000, "Seed priority")
        self.assertTrue(ok, msg)
        ok, msg, _last4 = bank_service.create_demo_card(self.prio_token, "PRIORITY USER")
        self.assertTrue(ok, msg)
        prio_card = self._read_ledger()["accounts"]["prio_user"]["card"]
        self.prio_card_fp = bank_service._card_fingerprint(prio_card)
        snap = bank_service.get_bank_snapshot("prio_user", is_token=False)
        self.assertEqual(snap["tier"]["tier_id"], "priority")

    def _read_ledger(self) -> dict:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    def test_market_simulation_day_blocked_for_customers_and_allowed_for_admin(self):
        before_bytes = self.ledger_path.read_bytes()

        # Backend rejects empty token, invalid token, Regular, and Priority customers generically.
        for bad_token in ("", "invalid-token", self.reg_token, self.prio_token):
            for reset in (False, True):
                with self.subTest(token=bad_token[:7], reset=reset):
                    ok, msg, payload = bank_priority_features.advance_market_simulation_day(
                        bad_token, step_days=5, reset=reset, target_identifier="prio_user",
                    )
                    self.assertFalse(ok)
                    self.assertEqual(msg, "Akses ditolak.")
                    self.assertEqual(payload, {"allowed": False, "reason": "Akses ditolak."})

        self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

        # Customer read endpoint does not expose market_day_offset.
        ok, msg, rep = bank_priority_features.get_investment_portfolio_report(self.prio_token)
        self.assertTrue(ok, msg)
        self.assertNotIn("market_day_offset", rep)

        # Invalid step_days rejected cleanly for admin.
        for bad_step in (0, -1, 31, True, False, 1.5, "abc"):
            with self.subTest(bad_step=bad_step):
                ok, _msg, payload = bank_priority_features.advance_market_simulation_day(
                    self.admin_token, step_days=bad_step, reset=False, target_identifier="prio_user",
                )
                self.assertFalse(ok)
                self.assertEqual(payload.get("allowed"), False)

        # Admin advances specific target by +3 days and audit log records it.
        ok, msg, res = bank_priority_features.advance_market_simulation_day(
            self.admin_token, step_days=3, reset=False, target_identifier="prio_user",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res["market_day_offset"], 3)
        self.assertEqual(res["target_username"], "prio_user")
        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["prio_user"]["investment_portfolio"]["market_day_offset"], 3)
        self.assertEqual(ledger["accounts"]["reg_user"].get("investment_portfolio", {}).get("market_day_offset", 0), 0)
        self.assertEqual(ledger["admin_audit_log"][0]["action"], "MARKET_SIM_ADVANCE")
        self.assertEqual(ledger["admin_audit_log"][0]["target_username"], "prio_user")
        self.assertEqual(ledger["admin_audit_log"][0]["mode"], "DEMO_SIM")

        # Audit formatter displays readable labels for the new actions & mode.
        rows = bank_admin_features.format_override_log_rows(ledger["admin_audit_log"])
        self.assertEqual(rows[0][3], "Simulasi Hari Pasar (+)")
        self.assertEqual(rows[0][6], "Simulasi Demo")

        # Admin resets specific target back to 0.
        ok, msg, res = bank_priority_features.advance_market_simulation_day(
            self.admin_token, reset=True, target_identifier="prio_user",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res["market_day_offset"], 0)
        self.assertEqual(
            self._read_ledger()["accounts"]["prio_user"]["investment_portfolio"]["market_day_offset"], 0,
        )

        # Admin global advance (__ALL__ / None) updates all customer accounts.
        ok, msg, res = bank_priority_features.advance_market_simulation_day(
            self.admin_token, step_days=2, reset=False, target_identifier="__ALL__",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res["scope"], "all")
        self.assertEqual(res["affected_accounts"], 2)
        self.assertEqual(res["market_day_offset"], 2)
        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["prio_user"]["investment_portfolio"]["market_day_offset"], 2)
        self.assertEqual(ledger["accounts"]["reg_user"]["investment_portfolio"]["market_day_offset"], 2)
        self.assertEqual(ledger["admin_audit_log"][0]["target_username"], "ALL_CUSTOMERS")

        # Admin global reset returns all customer accounts to 0.
        ok, msg, res = bank_priority_features.advance_market_simulation_day(
            self.admin_token, reset=True, target_identifier=None,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res["market_day_offset"], 0)
        ledger = self._read_ledger()
        self.assertEqual(ledger["accounts"]["prio_user"]["investment_portfolio"]["market_day_offset"], 0)
        self.assertEqual(ledger["accounts"]["reg_user"]["investment_portfolio"]["market_day_offset"], 0)
        self.assertEqual(ledger["admin_audit_log"][0]["action"], "MARKET_SIM_RESET")

        # Admin rejecting bank_admin or nonexistent target safely.
        for bad_target in ("bank_admin", "nonexistent_user"):
            ok, _msg, _payload = bank_priority_features.advance_market_simulation_day(
                self.admin_token, step_days=1, reset=False, target_identifier=bad_target,
            )
            self.assertFalse(ok)

    def test_market_simulation_ui_removed_from_customer_and_present_in_admin(self):
        with patch.dict(sys.modules):
            for name in ("bank_portal", "bank_premium_features", "bank_priority_features", "bank_admin_features"):
                sys.modules.pop(name, None)
            portal = importlib.import_module("bank_portal")
            prio_mod = sys.modules["bank_priority_features"]

            # Customer summary HTML does not mention Hari simulasi or market_day_offset.
            ok, msg, rep = prio_mod.get_investment_portfolio_report(self.prio_token)
            self.assertTrue(ok, msg)
            inv_html = portal._render_inv_summary_html(rep)
            self.assertNotIn("Hari simulasi", inv_html)
            self.assertNotIn("market_day_offset", inv_html)
            self.assertIn("Tanggal referensi pasar", inv_html)

            # Customer handler removed; admin handler rejects non-admin generically.
            self.assertFalse(hasattr(portal, "handle_inv_simulate_day"))
            before_bytes = self.ledger_path.read_bytes()
            with patch.object(portal.gr, "Warning"):
                for tok in (self.reg_token, self.prio_token):
                    status_html, *_ = portal.handle_admin_market_simulate_day(tok, "prio_user", step_days=2, reset=False)
                    self.assertIn("Akses ditolak.", status_html)
            self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

            # Inspect UI component trees directly by role container.
            all_components = list(_iter_block_components(portal.bank_demo))
            customer_root = next(
                c for c in all_components
                if getattr(c, "elem_id", None) is None and any(
                    getattr(ch, "label", None) == "Priority Lounge"
                    for ch in _iter_block_components(c)
                ) and not any(
                    getattr(ch, "label", None) == "Otoritas Bank"
                    for ch in _iter_block_components(c)
                )
            )
            admin_root = next(
                c for c in all_components
                if any(
                    getattr(ch, "label", None) == "Otoritas Bank"
                    for ch in _iter_block_components(c)
                ) and not any(
                    getattr(ch, "label", None) == "Priority Lounge"
                    for ch in _iter_block_components(c)
                )
            )
            customer_values = {str(getattr(c, "value", "")) for c in _iter_block_components(customer_root)}
            admin_values = {str(getattr(c, "value", "")) for c in _iter_block_components(admin_root)}

            for val in customer_values:
                self.assertNotIn("Simulasikan Hari Pasar", val)
                self.assertNotIn("Reset Hari Pasar", val)
                self.assertNotIn("Reset Hari Ini", val)
                self.assertNotIn("+N Hari (Kustom)", val)
                self.assertNotIn("+1 Hari", val)
                self.assertNotIn("+7 Hari", val)

            for val in admin_values:
                self.assertNotIn("time-travelhanya", val)

            self.assertIn("+1 Hari", admin_values)
            self.assertIn("+7 Hari", admin_values)
            self.assertIn("+N Hari (Kustom)", admin_values)
            self.assertIn("Reset Hari Ini", admin_values)

    def test_admin_market_overview_and_monitor_ui_guardrails(self):
        before_bytes = self.ledger_path.read_bytes()

        # Backend read endpoint rejects empty, invalid, Regular, and Priority tokens generically.
        for bad_token in ("", "invalid-token", self.reg_token, self.prio_token):
            with self.subTest(token=bad_token[:7]):
                ok, msg, payload = bank_priority_features.get_admin_market_overview(
                    bad_token, target_identifier="prio_user",
                )
                self.assertFalse(ok)
                self.assertEqual(msg, "Akses ditolak.")
                self.assertEqual(payload, {"allowed": False, "reason": "Akses ditolak."})
        self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

        # Admin read endpoint returns market overview for all 4 instruments with 14d sparkline & no private holdings.
        ok, msg, overview = bank_priority_features.get_admin_market_overview(
            self.admin_token, target_identifier="__ALL__",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(overview["market_day_offset"], 0)
        self.assertEqual(overview["scope"], "all")
        self.assertFalse(overview["mixed_offsets"])
        self.assertEqual([ins["code"] for ins in overview["instruments"]], ["RDPU", "SBN", "EQ_BLUE", "GOLD"])
        for ins in overview["instruments"]:
            self.assertIn("nav_rp", ins)
            self.assertIn("prev_nav_rp", ins)
            self.assertIn("delta_rp", ins)
            self.assertEqual(ins["delta_rp"], ins["nav_rp"] - ins["prev_nav_rp"])
            self.assertEqual(ins["daily_change_rp"], ins["delta_rp"])
            self.assertIn("daily_change_pct", ins)
            self.assertIn(ins["direction"], ("up", "down", "flat"))
            hist = ins.get("history_14d")
            self.assertIsInstance(hist, list)
            self.assertEqual(len(hist), 14)
            self.assertEqual(hist[-1]["date"], overview["effective_date"])
            self.assertEqual(hist[-1]["nav_rp"], ins["nav_rp"])
            self.assertEqual(hist[-2]["nav_rp"], ins["prev_nav_rp"])
            nav_vals = [pt["nav_rp"] for pt in hist]
            self.assertEqual(ins["low_14d_rp"], min(nav_vals))
            self.assertEqual(ins["high_14d_rp"], max(nav_vals))
            self.assertIn("pct_14d", ins)
            for private_key in ("units", "cost_basis_rp", "market_value_rp", "unrealized_pl_rp"):
                self.assertNotIn(private_key, ins)
        self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

        # Verify delta_rp consistency across offsets including offset=65 (SBN rounding case).
        from datetime import date as _date
        with patch.object(bank_priority_features, "date") as mock_date:
            mock_date.today.return_value = _date(2026, 12, 26)
            mock_date.fromisoformat.side_effect = _date.fromisoformat
            mock_date.side_effect = lambda *args, **kwargs: _date(*args, **kwargs)
            ok, msg, _ = bank_priority_features.advance_market_simulation_day(
                self.admin_token, step_days=30, reset=False, target_identifier="prio_user",
            )
            self.assertTrue(ok, msg)
            ok, msg, _ = bank_priority_features.advance_market_simulation_day(
                self.admin_token, step_days=30, reset=False, target_identifier="prio_user",
            )
            self.assertTrue(ok, msg)
            ok, msg, _ = bank_priority_features.advance_market_simulation_day(
                self.admin_token, step_days=5, reset=False, target_identifier="prio_user",
            )
            self.assertTrue(ok, msg)
            ok, msg, ov65 = bank_priority_features.get_admin_market_overview(
                self.admin_token, target_identifier="prio_user", as_of=_date(2026, 12, 26),
            )
            self.assertTrue(ok, msg)
            self.assertEqual(ov65["market_day_offset"], 65)
            for ins in ov65["instruments"]:
                self.assertEqual(ins["delta_rp"], ins["nav_rp"] - ins["prev_nav_rp"])
                self.assertEqual(len(ins["history_14d"]), 14)
            ok, msg, _ = bank_priority_features.advance_market_simulation_day(
                self.admin_token, reset=True, target_identifier="__ALL__",
            )
            self.assertTrue(ok, msg)

        # Specific target +1 day creates mixed_offsets globally and renders cleanly without private holdings.
        ok, msg, _ = bank_priority_features.advance_market_simulation_day(
            self.admin_token, step_days=1, reset=False, target_identifier="prio_user",
        )
        self.assertTrue(ok, msg)
        ok, msg, prio_ov = bank_priority_features.get_admin_market_overview(
            self.admin_token, target_identifier="prio_user",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(prio_ov["market_day_offset"], 1)
        self.assertFalse(prio_ov["mixed_offsets"])
        for ins in prio_ov["instruments"]:
            self.assertEqual(ins["delta_rp"], ins["nav_rp"] - ins["prev_nav_rp"])

        ok, msg, all_ov = bank_priority_features.get_admin_market_overview(
            self.admin_token, target_identifier="__ALL__",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(all_ov["market_day_offset"], 1)
        self.assertTrue(all_ov["mixed_offsets"])
        self.assertEqual(all_ov["distinct_offsets"], [0, 1])

        monitor_html = bank_admin_features.render_admin_market_monitor_html(all_ov)
        self.assertIn(all_ov["base_date"], monitor_html)
        self.assertIn(all_ov["effective_date"], monitor_html)
        self.assertIn("Offset +1h", monitor_html)
        self.assertIn("Offset Beragam", monitor_html)
        self.assertIn("Admin Only", monitor_html)
        self.assertIn("Audit Aktif", monitor_html)
        self.assertEqual(monitor_html.count("<svg"), 4)
        self.assertEqual(monitor_html.count("<polyline"), 4)
        self.assertGreaterEqual(monitor_html.count("<circle"), 4)
        self.assertIn("white-space: nowrap", monitor_html)
        self.assertIn("Rp\u00a0", monitor_html)
        self.assertNotIn("time-travelhanya", monitor_html)
        for code in ("RDPU", "SBN", "EQ_BLUE", "GOLD"):
            self.assertIn(code, monitor_html)
        for private_txt in ("Unit:", "Unrealized P/L", "Modal:"):
            self.assertNotIn(private_txt, monitor_html)

        # Verify XSS escaping in scope_label.
        xss_ov = dict(prio_ov, scope_label="<script>alert(1)</script>")
        xss_html = bank_admin_features.render_admin_market_monitor_html(xss_ov)
        self.assertNotIn("<script>alert(1)</script>", xss_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", xss_html)

        # Advance global +7 days and reset back to 0.
        ok, msg, res7 = bank_priority_features.advance_market_simulation_day(
            self.admin_token, step_days=7, reset=False, target_identifier="__ALL__",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(res7["market_day_offset"], 8)
        ok, msg, reset_res = bank_priority_features.advance_market_simulation_day(
            self.admin_token, reset=True, target_identifier="__ALL__",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(reset_res["market_day_offset"], 0)

        # Verify portal AUTH_OUTPUT_COUNT and Admin/non-Admin handler behavior.
        with patch.dict(sys.modules):
            for name in ("bank_portal", "bank_premium_features", "bank_priority_features", "bank_admin_features"):
                sys.modules.pop(name, None)
            portal = importlib.import_module("bank_portal")

            self.assertEqual(portal.AUTH_OUTPUT_COUNT, 71)
            self.assertEqual(len(portal._build_dashboard_tuple("", self.admin_token)), 71)
            self.assertEqual(len(portal._build_logout_tuple()), 71)

            # Non-admin denied across all market monitor/control handlers.
            before_bytes = self.ledger_path.read_bytes()
            with patch.object(portal.gr, "Warning"):
                for tok in (self.reg_token, self.prio_token):
                    _dd_upd, non_admin_html = portal.handle_admin_market_sim_load(tok, "__ALL__")
                    self.assertEqual(non_admin_html, "")
                    self.assertEqual(portal.handle_admin_market_target_change(tok, "prio_user"), "")
                    status_html, *_ = portal.handle_admin_market_simulate_day(tok, "prio_user", step_days=1, reset=False)
                    self.assertIn("Akses ditolak.", status_html)
            self.assertEqual(self.ledger_path.read_bytes(), before_bytes)

            # Admin handlers update monitor HTML for +1, +7, and reset.
            with patch.object(portal.gr, "Info"), patch.object(portal.gr, "Warning"):
                _dd_upd, load_html = portal.handle_admin_market_sim_load(self.admin_token, "__ALL__")
                self.assertIn("Offset 0h", load_html)

                st1, _adm1, _acc1, _dd1, mon1 = portal.handle_admin_market_simulate_day(
                    self.admin_token, "__ALL__", step_days=1, reset=False,
                )
                self.assertIn("Berhasil", st1)
                self.assertIn("Offset +1h", mon1)

                st7, _adm7, _acc7, _dd7, mon7 = portal.handle_admin_market_simulate_day(
                    self.admin_token, "__ALL__", step_days=7, reset=False,
                )
                self.assertIn("Berhasil", st7)
                self.assertIn("Offset +8h", mon7)

                tgt_html = portal.handle_admin_market_target_change(self.admin_token, "prio_user")
                self.assertIn("Offset +8h", tgt_html)
                self.assertIn("prio_user", tgt_html)

                st0, _adm0, _acc0, _dd0, mon0 = portal.handle_admin_market_simulate_day(
                    self.admin_token, "__ALL__", step_days=1, reset=True,
                )
                self.assertIn("Berhasil", st0)
                self.assertIn("Offset 0h", mon0)

    def test_legacy_work_and_slot_functions_fail_closed_without_locks_or_mutations(self):
        before_bytes = self.ledger_path.read_bytes()
        before_ledger = self._read_ledger()

        with (
            patch.object(bank_service._bank_lock, "__enter__", side_effect=AssertionError("lock must not be acquired")),
            patch.object(bank_service, "_load_ledger_unlocked", side_effect=AssertionError("ledger must not load")),
        ):
            ok, msg = bank_service.claim_work_job(self.prio_token, "review_prompt")
            self.assertFalse(ok)
            self.assertEqual(msg, bank_service.LEGACY_WORK_ENDPOINT_DISABLED_MSG)

            ok, msg, bal = bank_service.gateway_credit_work_reward(
                "prio_user", self.prio_card_fp, 50_000, "REWARD", "legacy reward",
            )
            self.assertFalse(ok)
            self.assertEqual(msg, bank_service.LEGACY_WORK_ENDPOINT_DISABLED_MSG)
            self.assertIsNone(bal)

            ok, msg, bal = bank_service.gateway_execute_slot_wager(
                "prio_user", self.prio_card_fp, 10_000, 100_000, "legacy bet", "legacy win",
            )
            self.assertFalse(ok)
            self.assertEqual(msg, bank_service.LEGACY_WORK_ENDPOINT_DISABLED_MSG)
            self.assertIsNone(bal)

        self.assertEqual(self.ledger_path.read_bytes(), before_bytes)
        after_ledger = self._read_ledger()
        self.assertEqual(
            after_ledger["accounts"]["prio_user"]["balance_rp"],
            before_ledger["accounts"]["prio_user"]["balance_rp"],
        )
        self.assertEqual(after_ledger["treasury"]["balance_rp"], before_ledger["treasury"]["balance_rp"])

        # Metadata WORK_JOBS must remain available for /work v2.
        self.assertIsInstance(bank_service.WORK_JOBS, list)
        self.assertGreater(len(bank_service.WORK_JOBS), 0)


if __name__ == "__main__":
    unittest.main()
