"""Gradio account pickers backed by a refreshable list of choices."""

import gradio as gr


def account_choices_update(choices, selected=None):
    values = [choice[1] if isinstance(choice, (tuple, list)) else choice for choice in choices]
    return gr.update(choices=choices, value=selected if selected in values else None)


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
