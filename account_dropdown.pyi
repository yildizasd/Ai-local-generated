"""Gradio account pickers backed by a refreshable list of choices."""

from collections.abc import Iterable
from typing import Any

import gradio as gr


def account_choices_update(
    choices: Iterable[object], selected: object = None,
) -> dict[str, Any]: ...


class AccountDropdown(gr.Dropdown):
    def get_block_name(self):
        return "dropdown"

    def preprocess(self, payload):
        if payload is not None and (
            not isinstance(payload, str) or not any(payload == value for _, value in self.choices)
        ):
            gr.Warning("Pilihan akun sudah tidak tersedia. Silakan pilih kembali.")
            return None
        return super().preprocess(payload)
    from typing import Callable, Literal, Sequence, Any, TYPE_CHECKING
    from gradio.blocks import Block
    if TYPE_CHECKING:
        from gradio.components import Timer
        from gradio.components.base import Component
