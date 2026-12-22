import inspect
import gradio as gr
import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse, RedirectResponse

from bank_portal import bank_demo
from bank_premium_features import STATEMENT_EXPORT_DIR
from bank_service import gateway_get_tax_info
from config import ENABLE_LAN, OUTPUT_FOLDER, SERVER_PORT
from ui import demo
from ui_theme import APP_CSS, APP_THEME, BANK_CSS, BANK_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS, WORK_CSS, WORK_THEME
from vault import VAULT_CSS, VAULT_JS, vault_demo
from work_portal import WORK_JS, work_demo

demo.queue()
bank_demo.queue()
work_demo.queue()
vault_demo.queue()

app = FastAPI(title="CelesteImperia Local Server")


class _LocalhostOnlyVaultMiddleware:
    """Blokir semua akses ke /vault dan /vault/* dari selain localhost (127.0.0.1 / ::1)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            path = str(scope.get("path") or "")
            if path == "/vault" or path.startswith("/vault/"):
                client = scope.get("client")
                host = str(client[0]) if client else ""
                if host not in ("127.0.0.1", "::1"):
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


_mount_params = inspect.signature(gr.mount_gradio_app).parameters
_bank_mount_kwargs = {"allowed_paths": [STATEMENT_EXPORT_DIR]}
_work_mount_kwargs = {}
_app_mount_kwargs = {"allowed_paths": [OUTPUT_FOLDER]}
_vault_mount_kwargs = {}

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
