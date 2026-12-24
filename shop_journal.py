"""Write-ahead rollback journal for the Bank and Work ledgers."""
import base64
import json
from pathlib import Path

from file_lock import get_process_file_lock, write_bytes_atomic, write_json_atomic


JOURNAL_NAME = ".shop_transaction.json"


def recover_shop_journal(bank_path, work_path) -> None:
    """Recover before reading either ledger, with .bank.lock already held."""
    journal_path = Path(bank_path).with_name(JOURNAL_NAME)
    try:
        journal = json.loads(journal_path.read_bytes())
    except FileNotFoundError:
        return
    if not isinstance(journal, dict) or journal.get("version") != 1:
        raise RuntimeError("Invalid Shop journal")
    if journal["phase"] in ("committed", "rolled_back"):
        return
    if journal["phase"] != "pending":
        raise RuntimeError("Invalid Shop journal phase")

    with get_process_file_lock(str(Path(work_path).with_name(".work.lock"))):
        bank_original = base64.b64decode(journal["bank_before"], validate=True)
        work_original = base64.b64decode(journal["work_before"], validate=True)
        write_bytes_atomic(bank_path, bank_original)
        write_bytes_atomic(work_path, work_original)
        write_json_atomic(journal_path, {
            "version": 1, "transaction_id": journal["transaction_id"], "phase": "rolled_back",
        })


def commit_shop_transaction(bank_path, work_path, transaction_id, ledger, profiles) -> None:
    """Persist both ledgers with .bank.lock then .work.lock held."""
    journal_path = Path(bank_path).with_name(JOURNAL_NAME)
    # Vault recovery can restore these same files. Only one journal may own them.
    deletion = journal_path.with_name(".dev_vault_account_deletion.json")
    if deletion.exists() or deletion.with_suffix(".tmp").exists():
        raise RuntimeError("Account deletion recovery required before Shop commit")
    transaction = {"version": 1, "transaction_id": transaction_id}
    write_json_atomic(journal_path, {
        **transaction, "phase": "pending",
        "bank_before": base64.b64encode(Path(bank_path).read_bytes()).decode("ascii"),
        "work_before": base64.b64encode(Path(work_path).read_bytes()).decode("ascii"),
    })
    try:
        write_json_atomic(bank_path, ledger)
        write_json_atomic(work_path, profiles)
        write_json_atomic(journal_path, {**transaction, "phase": "committed"})
    except Exception:
        recover_shop_journal(bank_path, work_path)
        raise
