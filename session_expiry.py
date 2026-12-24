"""TTL absolut untuk sesi portal yang disimpan di disk."""

from datetime import datetime, timedelta
from typing import Optional

SESSION_TTL = timedelta(days=30)


def session_deadline(meta: dict) -> Optional[datetime]:
    """Sesi lama memakai tanggal pembuatan sebagai awal TTL."""
    legacy = "expires_at" not in meta
    raw = meta.get("created_at" if legacy else "expires_at")
    if not isinstance(raw, str):
        return None
    try:
        deadline = datetime.fromisoformat(raw)
        if legacy:
            deadline += SESSION_TTL
        if deadline.tzinfo is not None:
            deadline = deadline.astimezone().replace(tzinfo=None)
        return deadline
    except (ValueError, OverflowError, OSError):
        return None


def prune_expired_sessions(sessions: dict, now: datetime) -> tuple[set, bool]:
    """Buang sesi tidak berlaku dan simpan batas waktu sesi lama yang masih aktif."""
    expired = set()
    migrated = False
    for token, meta in list(sessions.items()):
        deadline = session_deadline(meta) if isinstance(meta, dict) else None
        if deadline is None or now >= deadline:
            del sessions[token]
            expired.add(token)
        elif "expires_at" not in meta:
            meta["expires_at"] = deadline.isoformat(timespec="seconds")
            migrated = True
    return expired, migrated or bool(expired)
