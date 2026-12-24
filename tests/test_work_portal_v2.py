"""Exercise the Work UI against isolated v2 state and actual Gradio callbacks."""
import asyncio
import base64
import importlib
import inspect
import json
import sys
import unittest
from unittest.mock import patch

import gradio
from gradio.state_holder import SessionState

import test_work_v2


class WorkPortalV2Tests(unittest.TestCase):
    def setUp(self):
        fixture = test_work_v2.WorkV2Tests("test_config_strict_without_fallback_on_corruption")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture = fixture
        self.work = fixture.work
        sys.modules["config"].ENABLE_LAN = False
        sys.modules.pop("work_portal", None)
        self.portal = importlib.import_module("work_portal")
        self.state = SessionState(self.portal.work_demo)

    def output(self, components, result, component):
        self.assertEqual(len(components), len(result))
        return result[components.index(component)]

    def transition_value(self, result, component):
        return self.output(self.portal.transition_outputs, result, component)

    def run_event(self, handler, inputs):
        demo = self.portal.work_demo
        event = next(fn for fn in demo.fns.values() if fn.fn is handler)
        response = asyncio.run(demo.process_api(event, inputs, state=self.state))
        self.assertEqual(len(response["data"]), len(event.outputs))
        return response["data"]

    def snapshot(self, token):
        return self.fixture.check_ok(self.work.get_worker_snapshot(token))

    def test_transition_structure_for_locked_worker_and_admin(self):
        p = self.portal
        worker = self.fixture.worker()
        admin = self.fixture.admin()
        _, ctx, _ = self.work.resolve_work_session(admin)
        transitions = (
            (p._build_locked_tuple(), "", True, False, False),
            (p._build_worker_tuple(worker), worker, False, True, False),
            (p._build_admin_tuple(admin, ctx), admin, False, False, True),
        )
        self.assertEqual(len({component._id for component in p.transition_outputs}), p.TRANSITION_OUTPUT_COUNT)
        for result, token, locked, is_worker, is_admin in transitions:
            with self.subTest(locked=locked, worker=is_worker, admin=is_admin):
                for component, expected in (
                    (p.work_auth_view, locked), (p.work_app_view, not locked),
                    (p.work_worker_view, is_worker), (p.work_admin_view, is_admin),
                ):
                    self.assertEqual(self.transition_value(result, component)["visible"], expected)
                self.assertEqual(self.transition_value(result, p.work_session_browser_state), token)
                self.assertEqual(self.transition_value(result, p.work_session_state), token)
                self.assertIsNone(self.transition_value(result, p.curate_choice_radio)["value"])
                self.assertIsNone(self.transition_value(result, p.adm_edit_multi_dd)["value"])
                self.assertEqual(bool(self.transition_value(result, p.work_stats_html)), is_worker)
                self.assertEqual(bool(self.transition_value(result, p.work_admin_stats_html)), is_admin)
                self.assertIsInstance(self.transition_value(result, p.work_admin_audit_table), list)

    def test_every_protected_admin_handler_rejects_worker_and_guest(self):
        p = self.portal
        worker = self.fixture.worker()
        handlers = {
            name: func for name, func in vars(p).items()
            if name.startswith("handle_admin_") and callable(func)
            and name not in {"handle_admin_login", "handle_admin_setup"}
        }
        handlers.update({f"preset_{key}": p._make_rng_preset_handler(key) for key in self.work.SLOT_RNG_PRESETS})
        self.assertTrue({"handle_admin_select_multi_pkg", "handle_admin_preview_visual", "handle_admin_preview_rtp"} <= handlers.keys())
        with patch.object(p, "get_work_settings", side_effect=AssertionError("Read settings before authorizing")):
            for name, handler in handlers.items():
                params = list(inspect.signature(handler).parameters.values())[1:]
                required = [None for param in params if param.default is param.empty and param.kind == param.POSITIONAL_OR_KEYWORD]
                for token in ("", worker):
                    with self.subTest(handler=name, worker=bool(token)):
                        with self.assertRaisesRegex(gradio.Error, "Akses Admin Work Hub"):
                            handler(token, *required)

    def test_package_crud_and_worker_spin_after_reordering(self):
        p = self.portal
        worker, admin = self.fixture.worker(), self.fixture.admin()
        p.handle_admin_add_multi(admin, 3, 7)
        packages = self.work.get_work_settings()["slot_multi_packages"]
        added = next(pkg for pkg in packages if pkg["count"] == 3)
        package_id = added["id"]
        self.fixture.check_ok(self.work.update_work_settings(admin, {"slot_multi_packages": list(reversed(packages))}))
        self.assertEqual(p.handle_admin_select_multi_pkg(admin, package_id), (3, 7, True))
        changed = p.handle_admin_update_multi(admin, package_id, 4, 9, True)
        self.assertEqual(changed[2]["value"], package_id)
        self.assertEqual(changed[-3:], (4, 9, True))
        self.assertEqual(p.handle_admin_select_multi_pkg(admin, "pkg_1"), (5, 5, True))
        with patch.object(self.work, "_draw_slot_round", return_value=("miss", [0, 4, 9])):
            result = p._make_spin_handler(True)(worker, 2, package_id, p.MULTI_EXEC_AUTO)
        self.assertIn('data-multi-exec="auto"', result[-2])
        self.assertIn("-9 Coin", result[-2])
        self.assertEqual(self.snapshot(worker)["celeste_coin"], 16)
        deleted = p.handle_admin_del_multi(admin, package_id)
        self.assertIsNone(deleted[2]["value"])
        self.assertEqual(deleted[-3:], (None, None, True))
        self.assertIsNone(p.handle_slot_choice(worker, 2, package_id)[1]["value"])
        self.assertEqual([pkg["id"] for pkg in self.work.get_work_settings()["slot_multi_packages"]], ["pkg_2", "pkg_1"])

    def test_boot_clears_migrated_browser_session(self):
        p = self.portal
        self.fixture.legacy()
        responses = self.run_event(p.handle_boot, ["WRKS-old", "Rp 5.000", "old-package"])
        self.assertEqual(self.transition_value(responses, p.work_session_browser_state), "")
        self.assertEqual(self.state[p.work_session_state._id], "")
        self.assertTrue(self.transition_value(responses, p.work_auth_view)["visible"])
        self.assertIn("masuk kembali", self.transition_value(responses, p.work_auth_status_md))
        self.assertNotIn("WRKS-old", self.fixture.read(self.fixture.sessions)["sessions"])
        self.assertTrue(any(
            "localStorage.removeItem" in (fn.js or "") and "celeste_work_session_v1" in fn.js
            for fn in p.work_demo.fns.values()
        ))

    def test_gradio_refresh_handles_stale_values_and_preserves_valid_ones(self):
        p = self.portal
        worker = self.fixture.worker()
        responses = self.run_event(p.handle_boot, [worker, 2, "pkg_1"])
        self.assertEqual(self.transition_value(responses, p.slot_bet_radio)["value"], 2)
        self.assertEqual(self.transition_value(responses, p.slot_multi_dropdown)["value"], "pkg_1")
        admin = self.fixture.admin()
        p.handle_admin_del_bet(admin, 2)
        p.handle_admin_del_multi(admin, "pkg_1")
        updates = self.run_event(p.handle_slot_choice, [None, 2, "pkg_1"])
        self.assertIsNone(updates[0]["value"])
        self.assertIsNone(updates[1]["value"])
        self.assertFalse(updates[2]["interactive"])
        self.assertFalse(updates[3]["interactive"])
        responses = self.run_event(p.handle_boot, [worker, 1, "pkg_2"])
        self.assertEqual(self.transition_value(responses, p.slot_bet_radio)["value"], 1)
        self.assertEqual(self.transition_value(responses, p.slot_multi_dropdown)["value"], "pkg_2")
        for radio in (p.curate_choice_radio, p.quiz_choice_radio):
            update = self.transition_value(responses, radio)
            self.assertEqual([choice[1] for choice in update["choices"]], ["A", "B", "C", "D"])
            self.assertIsNone(update["value"])

    def test_smoke_mounted_work_config_and_both_views(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        p = self.portal
        app = gradio.mount_gradio_app(FastAPI(), p.work_demo, path="/work")
        with TestClient(app) as client:
            self.assertEqual(client.get("/work/").status_code, 200)
            res = client.get("/work/config")
        self.assertEqual(res.status_code, 200)
        labels = {component["props"].get("label") for component in res.json()["components"]}
        for title in ("Slot Mini", "Profil & Riwayat", "Ekonomi Misi & Event", "Visual & Branding", "Monitoring Pekerja & Audit"):
            self.assertIn(title, labels)
        self.assertNotIn("Mode Putaran", labels)
        worker = self.run_event(p.handle_boot, [self.fixture.worker(), None, None])
        self.assertIn("0/50 Coin", self.transition_value(worker, p.work_stats_html))
        self.assertIn("Saldo Celeste Coin", self.transition_value(worker, p.work_stats_html))
        admin = self.run_event(p.handle_boot, [self.fixture.admin(), None, None])
        self.assertIn("Total Saldo Coin", self.transition_value(admin, p.work_admin_stats_html))
        self.assertIn("85%–90%", self.transition_value(admin, p.adm_rtp_html))
        self.assertIn("PRATINJAU KABINET", self.transition_value(admin, p.adm_slot_preview_html))

    def test_zero_coin_worker_can_earn_coin_and_unlock_slot(self):
        p = self.portal
        token = self.fixture.worker()
        store = self.fixture.read(self.fixture.profiles)
        store["profiles"]["alice"]["celeste_coin"] = 0
        self.fixture.write(self.fixture.profiles, store)
        boot = p.handle_boot(token, 1)
        self.assertFalse(self.transition_value(boot, p.slot_spin_btn)["interactive"])
        self.assertIn("Selesaikan Tugas Cepat", self.transition_value(boot, p.slot_note_html))
        job = p._make_quick_job_handler("review_prompt")(token, 1, None)
        updates = job[:-1]
        self.assertTrue(self.output(p.worker_outputs, updates, p.slot_spin_btn)["interactive"])
        self.assertIn("Sisa kuota 3/4", self.output(p.worker_outputs, updates, p.quick_summary_html))
        self.assertIn('data-cw-seconds="15"', self.output(p.worker_outputs, updates, p.quick_summary_html))
        self.assertIn("Biaya 0 Coin", self.output(p.worker_outputs, updates, p.quick_summary_html))
        self.assertIn("1/50 Coin", self.output(p.worker_outputs, updates, p.work_stats_html))

    def test_mission_choices_require_selection_and_show_skip_budget(self):
        p = self.portal
        token = self.fixture.worker()
        self.state[p.work_session_state._id] = token
        with patch.object(self.work.secrets, "randbelow", return_value=0):
            curate = self.work._build_curate_challenge()
            quiz = self.work._build_quiz_challenge()
        self.assertEqual(curate["correct_label"], "D")
        self.assertEqual(quiz["correct_label"], "D")
        self.assertEqual(len({option["text"] for option in curate["options"]}), 4)
        for handler in (p.handle_curate_submit, p.handle_quiz_submit):
            result = handler(token, None, None, None)
            self.assertIn("Pilih satu jawaban", result[-1])
            stale = self.run_event(handler, [None, 9999, "usang", "Z"])
            self.assertIsNone(self.output(p.worker_outputs, stale[:-1], p.curate_choice_radio)["value"])
            self.assertIsNone(self.output(p.worker_outputs, stale[:-1], p.quiz_choice_radio)["value"])
        self.assertEqual(self.snapshot(token)["daily"]["reward_coin"], 0)
        result = p.handle_curate_refresh(token, None, None)
        self.assertIn("Sisa lewati 1/2", self.output(p.worker_outputs, result[:-1], p.curate_brief_html))
        self.assertIsNone(self.output(p.worker_outputs, result[:-1], p.curate_choice_radio)["value"])

    def test_batch_png_and_escaped_fallback_with_live_status(self):
        token = self.fixture.worker()
        p = self.portal
        snap = self.snapshot(token)
        challenge = self.fixture.profile()["active_challenges"]["batch"]
        rendered = p._render_batch_html(snap)
        self.assertIn("Sisa kuota 2/2", rendered)
        self.assertIn("Jeda minimum 5 detik", rendered)
        self.assertIn("Cooldown percobaan 2 detik", rendered)
        if self.work.Image is not None:
            encoded = snap["batch_challenge"]["code_png_b64"]
            self.assertTrue(base64.b64decode(encoded).startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertNotIn(challenge["code"], json.dumps(snap))
            self.assertIn("data:image/png;base64,", rendered)
        with patch.object(self.work, "Image", None):
            fallback = self.work._public_batch({**challenge, "code": "<synthetic>"})
        html = p._render_batch_html({**snap, "batch_challenge": fallback})
        self.assertIn("&lt;synthetic&gt;", html)
        self.assertNotIn("<synthetic>", html)

    def test_admin_economy_rtp_and_monitoring(self):
        p = self.portal
        worker, admin = self.fixture.worker(), self.fixture.admin()
        econ = p.handle_admin_save_econ(admin, "Pengumuman", 1, 5, 4, 5, 35, 30, 35)
        for amount in (4, 20, 16, 10, 50):
            self.assertIn(f"{amount} Coin", econ[-1])
        rejected = p.handle_admin_save_econ(admin, "Di luar plafon", 1, 6, 4, 5, 35, 30, 35)
        self.assertIn("melebihi plafon", rejected[0])
        rejected = p.handle_admin_save_econ(admin, "Pecahan", 1.5, 5, 4, 5, 35, 30, 35)
        self.assertIn("bilangan bulat", rejected[0])
        self.assertIn("berhasil", p.handle_admin_save_econ(admin, "Pengumuman", 1, 4, 5, 5, 35, 30, 35)[0])
        self.assertEqual(self.snapshot(worker)["tab_rules"]["kuis_kreatif"]["reward_coin"], 5)

        for key in self.work.SLOT_RNG_PRESETS:
            values = p._make_rng_preset_handler(key)(admin)
            self.assertIn("RTP memenuhi batas 85%–90%", values[-1])
        fair = p._make_rng_preset_handler("fair")(admin)
        invalid = p.handle_admin_save_slot_logic(admin, False, "", 0, *fair[1:-1], 0, 0)
        self.assertIn("RTP di luar batas", invalid[-1])
        self.assertEqual(self.work.get_work_settings()["slot_bet_mega_mult"], fair[0])

        self.fixture.check_ok(self.work.claim_quick_job(worker, "review_prompt"))
        result = p.handle_admin_refresh_monitoring(admin, "", "usang")
        self.assertIsNone(result[2]["value"])
        self.assertIn("26 Coin", result[1][0])
        self.assertIn("1/50 Coin", result[1][0])
        self.assertFalse(p.work_admin_audit_table.interactive)
        self.assertIn("DITANGGUHKAN", p.handle_admin_suspend(admin, "alice", "Uji", "")[1][0][-1])
        self.assertEqual(p.handle_admin_unsuspend(admin, "alice", "")[1][0][-1], "AKTIF")
