"""Control Plane integration over real subprocess pipes and loopback sockets."""

import http.client
import json
from pathlib import Path
import secrets
import socket
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from uuid import uuid4

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from control_plane_ipc import (
    BridgeClient, BridgeCredentials, BridgeUnavailable, HOST, IPC_PATH, read_bootstrap,
    sign_frame, verify_frame,
)
from run_control_plane import start_peer, stop_peer


WORKER = "import runpy; runpy.run_path(sys.argv.pop(1), run_name='__main__')"
BUNDLE = {"bundle": "Observer"}
CAPABILITY = "control.status.read"
MANAGEMENT_PATH = "/bridge-test"


def worker_command(role, port, *args):
    return [
        sys.executable, "-B", "-c", "import sys; " + WORKER, str(Path(__file__).resolve()),
        role, str(port), *map(str, args),
    ]


def free_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def post(port, body, path=MANAGEMENT_PATH):
    conn = http.client.HTTPConnection(HOST, port, timeout=3)
    try:
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        return response.status, json.loads(raw)
    finally:
        conn.close()


def wait_ready(peer, port):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        if peer.poll() is not None:
            raise RuntimeError(f"Test peer exited with code {peer.returncode}")
        try:
            if post(port, {"op": "ready"}) == (200, {"ok": True}):
                return
        except OSError:
            sleep(0.04)
    raise RuntimeError("Test peer was not ready")


def authority_worker(port, root, credentials, fake_response):
    from fastapi import FastAPI
    from starlette.websockets import WebSocket
    import uvicorn

    import time

    sys.modules["config"] = SimpleNamespace(DATA_FOLDER=str(root), USERS_FOLDER=str(root / "users"))
    import control_plane
    import dev_vault
    from control_plane_ipc import BridgeServer

    now = 10_000.0
    delay = 0.0
    dev_vault.time = SimpleNamespace(monotonic=lambda: now, time=time.time, sleep=time.sleep)
    control_plane.monotonic = lambda: now
    master = "synthetic Control Plane fixture password"
    if dev_vault.vault_exists():
        ok, _, vault_token = dev_vault.unlock_vault(master)
    else:
        ok, _, vault_token, _ = dev_vault.initialize_vault(master, master)
    assert ok
    authority = control_plane.ControlAuthority()
    peer_call = authority.peer_call

    def slow_check(operation, body):
        if operation == "check" and delay:
            sleep(delay)
        return peer_call(operation, body)

    authority.peer_call = slow_check
    audit_path = dev_vault.VAULT_AUDIT_LOG_PATH
    app = FastAPI()

    if fake_response:
        @app.websocket(IPC_PATH)
        async def fake_peer(ws: WebSocket):
            await ws.accept()
            nonce = secrets.token_hex(16)
            await ws.send_bytes(sign_frame(credentials, "hello", "attach", 0, nonce, {}))
            attach = verify_frame(credentials, await ws.receive_bytes(), "request", 0)
            await ws.send_bytes(sign_frame(credentials, "reply", "attach", 0, attach["nonce"], {"ok": True}))
            request = verify_frame(credentials, await ws.receive_bytes(), "request", 1)
            wrong_key = BridgeCredentials(secrets.token_bytes(32), credentials.main_boot, credentials.vault_boot)
            signer = wrong_key if fake_response == "mac" else credentials
            reply_nonce = nonce if fake_response == "nonce" else request["nonce"]
            await ws.send_bytes(sign_frame(signer, "reply", request["op"], 1, reply_nonce, {"ok": True}))
            await ws.close()
    else:
        BridgeServer(authority, credentials, port=port).install(app)

    @app.post(MANAGEMENT_PATH)
    def management(body: dict):
        nonlocal now, delay, vault_token
        operation = body["op"]
        token = vault_token if body.get("operator", True) else "invalid"
        if operation == "ready":
            return {"ok": True}
        if operation == "approve":
            return {"ok": authority.approve(token, body["request_id"], body["pairing_code"])}
        if operation == "reject":
            return {"ok": authority.reject(token, body["request_id"])}
        if operation == "revoke":
            return {"ok": authority.revoke(token, body["request_id"])}
        if operation == "ttl":
            try:
                return {"ok": authority.set_ttl_minutes(token, body["value"])}
            except ValueError:
                return {"ok": False}
        if operation == "advance":
            now += body["seconds"]
            return {"ok": True}
        if operation == "activity":
            return {"ok": dev_vault.is_vault_unlocked(vault_token)}
        if operation == "lock":
            authority.lock_vault(token)
            return {"ok": True}
        if operation == "unlock":
            unlocked, _, vault_token = dev_vault.unlock_vault(master)
            return {"ok": unlocked}
        if operation == "delay":
            delay = body["seconds"]
            return {"ok": True}
        if operation == "audit_failure":
            dev_vault.VAULT_AUDIT_LOG_PATH = str(root) if body["enabled"] else audit_path
            return {"ok": True}
        if operation == "invalid_audit_schema":
            try:
                dev_vault.record_control_plane_audit(
                    body["event_type"], body["outcome"], CAPABILITY, body["correlation_id"],
                )
            except ValueError:
                return {"ok": False}
            return {"ok": True}
        if operation == "state":
            with authority._lock:
                return {
                    "epoch": authority.vault_epoch,
                    "bridge_live": authority._live.is_set(),
                    "last_activity": dev_vault._vault_sessions.get(vault_token, {}).get("last_activity"),
                    "grants": [grant.state for grant in authority._grants.values()],
                    "sessions": [session.state for session in authority._sessions.values()],
                }
        return {"ok": False}

    uvicorn.run(app, host=HOST, port=port, proxy_headers=False, log_level="critical", access_log=False,
                ws_max_size=4096, ws_per_message_deflate=False, workers=1)


