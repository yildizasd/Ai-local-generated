"""Parser numerik untuk input aplikasi dan pengaturan tersimpan."""

import math
from decimal import Decimal, InvalidOperation


def parse_finite_number(value) -> float:
    if isinstance(value, bool):
        raise ValueError("Nilai harus berupa angka valid.")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Nilai harus berupa angka valid.") from exc
    if not math.isfinite(number):
        raise ValueError("Nilai harus berupa angka terbatas.")
    return number


def parse_whole_number(value) -> int:
    # Decimal menjaga digit input teks sebelum diperiksa dan dikonversi ke int.
    try:
        number = Decimal(value) if isinstance(value, str) else value
        parse_finite_number(number)
        whole = int(number)
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Nilai harus berupa angka bulat.") from exc
    if number != whole:
        raise ValueError("Nilai harus berupa angka bulat.")
    return whole
