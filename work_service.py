"""Backend Celeste Work Hub dengan saldo Celeste Coin dan login kartu debit."""
import base64
import copy
import io
import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import secrets
import time
from time import sleep as _retry_sleep
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from heapq import nlargest
from decimal import Decimal
from functools import lru_cache, wraps
from typing import Dict, List, Optional, Tuple

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None

import bank_service as _bank_service
from bank_service import (
    BANK_GATEWAY_UNAVAILABLE_MSG,
    WORK_JOBS,
    gateway_check_card_binding,
    gateway_verify_debit_card,
    is_bank_gateway_available,
)
WORK_PORTAL_UNAVAILABLE_MSG = (
    "Layanan Celeste Work Hub sedang tidak tersedia sementara. Silakan coba lagi nanti."
)
SLOT_POOL_INSUFFICIENT_MSG = (
    "Kas bandar Slot Mini belum mencukupi untuk menutup potensi hadiah maksimum taruhan ini. "
    "Silakan turunkan nominal taruhan atau coba lagi nanti."
)


def get_control_plane_client():
    """Ambil referensi klien IPC Control Plane yang terpasang pada bank_service."""
    getter = getattr(_bank_service, "get_control_plane_client", None)
    if not callable(getter):
        raise RuntimeError("get_control_plane_client tidak tersedia.")
    return getter()


def is_work_portal_available() -> bool:
    """Pemeriksaan ringan fail-closed status Freeze `/work`.

    - Standalone (`client is None`): True.
    - Paired: True hanya bila `client.portal_requests_allowed(scope="/work") is True`.
    - Work Freeze, Global Freeze, IPC putus, atau error: False (fail-closed).
    - Tidak mengambil lock file dan tidak memuat/memodifikasi disk.
    """
    try:
        client = get_control_plane_client()
    except Exception:
        return False
    if client is None:
        return True
    try:
        checker = getattr(client, "portal_requests_allowed", None)
        if not callable(checker):
            return False
        return checker(scope="/work") is True
    except Exception:
        return False
from config import DATA_FOLDER
from file_lock import DynamicCrossProcessRLock, write_bytes_atomic, write_json_atomic, write_text_atomic
from numeric_input import parse_finite_number, parse_whole_number
from session_expiry import SESSION_TTL, prune_expired_sessions, session_deadline
from shop_journal import JOURNAL_NAME, recover_shop_journal
import work_coin_pool
from work_economy_policy import (
    MAX_DAILY_MISSION_COIN, MAX_STARTER_COIN, MAX_WORK_COIN_ADJUST_AMOUNT,
    WORK_ECONOMY_CONFIG_PATH, WORK_ECONOMY_OVERRIDES_NAME,
    base_work_economy_policy, parse_work_economy_override,
)

# Path penyimpanan independen Celeste Work Hub
WORK_USERS_PATH = os.path.join(DATA_FOLDER, "work_users.json")
WORK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "work_sessions.json")
WORK_PROFILES_PATH = os.path.join(DATA_FOLDER, "work_profiles.json")
WORK_SETTINGS_PATH = os.path.join(DATA_FOLDER, "work_settings.json")
WORK_SECRET_PATH = os.path.join(DATA_FOLDER, ".work_browser_secret")

ECONOMY_VERSION = 2
INBOX_RETENTION_DAYS = 30

# Urutan saat kedua lock diperlukan oleh Work, Vault, atau Shop.
_bank_auth_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(WORK_PROFILES_PATH), ".bank.lock")
)
_work_lock = DynamicCrossProcessRLock(
    lambda: os.path.join(os.path.dirname(WORK_PROFILES_PATH), ".work.lock")
)
_logger = logging.getLogger(__name__)
_PBKDF2_ITERATIONS = 150_000  # harus sama persis dengan dev_vault.py
_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")

_MAX_BET_COIN = 10_000_000
_PACKAGE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,24}$")
MAX_BET_OPTIONS = 12
MAX_MULTI_PACKAGES = 8
DEFAULT_MULTI_PACKAGES: List[dict] = [
    {"id": "pkg_1", "count": 5, "price_coin": 5, "enabled": True},
    {"id": "pkg_2", "count": 10, "price_coin": 10, "enabled": True},
]
SLOT_SKINS = ("imperial_gold", "cyber_neon", "emerald_royale", "midnight_obsidian")
SLOT_REEL_STYLES = ("classic", "metallic_gold", "neon_glow")
SLOT_SPIN_SPEEDS = ("fast", "normal", "dramatic")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_RNG_OUTCOMES = (
    ("mega", "mega_jackpot", 27),
    ("triple", "jackpot", 20),
    ("straight", "straight", 8),
    ("double", "double", 2),
)

SLOT_RNG_PRESETS = {}
for _preset, _mode, _probabilities in (
    ("fair", "fair", (0.1, 0.9, 1.6, 27.0)),
    ("generous", "custom", (0.4, 1.1, 2.0, 20.0)),
    ("balanced", "custom", (0.2, 0.95, 2.2, 22.75)),
    ("strict", "custom", (0.05, 0.4, 1.0, 33.95)),
):
    SLOT_RNG_PRESETS[_preset] = {
        "slot_rng_mode": _mode,
        **{f"slot_prob_{key}_pct": pct for (key, _, _), pct in zip(_RNG_OUTCOMES, _probabilities)},
    }

MAX_RECENT_ACTIVITY = 30
MAX_AUDIT_LOG = 300

_BATCH_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_BATCH_MODELS = (
    "Deliberate v3",
    "Deliberate v6",
    "DreamShaper 8",
    "DreamShaper 8 LCM",
    "epiCRealism",
)

# ═══════════════════════════════════════════════════════════════
# KATALOG KARIER, BADGE, XP & DEFAULT PENGATURAN EKONOMI
# ═══════════════════════════════════════════════════════════════

CAREER_RANKS: List[Tuple[int, str, int, float]] = [
    (1, "Intern", 0, 1.0),
    (2, "Junior Creator", 150, 1.0),
    (3, "Creative Specialist", 400, 1.0),
    (4, "Senior Operator", 800, 1.0),
    (5, "Studio Lead", 1_400, 1.0),
    (6, "Imperia Director", 2_300, 1.0),
]

BADGE_CATALOG: List[dict] = [
    {
        "id": "first_paycheck",
        "title": "Gaji Pertama",
        "desc": "Selesaikan tugas atau putar Slot Mini pertama Anda.",
        "tag": "Pemula",
    },
    {
        "id": "curate_pro",
        "title": "Prompt Curator",
        "desc": "Lulus 5 tantangan Kurasi Prompt AI.",
        "tag": "Kurasi",
    },
    {
        "id": "quiz_whiz",
        "title": "Quiz Master",
        "desc": "Jawab benar 5 Kuis Kreatif.",
        "tag": "Kuis",
    },
    {
        "id": "batch_sniper",
        "title": "Batch Sniper",
        "desc": "Verifikasi akurat 5 Kode Batch Operator.",
        "tag": "Presisi",
    },
    {
        "id": "slot_enthusiast",
        "title": "Lucky Spinner",
        "desc": "Lakukan 10 kali putaran Slot Mini.",
        "tag": "Slot",
    },
    {
        "id": "jackpot_hunter",
        "title": "Jackpot Hunter",
        "desc": "Raih kombinasi 3 angka kembar di Slot Mini.",
        "tag": "Langka",
    },
    {
        "id": "streak_3",
        "title": "Konsisten 3 Hari",
        "desc": "Capai streak aktivitas kerja 3 hari berturut-turut.",
        "tag": "Dedikasi",
    },
    {
        "id": "senior_rank",
        "title": "Senior Operator",
        "desc": "Naik ke pangkat Level 4 (Senior Operator).",
        "tag": "Karier",
    },
]

QUICK_JOB_XP: Dict[str, int] = {
    "review_prompt": 10,
    "kurasi_gambar": 14,
    "desain_mini": 18,
    "shift_malam": 25,
}

DEFAULT_WORK_ECONOMY = {'economy_version': 2,
 'idr_per_coin': 1000,
 'cashout_fee_pct': 10,
 'min_cashout_coin': 100,
 'starter_coin': 25,
 'daily_cap_coin': 50,
 'tab_rules': {'tugas_cepat': {'reward_coin': 1,
                               'cost_coin': 0,
                               'max_per_day': 4,
                               'cooldown_seconds': 15},
               'kurasi_prompt': {'reward_coin': 5,
                                 'cost_coin': 0,
                                 'max_per_day': 4,
                                 'max_skips_per_day': 2},
               'kuis_kreatif': {'reward_coin': 4,
                                'cost_coin': 0,
                                'max_per_day': 4,
                                'max_skips_per_day': 2},
               'verifikasi_batch': {'reward_coin': 5,
                                    'cost_coin': 0,
                                    'max_per_day': 2,
                                    'min_completion_seconds': 5,
                                    'rate_limit_seconds': 2}},
 'slot_mini': {'min_bet_coin': 1}}

DEFAULT_WORK_SETTINGS = {
    "economy_version": ECONOMY_VERSION,
    "event_banner": "",
    "mission_rewards_coin": {},
    "curate_xp": 35,
    "quiz_xp": 30,
    "batch_xp": 35,
    "portal_title": "CELESTE WORK HUB",
    "portal_tagline": "Selesaikan tugas dan mainkan Slot Mini dengan Celeste Coin.",
    "slot_title": "CELESTE MINI SLOT | 3-REEL ANGKA ACAK",
    "slot_button_text": "PUTAR SLOT SEKARANG",
    "slot_skin": "imperial_gold",
    "slot_custom_accent": "",
    "slot_reel_style": "classic",
    "slot_spin_speed": "normal",
    "slot_confetti_enabled": True,
    "slot_near_miss_enabled": True,
    "slot_sound_default": True,
    "slot_maintenance": False,
    "slot_maintenance_msg": "Mesin Slot Mini sedang dalam pemeliharaan sementara.",
    "slot_bet_options": [1, 2, 5],
    "slot_cooldown_seconds": 0,
    "slot_daily_spin_limit": 0,
    "slot_multi_packages": DEFAULT_MULTI_PACKAGES,
    **SLOT_RNG_PRESETS["fair"],
    **{f"slot_bet_{key}_mult": payout for key, _, payout in _RNG_OUTCOMES},
}

CURATE_SCENARIOS: List[dict] = [
    {
        "id": "cur_01",
        "title": "Potret Kafe Hujan Sinematik",
        "brief": "Klien meminta foto potret wanita muda di kafe minimalis saat hujan malam dengan cahaya lampu hangat dan kedalaman bidang lembut.",
        "best": "candid portrait of a young woman inside a minimalist cafe at night, rain droplets on window glass, warm amber pendant light, shallow depth of field, 85mm lens, natural skin texture, photorealistic",
        "flawed": [
            "woman cafe rain night, extremely blurry, overexposed white flash, low quality, cropped head, watermark, messy background, cartoon",
            "desert cowboy riding horse under bright noon sun, wide aerial shot, flat lighting, text overlay banner",
            'wide shot of an empty sunny cafe terrace at noon, cool fluorescent lighting, no people',
        ],
        "explanation": "Opsi terbaik menyebutkan subjek, latar kafe hujan malam, pencahayaan amber hangat, lensa 85mm, dan detail tekstur alami secara konsisten.",
    },
    {
        "id": "cur_02",
        "title": "Foto Produk Botol Parfum Mewah",
        "brief": "Katalog e-commerce membutuhkan foto studio botol parfum kaca amber di atas batu marmer hitam dengan refleksi lembut dan latar bersih.",
        "best": "luxury amber glass perfume bottle on polished black marble plinth, soft rim lighting, subtle water mist, clean dark gradient studio backdrop, commercial product photography, razor sharp focus",
        "flawed": [
            "random plastic bottle thrown on messy bedroom floor, harsh camera flash, tilted blurry angle, multiple watermarks",
            "perfume bottle cartoon doodle sketch with neon rainbow text, no shadows, lowres jpeg artifacts",
            'amber perfume bottle floating above polished steel, busy floral background, diffuse daylight',
        ],
        "explanation": "Fotografi produk membutuhkan material jelas (kaca amber & marmer hitam), pencahayaan rim lembut, latar bersih, dan fokus tajam.",
    },
    {
        "id": "cur_03",
        "title": "Arsitektur Futuristik Hijau",
        "brief": "Visual konsep kota ramah lingkungan saat golden hour dengan gedung kaca melengkung dan taman vertikal.",
        "best": "eco-futuristic city skyline with curved glass towers covered in vertical gardens, warm golden hour sunlight, wide angle architectural photography, serene canals reflecting the sky, high detail",
        "flawed": [
            "dark polluted alley with rusted cars, heavy fog, close-up brick wall, broken camera lens, monochrome noise",
            "medieval wooden village in thick snowstorm, isometric pixel art, tiny icons, low detail",
            'futuristic city of concrete towers and highways at midnight, purple neon, no vegetation',
        ],
        "explanation": "Opsi terbaik memuat kata kunci arsitektur (wide angle, curved glass towers, vertical gardens) serta atmosfer golden hour sesuai brief.",
    },
    {
        "id": "cur_04",
        "title": "Ilustrasi Fantasi Perpustakaan Kuno",
        "brief": "Cover novel fantasi membutuhkan ilustrasi digital perpustakaan raksasa melayang dengan cahaya sihir biru dan buku-buku terbang.",
        "best": "digital fantasy painting of a vast floating ancient library, glowing blue arcane lanterns, levitating open books, dramatic sunbeams through arched windows, rich painterly brushwork, epic composition",
        "flawed": [
            "boring empty office cubicle with fluorescent ceiling lights, spreadsheet monitor, flat documentary photo",
            "library photo, distorted hands, extra text logo, overcompressed thumbnail, harsh green clipping",
            'ground-level photo of a modern library, straight shelves, fluorescent light, neutral colors',
        ],
        "explanation": "Prompt fantasi yang efektif menyebut gaya ilustrasi (digital fantasy painting), elemen naratif (buku terbang), dan sumber cahaya dramatis.",
    },
    {
        "id": "cur_05",
        "title": "Makanan Ramen Jepang Editorial",
        "brief": "Majalah kuliner butuh foto close-up semangkuk ramen hangat dengan uap tipis, kuah kental, dan pencahayaan jendela alami.",
        "best": "editorial food photography of steaming tonkotsu ramen in ceramic bowl, glossy broth, soft-boiled egg with jammy yolk, sliced chashu, wispy steam, natural side window light, 50mm macro focus",
        "flawed": [
            "distant parking lot at midnight with blurred traffic lights, empty bowl upside down, cold blue flash",
            "ramen bowl drawing, messy scribbles, giant text recipe across the center, oversaturated neon pink",
            'iced ramen in a clear takeout cup, overhead studio flash, hard shadow',
        ],
        "explanation": "Foto editorial kuliner menekankan tekstur (glossy broth, jammy yolk), uap hangat, dan cahaya jendela samping untuk menambah dimensi.",
    },
    {
        "id": "cur_06",
        "title": "Pemandangan Danau Gunung Pagi",
        "brief": "Poster wisata alam membutuhkan foto lanskap danau tenang yang memantulkan pegunungan bersalju di pagi berkabut.",
        "best": "serene alpine lake at sunrise reflecting snow-capped peaks, gentle morning mist hovering over mirror-calm water, crisp pine shoreline, sweeping landscape photography, natural dynamic range",
        "flawed": [
            "crowded indoor shopping mall food court, harsh overhead LED, vertical selfie framing, motion blur",
            "mountain lake, oversharpened halos, heavy sepia vignette, big copyright text, low resolution",
            'mountain lake at noon under a clear sky, high contrast, no fog or reflection',
        ],
        "explanation": "Komposisi lanskap membutuhkan deskripsi horizon, refleksi air tenang, kabut pagi, dan rentang dinamis alami tanpa artefak.",
    },
    {
        "id": "cur_07",
        "title": "Maskot Robot Ramah 3D",
        "brief": "Aplikasi edukasi anak meminta render 3D maskot robot mungil berwajah ramah dengan warna pastel biru dan putih.",
        "best": "cute miniature helper robot mascot, rounded pastel blue and matte white body, expressive glowing eyes, soft studio global illumination, clean seamless backdrop, stylized 3D character render",
        "flawed": [
            "rusty horror killer cyborg in dark basement, blood stains, broken wires, terrifying grimace, grainy film",
            "flat black-and-white Excel table screenshot, tiny unreadable text, low contrast",
            'giant angular robot in red armor, harsh black shadows, gritty industrial warehouse',
        ],
        "explanation": "Sesuai target edukasi anak, prompt harus menonjolkan bentuk membulat (rounded), warna pastel matte, dan ekspresi ramah.",
    },
    {
        "id": "cur_08",
        "title": "Street Photography Tokyo Neon",
        "brief": "Portofolio fotografi butuh adegan jalanan Tokyo selepas hujan dengan pantulan lampu neon di aspal dan satu pejalan kaki berpayung bening.",
        "best": "moody Tokyo alleyway after rain, vivid cyan and magenta neon reflections on wet asphalt, lone pedestrian holding clear umbrella, 35mm documentary street photography, cinematic contrast",
        "flawed": [
            "empty white studio room with a single plastic chair, flat noon lighting, no people, no rain",
            "tokyo street, deformed extra legs, giant blurry watermark, washed out grey, accidental thumb over lens",
            'Tokyo shopping street at midday from a rooftop, dry pavement and direct sunlight',
        ],
        "explanation": "Elemen naratif tunggal (pejalan kaki berpayung bening) plus pantulan neon di aspal basah menghasilkan fokus visual yang kuat.",
    },
    {
        "id": "cur_09",
        "title": "Interior Ruang Tamu Japandi",
        "brief": "Desainer interior meminta visual ruang tamu gaya Japandi yang hangat dengan kayu terang, sofa linen krem, dan sinar matahari pagi.",
        "best": "airy Japandi living room interior, light oak slatted furniture, beige linen sofa, textured plaster wall, ceramic vase with olive branches, soft morning sunlight casting gentle shadows, architectural digest style",
        "flawed": [
            "dark cramped garage packed with old tires and paint cans, fluorescent flicker, wide fish-eye distortion",
            "rainbow disco club dance floor, strobe lasers, smoke machine, crowded party people",
            'maximalist neon living room, glossy black furniture, busy geometric wallpaper',
        ],
        "explanation": "Prompt Japandi yang tepat memadukan material organik (kayu oak terang, linen krem, plester bertekstur) dengan pencahayaan pagi yang lapang.",
    },
    {
        "id": "cur_10",
        "title": "Foto Makro Jam Tangan Mekanik",
        "brief": "Iklan brand jam membutuhkan detail makro dial jam mekanik baja dengan pencahayaan dramatis dan ketajaman tinggi.",
        "best": "macro studio photograph of brushed stainless steel mechanical watch dial, intricate exposed gears, sapphire crystal subtle reflection, controlled low-key directional lighting, crisp metallic textures",
        "flawed": [
            "blurry wristwatch shot from across a noisy cafeteria, clipped highlights, fingerprint smudges, lowres",
            "minimalist cartoon clock icon, thick black outline, solid yellow flat background, clip art",
            'wide lifestyle photo of a plastic digital sports watch, soft focus, flat frontal light',
        ],
        "explanation": "Untuk fotografi makro perhiasan/jam, kontrol cahaya directional low-key dan detail material (brushed steel, sapphire) adalah kunci.",
    },
    {
        "id": "cur_11",
        "title": "Ilustrasi Cat Air Botani",
        "brief": "Undangan pernikahan butuh ilustrasi cat air bunga eukaliptus dan mawar putih di atas kertas bertekstur krem.",
        "best": "delicate botanical watercolor illustration of white garden roses and eucalyptus leaves, translucent layered washes, fine ink stems, textured cream cotton paper background, airy negative space",
        "flawed": [
            "heavy metallic sci-fi battleship firing lasers in deep space, explosions, lens flare",
            "pixelated low-color GIF of flashing banner text, neon red border, stretched aspect ratio",
            'bold vector illustration of red tropical flowers, thick black outlines and flat ink fills',
        ],
        "explanation": "Prompt media tradisional sebaiknya menyebut sifat fisik medium seperti translucent washes dan textured cotton paper.",
    },
    {
        "id": "cur_12",
        "title": "Potret Satwa Liar Rubah Salju",
        "brief": "Majalah alam butuh potret close-up rubah arktik di tengah salju turun lembut dengan tatapan fokus ke kamera.",
        "best": "intimate wildlife photograph of an arctic fox in soft falling snow, alert amber eyes looking toward camera, fluffy thick winter fur, cool overcast lighting, 400mm telephoto shallow depth of field",
        "flawed": [
            "plastic toy fox sitting on kitchen microwave, messy wires, harsh yellow lamp, motion blur",
            "crowded concert stage with bright spotlights, silhouettes of raised hands, no animal present",
            'distant fox in a warm desert landscape at noon, wide-angle view and no falling snow',
        ],
        "explanation": "Penggunaan focal length telephoto (400mm), cuaca mendung lembut (cool overcast), dan detail bulu membuat potret satwa terasa autentik.",
    },
]

