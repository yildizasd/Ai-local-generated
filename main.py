import logging
import inspect
import re
from contextlib import asynccontextmanager
from math import ceil
from threading import Lock
from time import monotonic
import gradio as gr
import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel
from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from bank_portal import bank_demo
from bank_premium_features import STATEMENT_EXPORT_DIR
from bank_service import gateway_get_tax_info
from config import DATA_FOLDER, ENABLE_LAN, SERVER_PORT, USERS_FOLDER
from dev_vault import (
    ACCOUNT_DELETION_ERROR,
    VaultBackupLocked,
    audit_vault_backup,
    execute_permanent_account_deletion,
    export_vault_backup,
    preview_permanent_account_deletion,
    preview_vault_backup,
    recover_pending_account_deletion,
    restore_vault_backup,
)
from ui import demo
from ui_theme import APP_CSS, APP_THEME, BANK_CSS, BANK_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS, WORK_CSS, WORK_THEME
from vault import VAULT_CSS, VAULT_JS, vault_demo
from vault_backup import (
    MAX_ARCHIVE_SIZE, MAX_PASSWORD_BYTES, BackupTooLarge, InvalidBackup, UnsupportedBackup, read_json_object,
)
from work_portal import WORK_JS, work_demo

_logger = logging.getLogger(__name__)


demo.queue()
bank_demo.queue()
work_demo.queue()
vault_demo.queue()

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await run_in_threadpool(recover_pending_account_deletion)
    yield


app = FastAPI(title="CelesteImperia Local Server", lifespan=_lifespan)


