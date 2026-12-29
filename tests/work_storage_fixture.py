"""Storage redirects shared by the legacy Work test fixtures."""

from contextlib import contextmanager
from unittest.mock import patch

import config
import settings_store


@contextmanager
def patch_app_paths(data_dir, users_dir=None):
    if users_dir is None:
        users_dir = data_dir / "users"
    settings_path = str(data_dir / "app_settings.json")
    with patch.multiple(
        config,
        OUTPUT_FOLDER=str(data_dir),
        DATA_FOLDER=str(data_dir),
        USERS_FOLDER=str(users_dir),
        USERS_PATH=str(data_dir / "users.json"),
        SETTINGS_PATH=settings_path,
        LEGACY_LEDGER_PATH=str(data_dir / "credit_ledger.json"),
        CREDIT_CONFIG={**config.CREDIT_CONFIG, "ledger_path": str(data_dir / "credit_ledger.json")},
    ), patch.object(settings_store, "SETTINGS_PATH", settings_path):
        yield


def patch_bank_paths(bank_service, data_dir):
    return patch.multiple(
        bank_service,
        DATA_FOLDER=str(data_dir),
        BANK_USERS_PATH=str(data_dir / "bank_users.json"),
        BANK_SESSIONS_PATH=str(data_dir / "bank_sessions.json"),
        BANK_SECRET_PATH=str(data_dir / ".bank_browser_secret"),
        BANK_LEDGER_PATH=str(data_dir / "bank_ledger.json"),
        BILLING_KEY_PATH=str(data_dir / ".billing_card_key"),
        _sync_to_dev_vault=lambda *_args: None,
    )