# ═══════════════════════════════════════════════════════════════
# BANK SOAL KUIS KREATIF (15 SOAL)
# ═══════════════════════════════════════════════════════════════

QUIZ_QUESTIONS: List[dict] = [
    {
        "id": "qz_01",
        "category": "Parameter AI",
        "question": "Apa fungsi utama parameter Guidance Scale (CFG) saat membuat gambar di AI Image Studio?",
        "options": [
            "Mengatur seberapa ketat model mengikuti teks prompt",
            "Mengubah format file output dari PNG ke PDF",
            "Memperbesar kapasitas hard disk komputer",
            "Menghapus riwayat transaksi rekening bank",
        ],
        "answer_idx": 0,
        "explanation": "CFG / Guidance Scale mengontrol keseimbangan antara kreativitas model dan kepatuhan terhadap teks prompt.",
    },
    {
        "id": "qz_02",
        "category": "Parameter AI",
        "question": "Jika Anda ingin mereproduksi komposisi gambar yang hampir sama persis dengan eksperimen sebelumnya, nilai apa yang wajib disamakan?",
        "options": [
            "Jam sistem laptop",
            "Nilai Seed (beserta prompt & parameter utama)",
            "Nama folder penyimpanan",
            "Mode gelap atau terang antarmuka",
        ],
        "answer_idx": 1,
        "explanation": "Seed menentukan pola noise awal; menyamakan seed, prompt, dan model akan menghasilkan komposisi yang konsisten.",
    },
    {
        "id": "qz_03",
        "category": "Parameter AI",
        "question": "Untuk apa kolom Negative Prompt digunakan dalam Stable Diffusion?",
        "options": [
            "Menambahkan teks watermark otomatis ke gambar",
            "Mencatat kata sandi akun admin",
            "Memberi tahu model elemen atau cacat visual yang harus dihindari",
            "Menonaktifkan GPU dan CPU sementara waktu",
        ],
        "answer_idx": 2,
        "explanation": "Negative prompt mengarahkan proses denoising menjauh dari hal yang tidak diinginkan seperti blurry, extra fingers, atau watermark.",
    },
    {
        "id": "qz_04",
        "category": "Img2Img",
        "question": "Pada fitur Image-to-Image (Img2Img), apa yang terjadi jika nilai Denoising Strength disetel sangat rendah (mis. 0.15)?",
        "options": [
            "Gambar hasil akan benar-benar berbeda tanpa sisa bentuk asli",
            "Gambar hasil tetap sangat mirip dengan gambar referensi asli",
            "Gambar otomatis dipotong menjadi rasio 16:9",
            "Proses render membatalkan prompt teks sepenuhnya",
        ],
        "answer_idx": 1,
        "explanation": "Strength rendah hanya mengganti sedikit noise sehingga struktur, warna, dan bentuk gambar sumber tetap dominan.",
    },
    {
        "id": "qz_05",
        "category": "Parameter AI",
        "question": "Mengapa model varian LCM (seperti DreamShaper 8 LCM) umumnya menggunakan nilai Guidance Scale rendah sekitar 1.5–2.0?",
        "options": [
            "Karena LCM dilatih untuk konvergensi cepat dengan sedikit steps sehingga CFG tinggi membuat gambar gosong/kontras berlebih",
            "Karena LCM hanya mendukung gambar hitam putih",
            "Karena LCM tidak membaca prompt bahasa Inggris",
            "Karena browser melarang angka di atas 2.0",
        ],
        "answer_idx": 0,
        "explanation": "Latent Consistency Model (LCM) dioptimalkan untuk langkah cepat (4–15 steps) dan CFG rendah agar warna tetap bersih.",
    },
    {
        "id": "qz_06",
        "category": "Komposisi",
        "question": "Dalam fotografi dan ilustrasi, istilah 'Rule of Thirds' merujuk pada teknik apa?",
        "options": [
            "Menempatkan subjek utama pada titik pertemuan grid 3×3",
            "Mengulangi prompt yang sama sebanyak tiga kali",
            "Membagi resolusi gambar menjadi tiga file terpisah",
            "Memakai hanya tiga warna primer dalam setiap gambar",
        ],
        "answer_idx": 0,
        "explanation": "Rule of Thirds membantu menciptakan komposisi yang lebih dinamis dan seimbang dibanding selalu meletakkan subjek tepat di tengah.",
    },
    {
        "id": "qz_07",
        "category": "Pencahayaan",
        "question": "Kapan waktu pencahayaan alami yang disebut 'Golden Hour' terjadi?",
        "options": [
            "Tepat tengah malam saat langit benar-benar gelap",
            "Sesaat setelah matahari terbit atau sebelum matahari terbenam",
            "Tepat pukul 12.00 siang saat matahari tegak lurus",
            "Saat ruangan disinari lampu neon putih",
        ],
        "answer_idx": 1,
        "explanation": "Golden Hour menghasilkan cahaya hangat keemasan dan bayangan panjang lembut yang sangat flattering untuk potret maupun lanskap.",
    },
    {
        "id": "qz_08",
        "category": "Lensa & Kamera",
        "question": "Efek latar belakang kabur lembut (bokeh) pada potret wajah paling mudah dideskripsikan dengan prompt berikut:",
        "options": [
            "shallow depth of field, 85mm lens",
            "infinite focus, pinhole camera",
            "orthographic flat wireframe",
            "top-down satellite map view",
        ],
        "answer_idx": 0,
        "explanation": "Shallow depth of field dengan lensa tele pendek (85mm) secara klasik memisahkan subjek dari latar yang blur lembut.",
    },
    {
        "id": "qz_09",
        "category": "Resolusi & Rasio",
        "question": "Rasio aspek manakah yang paling sesuai untuk kebutuhan layar smartphone vertikal (story/reels)?",
        "options": [
            "16:9",
            "21:9",
            "9:16",
            "1:1",
        ],
        "answer_idx": 2,
        "explanation": "Rasio 9:16 adalah orientasi vertikal penuh untuk perangkat ponsel modern.",
    },
    {
        "id": "qz_10",
        "category": "Teori Warna",
        "question": "Pasangan warna manakah yang termasuk warna komplementer klasik untuk menciptakan kontras sinematik?",
        "options": [
            "Teal (biru kehijauan) dan Orange (jingga)",
            "Abu-abu muda dan abu-abu tua",
            "Hitam pekat dan putih tulang",
            "Cokelat gelap dan hitam",
        ],
        "answer_idx": 0,
        "explanation": "Kombinasi teal & orange berada berseberangan di roda warna sehingga memunculkan kedalaman visual hangat vs dingin.",
    },
    {
        "id": "qz_11",
        "category": "Parameter AI",
        "question": "Pada perangkat berbasis CPU, apa dampak utama menaikkan jumlah Steps dari 20 menjadi 60?",
        "options": [
            "Waktu render meningkat jauh lebih lama namun kualitas tidak selalu membaik signifikan setelah titik jenuh",
            "Gambar otomatis berubah menjadi video animasi 60 FPS",
            "Penggunaan RAM turun menjadi nol",
            "Model otomatis mengganti arsitektur ke SDXL",
        ],
        "answer_idx": 0,
        "explanation": "Setelah 20–30 steps pada scheduler modern seperti DPM/DEIS, peningkatan detail cenderung melandai sementara waktu komputasi naik linear.",
    },
    {
        "id": "qz_12",
        "category": "Pencahayaan",
        "question": "Apa fungsi 'rim lighting' (cahaya tepi) pada fotografi studio?",
        "options": [
            "Menghapus seluruh bayangan di bagian wajah depan",
            "Membentuk garis cahaya di tepi subjek agar menonjol dari latar belakang",
            "Mengubah rasio aspek foto secara otomatis",
            "Menurunkan resolusi tekstur kain",
        ],
        "answer_idx": 1,
        "explanation": "Rim lighting memisahkan siluet subjek dari latar gelap dan menambah kesan tiga dimensi yang mewah.",
    },
    {
        "id": "qz_13",
        "category": "Prompt Engineering",
        "question": "Sintaks bobot `(soft lighting:1.2)` dalam prompt parser bertujuan untuk apa?",
        "options": [
            "Memberi penekanan sedikit lebih besar pada frasa soft lighting",
            "Menghapus kata soft lighting dari prompt",
            "Membatasi waktu render maksimal 1,2 detik",
            "Mengunci nilai seed menjadi 12",
        ],
        "answer_idx": 0,
        "explanation": "Bobot di atas 1.0 meningkatkan perhatian cross-attention model terhadap konsep tersebut; gunakan moderat (1.1–1.3) agar alami.",
    },
    {
        "id": "qz_14",
        "category": "Metadata PNG",
        "question": "Mengapa file PNG hasil CelesteImperia dapat menyimpan 'resep' generasi di dalamnya?",
        "options": [
            "Karena format PNG mendukung chunk metadata teks lossless (tEXt/iTXt)",
            "Karena file PNG sebenarnya adalah dokumen Word",
            "Karena gambar dikompresi dengan format JPEG lossy",
            "Karena browser selalu menempelkan URL ke setiap piksel",
        ],
        "answer_idx": 0,
        "explanation": "PNG mendukung metadata teks tanpa merusak kualitas gambar sehingga prompt, seed, dan model dapat dibaca kembali.",
    },
    {
        "id": "qz_15",
        "category": "Kualitas Visual",
        "question": "Jika hasil potret wajah tampak sedikit kurang tajam atau asimetris pada resolusi 512×512, fitur pasca-proses mana di studio yang tepat digunakan?",
        "options": [
            "Face Restore (GFPGAN)",
            "Hapus riwayat mutasi bank",
            "Ubah nama file menjadi .txt",
            "Turunkan Guidance Scale menjadi 0",
        ],
        "answer_idx": 0,
        "explanation": "Face Restore (GFPGAN) secara khusus memperbaiki simetri dan detail wajah setelah gambar selesai dirender.",
    },
]

_CURATE_MAP = {c["id"]: c for c in CURATE_SCENARIOS}
_QUIZ_MAP = {q["id"]: q for q in QUIZ_QUESTIONS}
_JOB_META_MAP = {j["id"]: j for j in WORK_JOBS}


# ═══════════════════════════════════════════════════════════════
# UTILITAS ATOMIK, HASHING, SECRET & RANK
# ═══════════════════════════════════════════════════════════════

def _normalize_username(username: str) -> str:
    return username.strip().lower() if isinstance(username, str) else ""


class WorkServiceError(ValueError):
    """Kegagalan yang aman ditampilkan ke pengguna."""


