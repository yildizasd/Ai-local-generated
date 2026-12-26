"""Render lifecycle checks with synthetic caches, images and tokenizer."""

import importlib
import sys
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gradio as gr
from PIL import Image

from render_lifecycle import RenderIdleLifecycle


class RenderIdleTests(unittest.TestCase):
    def setUp(self):
        stubs = {
            "config": SimpleNamespace(
                DEFAULT_NEGATIVE="negative",
                MODELS={"test": {"default_steps": 1, "default_guidance": 1}},
                RENDER_IDLE_UNLOAD_SECONDS=600,
                _state={"pipe": None, "model_name": None},
            ),
            "auth": SimpleNamespace(ensure_user_output_dir=Mock(), get_user_context=Mock()),
            "credit_system": SimpleNamespace(**{
                name: Mock() for name in (
                    "charge_credits", "estimate_cost", "get_balances", "record_gen_time",
                    "record_unlimited_usage", "refund_credits",
                )
            }),
            "settings_store": SimpleNamespace(get_queue_settings=dict, is_model_allowed=Mock(return_value=True)),
        }
        modules_patch = patch.dict(sys.modules, stubs)
        modules = modules_patch.start()
        self.addCleanup(modules_patch.stop)
        for name in ("generator", "model_loader", "face_restore", "prompt_parser"):
            modules.pop(name, None)
        self.generator = importlib.import_module("generator")
        self.loader = sys.modules["model_loader"]
        self.face = sys.modules["face_restore"]
        self.parser = sys.modules["prompt_parser"]
        self.clock = Mock(return_value=0.0)
        self.lifecycle = RenderIdleLifecycle(clock_fn=self.clock)
        self.addCleanup(self.lifecycle.stop)
        self.queue = self.new_queue(10)

    def new_queue(self, timeout):
        return self.generator.RenderQueueManager(
            settings_fn=dict, idle_lifecycle=self.lifecycle, idle_timeout=timeout,
        )

    def advance_clock(self, seconds):
        with self.lifecycle.condition:
            self.clock.return_value += seconds
            self.lifecycle.condition.notify()

    def enqueue(self, username):
        return self.queue.enqueue(username, "pro", "txt2img", "test")

    def test_unloads_both_caches_only_after_queue_drains(self):
        self.loader._state.update(pipe=object(), model_name="test")
        self.loader._img2img_state.update(pipe=object(), model_name="test")
        self.face._restorer = object()
        collected = Event()

        with patch("render_lifecycle.gc.collect", side_effect=collected.set) as collect:
            first, immediate = self.enqueue("first")
            self.assertTrue(immediate)
            self.queue.release_or_cancel(first)
            # A new ticket must cancel the deadline from the first ticket.
            active, immediate = self.enqueue("active")
            self.assertTrue(immediate)
            waiting, immediate = self.enqueue("waiting")
            self.assertFalse(immediate)
            self.advance_clock(20)
            self.assertFalse(collected.wait(0.1))
            self.assertIsNotNone(self.loader._state["pipe"])
            self.assertIsNotNone(self.face._restorer)
            self.queue.release_or_cancel(active)
            self.assertTrue(waiting.turn_event.is_set())
            self.advance_clock(20)
            self.assertFalse(collected.wait(0.1))

            self.queue.release_or_cancel(waiting)
            self.advance_clock(9)
            self.assertFalse(collected.wait(0.1))
            self.advance_clock(1)
            self.assertTrue(collected.wait(3))
            collect.assert_called_once_with()

        self.assertEqual(self.loader._state, {"pipe": None, "model_name": None})
        self.assertEqual(self.loader._img2img_state, {"pipe": None, "model_name": None})
        self.assertIsNone(self.face._restorer)

    def test_shutdown_cancels_pending_cleanup_and_joins_worker(self):
        self.face._restorer = object()
        with patch("render_lifecycle.gc.collect") as collect:
            ticket, _ = self.enqueue("first")
            self.queue.release_or_cancel(ticket)
            worker = self.lifecycle._worker
            self.assertTrue(worker.daemon)
            self.lifecycle.stop()
            self.assertFalse(worker.is_alive())
            self.advance_clock(20)
            ticket, _ = self.enqueue("second")
            self.queue.release_or_cancel(ticket)
            self.assertIsNone(self.lifecycle._worker)
            collect.assert_not_called()
        self.assertIsNotNone(self.face._restorer)

    def test_zero_timeout_disables_worker(self):
        self.queue = self.new_queue(0)
        self.face._restorer = object()
        ticket, _ = self.enqueue("first")
        self.queue.release_or_cancel(ticket)
        self.advance_clock(20)
        self.assertIsNone(self.lifecycle._worker)
        self.assertIsNotNone(self.face._restorer)

    def test_worker_recovers_after_gc_failure(self):
        self.face._restorer = object()
        failed = Event()
        recovered = Event()

        def fail_gc():
            failed.set()
            raise RuntimeError("private detail")

        with self.assertLogs("uvicorn.error.render_idle", level="WARNING") as logs:
            with patch("render_lifecycle.gc.collect", side_effect=fail_gc):
                ticket, _ = self.enqueue("first")
                self.queue.release_or_cancel(ticket)
                self.advance_clock(10)
                self.assertTrue(failed.wait(3))
                # Wait for the cleanup attempt to release the lock after the exception.
                with self.lifecycle.condition:
                    self.assertIsNone(self.face._restorer)
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("private detail", logs.output[0])
        worker = self.lifecycle._worker
        self.face._restorer = object()
        with patch("render_lifecycle.gc.collect", side_effect=recovered.set):
            ticket, _ = self.enqueue("second")
            self.queue.release_or_cancel(ticket)
            self.advance_clock(10)
            self.assertTrue(recovered.wait(3))
        self.assertIs(self.lifecycle._worker, worker)
        self.assertIsNone(self.face._restorer)

    def test_missing_gfpgan_keeps_original_render_without_loading_dependencies(self):
        image = Image.new("RGB", (64, 64), (40, 100, 180))
        torch = SimpleNamespace(Generator=Mock(), inference_mode=nullcontext)
        pipe = Mock(return_value=SimpleNamespace(images=[image]))
        parsed = SimpleNamespace(loras=[], wildcards=[], emphasis=[], truncated=False,
                                 main_prompt="test", negative_prompt="", token_count=3)
        context = (
            {"username": "tester", "tier": "pro", "role": "user"},
            {"allow_face_restore": True, "allow_seed_edit": True},
            True,
        )

        with TemporaryDirectory(prefix="celeste-render-") as temp, ExitStack() as stack:
            for name, value in {
                "get_user_context": Mock(return_value=context),
                "_prepare_prompt": Mock(return_value=(parsed, "test")),
                "_validate_and_compute_txt2img_count": Mock(return_value=(0, 1, "")),
                "load_pipeline": Mock(return_value=pipe),
                "ensure_user_output_dir": Mock(return_value=temp),
                "_render_queue": self.new_queue(0),
            }.items():
                stack.enter_context(patch.object(self.generator, name, value))
            stack.enter_context(patch.object(self.face, "_CHECKPOINT", Path(temp) / "GFPGANv1.4.pth"))
            stack.enter_context(patch.dict(sys.modules, {"torch": torch, "gfpgan": None, "cv2": None}))
            with self.assertLogs("generator", level="ERROR") as logs:
                frames = list(self.generator.generate(
                    "session", "test", "test", "", 1, 1, 64, 64, 7, 1, True,
                    progress=Mock(),
                ))
            self.assertIs(frames[-1][0][0], image)
            self.assertIn("Catatan: Pemulihan wajah gagal.", frames[-1][1])
            self.assertIn("FileNotFoundError", logs.output[0])
            self.assertNotIn(temp, logs.output[0])
            saved_image, = Path(temp).glob("*.png")
            with Image.open(saved_image) as saved:
                self.assertEqual(saved.tobytes(), image.tobytes())
            self.assertIsNone(self.face._restorer)

    def test_tokenizer_is_created_once_and_keeps_encoding_and_fallback(self):
        tokenizer = Mock()
        tokenizer.encode.return_value = [1, 2, 3, 4]
        load_tokenizer = Mock(return_value=tokenizer)
        transformers = SimpleNamespace(CLIPTokenizer=SimpleNamespace(from_pretrained=load_tokenizer))
        self.assertIsNone(self.parser._parser_instance)
        with TemporaryDirectory(prefix="celeste-parser-") as temp, patch.dict(
            sys.modules, {"transformers": transformers},
        ):
            parser = self.parser.get_parser(temp)
            self.assertIs(self.parser.get_parser(temp), parser)
            self.assertEqual(self.parser.get_token_status("test")["count"], 4)
            tokenizer.encode.assert_called_once_with("test", add_special_tokens=True)
            tokenizer.encode.side_effect = ValueError
            self.assertEqual(self.parser.get_token_status(" 1234567890 ")["count"], 4)
            self.assertEqual(self.parser.get_token_status("")["count"], 0)
            load_tokenizer.assert_called_once_with("openai/clip-vit-large-patch14")

    def test_missing_diffusion_weights_return_generic_render_error(self):
        with TemporaryDirectory(prefix="celeste-missing-model-") as temp, ExitStack() as stack:
            missing = Path(temp) / "missing.safetensors"
            stack.enter_context(patch.dict(self.loader.MODELS["test"], type="safetensors", path=str(missing)))
            user_context = (
                {"username": "tester", "tier": "pro", "role": "user"},
                {"allow_seed_edit": True},
                True,
            )
            for name, value in {
                "get_user_context": Mock(return_value=user_context),
                "_prepare_prompt": Mock(return_value=(Mock(), "test")),
                "_validate_and_compute_txt2img_count": Mock(return_value=(0, 1, "")),
                "_render_queue": self.new_queue(0),
            }.items():
                stack.enter_context(patch.object(self.generator, name, value))
            stack.enter_context(patch.dict(sys.modules, {"torch": SimpleNamespace(), "diffusers": None}))
            with self.assertLogs("generator", level="ERROR"), self.assertRaises(gr.Error) as error:
                list(self.generator.generate(
                    "session", "test", "test", "", 1, 1, 64, 64, 7, 1, False,
                    progress=Mock(),
                ))
            self.assertEqual(error.exception.message, "Model belum dapat dimuat. Silakan coba lagi atau pilih model lain.")
            self.assertIsNone(self.loader._state["pipe"])
