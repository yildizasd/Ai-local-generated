if __name__ == "__main__":
    import argparse

    from control_plane_ipc import PAIRED_FLAG
    from run_control_plane import PAIRED_CHILD_FLAG, main as launch_control_plane

    parser = argparse.ArgumentParser(
        description="Jalankan portal CelesteImperia dan Control Plane.", allow_abbrev=False,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--standalone", action="store_true", help="Jalankan portal saja.")
    mode.add_argument(PAIRED_CHILD_FLAG, PAIRED_FLAG, action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if not (options.standalone or options.paired_child):
        raise SystemExit(launch_control_plane())

import logging
import inspect
import re
from contextlib import asynccontextmanager
from math import ceil
from pathlib import Path
from threading import Lock
from time import monotonic
from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel
from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from config import DATA_FOLDER, ENABLE_LAN, SERVER_PORT, USERS_FOLDER
from control_plane_web import install_control_browser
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
from render_lifecycle import render_idle_lifecycle
from vault_backup import (
    MAX_ARCHIVE_SIZE, MAX_PASSWORD_BYTES, BackupTooLarge, InvalidBackup, UnsupportedBackup, read_json_object,
)

_logger = logging.getLogger(__name__)


_routes = APIRouter()
_app_lock = Lock()
_portal_app = None

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await run_in_threadpool(recover_pending_account_deletion)
    render_idle_lifecycle.resume()
    try:
        yield
    finally:
        await run_in_threadpool(render_idle_lifecycle.stop)


_SERVICE_UNAVAILABLE_HTML = """<!doctype html>
<html lang="id">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Akses Dihentikan Sementara</title>
    <style>
        :root {
            color-scheme: dark;
            font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
            background: #07090d;
            color: #edf0f5;
        }
        body {
            box-sizing: border-box;
            margin: 0;
            min-height: 100vh;
            min-height: 100svh;
            display: grid;
            place-items: center;
            padding: clamp(1.5rem, 6vw, 4rem);
            background: radial-gradient(ellipse at 50% 44%, #0c1018 0%, #07090d 72%);
        }
        main {
            max-width: 44rem;
            text-align: center;
        }
        .status {
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 0.75rem;
            margin: 0 0 1.5rem;
            color: #8c98a9;
            font-size: 0.6875rem;
            font-weight: 600;
            letter-spacing: 0.24em;
        }
        .dot {
            width: 0.375rem;
            height: 0.375rem;
            border-radius: 50%;
            background: #a3adbc;
            animation: breathe 7s ease-in-out infinite;
        }
        h1 {
            margin: 0;
            font-size: clamp(2rem, 5vw, 3.5rem);
            font-weight: 560;
            letter-spacing: -0.045em;
            line-height: 1.12;
            text-wrap: balance;
        }
        .message {
            margin: 1rem 0 0;
            color: #a4adbb;
            font-size: clamp(0.9375rem, 2vw, 1.0625rem);
            line-height: 1.65;
        }
        @keyframes breathe {
            0%, 100% { opacity: 0.45; }
            50% { opacity: 0.9; }
        }
        @media (prefers-reduced-motion: reduce) {
            .dot { animation: none; }
        }
    </style>
</head>
<body>
    <main>
        <p class="status"><span class="dot" aria-hidden="true"></span>STATUS · 503</p>
        <h1>Akses Dihentikan Sementara</h1>
        <p class="message">Permintaan Anda belum dapat diteruskan saat ini.</p>
    </main>
</body>
</html>"""


class _GlobalFreezeMiddleware:
    """Check the applicable Freeze scopes before admitting portal requests."""

    _portals = {"app", "bank", "work"}
    _api_prefixes = {"api", "gradio_api", "queue", "run", "call", "upload"}
    _portal_api_paths = {"config", "login", "manifest.json", "monitoring/summary", "openapi.json"}

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        path = re.sub(r"/+", "/", scope["path"]).lower()
        first, _, rest = path.lstrip("/").partition("/")
        second = rest.partition("/")[0]
        gateway_api = first == "api" and second in self._portals
        if first not in self._portals and not gateway_api:
            return await self.app(scope, receive, send)

        # Only paired startup sets the client. A closed client remains attached and fails closed.
        client = getattr(scope["app"].state, "control_plane_client", None)
        is_bank_route = first == "bank" or (gateway_api and second == "bank")
        is_work_route = first == "work" or (gateway_api and second == "work")
        if client is None:
            return await self.app(scope, receive, send)
        if is_bank_route:
            allowed = await run_in_threadpool(client.bank_requests_allowed, surface="web") is True
        elif is_work_route:
            allowed = await run_in_threadpool(client.portal_requests_allowed, scope="/work") is True
        else:
            # The /app mount contains all of its HTTP and WebSocket endpoints.
            freeze_scope = "/app" if first == "app" else "global"
            allowed = await run_in_threadpool(client.portal_requests_allowed, scope=freeze_scope) is True
        if allowed:
            return await self.app(scope, receive, send)

        headers = {"Cache-Control": "no-store"}
        if scope["type"] == "websocket":
            if "websocket.http.response" not in scope.get("extensions", {}):
                return await send({"type": "websocket.close", "code": 1013})

            async def deny_upgrade(message):
                # Newer Starlette versions already prefix the denial response messages.
                if message["type"].startswith("http."):
                    message = {**message, "type": "websocket." + message["type"]}
                await send(message)

            response = JSONResponse({"error": "service_frozen"}, status_code=503, headers=headers)
            return await response(scope, receive, deny_upgrade)

        is_api = (gateway_api or second in self._api_prefixes
                  or (first in ("app", "bank", "work") and rest.rstrip("/") in self._portal_api_paths))
        request = Request(scope)
        accept = request.headers.get("accept", "").lower()
        if is_api or "application/json" in accept or "text/event-stream" in accept:
            response = JSONResponse({"error": "service_frozen"}, status_code=503, headers=headers)
        else:
            response = HTMLResponse(_SERVICE_UNAVAILABLE_HTML, status_code=503, headers=headers)
        return await response(scope, receive, send)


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


@_routes.get("/", include_in_schema=False)
def redirect_root():
    return RedirectResponse(url="/app/")


@_routes.get("/manifest.json", include_in_schema=False)
def browser_manifest():
    return JSONResponse(
        {
            "name": "CelesteImperia",
            "start_url": "/",
            "display": "standalone",
            "icons": [{"src": "/favicon.ico", "sizes": "256x256", "type": "image/webp"}],
        },
        media_type="application/manifest+json",
    )


@_routes.get("/favicon.ico", include_in_schema=False)
def browser_favicon():
    return FileResponse(Path(__file__).with_name("assets") / "celeste_coin_256.webp", media_type="image/webp")


@_routes.get("/app", include_in_schema=False)
def redirect_app():
    return RedirectResponse(url="/app/")


@_routes.get("/bank", include_in_schema=False)
def redirect_bank():
    return RedirectResponse(url="/bank/")


@_routes.get("/work", include_in_schema=False)
def redirect_work():
    return RedirectResponse(url="/work/")


@_routes.get("/vault", include_in_schema=False)
def redirect_vault():
    return RedirectResponse(url="/vault/")


@_routes.get("/api/bank/health")
def bank_health():
    return {"status": "ok", "service": "celeste-bank", "mode": "independent-local-gateway"}


@_routes.get("/api/bank/tax-info")
def bank_tax_info():
    from bank_service import gateway_get_tax_info

    return gateway_get_tax_info()


class _VaultDeletePreviewReq(BaseModel):
    username: str


class _VaultDeleteExecuteReq(BaseModel):
    username: str
    confirm_username: str
    reason: str = ""


@_routes.post("/vault/api/account-deletion/preview")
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


@_routes.post("/vault/api/account-deletion/execute")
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


@_routes.post("/vault/api/backup/export")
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


@_routes.post("/vault/api/backup/restore/preview")
async def vault_backup_preview(request: Request):
    async def preview():
        archive, password = await _vault_backup_upload(request)
        result = await run_in_threadpool(_vault_backup_attempts.run, preview_vault_backup, archive, password)
        await run_in_threadpool(audit_vault_backup, _VAULT_PREVIEW_ACTION, True, "OK", required=True)
        return JSONResponse(result, headers=_VAULT_NO_CACHE)

    return await _vault_backup_response(_VAULT_PREVIEW_ACTION, preview)


@_routes.post("/vault/api/backup/restore/execute")
async def vault_backup_restore(request: Request):
    async def restore():
        if request.headers.get("X-Vault-Confirm-Restore") != "true":
            raise _VaultBackupRequestError(400, "CONFIRMATION_REQUIRED", "Konfirmasi restore wajib diberikan.")
        archive, password = await _vault_backup_upload(request)
        token = request.headers.get("X-Vault-Token", "").strip()
        result = await run_in_threadpool(_vault_backup_attempts.run, restore_vault_backup, archive, password, token)
        return JSONResponse(result, headers=_VAULT_NO_CACHE)

    return await _vault_backup_response(_VAULT_RESTORE_ACTION, restore)


def _create_portal_app():
    import gradio as gr

    from bank_portal import bank_demo
    from bank_premium_features import STATEMENT_EXPORT_DIR
    from ui import demo
    from ui_theme import APP_CSS, APP_THEME, BANK_CSS, BANK_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS, WORK_CSS, WORK_THEME
    from vault import VAULT_CSS, VAULT_JS, vault_demo
    from work_office_portal import install_work_office_routes
    from work_portal import WORK_JS, work_demo
    from work_race_portal import router as work_race_router
    from work_shooter_portal import router as work_shooter_router
    from work_tower_portal import router as work_tower_router

    for portal in (demo, bank_demo, work_demo, vault_demo):
        portal.queue()

    app = FastAPI(title="CelesteImperia Local Server", lifespan=_lifespan)
    app.add_middleware(_GlobalFreezeMiddleware)
    install_control_browser(app, SERVER_PORT)
    app.include_router(_routes)
    install_work_office_routes(app)
    app.include_router(work_race_router)
    app.include_router(work_shooter_router)
    app.include_router(work_tower_router)

    mount_params = inspect.signature(gr.mount_gradio_app).parameters
    blocked_sensitive_paths = [DATA_FOLDER]
    bank_mount_kwargs = {"allowed_paths": [STATEMENT_EXPORT_DIR]}
    work_mount_kwargs = {}
    app_mount_kwargs = {"allowed_paths": [USERS_FOLDER]}
    vault_mount_kwargs = {}

    if "blocked_paths" in mount_params:
        bank_mount_kwargs["blocked_paths"] = blocked_sensitive_paths
        work_mount_kwargs["blocked_paths"] = blocked_sensitive_paths
        app_mount_kwargs["blocked_paths"] = blocked_sensitive_paths
        vault_mount_kwargs["blocked_paths"] = blocked_sensitive_paths

    if "show_error" in mount_params:
        for mount_kwargs in (bank_mount_kwargs, work_mount_kwargs, app_mount_kwargs, vault_mount_kwargs):
            mount_kwargs["show_error"] = False

    if "theme" in mount_params:
        bank_mount_kwargs["theme"] = BANK_THEME
        work_mount_kwargs["theme"] = WORK_THEME
        app_mount_kwargs["theme"] = APP_THEME
        vault_mount_kwargs["theme"] = APP_THEME
    if "css" in mount_params:
        bank_mount_kwargs["css"] = BANK_CSS
        work_mount_kwargs["css"] = WORK_CSS
        app_mount_kwargs["css"] = APP_CSS
        vault_mount_kwargs["css"] = VAULT_CSS
    if "js" in mount_params:
        bank_mount_kwargs["js"] = UI_ENHANCE_JS
        work_mount_kwargs["js"] = WORK_JS
        app_mount_kwargs["js"] = UI_ENHANCE_JS
        vault_mount_kwargs["js"] = VAULT_JS
    if "head" in mount_params:
        bank_mount_kwargs["head"] = DARK_MODE_HEAD
        work_mount_kwargs["head"] = DARK_MODE_HEAD
        app_mount_kwargs["head"] = DARK_MODE_HEAD
        vault_mount_kwargs["head"] = DARK_MODE_HEAD

    app = gr.mount_gradio_app(app, bank_demo, path="/bank", **bank_mount_kwargs)
    app = gr.mount_gradio_app(app, work_demo, path="/work", **work_mount_kwargs)
    app = gr.mount_gradio_app(app, demo, path="/app", **app_mount_kwargs)
    app = gr.mount_gradio_app(app, vault_demo, path="/vault", **vault_mount_kwargs)
    app.add_middleware(_LocalhostOnlyVaultMiddleware)
    return app


def _get_portal_app():
    global _portal_app
    with _app_lock:
        if _portal_app is None:
            _portal_app = _create_portal_app()
        return _portal_app


def __getattr__(name):
    if name == "app":
        # Preserve main.app for ASGI consumers without starting Gradio on import.
        return _get_portal_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _serve_portal(paired: bool) -> None:
    import gradio as gr
    import uvicorn

    app = _get_portal_app()
    if paired:
        from control_plane_ipc import BridgeClient, BridgeUnavailable, read_bootstrap

        try:
            control_client = BridgeClient.connect(read_bootstrap())
        except BridgeUnavailable as exc:
            raise SystemExit(str(exc)) from None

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

    if paired:
        from bank_service import set_control_plane_client

        app.state.control_plane_client = control_client
        set_control_plane_client(control_client)
        print(f"Celeste Control Plane : http://control.localhost:{SERVER_PORT}/control/")
        try:
            uvicorn.run(app, host=host, port=SERVER_PORT, workers=1, proxy_headers=False)
        finally:
            set_control_plane_client(None)
            control_client.close()
    else:
        uvicorn.run(app, host=host, port=SERVER_PORT, proxy_headers=False)


if __name__ == "__main__":
    _serve_portal(options.paired_child)
