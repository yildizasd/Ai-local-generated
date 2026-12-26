"""CLI dispatch and launcher supervision without production listeners."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import signal
import subprocess
import sys
from textwrap import dedent
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, call, patch

import gradio
import uvicorn

import control_plane_ipc as ipc
import run_control_plane as launcher


ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "main.py"


class MainEntrypointTests(unittest.TestCase):
    def test_default_calls_launcher_directly_and_propagates_exit_code(self):
        with (patch.object(sys, "argv", [str(MAIN)]),
              patch.object(launcher, "main", return_value=7) as launch,
              patch.object(subprocess, "Popen") as spawn,
              patch.object(uvicorn, "run") as serve,
              self.assertRaises(SystemExit) as result):
            runpy.run_path(str(MAIN), run_name="__main__")

        self.assertEqual(result.exception.code, 7)
        launch.assert_called_once_with()
        spawn.assert_not_called()
        serve.assert_not_called()

    def run_portal_cli(self, flag):
        demo = SimpleNamespace(queue=lambda: None)
        stubs = {
            "bank_portal": SimpleNamespace(bank_demo=demo),
            "bank_premium_features": SimpleNamespace(STATEMENT_EXPORT_DIR=""),
            "ui": SimpleNamespace(demo=demo),
            "vault": SimpleNamespace(VAULT_CSS="", VAULT_JS="", vault_demo=demo),
            "work_portal": SimpleNamespace(WORK_JS="", work_demo=demo),
        }
        with (patch.dict(sys.modules, stubs), patch.object(sys, "argv", [str(MAIN), flag]),
              patch.object(gradio, "mount_gradio_app", side_effect=lambda app, *_a, **_kw: app),
              patch.object(launcher, "main") as launch,
              patch.object(subprocess, "Popen") as spawn,
              patch.object(ipc, "read_bootstrap") as read_bootstrap,
              patch.object(ipc.BridgeClient, "connect") as connect,
              patch.object(uvicorn, "run") as serve, redirect_stdout(StringIO())):
            runpy.run_path(str(MAIN), run_name="__main__")

        launch.assert_not_called()
        spawn.assert_not_called()
        serve.assert_called_once()
        self.assertEqual(serve.call_args.kwargs["port"], 7860)
        self.assertFalse(serve.call_args.kwargs["proxy_headers"])
        return serve.call_args, read_bootstrap, connect

    def test_standalone_serves_portal_without_bootstrap_or_ipc(self):
        serve, read_bootstrap, connect = self.run_portal_cli("--standalone")
        self.assertFalse(hasattr(serve.args[0].state, "control_plane_client"))
        read_bootstrap.assert_not_called()
        connect.assert_not_called()

    def test_paired_child_bootstraps_once_and_never_relaunches(self):
        serve, read_bootstrap, connect = self.run_portal_cli("--paired-child")
        self.assertEqual(serve.kwargs["workers"], 1)
        read_bootstrap.assert_called_once_with()
        connect.assert_called_once_with(read_bootstrap.return_value)
        self.assertIs(serve.args[0].state.control_plane_client, connect.return_value)
        connect.return_value.close.assert_called_once_with()

    def test_cold_import_opens_no_socket_or_ipc_and_starts_no_process(self):
        script = dedent("""\
            import sys
            from unittest.mock import patch

            def prevent_io(event, args):
                if event in {'subprocess.Popen', 'socket.__new__', 'socket.bind', 'socket.connect'}:
                    raise AssertionError(event)

            sys.addaudithook(prevent_io)
            from control_plane_ipc import BridgeClient
            with patch.object(BridgeClient, 'connect') as connect:
                import main
                connect.assert_not_called()
            assert 'gradio' not in sys.modules
        """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class LauncherTests(unittest.TestCase):
    def test_ctrl_c_stops_and_waits_for_both_peers(self):
        bootstrap = bytes(range(64))
        vault, portal = MagicMock(), MagicMock()
        for peer in (vault, portal):
            peer.poll.return_value = None

        def interrupt(_seconds):
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        with (patch.object(launcher.secrets, "token_bytes", return_value=bootstrap),
              patch.object(subprocess, "Popen", side_effect=[vault, portal]) as spawn,
              patch.object(launcher, "sleep", side_effect=interrupt)):
            self.assertEqual(launcher.main(), 0)

        if sys.platform == "win32":
            group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            group = {"start_new_session": True}
        spawn.assert_has_calls([
            call([sys.executable, "-B", str(ROOT / "vault.py"), ipc.PAIRED_FLAG], stdin=subprocess.PIPE, **group),
            call([sys.executable, "-B", str(MAIN), "--paired-child"], stdin=subprocess.PIPE, **group),
        ])
        for peer in (vault, portal):
            with self.subTest(peer=peer):
                peer.stdin.__enter__.return_value.write.assert_called_once_with(bootstrap)
                peer.stdin.__exit__.assert_called_once()
                if sys.platform == "win32":
                    peer.send_signal.assert_called_once_with(signal.CTRL_BREAK_EVENT)
                else:
                    peer.terminate.assert_called_once_with()
                peer.wait.assert_called_once_with(timeout=5)
                peer.kill.assert_not_called()