class _LocalhostOnlyVaultMiddleware:
    """Blokir semua akses ke /vault dan /vault/* dari selain alamat loopback yang diizinkan."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            scope_path = str(scope.get("path") or "")
            path = re.sub(r"/+", "/", scope_path).lower()
            if path == "/vault" or path.startswith("/vault/"):
                client = scope.get("client")
                host = str(client[0]) if client else ""
                if host not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                    if scope.get("type") == "http":
                        resp = PlainTextResponse(
                            "Forbidden: Celeste Vault hanya dapat diakses dari localhost (127.0.0.1).",
                            status_code=403,
                        )
                        await resp(scope, receive, send)
                        return
                    await send({"type": "websocket.close", "code": 1008})
                    return
        await self.app(scope, receive, send)


@app.get("/", include_in_schema=False)
def redirect_root():
    return RedirectResponse(url="/app/")


@app.get("/app", include_in_schema=False)
def redirect_app():
    return RedirectResponse(url="/app/")


@app.get("/bank", include_in_schema=False)
def redirect_bank():
    return RedirectResponse(url="/bank/")


@app.get("/work", include_in_schema=False)
def redirect_work():
    return RedirectResponse(url="/work/")


@app.get("/vault", include_in_schema=False)
def redirect_vault():
    return RedirectResponse(url="/vault/")


@app.get("/api/bank/health")
def bank_health():
    return {"status": "ok", "service": "celeste-bank", "mode": "independent-local-gateway"}


@app.get("/api/bank/tax-info")
def bank_tax_info():
    return gateway_get_tax_info()


class _VaultDeletePreviewReq(BaseModel):
    username: str


class _VaultDeleteExecuteReq(BaseModel):
    username: str
    confirm_username: str
    reason: str = ""


@app.post("/vault/api/account-deletion/preview")
def vault_account_deletion_preview(
    body: _VaultDeletePreviewReq,
    x_vault_token: str = Header(default="", alias="X-Vault-Token"),
):
    token = (x_vault_token or "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Header X-Vault-Token wajib diisi.")
    try:
        ok, err, preview = preview_permanent_account_deletion(token, body.username)
    except Exception:
        _logger.exception("Gagal membuat pratinjau penghapusan akun")
        raise HTTPException(status_code=500, detail="Pratinjau penghapusan akun gagal dimuat.") from None
    if err == "LOCKED":
        raise HTTPException(status_code=401, detail="Brankas terkunci atau token sesi Vault tidak valid.")
    if not ok:
        raise HTTPException(status_code=400, detail=err)
    return {"ok": True, "preview": preview}


@app.post("/vault/api/account-deletion/execute")
def vault_account_deletion_execute(
    body: _VaultDeleteExecuteReq,
    x_vault_token: str = Header(default="", alias="X-Vault-Token"),
):
    token = (x_vault_token or "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Header X-Vault-Token wajib diisi.")
    try:
        ok, msg, res = execute_permanent_account_deletion(
            token,
            body.username,
            body.confirm_username,
            body.reason,
        )
    except Exception:
        _logger.exception("Gagal menjalankan penghapusan akun")
        raise HTTPException(status_code=500, detail={"message": ACCOUNT_DELETION_ERROR}) from None
    if msg == "LOCKED":
        raise HTTPException(status_code=401, detail="Brankas terkunci atau token sesi Vault tidak valid.")
    if not ok:
        if isinstance(res, dict) and res.get("code") == "BLOCKED":
            raise HTTPException(
                status_code=409,
                detail={"message": msg, "blocking_reasons": res.get("blocking_reasons", [])},
            )
        if isinstance(res, dict) and res.get("code") == "ROLLBACK":
            raise HTTPException(status_code=500, detail={"message": ACCOUNT_DELETION_ERROR})
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg, "result": res}



_VAULT_NO_CACHE = {"Cache-Control": "no-store"}
_VAULT_EXPORT_ACTION = "VAULT_BACKUP_EXPORT"
_VAULT_PREVIEW_ACTION = "VAULT_BACKUP_PREVIEW"
_VAULT_RESTORE_ACTION = "VAULT_BACKUP_RESTORE"


class _VaultBackupRateLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


class _VaultBackupAttemptLimit:
    """One in-memory budget for both password validation entry points."""

    _max_failures = 5
    _window_seconds = 60
    _cooldown_seconds = 60

    def __init__(self):
        self._lock = Lock()
        self._failures = []
        self._blocked_until = 0.0

    def run(self, validate, *args):
        # Keep validation and its outcome under one lock so concurrent calls share the budget.
        with self._lock:
            remaining = self._blocked_until - monotonic()
            if remaining > 0:
                raise _VaultBackupRateLimited(ceil(remaining))
            try:
                result = validate(*args)
            except BackupTooLarge:
                raise
            except InvalidBackup:
                now = monotonic()
                self._failures = [failed_at for failed_at in self._failures if now - failed_at < self._window_seconds]
                self._failures.append(now)
                if len(self._failures) >= self._max_failures:
                    self._blocked_until = now + self._cooldown_seconds
                    _audit_vault_backup_failure("VAULT_BACKUP_RATE_LIMIT", "COOLDOWN_STARTED")
                raise
            except VaultBackupLocked:
                # Execute checks the destination session after validating the archive.
                self._failures.clear()
                raise
            self._failures.clear()
            return result


_vault_backup_attempts = _VaultBackupAttemptLimit()


class _VaultBackupRequestError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class _VaultBodyTooLarge(MultiPartException):
    pass


async def _vault_backup_stream(request: Request, limit: int):
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise _VaultBodyTooLarge("Request too large")
            yield chunk
    except ClientDisconnect:
        raise MultiPartException("Client disconnected") from None


async def _vault_backup_upload(request: Request) -> tuple[bytes, str]:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise _VaultBackupRequestError(400, "INVALID_REQUEST", "Kirim file backup dan password backup.")
    parser = MultiPartParser(
        request.headers, _vault_backup_stream(request, MAX_ARCHIVE_SIZE + 64 * 1024),
        max_files=1, max_fields=1, max_part_size=MAX_PASSWORD_BYTES,
    )
    form = await parser.parse()
    try:
        uploaded = form.get("file")
        password = form.get("backup_password")
        if not isinstance(uploaded, UploadFile) or not isinstance(password, str) or not password:
            raise _VaultBackupRequestError(400, "INVALID_REQUEST", "Kirim file backup dan password backup.")
        archive = await uploaded.read(MAX_ARCHIVE_SIZE + 1)
        if len(archive) > MAX_ARCHIVE_SIZE:
            raise BackupTooLarge()
        return archive, password
    finally:
        await form.close()


def _audit_vault_backup_failure(action: str, code: str) -> None:
    try:
        audit_vault_backup(action, False, code, required=True)
    except Exception:
        _logger.exception("Gagal mencatat audit Vault (%s, %s)", action, code)


async def _vault_backup_response(action: str, operation):
    try:
        return await operation()
    except _VaultBackupRateLimited as exc:
        return JSONResponse(
            {"detail": "Terlalu banyak percobaan gagal. Coba lagi dalam beberapa saat."},
            status_code=429,
            headers={**_VAULT_NO_CACHE, "Retry-After": str(exc.retry_after)},
        )
    except (_VaultBodyTooLarge, BackupTooLarge):
        status, code, message = 413, "TOO_LARGE", "Ukuran backup melebihi batas."
    except _VaultBackupRequestError as exc:
        status, code, message = exc.status, exc.code, exc.message
    except VaultBackupLocked:
        status, code, message = 401, "LOCKED", "Otorisasi Vault tidak valid atau sudah kedaluwarsa."
    except UnsupportedBackup:
        status, code, message = 400, "UNSUPPORTED_VERSION", "Versi backup tidak didukung."
    except InvalidBackup:
        message = "Password backup salah atau file backup rusak."
        if action == _VAULT_EXPORT_ACTION:
            message = "Data Vault atau password backup tidak dapat digunakan untuk ekspor."
        status, code = 400, "INVALID_BACKUP"
    except (MultiPartException, MultipartParseError):
        status, code, message = 400, "INVALID_REQUEST", "Permintaan backup tidak valid."
    except Exception:
        _logger.exception("Operasi backup Vault gagal (%s)", action)
        status, code, message = 500, "INTERNAL_ERROR", "Operasi backup Vault gagal. Coba lagi."

    await run_in_threadpool(_audit_vault_backup_failure, action, code)
    return JSONResponse({"detail": message}, status_code=status, headers=_VAULT_NO_CACHE)


@app.post("/vault/api/backup/export")
async def vault_backup_export(request: Request):
    async def export():
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise _VaultBackupRequestError(400, "INVALID_REQUEST", "Kirim parameter ekspor sebagai JSON.")
        raw = b"".join([chunk async for chunk in _vault_backup_stream(request, 32 * 1024)])
        try:
            body = read_json_object(raw)
        except InvalidBackup:
            raise _VaultBackupRequestError(400, "INVALID_REQUEST", "Parameter ekspor tidak valid.") from None
        password = body.get("backup_password")
        master_password = body.get("master_password", "")
        if not isinstance(password, str) or not password or not isinstance(master_password, str):
            raise _VaultBackupRequestError(400, "INVALID_REQUEST", "Parameter ekspor tidak valid.")
        token = request.headers.get("X-Vault-Token", "").strip()
        archive = await run_in_threadpool(export_vault_backup, password, token, master_password)
        await run_in_threadpool(audit_vault_backup, _VAULT_EXPORT_ACTION, True, "OK", required=True)
        headers = {**_VAULT_NO_CACHE, "Content-Disposition": 'attachment; filename="celeste-vault.cvault"'}
        return Response(archive, media_type="application/octet-stream", headers=headers)

    return await _vault_backup_response(_VAULT_EXPORT_ACTION, export)


@app.post("/vault/api/backup/restore/preview")
async def vault_backup_preview(request: Request):
    async def preview():
        archive, password = await _vault_backup_upload(request)
        result = await run_in_threadpool(_vault_backup_attempts.run, preview_vault_backup, archive, password)
        await run_in_threadpool(audit_vault_backup, _VAULT_PREVIEW_ACTION, True, "OK", required=True)
        return JSONResponse(result, headers=_VAULT_NO_CACHE)

    return await _vault_backup_response(_VAULT_PREVIEW_ACTION, preview)


@app.post("/vault/api/backup/restore/execute")
async def vault_backup_restore(request: Request):
    async def restore():
        if request.headers.get("X-Vault-Confirm-Restore") != "true":
            raise _VaultBackupRequestError(400, "CONFIRMATION_REQUIRED", "Konfirmasi restore wajib diberikan.")
        archive, password = await _vault_backup_upload(request)
        token = request.headers.get("X-Vault-Token", "").strip()
        result = await run_in_threadpool(_vault_backup_attempts.run, restore_vault_backup, archive, password, token)
        return JSONResponse(result, headers=_VAULT_NO_CACHE)

    return await _vault_backup_response(_VAULT_RESTORE_ACTION, restore)


_mount_params = inspect.signature(gr.mount_gradio_app).parameters
_blocked_sensitive_paths = [DATA_FOLDER]
_bank_mount_kwargs = {"allowed_paths": [STATEMENT_EXPORT_DIR]}
_work_mount_kwargs = {}
_app_mount_kwargs = {"allowed_paths": [USERS_FOLDER]}
_vault_mount_kwargs = {}

if "blocked_paths" in _mount_params:
    _bank_mount_kwargs["blocked_paths"] = _blocked_sensitive_paths
    _work_mount_kwargs["blocked_paths"] = _blocked_sensitive_paths
    _app_mount_kwargs["blocked_paths"] = _blocked_sensitive_paths
    _vault_mount_kwargs["blocked_paths"] = _blocked_sensitive_paths

if "show_error" in _mount_params:
    for mount_kwargs in (_bank_mount_kwargs, _work_mount_kwargs, _app_mount_kwargs, _vault_mount_kwargs):
        mount_kwargs["show_error"] = False

if "theme" in _mount_params:
    _bank_mount_kwargs["theme"] = BANK_THEME
    _work_mount_kwargs["theme"] = WORK_THEME
    _app_mount_kwargs["theme"] = APP_THEME
    _vault_mount_kwargs["theme"] = APP_THEME
if "css" in _mount_params:
    _bank_mount_kwargs["css"] = BANK_CSS
    _work_mount_kwargs["css"] = WORK_CSS
    _app_mount_kwargs["css"] = APP_CSS
    _vault_mount_kwargs["css"] = VAULT_CSS
if "js" in _mount_params:
    _bank_mount_kwargs["js"] = UI_ENHANCE_JS
    _work_mount_kwargs["js"] = WORK_JS
    _app_mount_kwargs["js"] = UI_ENHANCE_JS
    _vault_mount_kwargs["js"] = VAULT_JS
if "head" in _mount_params:
    _bank_mount_kwargs["head"] = DARK_MODE_HEAD
    _work_mount_kwargs["head"] = DARK_MODE_HEAD
    _app_mount_kwargs["head"] = DARK_MODE_HEAD
    _vault_mount_kwargs["head"] = DARK_MODE_HEAD

app = gr.mount_gradio_app(app, bank_demo, path="/bank", **_bank_mount_kwargs)
app = gr.mount_gradio_app(app, work_demo, path="/work", **_work_mount_kwargs)
app = gr.mount_gradio_app(app, demo, path="/app", **_app_mount_kwargs)
app = gr.mount_gradio_app(app, vault_demo, path="/vault", **_vault_mount_kwargs)
app.add_middleware(_LocalhostOnlyVaultMiddleware)

if __name__ == "__main__":
    host = "0.0.0.0" if ENABLE_LAN else "127.0.0.1"
    display_host = "<IP-Laptop>" if ENABLE_LAN else "127.0.0.1"
    print(f"Gradio version        : {gr.__version__}")
    print(f"Registered routes     : {[getattr(r, 'path', repr(r)) for r in app.routes]}")
    print(f"AI Image Studio       : http://{display_host}:{SERVER_PORT}/app/")
    print(f"Celeste Bank Portal   : http://{display_host}:{SERVER_PORT}/bank/")
    print(f"Celeste Work Hub      : http://{display_host}:{SERVER_PORT}/work/")
    print(f"Celeste Vault         : http://127.0.0.1:{SERVER_PORT}/vault/ (localhost-only)")
    if ENABLE_LAN:
        print("Mode LAN aktif — pastikan port firewall Windows diizinkan.")

    uvicorn.run(app, host=host, port=SERVER_PORT)