def _work_errors(fallback):
    def decorate(operation):
        @wraps(operation)
        def run(*args, **kwargs):
            try:
                return operation(*args, **kwargs)
            except WorkServiceError as exc:
                return fallback(str(exc))
            except Exception as exc:
                _logger.error("Operasi Work Hub gagal (%s, %s).", operation.__name__, type(exc).__name__)
                return fallback("Work Hub sementara tidak tersedia.")
        return run
    return decorate


def _unique_config_fields(pairs) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Kunci konfigurasi berulang.")
        result[key] = value
    return result


SESSION_LAST_SEEN_THROTTLE_SECONDS = 60


def _read_json(path: str, default: dict, *, strict: bool = False) -> dict:
    try:
        for attempt in range(4):
            try:
                with open(path, encoding="utf-8") as handle:
                    data = json.load(handle, object_pairs_hook=_unique_config_fields if strict else None)
                break
            except PermissionError:
                if attempt >= 3:
                    raise
                _retry_sleep(0.01)
    except FileNotFoundError:
        return copy.deepcopy(default)
    if not isinstance(data, dict):
        raise ValueError("Objek JSON diperlukan.")
    return data


def _read_state(path: str, default: dict) -> dict:
    try:
        return _read_json(path, default)
    except (ValueError, OSError, RecursionError) as exc:
        _logger.error("Data Work Hub gagal dibaca (%s).", type(exc).__name__)
        raise WorkServiceError("Data Work Hub sementara tidak tersedia.") from None


def _whole(value, minimum: int, maximum: Optional[int] = None) -> int:
    number = parse_whole_number(value)
    if number < minimum or (maximum is not None and number > maximum):
        raise ValueError("Angka di luar batas.")
    return number


def _validate_config_fields(data: dict, defaults: dict) -> None:
    if not isinstance(data, dict) or data.keys() != defaults.keys():
        raise ValueError("Struktur konfigurasi tidak valid.")
    zero_allowed = {"starter_coin", "cashout_fee_pct", "cost_coin", "max_skips_per_day"}
    ceilings = {
        "starter_coin": MAX_STARTER_COIN,
        "daily_cap_coin": MAX_DAILY_MISSION_COIN,
        "reward_coin": MAX_DAILY_MISSION_COIN,
        "max_per_day": MAX_DAILY_MISSION_COIN,
    }
    for key, default in defaults.items():
        if isinstance(default, dict):
            _validate_config_fields(data[key], default)
        else:
            if type(data[key]) is not int:
                raise ValueError("Konfigurasi membutuhkan bilangan bulat JSON.")
            _whole(data[key], 0 if key in zero_allowed else 1, ceilings.get(key))


def _economy_file_signature(path):
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=1)
def _read_base_economy(path, signature):
    config = _read_json(path, DEFAULT_WORK_ECONOMY, strict=True)
    _validate_config_fields(config, DEFAULT_WORK_ECONOMY)
    if (
        config["economy_version"] != ECONOMY_VERSION
        or config["cashout_fee_pct"] > 100
        or config["slot_mini"]["min_bet_coin"] > _MAX_BET_COIN
    ):
        raise ValueError("Konfigurasi ekonomi di luar batas.")
    return config


@lru_cache(maxsize=1)
def _read_economy_override(path, signature):
    if signature is None:
        return None
    with open(path, encoding="utf-8") as stream:
        return parse_work_economy_override(json.load(stream, object_pairs_hook=_unique_config_fields))


def get_work_economy_config() -> dict:
    """Baca konfigurasi dasar v2. Nilai bawaan berlaku jika file belum ada."""
    try:
        path = WORK_ECONOMY_CONFIG_PATH
        return copy.deepcopy(_read_base_economy(path, _economy_file_signature(path)))
    except (ValueError, OSError, RecursionError) as exc:
        _logger.error("Konfigurasi ekonomi Work Hub tidak valid (%s).", type(exc).__name__)
        raise WorkServiceError("Konfigurasi ekonomi Work Hub tidak valid.") from None


def get_active_work_economy_config() -> dict:
    """Gabungkan konfigurasi dasar dengan kebijakan runtime yang aktif."""
    config = get_work_economy_config()
    path = os.path.join(os.path.dirname(WORK_PROFILES_PATH), WORK_ECONOMY_OVERRIDES_NAME)
    try:
        override = _read_economy_override(path, _economy_file_signature(path))
        policy, version, updated_at = (base_work_economy_policy(config), 0, None) if override is None else override
    except (ValueError, OSError, RecursionError, KeyError, TypeError) as exc:
        _logger.error("Kebijakan ekonomi Work Hub tidak valid (%s).", type(exc).__name__)
        raise WorkServiceError("Konfigurasi ekonomi Work Hub tidak valid.") from None
    return {**config, **policy, "policy_version": version, "updated_at": updated_at}


