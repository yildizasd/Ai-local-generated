"""Authenticated, single-connection IPC on the paired Vault's loopback listener."""

import asyncio
from dataclasses import dataclass, field
import hmac
import json
import logging
import os
import re
import secrets
import socket
import stat
import sys
from threading import Event, Lock
from time import monotonic, sleep
from typing import TYPE_CHECKING, Literal

from starlette.websockets import WebSocket, WebSocketDisconnect

if TYPE_CHECKING:
    from control_plane import ControlAuthority


HOST = "127.0.0.1"
PORT = 7861
IPC_PATH = "/_ipc/control-plane"
PAIRED_FLAG = "--paired-control-plane"
VERSION = 1
TIMEOUT = 2.0
MAX_FRAME_BYTES = 4096
_MAX_SEQUENCE = 2**63 - 1
_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_OPERATION = re.compile(r"[a-z_]{1,48}")
_SIGNED_FIELDS = {"version", "kind", "main_boot", "vault_boot", "op", "seq", "nonce", "body"}
_SHORT_COMMIT_OPERATIONS = (
    "request_work_shop_elevation", "execute_work_shop_recover",
    "request_work_coin_elevation", "execute_work_coin_adjust",
    "execute_work_economy_policy",
)
_COMMIT_OPERATIONS = frozenset((
    "execute_action", "execute_freeze", "execute_bank_freeze", "request_app_elevation",
    "execute_billing_reconcile", "request_billing_elevation",
    "execute_app_override", "request_app_override_elevation",
    "execute_bank_session_revoke", "request_bank_session_elevation",
    "execute_bank_payment_reconcile", "request_bank_payment_elevation",
    "execute_bank_balance_adjust", "request_bank_balance_elevation",
    "execute_work_session_revoke", "request_work_session_elevation",
    "execute_work_admin_session_revoke",
    *_SHORT_COMMIT_OPERATIONS,
))

# The WebSocket library can log complete frames at DEBUG.
_silent_websocket_log = logging.Logger("control_plane_ipc.transport", level=logging.CRITICAL)
_silent_websocket_log.addHandler(logging.NullHandler())
_silent_websocket_log.propagate = False


class BridgeUnavailable(Exception):
    """The pair must be relaunched before IPC can be used again."""


class InvalidFrame(Exception):
    pass


@dataclass(frozen=True)
class BridgeCredentials:
    secret: bytes = field(repr=False)
    main_boot: str
    vault_boot: str


def read_bootstrap() -> BridgeCredentials:
    """Read the launcher's one-shot binary packet from inherited stdin."""
    with sys.stdin.buffer as pipe:
        if not stat.S_ISFIFO(os.fstat(pipe.fileno()).st_mode):
            raise BridgeUnavailable("Control Plane bootstrap requires a pipe")
        if os.name == "nt":
            import msvcrt

            msvcrt.setmode(pipe.fileno(), os.O_BINARY)
        packet = pipe.read(65)
    if len(packet) != 64 or packet[32:48] == packet[48:64]:
        raise BridgeUnavailable("Invalid Control Plane bootstrap")
    return BridgeCredentials(packet[:32], packet[32:48].hex(), packet[48:64].hex())


