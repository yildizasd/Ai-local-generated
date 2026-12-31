"""FastAPI routes for Pertahanan Benteng mounted ahead of the Gradio Work Hub."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import work_shooter_service as shooter
from work_office_portal import (
    _extract_session_token,
    _parse_json_body,
    _verify_origin_and_csrf,
    compute_office_csrf_token,
)
from work_service import WorkServiceError


router = APIRouter(prefix="/work/api/shooter", include_in_schema=False)
_logger = logging.getLogger(__name__)


def _response(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def _failure(exc):
    if isinstance(exc, shooter.ShooterError):
        return _response({"error": str(exc)}, exc.status)
    _logger.warning("Layanan Pertahanan Benteng sedang tidak tersedia (%s).", type(exc).__name__)
    return _response({"error": "Layanan Pertahanan Benteng sementara tidak tersedia."}, 503)


@router.get("/state")
def shooter_state(request: Request):
    token = _extract_session_token(request)
    try:
        role, _ = shooter.resolve_session_role(token)
        data = shooter.get_state(token, admin=(role == "work_admin"))
        return _response({**data, "csrf": compute_office_csrf_token(token)})
    except (shooter.ShooterError, WorkServiceError, OSError) as exc:
        return _failure(exc)


@router.get("/admin/config")
def shooter_admin_config(request: Request):
    token = _extract_session_token(request)
    try:
        data = shooter.get_state(token, admin=True)
        return _response({**data, "csrf": compute_office_csrf_token(token)})
    except (shooter.ShooterError, WorkServiceError, OSError) as exc:
        return _failure(exc)


def _authorize_mutation(request, token, admin):
    shooter.authorize_session(token, admin=admin)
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
    except (shooter.ShooterError, WorkServiceError, OSError) as exc:
        return _failure(exc)


def _start(token, data):
    return shooter.start(token, data.get("difficulty"))


def _stage_clear(token, data):
    return shooter.stage_clear(
        token, data.get("run_id"), data.get("stage_index"), data.get("telemetry")
    )


def _upgrade(token, data):
    return shooter.choose_upgrade(token, data.get("run_id"), data.get("upgrade_choice"))


def _finish(token, data):
    return shooter.finish(
        token, data.get("run_id"), data.get("outcome"), data.get("telemetry")
    )


def _pool_transfer(action):
    def run(token, data):
        return shooter.transfer_shooter_pool(token, action, data.get("amount"))
    return run


@router.post("/start")
async def shooter_start(request: Request):
    return await _mutate(request, _start)


@router.post("/stage-clear")
async def shooter_stage_clear(request: Request):
    return await _mutate(request, _stage_clear)


@router.post("/upgrade")
async def shooter_upgrade(request: Request):
    return await _mutate(request, _upgrade)


@router.post("/finish")
async def shooter_finish(request: Request):
    return await _mutate(request, _finish)


@router.post("/admin/config")
async def shooter_save_admin_config(request: Request):
    return await _mutate(request, shooter.update_config, admin=True)


@router.post("/admin/pool/topup")
async def shooter_admin_pool_topup(request: Request):
    return await _mutate(request, _pool_transfer("topup"), admin=True)


@router.post("/admin/pool/withdraw")
async def shooter_admin_pool_withdraw(request: Request):
    return await _mutate(request, _pool_transfer("withdraw"), admin=True)
