import asyncio
import gzip
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

import gradio as gr
from gradio.state_holder import SessionState

from account_dropdown import AccountDropdown, account_choices_update
import vault_backup as codec


ROOT = Path(__file__).resolve().parents[1]
MASTER = "test master password"
BACKUP_PASSWORD = "separate archive password"
EXPORT = "/vault/api/backup/export"
PREVIEW = "/vault/api/backup/restore/preview"
RESTORE = "/vault/api/backup/restore/execute"
CONFIRM = {"X-Vault-Confirm-Restore": "true"}


def set_vault_paths(vault, folder):
    vault.VAULT_PATH = str(folder / "dev_vault.enc.json")
    vault.VAULT_INBOX_PATH = str(folder / "dev_vault_inbox.enc.json")
    vault.VAULT_INBOX_PUBKEY_PATH = str(folder / "dev_vault_inbox.pub.json")
    vault.VAULT_INBOX_KEY_PATH = str(folder / ".dev_vault_inbox.key")
    vault.VAULT_AUDIT_LOG_PATH = str(folder / "dev_vault_audit.jsonl")


class VaultBackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Use the real FastAPI routes, middleware and Vault backend with isolated data.
        # The other portals initialize services at import time, so stub their UI mounts.
        config = SimpleNamespace(DATA_FOLDER="", USERS_FOLDER="", ENABLE_LAN=False, SERVER_PORT=7860)
        demo = SimpleNamespace(queue=lambda: None)
        stubs = {
            "config": config,
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=""),
            "bank_service": SimpleNamespace(gateway_get_tax_info=lambda: {}),
            "ui": SimpleNamespace(demo=demo),
            "work_portal": SimpleNamespace(work_demo=demo, WORK_JS=""),
        }
        vault_spec = importlib.util.spec_from_file_location("dev_vault", ROOT / "dev_vault.py")
        cls.vault = importlib.util.module_from_spec(vault_spec)
        stubs["dev_vault"] = cls.vault
        with patch.dict(sys.modules, stubs):
            vault_spec.loader.exec_module(cls.vault)
            import vault as vault_ui

            cls.vault_ui = vault_ui
            main_spec = importlib.util.spec_from_file_location("vault_test_main", ROOT / "main.py")
            main = importlib.util.module_from_spec(main_spec)
            with patch("gradio.mount_gradio_app", side_effect=lambda app, *_args, **_kwargs: app):
                main_spec.loader.exec_module(main)
                cls.app = main.app
        cls.main = main

    def setUp(self):
        limiter_patch = patch.object(self.main, "_vault_backup_attempts", self.main._VaultBackupAttemptLimit())
        limiter_patch.start()
        self.addCleanup(limiter_patch.stop)
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.folder = self.base / "vault"
        self.switch(self.folder)
        self.client = TestClient(self.app, client=("127.0.0.1", 8080))
        self.addCleanup(self.client.close)

    def switch(self, folder):
        self.vault._vault_sessions.clear()
        set_vault_paths(self.vault, folder)

    def initialize(self, master=MASTER):
        ok, message, token, recovery = self.vault.initialize_vault(master, master)
        self.assertTrue(ok, message)
        return token, recovery

    def export(self, token=None, master=None):
        body = {"backup_password": BACKUP_PASSWORD}
        if master is not None:
            body["master_password"] = master
        headers = {"X-Vault-Token": token} if token is not None else {}
        response = self.client.post(EXPORT, json=body, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn(".cvault", response.headers["content-disposition"])
        return response.content

    def upload(self, endpoint, archive, password=BACKUP_PASSWORD, token=None, confirm=True):
        headers = CONFIRM.copy() if endpoint == RESTORE and confirm else {}
        if token is not None:
            headers["X-Vault-Token"] = token
        return self.client.post(
            endpoint, headers=headers, data={"backup_password": password},
            files={"file": ("file.cvault", archive, "application/octet-stream")},
        )

    def current_files(self):
        return {
            name: Path(path).read_bytes() if Path(path).exists() else None
            for name, path in self.vault._restore_paths().items()
        }

    def audit(self):
        return [
            json.loads(line)
            for line in Path(self.vault.VAULT_AUDIT_LOG_PATH).read_text(encoding="utf-8").splitlines()
        ]

    def test_gradio_account_dropdown_reconciles_stale_and_empty_choices(self):
        async def exercise():
            with gr.Blocks() as demo:
                picker = AccountDropdown(choices=[], value=None)
                refresh = gr.Button("Refresh")
                output = gr.Textbox()
                refresh.click(
                    lambda selected: account_choices_update([("Alice", "alice")], selected),
                    inputs=picker, outputs=picker,
                )
                picker.input(lambda selected: selected, inputs=picker, outputs=output)
                empty = gr.Button("Empty")
                empty.click(lambda: account_choices_update([]), outputs=picker)
            state = SessionState(demo)
            self.assertEqual(picker.get_block_name(), "dropdown")
            with patch.object(gr, "Warning") as warning:
                update = await demo.process_api(0, ["removed"], state=state)
                self.assertEqual(update["data"][0]["choices"], [["Alice", "alice"]])
                self.assertIsNone(update["data"][0]["value"])
                self.assertEqual((await demo.process_api(1, ["alice"], state=state))["data"], ["alice"])
                self.assertIsNone((await demo.process_api(2, [], state=state))["data"][0]["value"])
                self.assertIsNone((await demo.process_api(1, ["alice"], state=state))["data"][0])
                self.assertEqual(warning.call_count, 2)

        asyncio.run(exercise())

    def test_vault_account_refresh_drops_deleted_choice_and_rejects_stale_save(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        key = "app:edge-stale"
        self.assertTrue(self.vault.save_credential_note(token, key, "synthetic password")[0])
        with patch.object(self.vault, "_read_live_accounts", side_effect=list):
            before = self.vault_ui.handle_refresh_dir(token, "Semua", "", key)[11]
            self.assertEqual(before["value"], key)
            self.assertTrue(self.vault.delete_credential_note(token, key)[0])
            after = self.vault_ui.handle_refresh_dir(token, "Semua", "", key)[11]
            self.assertEqual((after["choices"], after["value"]), ([], None))
            snapshot = self.current_files()
            with patch.object(gr, "Warning"):
                response = self.vault_ui.handle_save_note(token, key, "synthetic password", "", "Semua", "")
            self.assertIn("Pilihan akun sudah tidak tersedia", response[-1])
            self.assertEqual(self.current_files(), snapshot)
            self.assertTrue(self.vault.save_credential_note(token, key, "synthetic password")[0])
            self.assertEqual(self.upload(RESTORE, archive, token=token).status_code, 200)
            self.assertIsNone(self.vault_ui.handle_refresh_dir(token, "Semua", "", key)[11]["value"])
            ok, message, fresh_token = self.vault.unlock_vault(MASTER)
            self.assertTrue(ok, message)
            restored = self.vault_ui.handle_refresh_dir(fresh_token, "Semua", "", key)[11]
            self.assertEqual((restored["choices"], restored["value"]), ([], None))

    def test_export_authentication_and_round_trip_into_empty_vault(self):
        token, recovery = self.initialize()
        self.assertTrue(self.vault.save_credential_note(token, "app:alice", "saved password", "my note")[0])
        self.assertTrue(self.vault.stage_credential("work", "bob", "pending password"))
        before = self.current_files()
        self.assertEqual(self.client.post(EXPORT, json={"backup_password": BACKUP_PASSWORD}).status_code, 401)
        self.assertEqual(self.client.post(
            EXPORT, json={"backup_password": BACKUP_PASSWORD, "master_password": "incorrect"}
        ).status_code, 401)
        archive = self.export(master=MASTER)
        second = self.export(token=token)
        self.assertNotEqual(archive, second)
        self.assertNotIn(b"saved password", archive)
        self.assertEqual(self.current_files(), before)
        preview = self.upload(PREVIEW, archive)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(set(preview.json()), {"valid", "created_at", "entry_count"})
        self.assertTrue(preview.json()["valid"])
        self.assertEqual(preview.json()["entry_count"], 2)
        self.assertEqual(self.current_files(), before)

        self.switch(self.base / "empty")
        restored = self.upload(RESTORE, archive)
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json(), preview.json())
        ok, message, restored_token = self.vault.unlock_vault(MASTER)
        self.assertTrue(ok, message)
        self.assertEqual(self.vault.get_vault_entry(restored_token, "app:alice")[2]["note"], "my note")
        self.assertEqual(self.vault.get_vault_entry(restored_token, "work:bob")[2]["password"], "pending password")
        self.assertTrue(self.vault.recover_vault_with_key(recovery, "new master password", "new master password")[0])

    def test_restore_overwrite_uses_destination_auth_and_restores_original_slots(self):
        source_token, _ = self.initialize()
        archive = self.export(token=source_token)
        self.switch(self.base / "destination")
        destination_password = "destination master password"
        destination_token, _ = self.initialize(destination_password)
        before = self.current_files()
        self.assertEqual(self.upload(RESTORE, archive, token=destination_token, confirm=False).status_code, 400)
        self.assertEqual(self.upload(RESTORE, archive, token=source_token).status_code, 401)
        self.assertEqual(self.current_files(), before)
        self.assertTrue(self.vault.is_vault_unlocked(destination_token))
        self.assertEqual(self.upload(RESTORE, archive, token=destination_token).status_code, 200)
        self.assertFalse(self.vault.is_vault_unlocked(destination_token))
        self.assertFalse(self.vault.unlock_vault(destination_password)[0])
        self.assertTrue(self.vault.unlock_vault(MASTER)[0])
        restore_events = [e for e in self.audit() if e["action"] == "VAULT_BACKUP_RESTORE"]
        self.assertEqual([event["status"] for event in restore_events], ["Gagal", "Gagal", "Berhasil"])
        self.assertFalse(self.vault._restore_journal_path().exists())

    def test_wrong_password_corruption_checksum_and_version(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        before = self.current_files()
        _, data = codec.decode_backup(archive, BACKUP_PASSWORD)
        header = archive[:codec._HEADER_SIZE]
        salt = header[len(codec._PREFIX):len(codec._PREFIX) + codec._SALT_SIZE]
        key = codec._archive_key(BACKUP_PASSWORD.encode(), salt)
        manifest = {
            "created_at": "2026-12-24T00:00:00+00:00",
            "schema_version": 1,
            "sha256": "0" * 64,
            "data": data,
        }

        def authenticated_manifest():
            # Each fixture gets its own salt and nonce.
            fresh = codec.encode_backup(data, BACKUP_PASSWORD)[:codec._HEADER_SIZE]
            fresh_salt = fresh[len(codec._PREFIX):len(codec._PREFIX) + codec._SALT_SIZE]
            fresh_key = codec._archive_key(BACKUP_PASSWORD.encode(), fresh_salt)
            return fresh + AESGCM(fresh_key).encrypt(fresh[-codec._NONCE_SIZE:], codec.json_bytes(manifest), fresh)

        broken_checksum = authenticated_manifest()
        manifest["sha256"] = hashlib.sha256(codec.json_bytes(data)).hexdigest()
        manifest["schema_version"] = 2
        unsupported_schema = authenticated_manifest()
        wrong = self.upload(PREVIEW, archive, password="wrong archive password")
        tampered = self.upload(PREVIEW, archive[:-1] + bytes([archive[-1] ^ 1]))
        checksum = self.upload(PREVIEW, broken_checksum)
        self.assertEqual([r.status_code for r in (wrong, tampered, checksum)], [400, 400, 400])
        self.assertEqual(wrong.json(), tampered.json())
        self.assertEqual(wrong.json(), checksum.json())
        self.assertEqual(self.upload(PREVIEW, unsupported_schema).status_code, 400)
        self.assertEqual(self.upload(RESTORE, broken_checksum, token=token).status_code, 400)
        self.assertEqual(self.current_files(), before)
        self.assertTrue(self.vault.is_vault_unlocked(token))
        audit_text = json.dumps(self.audit())
        for secret in (MASTER, token, BACKUP_PASSWORD, "wrong archive password", key.hex()):
            self.assertNotIn(secret, audit_text)

    def test_sixth_validation_is_limited_and_audited_across_restore_routes(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        wrong_password = "private incorrect backup password"
        before = self.current_files()
        with patch.object(self.main, "monotonic", return_value=100.0) as clock:
            for _ in range(5):
                self.assertEqual(self.upload(PREVIEW, archive, password=wrong_password).status_code, 400)
            cooldown_log = self.audit()
            self.assertEqual(len([e for e in cooldown_log if e["action"] == "VAULT_BACKUP_RATE_LIMIT"]), 1)
            response = self.upload(PREVIEW, archive, password=wrong_password)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "60")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json(), {
                "detail": "Terlalu banyak percobaan gagal. Coba lagi dalam beberapa saat.",
            })

            clock.return_value = 115.25
            response = self.upload(RESTORE, archive, token=token)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "45")
            for endpoint in (PREVIEW, RESTORE) * 6:
                self.assertEqual(self.upload(endpoint, archive, token=token).status_code, 429)
            self.assertEqual(self.audit(), cooldown_log)
            self.assertEqual(self.current_files(), before)
            self.assertTrue(self.vault.is_vault_unlocked(token))

            clock.return_value = 160.0
            self.assertEqual(self.upload(PREVIEW, archive).status_code, 200)

        events = [entry for entry in self.audit() if entry["action"] in {
            "VAULT_BACKUP_PREVIEW", "VAULT_BACKUP_RESTORE", "VAULT_BACKUP_RATE_LIMIT",
        }]
        failures = [entry for entry in events if entry["details"] == {"code": "INVALID_BACKUP"}]
        self.assertEqual(len(failures), 5)
        cooldown = next(entry for entry in events if entry["action"] == "VAULT_BACKUP_RATE_LIMIT")
        self.assertEqual(cooldown["details"], {"code": "COOLDOWN_STARTED"})
        self.assertEqual(cooldown["action_label"], "Validasi Backup Diblokir Sementara")
        self.assertEqual([entry["status"] for entry in events], ["Gagal"] * 6 + ["Berhasil"])
        self.assertEqual(events[-1]["details"], {"code": "OK"})
        audit_text = json.dumps(events)
        _, data = codec.decode_backup(archive, BACKUP_PASSWORD)
        for secret in (wrong_password, BACKUP_PASSWORD, MASTER, token, data["dek"]):
            self.assertNotIn(secret, audit_text)

    def test_success_resets_failed_validation_count(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        with patch.object(self.main, "monotonic", return_value=100.0):
            for _ in range(4):
                self.assertEqual(self.upload(PREVIEW, archive, password="wrong").status_code, 400)
            self.assertEqual(self.upload(PREVIEW, archive).status_code, 200)
            for _ in range(5):
                self.assertEqual(self.upload(RESTORE, archive, password="wrong", token=token).status_code, 400)
            self.assertEqual(self.upload(PREVIEW, archive).status_code, 429)

    def test_audit_pagination_preserves_filters_badge_and_navigation(self):
        token, _ = self.initialize()
        bank_filter = "Celeste Bank (/bank)"
        category_filter = "Reveal / Copy Password"
        records = [
            {"action": "COPY_PASSWORD", "category": "reveal_copy", "module": "bank",
             "target": f"entry-{number:04d}"}
            for number in range(327)
        ]
        records += [
            {"action": "COPY_PASSWORD", "category": "reveal_copy", "module": "app", "target": "other-module"},
            {"action": "FORCE_LOGOUT", "category": "force_logout", "module": "bank", "target": "other-category"},
        ]
        with open(self.vault.VAULT_AUDIT_LOG_PATH, "a", encoding="utf-8") as stream:
            for entry in records:
                stream.write(json.dumps(entry) + "\n")

        def load(page=1, step=0, module=bank_filter, category=category_filter):
            return self.vault_ui.handle_audit_load(token, module, category, page, page_step=step)[-4:]

        first, page, previous, following = load()
        self.assertEqual((page, previous["interactive"], following["interactive"]), (1, False, True))
        self.assertIn("Halaman 1 dari 14", first)
        self.assertIn("Append-Only &bull; Read-Only", first)
        self.assertIn("Menampilkan <strong>25</strong> dari <strong>327</strong>", first)
        self.assertIn("total aktif: <strong>330</strong>", first)
        self.assertLess(first.index("entry-0326"), first.index("entry-0302"))
        self.assertNotIn("entry-0301", first)
        self.assertNotIn("other-module", first)
        self.assertNotIn("other-category", first)

        second, page, previous, following = load(page, 1)
        self.assertEqual((page, previous["interactive"], following["interactive"]), (2, True, True))
        self.assertIn("entry-0301", second)
        self.assertEqual(load(page, -1)[0], first)
        last, page, previous, following = load(999)
        self.assertEqual((page, previous["interactive"], following["interactive"]), (14, True, False))
        self.assertIn("entry-0001", last)
        self.assertIn("entry-0000", last)
        self.assertNotIn("entry-0002", last)
        empty, page, previous, following = load(category="Hapus Permanen Akun")
        self.assertEqual((page, previous["interactive"], following["interactive"]), (1, False, False))
        self.assertIn("Tidak ada entri audit yang cocok", empty)
        self.assertIn("Halaman 1 dari 1", empty)

    def test_audit_rotation_keeps_json_lines_and_paginates_active_log(self):
        token, _ = self.initialize()
        path = Path(self.vault.VAULT_AUDIT_LOG_PATH)
        self.vault._audit_restore_result("archived-restore", True, "OK")
        before = path.read_bytes()
        with patch.object(self.vault, "_AUDIT_MAX_BYTES", len(before)):
            first = self.vault._append_audit_log_unlocked("COPY_PASSWORD", "vault", "café", True)

        archive, = path.parent.glob(path.name + ".*.gz")
        self.assertEqual(gzip.decompress(archive.read_bytes()), before)
        self.assertEqual(self.audit(), [first])
        self.vault._audit_restore_result("archived-restore", True, "OK")
        self.assertEqual(self.audit(), [first])
        newer = [
            self.vault._append_audit_log_unlocked("COPY_PASSWORD", "vault", f"new-{number:02d}", True)
            for number in range(25)
        ]
        self.assertEqual(self.audit(), [first, *newer])
        _, _, data = self.vault.list_vault_audit_logs(token, limit=25)
        self.assertEqual((data["total_count"], data["page_count"]), (26, 2))
        self.assertEqual(data["items"], list(reversed(newer)))
        self.assertIn("Arsip lama tersimpan", self.vault_ui._render_audit_table_html(data))
        _, _, second_page = self.vault.list_vault_audit_logs(token, limit=25, page=2)
        self.assertEqual(second_page["items"], [first])

    def test_audit_rotation_recovers_after_process_stops_during_publication(self):
        for publish in (False, True):
            with self.subTest(published=publish):
                self.folder = self.base / f"rotation-{publish}"
                self.switch(self.folder)
                token, _ = self.initialize()
                path = Path(self.vault.VAULT_AUDIT_LOG_PATH)
                before = path.read_bytes()
                worker = """
                    vault._AUDIT_MAX_BYTES = int(sys.argv[2])
                    replace = vault.atomic_replace_with_retry
                    def interrupt(source, target):
                        if target.endswith(".gz"):
                            if sys.argv[3] == "True":
                                replace(source, target)
                            os._exit(73)
                        replace(source, target)
                    vault.atomic_replace_with_retry = interrupt
                    vault._append_audit_log_unlocked("COPY_PASSWORD", "vault", "interrupted", True)
                """
                with self.child_process(worker, str(len(before)), str(publish)) as proc:
                    self.assertEqual(proc.wait(timeout=15), 73)
                self.assertFalse(path.exists())
                pending, = path.parent.glob(path.name + ".*.pending")
                self.assertEqual(pending.read_bytes(), before)
                self.assertEqual(len(list(path.parent.glob(path.name + ".*.gz"))), int(publish))
                visible_archive, = self.vault._audit_archives(path)
                self.assertEqual(visible_archive.suffix, ".gz" if publish else ".pending")
                _, _, data = self.vault.list_vault_audit_logs(token, limit=25)
                self.assertTrue(data["has_archives"])
                self.assertEqual(data["total_count"], 0)

                entry = self.vault._append_audit_log_unlocked("COPY_PASSWORD", "vault", "resumed", True)
                self.assertEqual(self.audit(), [entry])
                archive, = path.parent.glob(path.name + ".*.gz")
                self.assertEqual(gzip.decompress(archive.read_bytes()), before)
                self.assertEqual(self.vault._audit_archives(path), [archive])
                self.assertFalse(pending.exists())
                self.assertFalse(list(path.parent.glob(path.name + ".*.tmp")))

    def test_legacy_and_staged_entries_are_portable(self):
        token, _ = self.initialize()
        self.assertTrue(self.vault.save_credential_note(token, "app:alice", "old password", "note")[0])
        self.assertTrue(self.vault.stage_credential("app", "alice", "staged password"))
        legacy_key = b"L" * 64
        legacy_items = {
            "app:alice": {"password": "legacy password"},
            "bank:bob": {"password": "legacy bank password"},
        }
        inbox_path = Path(self.vault.VAULT_INBOX_PATH)
        inbox = json.loads(inbox_path.read_bytes())
        inbox["legacy_v1_blob"] = self.vault._aead_encrypt(
            legacy_key, codec.json_bytes({"items": legacy_items}), self.vault._INBOX_AAD,
        )
        self.vault._write_json_atomic(str(inbox_path), inbox)
        legacy_key_path = Path(self.vault.VAULT_INBOX_KEY_PATH)
        legacy_key_path.write_text(legacy_key.hex(), encoding="ascii")
        before = self.current_files()
        archive = self.export(token=token)
        self.assertEqual(self.upload(PREVIEW, archive).json()["entry_count"], 2)
        self.assertEqual(self.current_files(), before)
        self.assertTrue(legacy_key_path.exists())
        self.switch(self.base / "legacy-import")
        self.assertEqual(self.upload(RESTORE, archive).status_code, 200)
        _, data = codec.decode_backup(archive, BACKUP_PASSWORD)
        self.assertNotIn("legacy_v1_blob", data["inbox"])
        self.assertNotIn(legacy_key.hex().encode(), codec.json_bytes(data))
        ok, message, token = self.vault.unlock_vault(MASTER)
        self.assertTrue(ok, message)
        alice = self.vault.get_vault_entry(token, "app:alice")[2]
        self.assertEqual((alice["password"], alice["note"]), ("staged password", "note"))
        self.assertEqual(self.vault.get_vault_entry(token, "bank:bob")[2]["password"], "legacy bank password")

    def test_rollback_after_partial_write_hides_internal_error(self):
        token, _ = self.initialize()
        self.assertTrue(self.vault.stage_credential("app", "alice", "original value"))
        archive = self.export(token=token)
        self.assertTrue(self.vault.stage_credential("app", "bob", "added later"))
        before = self.current_files()
        write = self.vault.atomic_replace_with_retry
        failure_message = r"private details at D:\vault\internal.json"
        failed = False

        def fail_once(temp, target, *args):
            nonlocal failed
            if not failed and target == self.vault.VAULT_INBOX_PUBKEY_PATH:
                failed = True
                raise OSError(failure_message)
            return write(temp, target, *args)

        with patch.object(self.vault, "atomic_replace_with_retry", side_effect=fail_once):
            with self.assertLogs("vault_test_main", level="ERROR") as logged:
                response = self.upload(RESTORE, archive, token=token)
        self.assertTrue(failed)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("private details", response.text)
        self.assertIn(failure_message, logged.output[0])
        self.assertEqual(self.current_files(), before)
        self.assertFalse(self.vault._restore_journal_path().exists())
        self.assertTrue(self.vault.is_vault_unlocked(token))
        self.assertEqual(self.audit()[-1]["details"], {"code": "INTERNAL_ERROR"})

    def child_process(self, code, *args, **kwargs):
        bootstrap = textwrap.dedent("""
            import os
            import sys
            from pathlib import Path
            from types import SimpleNamespace

            folder = Path(sys.argv[1])
            sys.modules["config"] = SimpleNamespace(DATA_FOLDER=str(folder), USERS_FOLDER=str(folder))
            import dev_vault as vault
        """)
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        return subprocess.Popen(
            [sys.executable, "-B", "-c", bootstrap + textwrap.dedent(code), str(self.folder), *args],
            cwd=ROOT, env=env, text=True, encoding="utf-8", **kwargs,
        )

    def test_interrupted_process_recovers_before_next_vault_access(self):
        token, _ = self.initialize()
        self.assertTrue(self.vault.stage_credential("app", "alice", "original value"))
        archive = self.export(token=token)
        self.assertTrue(self.vault.stage_credential("app", "bob", "added later"))
        disk_archive = self.base / "archive.cvault"
        disk_archive.write_bytes(archive)
        worker = """
            _, _, token = vault.unlock_vault(sys.argv[3])
            replace = vault.atomic_replace_with_retry
            def interrupt(tmp, path, *args):
                if path == vault.VAULT_INBOX_PUBKEY_PATH:
                    os._exit(37)
                return replace(tmp, path, *args)
            vault.atomic_replace_with_retry = interrupt
            vault.restore_vault_backup(Path(sys.argv[2]).read_bytes(), sys.argv[4], token)
        """
        # Unlock consumes the staging inbox, so use the same snapshot the worker will see.
        self.assertTrue(self.vault.unlock_vault(MASTER)[0])
        before = self.current_files()
        with self.child_process(worker, str(disk_archive), MASTER, BACKUP_PASSWORD) as proc:
            self.assertEqual(proc.wait(timeout=25), 37)
        journal = self.vault._restore_journal_path()
        self.assertTrue(journal.exists())
        self.assertNotEqual(self.current_files(), before)
        self.assertTrue(self.vault.is_vault_unlocked(token))
        self.assertEqual(self.current_files(), before)
        self.assertFalse(journal.exists())
        self.assertEqual(self.audit()[-1]["details"]["code"], "INTERRUPTED")

    def test_committed_restore_audit_is_retried_once(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        with patch.object(self.vault, "_audit_restore_result", side_effect=OSError("audit unavailable")):
            with self.assertLogs("dev_vault", level="ERROR"):
                self.assertEqual(self.upload(RESTORE, archive, token=token).status_code, 200)
        self.assertTrue(self.vault._restore_journal_path().exists())
        self.assertFalse(self.vault.is_vault_unlocked(token))
        self.assertFalse(self.vault.is_vault_unlocked(token))
        self.assertFalse(self.vault._restore_journal_path().exists())
        results = [entry for entry in self.audit() if entry["action"] == "VAULT_BACKUP_RESTORE"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["details"]["code"], "OK")

    def test_restore_revokes_sessions_in_another_process(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        worker = """
            unlocked, _, token = vault.unlock_vault(sys.argv[2])
            print(unlocked, flush=True)
            sys.stdin.readline()
            print(vault.is_vault_unlocked(token), flush=True)
        """
        with self.child_process(worker, MASTER, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            # The parent can restore before or after the worker's unlock unless we synchronize.
            self.assertEqual(proc.stdout.readline().strip(), "True")
            response = self.upload(RESTORE, archive, token=token)
            stdout, _ = proc.communicate("\n", timeout=25)
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(stdout.strip(), "False")

    def test_loopback_and_malformed_input(self):
        token, _ = self.initialize()
        archive = self.export(token=token)
        for host in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "192.0.2.4"):
            with TestClient(self.app, client=(host, 8080)) as client:
                expected = 403 if host == "192.0.2.4" else 200
                for route, params in (
                    (EXPORT, {"headers": {"X-Vault-Token": token}, "json": {"backup_password": BACKUP_PASSWORD}}),
                    (PREVIEW, {"files": {"file": ("file.cvault", archive)}, "data": {"backup_password": BACKUP_PASSWORD}}),
                ):
                    with self.subTest(host=host, route=route):
                        self.assertEqual(client.post(route, **params).status_code, expected)
                if expected == 403:
                    self.assertEqual(client.post(RESTORE, headers=CONFIRM).status_code, 403)
        secret = "malformed private input"
        response = self.client.post(EXPORT, content=secret, headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(secret, response.text)
        response = self.client.post(PREVIEW, content=secret, headers={"Content-Type": "multipart/form-data"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(secret, response.text)
        too_big = self.client.post(EXPORT, json={"backup_password": "x" * (32 * 1024)})
        self.assertEqual(too_big.status_code, 413)
        self.assertNotIn(secret, json.dumps(self.audit()))


if __name__ == "__main__":
    unittest.main()
