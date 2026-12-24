import cv2
import numpy as np
from PIL import Image

_restorer = None

def get_restorer():
    """Load GFPGAN sekali saja, simpan di cache (mirip pola model_loader.py)"""
    global _restorer
    if _restorer is None:
        from gfpgan import GFPGANer
        _restorer = GFPGANer(
            # Sarankan download manual dulu ke D: supaya tidak numpuk di C:
            # Download dari: https://github.com/TencentARC/GFPGAN/releases/download/v1.3.4/GFPGANv1.4.pth
            # Taruh di: D:\Models\GFPGAN\GFPGANv1.4.pth
            model_path=r"D:\Models\GFPGAN\GFPGANv1.4.pth",
            upscale=1,           # 1 = jangan upscale, cuma perbaiki wajah
            arch="clean",
            channel_multiplier=2,
            bg_upsampler=None,   # None = background tidak diubah, cuma wajah
        )
    return _restorer


def restore_face(pil_image: Image.Image) -> Image.Image:
    """Terima gambar PIL, kembalikan versi wajah-diperbaiki (juga PIL)"""
    restorer = get_restorer()
    img_bgr = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    _, _, restored_bgr = restorer.enhance(
        img_bgr, has_aligned=False, only_center_face=False, paste_back=True,
    )
    restored_rgb = cv2.cvtColor(restored_bgr, cv2.COLOR_BGR2RGB)
    return Image.fromarray(restored_rgb)