def _hash_secret(raw: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return salt.hex(), digest.hex()


def _verify_secret(raw: str, salt_hex: str, expected_hex: str) -> bool:
    try:
        _, computed_hex = _hash_secret(raw, salt_hex=salt_hex)
        return hmac.compare_digest(computed_hex, expected_hex)
    except Exception:
        return False


def _sync_to_dev_vault(username: str, password: str) -> None:
    try:
        from dev_vault import stage_credential
        stage_credential("work", username, password)
    except Exception:
        pass


def get_work_browser_state_secret() -> str:
    """Ambil atau buat secret persisten gr.BrowserState."""
    try:
        with _work_lock:
            try:
                with open(WORK_SECRET_PATH, encoding="utf-8") as handle:
                    secret = handle.read().strip()
                if len(secret) >= 32:
                    return secret
            except FileNotFoundError:
                pass
            secret = secrets.token_urlsafe(32)
            write_text_atomic(WORK_SECRET_PATH, secret)
            return secret
    except (OSError, ValueError):
        _logger.error("Secret browser Work Hub gagal dibaca atau disimpan.")
        raise WorkServiceError("Work Hub sementara tidak tersedia.") from None


def compute_rank_info(xp: int) -> dict:
    cur_xp = max(0, int(xp))
    current = CAREER_RANKS[0]
    next_rank = None
    for idx, tier in enumerate(CAREER_RANKS):
        if cur_xp >= tier[2]:
            current = tier
            next_rank = CAREER_RANKS[idx + 1] if idx + 1 < len(CAREER_RANKS) else None
    lvl, title, min_xp, _ = current
    if next_rank:
        span = max(1, next_rank[2] - min_xp)
        prog_xp = cur_xp - min_xp
        progress_pct = min(100.0, max(0.0, (prog_xp / span) * 100.0))
        next_title = next_rank[1]
        next_xp = next_rank[2]
    else:
        progress_pct = 100.0
        next_title = "Pangkat Tertinggi"
        next_xp = min_xp

    return {
        "level": lvl,
        "title": title,
        "xp": cur_xp,
        "min_xp": min_xp,
        "next_title": next_title,
        "next_xp": next_xp,
        "progress_pct": round(progress_pct, 1),
        "multiplier": 1.0,
    }


def _evaluate_badges(profile: dict) -> List[str]:
    earned = set(profile.get("badges", []))
    rank = compute_rank_info(int(profile.get("xp", 0)))
    tasks_total = (
        int(profile.get("quick_completed", 0))
        + int(profile.get("curate_completed", 0))
        + int(profile.get("quiz_completed", 0))
        + int(profile.get("batch_completed", 0))
    )
    checks = {
        "first_paycheck": tasks_total >= 1 or int(profile.get("slot_spins", 0)) >= 1,
        "curate_pro": int(profile.get("curate_completed", 0)) >= 5,
        "quiz_whiz": int(profile.get("quiz_completed", 0)) >= 5,
        "batch_sniper": int(profile.get("batch_completed", 0)) >= 5,
        "slot_enthusiast": int(profile.get("slot_spins", 0)) >= 10,
        "jackpot_hunter": int(profile.get("slot_jackpots", 0)) >= 1,
        "streak_3": int(profile.get("streak_days", 0)) >= 3,
        "senior_rank": int(rank["level"]) >= 4,
    }
    newly_unlocked = []
    for bid, ok in checks.items():
        if ok and bid not in earned:
            earned.add(bid)
            newly_unlocked.append(bid)
    # Jaga urutan katalog
    profile["badges"] = [b["id"] for b in BADGE_CATALOG if b["id"] in earned]
    return newly_unlocked


def _badge_title(badge_id: str) -> str:
    for b in BADGE_CATALOG:
        if b["id"] == badge_id:
            return b["title"]
    return badge_id


# ═══════════════════════════════════════════════════════════════
# PENYIMPANAN USERS, SESSIONS, PROFILES & SETTINGS
# ═══════════════════════════════════════════════════════════════

def _load_users_unlocked() -> dict:
    data = _read_state(WORK_USERS_PATH, {"version": 1, "users": {}})
    if not isinstance(data.get("users"), dict):
        raise WorkServiceError("Data admin Work Hub tidak valid.")
    return data


def _load_sessions_unlocked() -> dict:
    data = _read_sessions_unlocked()
    _, changed = prune_expired_sessions(data["sessions"], datetime.now())
    if changed:
        write_json_atomic(WORK_SESSIONS_PATH, data)
    return data


def _read_sessions_unlocked() -> dict:
    data = _read_state(WORK_SESSIONS_PATH, {"sessions": {}})
    if not isinstance(data.get("sessions"), dict):
        raise WorkServiceError("Data sesi Work Hub tidak valid.")
    return data


def _package_id(package_id) -> str:
    if not isinstance(package_id, str) or not _PACKAGE_ID_RE.fullmatch(package_id):
        raise ValueError("ID paket tidak valid.")
    return package_id


def _clean_package(package: dict) -> dict:
    if not isinstance(package, dict) or type(package.get("enabled")) is not bool:
        raise ValueError("Paket putaran tidak valid.")
    return {
        "id": _package_id(package.get("id")),
        "count": _whole(package.get("count"), 2, 100),
        "price_coin": _whole(package.get("price_coin"), 1, _MAX_BET_COIN),
        "enabled": package["enabled"],
    }


def _rng_metrics(settings: dict) -> dict:
    mode = settings["slot_rng_mode"]
    if mode not in ("fair", "custom"):
        raise ValueError("Mode RNG tidak valid.")
    probabilities = {}
    multipliers = {}
    for key, tier, _ in _RNG_OUTCOMES:
        field = f"slot_prob_{key}_pct"
        value = settings[field]
        number = parse_finite_number(value)
        if not 0 <= number <= 100:
            raise ValueError("Probabilitas tidak valid.")
        exact = Decimal(str(value))
        if exact != exact.quantize(Decimal("0.01")):
            raise ValueError("Probabilitas memakai maksimal dua desimal.")
        weight = _whole(exact * 100, 0, 10_000)
        if mode == "fair":
            weight = int(Decimal(str(SLOT_RNG_PRESETS["fair"][field])) * 100)
        probabilities[tier] = weight
        multipliers[tier] = _whole(settings[f"slot_bet_{key}_mult"], 0, 200)
    win_weight = sum(probabilities.values())
    if win_weight > 10_000:
        raise ValueError("Total probabilitas melebihi 100%.")
    rtp_weight = sum(probabilities[tier] * multipliers[tier] for tier in probabilities)
    return {
        "probabilities": probabilities,
        "multipliers": multipliers,
        "win_weight": win_weight,
        "rtp_weight": rtp_weight,
        "rtp_valid": 8500 <= rtp_weight <= 9000,
    }


def _validate_settings(raw: dict) -> dict:
    if "slot_pity_threshold" in raw:
        _whole(raw["slot_pity_threshold"], 0, 0)
    clean = {}
    for key, default in DEFAULT_WORK_SETTINGS.items():
        value = raw.get(key, default)
        if isinstance(default, bool):
            if type(value) is not bool:
                raise ValueError("Pengaturan sakelar tidak valid.")
        clean[key] = value
    rewards = clean["mission_rewards_coin"]
    if not isinstance(rewards, dict) or rewards.keys() - DEFAULT_WORK_ECONOMY["tab_rules"].keys():
        raise ValueError("Upah misi Coin tidak valid.")
    if any(type(value) is not int or not 1 <= value <= MAX_DAILY_MISSION_COIN for value in rewards.values()):
        raise ValueError("Upah misi Coin di luar batas.")
    for key, upper in (
        ("curate_xp", 500), ("quiz_xp", 500), ("batch_xp", 500),
        ("slot_cooldown_seconds", 60), ("slot_daily_spin_limit", 1000),
    ):
        clean[key] = _whole(clean[key], 0, upper)
    for key, limit in (
        ("portal_title", 48), ("portal_tagline", 180), ("event_banner", 160),
        ("slot_title", 64), ("slot_button_text", 36), ("slot_maintenance_msg", 160),
    ):
        clean[key] = str(clean[key] or DEFAULT_WORK_SETTINGS[key]).strip()[:limit]
    for key, options in (
        ("slot_skin", SLOT_SKINS), ("slot_reel_style", SLOT_REEL_STYLES), ("slot_spin_speed", SLOT_SPIN_SPEEDS),
    ):
        if clean[key] not in options:
            clean[key] = DEFAULT_WORK_SETTINGS[key]
    accent = str(clean["slot_custom_accent"]).strip()
    clean["slot_custom_accent"] = accent.lower() if _HEX_COLOR_RE.fullmatch(accent) else ""

    bets = clean["slot_bet_options"]
    if not isinstance(bets, list) or not 1 <= len(bets) <= MAX_BET_OPTIONS:
        raise ValueError("Pilihan taruhan tidak valid.")
    clean["slot_bet_options"] = sorted({_whole(bet, 1, _MAX_BET_COIN) for bet in bets})
    packages = clean["slot_multi_packages"]
    if not isinstance(packages, list) or len(packages) > MAX_MULTI_PACKAGES:
        raise ValueError("Daftar paket tidak valid.")
    clean["slot_multi_packages"] = [_clean_package(pkg) for pkg in packages]
    if len({pkg["id"] for pkg in clean["slot_multi_packages"]}) != len(packages):
        raise ValueError("ID paket harus unik.")

    metrics = _rng_metrics(clean)
    if not metrics["rtp_valid"]:
        raise ValueError("RTP Slot Mini harus antara 85% dan 90%.")
    for key, tier, _ in _RNG_OUTCOMES:
        clean[f"slot_prob_{key}_pct"] = metrics["probabilities"][tier] / 100
        clean[f"slot_bet_{key}_mult"] = metrics["multipliers"][tier]
    clean["economy_version"] = ECONOMY_VERSION
    return clean


def _load_settings_unlocked() -> dict:
    raw = _read_state(WORK_SETTINGS_PATH, DEFAULT_WORK_SETTINGS)
    if raw.get("slot_bet_enabled") is False:
        raw["slot_maintenance"] = True
    if raw.get("economy_version") != ECONOMY_VERSION:
        # Simpan branding, XP dan kontrol sesi permainan. Ekonomi Rp lama dan pity dipensiunkan.
        retired = {
            "slot_bet_options", "slot_multi_packages", *SLOT_RNG_PRESETS["fair"],
            *(f"slot_bet_{key}_mult" for key, _, _ in _RNG_OUTCOMES),
        }
        raw = {key: value for key, value in raw.items() if key in DEFAULT_WORK_SETTINGS and key not in retired}
        if "langsung masuk ke Celeste Bank" in str(raw.get("portal_tagline", "")):
            raw.pop("portal_tagline")
    try:
        return _validate_settings(raw)
    except ValueError:
        _logger.error("Pengaturan Work Hub tidak valid.")
        raise WorkServiceError("Pengaturan Work Hub tidak valid.") from None


def get_work_mission_economy(settings: dict, config: Optional[dict] = None) -> dict:
    """Gabungkan aturan dasar v2 dengan upah yang diatur Admin Work."""
    economy = get_active_work_economy_config() if config is None else copy.deepcopy(config)
    for tab, reward in settings["mission_rewards_coin"].items():
        economy["tab_rules"][tab]["reward_coin"] = reward
    return economy


def compute_slot_rtp_stats(settings: Optional[dict] = None) -> dict:
    """Pratinjau RTP eksak dalam basis points."""
    raw = {**DEFAULT_WORK_SETTINGS, **settings} if settings is not None else get_work_settings()
    try:
        metrics = _rng_metrics(raw)
    except (ValueError, ArithmeticError):
        raise WorkServiceError("Parameter RNG Slot Mini tidak valid.") from None
    win_weight, rtp_weight = metrics["win_weight"], metrics["rtp_weight"]
    return {
        "rng_mode": raw["slot_rng_mode"],
        **{f"p_{key}_pct": metrics["probabilities"][tier] / 100 for key, tier, _ in _RNG_OUTCOMES},
        "miss_rate_pct": (10_000 - win_weight) / 100,
        "win_rate_pct": win_weight / 100,
        "bet_rtp_pct": rtp_weight / 100,
        "rtp_basis_points": rtp_weight,
        "rtp_valid": metrics["rtp_valid"],
        "house_edge_pct": (10_000 - rtp_weight) / 100,
    }


def _default_stats() -> dict:
    return dict.fromkeys((
        "total_reward_coin", "total_quick_reward_coin", "total_mission_reward_coin",
        "total_slot_bet_coin", "total_slot_payout_coin", "total_slot_spins", "total_slot_jackpots",
    ), 0)


@contextmanager
def _profile_state_lock():
    with _bank_auth_lock, _work_lock:
        bank_path = os.path.join(os.path.dirname(WORK_PROFILES_PATH), "bank_ledger.json")
        recover_shop_journal(bank_path, WORK_PROFILES_PATH)
        yield


@contextmanager
def _slot_pool_state_lock():
    data_dir = os.path.dirname(WORK_PROFILES_PATH)
    with _bank_auth_lock, work_coin_pool.work_coin_pool_lock(data_folder=data_dir), _work_lock:
        bank_path = os.path.join(data_dir, "bank_ledger.json")
        recover_shop_journal(bank_path, WORK_PROFILES_PATH)
        yield data_dir


def _load_profiles_unlocked(*, defaults: bool = True) -> dict:
    store = _read_state(WORK_PROFILES_PATH, {"version": 1, "profiles": {}, "stats": {}, "audit_log": []})
    if (
        not isinstance(store.get("profiles"), dict)
        or any(not isinstance(profile, dict) for profile in store["profiles"].values())
        or not isinstance(store.get("stats", {}), dict)
        or not isinstance(store.get("audit_log", []), list)
    ):
        raise WorkServiceError("Data profil Work Hub tidak valid.")
    if defaults:
        store.setdefault("stats", {})
        store.setdefault("audit_log", [])
    return store


def _new_daily() -> dict:
    return {"date": date.today().isoformat(), "reward_coin": 0, "completed": {}, "skips": {}, "slot_spins": 0}


def _initialize_coin_profile(profile: dict, starter_coin: int) -> None:
    for key in (
        "free_tickets", "last_ticket_refill", "earned_today_rp", "earned_today_date", "total_earned_rp",
        "slot_bet_total_rp", "slot_payout_total_rp", "slot_spins_today", "slot_spins_date", "bet_miss_streak",
        "last_slot_spin_ts", "last_quick_ts", "last_batch_action_ts",
    ):
        profile.pop(key, None)
    profile.update(
        economy_version=ECONOMY_VERSION, celeste_coin=starter_coin,
        total_reward_coin=0, slot_bet_total_coin=0, slot_payout_total_coin=0,
        daily=_new_daily(), active_challenges={},
    )


def _snapshot_before_v2(path: str, empty: dict) -> None:
    backup = f"{path}.pre-v2.bak"
    if os.path.exists(backup):
        return
    try:
        with open(path, "rb") as handle:
            content = handle.read()
    except FileNotFoundError:
        write_json_atomic(backup, empty)
    else:
        write_bytes_atomic(backup, content)


def _append_audit(store: dict, entry: dict) -> None:
    store["audit_log"].insert(0, {"time": datetime.now().isoformat(timespec="seconds"), **entry})
    del store["audit_log"][MAX_AUDIT_LOG:]


def _ensure_economy_v2_unlocked(config: dict) -> dict:
    store = _load_profiles_unlocked()
    sessions = _read_sessions_unlocked()
    legacy = {key: prof for key, prof in store["profiles"].items() if prof.get("economy_version") != ECONOMY_VERSION}
    first_migration = store.get("version") != ECONOMY_VERSION
    invalidate = sessions.get("economy_version") != ECONOMY_VERSION
    if not (first_migration or invalidate or legacy):
        return store

    _snapshot_before_v2(WORK_PROFILES_PATH, {"version": 1, "profiles": {}, "stats": {}, "audit_log": []})
    _snapshot_before_v2(WORK_SESSIONS_PATH, {"sessions": {}})
    if invalidate:
        try:
            next_epoch = _whole(sessions.get("session_epoch", 0), 0) + 1
        except ValueError:
            raise WorkServiceError("Data sesi Work Hub tidak valid.") from None
        sessions.update(
            economy_version=ECONOMY_VERSION, session_epoch=next_epoch,
            v2_revoked_sessions=len(sessions["sessions"]), sessions={},
        )
        # Commit invalidasi lebih dulu. Jumlah sesi tetap tersedia jika proses berhenti sebelum commit profil.
        write_json_atomic(WORK_SESSIONS_PATH, sessions)

    for username, profile in legacy.items():
        profile.setdefault("bank_username", username)
        _initialize_coin_profile(profile, config["starter_coin"])
    if first_migration:
        store["stats"] = {
            key: store["stats"].get(key, 0) if key in ("total_slot_spins", "total_slot_jackpots") else 0
            for key in _default_stats()
        }
        store["version"] = ECONOMY_VERSION
    if first_migration or invalidate:
        _append_audit(store, {
            "category": "WORK_V2_SESSION_INVALIDATION", "title": "Sesi Work Hub lama dicabut",
            "session_epoch": sessions.get("session_epoch", 0), "revoked_count": sessions.get("v2_revoked_sessions", 0),
        })
    if first_migration or legacy:
        _append_audit(store, {
            "category": "WORK_V2_MIGRATION", "title": "Migrasi Celeste Coin v2",
            "economy_version": ECONOMY_VERSION, "migrated_accounts": len(legacy),
            "starter_coin_issued": len(legacy) * config["starter_coin"],
        })
    write_json_atomic(WORK_PROFILES_PATH, store)
    return store


@_work_errors(lambda message: (False, message))
def migrate_work_economy() -> Tuple[bool, str]:
    """Jalankan migrasi yang sama seperti saat login dan validasi sesi."""
    with _profile_state_lock():
        _ensure_economy_v2_unlocked(get_work_economy_config())
    return True, ""


def _ensure_profile_unlocked(store: dict, config: dict, bank_info: dict) -> dict:
    username = bank_info["bank_username"]
    profile = store["profiles"].get(username)
    if profile is None:
        profile = {
            "bank_username": username, "xp": 0, "streak_days": 0,
            "badges": [], "recent_activity": [],
        }
        _initialize_coin_profile(profile, config["starter_coin"])
        store["profiles"][username] = profile
        if config["starter_coin"]:
            _append_audit(store, {
                "category": "WORK_STARTER_COIN", "title": "Starter Coin",
                "worker": username, "net_coin": config["starter_coin"],
            })
    if type(profile.get("celeste_coin")) is not int or profile["celeste_coin"] < 0:
        raise WorkServiceError("Saldo Celeste Coin tidak valid.")
    for key in ("account_number", "holder_name"):
        if bank_info.get(key):
            profile[key] = bank_info[key]
    if profile.get("daily", {}).get("date") != date.today().isoformat():
        profile["daily"] = _new_daily()
    return profile


def _touch_streak(prof: dict) -> None:
    today_dt = date.today()
    today_str = today_dt.isoformat()
    last_str = str(prof.get("last_work_date", "") or "")
    if last_str == today_str:
        return
    yesterday_str = (today_dt - timedelta(days=1)).isoformat()
    if last_str == yesterday_str:
        prof["streak_days"] = int(prof.get("streak_days", 0)) + 1
    else:
        prof["streak_days"] = 1
    prof["last_work_date"] = today_str


def _record_activity_unlocked(
    store: dict, prof: dict, category: str, title: str, net_coin: int, xp: int,
    *, update_last_seen: bool = True, **details,
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    entry = {"time": now, "category": category, "title": title, "net_coin": net_coin, "xp": xp, **details}
    prof.setdefault("recent_activity", []).insert(0, entry)
    del prof["recent_activity"][MAX_RECENT_ACTIVITY:]
    if update_last_seen:
        prof["last_seen"] = now
    _append_audit(store, {**entry, "worker": prof["bank_username"]})


def _build_curate_challenge(exclude_id: str = "") -> dict:
    pool = [c for c in CURATE_SCENARIOS if c["id"] != exclude_id] or CURATE_SCENARIOS
    scenario = pool[secrets.randbelow(len(pool))]
    items = [{"text": scenario["best"], "is_best": True}]
    items.extend({"text": text, "is_best": False} for text in scenario["flawed"])
    for i in range(len(items) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        items[i], items[j] = items[j], items[i]
    labels = ("A", "B", "C", "D")
    options = [{"label": label, "text": item["text"]} for label, item in zip(labels, items)]
    correct_label = next(label for label, item in zip(labels, items) if item["is_best"])
    return {
        "id": scenario["id"],
        "title": scenario["title"],
        "brief": scenario["brief"],
        "options": options,
        "correct_label": correct_label,
        "explanation": scenario["explanation"],
    }


def _public_curate(ch: dict) -> dict:
    return {
        "id": ch.get("id", ""),
        "title": ch.get("title", ""),
        "brief": ch.get("brief", ""),
        "options": list(ch.get("options", [])),
    }


def _build_quiz_challenge(exclude_id: str = "") -> dict:
    pool = [q for q in QUIZ_QUESTIONS if q["id"] != exclude_id] or QUIZ_QUESTIONS
    q = pool[secrets.randbelow(len(pool))]
    indexed = [{"text": t, "is_correct": (idx == q["answer_idx"])} for idx, t in enumerate(q["options"])]
    for i in range(len(indexed) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        indexed[i], indexed[j] = indexed[j], indexed[i]
    labels = ["A", "B", "C", "D"]
    options = [{"label": labels[i], "text": indexed[i]["text"]} for i in range(4)]
    correct_label = next(labels[i] for i in range(4) if indexed[i]["is_correct"])
    return {
        "id": q["id"],
        "category": q["category"],
        "question": q["question"],
        "options": options,
        "correct_label": correct_label,
        "explanation": q["explanation"],
    }


def _public_quiz(ch: dict) -> dict:
    return {
        "id": ch.get("id", ""),
        "category": ch.get("category", ""),
        "question": ch.get("question", ""),
        "options": list(ch.get("options", [])),
    }


def _build_batch_challenge(exclude_code: str = "") -> dict:
    for _ in range(5):
        part1 = "".join(_BATCH_ALPHABET[secrets.randbelow(len(_BATCH_ALPHABET))] for _ in range(4))
        part2 = "".join(_BATCH_ALPHABET[secrets.randbelow(len(_BATCH_ALPHABET))] for _ in range(3))
        code = f"CLST-{part1}-{part2}"
        if code != exclude_code:
            break
    model = _BATCH_MODELS[secrets.randbelow(len(_BATCH_MODELS))]
    frames = 4 + secrets.randbelow(13)
    node_id = f"CPU-{1 + secrets.randbelow(4):02d}"
    return {
        "issued_at": time.time(),
        "code": code,
        "model": model,
        "frames": frames,
        "node_id": node_id,
    }


def _public_batch(challenge: dict) -> dict:
    public = {key: challenge[key] for key in ("model", "frames", "node_id")}
    if Image is None:
        public["code"] = challenge["code"]
        return public

    rng = random.SystemRandom()
    width, height = 136, 32
    image = Image.new("RGB", (width, height), "#eee7d5")
    draw = ImageDraw.Draw(image)
    for _ in range(260):
        draw.point((rng.randrange(width), rng.randrange(height)), fill=rng.choice(("#c6bca5", "#d8cbb6", "#faf6e8")))
    for _ in range(4):
        draw.line((0, rng.randrange(height), width, rng.randrange(height)), fill="#b9ad94")
    font = ImageFont.load_default()
    for index, character in enumerate(challenge["code"]):
        draw.text((12 + index * 8, rng.randrange(9, 14)), character, fill="#25221e", font=font)
    buffer = io.BytesIO()
    image.resize((width * 3, height * 3)).save(buffer, format="PNG")
    public["code_png_b64"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    return public


def _ensure_challenges_unlocked(prof: dict) -> bool:
    changed = False
    ac = prof.setdefault("active_challenges", {})
    if not isinstance(ac.get("curate"), dict) or len(ac["curate"].get("options") or []) != 4:
        ac["curate"] = _build_curate_challenge()
        changed = True
    if not isinstance(ac.get("quiz"), dict) or not ac["quiz"].get("options"):
        ac["quiz"] = _build_quiz_challenge()
        changed = True
    if not isinstance(ac.get("batch"), dict) or not {"code", "issued_at"} <= ac["batch"].keys():
        ac["batch"] = _build_batch_challenge()
        changed = True
    return changed


# ═══════════════════════════════════════════════════════════════
# AUTENTIKASI ADMIN WORK & PEKERJA (KARTU DEBIT)
# ═══════════════════════════════════════════════════════════════

@_work_errors(lambda _: False)
def has_work_admin() -> bool:
    with _work_lock:
        return any(
            isinstance(user, dict) and user.get("role") == "work_admin"
            for user in _load_users_unlocked()["users"].values()
        )


def _issue_session_unlocked(data: dict, prefix: str, info: dict) -> str:
    token = f"{prefix}-{secrets.token_urlsafe(24)}"
    now = datetime.now()
    timestamp = now.isoformat(timespec="seconds")
    data["sessions"][token] = {
        **info, "created_at": timestamp, "last_seen": timestamp,
        "expires_at": (now + SESSION_TTL).isoformat(timespec="seconds"),
    }
    write_json_atomic(WORK_SESSIONS_PATH, data)
    return token


@_work_errors(lambda message: (False, message, None))
def setup_first_work_admin(username: str, password: str, confirm_password: str, display_name: str = ""):
    uname = _normalize_username(username)
    if not _USERNAME_RE.fullmatch(uname):
        return False, "Username Admin Work harus 3-32 karakter (huruf kecil, angka, '_', '.', '-').", None
    if not password or len(password) < 6:
        return False, "Password minimal 6 karakter.", None
    if password != confirm_password:
        return False, "Konfirmasi password tidak cocok.", None

    with _profile_state_lock():
        users = _load_users_unlocked()
        if any(isinstance(user, dict) and user.get("role") == "work_admin" for user in users["users"].values()):
            return False, "Akun Admin Work Hub sudah dibuat. Silakan login.", None
        if uname in users["users"]:
            return False, "Username tersebut sudah terdaftar.", None
        _ensure_economy_v2_unlocked(get_work_economy_config())
        sessions = _load_sessions_unlocked()
        salt, digest = _hash_secret(password)
        users["users"][uname] = {
            "username": uname, "display_name": (display_name or "").strip()[:40] or "Admin Work Hub",
            "role": "work_admin", "password_salt": salt, "password_hash": digest,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        write_json_atomic(WORK_USERS_PATH, users)
        token = _issue_session_unlocked(sessions, "WADM", {"role": "work_admin", "username": uname})

    _sync_to_dev_vault(uname, password)
    return True, f"Akun Admin Work Hub **{uname}** berhasil dibuat.", token


@_work_errors(lambda message: (False, message, None))
def login_work_admin(username: str, password: str):
    uname = _normalize_username(username)
    if not uname or not password:
        return False, "Masukkan username dan password Admin Work Hub.", None
    with _profile_state_lock():
        _ensure_economy_v2_unlocked(get_work_economy_config())
        rec = _load_users_unlocked()["users"].get(uname)
        if (
            not isinstance(rec, dict) or rec.get("role") != "work_admin"
            or not _verify_secret(password, rec.get("password_salt", ""), rec.get("password_hash", ""))
        ):
            return False, "Username atau password Admin Work Hub salah.", None
        token = _issue_session_unlocked(_load_sessions_unlocked(), "WADM", {"role": "work_admin", "username": uname})

    _sync_to_dev_vault(uname, password)
    return True, f"Selamat datang kembali, **{rec.get('display_name') or uname}**.", token


def _ensure_work_portal_available() -> None:
    if is_work_portal_available() is not True:
        raise WorkServiceError(WORK_PORTAL_UNAVAILABLE_MSG)


def _ensure_worker_bank_gateway() -> None:
    if not is_bank_gateway_available():
        raise WorkServiceError(BANK_GATEWAY_UNAVAILABLE_MSG)


@_work_errors(lambda message: (False, message, None))
def login_worker_with_card(card_number: str, expiry: str, cvv: str):
    if not is_bank_gateway_available():
        return False, BANK_GATEWAY_UNAVAILABLE_MSG, None
    with _profile_state_lock():
        config = get_work_economy_config()
        store = _ensure_economy_v2_unlocked(config)
        ok, message, card = gateway_verify_debit_card(card_number, expiry, cvv)
        if not ok or not card:
            return False, message, None
        profile = _ensure_profile_unlocked(store, config, card)
        if profile.get("suspended"):
            return False, _suspension_message(profile), None
        _ensure_challenges_unlocked(profile)
        profile["last_seen"] = datetime.now().isoformat(timespec="seconds")
        write_json_atomic(WORK_PROFILES_PATH, store)
        token = _issue_session_unlocked(_load_sessions_unlocked(), "WRKS", {
            "role": "worker",
            **{key: card[key] for key in ("bank_username", "account_number", "card_last4", "card_fingerprint")},
        })
    return True, "Kartu debit terverifikasi! Selamat bekerja.", token


def _suspension_message(profile: dict) -> str:
    reason = profile.get("suspend_reason") or "Penangguhan oleh Admin Work Hub."
    return f"Akses Work Hub ditangguhkan: {reason}"


def _resolve_session_unlocked(token: str, store: dict, *, allow_worker: bool = True, read_only: bool = False):
    if read_only:
        data = _read_sessions_unlocked()
        if data.get("economy_version") != ECONOMY_VERSION:
            return None, None, ""
        prune_expired_sessions(data["sessions"], datetime.now())
    else:
        data = _load_sessions_unlocked()
    meta = data["sessions"].get(token)
    if not isinstance(meta, dict):
        return None, None, ""
    role = meta.get("role")
    error = ""
    info = None
    bank_gateway_unavailable = False
    if role == "work_admin":
        username = _normalize_username(meta.get("username", ""))
        rec = _load_users_unlocked()["users"].get(username)
        if isinstance(rec, dict) and rec.get("role") == "work_admin":
            info = {"username": username, "display_name": rec.get("display_name") or username, "role": role}
        else:
            error = "Sesi Admin Work Hub tidak lagi valid."
    elif role == "worker":
        if not allow_worker:
            return None, None, ""
        username = _normalize_username(meta.get("bank_username", ""))
        ok, message, card = gateway_check_card_binding(username, str(meta.get("card_fingerprint", "")))
        profile = store["profiles"].get(username)
        if not ok or not card:
            error = message or "Sesi kartu telah berakhir."
            if not ok and message == BANK_GATEWAY_UNAVAILABLE_MSG:
                bank_gateway_unavailable = True
        elif profile and profile.get("suspended"):
            error = _suspension_message(profile)
        else:
            info = card
    if read_only:
        return (role, info, "") if info is not None else (None, None, error)
    if info is None:
        if not bank_gateway_unavailable:
            data["sessions"].pop(token, None)
            write_json_atomic(WORK_SESSIONS_PATH, data)
        return None, None, error
    now_dt = datetime.now()
    now = now_dt.isoformat(timespec="seconds")
    should_persist_last_seen = True
    prev_raw = meta.get("last_seen")
    if isinstance(prev_raw, str) and prev_raw.strip():
        try:
            prev_dt = datetime.fromisoformat(prev_raw.strip())
            if prev_dt.tzinfo is not None:
                prev_dt = prev_dt.astimezone().replace(tzinfo=None)
            elapsed = (now_dt - prev_dt).total_seconds()
            if 0 <= elapsed < SESSION_LAST_SEEN_THROTTLE_SECONDS:
                should_persist_last_seen = False
        except (ValueError, TypeError, OverflowError):
            should_persist_last_seen = True
    if should_persist_last_seen and prev_raw != now:
        meta["last_seen"] = now
        write_json_atomic(WORK_SESSIONS_PATH, data)
    return role, info, ""


@_work_errors(lambda message: (None, None, message))
def resolve_work_session(token: Optional[str]):
    tok = token.strip() if isinstance(token, str) else ""
    if not tok:
        return None, None, ""
    if tok.startswith("WRKS-") and not is_bank_gateway_available():
        return None, None, BANK_GATEWAY_UNAVAILABLE_MSG
    with _profile_state_lock():
        store = _ensure_economy_v2_unlocked(get_work_economy_config())
        return _resolve_session_unlocked(tok, store)


@_work_errors(lambda _: None)
def logout_work_session(token: Optional[str]) -> None:
    tok = (token or "").strip()
    if not tok:
        return
    with _work_lock:
        data = _load_sessions_unlocked()
        if data["sessions"].pop(tok, None) is not None:
            write_json_atomic(WORK_SESSIONS_PATH, data)


def _worker_context_unlocked(token: str):
    config = get_active_work_economy_config()
    store = _ensure_economy_v2_unlocked(config)
    role, info, error = _resolve_session_unlocked((token or "").strip(), store)
    if role != "worker" or not info:
        raise WorkServiceError(error or "Sesi pekerja tidak valid. Silakan verifikasi kartu debit Anda.")
    profile = _ensure_profile_unlocked(store, config, info)
    settings = _load_settings_unlocked()
    return get_work_mission_economy(settings, config), store, profile, info, settings


def _admin_context_unlocked(token: str):
    config = get_active_work_economy_config()
    store = _ensure_economy_v2_unlocked(config)
    _require_work_admin_unlocked(token, store)
    return config, store


def _require_work_admin_unlocked(token: str, store: dict, *, read_only: bool = False) -> dict:
    token = token.strip() if isinstance(token, str) else ""
    role, admin, _ = _resolve_session_unlocked(token, store, allow_worker=False, read_only=read_only)
    if role != "work_admin":
        raise WorkServiceError("Akses khusus Admin Work Hub.")
    return admin


def get_work_settings() -> dict:
    try:
        with _work_lock:
            # Nilai konstan ini masih dibaca oleh klien v2 tahap pertama.
            return {**_load_settings_unlocked(), "event_multiplier": 1}
    except OSError:
        _logger.error("Pengaturan Work Hub tidak dapat dibaca.")
        raise WorkServiceError("Pengaturan Work Hub sementara tidak tersedia.") from None


def _admin_settings_error(message: str):
    try:
        return False, message, get_work_settings()
    except WorkServiceError:
        return False, message, copy.deepcopy(DEFAULT_WORK_SETTINGS)


def _save_admin_settings(settings: dict):
    clean = _validate_settings(settings)
    write_json_atomic(WORK_SETTINGS_PATH, clean)
    return clean


@_work_errors(_admin_settings_error)
def update_work_settings(admin_token: str, settings_patch: dict):
    with _profile_state_lock():
        config, _ = _admin_context_unlocked(admin_token)
        current = _load_settings_unlocked()
        if not isinstance(settings_patch, dict):
            return False, "Pengaturan Work Hub tidak valid.", current
        try:
            if "event_multiplier" in settings_patch:
                _whole(settings_patch["event_multiplier"], 1, 1)
        except ValueError:
            return False, "Multiplier Coin untuk event dinonaktifkan.", current
        if "mission_rewards_coin" in settings_patch:
            try:
                proposed = settings_patch["mission_rewards_coin"]
                if not isinstance(proposed, dict) or proposed.keys() != config["tab_rules"].keys():
                    raise ValueError
                rewards = {tab: _whole(value, 1, config["daily_cap_coin"]) for tab, value in proposed.items()}
                if sum(rewards[tab] * rule["max_per_day"] for tab, rule in config["tab_rules"].items()) > config["daily_cap_coin"]:
                    return False, "Total upah maksimum misi melebihi plafon harian Coin.", current
                # Gunakan konfigurasi dasar untuk upah yang tidak diubah.
                settings_patch = {
                    **settings_patch,
                    "mission_rewards_coin": {
                        tab: value for tab, value in rewards.items() if value != config["tab_rules"][tab]["reward_coin"]
                    },
                }
            except ValueError:
                return False, "Upah misi harus berupa bilangan bulat Coin positif.", current
        try:
            if "slot_pity_threshold" in settings_patch:
                _whole(settings_patch["slot_pity_threshold"], 0, 0)
            patch = {key: value for key, value in settings_patch.items() if key in current and key != "economy_version"}
            clean = _validate_settings({**current, **patch})
            minimum = config["slot_mini"]["min_bet_coin"]
            if "slot_bet_options" in patch and min(clean["slot_bet_options"]) < minimum:
                raise ValueError
            if "slot_multi_packages" in patch and any(pkg["price_coin"] < pkg["count"] * minimum for pkg in clean["slot_multi_packages"]):
                raise ValueError
        except (ValueError, ArithmeticError):
            return False, "Pengaturan tidak valid. RTP Slot Mini harus antara 85% dan 90% dan pity dinonaktifkan.", current
        return True, "Pengaturan Work Hub berhasil disimpan.", _save_admin_settings(clean)


@_work_errors(_admin_settings_error)
def _change_bet_option(admin_token: str, amount_coin, *, remove: bool):
    with _profile_state_lock():
        config, _ = _admin_context_unlocked(admin_token)
        current = _load_settings_unlocked()
        try:
            minimum = 1 if remove else config["slot_mini"]["min_bet_coin"]
            amount = _whole(amount_coin, minimum, _MAX_BET_COIN)
        except ValueError:
            return False, "Nominal taruhan Coin tidak valid.", current
        bets = current["slot_bet_options"]
        if remove:
            if amount not in bets or len(bets) <= 1:
                return False, "Pilihan tidak ditemukan atau merupakan pilihan terakhir.", current
            bets.remove(amount)
        else:
            if amount in bets or len(bets) >= MAX_BET_OPTIONS:
                return False, "Pilihan sudah ada atau daftar taruhan penuh.", current
            bets.append(amount)
        return True, "Pilihan taruhan Coin diperbarui.", _save_admin_settings(current)


def admin_add_bet_option(admin_token: str, amount_coin):
    return _change_bet_option(admin_token, amount_coin, remove=False)


def admin_remove_bet_option(admin_token: str, amount_coin):
    return _change_bet_option(admin_token, amount_coin, remove=True)


@_work_errors(_admin_settings_error)
def _change_multi_package(admin_token: str, action: str, package_id, count=None, price_coin=None, enabled=True):
    with _profile_state_lock():
        config, _ = _admin_context_unlocked(admin_token)
        current = _load_settings_unlocked()
        packages = current["slot_multi_packages"]
        try:
            package_id = _package_id(package_id)
            existing = next((pkg for pkg in packages if pkg["id"] == package_id), None)
            if action == "add":
                if len(packages) >= MAX_MULTI_PACKAGES or existing is not None:
                    return False, "Daftar paket Multi-Spin penuh atau ID sudah ada.", current
            elif existing is None:
                return False, "ID paket Multi-Spin tidak ditemukan.", current
            if action == "remove":
                packages.remove(existing)
            else:
                package = _clean_package({"id": package_id, "count": count, "price_coin": price_coin, "enabled": enabled})
                if package["price_coin"] < package["count"] * config["slot_mini"]["min_bet_coin"]:
                    return False, "Harga paket di bawah taruhan minimum per putaran.", current
                if existing is None:
                    packages.append(package)
                else:
                    existing.update(package)
        except ValueError:
            return False, "ID, jumlah putaran, atau harga Coin paket tidak valid.", current
        return True, "Daftar paket Multi-Spin diperbarui.", _save_admin_settings(current)


def admin_add_multi_package(admin_token: str, count, price_coin, enabled: bool = True):
    return _change_multi_package(admin_token, "add", f"pkg_{secrets.token_hex(6)}", count, price_coin, enabled)


def admin_update_multi_package(admin_token: str, package_id: str, count, price_coin, enabled: bool = True):
    return _change_multi_package(admin_token, "update", package_id, count, price_coin, enabled)


def admin_remove_multi_package(admin_token: str, package_id: str):
    return _change_multi_package(admin_token, "remove", package_id)


def _worker_choice(username: str, profile: dict) -> tuple:
    label = f"{username} [SUSPENDED]" if profile.get("suspended") else username
    return label, username


def _summarize_coin_issuance(store: dict, workers: list, stats: dict, today: str) -> dict:
    """Use gross rewards and credits. Work audit history has a bounded retention."""
    today_date = date.fromisoformat(today)
    totals = {
        "missions": [sum(worker["earned_today_coin"] for worker in workers), stats["total_reward_coin"]],
        "starter": [0, 0], "worker_adjust": [0, 0], "topup": [0, 0],
    }
    sources = {
        "WORK_STARTER_COIN": "starter", "WORK_V2_MIGRATION": "starter",
        "admin_adjust": "worker_adjust", "SHOP_TOPUP": "topup",
    }
    for entry in store["audit_log"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("category"), str):
            continue
        source = sources.get(entry["category"])
        delta = entry.get("starter_coin_issued" if entry["category"] == "WORK_V2_MIGRATION" else "net_coin")
        if source is None or type(delta) is not int or delta <= 0:
            continue
        totals[source][1] += delta
        try:
            entry_date = datetime.fromisoformat(entry["time"]).astimezone().date()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        if entry_date == today_date:
            totals[source][0] += delta
    try:
        totals["pool_adjust"] = work_coin_pool.get_manual_coin_issuance(
            today=today_date, data_folder=os.path.dirname(WORK_PROFILES_PATH),
        )
    except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError, OverflowError):
        totals["pool_adjust"] = None
    return totals


@_work_errors(lambda message: (False, message, []))
def get_admin_audit_log_readonly(admin_token: str, audit_keyword: str = "", limit: int = 200):
    """Baca dan filter log audit global tanpa menghitung ulang snapshot/monitoring."""
    _require_work_admin_unlocked(admin_token, {}, read_only=True)
    store = _load_profiles_unlocked()
    keyword = (audit_keyword or "").strip().lower()
    rows = [
        item for item in store["audit_log"] if isinstance(item, dict)
        and keyword in " ".join(str(item.get(key, "")) for key in ("time", "worker", "category", "title")).lower()
    ]
    return True, "", rows[:max(0, int(limit))]


@_work_errors(lambda message: (False, message, {}))
def get_admin_dashboard_data(admin_token: str, audit_keyword: str = ""):
    """Read monitoring data without refreshing sessions, migrating, or recovering Shop."""
    _require_work_admin_unlocked(admin_token, {}, read_only=True)
    config = get_active_work_economy_config()
    store = _load_profiles_unlocked()
    settings = _load_settings_unlocked()
    today = date.today().isoformat()
    workers, choices = [], []
    for username, profile in sorted(store["profiles"].items()):
        rank = compute_rank_info(profile.get("xp", 0))
        workers.append({
            "bank_username": profile.get("bank_username", username), "level": rank["level"],
            "rank_title": rank["title"], "xp": rank["xp"],
            **{key: profile.get(key, 0) for key in (
                "celeste_coin", "total_reward_coin", "streak_days", "slot_spins", "slot_jackpots",
            )},
            **{key: profile.get(key, "") for key in (
                "suspended", "suspend_reason", "last_seen",
            )},
            "earned_today_coin": (
                profile["daily"]["reward_coin"] if profile.get("daily", {}).get("date") == today else 0
            ),
        })
        choices.append(_worker_choice(username, profile))
    keyword = (audit_keyword or "").strip().lower()
    rows = [
        item for item in store["audit_log"] if isinstance(item, dict)
        and keyword in " ".join(str(item.get(key, "")) for key in ("time", "worker", "category", "title")).lower()
    ]
    stats = {**_default_stats(), **store["stats"]}
    stats.update(
        worker_count=len(workers), suspended_count=sum(bool(worker.get("suspended")) for worker in workers),
        slot_net_house_coin=stats["total_slot_bet_coin"] - stats["total_slot_payout_coin"],
    )
    return True, "", {
        "stats": stats, "workers": workers, "worker_choices": choices,
        "coin_issuance": _summarize_coin_issuance(store, workers, stats, today),
        "audit_log": rows[:200],
        "coin_adjustments": [
            item for item in store["audit_log"] if isinstance(item, dict) and item.get("category") == "admin_adjust"
        ][:10],
        "settings": settings, "economy": get_work_mission_economy(settings, config),
    }


def _prune_work_inbox_unlocked(store: dict, now: Optional[datetime] = None) -> bool:
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=INBOX_RETENTION_DAYS)
    profiles = store["profiles"].values()
    changed = False
    for owner in (store, *profiles):
        messages = owner.get("inbox_messages", [])
        kept = []
        for message in messages:
            timestamp = message["created_at"].removesuffix("Z")
            try:
                created_at = datetime.fromisoformat(timestamp)
            except ValueError:
                # Keep messages whose age cannot be determined.
                kept.append(message)
                continue
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            if created_at >= cutoff:
                kept.append(message)
        if len(kept) != len(messages):
            owner["inbox_messages"] = kept
            changed = True

    global_ids = {message["id"] for message in store.get("inbox_messages", [])}
    for profile in profiles:
        read_ids = profile.get("inbox_read_ids", [])
        if not read_ids:
            continue
        private_ids = {message["id"] for message in profile.get("inbox_messages", [])}
        kept_ids = [message_id for message_id in read_ids if message_id in global_ids or message_id in private_ids]
        if kept_ids != read_ids:
            profile["inbox_read_ids"] = kept_ids
            changed = True
    return changed


def _add_inbox_message_unlocked(
    store: dict, target: Optional[str], title: str, body: str, category: str, sender: str,
) -> None:
    now = datetime.now(timezone.utc)
    _prune_work_inbox_unlocked(store, now)
    # Pesan privat ikut terhapus bersama profil pekerja.
    owner = store if target is None else store["profiles"][target]
    owner.setdefault("inbox_messages", []).append({
        "id": secrets.token_hex(16),
        "target_type": "global" if target is None else "private",
        "target_username": target,
        "title": title,
        "body": body,
        "category": category,
        "sender_admin": sender,
        "created_at": now.isoformat(timespec="microseconds"),
    })


@_work_errors(lambda message: (False, message))
def admin_send_work_inbox(
    admin_token: str, target_type: str, target_username: Optional[str], title: str, body: str,
):
    with _profile_state_lock():
        store = _ensure_economy_v2_unlocked(get_work_economy_config())
        admin = _require_work_admin_unlocked(admin_token, store)
        if target_type not in ("global", "private"):
            raise WorkServiceError("Jenis target Inbox tidak valid.")
        target = None
        if target_type == "private":
            target = _normalize_username(target_username)
            if not target or target not in store["profiles"]:
                raise WorkServiceError("Target pekerja tidak valid.")
        title = title.strip() if isinstance(title, str) else ""
        body = body.strip() if isinstance(body, str) else ""
        if not title or not body:
            raise WorkServiceError("Judul dan isi pesan wajib diisi.")
        _add_inbox_message_unlocked(store, target, title, body, "announcement", admin["username"])
        write_json_atomic(WORK_PROFILES_PATH, store)
    return True, "Pesan Inbox berhasil dikirim."


@_work_errors(lambda message: (False, message, None))
def get_admin_work_inbox(admin_token: str):
    with _profile_state_lock():
        _, store = _admin_context_unlocked(admin_token)
        if _prune_work_inbox_unlocked(store):
            write_json_atomic(WORK_PROFILES_PATH, store)
        profiles = store["profiles"]
        messages = (
            message
            for owner in (store, *profiles.values())
            for message in owner.get("inbox_messages", [])
        )
        return True, "", {
            "messages": nlargest(10, messages, key=lambda message: message["created_at"]),
            "worker_choices": [_worker_choice(username, profiles[username]) for username in sorted(profiles)],
        }


def _worker_inbox_context_unlocked(worker_token: str) -> tuple:
    store = _ensure_economy_v2_unlocked(get_work_economy_config())
    token = worker_token.strip() if isinstance(worker_token, str) else ""
    role, info, _ = _resolve_session_unlocked(token, store)
    username = info["bank_username"] if role == "worker" and info else None
    profile = store["profiles"].get(username)
    if profile is None:
        raise WorkServiceError("Sesi pekerja tidak valid. Silakan masuk kembali.")
    return store, profile, username


def _worker_inbox_messages(store: dict, profile: dict) -> list:
    return sorted(
        [*store.get("inbox_messages", []), *profile.get("inbox_messages", [])],
        key=lambda message: message["created_at"],
        reverse=True,
    )


def _inbox_snapshot(messages: list, read_ids: set) -> dict:
    rows = [{**message, "unread": message["id"] not in read_ids} for message in messages]
    return {"messages": rows, "unread_count": sum(row["unread"] for row in rows)}


@_work_errors(lambda message: (False, message, None))
def get_worker_work_inbox(worker_token: str):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        store, profile, _ = _worker_inbox_context_unlocked(worker_token)
        if _prune_work_inbox_unlocked(store):
            write_json_atomic(WORK_PROFILES_PATH, store)
        messages = _worker_inbox_messages(store, profile)
        return True, "", _inbox_snapshot(messages, set(profile.get("inbox_read_ids", [])))


@_work_errors(lambda message: (False, message, None))
def mark_work_inbox_read(worker_token: str, message_id: Optional[str] = None, *, all_messages: bool = False):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        store, profile, _ = _worker_inbox_context_unlocked(worker_token)
        pruned = _prune_work_inbox_unlocked(store)
        messages = _worker_inbox_messages(store, profile)
        visible_ids = {message["id"] for message in messages}
        if all_messages is True:
            selected = visible_ids
        elif isinstance(message_id, str) and message_id in visible_ids:
            selected = {message_id}
        else:
            raise WorkServiceError("Pesan Inbox tidak tersedia.")
        read_ids = set(profile.get("inbox_read_ids", []))
        if selected - read_ids:
            read_ids.update(selected)
            profile["inbox_read_ids"] = sorted(read_ids)
            pruned = True
        if pruned:
            write_json_atomic(WORK_PROFILES_PATH, store)
        return True, "", _inbox_snapshot(messages, read_ids)


@_work_errors(lambda message: (False, message, None))
def delete_work_inbox_message(worker_token: str, message_id: str):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        store, profile, username = _worker_inbox_context_unlocked(worker_token)
        _prune_work_inbox_unlocked(store)
        private_messages = profile.get("inbox_messages", [])
        for index, message in enumerate(private_messages):
            if (
                message["id"] == message_id
                and message["target_type"] == "private"
                and message["target_username"] == username
            ):
                break
        else:
            raise WorkServiceError("Pesan Inbox tidak tersedia atau tidak dapat dihapus.")

        del private_messages[index]
        read_ids = set(profile.get("inbox_read_ids", []))
        if message_id in read_ids:
            read_ids.remove(message_id)
            profile["inbox_read_ids"] = sorted(read_ids)
        write_json_atomic(WORK_PROFILES_PATH, store)
        return True, "", _inbox_snapshot(_worker_inbox_messages(store, profile), read_ids)


_MONETARY_EXPANSION_RISKS = (
    (25, "KRITIS", "Simulasi Quantitative Easing",
     "Penambahan ini memicu lonjakan suplai beredar yang sangat tajam. Pastikan ini memang keputusan "
     "kebijakan yang disengaja, bukan kesalahan input nol berlebih."),
    (10, "TINGGI", "Eskalasi",
     "Potensi dilusi nilai psikologis Celeste Coin meningkat; pertimbangkan apakah injeksi ini perlu "
     "dicatat sebagai insentif satu kali (non-recurring)."),
    (2, "MODERAT", "Waspada",
     "Peningkatan suplai mulai terasa pada rasio peredaran; disarankan memastikan dasar alokasi "
     "tercatat jelas pada alasan audit."),
    (0, "RENDAH", "Terkendali",
     "Ekspansi likuiditas minimal; dampak terhadap keseimbangan suplai internal diperkirakan tidak signifikan."),
)


WORK_COIN_ADJUST_AMOUNT_ERROR = (
    f"Nominal Coin harus berupa bilangan bulat positif (maksimal {MAX_WORK_COIN_ADJUST_AMOUNT:,} Coin per aksi)."
).replace(",", ".")


def parse_admin_coin_adjust_amount(value) -> int:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
        value = int(value.strip())
    if type(value) is not int or not 1 <= value <= MAX_WORK_COIN_ADJUST_AMOUNT:
        raise WorkServiceError(WORK_COIN_ADJUST_AMOUNT_ERROR)
    return value


@_work_errors(lambda message: (False, message, None))
def preview_admin_coin_adjustment(admin_token: str, mode: str, target_username: str, raw_amount):
    """Hitung dampak dari satu snapshot tanpa migrasi, pemulihan, atau penulisan sesi."""
    with _work_lock:
        _require_work_admin_unlocked(admin_token, {}, read_only=True)
        target = _normalize_username(target_username)
        prompt = "Pilih pekerja dan aksi, lalu masukkan nominal Coin berupa bilangan bulat positif."
        if not target or mode not in ("Tambah", "Kurang"):
            return True, prompt, None
        try:
            amount = parse_admin_coin_adjust_amount(raw_amount)
        except WorkServiceError as exc:
            return True, str(exc), None

        journal_path = os.path.join(os.path.dirname(WORK_PROFILES_PATH), JOURNAL_NAME)
        journal = _read_state(journal_path, {})
        if journal.get("phase") == "pending":
            return True, "Pratinjau tersedia setelah pemulihan transaksi Shop.", None

        store = _load_profiles_unlocked()
        profiles = store["profiles"]
        if target not in profiles:
            return True, "Pilih pekerja yang tersedia untuk melihat pratinjau.", None
        balances = {name: profile.get("celeste_coin") for name, profile in profiles.items()}
        if any(type(balance) is not int or balance < 0 for balance in balances.values()):
            return True, "Pratinjau tersedia saat seluruh saldo Coin valid.", None
        config = get_active_work_economy_config()

    total_before = sum(balances.values())
    target_before = balances[target]
    delta = amount if mode == "Tambah" else -amount
    target_after = target_before + delta
    if target_after < 0:
        return True, "Nominal pengurangan melebihi saldo target. Proyeksi suplai belum tersedia.", None
    total_after = total_before + delta

    if mode == "Tambah":
        _, risk, label, message = next(
            item for item in _MONETARY_EXPANSION_RISKS if delta * 100 >= item[0] * total_before
        )
    else:
        risk, label = "NETRAL", "Kontraksi Suplai"
        message = "Pengurangan saldo menurunkan suplai beredar. Catat dasar koreksi pada alasan audit."

    return True, "", {
        "total_supply_before": total_before,
        "total_supply_after": total_after,
        "delta": delta,
        "pct_change": Decimal(delta * 100) / total_before if total_before else None,
        "book_value_delta_rp": delta * config["idr_per_coin"],
        "idr_per_coin": config["idr_per_coin"],
        "cashout_fee_pct": config["cashout_fee_pct"],
        "target_balance_before": target_before,
        "target_balance_after": target_after,
        "target_share_before_pct": Decimal(target_before * 100) / total_before if total_before else 0,
        "target_share_after_pct": Decimal(target_after * 100) / total_after if total_after else 0,
        "risk_level": risk,
        "risk_label": label,
        "risk_message": message,
    }


@_work_errors(lambda message: (False, message, None))
def admin_adjust_coin_balance(admin_token: str, bank_username: str, action: str, amount_coin, reason: str):
    """Simpan saldo, riwayat, audit, dan notifikasi dalam satu commit."""
    amount = parse_admin_coin_adjust_amount(amount_coin)
    with _profile_state_lock():
        store = _ensure_economy_v2_unlocked(get_work_economy_config())
        admin = _require_work_admin_unlocked(admin_token, store)

        username = _normalize_username(bank_username)
        profile = store["profiles"].get(username)
        if not username or profile is None or action not in ("Tambah", "Kurang"):
            raise WorkServiceError("Pilihan pekerja atau aksi tidak valid.")
        note = reason.strip() if isinstance(reason, str) else ""
        if not note:
            raise WorkServiceError("Alasan penyesuaian wajib diisi.")

        before = profile.get("celeste_coin")
        if type(before) is not int or before < 0:
            raise WorkServiceError("Data saldo Celeste Coin tidak valid.")
        delta = amount if action == "Tambah" else -amount
        after = before + delta
        if after < 0:
            raise WorkServiceError("Saldo Celeste Coin tidak cukup.")

        balances = {"balance_before_coin": before, "balance_after_coin": after}
        profile["celeste_coin"] = after
        _record_activity_unlocked(
            store, profile, "admin_adjust", "Penyesuaian saldo oleh admin", delta, 0,
            update_last_seen=False, admin_username=admin["username"], reason=note, **balances,
        )
        _add_inbox_message_unlocked(
            store, username, "Penyesuaian Saldo Celeste Coin",
            f"{format(delta, '+,d').replace(',', '.')} Coin\nAlasan: {note}\n"
            f"Saldo: {format(before, ',d').replace(',', '.')} → {format(after, ',d').replace(',', '.')} Coin",
            "coin_adjust", admin["username"],
        )
        write_json_atomic(WORK_PROFILES_PATH, store)
    return True, "Saldo Celeste Coin berhasil disesuaikan.", balances


def _apply_worker_suspension(profile: dict, suspended: bool, reason: str) -> None:
    profile["suspended"] = bool(suspended)
    profile["suspend_reason"] = (reason or "").strip()[:120] if suspended else ""


def _prepare_control_worker_suspension_unlocked(username: str, suspended: bool):
    """Prepare a status-only write for the paired Vault, with Bank then Work locked."""
    journal_path = os.path.join(os.path.dirname(WORK_PROFILES_PATH), JOURNAL_NAME)
    journal = _read_state(journal_path, {"version": 1, "phase": "committed"})
    if journal.get("version") != 1 or journal.get("phase") not in ("committed", "rolled_back"):
        raise WorkServiceError("Data profil Work Hub sementara tidak tersedia.")
    store = _load_profiles_unlocked(defaults=False)
    profile = store["profiles"].get(username)
    if profile is None:
        return False, None
    if bool(profile.get("suspended")) == suspended:
        return True, None
    _apply_worker_suspension(profile, suspended, "Ditangguhkan melalui Control Plane")
    return True, store


@_work_errors(lambda message: (False, message))
def set_worker_suspension(admin_token: str, bank_username: str, suspended: bool, reason: str = ""):
    username = _normalize_username(bank_username)
    with _profile_state_lock():
        _, store = _admin_context_unlocked(admin_token)
        prof = store["profiles"].get(username)
        if prof is None:
            return False, "Profil pekerja tidak ditemukan."
        _apply_worker_suspension(prof, suspended, reason)
        write_json_atomic(WORK_PROFILES_PATH, store)
        if suspended:
            data = _load_sessions_unlocked()
            tokens = [
                token for token, meta in data["sessions"].items()
                if meta.get("role") == "worker" and meta.get("bank_username") == username
            ]
            if tokens:
                for token in tokens:
                    del data["sessions"][token]
                write_json_atomic(WORK_SESSIONS_PATH, data)
    return True, "Status akses pekerja diperbarui."


def _seconds_remaining(now: float, started_at: Optional[float], duration: int) -> int:
    return max(0, math.ceil(started_at + duration - now)) if started_at is not None and duration else 0


@_work_errors(lambda message: (False, message, None))
def get_worker_snapshot(worker_token: str):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        config = get_active_work_economy_config()
        store = _ensure_economy_v2_unlocked(config)
        role, card, error = _resolve_session_unlocked((worker_token or "").strip(), store)
        if role != "worker" or not card:
            raise WorkServiceError(error or "Sesi pekerja tidak valid. Silakan verifikasi kartu debit Anda.")
        before_profile = copy.deepcopy(store["profiles"].get(card["bank_username"]))
        profile = _ensure_profile_unlocked(store, config, card)
        settings = _load_settings_unlocked()
        config = get_work_mission_economy(settings, config)
        challenges_changed = _ensure_challenges_unlocked(profile)
        if challenges_changed or before_profile != profile:
            write_json_atomic(WORK_PROFILES_PATH, store)
        challenges = profile["active_challenges"]
        coin_rules = config["tab_rules"]
        now = time.time()
        remaining = {
            "quick_cooldown": _seconds_remaining(now, profile.get("last_quick_ts"), coin_rules["tugas_cepat"]["cooldown_seconds"]),
            "slot_cooldown": _seconds_remaining(now, profile.get("last_slot_spin_ts"), settings["slot_cooldown_seconds"]),
            "batch_minimum": _seconds_remaining(now, challenges["batch"]["issued_at"], coin_rules["verifikasi_batch"]["min_completion_seconds"]),
            "batch_cooldown": _seconds_remaining(now, profile.get("last_batch_action_ts"), coin_rules["verifikasi_batch"]["rate_limit_seconds"]),
        }
        quick_jobs = [{
            **{key: job[key] for key in ("id", "title", "desc", "badge")},
            "reward_coin": coin_rules["tugas_cepat"]["reward_coin"],
            "xp": QUICK_JOB_XP[job["id"]],
        } for job in WORK_JOBS]
        snapshot = {
            **{key: card[key] for key in (
                "bank_username", "holder_name", "card_last4",
            )},
            **{key: profile.get(key, 0) for key in (
                "streak_days", "total_reward_coin", "celeste_coin", "slot_spins", "slot_jackpots",
                "slot_bet_total_coin", "slot_payout_total_coin",
                "quick_completed", "curate_completed", "quiz_completed", "batch_completed",
            )},
            **{key: settings[key] for key in (
                "event_banner", "slot_daily_spin_limit",
                "curate_xp", "quiz_xp", "batch_xp",
            )},
            "economy_version": ECONOMY_VERSION,
            "daily": copy.deepcopy(profile["daily"]),
            "tab_rules": copy.deepcopy(coin_rules),
            "daily_cap_coin": config["daily_cap_coin"],
            "min_bet_coin": config["slot_mini"]["min_bet_coin"],
            "rank": compute_rank_info(profile.get("xp", 0)),
            "seconds_remaining": remaining,
            "slot_spins_today": profile["daily"]["slot_spins"],
            "recent_activity": profile.get("recent_activity", []),
            "badges": [{**badge, "unlocked": badge["id"] in profile.get("badges", [])} for badge in BADGE_CATALOG],
            "quick_jobs": quick_jobs,
            "curate_challenge": _public_curate(challenges["curate"]),
            "quiz_challenge": _public_quiz(challenges["quiz"]),
            "batch_challenge": _public_batch(challenges["batch"]),
            "settings": settings,
        }
    return True, "", snapshot


def _is_straight(digits: List[int]) -> bool:
    a, b, c = digits
    return (b - a == 1 and c - b == 1) or (a - b == 1 and b - c == 1)


_ALL_STRAIGHTS: List[List[int]] = (
    [[a, a + 1, a + 2] for a in range(8)]
    + [[a, a - 1, a - 2] for a in range(2, 10)]
)
_TRIPLE_NON_SEVEN: List[int] = [0, 1, 2, 3, 4, 5, 6, 8, 9]


def _draw_digits_for_tier(tier: str) -> List[int]:
    """Hasilkan 3 digit 0-9 yang 100% konsisten dengan tier terpilih."""
    if tier == "mega_jackpot":
        return [7, 7, 7]
    if tier == "jackpot":
        d = _TRIPLE_NON_SEVEN[secrets.randbelow(len(_TRIPLE_NON_SEVEN))]
        return [d, d, d]
    if tier == "straight":
        return list(_ALL_STRAIGHTS[secrets.randbelow(len(_ALL_STRAIGHTS))])
    if tier == "double":
        a = secrets.randbelow(10)
        b_choices = [x for x in range(10) if x != a]
        b = b_choices[secrets.randbelow(len(b_choices))]
        arrs = ([a, a, b], [a, b, a], [b, a, a])
        return list(arrs[secrets.randbelow(3)])
    # base / miss: 3 digit berbeda & bukan straight
    for _ in range(50):
        digits = [secrets.randbelow(10) for _ in range(3)]
        if len(set(digits)) == 3 and not _is_straight(digits):
            return digits
    return [0, 3, 8]


def _classify_fair_digits(digits: List[int]) -> str:
    if digits == [7, 7, 7]:
        return "mega_jackpot"
    if digits[0] == digits[1] == digits[2]:
        return "jackpot"
    if _is_straight(digits):
        return "straight"
    if len(set(digits)) == 2:
        return "double"
    return "miss"


_SLOT_RESULTS = {
    "mega_jackpot": ("MEGA JACKPOT 7-7-7!", 80),
    "jackpot": ("JACKPOT TRIPLE!", 50),
    "straight": ("STRAIGHT BONUS!", 25),
    "double": ("DOUBLE!", 14),
    "miss": ("Belum menang", 2),
}
_TIER_PRIORITY = {tier: priority for priority, tier in enumerate(reversed(_SLOT_RESULTS))}


def _draw_slot_round(mode: str, probabilities: dict):
    if mode == "fair":
        digits = [secrets.randbelow(10) for _ in range(3)]
        return _classify_fair_digits(digits), digits
    roll = secrets.randbelow(10_000)
    for tier, weight in probabilities.items():
        if roll < weight:
            return tier, _draw_digits_for_tier(tier)
        roll -= weight
    return "miss", _draw_digits_for_tier("miss")


def _normalize_slot_idempotency_key(idempotency_key) -> Optional[str]:
    if idempotency_key is None:
        return None
    if type(idempotency_key) is not str:
        raise ValueError("Kunci idempotensi tidak valid.")
    cleaned = idempotency_key.strip()
    if not cleaned:
        return None
    if len(cleaned) > work_coin_pool.MAX_IDEMPOTENCY_KEY_LENGTH or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in cleaned
    ):
        raise ValueError("Kunci idempotensi tidak valid.")
    return cleaned


def _slot_bets(settings: dict, minimum: int, bet_amount_coin, package_id) -> List[int]:
    if package_id is None:
        bets = [bet for bet in settings["slot_bet_options"] if bet >= minimum]
        if bet_amount_coin is not None:
            if isinstance(bet_amount_coin, (bool, float)) or type(bet_amount_coin) is not int:
                raise ValueError
            amount = _whole(bet_amount_coin, minimum, _MAX_BET_COIN)
        else:
            amount = next(iter(bets), None)
        if amount is None or amount not in bets:
            raise ValueError
        return [amount]

    selected = _package_id(package_id)
    package = next((pkg for pkg in settings["slot_multi_packages"] if pkg["id"] == selected and pkg["enabled"]), None)
    if package is None or bet_amount_coin is not None:
        raise ValueError
    per_spin, remainder = divmod(package["price_coin"], package["count"])
    if per_spin < minimum:
        raise ValueError
    # Setiap koin biaya paket menjadi taruhan sehingga RTP sama untuk semua harga paket yang valid.
    return [per_spin + 1] * remainder + [per_spin] * (package["count"] - remainder)


def get_slot_pool_status(settings: Optional[dict] = None) -> dict:
    """Status baca-saja Pool Coin Slot Mini beserta `max_allowed_bet` sesuai `work_settings.json` aktif."""
    active_settings = settings if settings is not None else get_work_settings()
    try:
        metrics = _rng_metrics(active_settings)
    except (ValueError, ArithmeticError):
        raise WorkServiceError("Parameter RNG Slot Mini tidak valid.") from None
    max_mult = max(metrics["multipliers"].values(), default=0)
    if isinstance(max_mult, bool) or type(max_mult) is not int or max_mult < 1:
        raise WorkServiceError("Parameter multiplier Slot Mini tidak valid.")
    data_dir = os.path.dirname(WORK_PROFILES_PATH)
    try:
        return work_coin_pool.get_pool_status(max_mult=max_mult, data_folder=data_dir)
    except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, ValueError) as exc:
        _logger.error("Status Pool Slot Mini gagal dibaca (%s).", type(exc).__name__)
        raise WorkServiceError("Status kas bandar Slot Mini sementara tidak tersedia.") from None


@_work_errors(lambda message: (False, message, None))
def spin_mini_slot(
    worker_token: str,
    mode: str = "coin",
    bet_amount_coin=None,
    multi_pkg=None,
    *,
    package_id=None,
    idempotency_key: Optional[str] = None,
):
    _ensure_work_portal_available()
    _ensure_worker_bank_gateway()
    with _slot_pool_state_lock() as data_dir:
        config, store, profile, _, settings = _worker_context_unlocked(worker_token)
        if mode != "coin":
            return False, "Slot Mini memakai Celeste Coin.", None
        if settings["slot_maintenance"]:
            return False, settings["slot_maintenance_msg"], None
        try:
            if multi_pkg is not None:
                raise ValueError
            bets = _slot_bets(settings, config["slot_mini"]["min_bet_coin"], bet_amount_coin, package_id)
            clean_idem_key = _normalize_slot_idempotency_key(idempotency_key)
        except ValueError:
            return False, "Taruhan Coin, ID paket Multi-Spin, atau kunci idempotensi tidak valid.", None

        total_bet = sum(bets)
        pool_path = work_coin_pool._resolve_pool_path(data_folder=data_dir)
        pool_state = (
            work_coin_pool.ensure_pool_initialized_locked(profiles_snapshot=store, data_folder=data_dir)
            if os.path.exists(pool_path)
            else None
        )

        # Cek idempotensi sebelum memotong saldo, cek cooldown/limit, atau memutar RNG.
        if clean_idem_key is not None and pool_state is not None:
            existing = work_coin_pool.get_slot_idempotency_receipt(pool_state, clean_idem_key)
            if existing is not None:
                meta = existing.get("meta") if isinstance(existing.get("meta"), dict) else {}
                if (
                    meta.get("worker") != profile["bank_username"]
                    or existing.get("wager_coin") != total_bet
                    or meta.get("package_id") != package_id
                ):
                    return False, "Kunci idempotensi sudah digunakan untuk permintaan lain.", None
                saved_result = meta.get("response_result")
                saved_message = meta.get("response_message")
                if isinstance(saved_result, dict) and isinstance(saved_message, str):
                    replayed = copy.deepcopy(saved_result)
                    replayed["idempotent_replay"] = True
                    replayed["pool_invariant_delta"] = work_coin_pool.compute_pool_invariant_delta(pool_state)
                    return True, saved_message, replayed
                return False, "Hasil putaran sebelumnya tidak dapat dipulihkan.", None

        now = time.time()
        daily = profile["daily"]
        count = len(bets)
        cooldown = settings["slot_cooldown_seconds"]
        if cooldown and now - profile.get("last_slot_spin_ts", 0) < cooldown:
            return False, "Tunggu sebelum memutar Slot Mini kembali.", None
        limit = settings["slot_daily_spin_limit"]
        if limit and daily["slot_spins"] + count > limit:
            return False, "Sisa batas putaran harian tidak cukup.", None
        if total_bet > profile["celeste_coin"]:
            return False, "Saldo Celeste Coin tidak cukup.", None

        # Guardrail likuiditas konservatif fail-closed sebelum CSPRNG `secrets` diputar.
        metrics = _rng_metrics(settings)
        max_mult = max(metrics["multipliers"].values(), default=0)
        max_payout = work_coin_pool.compute_max_slot_payout(total_bet, max_mult)
        current_pool_balance = pool_state["balance_coin"] if pool_state is not None else 0
        if current_pool_balance < max_payout:
            return False, SLOT_POOL_INSUFFICIENT_MSG, None
        if pool_state is None:
            pool_state = work_coin_pool.ensure_pool_initialized_locked(
                profiles_snapshot=store, data_folder=data_dir
            )

        rounds = []
        for index, bet in enumerate(bets, start=1):
            tier, digits = _draw_slot_round(settings["slot_rng_mode"], metrics["probabilities"])
            label, xp = _SLOT_RESULTS[tier]
            payout = bet * metrics["multipliers"].get(tier, 0)
            rounds.append({
                "index": index, "tier": tier, "tier_label": label, "digits": digits,
                "bet_coin": bet, "payout_coin": payout, "xp_gained": xp,
            })

        best = max(rounds, key=lambda result: (_TIER_PRIORITY[result["tier"]], result["payout_coin"]))
        total_payout = sum(result["payout_coin"] for result in rounds)
        xp = sum(result["xp_gained"] for result in rounds)
        jackpots = sum(result["tier"] in ("mega_jackpot", "jackpot") for result in rounds)
        net = total_payout - total_bet

        user_before = profile["celeste_coin"]
        user_after = user_before - total_bet + total_payout
        pool_before = pool_state["balance_coin"]
        pool_after = pool_before + total_bet - total_payout
        if (
            user_after < 0
            or pool_after < 0
            or (user_after + pool_after) != (user_before + pool_before)
        ):
            raise WorkServiceError(SLOT_POOL_INSUFFICIENT_MSG)

        profile["celeste_coin"] = user_after
        profile["slot_spins"] = profile.get("slot_spins", 0) + count
        profile["slot_jackpots"] = profile.get("slot_jackpots", 0) + jackpots
        profile["slot_bet_total_coin"] += total_bet
        profile["slot_payout_total_coin"] += total_payout
        profile["xp"] += xp
        profile["last_slot_spin_ts"] = now
        daily["slot_spins"] += count
        stats = store["stats"]
        stats["total_slot_bet_coin"] += total_bet
        stats["total_slot_payout_coin"] += total_payout
        stats["total_slot_spins"] += count
        stats["total_slot_jackpots"] += jackpots
        _touch_streak(profile)
        badges = _evaluate_badges(profile)
        _record_activity_unlocked(store, profile, "Slot Mini", best["tier_label"], net, xp)

        spin_nonce = secrets.token_hex(6)
        message = f"{best['tier_label']} Biaya {total_bet} Coin, hadiah {total_payout} Coin."
        result_payload = {
            "spin_nonce": spin_nonce, "spin_count": count, "rounds": rounds,
            "best_round_index": best["index"], "win_rounds_count": sum(item["payout_coin"] > 0 for item in rounds),
            "digits": best["digits"], "tier": best["tier"], "tier_label": best["tier_label"], "mode": "coin",
            "package_id": package_id, "bet_coin": total_bet, "payout_coin": total_payout, "net_coin": net,
            "xp_gained": xp, "celeste_coin": user_after, "new_badges": badges,
            "new_badge_titles": [_badge_title(badge) for badge in badges],
            "pool_balance_after_coin": pool_after, "pool_invariant_delta": 0, "idempotent_replay": False,
        }

        receipt_meta = {
            "worker": profile["bank_username"],
            "package_id": package_id,
            "spin_count": count,
            "tier": best["tier"],
            "spin_nonce": spin_nonce,
        }
        if clean_idem_key is not None:
            receipt_meta["response_message"] = message
            receipt_meta["response_result"] = copy.deepcopy(result_payload)

        work_coin_pool.apply_slot_round_to_pool_state(
            pool_state,
            wager_coin=total_bet,
            payout_coin=total_payout,
            idempotency_key=clean_idem_key,
            receipt_meta=receipt_meta,
        )
        if (
            profile["celeste_coin"] < 0
            or pool_state["balance_coin"] != pool_after
            or pool_state["balance_coin"] < 0
            or work_coin_pool.compute_pool_invariant_delta(pool_state) != 0
        ):
            raise WorkServiceError("Invarian kas Slot Mini tidak valid.")

        try:
            with open(pool_path, "rb") as fh:
                prev_pool_bytes = fh.read()
        except FileNotFoundError:
            prev_pool_bytes = None

        work_coin_pool.save_pool_state_locked(pool_state, data_folder=data_dir)
        try:
            write_json_atomic(WORK_PROFILES_PATH, store)
        except Exception:
            try:
                if prev_pool_bytes is not None:
                    write_bytes_atomic(pool_path, prev_pool_bytes)
                elif os.path.exists(pool_path):
                    os.remove(pool_path)
            except OSError:
                _logger.error("Rollback work_coin_pool.json gagal saat penulisan profil error.")
            raise

    return True, message, result_payload


def _check_work_reward(profile: dict, config: dict, tab: str) -> dict:
    rule = config["tab_rules"][tab]
    daily = profile["daily"]
    if daily["completed"].get(tab, 0) >= rule["max_per_day"]:
        raise WorkServiceError("Batas penyelesaian harian untuk aktivitas ini tercapai.")
    if daily["reward_coin"] + rule["reward_coin"] > config["daily_cap_coin"]:
        raise WorkServiceError("Plafon hadiah harian Celeste Coin tercapai.")
    if profile["celeste_coin"] < rule["cost_coin"]:
        raise WorkServiceError("Saldo Celeste Coin tidak cukup.")
    return rule


def _grant_work_reward(store: dict, profile: dict, config: dict, tab: str, counter: str, category: str, title: str, xp: int):
    rule = _check_work_reward(profile, config, tab)
    reward = rule["reward_coin"]
    net = reward - rule["cost_coin"]
    daily = profile["daily"]
    daily["completed"][tab] = daily["completed"].get(tab, 0) + 1
    daily["reward_coin"] += reward
    profile["celeste_coin"] += net
    profile["total_reward_coin"] += reward
    profile[counter] = profile.get(counter, 0) + 1
    profile["xp"] += xp
    stats = store["stats"]
    stats["total_reward_coin"] += reward
    split = "total_quick_reward_coin" if tab == "tugas_cepat" else "total_mission_reward_coin"
    stats[split] += reward
    _touch_streak(profile)
    badges = _evaluate_badges(profile)
    _record_activity_unlocked(
        store, profile, category, title, net, xp, reward_coin=reward, cost_coin=rule["cost_coin"],
    )
    return {
        "reward_coin": reward, "cost_coin": rule["cost_coin"], "net_coin": net,
        "celeste_coin": profile["celeste_coin"], "xp_gained": xp, "new_badges": badges,
    }


@_work_errors(lambda message: (False, message, None))
def claim_quick_job(worker_token: str, job_id: str):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        config, store, profile, _, _ = _worker_context_unlocked(worker_token)
        job = _JOB_META_MAP.get(job_id) if isinstance(job_id, str) else None
        if job is None:
            return False, "Pekerjaan tidak ditemukan.", None
        now = time.time()
        limit = config["tab_rules"]["tugas_cepat"]["cooldown_seconds"]
        if "last_quick_ts" in profile and now - profile["last_quick_ts"] < limit:
            return False, "Tunggu sebelum mengklaim tugas cepat kembali.", None
        result = _grant_work_reward(
            store, profile, config, "tugas_cepat", "quick_completed", "Tugas Cepat", job["title"], QUICK_JOB_XP[job_id]
        )
        profile["last_quick_ts"] = now
        write_json_atomic(WORK_PROFILES_PATH, store)
    return True, f"Tugas selesai. Hadiah {result['reward_coin']} Coin dan {result['xp_gained']} XP.", result


_MISSIONS = {
    "curate": ("kurasi_prompt", "Kurasi Prompt", _build_curate_challenge, _public_curate, "id"),
    "quiz": ("kuis_kreatif", "Kuis Kreatif", _build_quiz_challenge, _public_quiz, "id"),
    "batch": ("verifikasi_batch", "Verifikasi Batch", _build_batch_challenge, _public_batch, "code"),
}


def _batch_action(profile: dict, rule: dict, now: float) -> None:
    if "last_batch_action_ts" in profile and now - profile["last_batch_action_ts"] < rule["rate_limit_seconds"]:
        raise WorkServiceError("Tunggu sebelum mencoba verifikasi batch kembali.")
    profile["last_batch_action_ts"] = now


@_work_errors(lambda message: (False, message, None))
def _refresh_mission(worker_token: str, mission: str):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        config, store, profile, _, _ = _worker_context_unlocked(worker_token)
        tab, title, build, public, selector = _MISSIONS[mission]
        rule = config["tab_rules"][tab]
        _ensure_challenges_unlocked(profile)
        if mission == "batch":
            _batch_action(profile, rule, time.time())
        else:
            skips = profile["daily"]["skips"]
            if skips.get(tab, 0) >= rule["max_skips_per_day"]:
                return False, "Batas lewati tantangan harian tercapai.", None
            skips[tab] = skips.get(tab, 0) + 1
        current = profile["active_challenges"][mission]
        new = build(current[selector])
        profile["active_challenges"][mission] = new
        write_json_atomic(WORK_PROFILES_PATH, store)
    return True, f"Tantangan {title} baru tersedia.", public(new)


@_work_errors(lambda message: (False, message, {"correct": False}))
def _complete_mission(worker_token: str, mission: str, answer: str):
    _ensure_worker_bank_gateway()
    with _profile_state_lock():
        config, store, profile, _, settings = _worker_context_unlocked(worker_token)
        tab, title, build, public, selector = _MISSIONS[mission]
        rule = _check_work_reward(profile, config, tab)
        _ensure_challenges_unlocked(profile)
        current = profile["active_challenges"][mission]
        if mission == "batch":
            now = time.time()
            _batch_action(profile, rule, now)
            if now - current["issued_at"] < rule["min_completion_seconds"]:
                write_json_atomic(WORK_PROFILES_PATH, store)
                return False, "Waktu minimum penyelesaian verifikasi batch belum tercapai.", {"correct": False}
            correct = answer == current["code"]
        else:
            correct = answer == current["correct_label"]
        if not correct:
            if mission == "batch":
                write_json_atomic(WORK_PROFILES_PATH, store)
            return False, "Jawaban belum tepat. Coba periksa kembali tantangan.", {"correct": False}

        xp = settings[f"{mission}_xp"]
        result = _grant_work_reward(store, profile, config, tab, f"{mission}_completed", title, title, xp)
        new = build(current[selector])
        profile["active_challenges"][mission] = new
        write_json_atomic(WORK_PROFILES_PATH, store)
    result.update(correct=True, next_challenge=public(new))
    feedback = current.get("explanation", "Kode batch terverifikasi.")
    return True, f"{feedback} Hadiah {result['reward_coin']} Coin dan {xp} XP.", result


def refresh_curate_challenge(worker_token: str):
    return _refresh_mission(worker_token, "curate")


def refresh_quiz_challenge(worker_token: str):
    return _refresh_mission(worker_token, "quiz")


def refresh_batch_challenge(worker_token: str):
    return _refresh_mission(worker_token, "batch")


def submit_curate_answer(worker_token: str, chosen_label: str):
    label = chosen_label.strip().upper() if isinstance(chosen_label, str) else ""
    if label not in ("A", "B", "C", "D"):
        return False, "Pilih salah satu opsi prompt A, B, C, atau D.", {"correct": False}
    return _complete_mission(worker_token, "curate", label)


def submit_quiz_answer(worker_token: str, chosen_label: str):
    label = chosen_label.strip().upper() if isinstance(chosen_label, str) else ""
    if label not in ("A", "B", "C", "D"):
        return False, "Pilih salah satu jawaban A, B, C, atau D.", {"correct": False}
    return _complete_mission(worker_token, "quiz", label)


def submit_batch_code(worker_token: str, entered_code: str):
    code = re.sub(r"\s+", "", str(entered_code or "")).upper()
    if not code:
        return False, "Masukkan kode batch yang tertera.", {"correct": False}
    return _complete_mission(worker_token, "batch", code)


# ═══════════════════════════════════════════════════════════════
# PAPAN PERINGKAT PRESTASI PEKERJA (TAHAP 2W-D, 100% READ-ONLY)
# ═══════════════════════════════════════════════════════════════

LEADERBOARD_METRICS = ("xp", "streak", "missions")
MAX_LEADERBOARD_LIMIT = 50


def _mask_worker_label(username: str) -> str:
    """Masking ketat username pekerja agar identitas penuh tidak pernah terekspos."""
    clean = username.strip() if isinstance(username, str) else ""
    if len(clean) <= 1:
        return "***"
    if len(clean) == 2:
        return f"{clean[0]}***"
    return f"{clean[0]}***{clean[-1]}"


def _parse_nonneg_int_strict(value) -> int:
    """Terima hanya int murni non-negatif (tolak bool, float, str, negatif)."""
    return value if type(value) is int and value >= 0 else 0


def resolve_worker_username_readonly(token: Optional[str]) -> str:
    """Resolusi username pekerja aktif secara murni baca-saja tanpa lock/tulis/gateway."""
    tok = token.strip() if isinstance(token, str) else ""
    if not tok:
        return ""
    if not os.path.exists(WORK_SESSIONS_PATH):
        return ""
    try:
        with open(WORK_SESSIONS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return ""
    if (
        not isinstance(data, dict)
        or data.get("economy_version") != ECONOMY_VERSION
        or not isinstance(data.get("sessions"), dict)
    ):
        return ""
    meta = data["sessions"].get(tok)
    if not isinstance(meta, dict) or meta.get("role") != "worker":
        return ""
    deadline = session_deadline(meta)
    if deadline is None or datetime.now() >= deadline:
        return ""
    return _normalize_username(meta.get("bank_username", ""))


def get_worker_leaderboard_readonly(
    worker_username: str = "",
    *,
    metric: str = "xp",
    limit: int = 10,
) -> dict:
    """Baca papan peringkat prestasi pekerja 100% read-only tanpa lock, migrasi, atau penulisan file.

    Hanya membaca metrik prestasi non-finansial (xp, streak_days, total misi selesai).
    Tidak pernah membaca/mengembalikan saldo celeste_coin, total_reward_coin, nomor rekening,
    kartu debit, maupun identitas penuh pekerja lain.
    """
    raw_metric = metric.strip().lower() if isinstance(metric, str) else ""
    if raw_metric in LEADERBOARD_METRICS:
        active_metric = raw_metric
        metric_fallback = False
    else:
        active_metric = "xp"
        metric_fallback = True

    if type(limit) is not int or limit < 1:
        safe_limit = 10
    else:
        safe_limit = min(limit, MAX_LEADERBOARD_LIMIT)

    norm_self = _normalize_username(worker_username)

    def _empty_result(*, storage_error: bool = False, self_suspended: bool = False) -> dict:
        return {
            "metric": active_metric,
            "metric_fallback": metric_fallback,
            "limit": safe_limit,
            "entries": [],
            "total_ranked_workers": 0,
            "self_rank": None,
            "self_value": None,
            "self_rank_level": None,
            "self_rank_title": None,
            "gap_to_next_rank": None,
            "self_suspended": self_suspended,
            "storage_error": storage_error,
        }

    if not os.path.exists(WORK_PROFILES_PATH):
        return _empty_result()

    try:
        with open(WORK_PROFILES_PATH, "r", encoding="utf-8") as fh:
            store = json.load(fh)
    except (OSError, ValueError, TypeError):
        return _empty_result(storage_error=True)

    if not isinstance(store, dict) or not isinstance(store.get("profiles"), dict):
        return _empty_result(storage_error=True)

    self_suspended = False
    self_candidate = None
    candidates = []

    for raw_uname, prof in store["profiles"].items():
        uname = _normalize_username(raw_uname)
        if not uname or not isinstance(prof, dict):
            continue
        if bool(prof.get("suspended")) is True:
            if norm_self and uname == norm_self:
                self_suspended = True
            continue

        xp = _parse_nonneg_int_strict(prof.get("xp"))
        streak_days = _parse_nonneg_int_strict(prof.get("streak_days"))
        missions_total = (
            _parse_nonneg_int_strict(prof.get("quick_completed"))
            + _parse_nonneg_int_strict(prof.get("curate_completed"))
            + _parse_nonneg_int_strict(prof.get("quiz_completed"))
            + _parse_nonneg_int_strict(prof.get("batch_completed"))
        )
        if active_metric == "xp":
            value = xp
        elif active_metric == "streak":
            value = streak_days
        else:
            value = missions_total

        tie_hash = hashlib.sha256(f"ci-lb:{uname}".encode("utf-8")).hexdigest()
        sort_key = (value, xp, missions_total, streak_days, tie_hash)
        cand = (sort_key, uname, value, xp, streak_days, missions_total)
        candidates.append(cand)
        if norm_self and uname == norm_self:
            self_candidate = cand

    result = _empty_result(storage_error=False, self_suspended=self_suspended)
    result["total_ranked_workers"] = len(candidates)
    if not candidates:
        return result

    top_candidates = nlargest(safe_limit, candidates, key=lambda c: c[0])
    entries = []
    for idx, (_sk, uname, value, xp, streak_days, missions_total) in enumerate(top_candidates, start=1):
        is_self = bool(norm_self and uname == norm_self)
        masked = _mask_worker_label(uname)
        rank_info = compute_rank_info(xp)
        entries.append({
            "rank": idx,
            "label": "Anda" if is_self else masked,
            "masked_label": masked,
            "is_self": is_self,
            "value": value,
            "xp": xp,
            "rank_level": rank_info["level"],
            "rank_title": rank_info["title"],
            "streak_days": streak_days,
            "missions_total": missions_total,
        })
    result["entries"] = entries

    if self_candidate is not None and not self_suspended:
        self_key = self_candidate[0]
        self_value = self_candidate[2]
        self_xp = self_candidate[3]
        better_count = 0
        next_above = None
        for cand in candidates:
            if cand[0] > self_key:
                better_count += 1
                if next_above is None or cand[0] < next_above[0]:
                    next_above = cand
        self_rank = better_count + 1
        self_rank_info = compute_rank_info(self_xp)
        result["self_rank"] = self_rank
        result["self_value"] = self_value
        result["self_rank_level"] = self_rank_info["level"]
        result["self_rank_title"] = self_rank_info["title"]
        result["gap_to_next_rank"] = (
            0 if self_rank == 1 or next_above is None else max(0, next_above[2] - self_value)
        )

    return result
