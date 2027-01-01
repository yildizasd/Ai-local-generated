"""Work economy policy authority, storage, Shop, telemetry, IPC, and web tests."""

import ast
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import uvicorn

import control_plane as control
import control_plane_actions as actions
import control_plane_ipc as ipc
import control_plane_status as status
import control_plane_web as web
import dev_vault
from file_lock import get_process_file_lock
from tests.work_storage_fixture import patch_app_paths, patch_bank_paths


CAPABILITY = "work.economy.policy"
OPERATION = "execute_work_economy_policy"
CONFIRMATION = "UPDATE WORK ECONOMY"
POLICY = {
    "idr_per_coin": 87_653,
    "cashout_fee_pct": 37,
    "min_cashout_coin": 81_731,
    "daily_cap_coin": 7589,
    "daily_cashout_cap_coin": 976_937,
    "topup_spread_pct": 29,
}
POLICY_RANGES = {
    "idr_per_coin": (100, 100_000),
    "cashout_fee_pct": (0, 50),
    "min_cashout_coin": (1, 100_000),
    "daily_cap_coin": (1, 10_000),
    "daily_cashout_cap_coin": (0, 1_000_000),
    "topup_spread_pct": (0, 50),
}


@contextmanager
def loopback_bridge(authority):
    credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
    with socket.socket() as listener:
        listener.bind((ipc.HOST, 0))
        port = listener.getsockname()[1]
        listener.listen()
        app = FastAPI()
        ipc.BridgeServer(authority, credentials, port=port).install(app)
        server = uvicorn.Server(uvicorn.Config(app, http="h11", log_level="critical", access_log=False))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            bridge = ipc.BridgeClient.connect(credentials, port=port, startup_timeout=5)
            try:
                yield bridge
            finally:
                bridge.close()
        finally:
            server.should_exit = True
            worker.join(5)
            if worker.is_alive():
                raise RuntimeError("Loopback IPC server did not exit")


def issue_sovereign(case, authority, call, vault_token):
    session = call("request", {"bundle": control.SOVEREIGN})["request_id"]
    public_id = call("poll", {"request_id": session})["public_id"]
    case.assertTrue(authority.operator_action(vault_token, "approve", public_id))
    grant = call("poll", {"request_id": session})["grant_id"]
    return session, call("redeem", {"grant_id": grant})["token"]


class WorkEconomyPolicyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory(prefix="celeste-work-economy-")))
        self.audit = root / "dev_vault_audit.jsonl"
        self.stage = root / "policy.tmp"
        self.committed = root / "policy.json"
        self.lock_path = root / ".work.lock"
        stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(root), VAULT_PATH=str(root / "dev_vault.enc.json"),
            VAULT_AUDIT_LOG_PATH=str(self.audit), _vault_sessions={},
        ))
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        self.prepare = Mock(side_effect=self.prepare_policy)
        self.after_stage = Mock()
        self.staging_closed = Event()
        self.start_authority()

    def start_authority(self):
        self.authority = control.ControlAuthority(prepare_work_economy_policy=self.prepare)
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token = self.issue()

    def issue(self, bundle=control.SOVEREIGN):
        if bundle == control.SOVEREIGN:
            return issue_sovereign(self, self.authority, self.call, self.vault_token)
        request = self.call("request", {"bundle": bundle})
        session_id = request["request_id"]
        self.assertTrue(self.authority.approve(self.vault_token, session_id, request["pairing_code"]))
        grant = self.call("poll", {"request_id": session_id})["grant_id"]
        return session_id, self.call("redeem", {"grant_id": grant})["token"]

    @contextmanager
    def prepare_policy(self, policy):
        self.staging_closed.clear()
        try:
            with get_process_file_lock(str(self.lock_path)):
                try:
                    self.stage.write_text(json.dumps(policy), encoding="utf-8")
                    self.after_stage()
                    yield True, lambda: os.replace(self.stage, self.committed)
                finally:
                    self.stage.unlink(missing_ok=True)
        finally:
            self.staging_closed.set()

    def body(self, **fields):
        return {
            "token": self.token, "vault_epoch": self.authority.vault_epoch,
            "policy": POLICY.copy(), "confirmation": CONFIRMATION, "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS, **fields,
        }

    def execute(self, **fields):
        return self.call(OPERATION, self.body(**fields))

    def revoke(self):
        self.assertTrue(self.authority.revoke(self.vault_token, self.session_id))

    def audit_events(self):
        entries = (json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines())
        return [entry for entry in entries if entry["details"].get("capability") == CAPABILITY]

    @contextmanager
    def loopback(self):
        self.authority = control.ControlAuthority(prepare_work_economy_policy=self.prepare)
        with loopback_bridge(self.authority) as bridge:
            self.call = bridge.call
            self.session_id, self.token = self.issue()
            yield bridge

    def test_only_sovereign_can_authorize_and_execute(self):
        for bundle in (control.OBSERVER, control.OPERATOR):
            with self.subTest(bundle=bundle):
                _, token = self.issue(bundle)
                fields = {"token": token, "capability": CAPABILITY}
                self.assertEqual(self.call("authorize_action", fields), {"ok": False, "session_active": True})
                self.assertEqual(self.call("check", fields), {"ok": False})
                self.assertEqual(self.execute(token=token), {"ok": False})
        self.prepare.assert_not_called()
        self.assertEqual(self.audit_events(), [])
        fields = {"token": self.token, "capability": CAPABILITY}
        self.assertEqual(self.call("authorize_action", fields), {"ok": True, "vault_epoch": self.authority.vault_epoch})
        self.assertEqual(self.call("check", fields), {"ok": True})
        self.assertTrue(self.execute()["ok"])
        self.prepare.assert_called_once_with(POLICY)
        self.assertEqual(json.loads(self.committed.read_bytes()), POLICY)

    def test_confirmation_is_exact_ascii_and_case_sensitive(self):
        for invalid in (CONFIRMATION.lower(), f" {CONFIRMATION}", f"{CONFIRMATION}\n",
                        "UPDATÉ WORK ECONOMY", "UPDATE WORK ECONOMY\u200b", "", None, True, b"UPDATE WORK ECONOMY"):
            with self.subTest(confirmation=invalid):
                self.assertEqual(self.execute(confirmation=invalid), {"ok": False})
        self.prepare.assert_not_called()
        self.assertEqual(self.audit_events(), [])
        self.assertTrue(self.execute()["ok"])

    def test_ipc_body_requires_exact_fields_and_valid_commit_metadata(self):
        for missing in self.body():
            with self.subTest(missing=missing):
                body = self.body()
                del body[missing]
                self.assertEqual(self.call(OPERATION, body), {"ok": False})
        self.assertEqual(self.execute(capability=CAPABILITY), {"ok": False})
        self.assertEqual(self.execute(vault_epoch=True), {"ok": False})
        self.assertEqual(self.execute(vault_epoch=self.authority.vault_epoch + 1), {"ok": False})
        self.assertEqual(self.execute(idempotency_key="invalid"), {"ok": False})
        for invalid in (1, True, "1", float("nan"), float("inf"),
                        control.monotonic() - 1, control.monotonic() + 60):
            with self.subTest(deadline=invalid):
                self.assertEqual(self.execute(commit_deadline=invalid), {"ok": False})
        self.prepare.assert_not_called()
        self.assertEqual(self.audit_events(), [])

    def test_policy_requires_exact_keys_and_accepts_only_bounded_plain_integers(self):
        for policy in (None, True, [], list(POLICY.items()), "policy", {}, {**POLICY, "starter_coin": 1}):
            with self.subTest(policy=policy):
                self.assertEqual(self.execute(policy=policy), {"ok": False})
        for field, (minimum, maximum) in POLICY_RANGES.items():
            with self.subTest(missing=field):
                policy = POLICY.copy()
                del policy[field]
                self.assertEqual(self.execute(policy=policy), {"ok": False})
            for invalid in (True, False, float(minimum), str(minimum), None, -1, minimum - 1, maximum + 1):
                with self.subTest(field=field, invalid=invalid):
                    self.assertEqual(self.execute(policy={**POLICY, field: invalid}), {"ok": False})
        self.prepare.assert_not_called()
        self.assertEqual(self.audit_events(), [])
        for boundary in (0, 1):
            policy = {field: bounds[boundary] for field, bounds in POLICY_RANGES.items()}
            self.assertTrue(self.execute(policy=policy)["ok"])
            self.assertEqual(json.loads(self.committed.read_bytes()), policy)

    def test_missing_adapter_and_missing_write_fail_closed(self):
        self.authority = control.ControlAuthority()
        self.assertTrue(self.authority.bind_bridge())
        self.call = self.authority.peer_call
        self.session_id, self.token = self.issue()
        with self.assertLogs(control.__name__, "ERROR"):
            reply = self.execute()
        self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))

        @contextmanager
        def missing_write(_policy):
            yield True, None

        self.prepare.side_effect = missing_write
        self.start_authority()
        with self.assertLogs(control.__name__, "ERROR"):
            reply = self.execute()
        self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
        self.assertFalse(self.committed.exists())

    def test_required_audit_failure_prevents_staging_and_redacts_error(self):
        record = dev_vault.record_control_plane_audit

        def fail_start(event, *args):
            if event == "execute_start":
                raise OSError(self.token)
            return record(event, *args)

        with (patch.object(dev_vault, "record_control_plane_audit", side_effect=fail_start),
              self.assertLogs(control.__name__, "ERROR") as log):
            reply = self.execute()
        self.assertEqual((reply["outcome"], reply["reason"]), ("failed", "storage"))
        self.assertNotIn(self.token, repr(reply) + "\n".join(log.output))
        self.prepare.assert_not_called()
        self.assertEqual([event["action"] for event in self.audit_events()], ["CONTROL_EXECUTE"])

    def test_audit_runs_outside_locks_and_live_check_prevents_staging(self):
        record = dev_vault.record_control_plane_audit
        revoke_finished = Event()
        errors = []

        def revoke():
            try:
                self.revoke()
            except Exception as exc:
                errors.append(exc)
            finally:
                revoke_finished.set()

        def revoke_after_start(event, *args):
            record(event, *args)
            if event == "execute_start":
                worker.start()
                if not revoke_finished.wait(2):
                    errors.append(RuntimeError("Initial audit held an authority or Vault lock"))

        worker = Thread(target=revoke, daemon=True)
        with patch.object(dev_vault, "record_control_plane_audit", side_effect=revoke_after_start):
            reply = self.execute()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
        self.prepare.assert_not_called()
        self.assertEqual([event["action"] for event in self.audit_events()],
                         ["CONTROL_EXECUTE_START", "CONTROL_EXECUTE"])

    def test_final_check_discards_staging_after_epoch_revoke_disconnect_or_deadline(self):
        with patch.object(control, "monotonic", return_value=control.monotonic()) as clock:
            for end in ("epoch", "revoke", "disconnect", "deadline"):
                with self.subTest(end=end):
                    self.start_authority()
                    epoch = self.authority.vault_epoch
                    self.after_stage.side_effect = {
                        "epoch": lambda: self.authority.lock_vault(self.vault_token),
                        "revoke": self.revoke,
                        "disconnect": self.authority.mark_bridge_lost,
                        "deadline": lambda: setattr(clock, "return_value", clock.return_value + 1),
                    }[end]
                    reply = self.execute()
                    self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
                    self.assertFalse(self.stage.exists())
                    self.assertFalse(self.committed.exists())
                    if end == "epoch":
                        self.assertEqual(self.authority.vault_epoch, epoch + 1)
                        with dev_vault._vault_lock:
                            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))

    def test_idempotency_replays_canonical_policy_and_conflicts_with_payload_or_pending(self):
        key = uuid4().hex
        pending = []
        self.after_stage.side_effect = lambda: pending.append(self.execute(idempotency_key=key))
        reply = self.execute(idempotency_key=key)
        self.assertTrue(reply["ok"])
        self.assertEqual(pending, [{"ok": False, "reason": "conflict"}])
        self.assertEqual(self.execute(idempotency_key=key, policy=dict(reversed(list(POLICY.items())))), reply)
        self.assertEqual(self.execute(idempotency_key=key, policy={**POLICY, "idr_per_coin": 100}),
                         {"ok": False, "reason": "conflict"})
        execution = self.authority._executions[self.session_id][key]
        digest = sha256(json.dumps(POLICY, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
        self.assertEqual((execution.capability, execution.target_id), (CAPABILITY, digest))
        self.prepare.assert_called_once_with(POLICY)
        self.assertEqual(len(self.audit_events()), 2)
        _, other_token = self.issue()
        self.after_stage.side_effect = None
        other = self.execute(token=other_token, idempotency_key=key, policy={**POLICY, "idr_per_coin": 100})
        self.assertTrue(other["ok"])
        self.assertNotEqual(other["execution_id"], reply["execution_id"])

    def test_idempotency_shares_keys_and_128_entry_budget_with_other_actions(self):
        def freeze(key):
            return self.call("execute_freeze", {
                "token": self.token, "vault_epoch": self.authority.vault_epoch, "capability": control.FREEZE_ENABLE,
                "idempotency_key": key, "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
            })

        freeze_key = uuid4().hex
        self.assertTrue(freeze(freeze_key)["ok"])
        self.assertEqual(self.execute(idempotency_key=freeze_key), {"ok": False, "reason": "conflict"})
        executions = self.authority._executions[self.session_id]
        for _ in range(126):
            key = uuid4().hex
            executions[key] = control.Execution(
                key, "", control.FREEZE_ENABLE, self.authority.vault_epoch, outcome="succeeded",
            )
        policy_key = uuid4().hex
        reply = self.execute(idempotency_key=policy_key)
        self.assertTrue(reply["ok"])
        self.assertEqual(len(executions), 128)
        self.assertEqual(freeze(policy_key), {"ok": False, "reason": "conflict"})
        self.assertEqual(self.execute(), {"ok": False, "reason": "limit"})
        self.assertEqual(self.execute(idempotency_key=policy_key), reply)
        self.prepare.assert_called_once_with(POLICY)

    def test_audit_allows_only_execution_with_server_uuid_and_redacted_details(self):
        key = uuid4().hex
        reply = self.execute(idempotency_key=key)
        execution_id = reply["execution_id"]
        self.assertEqual(UUID(execution_id).version, 4)
        self.assertNotEqual(execution_id, key)
        entries = self.audit_events()
        for entry, (action, outcome) in zip(entries, (
            ("CONTROL_EXECUTE_START", "started"), ("CONTROL_EXECUTE", "succeeded"),
        ), strict=True):
            self.assertEqual(entry["action"], action)
            self.assertEqual(entry["target"], "Control Plane")
            self.assertEqual(entry["details"], {
                "outcome": outcome, "capability": CAPABILITY, "correlation_id": execution_id,
            })
        raw = self.audit.read_text(encoding="utf-8")
        for private in (self.token, self.vault_token, key, CONFIRMATION, *POLICY):
            self.assertNotIn(private, raw)
        for event, outcomes in dev_vault._CONTROL_AUDIT_OUTCOMES.items():
            if event not in ("execute_start", "execute"):
                with self.subTest(event=event), self.assertRaises(ValueError):
                    dev_vault.record_control_plane_audit(event, outcomes[0], CAPABILITY, uuid4())
        with self.assertRaises(ValueError):
            dev_vault.record_control_plane_audit("execute", "succeeded", CAPABILITY, UUID(int=0))

    def test_dev_vault_ast_preserves_import_isolation(self):
        tree = ast.parse(Path(dev_vault.__file__).read_text(encoding="utf-8"))
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        modules.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
        roots = {name.partition(".")[0] for name in modules if name}
        forbidden = {"auth", "bank_service", "billing", "settings_store", "credit_system", "generator", "ui",
                     "bank_portal", "work_portal", "work_service", "shop_service", "main", "vault"}
        self.assertFalse(roots & forbidden)
        self.assertFalse(any(name.startswith("control_plane") for name in roots))

    def test_websocket_loopback_clamps_deadline_and_replies_after_adapter_exit(self):
        sign = ipc.sign_frame
        remaining, adapter_closed = [], []

        def trace(credentials, kind, op, seq, nonce, body):
            if op == OPERATION:
                if kind == "request":
                    remaining.append(body["commit_deadline"] - ipc.monotonic())
                if kind == "reply":
                    adapter_closed.append(self.staging_closed.is_set())
            return sign(credentials, kind, op, seq, nonce, body)

        with patch.object(ipc, "sign_frame", side_effect=trace), self.loopback() as bridge:
            self.assertTrue(bridge.allows(self.token, CAPABILITY))
            access = bridge.call("authorize_action", {"token": self.token, "capability": CAPABILITY})
            self.assertEqual(access, {"ok": True, "vault_epoch": self.authority.vault_epoch})
            for timeout in (ipc.TIMEOUT, 0.75):
                bridge._timeout = timeout
                reply = bridge.execute_work_economy_policy(**self.body(
                    vault_epoch=access["vault_epoch"], commit_deadline=ipc.monotonic() + 60,
                ))
                self.assertTrue(reply["ok"])
        for duration, ceiling in zip(remaining, (1.0, 0.75), strict=True):
            self.assertTrue(0 < duration <= ceiling)
        self.assertEqual(adapter_closed, [True, True])
        self.assertEqual(json.loads(self.committed.read_bytes()), POLICY)

    def test_websocket_disconnect_during_staging_prevents_commit(self):
        staged, resume, disconnected = Event(), Event(), Event()

        def pause_after_staging():
            staged.set()
            self.assertTrue(resume.wait(5))

        self.after_stage.side_effect = pause_after_staging
        with self.loopback() as bridge:
            mark_bridge_lost = self.authority.mark_bridge_lost

            def mark_disconnected():
                mark_bridge_lost()
                disconnected.set()

            with (patch.object(self.authority, "mark_bridge_lost", side_effect=mark_disconnected),
                  ThreadPoolExecutor(max_workers=1) as pool):
                result = pool.submit(bridge.execute_work_economy_policy, **self.body())
                try:
                    self.assertTrue(staged.wait(5))
                    bridge.close()
                    self.assertTrue(disconnected.wait(5))
                finally:
                    resume.set()
                with self.assertRaises(ipc.BridgeUnavailable):
                    result.result(timeout=5)
                self.assertTrue(self.staging_closed.wait(5))
        self.assertFalse(self.stage.exists())
        self.assertFalse(self.committed.exists())


class WorkEconomyPolicyAdapterTests(unittest.TestCase):
    def setUp(self):
        import work_service

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-work-policy-")))
        self.stack.enter_context(patch_app_paths(self.root))
        self.config_path = self.root / "work_economy_v2.json"
        self.config_path.write_bytes(Path(work_service.WORK_ECONOMY_CONFIG_PATH).read_bytes())
        self.override = self.root / "work_economy_overrides.json"
        self.profiles = self.root / "work_profiles.json"
        self.ledger = self.root / "bank_ledger.json"
        self.work = work_service
        self.stack.enter_context(patch.multiple(
            work_service, DATA_FOLDER=str(self.root), WORK_PROFILES_PATH=str(self.profiles),
            WORK_ECONOMY_CONFIG_PATH=self.config_path, WORK_USERS_PATH=str(self.root / "work_users.json"),
            WORK_SESSIONS_PATH=str(self.root / "work_sessions.json"),
            WORK_SETTINGS_PATH=str(self.root / "work_settings.json"),
            _sync_to_dev_vault=Mock(),
        ))
        self.stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), WORK_PROFILES_PATH=str(self.profiles),
            VAULT_PATH=str(self.root / "dev_vault.enc.json"), _vault_sessions={},
            VAULT_AUDIT_LOG_PATH=str(self.root / "dev_vault_audit.jsonl"),
        ))
        self.stack.enter_context(patch.multiple(status, DATA_FOLDER=self.root, WORK_ECONOMY_CONFIG_PATH=self.config_path))
        self.base_policy = {
            "idr_per_coin": 1000, "cashout_fee_pct": 10, "min_cashout_coin": 100,
            "daily_cap_coin": 50, "daily_cashout_cap_coin": 0, "topup_spread_pct": 0,
        }

    def ok(self, result):
        self.assertTrue(result[0], result[1])
        return result[2] if len(result) > 2 else None

    def update_policy(self, **changes):
        with actions.prepare_work_economy_policy({**self.base_policy, **changes}) as (found, write):
            self.assertTrue(found)
            write()

    def read_json(self, path):
        return json.loads(path.read_bytes())

    def write_json(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def shop_session(self):
        import bank_service as bank
        import shop_service as shop

        self.stack.enter_context(patch_bank_paths(bank, self.root))
        password = "synthetic policy wallet"
        self.ok(bank.setup_first_bank_admin("bank_admin", password, password))
        bank_token = self.ok(bank.register_bank_customer("private-worker", password, password))
        self.ok(bank.deposit_wallet(bank_token, 400_000))
        self.ok(bank.create_demo_card(bank_token))
        card = self.ok(bank.get_revealed_card_details(bank_token))
        token = self.ok(self.work.login_worker_with_card(card["card_number_raw"], card["expiry"], card["cvv"]))
        return shop, token

    def open_vault(self):
        with dev_vault._vault_lock:
            return dev_vault._create_vault_session_unlocked(token_bytes(64))

    def body(self, token, authority):
        return {
            "token": token, "vault_epoch": authority.vault_epoch, "policy": dict(self.base_policy),
            "confirmation": CONFIRMATION, "idempotency_key": uuid4().hex,
            "commit_deadline": control.monotonic() + control.ACTION_COMMIT_SECONDS,
        }

    def test_defaults_and_ram_cache_follow_atomic_replacement(self):
        active = self.work.get_active_work_economy_config
        with patch.object(self.work.json, "load", wraps=json.load) as load:
            fallback = active()
            self.assertEqual({key: fallback[key] for key in self.base_policy}, self.base_policy)
            self.assertEqual((fallback["policy_version"], fallback["updated_at"]), (0, None))
            self.assertEqual(active(), fallback)
            self.assertEqual(load.call_count, 1)

            self.update_policy(daily_cap_coin=41)
            self.assertEqual((active()["policy_version"], active()["daily_cap_coin"]), (1, 41))
            self.assertEqual(load.call_count, 2)

            first = self.override.stat()
            replacement = self.root / "external-override.tmp"
            document = {**self.read_json(self.override), "policy_version": 2, "daily_cap_coin": 42}
            self.write_json(replacement, document)
            os.utime(replacement, ns=(first.st_atime_ns, first.st_mtime_ns))
            os.replace(replacement, self.override)
            second = self.override.stat()
            self.assertEqual(second.st_mtime_ns, first.st_mtime_ns)
            self.assertNotEqual(second.st_size, first.st_size)
            self.assertEqual((active()["policy_version"], active()["daily_cap_coin"]), (2, 42))

            self.write_json(replacement, {**document, "policy_version": 3, "daily_cap_coin": 43})
            os.utime(replacement, ns=(second.st_atime_ns, second.st_mtime_ns + 2_000_000_000))
            os.replace(replacement, self.override)
            self.assertEqual(self.override.stat().st_size, second.st_size)
            self.assertEqual((active()["policy_version"], active()["daily_cap_coin"]), (3, 43))
            self.assertEqual(load.call_count, 4)
            self.override.unlink()
            self.assertEqual(active(), fallback)

    def test_topup_rounds_spread_up_and_rejects_old_quotes_even_if_price_matches(self):
        shop, token = self.shop_session()
        self.update_policy(idr_per_coin=101, topup_spread_pct=1)
        quote = self.ok(shop.preview_shop(token, "topup", 101))
        self.assertEqual(quote.policy_version, 1)
        self.assertEqual((quote.terms["coin"], quote.terms["fee_rp"], quote.terms["net_rp"]), (1, 2, 103))
        before = self.ledger.read_bytes(), self.profiles.read_bytes()
        self.update_policy(idr_per_coin=101, topup_spread_pct=1, daily_cap_coin=1)
        self.assertEqual(shop.confirm_shop(token, quote, 101), (False, shop.SHOP_POLICY_ERROR, None))
        self.assertEqual((self.ledger.read_bytes(), self.profiles.read_bytes()), before)
        new_quote = self.ok(shop.preview_shop(token, "topup", 101))
        self.assertEqual(new_quote.policy_version, 2)
        self.assertEqual(new_quote.terms, quote.terms)
        receipt = self.ok(shop.confirm_shop(token, new_quote, 101))
        self.assertEqual((receipt["balance_rp"], receipt["celeste_coin"]), (399_897, 26))
        self.assertEqual(receipt["history"][0]["bank_delta_rp"], -103)

        self.ok(self.work.claim_quick_job(token, "review_prompt"))
        result = self.work.submit_curate_answer(token, "A")
        self.assertFalse(result[0])
        self.assertIn("Plafon hadiah harian", result[1])

    def test_daily_cashout_uses_account_counter_checks_at_commit_and_resets(self):
        shop, token = self.shop_session()
        topup = self.ok(shop.preview_shop(token, "topup", 250_000))
        self.ok(shop.confirm_shop(token, topup, 250_000))
        today = datetime(2026, 12, 26, 23, 59)
        with patch.object(shop, "datetime", wraps=datetime) as clock:
            clock.now.return_value = today
            self.update_policy(min_cashout_coin=1)
            unrestricted = self.ok(shop.preview_shop(token, "cashout", 25))
            self.ok(shop.confirm_shop(token, unrestricted, 25))

            self.update_policy(min_cashout_coin=1, daily_cashout_cap_coin=100)
            first = self.ok(shop.preview_shop(token, "cashout", 75))
            second = self.ok(shop.preview_shop(token, "cashout", 20))
            self.ok(shop.confirm_shop(token, first, 75))
            self.ok(shop.confirm_shop(token, first, 75))
            self.assertEqual(shop.confirm_shop(token, second, 20), (False, shop.SHOP_CASHOUT_CAP_ERROR, None))
            self.assertEqual(shop.preview_shop(token, "cashout", 1), (False, shop.SHOP_CASHOUT_CAP_ERROR, None))
            account = self.read_json(self.ledger)["accounts"]["private-worker"]
            self.assertEqual(account["shop_daily_cashout"], {"date": "2026-12-26", "coin": 100})

            clock.now.return_value = today + timedelta(minutes=2)
            self.ok(shop.confirm_shop(token, second, 20))
            account = self.read_json(self.ledger)["accounts"]["private-worker"]
            self.assertEqual(account["shop_daily_cashout"], {"date": "2026-12-27", "coin": 20})

    def test_telemetry_is_read_only_and_returns_only_aggregates(self):
        self.update_policy(idr_per_coin=1200)
        document = self.read_json(self.override)
        self.write_json(self.override, {**document, "private_metadata": "WRKS-raw"})
        self.write_json(self.profiles, {"profiles": {
            "private-worker": {"celeste_coin": 60, "token": "WRKS-raw", "account_number": "9999-PRIVATE"},
            "other-worker": {"celeste_coin": 40, "suspended": True},
        }})
        self.write_json(self.ledger, {"treasury": {"balance_rp": 90_000, "mutations": ["private-mutation"]},
                                     "accounts": {"private-worker": {"number": "9999-PRIVATE"}}})
        journal = self.root / ".shop_transaction.json"
        journal.write_text("unreadable pending snapshots", encoding="utf-8")
        paths = (self.config_path, self.override, self.profiles, self.ledger, journal)
        original = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
        with (patch.object(Path, "open", autospec=True, side_effect=Path.open) as open_path,
              patch.object(self.work, "_load_profiles_unlocked", side_effect=AssertionError),
              patch.object(self.work, "recover_shop_journal", side_effect=AssertionError)):
            result = status.collect_work_economy_status()
        self.assertEqual({call.args[0] for call in open_path.call_args_list}, set(paths) - {journal})
        self.assertEqual(result, {
            "policy": {**self.base_policy, "idr_per_coin": 1200}, "policy_version": 1,
            "updated_at": document["updated_at"], "total_coin_supply": 100, "estimated_liability_rp": 120_000,
            "treasury_balance_rp": 90_000, "coverage_ratio_pct": 75.0, "risk_level": "Moderat",
        })
        self.assertEqual({path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}, original)
        self.assertEqual({path.name for path in self.root.iterdir()}, {*original, ".work.lock"})

        self.override.unlink()
        self.assertEqual(status.collect_work_economy_status()["policy"], self.base_policy)
        for cash, risk in ((100_000, "Rendah"), (74_999, "Tinggi"), (49_999, "Kritis")):
            self.write_json(self.ledger, {"treasury": {"balance_rp": cash}})
            self.assertEqual(status.collect_work_economy_status()["risk_level"], risk)
        self.write_json(self.profiles, {"profiles": {}})
        self.assertIsNone(status.collect_work_economy_status()["coverage_ratio_pct"])
        self.ledger.unlink()
        self.assertIsNone(status.collect_work_economy_status())

    def test_adapter_backs_up_previous_bytes_and_vault_revoke_discards_staging(self):
        self.update_policy()
        initial = self.override.read_bytes()
        self.assertEqual(list(self.root.glob("*.bak")), [])
        self.update_policy(daily_cap_coin=45)
        [backup] = self.root.glob("work_economy_overrides.json.pre-policy-*.bak")
        self.assertEqual(backup.read_bytes(), initial)
        current = self.override.read_bytes()
        document = self.read_json(self.override)
        self.assertEqual((document["version"], document["policy_version"], document["updated_by"]), (1, 2, "Control Plane"))
        self.assertEqual(datetime.fromisoformat(document["updated_at"]).utcoffset(), timedelta(0))

        vault_token = self.open_vault()

        @contextmanager
        def revoke_after_staging(policy):
            with actions.prepare_work_economy_policy(policy) as prepared:
                [stage] = self.root.glob(f"{self.override.name}.{os.getpid()}.*.tmp")
                self.assertEqual(self.read_json(stage)["policy_version"], 3)
                self.assertEqual(self.override.read_bytes(), current)
                self.assertTrue(authority.revoke(vault_token, session))
                yield prepared

        authority = control.ControlAuthority(prepare_work_economy_policy=revoke_after_staging)
        self.assertTrue(authority.bind_bridge())
        session, token = issue_sovereign(self, authority, authority.peer_call, vault_token)
        reply = authority.peer_call(OPERATION, self.body(token, authority))
        self.assertEqual((reply["outcome"], reply["reason"]), ("rejected", "denied"))
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        self.assertEqual(list(self.root.glob("*.bak")), [backup])
        self.assertEqual(self.override.read_bytes(), current)

    def test_websocket_reply_follows_work_lock_release(self):
        class Authority(actions.WorkEconomyPolicyRequests, control.ControlAuthority):
            pass

        authority = Authority()
        vault_token = self.open_vault()
        sign = ipc.sign_frame
        events = []

        @contextmanager
        def trace_lock(path):
            name = Path(path).name
            with get_process_file_lock(path):
                events.append(("acquire", name))
                yield
            events.append(("release", name))

        def trace_frame(credentials, kind, op, seq, nonce, body):
            if kind == "reply" and op == OPERATION:
                events.append(("reply", op))
            return sign(credentials, kind, op, seq, nonce, body)

        with (patch.object(actions, "get_process_file_lock", side_effect=trace_lock),
              patch.object(ipc, "sign_frame", side_effect=trace_frame), loopback_bridge(authority) as bridge):
            _, token = issue_sovereign(self, authority, bridge.call, vault_token)
            reply = bridge.execute_work_economy_policy(**self.body(token, authority))
        self.assertEqual(reply["outcome"], "succeeded")
        self.assertEqual(events, [("acquire", ".work.lock"), ("release", ".work.lock"), ("reply", OPERATION)])
        self.assertEqual(self.read_json(self.override)["policy_version"], 1)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_vault_wires_policy_mixin_and_adapter(self):
        path = Path(__file__).resolve().parents[1] / "vault.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        factory = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == "create_paired_vault_app")
        imported = {alias.name for node in factory.body if isinstance(node, ast.ImportFrom)
                    and node.module == "control_plane_actions" for alias in node.names}
        self.assertTrue({"WorkEconomyPolicyRequests", "prepare_work_economy_policy"} <= imported)
        paired = next(node for node in factory.body if isinstance(node, ast.ClassDef)
                      and node.name == "PairedVaultAuthority")
        self.assertIn("WorkEconomyPolicyRequests", [base.id for base in paired.bases])
        constructor = next(node for node in ast.walk(factory) if isinstance(node, ast.Call)
                           and isinstance(node.func, ast.Name) and node.func.id == paired.name)
        keywords = {keyword.arg: keyword.value for keyword in constructor.keywords}
        self.assertEqual(keywords["prepare_work_economy_policy"].id, "prepare_work_economy_policy")


class WorkEconomyPolicyWebTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory(prefix="celeste-work-economy-web-")))
        self.profiles = self.root / "work_profiles.json"
        self.profiles.write_text(json.dumps({"profiles": {"private-worker": {"celeste_coin": 100}}}))
        self.ledger = self.root / "bank_ledger.json"
        self.ledger.write_text(json.dumps({"treasury": {"balance_rp": 90_000}}))
        self.override = self.root / "work_economy_overrides.json"
        self.stack.enter_context(patch.multiple(
            dev_vault, DATA_FOLDER=str(self.root), WORK_PROFILES_PATH=str(self.profiles),
            VAULT_PATH=str(self.root / "dev_vault.enc.json"), _vault_sessions={},
            VAULT_AUDIT_LOG_PATH=str(self.root / "dev_vault_audit.jsonl"),
        ))
        self.stack.enter_context(patch.object(status, "DATA_FOLDER", self.root))
        self.collect = self.stack.enter_context(
            patch.object(web, "collect_work_economy_status", wraps=status.collect_work_economy_status)
        )
        self.after_stage = Mock()
        self.authority = control.ControlAuthority(prepare_work_economy_policy=self.prepare)
        self.assertTrue(self.authority.bind_bridge())
        self.credentials = ipc.BridgeCredentials(token_bytes(32), token_hex(16), token_hex(16))
        self.bridge = ipc.BridgeClient(self.credentials, None, None, 2)
        self.bridge.call = Mock(side_effect=self.authority.peer_call)
        with dev_vault._vault_lock:
            self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
        self.session_id, self.token = issue_sovereign(self, self.authority, self.bridge.call, self.vault_token)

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

    @contextmanager
    def prepare(self, policy):
        with actions.prepare_work_economy_policy(policy) as staged:
            self.after_stage()
            yield staged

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

    def form(self, *, token=None, purpose="work-economy"):
        return {
            **{name: str(value) for name, value in POLICY.items()},
            "csrf": web._nonce(self.gateway.key, token or self.token, purpose),
            "idempotency_key": uuid4().hex,
            "confirmation": CONFIRMATION,
        }

    def post(self, form, **headers):
        return self.browser.post(web.WORK_ECONOMY_PATH, data=form, headers={"Origin": self.origin, **headers})

    def assert_denied(self, response, expected=403, *, clear=False, middleware=False):
        self.assertEqual(response.status_code, expected)
        if middleware:
            self.assertEqual(response.text, "Akses ditolak.")
        else:
            self.assertEqual(response.json(), {"detail": "Akses ditolak."})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", response.headers["content-security-policy"])
        if clear:
            for attribute in (web.SESSION_COOKIE, "Max-Age=0", "Secure", "HttpOnly", "SameSite=strict"):
                self.assertIn(attribute, response.headers["set-cookie"])
        else:
            self.assertNotIn("set-cookie", response.headers)

    def test_denies_other_bundles_and_invalid_cookies(self):
        for token in (None, "", "invalid", token_hex(21) + "a"):
            with self.subTest(token=token):
                self.set_session(token)
                self.assert_denied(self.post(self.form(token=token)), clear=True)
        for bundle in (control.OBSERVER, control.OPERATOR):
            with self.subTest(bundle=bundle):
                token = self.issue(bundle)
                self.set_session(token)
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                for element in ("tab-system", "work-economy-policy", "work-economy-guide", "work-economy-details"):
                    self.assertNotIn(f'id="{element}"', page.text)
                self.assert_denied(self.post(self.form(token=token)))
        self.collect.assert_not_called()
        self.after_stage.assert_not_called()

    def test_validates_host_origin_and_csrf_scope(self):
        form = self.form()
        self.bridge.call.reset_mock()
        self.assert_denied(self.post(form, Host="wrong.localhost:7860"), middleware=True)
        self.assert_denied(self.post(form, Origin="http://wrong.localhost:7860"), middleware=True)
        self.assert_denied(self.browser.post(web.WORK_ECONOMY_PATH, data=form), middleware=True)
        for other_form in (self.form(purpose="execute"), self.form(purpose="freeze-work"),
                           self.form(token="a" * 43), {**form, "csrf": "0" * 64}):
            self.assert_denied(self.post(other_form))
        self.bridge.call.assert_not_called()

    def test_validates_all_integer_ranges_and_typed_confirmation(self):
        form = self.form()
        for field, (minimum, maximum) in POLICY_RANGES.items():
            for value in (str(minimum - 1), str(maximum + 1), "1.0", "1e2", "True", "١٠٠", ""):
                with self.subTest(field=field, value=value):
                    self.assert_denied(self.post({**form, field: value}), 400)
            self.assert_denied(self.post({name: value for name, value in form.items() if name != field}), 400)
        for word in (CONFIRMATION.lower(), CONFIRMATION + " ", " UPDATE WORK ECONOMY", ""):
            self.assert_denied(self.post({**form, "confirmation": word}), 400)
        self.assert_denied(self.post({**form, "idempotency_key": "invalid"}), 400)
        self.assert_denied(self.post({**form, "extra": "1"}))
        self.after_stage.assert_not_called()

    def test_sovereign_dashboard_update_replay_and_conflict(self):
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.collect.assert_called_once_with()
        grid, sessions, economy = (page.text.index(marker) for marker in
                                   ('class="freeze-grid"', 'id="work-admin-sessions"', 'id="work-economy-policy"'))
        self.assertLess(grid, sessions)
        self.assertLess(sessions, economy)
        for part in ('data-coin-supply="100"', "Rp 100.000", "Rp 90.000", "90,00%", "Moderat",
                     'data-liability-after>Rp 100.000', "sebelum → sesudah", 'id="work-economy-details"',
                     'pattern="UPDATE WORK ECONOMY"', '<code>ShopQuote</code>'):
            self.assertIn(part, page.text)
        script = re.search(r"<script>(.*?)</script>", page.text, re.S)[1]
        script_hash = b64encode(sha256(script.encode()).digest()).decode("ascii")
        csp = page.headers["content-security-policy"]
        self.assertIn(f"'sha256-{script_hash}'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("private-worker", page.text[economy:])
        form_html = re.search(r'<form[^>]+id="work-economy-form".*?</form>', page.text, re.S)[0]
        form = dict(re.findall(r'name="(csrf|idempotency_key)" value="([^"]+)"', form_html))
        form.update({name: str(value) for name, value in POLICY.items()}, confirmation=CONFIRMATION)
        saved = self.post(form)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["outcome"], "succeeded")
        self.assertEqual(self.post(form).json(), saved.json())
        self.assert_denied(self.post({**form, "idr_per_coin": "100"}), 409)
        document = json.loads(self.override.read_bytes())
        self.assertEqual(document["policy_version"], 1)
        self.assertEqual({name: document[name] for name in POLICY}, POLICY)

        summary = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assertEqual(summary.status_code, 200)
        self.assertIn('name="idr_per_coin" type="number" inputmode="numeric" min="100" max="100000" '
                      'step="1" value="87653"', summary.text)
        self.assertIn("Rp 8.765.300", summary.text)
        self.assertIn("Kritis", summary.text)
        self.assertEqual(self.browser.get(web.STATUS_SUMMARY_PATH).status_code, 200)
        self.assertEqual(self.collect.call_count, 2)

    def test_unavailable_and_live_check_after_telemetry(self):
        self.ledger.unlink()
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        panel = re.search(r'<article[^>]+id="work-economy-policy".*?</article>', page.text, re.S)[0]
        self.assertIn("Tidak tersedia.", panel)
        self.assertNotIn("work-economy-form", panel)
        self.assertNotIn("work-economy-guide", panel)

        def revoke_after_read():
            self.assertTrue(self.authority.revoke(self.vault_token, self.session_id))
            return {"private": "never release this snapshot"}

        self.collect.side_effect = revoke_after_read
        response = self.browser.get(web.STATUS_SUMMARY_PATH, headers={"Accept": "text/html"})
        self.assert_denied(response, clear=True)

    def test_work_economy_guide_panel_is_sovereign_only_read_only_and_csp_valid(self):
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        panel_pos = page.text.index('id="panel-system"')
        split_pos = page.text.index('class="work-economy-split"')
        guide_pos = page.text.index('id="work-economy-guide"')
        self.assertLess(panel_pos, split_pos)
        self.assertLess(split_pos, guide_pos)

        guide_match = re.search(r'<aside[^>]+id="work-economy-guide".*?</aside>', page.text[panel_pos:], re.S)
        self.assertIsNotNone(guide_match)
        guide_html = guide_match[0]
        for forbidden in ("<button", "<form", "<input", "<select", "onclick=", "onchange="):
            self.assertNotIn(forbidden, guide_html.lower())

        for expected in (
            "Panduan &amp; Saran Ideal",
            "data-guide-coverage-after>90,00%",
            "data-guide-coverage-delta",
            "+0,00%",
            "data-guide-risk-after>Moderat",
            "Defisit −Rp 10.000",
            "data-sim-topup-user>−Rp 100.000",
            "data-sim-topup-kas>+Rp 100.000",
            "data-sim-topup-gross>100rb",
            "data-sim-topup-spread>0",
            "data-sim-cashout-user>+Rp 90.000",
            "data-sim-cashout-kas>−Rp 90.000",
            "data-sim-cashout-fee>+10rb",
            "guide-matrix",
            "12–18%",
            "15–30",
            "100–150",
            "Rawan",
            "Perketat",
            "Ideal",
            "guide-impact-bar",
            "Saran referensi (bukan aturan wajib)",
            "data-guide-impact-label1>Liabilitas",
            "data-guide-impact-label2>Cakupan",
            "Tidak ada efek windfall",
        ):
            self.assertIn(expected, guide_html)

        kurs_row = re.search(r'<tr data-matrix-row="idr_per_coin".*?</tr>', guide_html, re.S)
        self.assertIsNotNone(kurs_row)
        self.assertIn('class="guide-status-chip status-ideal" data-matrix-status>Stabil</span>', kurs_row[0])

        for css_rule in (
            ".work-economy-preview strong { white-space: nowrap; }",
            ".guide-kpi-val > span, .guide-kpi-val > strong, .guide-delta, .guide-surplus { white-space: nowrap; }",
            ".guide-flow-track > span, .guide-flow-track strong { white-space: nowrap; }",
            ".guide-matrix td[data-matrix-current] { white-space: nowrap; overflow-wrap: normal; }",
        ):
            self.assertIn(css_rule, page.text)

        for left_expected in (
            "economy-gauge-svg",
            "data-gauge-before",
            "data-gauge-after",
            "data-gauge-overlap",
            ">Sama</span>",
            'r="7.4"',
            'r="3.8"',
            "data-economy-chips",
            "Kurang Kas: −Rp 10.000",
            "Tanpa Rem Harian",
            "Fee Masuk Kas: 10%",
            "Spread Top-up: 0%",
        ):
            self.assertIn(left_expected, page.text[panel_pos:guide_pos])

        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        csp = page.headers["content-security-policy"]
        script = re.search(r"<script>(.*?)</script>", page.text, re.S)[1]
        script_hash = b64encode(sha256(script.encode()).digest()).decode("ascii")
        self.assertIn(f"'sha256-{script_hash}'", csp)
        self.assertIn("frame-ancestors 'none'", csp)

        self.ledger.unlink()
        unavailable = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(unavailable.status_code, 200)
        self.assertNotIn('id="work-economy-guide"', unavailable.text)

    def test_work_economy_kurs_status_and_overlap_across_risk_levels(self):
        for risk in ("Rendah", "Moderat", "Tinggi", "Kritis"):
            self.assertEqual(web._work_economy_param_status("idr_per_coin", 1000, 1000, risk),
                             ("Stabil", "status-ideal"))
            self.assertEqual(web._work_economy_param_status("idr_per_coin", 900, 1000, risk),
                             ("Turun", "status-tighten"))
            expected_up = ("Rawan", "status-risky") if risk in ("Tinggi", "Kritis") else ("Waspada", "status-tighten")
            self.assertEqual(web._work_economy_param_status("idr_per_coin", 1100, 1000, risk), expected_up)

        for treasury, expected_risk, expected_mode in (
            (120_000, "Rendah", "Normal · Rendah"),
            (90_000, "Moderat", "Ketat · Moderat"),
            (60_000, "Tinggi", "Ketat · Tinggi"),
            (40_000, "Kritis", "Ketat · Kritis"),
        ):
            with self.subTest(risk=expected_risk):
                self.ledger.write_text(json.dumps({"treasury": {"balance_rp": treasury}}))
                page = self.browser.get(web.CONTROL_PATH)
                self.assertEqual(page.status_code, 200)
                guide_html = re.search(r'<aside[^>]+id="work-economy-guide".*?</aside>', page.text, re.S)[0]
                self.assertIn(f"data-guide-ref-mode>{expected_mode}", guide_html)
                kurs_row = re.search(r'<tr data-matrix-row="idr_per_coin".*?</tr>', guide_html, re.S)[0]
                self.assertIn('class="guide-status-chip status-ideal" data-matrix-status>Stabil</span>', kurs_row)
                self.assertIn("Tidak ada efek windfall", guide_html)

        self.profiles.write_text(json.dumps({"profiles": {}}))
        page = self.browser.get(web.CONTROL_PATH)
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-gauge-overlap hidden>Sama</span>', page.text)
        self.assertEqual(page.text.count('visibility="hidden"'), 2)

    def test_session_vault_and_ipc_loss_after_staging_clear_cookie(self):
        def drop_ipc():
            self.authority.mark_bridge_lost()

        for loss in ("session", "vault", "ipc"):
            with self.subTest(loss=loss):
                if loss == "session":
                    self.after_stage.side_effect = lambda: self.authority.revoke(self.vault_token, self.session_id)
                elif loss == "vault":
                    self.after_stage.side_effect = lambda: self.authority.lock_vault(self.vault_token)
                else:
                    self.after_stage.side_effect = drop_ipc

                def call(operation, body):
                    result = self.authority.peer_call(operation, body)
                    if loss == "ipc" and operation == OPERATION:
                        raise ipc.BridgeUnavailable()
                    return result

                self.bridge.call.side_effect = call
                self.set_session(self.token)
                self.assert_denied(self.post(self.form()), clear=True)
                self.after_stage.assert_called()
                self.after_stage.reset_mock()
                self.assertFalse(self.override.exists())
                self.assertEqual(list(self.root.glob("*.tmp")), [])
                if loss == "session":
                    self.session_id, self.token = issue_sovereign(
                        self, self.authority, self.bridge.call, self.vault_token,
                    )
                elif loss == "vault":
                    with dev_vault._vault_lock:
                        self.vault_token = dev_vault._create_vault_session_unlocked(token_bytes(64))
                    self.session_id, self.token = issue_sovereign(
                        self, self.authority, self.bridge.call, self.vault_token,
                    )

    def test_work_economy_policy_backup_pruning(self):
        for step in range(11):
            policy = {**POLICY, "daily_cap_coin": POLICY["daily_cap_coin"] + step}
            with self.prepare(policy) as (ok, write):
                self.assertTrue(ok)
                write()
        backups = list(self.root.glob("work_economy_overrides.json.pre-policy-*.bak"))
        self.assertEqual(len(backups), actions._WORK_ECONOMY_POLICY_BACKUP_KEEP)


if __name__ == "__main__":
    unittest.main()
