"""FastAPI routes mounted ahead of the Gradio Work Hub."""

import logging
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

import work_race_service as race
from work_office_portal import (
    _extract_session_token,
    _parse_json_body,
    _verify_origin_and_csrf,
    compute_office_csrf_token,
)
from work_service import WorkServiceError


router = APIRouter(prefix="/work/api/race", include_in_schema=False)
_logger = logging.getLogger(__name__)


@router.get("/assets/work_race3d.js")
def race_renderer():
    return FileResponse(
        Path(__file__).with_name("assets") / "work_race3d.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


def _response(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def _failure(exc):
    if isinstance(exc, race.RaceError):
        return _response({"error": str(exc)}, exc.status)
    _logger.warning("Layanan Balap Warna sedang tidak tersedia (%s).", type(exc).__name__)
    return _response({"error": "Layanan Balap Warna sementara tidak tersedia."}, 503)


def _state(request, *, admin=False):
    token = _extract_session_token(request)
    try:
        data = race.get_state(token, admin=admin)
        return _response({**data, "csrf": compute_office_csrf_token(token)})
    except (race.RaceError, WorkServiceError, OSError) as exc:
        return _failure(exc)


@router.get("/state")
def race_state(request: Request):
    return _state(request)


@router.get("/admin/config")
def race_admin_config(request: Request):
    return _state(request, admin=True)


def _authorize_mutation(request, token, admin):
    race.authorize_session(token, admin=admin)
    return _verify_origin_and_csrf(request, token)


async def _mutate(request, operation, *, admin=False):
    token = _extract_session_token(request)
    try:
        denied = await run_in_threadpool(_authorize_mutation, request, token, admin)
        if denied is not None:
            return denied
        data, invalid = await _parse_json_body(request)
        if invalid is not None:
            return invalid
        result = await run_in_threadpool(operation, token, data)
        return _response(result)
    except (race.RaceError, WorkServiceError, OSError) as exc:
        return _failure(exc)


def _start(token, data):
    return race.start_race(token, data.get("color"), data.get("amount"), data.get("request_id"))


@router.post("/start")
async def race_start(request: Request):
    return await _mutate(request, _start)


@router.post("/admin/config")
async def race_save_admin_config(request: Request):
    return await _mutate(request, race.update_config, admin=True)


def _pool_transfer(action):
    def run(token, data):
        return race.transfer_race_pool(token, action, data.get("amount"))
    return run


@router.post("/admin/pool/topup")
async def race_admin_pool_topup(request: Request):
    return await _mutate(request, _pool_transfer("top_up"), admin=True)


@router.post("/admin/pool/withdraw")
async def race_admin_pool_withdraw(request: Request):
    return await _mutate(request, _pool_transfer("withdraw"), admin=True)
