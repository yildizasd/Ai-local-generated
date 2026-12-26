from pathlib import Path

from PIL import Image

_CHECKPOINT = Path(r"D:\Models\GFPGAN\GFPGANv1.4.pth")
_restorer = None


def release_cached_restorer():
    """Lepas cache GFPGAN saat antrean render terkunci."""
    global _restorer
    had_restorer = _restorer is not None
    _restorer = None
    return had_restorer


def get_restorer():
    """Load GFPGAN sekali saja, simpan di cache (mirip pola model_loader.py)"""
    global _restorer
    if _restorer is None:
        if not _CHECKPOINT.is_file():
            raise FileNotFoundError("Checkpoint GFPGAN tidak tersedia.")

        from gfpgan import GFPGANer

        _restorer = GFPGANer(
            model_path=str(_CHECKPOINT),
            upscale=1,           # 1 = jangan upscale, cuma perbaiki wajah
            arch="clean",
            channel_multiplier=2,
            bg_upsampler=None,   # None = background tidak diubah, cuma wajah
        )
    return _restorer


def restore_face(pil_image: Image.Image) -> Image.Image:
    """Terima gambar PIL, kembalikan versi wajah-diperbaiki (juga PIL)"""
    restorer = get_restorer()

    import cv2
    import numpy as np

    img_bgr = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    _, _, restored_bgr = restorer.enhance(
        img_bgr, has_aligned=False, only_center_face=False, paste_back=True,
    )
    restored_rgb = cv2.cvtColor(restored_bgr, cv2.COLOR_BGR2RGB)
    return Image.fromarray(restored_rgb)