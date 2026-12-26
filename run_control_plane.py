"""Launch and supervise the two Control Plane peers as a single pair."""

from contextlib import ExitStack
from pathlib import Path
import secrets
import signal
import subprocess
import sys
from time import sleep

from control_plane_ipc import PAIRED_FLAG


PAIRED_CHILD_FLAG = "--paired-child"


def start_peer(command: list[str], bootstrap: bytes, *, flag: str = PAIRED_FLAG) -> subprocess.Popen:
    """Pass bootstrap only through the child's inherited anonymous stdin pipe."""
    # Give the supervisor ownership of shutdown and allow targeted Ctrl+Break on Windows.
    if sys.platform == "win32":
        process_group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        process_group = {"start_new_session": True}
    peer = subprocess.Popen([*command, flag], stdin=subprocess.PIPE, **process_group)
    try:
        with peer.stdin as pipe:
            pipe.write(bootstrap)
    except BaseException:
        stop_peer(peer)
        raise
    return peer


def stop_peer(peer: subprocess.Popen) -> None:
    if peer.poll() is None:
        if sys.platform == "win32":
            try:
                peer.send_signal(signal.CTRL_BREAK_EVENT)
            except OSError:
                # A launcher without an attached console cannot deliver Ctrl+Break.
                peer.terminate()
        else:
            peer.terminate()
    try:
        peer.wait(timeout=5)
    except subprocess.TimeoutExpired:
        peer.kill()
        peer.wait()


def main() -> int:
    root = Path(__file__).resolve().parent
    stopping = False

    def request_stop(_signum, _frame):
        # Let process creation and cleanup finish even if the console sends another signal.
        nonlocal stopping
        stopping = True

    with ExitStack() as cleanup:
        stop_signals = [signal.SIGINT, signal.SIGTERM]
        if sys.platform == "win32":
            stop_signals.append(signal.SIGBREAK)
        for signum in stop_signals:
            previous = signal.signal(signum, request_stop)
            cleanup.callback(signal.signal, signum, previous)

        peers = []
        try:
            bootstrap = secrets.token_bytes(64)
            for script, flag in (("vault.py", PAIRED_FLAG), ("main.py", PAIRED_CHILD_FLAG)):
                if stopping:
                    return 0
                peer = start_peer([sys.executable, "-B", str(root / script)], bootstrap, flag=flag)
                cleanup.callback(stop_peer, peer)
                peers.append(peer)
            del bootstrap
            while not stopping:
                for peer in peers:
                    code = peer.poll()
                    if code is not None:
                        return code if code > 0 else 1
                sleep(0.1)
            return 0
        except KeyboardInterrupt:
            return 0
        except OSError:
            print("Gagal memulai pasangan Control Plane.", file=sys.stderr)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