def main_worker(port, vault_port, credentials):
    from fastapi import FastAPI
    import uvicorn

    try:
        bridge = BridgeClient.connect(credentials, port=vault_port, startup_timeout=0.3)
    except BridgeUnavailable:
        raise SystemExit(72) from None
    app = FastAPI()

    @app.post(MANAGEMENT_PATH)
    def management(body: dict):
        operation = body["op"]
        if operation == "ready":
            return {"ok": True}
        if operation == "check":
            return {"ok": bridge.allows(body["body"]["token"])}
        return bridge.call(operation, body["body"])

    try:
        uvicorn.run(app, host=HOST, port=port, proxy_headers=False, log_level="critical", access_log=False, workers=1)
    finally:
        bridge.close()


class ControlPlaneBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="celeste-control-")
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.port = free_port()
        self.new_bootstrap()

    def new_bootstrap(self):
        self.bootstrap = secrets.token_bytes(64)
        self.credentials = BridgeCredentials(
            self.bootstrap[:32], self.bootstrap[32:48].hex(), self.bootstrap[48:64].hex(),
        )

    def start_vault(self, fake_response=""):
        self.vault = start_peer(worker_command("authority", self.port, self.data, fake_response), self.bootstrap)
        self.addCleanup(stop_peer, self.vault)
        wait_ready(self.vault, self.port)

    def start_client(self, **options):
        self.client = BridgeClient.connect(self.credentials, port=self.port, **options)
        self.addCleanup(self.client.close)
        self.peer = self.client.call

    def local(self, op, **data):
        status, result = post(self.port, {"op": op, **data})
        self.assertEqual(status, 200)
        return result

    def new_request(self):
        result = self.peer("request", BUNDLE)
        self.assertIs(result["ok"], True)
        self.assertEqual(result["bundle"], "Observer")
        return {key: result[key] for key in ("request_id", "pairing_code")}

    def approve_grant(self, request):
        self.assertEqual(self.local("approve", **request), {"ok": True})
        result = self.peer("poll", {"request_id": request["request_id"]})
        self.assertEqual(result["state"], "approved")
        self.assertEqual(result["grant_state"], "issued")
        return result["grant_id"]

    def redeem(self, grant_id):
        result = self.peer("redeem", {"grant_id": grant_id})
        self.assertIs(result["ok"], True)
        self.assertEqual(result["capability"], CAPABILITY)
        return result["token"]

    def check(self, token):
        return self.peer("check", {"token": token, "capability": CAPABILITY})["ok"]

    def test_unauthenticated_spoofed_and_replayed_handshakes_are_rejected(self):
        self.start_vault()
        self.assertEqual(post(self.port, BUNDLE, IPC_PATH)[0], 404)
        self.assertFalse(self.local("approve", request_id="invalid", pairing_code="invalid")["ok"])
        url = f"ws://{HOST}:{self.port}{IPC_PATH}"
        for headers in ({"Origin": "http://127.0.0.1"}, {"Host": "spoof.invalid"}):
            with self.assertRaises(InvalidStatus):
                connect(url, additional_headers=headers, open_timeout=2)

        replay = None
        for forgery in ("missing", "wrong_mac", "body", "wrong_boot", "replay"):
            with self.subTest(forgery=forgery), connect(url, open_timeout=2) as ws:
                hello = verify_frame(self.credentials, ws.recv(timeout=2), "hello", 0)
                body = {"challenge": hello["nonce"]}
                credentials = self.credentials
                if forgery == "wrong_boot":
                    credentials = BridgeCredentials(credentials.secret, uuid4().hex, credentials.vault_boot)
                message = sign_frame(credentials, "request", "attach", 0, secrets.token_hex(16), body)
                tampered = json.loads(message)
                if forgery == "missing":
                    tampered.pop("mac")
                if forgery == "wrong_mac":
                    tampered["mac"] = "0" * 64
                if forgery == "body":
                    replay = message
                    tampered["body"]["challenge"] = "0" * 32
                ws.send(replay if forgery == "replay" else json.dumps(
                    tampered, sort_keys=True, separators=(",", ":"),
                ).encode())
                with self.assertRaises(ConnectionClosed):
                    ws.recv(timeout=2)
        self.start_client()
        self.assertFalse(self.check("unknown"))

    def test_client_refuses_forged_signature_and_reply_nonce(self):
        for forgery in ("mac", "nonce"):
            with self.subTest(forgery=forgery):
                self.start_vault(fake_response=forgery)
                self.start_client()
                self.assertFalse(self.client.allows("synthetic session"))
                with self.assertRaises(BridgeUnavailable):
                    self.client.call("request", BUNDLE)
                stop_peer(self.vault)

    def test_signed_main_peer_cannot_act_as_operator(self):
        self.start_vault()
        self.start_client()
        request = self.new_request()
        for op in ("approve", "reject", "revoke", "set_ttl", "lock"):
            self.assertEqual(self.peer(op, request), {"ok": False})
        self.assertFalse(self.local("approve", **request, operator=False)["ok"])
        self.assertFalse(self.local("approve", **{**request, "pairing_code": "invalid"})["ok"])
        self.assertEqual(self.peer("poll", {"request_id": request["request_id"]})["state"], "pending")

    def test_observer_approval_redeems_once_and_access_is_live(self):
        self.start_vault()
        self.start_client()
        request = self.new_request()
        self.assertFalse(self.check("unknown"))
        self.assertEqual(self.peer("request", {"bundle": "Admin"}), {"ok": False})
        grant = self.approve_grant(request)
        token = self.redeem(grant)
        self.assertTrue(self.client.allows(token))
        self.assertFalse(self.client.allows(token, "control.status.write"))
        self.assertEqual(self.peer("check", {"token": token, "capability": "control.status.write"}), {"ok": False})
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})
        result = self.peer("poll", {"request_id": request["request_id"]})
        self.assertEqual(result, {"ok": True, "state": "approved", "grant_state": "consumed"})

    def test_replaying_signed_ipc_invalidates_channel(self):
        self.start_vault()
        self.start_client()
        token = self.redeem(self.approve_grant(self.new_request()))
        ws = self.client._connection
        sequence = self.client._sequence
        raw = sign_frame(self.credentials, "request", "check", sequence, secrets.token_hex(16),
                         {"token": token, "capability": CAPABILITY})
        ws.send(raw)
        self.assertEqual(verify_frame(self.credentials, ws.recv(timeout=2), "reply", sequence)["body"], {"ok": True})
        ws.send(raw)
        with self.assertRaises(ConnectionClosed):
            ws.recv(timeout=2)
        self.assertFalse(self.client.allows(token))
        with self.assertRaises(BridgeUnavailable):
            self.start_client()

    def test_reject_cancel_and_revoke_take_effect_at_once(self):
        self.start_vault()
        self.start_client()
        for op, state in (("reject", "rejected"), ("cancel", "cancelled")):
            request = self.new_request()
            body = {"request_id": request["request_id"]}
            result = self.local(op, **body) if op == "reject" else self.peer(op, body)
            self.assertEqual(result, {"ok": True})
            self.assertFalse(self.local("approve", **request)["ok"])
            self.assertEqual(self.peer("poll", body), {"ok": True, "state": state})
        request = self.new_request()
        grant = self.approve_grant(request)
        self.assertTrue(self.local("revoke", request_id=request["request_id"])["ok"])
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})
        request = self.new_request()
        token = self.redeem(self.approve_grant(request))
        self.assertTrue(self.check(token))
        self.assertTrue(self.local("revoke", request_id=request["request_id"])["ok"])
        self.assertFalse(self.check(token))

    def test_idle_boundary_and_passive_checks_do_not_refresh_activity(self):
        self.start_vault()
        self.start_client()
        token = self.redeem(self.approve_grant(self.new_request()))
        epoch = self.local("state")["epoch"]
        for seconds in (200, 399.99):
            self.local("advance", seconds=seconds)
            self.assertTrue(self.check(token))
            self.assertEqual(self.local("state")["last_activity"], 10_000)
        self.local("advance", seconds=0.01)
        self.assertFalse(self.check(token))
        state = self.local("state")
        self.assertEqual(state["epoch"], epoch + 1)
        self.assertEqual(state["sessions"], ["revoked"])
        self.assertIsNone(state["last_activity"])
        self.assertTrue(self.local("unlock")["ok"])
        self.assertFalse(self.check(token))
        self.redeem(self.approve_grant(self.new_request()))
        self.local("advance", seconds=600)
        deadline = monotonic() + 2
        while self.local("state")["epoch"] == epoch + 1 and monotonic() < deadline:
            sleep(0.02)
        self.assertEqual(self.local("state")["epoch"], epoch + 2)

    def test_absolute_ttl_boundary_and_forward_only_setting(self):
        self.start_vault()
        self.start_client()
        request = self.new_request()
        grant = self.approve_grant(request)
        self.assertEqual(self.local("ttl", value=30), {"ok": True})
        token = self.redeem(grant)
        second = self.redeem(self.approve_grant(self.new_request()))
        self.local("advance", seconds=500)
        self.assertTrue(self.local("activity")["ok"])
        self.local("advance", seconds=399.99)
        self.assertTrue(self.check(token))
        self.local("advance", seconds=0.01)
        self.assertFalse(self.check(token))
        self.assertTrue(self.check(second))

    def test_expired_request_and_grant_cannot_be_used(self):
        self.start_vault()
        self.start_client()
        request = self.new_request()
        self.local("advance", seconds=300)
        self.assertFalse(self.local("approve", **request)["ok"])
        self.assertEqual(self.peer("poll", {"request_id": request["request_id"]})["state"], "expired")
        request = self.new_request()
        grant = self.approve_grant(request)
        self.local("advance", seconds=60)
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})
        self.assertEqual(self.peer("poll", {"request_id": request["request_id"]})["grant_state"], "expired")

    def test_manual_lock_revokes_grants_and_sessions_even_when_audit_fails(self):
        self.start_vault()
        self.start_client()
        grant = self.approve_grant(self.new_request())
        token = self.redeem(self.approve_grant(self.new_request()))
        epoch = self.local("state")["epoch"]
        self.local("audit_failure", enabled=True)
        self.local("lock")
        self.assertFalse(self.check(token))
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})
        self.assertEqual(self.local("state")["epoch"], epoch + 1)

    def test_unreachable_and_timed_out_ipc_fail_closed(self):
        with self.assertRaises(BridgeUnavailable):
            self.start_client(startup_timeout=0.15)
        self.start_vault()
        self.start_client(timeout=0.4)
        token = self.redeem(self.approve_grant(self.new_request()))
        self.local("delay", seconds=3)
        self.assertFalse(self.client.allows(token))
        self.assertFalse(self.client.allows(token))
        deadline = monotonic() + 1
        while self.local("state")["bridge_live"] and monotonic() < deadline:
            sleep(0.02)
        self.assertFalse(self.local("state")["bridge_live"])
        with self.assertRaises(BridgeUnavailable):
            self.start_client()

    def test_main_process_death_revokes_authority_state_and_prevents_reattach(self):
        self.start_vault()
        port = free_port()
        peer = start_peer(worker_command("main", port, self.port), self.bootstrap)
        self.addCleanup(stop_peer, peer)
        wait_ready(peer, port)
        self.peer = lambda op, body: post(port, {"op": op, "body": body})[1]
        token = self.redeem(self.approve_grant(self.new_request()))
        grant = self.approve_grant(self.new_request())
        pending = self.new_request()
        self.assertTrue(self.check(token))
        stop_peer(peer)
        deadline = monotonic() + 3
        state = self.local("state")
        while (state["bridge_live"] or state["sessions"] != ["revoked"]) and monotonic() < deadline:
            sleep(0.02)
            state = self.local("state")
        self.assertFalse(state["bridge_live"])
        self.assertEqual(state["sessions"], ["revoked"])
        self.assertIn("revoked", state["grants"])
        self.assertFalse(self.local("approve", **pending)["ok"])
        old_packet = self.bootstrap
        for packet in (old_packet, old_packet[:32] + secrets.token_bytes(16) + old_packet[48:]):
            restarted = start_peer(worker_command("main", port, self.port), packet)
            self.addCleanup(stop_peer, restarted)
            self.assertEqual(restarted.wait(timeout=10), 72)
        stop_peer(self.vault)
        self.new_bootstrap()
        self.start_vault()
        self.start_client()
        self.assertFalse(self.client.allows(token))
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})

    def test_vault_process_death_and_restart_reject_old_cookie_and_grant(self):
        self.start_vault()
        self.start_client()
        token = self.redeem(self.approve_grant(self.new_request()))
        grant = self.approve_grant(self.new_request())
        stale_client = self.client
        stop_peer(self.vault)
        self.assertFalse(stale_client.allows(token))
        self.new_bootstrap()
        self.start_vault()
        with self.assertRaises(BridgeUnavailable):
            BridgeClient.connect(stale_client._credentials, port=self.port)
        self.start_client()
        self.assertFalse(self.client.allows(token))
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})
        self.assertFalse(stale_client.allows(token))

    def test_ttl_requires_strict_integer_syntax_and_inclusive_range(self):
        self.start_vault()
        self.start_client()
        for value in (True, False, 15.0, 15.5, "15.0", "1.5e1", "15e0", 1.5e1, 14, 31, "14", "31", None, "１５"):
            with self.subTest(value=value):
                self.assertFalse(self.local("ttl", value=value)["ok"])
        for value in (15, 30, "15", "30"):
            self.assertTrue(self.local("ttl", value=value)["ok"])

    def test_audit_allowlist_and_required_write_failure(self):
        self.start_vault()
        self.start_client()
        request = self.new_request()
        self.local("audit_failure", enabled=True)
        self.assertFalse(self.local("approve", **request)["ok"])
        self.assertEqual(self.peer("poll", {"request_id": request["request_id"]})["state"], "pending")
        self.local("audit_failure", enabled=False)
        grant = self.approve_grant(request)
        self.local("audit_failure", enabled=True)
        self.assertEqual(self.peer("redeem", {"grant_id": grant}), {"ok": False})
        self.local("audit_failure", enabled=False)
        token = self.redeem(grant)
        self.local("audit_failure", enabled=True)
        self.assertTrue(self.local("revoke", request_id=request["request_id"])["ok"])
        self.assertFalse(self.check(token))
        self.local("audit_failure", enabled=False)
        next_request = self.new_request()
        self.assertTrue(self.local("reject", request_id=next_request["request_id"])["ok"])
        log = (self.data / "dev_vault_audit.jsonl").read_bytes()
        for sensitive in (token, grant, request["request_id"], request["pairing_code"],
                          self.credentials.secret.hex(), self.credentials.main_boot, self.credentials.vault_boot):
            self.assertFalse(sensitive.encode() in log)
        events = [event for line in log.splitlines() if (event := json.loads(line))["action"].startswith("CONTROL_")]
        self.assertEqual([event["action"] for event in events], ["CONTROL_APPROVE", "CONTROL_ISSUE", "CONTROL_REJECT"])
        for event, outcome in zip(events, ("approved", "issued", "rejected")):
            self.assertEqual(set(event["details"]), {"outcome", "capability", "correlation_id"})
            self.assertEqual(event["details"]["outcome"], outcome)
            self.assertEqual(event["details"]["capability"], CAPABILITY)
        self.assertEqual(events[0]["details"]["correlation_id"], events[1]["details"]["correlation_id"])
        self.assertFalse(self.local(
            "invalid_audit_schema", event_type="issue", outcome="issued", correlation_id=request["request_id"],
        )["ok"])


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] in ("authority", "main"):
        role, port, *args = sys.argv[1:-1]
        credentials = read_bootstrap()
        if role == "authority":
            authority_worker(int(port), Path(args[0]), credentials, args[1])
        else:
            main_worker(int(port), int(args[0]), credentials)
    else:
        unittest.main()
