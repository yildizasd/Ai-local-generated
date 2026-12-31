"""FastAPI routes for Menara Taktis mounted ahead of the Gradio Work Hub."""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import work_tower_service as tower
from work_office_portal import (
    _extract_session_token,
    _parse_json_body,
    _verify_origin_and_csrf,
    compute_office_csrf_token,
)
from work_service import WorkServiceError


router = APIRouter(prefix="/work/api/tower", include_in_schema=False)
_logger = logging.getLogger(__name__)


def _response(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def _failure(exc):
    if isinstance(exc, tower.TowerError):
        return _response({"error": str(exc)}, exc.status)
    _logger.warning("Layanan Menara Taktis sedang tidak tersedia (%s).", type(exc).__name__)
    return _response({"error": "Layanan Menara Taktis sementara tidak tersedia."}, 503)


@router.get("/state")
def tower_state(request: Request):
    token = _extract_session_token(request)
    try:
        role, _ = tower.resolve_session_role(token)
        data = tower.get_state(token, admin=(role == "work_admin"))
        return _response({**data, "csrf": compute_office_csrf_token(token)})
    except (tower.TowerError, WorkServiceError, OSError) as exc:
        return _failure(exc)


@router.get("/admin/config")
def tower_admin_config(request: Request):
    token = _extract_session_token(request)
    try:
        data = tower.get_state(token, admin=True)
        return _response({**data, "csrf": compute_office_csrf_token(token)})
    except (tower.TowerError, WorkServiceError, OSError) as exc:
        return _failure(exc)


def _authorize_mutation(request, token, admin):
    tower.authorize_session(token, admin=admin)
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
    except (tower.TowerError, WorkServiceError, OSError) as exc:
        return _failure(exc)


def _start(token, _data):
    return tower.start(token)


def _place(token, data):
    tier = data["tier"] if "tier" in data else 1
    return tower.place_unit(
        token,
        data.get("run_id"),
        data.get("slot_id"),
        data.get("unit_type"),
        tier,
        claim_kills=data.get("claim_kills"),
        rally_x=data.get("rally_x"),
        rally_y=data.get("rally_y"),
        rally_path_id=data.get("rally_path_id"),
    )


def _rally(token, data):
    return tower.set_army_rally(
        token,
        data.get("run_id"),
        data.get("slot_id"),
        data.get("rally_x"),
        data.get("rally_y"),
        rally_path_id=data.get("rally_path_id"),
    )


def _wave_kills(token, data):
    return tower.claim_wave_kills(
        token,
        data.get("run_id"),
        data.get("wave_index"),
        data.get("kills"),
    )


def _sell(token, data):
    return tower.sell_unit(token, data.get("run_id"), data.get("slot_id"))


def _wave_start(token, data):
    return tower.start_wave(token, data.get("run_id"), data.get("wave_index"))


def _wave_clear(token, data):
    return tower.wave_clear(
        token, data.get("run_id"), data.get("wave_index"), data.get("telemetry")
    )


def _finish(token, data):
    return tower.finish(token, data.get("run_id"), data.get("outcome"))


def _pool_transfer(action):
    def run(token, data):
        return tower.transfer_tower_pool(token, action, data.get("amount"))
    return run


@router.post("/start")
async def tower_start(request: Request):
    return await _mutate(request, _start)


@router.post("/place")
async def tower_place(request: Request):
    return await _mutate(request, _place)


@router.post("/rally")
async def tower_rally(request: Request):
    return await _mutate(request, _rally)


@router.post("/sell")
async def tower_sell(request: Request):
    return await _mutate(request, _sell)


@router.post("/wave-start")
async def tower_wave_start(request: Request):
    return await _mutate(request, _wave_start)


@router.post("/wave-kills")
async def tower_wave_kills(request: Request):
    return await _mutate(request, _wave_kills)


@router.post("/wave-clear")
async def tower_wave_clear(request: Request):
    return await _mutate(request, _wave_clear)


@router.post("/finish")
async def tower_finish(request: Request):
    return await _mutate(request, _finish)


@router.post("/admin/config")
async def tower_save_admin_config(request: Request):
    return await _mutate(request, tower.update_config, admin=True)


@router.post("/admin/pool/topup")
async def tower_admin_pool_topup(request: Request):
    return await _mutate(request, _pool_transfer("topup"), admin=True)


@router.post("/admin/pool/withdraw")
async def tower_admin_pool_withdraw(request: Request):
    return await _mutate(request, _pool_transfer("withdraw"), admin=True)