def _encode(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _signature(credentials: BridgeCredentials, fields: dict) -> str:
    return hmac.digest(credentials.secret, b"celeste-control-ipc\x00" + _encode(fields), "sha256").hex()


def sign_frame(credentials: BridgeCredentials, kind: str, op: str, seq: int, nonce: str, body: dict) -> bytes:
    fields = {
        "version": VERSION, "kind": kind, "main_boot": credentials.main_boot, "vault_boot": credentials.vault_boot,
        "op": op, "seq": seq, "nonce": nonce, "body": body,
    }
    return _encode({**fields, "mac": _signature(credentials, fields)})


def verify_frame(credentials: BridgeCredentials, raw: bytes, kind: str, seq: int) -> dict:
    if type(raw) is not bytes or len(raw) > MAX_FRAME_BYTES:
        raise InvalidFrame
    try:
        frame = json.loads(raw)
        if type(frame) is not dict or set(frame) != _SIGNED_FIELDS | {"mac"} or _encode(frame) != raw:
            raise InvalidFrame
    except (ValueError, RecursionError):
        raise InvalidFrame from None
    mac = frame.pop("mac")
    if (type(mac) is not str or not _HEX64.fullmatch(mac)
            or type(frame["version"]) is not int or frame["version"] != VERSION
            or frame["kind"] != kind or frame["main_boot"] != credentials.main_boot
            or frame["vault_boot"] != credentials.vault_boot or type(frame["seq"]) is not int
            or frame["seq"] != seq or not 0 <= seq <= _MAX_SEQUENCE
            or type(frame["op"]) is not str or not _OPERATION.fullmatch(frame["op"])
            or type(frame["nonce"]) is not str or not _HEX32.fullmatch(frame["nonce"])
            or type(frame["body"]) is not dict
            or not hmac.compare_digest(mac, _signature(credentials, frame))):
        raise InvalidFrame
    return frame


async def _receive(websocket: WebSocket) -> bytes:
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect
    return message.get("bytes")


class BridgeServer:
    def __init__(self, authority: "ControlAuthority", credentials: BridgeCredentials, *, port: int = PORT):
        self.authority = authority
        self.credentials = credentials
        self.host_header = f"{HOST}:{port}"
        self._claimed = False

    def install(self, app) -> None:
        app.add_api_websocket_route(IPC_PATH, self.handle)

    async def handle(self, websocket: WebSocket) -> None:
        if (self._claimed or websocket.client is None or websocket.client.host != HOST
                or websocket.headers.getlist("host") != [self.host_header] or "origin" in websocket.headers
                or websocket.url.query):
            await websocket.close(code=1008)
            return
        attached = False
        credentials = self.credentials
        try:
            await websocket.accept()
            challenge = secrets.token_hex(16)
            await websocket.send_bytes(sign_frame(credentials, "hello", "attach", 0, challenge, {}))
            raw = await asyncio.wait_for(_receive(websocket), TIMEOUT)
            request = verify_frame(credentials, raw, "request", 0)
            if request["op"] != "attach" or request["body"] != {"challenge": challenge} or self._claimed:
                return
            self._claimed = True
            attached = self.authority.bind_bridge()
            if not attached:
                return
            await websocket.send_bytes(sign_frame(credentials, "reply", "attach", 0, request["nonce"], {"ok": True}))
            await self._serve(websocket)
        except Exception:
            # The transport has no error payload or traceback containing message fields.
            pass
        finally:
            cleanup = None
            if attached:
                self.authority.mark_bridge_lost()
                cleanup = asyncio.create_task(asyncio.to_thread(self.authority.drop_bridge))
            try:
                await websocket.close(code=1008)
            except (RuntimeError, WebSocketDisconnect, OSError):
                pass
            finally:
                if cleanup is not None:
                    await asyncio.shield(cleanup)

    async def _serve(self, websocket: WebSocket) -> None:
        sequence = 1
        next_sweep = monotonic() + 1.0
        incoming = asyncio.create_task(_receive(websocket))
        try:
            while True:
                ready, _ = await asyncio.wait((incoming,), timeout=max(0, next_sweep - monotonic()))
                if not ready:
                    delay = await asyncio.wait_for(asyncio.to_thread(self.authority.expire), TIMEOUT)
                    next_sweep = monotonic() + delay
                    continue
                request = verify_frame(self.credentials, incoming.result(), "request", sequence)
                incoming = asyncio.create_task(_receive(websocket))
                decision = asyncio.create_task(asyncio.to_thread(self.authority.peer_call, request["op"], request["body"]))
                try:
                    ready, _ = await asyncio.wait(
                        (incoming, decision), timeout=TIMEOUT, return_when=asyncio.FIRST_COMPLETED,
                    )
                    # A valid peer waits for the reply before sending its next request.
                    # Reading concurrently also detects a disconnect during a slow operation.
                    if incoming.done() or decision not in ready:
                        self.authority.mark_bridge_lost()
                        raise InvalidFrame
                    body = decision.result()
                    await websocket.send_bytes(
                        sign_frame(self.credentials, "reply", request["op"], sequence, request["nonce"], body),
                    )
                    sequence += 1
                finally:
                    decision.cancel()
                    await asyncio.gather(decision, return_exceptions=True)
        finally:
            incoming.cancel()
            await asyncio.gather(incoming, return_exceptions=True)


class BridgeClient:
    def __init__(self, credentials: BridgeCredentials, connection, transport: socket.socket, timeout: float):
        self._credentials = credentials
        self._connection = connection
        self._transport = transport
        self._timeout = timeout
        self._sequence = 0
        self._lock = Lock()
        self._closed = Event()

    @classmethod
    def connect(cls, credentials: BridgeCredentials, *, port: int = PORT, startup_timeout: float = 30,
                timeout: float = TIMEOUT) -> "BridgeClient":
        try:
            from websockets.sync.client import connect
        except ImportError:
            raise BridgeUnavailable("Paired IPC requires the websockets sync client") from None

        deadline = monotonic() + startup_timeout
        while True:
            try:
                transport = socket.create_connection((HOST, port), timeout=min(timeout, max(0.001, deadline - monotonic())))
                break
            except OSError:
                if monotonic() >= deadline:
                    raise BridgeUnavailable("Paired Vault is unavailable") from None
                sleep(0.05)
        client = None
        try:
            # Limit TCP connection setup without timing out the WebSocket receiver while idle.
            transport.settimeout(None)
            connection = connect(
                f"ws://{HOST}:{port}{IPC_PATH}", sock=transport, open_timeout=timeout,
                close_timeout=0.2, compression=None, max_size=MAX_FRAME_BYTES,
                max_queue=4, logger=_silent_websocket_log,
            )
            client = cls(credentials, connection, transport, timeout)
            hello = verify_frame(credentials, connection.recv(timeout=timeout), "hello", 0)
            if hello["op"] != "attach" or hello["body"] != {}:
                raise InvalidFrame
            reply = client._exchange("attach", {"challenge": hello["nonce"]}, monotonic() + timeout)
            if reply.keys() != {"ok"} or reply["ok"] is not True:
                raise InvalidFrame
            return client
        except Exception:
            if client is not None:
                client.close()
            else:
                transport.close()
            raise BridgeUnavailable("Could not authenticate paired Vault") from None

    def _exchange(self, op: str, body: dict, deadline: float) -> dict:
        sequence = self._sequence
        nonce = secrets.token_hex(16)
        message = sign_frame(self._credentials, "request", op, sequence, nonce, body)
        if len(message) > MAX_FRAME_BYTES or monotonic() >= deadline:
            raise InvalidFrame
        self._connection.send(message)
        raw = self._connection.recv(timeout=max(0, deadline - monotonic()))
        reply = verify_frame(self._credentials, raw, "reply", sequence)
        if (reply["op"] != op or not hmac.compare_digest(reply["nonce"], nonce)
                or self._closed.is_set() or monotonic() >= deadline):
            raise InvalidFrame
        self._sequence += 1
        return reply["body"]

    def call(self, operation: str, body: dict) -> dict:
        started = monotonic()
        deadline = started + self._timeout
        if not self._lock.acquire(timeout=self._timeout):
            self.close()
            raise BridgeUnavailable("Paired Vault IPC timed out")
        try:
            if self._closed.is_set():
                raise BridgeUnavailable("Paired Vault IPC is closed")
            if operation in _COMMIT_OPERATIONS and type(body.get("commit_deadline")) is float:
                commit_limit = deadline
                if operation in _SHORT_COMMIT_OPERATIONS:
                    from control_plane import ACTION_COMMIT_SECONDS

                    commit_limit = min(commit_limit, started + ACTION_COMMIT_SECONDS)
                body = {**body, "commit_deadline": min(commit_limit, body["commit_deadline"])}
            return self._exchange(operation, body, deadline)
        except Exception:
            self.close()
            raise BridgeUnavailable("Paired Vault IPC failed") from None
        finally:
            self._lock.release()

    def allows(self, token: str, capability: str = "control.status.read") -> bool:
        if (type(token) is not str or not 1 <= len(token) <= 128 or not token.isascii()
                or type(capability) is not str or not 1 <= len(capability) <= 64 or not capability.isascii()):
            return False
        try:
            return self.call("check", {"token": token, "capability": capability}).get("ok") is True
        except BridgeUnavailable:
            return False

    def portal_requests_allowed(self, *, scope: Literal["global", "/app", "/work"] = "global") -> bool:
        try:
            status = self.call("freeze_status", {})
        except BridgeUnavailable:
            return False
        if type(status) is not dict or status.get("ok") is not True or status.get("frozen") is not False:
            return False
        if scope == "/app":
            app = status.get("app_freeze")
            return type(app) is dict and app.get("frozen") is False and app.get("effective_frozen") is False
        if scope == "/work":
            work = status.get("work_freeze")
            return type(work) is dict and work.get("frozen") is False and work.get("effective_frozen") is False
        return scope == "global"

    def bank_freeze_status(self) -> dict:
        try:
            return self.call("bank_freeze_status", {})
        except BridgeUnavailable:
            return {"ok": False}

    def bank_requests_allowed(self, *, surface: Literal["web", "gateway"] = "web") -> bool:
        status = self.bank_freeze_status()
        if status.get("ok") is not True or status.get("global_frozen") is not False:
            return False
        bank = status.get("bank_freeze")
        if type(bank) is not dict:
            return False
        state = bank.get("state")
        effective_state = bank.get("effective_state")
        if surface == "web":
            return (state == "normal" and effective_state == "normal"
                    and bank.get("frozen") is False and bank.get("effective_frozen") is False
                    and bank.get("web_frozen") is False)
        if surface == "gateway":
            return (state in ("normal", "web_only") and effective_state == state
                    and bank.get("gateway_frozen") is False)
        return False

    def execute_bank_freeze(
        self,
        *,
        token: str,
        capability: str,
        vault_epoch: int,
        mode: str,
        confirmation: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_bank_freeze", {
            "capability": capability,
            "token": token,
            "vault_epoch": vault_epoch,
            "mode": mode,
            "confirmation": confirmation,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def execute_work_freeze(
        self,
        *,
        token: str,
        capability: str,
        vault_epoch: int,
        confirmation: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_freeze", {
            "capability": capability,
            "token": token,
            "vault_epoch": vault_epoch,
            "confirmation": confirmation,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def request_bank_payment_elevation(self, *, token: str, commit_deadline: float) -> dict:
        return self.call("request_bank_payment_elevation", {
            "token": token,
            "commit_deadline": commit_deadline,
        })

    def check_bank_payment_elevation(self, *, token: str) -> dict:
        return self.call("check_bank_payment_elevation", {"token": token})

    def revoke_bank_payment_elevation(self, *, token: str) -> dict:
        return self.call("revoke_bank_payment_elevation", {"token": token})

    def execute_bank_payment_reconcile(
        self,
        *,
        token: str,
        vault_epoch: int,
        bank_payment_elevation_id: str,
        operation: str,
        target_id: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_bank_payment_reconcile", {
            "token": token,
            "vault_epoch": vault_epoch,
            "bank_payment_elevation_id": bank_payment_elevation_id,
            "operation": operation,
            "target_id": target_id,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def request_bank_balance_elevation(self, *, token: str, commit_deadline: float) -> dict:
        return self.call("request_bank_balance_elevation", {
            "token": token,
            "commit_deadline": commit_deadline,
        })

    def check_bank_balance_elevation(self, *, token: str) -> dict:
        return self.call("check_bank_balance_elevation", {"token": token})

    def revoke_bank_balance_elevation(self, *, token: str) -> dict:
        return self.call("revoke_bank_balance_elevation", {"token": token})

    def execute_bank_balance_adjust(
        self,
        *,
        token: str,
        vault_epoch: int,
        bank_balance_elevation_id: str,
        target_id: str,
        direction: str,
        amount_rp: int,
        reason: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_bank_balance_adjust", {
            "token": token,
            "vault_epoch": vault_epoch,
            "bank_balance_elevation_id": bank_balance_elevation_id,
            "target_id": target_id,
            "direction": direction,
            "amount_rp": amount_rp,
            "reason": reason,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def request_work_session_elevation(self, *, token: str, commit_deadline: float) -> dict:
        return self.call("request_work_session_elevation", {
            "token": token,
            "commit_deadline": commit_deadline,
        })

    def check_work_session_elevation(self, *, token: str) -> dict:
        return self.call("check_work_session_elevation", {"token": token})

    def revoke_work_session_elevation(self, *, token: str) -> dict:
        return self.call("revoke_work_session_elevation", {"token": token})

    def execute_work_session_revoke(
        self,
        *,
        token: str,
        vault_epoch: int,
        work_session_elevation_id: str,
        target_id: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_work_session_revoke", {
            "token": token,
            "vault_epoch": vault_epoch,
            "work_session_elevation_id": work_session_elevation_id,
            "target_id": target_id,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def execute_work_admin_session_revoke(
        self,
        *,
        token: str,
        vault_epoch: int,
        target_id: str,
        confirmation: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_work_admin_session_revoke", {
            "token": token,
            "vault_epoch": vault_epoch,
            "target_id": target_id,
            "confirmation": confirmation,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def request_work_shop_elevation(self, *, token: str, commit_deadline: float) -> dict:
        return self.call("request_work_shop_elevation", {"token": token, "commit_deadline": commit_deadline})

    def check_work_shop_elevation(self, *, token: str) -> dict:
        return self.call("check_work_shop_elevation", {"token": token})

    def revoke_work_shop_elevation(self, *, token: str) -> dict:
        return self.call("revoke_work_shop_elevation", {"token": token})

    def execute_work_shop_recover(
        self,
        *,
        token: str,
        vault_epoch: int,
        work_shop_elevation_id: str,
        target_id: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_work_shop_recover", {
            "token": token,
            "vault_epoch": vault_epoch,
            "work_shop_elevation_id": work_shop_elevation_id,
            "target_id": target_id,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def request_work_coin_elevation(self, *, token: str, commit_deadline: float) -> dict:
        return self.call("request_work_coin_elevation", {"token": token, "commit_deadline": commit_deadline})

    def check_work_coin_elevation(self, *, token: str) -> dict:
        return self.call("check_work_coin_elevation", {"token": token})

    def revoke_work_coin_elevation(self, *, token: str) -> dict:
        return self.call("revoke_work_coin_elevation", {"token": token})

    def execute_work_coin_adjust(
        self,
        *,
        token: str,
        vault_epoch: int,
        work_coin_elevation_id: str,
        target_id: str,
        direction: str,
        amount_coin: int,
        reason: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_work_coin_adjust", {
            "token": token,
            "vault_epoch": vault_epoch,
            "work_coin_elevation_id": work_coin_elevation_id,
            "target_id": target_id,
            "direction": direction,
            "amount_coin": amount_coin,
            "reason": reason,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def execute_work_economy_policy(
        self,
        *,
        token: str,
        vault_epoch: int,
        policy: dict[str, int],
        confirmation: str,
        idempotency_key: str,
        commit_deadline: float,
    ) -> dict:
        return self.call("execute_work_economy_policy", {
            "token": token,
            "vault_epoch": vault_epoch,
            "policy": policy,
            "confirmation": confirmation,
            "idempotency_key": idempotency_key,
            "commit_deadline": commit_deadline,
        })

    def close(self) -> None:
        self._closed.set()
        try:
            self._transport.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._transport.close()
