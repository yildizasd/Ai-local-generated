"""
work_service.py: Backend mandiri Celeste Work Hub (/work/).

Catatan isolasi & keamanan:
- Hanya mengimpor config.DATA_FOLDER dan fungsi gateway_* publik dari bank_service.py.
- TIDAK pernah membaca/menulis bank_users.json atau bank_ledger.json secara langsung.
- TIDAK pernah menyimpan nomor kartu debit 16 digit atau CVV dalam bentuk apa pun
  (hanya token sesi acak WRKS-..., card_last4, dan card_fingerprint).
- Seluruh data kerja, karier, pengaturan ekonomi, dan admin tersimpan terpisah di DATA_FOLDER:
  - work_users.json      (akun Admin Work Hub, PBKDF2-SHA256 150.000 iterasi)
  - work_sessions.json   (sesi pekerja WRKS-... dan sesi admin WADM-...)
  - work_profiles.json   (profil karier, tiket, badge, statistik global & audit log)
  - work_settings.json   (tarif upah, XP, event multiplier, banner, kuota tiket, taruhan slot)
  - .work_browser_secret (secret persisten untuk gr.BrowserState /work/)
"""
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from bank_service import (
    WORK_JOBS,
    format_rupiah,
    gateway_check_card_binding,
    gateway_credit_work_reward,
    gateway_execute_slot_wager,
    gateway_verify_debit_card,
)
from config import DATA_FOLDER

# Path penyimpanan independen Celeste Work Hub
WORK_USERS_PATH = os.path.join(DATA_FOLDER, "work_users.json")
WORK_SESSIONS_PATH = os.path.join(DATA_FOLDER, "work_sessions.json")
WORK_PROFILES_PATH = os.path.join(DATA_FOLDER, "work_profiles.json")
WORK_SETTINGS_PATH = os.path.join(DATA_FOLDER, "work_settings.json")
WORK_SECRET_PATH = os.path.join(DATA_FOLDER, ".work_browser_secret")

_work_lock = threading.RLock()
_PBKDF2_ITERATIONS = 150_000  # harus sama persis dengan dev_vault.py
_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")

ALLOWED_SLOT_BETS = (2_000, 5_000, 10_000)
ALL_WORKERS_TARGET = "__ALL__"
MAX_BET_OPTIONS = 12
MAX_MULTI_PACKAGES = 8
DEFAULT_MULTI_PACKAGES: List[dict] = [
    {"id": "pkg_1", "count": 5, "price_rp": 9_000, "enabled": True},
    {"id": "pkg_2", "count": 10, "price_rp": 17_000, "enabled": True},
]
SLOT_SKINS = ("imperial_gold", "cyber_neon", "emerald_royale", "midnight_obsidian")
SLOT_REEL_STYLES = ("classic", "metallic_gold", "neon_glow")
SLOT_SPIN_SPEEDS = ("fast", "normal", "dramatic")
SLOT_PITY_TIERS = ("double", "straight", "jackpot")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

SLOT_RNG_PRESETS: Dict[str, dict] = {
    "fair": {
        "slot_rng_mode": "fair",
        "slot_prob_mega_pct": 0.1,
        "slot_prob_triple_pct": 0.9,
        "slot_prob_straight_pct": 1.6,
        "slot_prob_double_pct": 27.0,
    },
    "generous": {
        "slot_rng_mode": "custom",
        "slot_prob_mega_pct": 1.0,
        "slot_prob_triple_pct": 3.0,
        "slot_prob_straight_pct": 5.0,
        "slot_prob_double_pct": 36.0,
    },
    "balanced": {
        "slot_rng_mode": "custom",
        "slot_prob_mega_pct": 0.3,
        "slot_prob_triple_pct": 1.2,
        "slot_prob_straight_pct": 3.0,
        "slot_prob_double_pct": 31.0,
    },
    "strict": {
        "slot_rng_mode": "custom",
        "slot_prob_mega_pct": 0.1,
        "slot_prob_triple_pct": 0.5,
        "slot_prob_straight_pct": 1.2,
        "slot_prob_double_pct": 20.0,
    },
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
    (1, "Intern", 0, 1.00),
    (2, "Junior Creator", 150, 1.10),
    (3, "Creative Specialist", 400, 1.20),
    (4, "Senior Operator", 800, 1.35),
    (5, "Studio Lead", 1_400, 1.50),
    (6, "Imperia Director", 2_300, 1.75),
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

DEFAULT_WORK_SETTINGS: dict = {
    "event_multiplier": 1.0,
    "event_banner": "",
    "daily_free_tickets": 5,
    "max_stored_tickets": 30,
    "ticket_req_quick": False,
    "ticket_req_curate": False,
    "ticket_req_quiz": False,
    "ticket_req_batch": False,
    "slot_bet_enabled": True,
    "quick_job_rewards": {
        "review_prompt": 5_000,
        "kurasi_gambar": 8_000,
        "desain_mini": 15_000,
        "shift_malam": 25_000,
    },
    "curate_base_reward": 12_000,
    "curate_xp": 35,
    "quiz_base_reward": 10_000,
    "quiz_xp": 30,
    "batch_base_reward": 14_000,
    "batch_xp": 35,
    # Visual & Branding Dinamis
    "portal_title": "CELESTE WORK HUB",
    "portal_tagline": "Selesaikan tugas cepat, kurasi prompt AI, kuis kreatif, verifikasi kode batch, & putar Slot Mini — upah langsung masuk ke Celeste Bank.",
    "slot_title": "CELESTE MINI SLOT • 3-REEL ANGKA ACAK",
    "slot_button_text": "PUTAR SLOT SEKARANG",
    "slot_skin": "imperial_gold",
    "slot_custom_accent": "",
    "slot_reel_style": "classic",
    "slot_spin_speed": "normal",
    "slot_confetti_enabled": True,
    "slot_near_miss_enabled": True,
    "slot_sound_default": True,
    # Logika, Payout, Probabilitas & Proteksi Slot Mini
    "slot_maintenance": False,
    "slot_maintenance_msg": "Mesin Slot Mini sedang dalam pemeliharaan sementara oleh Admin Work Hub.",
    "slot_bet_options": [2_000, 5_000, 10_000],
    "slot_ticket_mega_rp": 50_000,
    "slot_ticket_triple_rp": 25_000,
    "slot_ticket_straight_rp": 10_000,
    "slot_ticket_double_rp": 8_000,
    "slot_ticket_base_min_rp": 2_000,
    "slot_ticket_base_step_rp": 200,
    "slot_bet_mega_mult": 15.0,
    "slot_bet_triple_mult": 8.0,
    "slot_bet_straight_mult": 3.0,
    "slot_bet_double_mult": 2.0,
    "slot_rng_mode": "fair",
    "slot_prob_mega_pct": 0.1,
    "slot_prob_triple_pct": 0.9,
    "slot_prob_straight_pct": 1.6,
    "slot_prob_double_pct": 27.0,
    "slot_cooldown_seconds": 0,
    "slot_daily_spin_limit": 0,
    "slot_pity_threshold": 0,
    "slot_pity_min_tier": "double",
    # Paket Multi-Spin Dinamis (auto-sync dengan legacy slot_multi_1_* / slot_multi_2_*)
    "slot_multi_packages": copy.deepcopy(DEFAULT_MULTI_PACKAGES),
    "slot_multi_1_enabled": True,
    "slot_multi_1_count": 5,
    "slot_multi_1_price_rp": 9_000,
    "slot_multi_2_enabled": True,
    "slot_multi_2_count": 10,
    "slot_multi_2_price_rp": 17_000,
}

# ═══════════════════════════════════════════════════════════════
# BANK SOAL KURASI PROMPT AI (12 SKENARIO)
# ═══════════════════════════════════════════════════════════════

CURATE_SCENARIOS: List[dict] = [
    {
        "id": "cur_01",
        "title": "Potret Kafe Hujan Sinematik",
        "brief": "Klien meminta foto potret wanita muda di kafe minimalis saat hujan malam dengan cahaya lampu hangat dan kedalaman bidang lembut.",
        "best": "candid portrait of a young woman inside a minimalist cafe at night, rain droplets on window glass, warm amber pendant light, shallow depth of field, 85mm lens, natural skin texture, photorealistic",
        "flawed": [
            "woman cafe rain night, extremely blurry, overexposed white flash, low quality, cropped head, watermark, messy background, cartoon",
            "desert cowboy riding horse under bright noon sun, wide aerial shot, flat lighting, text overlay banner",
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
    return (username or "").strip().lower()


def _write_json_atomic(path: str, payload: dict) -> None:
    os.makedirs(DATA_FOLDER, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def _read_json_safe(path: str, default: dict) -> dict:
    if not os.path.exists(path):
        return copy.deepcopy(default)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else copy.deepcopy(default)
    except Exception:
        return copy.deepcopy(default)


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


def _round_rp_100(amount: float) -> int:
    return max(100, int(round(float(amount) / 100.0)) * 100)


def get_work_browser_state_secret() -> str:
    """Ambil/buat secret persisten independen untuk gr.BrowserState portal /work."""
    with _work_lock:
        os.makedirs(DATA_FOLDER, exist_ok=True)
        if os.path.exists(WORK_SECRET_PATH):
            try:
                with open(WORK_SECRET_PATH, "r", encoding="utf-8") as f:
                    secret = f.read().strip()
                if len(secret) >= 32:
                    return secret
            except Exception:
                pass
        secret = secrets.token_urlsafe(32)
        tmp_path = WORK_SECRET_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(secret)
        os.replace(tmp_path, WORK_SECRET_PATH)
        return secret


def compute_rank_info(xp: int) -> dict:
    cur_xp = max(0, int(xp))
    current = CAREER_RANKS[0]
    next_rank = None
    for idx, tier in enumerate(CAREER_RANKS):
        if cur_xp >= tier[2]:
            current = tier
            next_rank = CAREER_RANKS[idx + 1] if idx + 1 < len(CAREER_RANKS) else None
    lvl, title, min_xp, mult = current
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
        "multiplier": float(mult),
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
    data = _read_json_safe(WORK_USERS_PATH, {"version": 1, "users": {}})
    if not isinstance(data.get("users"), dict):
        data["users"] = {}
    return data


def _save_users_unlocked(data: dict) -> None:
    _write_json_atomic(WORK_USERS_PATH, data)


def _load_sessions_unlocked() -> dict:
    data = _read_json_safe(WORK_SESSIONS_PATH, {"sessions": {}})
    if not isinstance(data.get("sessions"), dict):
        data["sessions"] = {}
    return data


def _save_sessions_unlocked(data: dict) -> None:
    _write_json_atomic(WORK_SESSIONS_PATH, data)


def _sanitize_settings(raw: Optional[dict]) -> dict:
    src = raw if isinstance(raw, dict) else {}
    def _clamp_float(val, lo, hi, default):
        try:
            v = float(val)
        except (TypeError, ValueError):
            v = float(default)
        return round(max(lo, min(hi, v)), 2)

    def _clamp_int(val, lo, hi, default):
        try:
            v = int(float(val))
        except (TypeError, ValueError):
            v = int(default)
        return max(lo, min(hi, v))

    raw_q = src.get("quick_job_rewards") if isinstance(src.get("quick_job_rewards"), dict) else {}
    default_q = DEFAULT_WORK_SETTINGS["quick_job_rewards"]
    clean_q = {
        jid: _clamp_int(raw_q.get(jid, default_q[jid]), 100, 1_000_000, default_q[jid])
        for jid in default_q
    }
    daily_t = _clamp_int(src.get("daily_free_tickets", 5), 0, 50, 5)
    max_t = _clamp_int(src.get("max_stored_tickets", 30), max(5, daily_t), 200, 30)

    def _clean_text(val, max_len: int, default: str) -> str:
        s = str(val if val is not None else default).strip()[:max_len]
        return s if s else default

    skin = str(src.get("slot_skin", "imperial_gold") or "imperial_gold").strip().lower()
    if skin not in SLOT_SKINS:
        skin = "imperial_gold"

    raw_accent = str(src.get("slot_custom_accent", "") or "").strip()
    accent = raw_accent.lower() if _HEX_COLOR_RE.match(raw_accent) else ""

    reel_style = str(src.get("slot_reel_style", "classic") or "classic").strip().lower()
    if reel_style not in SLOT_REEL_STYLES:
        reel_style = "classic"

    spin_speed = str(src.get("slot_spin_speed", "normal") or "normal").strip().lower()
    if spin_speed not in SLOT_SPIN_SPEEDS:
        spin_speed = "normal"

    raw_bets = src.get("slot_bet_options")
    parsed_bets: List[int] = []
    if isinstance(raw_bets, (list, tuple)):
        for item in raw_bets:
            val = _clamp_int(item, 100, 10_000_000, -1)
            if val >= 100 and val not in parsed_bets:
                parsed_bets.append(val)
    if not parsed_bets:
        parsed_bets = [2_000, 5_000, 10_000]
    parsed_bets = sorted(parsed_bets)[:MAX_BET_OPTIONS]

    raw_pkgs = src.get("slot_multi_packages")
    parsed_pkgs: List[dict] = []
    if isinstance(raw_pkgs, list):
        seen_ids = set()
        for idx, item in enumerate(raw_pkgs[:MAX_MULTI_PACKAGES], start=1):
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or f"pkg_{idx}").strip()[:24]
            if not pid or pid in seen_ids:
                pid = f"pkg_{idx}_{secrets.token_hex(2)}"
            seen_ids.add(pid)
            parsed_pkgs.append({
                "id": pid,
                "count": _clamp_int(item.get("count", 5), 2, 100, 5),
                "price_rp": _clamp_int(item.get("price_rp", 9_000), 200, 10_000_000, 9_000),
                "enabled": bool(item.get("enabled", True)),
            })
    elif any(k in src for k in ("slot_multi_1_enabled", "slot_multi_1_count", "slot_multi_1_price_rp", "slot_multi_2_enabled", "slot_multi_2_count", "slot_multi_2_price_rp")):
        parsed_pkgs = [
            {
                "id": "pkg_1",
                "count": _clamp_int(src.get("slot_multi_1_count", 5), 2, 100, 5),
                "price_rp": _clamp_int(src.get("slot_multi_1_price_rp", 9_000), 200, 10_000_000, 9_000),
                "enabled": bool(src.get("slot_multi_1_enabled", True)),
            },
            {
                "id": "pkg_2",
                "count": _clamp_int(src.get("slot_multi_2_count", 10), 2, 100, 10),
                "price_rp": _clamp_int(src.get("slot_multi_2_price_rp", 17_000), 200, 10_000_000, 17_000),
                "enabled": bool(src.get("slot_multi_2_enabled", True)),
            },
        ]
    else:
        parsed_pkgs = copy.deepcopy(DEFAULT_MULTI_PACKAGES)

    p1 = parsed_pkgs[0] if len(parsed_pkgs) >= 1 else {"enabled": False, "count": 5, "price_rp": 9_000}
    p2 = parsed_pkgs[1] if len(parsed_pkgs) >= 2 else {"enabled": False, "count": 10, "price_rp": 17_000}

    rng_mode = str(src.get("slot_rng_mode", "fair") or "fair").strip().lower()
    if rng_mode not in ("fair", "custom"):
        rng_mode = "fair"

    p_mega = _clamp_float(src.get("slot_prob_mega_pct", 0.1), 0.0, 50.0, 0.1)
    p_triple = _clamp_float(src.get("slot_prob_triple_pct", 0.9), 0.0, 50.0, 0.9)
    p_straight = _clamp_float(src.get("slot_prob_straight_pct", 1.6), 0.0, 50.0, 1.6)
    p_double = _clamp_float(src.get("slot_prob_double_pct", 27.0), 0.0, 90.0, 27.0)

    # Pastikan total probabilitas tidak pernah melebihi 100%
    rem = 100.0
    p_mega = min(p_mega, rem)
    rem = round(rem - p_mega, 4)
    p_triple = min(p_triple, rem)
    rem = round(rem - p_triple, 4)
    p_straight = min(p_straight, rem)
    rem = round(rem - p_straight, 4)
    p_double = min(p_double, rem)

    pity_raw = _clamp_int(src.get("slot_pity_threshold", 0), 0, 30, 0)
    pity_th = 0 if pity_raw == 0 else max(2, pity_raw)
    pity_tier = str(src.get("slot_pity_min_tier", "double") or "double").strip().lower()
    if pity_tier not in SLOT_PITY_TIERS:
        pity_tier = "double"

    return {
        "event_multiplier": _clamp_float(src.get("event_multiplier", 1.0), 0.5, 5.0, 1.0),
        "event_banner": str(src.get("event_banner", "") or "").strip()[:160],
        "daily_free_tickets": daily_t,
        "max_stored_tickets": max_t,
        "ticket_req_quick": bool(src.get("ticket_req_quick", False)),
        "ticket_req_curate": bool(src.get("ticket_req_curate", False)),
        "ticket_req_quiz": bool(src.get("ticket_req_quiz", False)),
        "ticket_req_batch": bool(src.get("ticket_req_batch", False)),
        "slot_bet_enabled": bool(src.get("slot_bet_enabled", True)),
        "quick_job_rewards": clean_q,
        "curate_base_reward": _clamp_int(src.get("curate_base_reward", 12_000), 100, 1_000_000, 12_000),
        "curate_xp": _clamp_int(src.get("curate_xp", 35), 0, 500, 35),
        "quiz_base_reward": _clamp_int(src.get("quiz_base_reward", 10_000), 100, 1_000_000, 10_000),
        "quiz_xp": _clamp_int(src.get("quiz_xp", 30), 0, 500, 30),
        "batch_base_reward": _clamp_int(src.get("batch_base_reward", 14_000), 100, 1_000_000, 14_000),
        "batch_xp": _clamp_int(src.get("batch_xp", 35), 0, 500, 35),
        # Visual & Branding Dinamis
        "portal_title": _clean_text(src.get("portal_title"), 48, DEFAULT_WORK_SETTINGS["portal_title"]),
        "portal_tagline": _clean_text(src.get("portal_tagline"), 180, DEFAULT_WORK_SETTINGS["portal_tagline"]),
        "slot_title": _clean_text(src.get("slot_title"), 64, DEFAULT_WORK_SETTINGS["slot_title"]),
        "slot_button_text": _clean_text(src.get("slot_button_text"), 36, DEFAULT_WORK_SETTINGS["slot_button_text"]),
        "slot_skin": skin,
        "slot_custom_accent": accent,
        "slot_reel_style": reel_style,
        "slot_spin_speed": spin_speed,
        "slot_confetti_enabled": bool(src.get("slot_confetti_enabled", True)),
        "slot_near_miss_enabled": bool(src.get("slot_near_miss_enabled", True)),
        "slot_sound_default": bool(src.get("slot_sound_default", True)),
        # Logika, Payout, Probabilitas & Proteksi Slot Mini
        "slot_maintenance": bool(src.get("slot_maintenance", False)),
        "slot_maintenance_msg": _clean_text(src.get("slot_maintenance_msg"), 160, DEFAULT_WORK_SETTINGS["slot_maintenance_msg"]),
        "slot_bet_options": parsed_bets,
        "slot_ticket_mega_rp": _clamp_int(src.get("slot_ticket_mega_rp", 50_000), 0, 5_000_000, 50_000),
        "slot_ticket_triple_rp": _clamp_int(src.get("slot_ticket_triple_rp", 25_000), 0, 5_000_000, 25_000),
        "slot_ticket_straight_rp": _clamp_int(src.get("slot_ticket_straight_rp", 10_000), 0, 5_000_000, 10_000),
        "slot_ticket_double_rp": _clamp_int(src.get("slot_ticket_double_rp", 8_000), 0, 5_000_000, 8_000),
        "slot_ticket_base_min_rp": _clamp_int(src.get("slot_ticket_base_min_rp", 2_000), 0, 5_000_000, 2_000),
        "slot_ticket_base_step_rp": _clamp_int(src.get("slot_ticket_base_step_rp", 200), 0, 50_000, 200),
        "slot_bet_mega_mult": _clamp_float(src.get("slot_bet_mega_mult", 15.0), 0.0, 200.0, 15.0),
        "slot_bet_triple_mult": _clamp_float(src.get("slot_bet_triple_mult", 8.0), 0.0, 200.0, 8.0),
        "slot_bet_straight_mult": _clamp_float(src.get("slot_bet_straight_mult", 3.0), 0.0, 200.0, 3.0),
        "slot_bet_double_mult": _clamp_float(src.get("slot_bet_double_mult", 2.0), 0.0, 200.0, 2.0),
        "slot_rng_mode": rng_mode,
        "slot_prob_mega_pct": round(p_mega, 2),
        "slot_prob_triple_pct": round(p_triple, 2),
        "slot_prob_straight_pct": round(p_straight, 2),
        "slot_prob_double_pct": round(p_double, 2),
        "slot_cooldown_seconds": _clamp_int(src.get("slot_cooldown_seconds", 0), 0, 60, 0),
        "slot_daily_spin_limit": _clamp_int(src.get("slot_daily_spin_limit", 0), 0, 1_000, 0),
        "slot_pity_threshold": pity_th,
        "slot_pity_min_tier": pity_tier,
        # Paket Multi-Spin Dinamis (plus field legacy ter-sinkron)
        "slot_multi_packages": parsed_pkgs,
        "slot_multi_1_enabled": bool(p1["enabled"]),
        "slot_multi_1_count": int(p1["count"]),
        "slot_multi_1_price_rp": int(p1["price_rp"]),
        "slot_multi_2_enabled": bool(p2["enabled"]),
        "slot_multi_2_count": int(p2["count"]),
        "slot_multi_2_price_rp": int(p2["price_rp"]),
    }


def compute_slot_rtp_stats(settings: Optional[dict] = None) -> dict:
    """Hitung metrik probabilitas, Estimasi RTP%, House Edge%, & nilai ekspektasi tiket."""
    s = _sanitize_settings(settings) if settings is not None else get_work_settings()
    if s["slot_rng_mode"] == "fair":
        p_mega, p_triple, p_straight, p_double = 0.001, 0.009, 0.016, 0.270
    else:
        p_mega = float(s["slot_prob_mega_pct"]) / 100.0
        p_triple = float(s["slot_prob_triple_pct"]) / 100.0
        p_straight = float(s["slot_prob_straight_pct"]) / 100.0
        p_double = float(s["slot_prob_double_pct"]) / 100.0
    p_other = max(0.0, 1.0 - (p_mega + p_triple + p_straight + p_double))

    bet_rtp_pct = round(
        (
            p_mega * float(s["slot_bet_mega_mult"])
            + p_triple * float(s["slot_bet_triple_mult"])
            + p_straight * float(s["slot_bet_straight_mult"])
            + p_double * float(s["slot_bet_double_mult"])
        )
        * 100.0,
        2,
    )
    house_edge_pct = round(100.0 - bet_rtp_pct, 2)
    avg_base_ticket = max(
        int(s["slot_ticket_base_min_rp"]),
        int(round(13.5 * int(s["slot_ticket_base_step_rp"]))),
    )
    ticket_ev_rp = int(
        round(
            p_mega * int(s["slot_ticket_mega_rp"])
            + p_triple * int(s["slot_ticket_triple_rp"])
            + p_straight * int(s["slot_ticket_straight_rp"])
            + p_double * int(s["slot_ticket_double_rp"])
            + p_other * avg_base_ticket
        )
    )
    return {
        "rng_mode": s["slot_rng_mode"],
        "p_mega_pct": round(p_mega * 100.0, 2),
        "p_triple_pct": round(p_triple * 100.0, 2),
        "p_straight_pct": round(p_straight * 100.0, 2),
        "p_double_pct": round(p_double * 100.0, 2),
        "miss_rate_pct": round(p_other * 100.0, 2),
        "win_rate_pct": round((p_mega + p_triple + p_straight + p_double) * 100.0, 2),
        "bet_rtp_pct": bet_rtp_pct,
        "house_edge_pct": house_edge_pct,
        "ticket_ev_rp": ticket_ev_rp,
    }


def _load_settings_unlocked() -> dict:
    if not os.path.exists(WORK_SETTINGS_PATH):
        clean = copy.deepcopy(DEFAULT_WORK_SETTINGS)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)
        return clean
    return _sanitize_settings(_read_json_safe(WORK_SETTINGS_PATH, DEFAULT_WORK_SETTINGS))


def _default_stats() -> dict:
    return {
        "total_paid_rp": 0,
        "total_quick_paid_rp": 0,
        "total_mission_paid_rp": 0,
        "total_slot_bet_rp": 0,
        "total_slot_payout_rp": 0,
        "total_slot_spins": 0,
        "total_slot_jackpots": 0,
    }


def _load_profiles_unlocked() -> dict:
    data = _read_json_safe(
        WORK_PROFILES_PATH,
        {"version": 1, "profiles": {}, "stats": _default_stats(), "audit_log": []},
    )
    if not isinstance(data.get("profiles"), dict):
        data["profiles"] = {}
    if not isinstance(data.get("stats"), dict):
        data["stats"] = _default_stats()
    else:
        for k, v in _default_stats().items():
            data["stats"].setdefault(k, v)
    if not isinstance(data.get("audit_log"), list):
        data["audit_log"] = []
    return data


def _save_profiles_unlocked(data: dict) -> None:
    _write_json_atomic(WORK_PROFILES_PATH, data)


def _new_profile(bank_username: str, account_number: str = "", holder_name: str = "", daily_tickets: int = 5) -> dict:
    today = date.today().isoformat()
    return {
        "bank_username": bank_username,
        "account_number": account_number,
        "holder_name": holder_name or bank_username.upper(),
        "xp": 0,
        "streak_days": 0,
        "last_work_date": "",
        "free_tickets": int(daily_tickets),
        "last_ticket_refill": today,
        "total_earned_rp": 0,
        "earned_today_rp": 0,
        "earned_today_date": today,
        "quick_completed": 0,
        "curate_completed": 0,
        "quiz_completed": 0,
        "batch_completed": 0,
        "slot_spins": 0,
        "slot_jackpots": 0,
        "slot_bet_total_rp": 0,
        "slot_payout_total_rp": 0,
        "slot_spins_today": 0,
        "slot_spins_date": today,
        "last_slot_spin_ts": 0.0,
        "bet_miss_streak": 0,
        "badges": [],
        "suspended": False,
        "suspend_reason": "",
        "recent_activity": [],
        "active_challenges": {},
        "last_seen": datetime.now().isoformat(timespec="seconds"),
    }


def _ensure_profile_unlocked(
    store: dict,
    settings: dict,
    bank_username: str,
    account_number: str = "",
    holder_name: str = "",
) -> Tuple[dict, bool]:
    uname = _normalize_username(bank_username)
    changed = False
    prof = store["profiles"].get(uname)
    if not isinstance(prof, dict):
        prof = _new_profile(uname, account_number, holder_name, settings["daily_free_tickets"])
        store["profiles"][uname] = prof
        changed = True
    else:
        if account_number and prof.get("account_number") != account_number:
            prof["account_number"] = account_number
            changed = True
        if holder_name and prof.get("holder_name") != holder_name:
            prof["holder_name"] = holder_name
            changed = True

    today = date.today().isoformat()
    if prof.get("last_ticket_refill") != today:
        target = min(int(settings["max_stored_tickets"]), int(settings["daily_free_tickets"]))
        if int(prof.get("free_tickets", 0)) < target:
            prof["free_tickets"] = target
        prof["last_ticket_refill"] = today
        changed = True

    if prof.get("earned_today_date") != today:
        prof["earned_today_rp"] = 0
        prof["earned_today_date"] = today
        changed = True

    if prof.get("slot_spins_date") != today:
        prof["slot_spins_today"] = 0
        prof["slot_spins_date"] = today
        changed = True
    if "last_slot_spin_ts" not in prof:
        prof["last_slot_spin_ts"] = 0.0
        changed = True
    if "bet_miss_streak" not in prof:
        prof["bet_miss_streak"] = 0
        changed = True

    if not isinstance(prof.get("active_challenges"), dict):
        prof["active_challenges"] = {}
        changed = True
    if not isinstance(prof.get("recent_activity"), list):
        prof["recent_activity"] = []
        changed = True
    if not isinstance(prof.get("badges"), list):
        prof["badges"] = []
        changed = True

    return prof, changed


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
    store: dict,
    prof: dict,
    category: str,
    title: str,
    net_rp: int,
    xp_gained: int,
    ticket_delta: int = 0,
) -> None:
    now_iso = datetime.now().isoformat(timespec="seconds")
    entry = {
        "time": now_iso,
        "category": category,
        "title": title,
        "net_rp": int(net_rp),
        "xp": int(xp_gained),
        "ticket_delta": int(ticket_delta),
    }
    prof["recent_activity"].insert(0, entry)
    prof["recent_activity"] = prof["recent_activity"][:MAX_RECENT_ACTIVITY]
    prof["last_seen"] = now_iso

    audit_entry = {**entry, "worker": prof["bank_username"]}
    store["audit_log"].insert(0, audit_entry)
    store["audit_log"] = store["audit_log"][:MAX_AUDIT_LOG]


# ═══════════════════════════════════════════════════════════════
# GENERATOR TANTANGAN (KURASI, KUIS, KODE BATCH)
# ═══════════════════════════════════════════════════════════════

def _build_curate_challenge(exclude_id: str = "") -> dict:
    pool = [c for c in CURATE_SCENARIOS if c["id"] != exclude_id] or CURATE_SCENARIOS
    scenario = pool[secrets.randbelow(len(pool))]
    items = [
        {"text": scenario["best"], "is_best": True},
        {"text": scenario["flawed"][0], "is_best": False},
        {"text": scenario["flawed"][1], "is_best": False},
    ]
    # Fisher-Yates shuffle dengan secrets
    for i in range(len(items) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        items[i], items[j] = items[j], items[i]
    labels = ["A", "B", "C"]
    options = [{"label": labels[i], "text": items[i]["text"]} for i in range(3)]
    correct_label = next(labels[i] for i in range(3) if items[i]["is_best"])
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
        "code": code,
        "model": model,
        "frames": frames,
        "node_id": node_id,
    }


def _ensure_challenges_unlocked(prof: dict) -> bool:
    changed = False
    ac = prof.setdefault("active_challenges", {})
    if not isinstance(ac.get("curate"), dict) or not ac["curate"].get("options"):
        ac["curate"] = _build_curate_challenge()
        changed = True
    if not isinstance(ac.get("quiz"), dict) or not ac["quiz"].get("options"):
        ac["quiz"] = _build_quiz_challenge()
        changed = True
    if not isinstance(ac.get("batch"), dict) or not ac["batch"].get("code"):
        ac["batch"] = _build_batch_challenge()
        changed = True
    return changed


# ═══════════════════════════════════════════════════════════════
# AUTENTIKASI ADMIN WORK & PEKERJA (KARTU DEBIT)
# ═══════════════════════════════════════════════════════════════

def has_work_admin() -> bool:
    with _work_lock:
        data = _load_users_unlocked()
        return any(
            isinstance(u, dict) and u.get("role") == "work_admin"
            for u in data["users"].values()
        )


def setup_first_work_admin(
    username: str,
    password: str,
    confirm_password: str,
    display_name: str = "",
) -> Tuple[bool, str, Optional[str]]:
    uname = _normalize_username(username)
    if not _USERNAME_RE.match(uname):
        return False, "Username Admin Work harus 3–32 karakter (huruf kecil, angka, '_', '.', '-').", None
    if not password or len(password) < 6:
        return False, "Password minimal 6 karakter.", None
    if password != confirm_password:
        return False, "Konfirmasi password tidak cocok.", None

    with _work_lock:
        users_data = _load_users_unlocked()
        if any(isinstance(u, dict) and u.get("role") == "work_admin" for u in users_data["users"].values()):
            return False, "Akun Admin Work Hub sudah dibuat sebelumnya. Silakan masuk melalui form Login.", None
        if uname in users_data["users"]:
            return False, "Username tersebut sudah terdaftar.", None

        salt_hex, hash_hex = _hash_secret(password)
        users_data["users"][uname] = {
            "username": uname,
            "display_name": (display_name or "").strip()[:40] or "Admin Work Hub",
            "role": "work_admin",
            "password_salt": salt_hex,
            "password_hash": hash_hex,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        _save_users_unlocked(users_data)

        sessions_data = _load_sessions_unlocked()
        token = f"WADM-{secrets.token_urlsafe(24)}"
        now_iso = datetime.now().isoformat(timespec="seconds")
        sessions_data["sessions"][token] = {
            "role": "work_admin",
            "username": uname,
            "created_at": now_iso,
            "last_seen": now_iso,
        }
        _save_sessions_unlocked(sessions_data)

    _sync_to_dev_vault(uname, password)
    return True, f"Akun Admin Work Hub `{uname}` berhasil dibuat!", token


def login_work_admin(username: str, password: str) -> Tuple[bool, str, Optional[str]]:
    uname = _normalize_username(username)
    if not uname or not password:
        return False, "Masukkan username dan password Admin Work Hub.", None

    with _work_lock:
        users_data = _load_users_unlocked()
        rec = users_data["users"].get(uname)
        if not isinstance(rec, dict) or rec.get("role") != "work_admin":
            return False, "Username atau password Admin Work Hub salah.", None
        if not _verify_secret(password, rec.get("password_salt", ""), rec.get("password_hash", "")):
            return False, "Username atau password Admin Work Hub salah.", None

        sessions_data = _load_sessions_unlocked()
        token = f"WADM-{secrets.token_urlsafe(24)}"
        now_iso = datetime.now().isoformat(timespec="seconds")
        sessions_data["sessions"][token] = {
            "role": "work_admin",
            "username": uname,
            "created_at": now_iso,
            "last_seen": now_iso,
        }
        _save_sessions_unlocked(sessions_data)

    _sync_to_dev_vault(uname, password)
    return True, f"Selamat datang kembali, **{rec.get('display_name') or uname}**.", token


def login_worker_with_card(
    card_number: str,
    expiry: str,
    cvv: str,
) -> Tuple[bool, str, Optional[str]]:
    ok, msg, card_info = gateway_verify_debit_card(card_number, expiry, cvv)
    if not ok or not card_info:
        return False, msg, None

    bank_uname = card_info["bank_username"]
    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(
            store,
            settings,
            bank_uname,
            account_number=card_info["account_number"],
            holder_name=card_info["holder_name"],
        )
        if prof.get("suspended"):
            reason = prof.get("suspend_reason") or "Penangguhan oleh Admin Work Hub."
            return False, f"Akses Work Hub ditangguhkan: {reason}", None

        _ensure_challenges_unlocked(prof)
        prof["last_seen"] = datetime.now().isoformat(timespec="seconds")
        _save_profiles_unlocked(store)

        sessions_data = _load_sessions_unlocked()
        token = f"WRKS-{secrets.token_urlsafe(24)}"
        now_iso = datetime.now().isoformat(timespec="seconds")
        sessions_data["sessions"][token] = {
            "role": "worker",
            "bank_username": bank_uname,
            "account_number": card_info["account_number"],
            "card_last4": card_info["card_last4"],
            "card_fingerprint": card_info["card_fingerprint"],
            "created_at": now_iso,
            "last_seen": now_iso,
        }
        _save_sessions_unlocked(sessions_data)

    return True, "Kartu debit terverifikasi! Selamat bekerja.", token


def resolve_work_session(token: Optional[str]) -> Tuple[Optional[str], Optional[dict], str]:
    tok = (token or "").strip()
    if not tok:
        return None, None, ""

    with _work_lock:
        sessions_data = _load_sessions_unlocked()
        meta = sessions_data["sessions"].get(tok)
        if not isinstance(meta, dict):
            return None, None, ""

        role = str(meta.get("role", ""))
        if role == "work_admin":
            uname = _normalize_username(meta.get("username", ""))
            users_data = _load_users_unlocked()
            rec = users_data["users"].get(uname)
            if not isinstance(rec, dict) or rec.get("role") != "work_admin":
                sessions_data["sessions"].pop(tok, None)
                _save_sessions_unlocked(sessions_data)
                return None, None, "Sesi Admin Work Hub tidak lagi valid."
            meta["last_seen"] = datetime.now().isoformat(timespec="seconds")
            _save_sessions_unlocked(sessions_data)
            return "work_admin", {
                "username": uname,
                "display_name": rec.get("display_name") or uname,
                "role": "work_admin",
            }, ""

        if role == "worker":
            bank_uname = _normalize_username(meta.get("bank_username", ""))
            card_fp = str(meta.get("card_fingerprint", ""))
            ok, err, bank_info = gateway_check_card_binding(bank_uname, card_fp)
            if not ok or not bank_info:
                sessions_data["sessions"].pop(tok, None)
                _save_sessions_unlocked(sessions_data)
                return None, None, err or "Sesi kartu telah berakhir."

            store = _load_profiles_unlocked()
            prof = store["profiles"].get(bank_uname)
            if isinstance(prof, dict) and prof.get("suspended"):
                sessions_data["sessions"].pop(tok, None)
                _save_sessions_unlocked(sessions_data)
                reason = prof.get("suspend_reason") or "Penangguhan oleh Admin Work Hub."
                return None, None, f"Akses Work Hub ditangguhkan: {reason}"

            meta["last_seen"] = datetime.now().isoformat(timespec="seconds")
            _save_sessions_unlocked(sessions_data)
            return "worker", bank_info, ""

        sessions_data["sessions"].pop(tok, None)
        _save_sessions_unlocked(sessions_data)
        return None, None, ""


def logout_work_session(token: Optional[str]) -> None:
    tok = (token or "").strip()
    if not tok:
        return
    with _work_lock:
        sessions_data = _load_sessions_unlocked()
        if tok in sessions_data["sessions"]:
            sessions_data["sessions"].pop(tok, None)
            _save_sessions_unlocked(sessions_data)


def _require_worker(token: Optional[str]) -> Tuple[bool, str, Optional[dict]]:
    role, ctx, err = resolve_work_session(token)
    if role != "worker" or not ctx:
        return False, err or "Sesi pekerja tidak valid. Silakan verifikasi kartu debit Anda.", None
    return True, "", ctx


def _require_admin(token: Optional[str]) -> Tuple[bool, str, Optional[dict]]:
    role, ctx, err = resolve_work_session(token)
    if role != "work_admin" or not ctx:
        return False, err or "Akses khusus Admin Work Hub.", None
    return True, "", ctx


# ═══════════════════════════════════════════════════════════════
# PENGATURAN EKONOMI & PANEL ADMIN WORK HUB
# ═══════════════════════════════════════════════════════════════

def get_work_settings() -> dict:
    with _work_lock:
        return copy.deepcopy(_load_settings_unlocked())


def update_work_settings(admin_token: str, settings_patch: dict) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, get_work_settings()

    with _work_lock:
        current = _load_settings_unlocked()
        merged = copy.deepcopy(current)
        if isinstance(settings_patch, dict):
            for k in DEFAULT_WORK_SETTINGS:
                if k == "quick_job_rewards":
                    continue
                if k in settings_patch:
                    merged[k] = settings_patch[k]
            # Sinkronkan patch legacy slot_multi_1_* / slot_multi_2_* ke slot_multi_packages bila perlu
            legacy_keys = (
                "slot_multi_1_enabled", "slot_multi_1_count", "slot_multi_1_price_rp",
                "slot_multi_2_enabled", "slot_multi_2_count", "slot_multi_2_price_rp",
            )
            if "slot_multi_packages" not in settings_patch and any(k in settings_patch for k in legacy_keys):
                pkgs = list(copy.deepcopy(merged.get("slot_multi_packages") or DEFAULT_MULTI_PACKAGES))
                while len(pkgs) < 2:
                    idx = len(pkgs) + 1
                    pkgs.append({"id": f"pkg_{idx}", "count": 5 if idx == 1 else 10, "price_rp": 9_000 if idx == 1 else 17_000, "enabled": True})
                for idx in (1, 2):
                    if f"slot_multi_{idx}_enabled" in settings_patch:
                        pkgs[idx - 1]["enabled"] = bool(settings_patch[f"slot_multi_{idx}_enabled"])
                    if f"slot_multi_{idx}_count" in settings_patch:
                        pkgs[idx - 1]["count"] = settings_patch[f"slot_multi_{idx}_count"]
                    if f"slot_multi_{idx}_price_rp" in settings_patch:
                        pkgs[idx - 1]["price_rp"] = settings_patch[f"slot_multi_{idx}_price_rp"]
                merged["slot_multi_packages"] = pkgs
            if isinstance(settings_patch.get("quick_job_rewards"), dict):
                q_map = dict(merged.get("quick_job_rewards", {}))
                for jid, val in settings_patch["quick_job_rewards"].items():
                    if jid in DEFAULT_WORK_SETTINGS["quick_job_rewards"]:
                        q_map[jid] = val
                merged["quick_job_rewards"] = q_map
        clean = _sanitize_settings(merged)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)

    return True, "Pengaturan Work Hub berhasil disimpan.", clean


def admin_add_bet_option(admin_token: str, amount_rp) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, get_work_settings()
    try:
        val = int(float(amount_rp))
    except (TypeError, ValueError):
        return False, "Masukkan nominal angka bulat yang valid.", get_work_settings()
    if val < 100 or val > 10_000_000:
        return False, "Nominal taruhan harus antara Rp 100 s/d Rp 10.000.000.", get_work_settings()

    with _work_lock:
        current = _load_settings_unlocked()
        opts = list(current.get("slot_bet_options", []))
        if val in opts:
            return False, f"Nominal **{format_rupiah(val)}** sudah ada dalam daftar.", current
        if len(opts) >= MAX_BET_OPTIONS:
            return False, f"Maksimal {MAX_BET_OPTIONS} pilihan nominal taruhan.", current
        opts.append(val)
        current["slot_bet_options"] = sorted(opts)
        clean = _sanitize_settings(current)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)
    return True, f"Nominal **{format_rupiah(val)}** berhasil ditambahkan!", clean


def admin_remove_bet_option(admin_token: str, amount_rp) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, get_work_settings()
    try:
        val = int(float(amount_rp))
    except (TypeError, ValueError):
        return False, "Pilih nominal yang ingin dihapus terlebih dahulu.", get_work_settings()

    with _work_lock:
        current = _load_settings_unlocked()
        opts = list(current.get("slot_bet_options", []))
        if val not in opts:
            return False, f"Nominal **{format_rupiah(val)}** tidak ditemukan.", current
        if len(opts) <= 1:
            return False, "Minimal harus tersisa 1 nominal taruhan aktif.", current
        opts.remove(val)
        current["slot_bet_options"] = opts
        clean = _sanitize_settings(current)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)
    return True, f"Nominal **{format_rupiah(val)}** berhasil dihapus.", clean


def admin_add_multi_package(
    admin_token: str,
    count,
    price_rp,
    enabled: bool = True,
) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, get_work_settings()
    try:
        cnt = int(float(count))
        price = int(float(price_rp))
    except (TypeError, ValueError):
        return False, "Jumlah putaran dan harga harus berupa angka bulat.", get_work_settings()
    if cnt < 2 or cnt > 100:
        return False, "Jumlah putaran paket Multi-Spin harus antara 2 s/d 100.", get_work_settings()
    if price < 200 or price > 10_000_000:
        return False, "Harga paket harus antara Rp 200 s/d Rp 10.000.000.", get_work_settings()

    with _work_lock:
        current = _load_settings_unlocked()
        pkgs = list(copy.deepcopy(current.get("slot_multi_packages", [])))
        if len(pkgs) >= MAX_MULTI_PACKAGES:
            return False, f"Maksimal {MAX_MULTI_PACKAGES} tombol paket Multi-Spin.", current
        pkgs.append({
            "id": f"pkg_{secrets.token_hex(3)}",
            "count": cnt,
            "price_rp": price,
            "enabled": bool(enabled),
        })
        current["slot_multi_packages"] = pkgs
        clean = _sanitize_settings(current)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)
    return True, f"Paket Multi-Spin **{cnt}× ({format_rupiah(price)})** berhasil ditambahkan!", clean


def admin_update_multi_package(
    admin_token: str,
    pkg_index_1based: int,
    count,
    price_rp,
    enabled: bool = True,
) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, get_work_settings()
    try:
        idx = int(pkg_index_1based)
        cnt = int(float(count))
        price = int(float(price_rp))
    except (TypeError, ValueError):
        return False, "Input paket tidak valid.", get_work_settings()
    if cnt < 2 or cnt > 100:
        return False, "Jumlah putaran harus antara 2 s/d 100.", get_work_settings()
    if price < 200 or price > 10_000_000:
        return False, "Harga paket harus antara Rp 200 s/d Rp 10.000.000.", get_work_settings()

    with _work_lock:
        current = _load_settings_unlocked()
        pkgs = list(copy.deepcopy(current.get("slot_multi_packages", [])))
        if idx < 1 or idx > len(pkgs):
            return False, "Paket yang dipilih tidak ditemukan.", current
        pkgs[idx - 1]["count"] = cnt
        pkgs[idx - 1]["price_rp"] = price
        pkgs[idx - 1]["enabled"] = bool(enabled)
        current["slot_multi_packages"] = pkgs
        clean = _sanitize_settings(current)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)
    return True, f"Paket **#{idx}** diperbarui menjadi **{cnt}× ({format_rupiah(price)})**.", clean


def admin_remove_multi_package(admin_token: str, pkg_index_1based: int) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, get_work_settings()
    try:
        idx = int(pkg_index_1based)
    except (TypeError, ValueError):
        return False, "Pilih paket yang ingin dihapus terlebih dahulu.", get_work_settings()

    with _work_lock:
        current = _load_settings_unlocked()
        pkgs = list(copy.deepcopy(current.get("slot_multi_packages", [])))
        if idx < 1 or idx > len(pkgs):
            return False, "Paket yang dipilih tidak ditemukan.", current
        removed = pkgs.pop(idx - 1)
        current["slot_multi_packages"] = pkgs
        clean = _sanitize_settings(current)
        _write_json_atomic(WORK_SETTINGS_PATH, clean)
    return True, f"Paket **{removed['count']}× ({format_rupiah(removed['price_rp'])})** berhasil dihapus.", clean


def get_admin_dashboard_data(admin_token: str, audit_keyword: str = "") -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, {}

    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        stats = dict(store.get("stats", _default_stats()))
        workers = []
        suspended_count = 0
        worker_choices = []
        ticket_target_choices = [("Semua Pekerja (Massal)", ALL_WORKERS_TARGET)]
        for uname in sorted(store["profiles"].keys()):
            prof = store["profiles"][uname]
            if not isinstance(prof, dict):
                continue
            rank = compute_rank_info(int(prof.get("xp", 0)))
            is_susp = bool(prof.get("suspended", False))
            if is_susp:
                suspended_count += 1
            t_bal = int(prof.get("free_tickets", 0))
            workers.append({
                "bank_username": uname,
                "account_number": prof.get("account_number", "-"),
                "holder_name": prof.get("holder_name", uname.upper()),
                "level": rank["level"],
                "rank_title": rank["title"],
                "xp": rank["xp"],
                "streak_days": int(prof.get("streak_days", 0)),
                "free_tickets": t_bal,
                "total_earned_rp": int(prof.get("total_earned_rp", 0)),
                "slot_spins": int(prof.get("slot_spins", 0)),
                "slot_jackpots": int(prof.get("slot_jackpots", 0)),
                "suspended": is_susp,
                "suspend_reason": prof.get("suspend_reason", ""),
                "last_seen": prof.get("last_seen", ""),
            })
            lbl = f"{uname} ({prof.get('account_number', '-')})" + (" [SUSPENDED]" if is_susp else "")
            worker_choices.append((lbl, uname))
            t_lbl = f"{uname} ({prof.get('account_number', '-')}) — {t_bal} tiket"
            ticket_target_choices.append((t_lbl, uname))

        kw = (audit_keyword or "").strip().lower()
        audit_rows = []
        for item in store.get("audit_log", []):
            haystack = " ".join([
                str(item.get("time", "")),
                str(item.get("worker", "")),
                str(item.get("category", "")),
                str(item.get("title", "")),
            ]).lower()
            if kw and kw not in haystack:
                continue
            audit_rows.append(item)

    stats["worker_count"] = len(workers)
    stats["suspended_count"] = suspended_count
    stats["slot_net_house_rp"] = int(stats.get("total_slot_bet_rp", 0)) - int(stats.get("total_slot_payout_rp", 0))
    return True, "", {
        "stats": stats,
        "workers": workers,
        "worker_choices": worker_choices,
        "ticket_target_choices": ticket_target_choices,
        "audit_log": audit_rows[:200],
        "settings": settings,
    }


def admin_adjust_worker_tickets(
    admin_token: str,
    target_worker: str,
    action: str,
    amount,
    reason: str = "",
) -> Tuple[bool, str, dict]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err, {}

    act = str(action or "").strip().lower()
    if act not in ("add", "subtract", "set"):
        return False, "Aksi pengelolaan tiket tidak valid.", {}

    try:
        amt = int(float(amount))
    except (TypeError, ValueError):
        return False, "Jumlah tiket harus berupa angka bulat yang valid.", {}

    if act in ("add", "subtract") and (amt < 1 or amt > 10_000):
        return False, "Jumlah tambah/kurangi tiket harus antara 1 s/d 10.000.", {}
    if act == "set" and (amt < 0 or amt > 10_000):
        return False, "Jumlah setel tiket harus antara 0 s/d 10.000.", {}

    raw_target = str(target_worker or "").strip()
    is_bulk = (raw_target == ALL_WORKERS_TARGET)
    clean_reason = (reason or "").strip()[:120]

    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        if is_bulk:
            targets = sorted(store["profiles"].keys())
            if not targets:
                return False, "Belum ada pekerja terdaftar.", {}
        else:
            uname = _normalize_username(raw_target)
            if not uname or not isinstance(store["profiles"].get(uname), dict):
                return False, f"Profil pekerja `{raw_target}` tidak ditemukan.", {}
            targets = [uname]

        act_word = "Tambah" if act == "add" else ("Kurangi" if act == "subtract" else "Setel")
        details = []
        for uname in targets:
            prof, _ = _ensure_profile_unlocked(store, settings, uname)
            before = int(prof.get("free_tickets", 0))
            if act == "add":
                after = before + amt
            elif act == "subtract":
                after = max(0, before - amt)
            else:
                after = max(0, amt)
            delta = after - before
            prof["free_tickets"] = after
            title = f"Admin ({act_word} {amt} → {after} tiket)" + (f": {clean_reason}" if clean_reason else "")
            _record_activity_unlocked(store, prof, "Admin Tiket", title, 0, 0, delta)
            details.append({"worker": uname, "before": before, "after": after, "delta": delta})

        _save_profiles_unlocked(store)

    if is_bulk:
        msg = f"Berhasil **{act_word.lower()} tiket ({amt})** untuk **{len(details)} pekerja**."
    else:
        d = details[0]
        sign = f"+{d['delta']}" if d["delta"] > 0 else str(d["delta"])
        msg = (
            f"Tiket **`{d['worker']}`** diperbarui: **{d['before']} → {d['after']} tiket** "
            f"({sign})."
        )
    if clean_reason:
        msg += f" Catatan: *{clean_reason}*."
    return True, msg, {"updated_count": len(details), "details": details}


def set_worker_suspension(
    admin_token: str,
    bank_username: str,
    suspended: bool,
    reason: str = "",
) -> Tuple[bool, str]:
    ok, err, _ = _require_admin(admin_token)
    if not ok:
        return False, err

    target = _normalize_username(bank_username)
    if not target:
        return False, "Pilih pekerja terlebih dahulu."

    with _work_lock:
        store = _load_profiles_unlocked()
        prof = store["profiles"].get(target)
        if not isinstance(prof, dict):
            return False, f"Profil pekerja `{target}` tidak ditemukan."
        prof["suspended"] = bool(suspended)
        prof["suspend_reason"] = (reason or "").strip()[:120] if suspended else ""
        _save_profiles_unlocked(store)

        revoked = 0
        if suspended:
            sessions_data = _load_sessions_unlocked()
            to_drop = [
                tok for tok, meta in sessions_data["sessions"].items()
                if isinstance(meta, dict)
                and meta.get("role") == "worker"
                and _normalize_username(meta.get("bank_username", "")) == target
            ]
            for tok in to_drop:
                sessions_data["sessions"].pop(tok, None)
            if to_drop:
                _save_sessions_unlocked(sessions_data)
            revoked = len(to_drop)

    if suspended:
        return True, f"Akses pekerja `{target}` di Work Hub ditangguhkan ({revoked} sesi aktif dicabut). Rekening `/bank/` tetap aman."
    return True, f"Akses pekerja `{target}` di Work Hub telah diaktifkan kembali."


# ═══════════════════════════════════════════════════════════════
# SNAPSHOT PEKERJA & 5 AKTIVITAS HYBRID
# ═══════════════════════════════════════════════════════════════

def _build_quick_jobs_view(settings: dict, total_mult: float) -> List[dict]:
    rewards_cfg = settings.get("quick_job_rewards", {})
    result = []
    for j in WORK_JOBS:
        jid = j["id"]
        base = int(rewards_cfg.get(jid, j["reward"]))
        eff = _round_rp_100(base * total_mult)
        result.append({
            "id": jid,
            "title": j["title"],
            "desc": j["desc"],
            "badge": j["badge"],
            "base_reward": base,
            "effective_reward": eff,
            "xp": int(QUICK_JOB_XP.get(jid, 12)),
        })
    return result


def get_worker_snapshot(worker_token: str) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None

    bank_uname = bank_info["bank_username"]
    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, changed = _ensure_profile_unlocked(
            store,
            settings,
            bank_uname,
            account_number=bank_info["account_number"],
            holder_name=bank_info["holder_name"],
        )
        if _ensure_challenges_unlocked(prof):
            changed = True
        if changed:
            _save_profiles_unlocked(store)

        rank = compute_rank_info(int(prof.get("xp", 0)))
        event_mult = float(settings.get("event_multiplier", 1.0))
        total_mult = round(rank["multiplier"] * event_mult, 2)
        earned_badges_set = set(prof.get("badges", []))
        badges_view = [{**b, "unlocked": (b["id"] in earned_badges_set)} for b in BADGE_CATALOG]
        ac = prof["active_challenges"]

        snapshot = {
            "bank_username": bank_uname,
            "account_number": bank_info["account_number"],
            "holder_name": bank_info["holder_name"],
            "card_last4": bank_info["card_last4"],
            "card_expiry": bank_info["card_expiry"],
            "balance_rp": int(bank_info["balance_rp"]),
            "bank_earned_today_rp": int(bank_info.get("earned_today_rp", 0)),
            "rank": rank,
            "event_multiplier": event_mult,
            "total_multiplier": total_mult,
            "event_banner": settings.get("event_banner", ""),
            "streak_days": int(prof.get("streak_days", 0)),
            "free_tickets": int(prof.get("free_tickets", 0)),
            "daily_free_tickets": int(settings["daily_free_tickets"]),
            "max_stored_tickets": int(settings["max_stored_tickets"]),
            "slot_bet_enabled": bool(settings["slot_bet_enabled"]),
            "slot_bet_options": list(settings["slot_bet_options"]),
            "slot_maintenance": bool(settings["slot_maintenance"]),
            "slot_maintenance_msg": str(settings["slot_maintenance_msg"]),
            "slot_spins_today": int(prof.get("slot_spins_today", 0)),
            "slot_daily_spin_limit": int(settings["slot_daily_spin_limit"]),
            "bet_miss_streak": int(prof.get("bet_miss_streak", 0)),
            "slot_pity_threshold": int(settings["slot_pity_threshold"]),
            "slot_pity_min_tier": str(settings["slot_pity_min_tier"]),
            "total_earned_rp": int(prof.get("total_earned_rp", 0)),
            "work_earned_today_rp": int(prof.get("earned_today_rp", 0)),
            "slot_spins": int(prof.get("slot_spins", 0)),
            "slot_jackpots": int(prof.get("slot_jackpots", 0)),
            "quick_completed": int(prof.get("quick_completed", 0)),
            "curate_completed": int(prof.get("curate_completed", 0)),
            "quiz_completed": int(prof.get("quiz_completed", 0)),
            "batch_completed": int(prof.get("batch_completed", 0)),
            "badges": badges_view,
            "recent_activity": list(prof.get("recent_activity", [])),
            "quick_jobs": _build_quick_jobs_view(settings, total_mult),
            "curate_effective_reward": _round_rp_100(settings["curate_base_reward"] * total_mult),
            "curate_xp": int(settings["curate_xp"]),
            "quiz_effective_reward": _round_rp_100(settings["quiz_base_reward"] * total_mult),
            "quiz_xp": int(settings["quiz_xp"]),
            "batch_effective_reward": _round_rp_100(settings["batch_base_reward"] * total_mult),
            "batch_xp": int(settings["batch_xp"]),
            "curate_challenge": _public_curate(ac["curate"]),
            "quiz_challenge": _public_quiz(ac["quiz"]),
            "batch_challenge": dict(ac["batch"]),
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


def _classify_fair_digits(digits: List[int], clean_mode: str) -> str:
    if digits == [7, 7, 7]:
        return "mega_jackpot"
    if digits[0] == digits[1] == digits[2]:
        return "jackpot"
    if _is_straight(digits):
        return "straight"
    if len(set(digits)) == 2:
        return "double"
    return "base" if clean_mode == "ticket" else "miss"


_TIER_PRIORITY: Dict[str, int] = {
    "mega_jackpot": 5,
    "jackpot": 4,
    "straight": 3,
    "double": 2,
    "base": 1,
    "miss": 0,
}


def spin_mini_slot(
    worker_token: str,
    mode: str,
    bet_amount_rp: Optional[int] = None,
    multi_pkg: int = 0,
) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None

    try:
        pkg = int(multi_pkg or 0)
    except (TypeError, ValueError):
        return False, "Paket putaran tidak valid.", None
    if pkg < 0 or pkg > MAX_MULTI_PACKAGES:
        return False, "Paket putaran tidak valid.", None

    bank_uname = bank_info["bank_username"]
    card_fp = bank_info["card_fingerprint"]
    clean_mode = "bet" if str(mode or "").lower() == "bet" else "ticket"

    with _work_lock:
        settings = _load_settings_unlocked()
        if settings.get("slot_maintenance", False):
            return False, settings.get("slot_maintenance_msg", DEFAULT_WORK_SETTINGS["slot_maintenance_msg"]), None

        if pkg >= 1:
            pkgs = list(settings.get("slot_multi_packages", []))
            if pkg > len(pkgs):
                return False, f"Paket Multi-Spin #{pkg} tidak ditemukan atau telah dihapus.", None
            pkg_obj = pkgs[pkg - 1]
            if not pkg_obj.get("enabled", True):
                return False, f"Paket Multi-Spin #{pkg} sedang dinonaktifkan oleh Admin Work Hub.", None
            spin_count = int(pkg_obj["count"])
            bundle_price_rp = int(pkg_obj["price_rp"])
        else:
            spin_count = 1
            bundle_price_rp = 0

        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(
            store, settings, bank_uname,
            account_number=bank_info["account_number"],
            holder_name=bank_info["holder_name"],
        )

        # Cek Cooldown antar aksi putaran
        cd_sec = int(settings.get("slot_cooldown_seconds", 0))
        if cd_sec > 0:
            elapsed = time.time() - float(prof.get("last_slot_spin_ts", 0.0) or 0.0)
            if elapsed < cd_sec:
                wait_s = max(1, int(cd_sec - elapsed) + 1)
                return False, f"Tunggu **{wait_s} detik** sebelum memutar lagi (cooldown {cd_sec} dtk).", None

        # Cek batas putaran harian (harus cukup untuk seluruh putaran paket!)
        daily_lim = int(settings.get("slot_daily_spin_limit", 0))
        spins_today = int(prof.get("slot_spins_today", 0))
        if daily_lim > 0 and (spins_today + spin_count) > daily_lim:
            rem_spins = max(0, daily_lim - spins_today)
            return False, f"Sisa batas putaran harian tidak cukup (tersisa **{rem_spins}** dari **{daily_lim}** spin/hari; butuh **{spin_count}**).", None

        bet_options = list(settings.get("slot_bet_options", [2_000, 5_000, 10_000]))
        if clean_mode == "ticket":
            cur_tickets = int(prof.get("free_tickets", 0))
            if cur_tickets < spin_count:
                if spin_count == 1:
                    return False, "Tiket spin gratis Anda habis. Selesaikan Kurasi Prompt, Kuis Kreatif, atau Verifikasi Kode Batch untuk mendapat **+1 Tiket Spin** (atau gunakan Mode Taruhan Simulasi).", None
                return False, f"Tiket spin gratis tidak cukup (tersedia **{cur_tickets}**, butuh **{spin_count}** tiket).", None
            total_bet_rp = 0
            per_spin_bet_rp = 0
        else:
            if not settings.get("slot_bet_enabled", True):
                return False, "Mode Taruhan Simulasi (Rp) sedang dinonaktifkan oleh Admin Work Hub. Gunakan Mode Tiket Gratis.", None
            if pkg == 0:
                try:
                    single_bet = int(bet_amount_rp) if bet_amount_rp is not None else int(bet_options[0])
                except (TypeError, ValueError):
                    return False, "Nominal taruhan tidak valid.", None
                if single_bet not in bet_options:
                    opts_str = ", ".join(format_rupiah(x) for x in bet_options)
                    return False, f"Pilih nominal taruhan yang tersedia: {opts_str}.", None
                total_bet_rp = single_bet
                per_spin_bet_rp = single_bet
            else:
                total_bet_rp = bundle_price_rp
                per_spin_bet_rp = max(100, int(round(bundle_price_rp / spin_count)))

            if int(bank_info["balance_rp"]) < total_bet_rp:
                return False, f"Saldo rekening Celeste Bank tidak cukup ({format_rupiah(bank_info['balance_rp'])} / butuh {format_rupiah(total_bet_rp)}).", None

        # Eksekusi seluruh putaran (1x atau Multi-Spin) dengan Pity System berjalan
        pity_th = int(settings.get("slot_pity_threshold", 0))
        pity_min_tier = str(settings.get("slot_pity_min_tier", "double"))
        running_miss_streak = int(prof.get("bet_miss_streak", 0))
        is_custom_rng = (settings.get("slot_rng_mode") == "custom")
        t_mega = int(round(float(settings["slot_prob_mega_pct"]) * 1000))
        t_triple = t_mega + int(round(float(settings["slot_prob_triple_pct"]) * 1000))
        t_straight = t_triple + int(round(float(settings["slot_prob_straight_pct"]) * 1000))
        t_double = t_straight + int(round(float(settings["slot_prob_double_pct"]) * 1000))

        rounds: List[dict] = []
        for idx in range(1, spin_count + 1):
            will_pity = (clean_mode == "bet" and pity_th > 0 and (running_miss_streak + 1) >= pity_th)
            r_pity = False

            if is_custom_rng:
                roll = secrets.randbelow(100_000)
                if roll < t_mega:
                    r_tier = "mega_jackpot"
                elif roll < t_triple:
                    r_tier = "jackpot"
                elif roll < t_straight:
                    r_tier = "straight"
                elif roll < t_double:
                    r_tier = "double"
                else:
                    r_tier = "base" if clean_mode == "ticket" else "miss"
                if will_pity and r_tier == "miss":
                    r_tier = pity_min_tier
                    r_pity = True
                r_digits = _draw_digits_for_tier(r_tier)
            else:
                r_digits = [secrets.randbelow(10) for _ in range(3)]
                r_tier = _classify_fair_digits(r_digits, clean_mode)
                if will_pity and r_tier == "miss":
                    r_tier = pity_min_tier
                    r_pity = True
                    r_digits = _draw_digits_for_tier(r_tier)

            if r_tier == "mega_jackpot":
                r_label = "MEGA JACKPOT 7-7-7!"
                if clean_mode == "ticket":
                    r_pay, r_xp = int(settings["slot_ticket_mega_rp"]), 60
                else:
                    r_pay, r_xp = int(round(per_spin_bet_rp * float(settings["slot_bet_mega_mult"]))), 80
            elif r_tier == "jackpot":
                r_label = f"JACKPOT TRIPLE {r_digits[0]}!"
                if clean_mode == "ticket":
                    r_pay, r_xp = int(settings["slot_ticket_triple_rp"]), 40
                else:
                    r_pay, r_xp = int(round(per_spin_bet_rp * float(settings["slot_bet_triple_mult"]))), 50
            elif r_tier == "straight":
                r_label = "STRAIGHT BONUS!"
                if clean_mode == "ticket":
                    r_pay, r_xp = int(settings["slot_ticket_straight_rp"]), 25
                else:
                    r_pay, r_xp = int(round(per_spin_bet_rp * float(settings["slot_bet_straight_mult"]))), 25
            elif r_tier == "double":
                r_label = "DOUBLE BONUS!"
                if clean_mode == "ticket":
                    r_pay, r_xp = int(settings["slot_ticket_double_rp"]), 20
                else:
                    r_pay, r_xp = int(round(per_spin_bet_rp * float(settings["slot_bet_double_mult"]))), 15
            elif r_tier == "base":
                r_label = "BONUS SHIFT"
                r_pay = max(
                    int(settings["slot_ticket_base_min_rp"]),
                    sum(r_digits) * int(settings["slot_ticket_base_step_rp"]),
                )
                r_xp = 10
            else:
                r_label = "ZONK — COBA LAGI"
                r_pay = 0
                r_xp = 5

            if clean_mode == "bet":
                running_miss_streak = 0 if r_pay > 0 else (running_miss_streak + 1)

            rounds.append({
                "index": idx,
                "digits": r_digits,
                "tier": r_tier,
                "tier_label": r_label,
                "payout_rp": r_pay,
                "xp_gain": r_xp,
                "pity_triggered": r_pity,
            })

        total_payout_rp = sum(r["payout_rp"] for r in rounds)
        total_xp = sum(r["xp_gain"] for r in rounds)
        jp_count = sum(1 for r in rounds if r["tier"] in ("mega_jackpot", "jackpot"))
        win_rounds_count = sum(1 for r in rounds if r["payout_rp"] > 0 and r["tier"] != "base")
        any_pity = any(r["pity_triggered"] for r in rounds)
        best_round = max(rounds, key=lambda r: (_TIER_PRIORITY.get(r["tier"], 0), r["payout_rp"], -r["index"]))

        digits = best_round["digits"]
        tier = best_round["tier"]
        d_str = "-".join(str(d) for d in digits)

        if spin_count == 1:
            banner_label = best_round["tier_label"]
        elif best_round["tier"] in ("mega_jackpot", "jackpot", "straight", "double"):
            banner_label = f"{spin_count}× PUTAR • {best_round['tier_label']}"
        elif total_payout_rp > 0:
            banner_label = f"{spin_count}× PUTAR • SELESAI"
        else:
            banner_label = f"{spin_count}× PUTAR • ZONK"

        # 1 Settlement atomik ke Celeste Bank
        if clean_mode == "ticket":
            if total_payout_rp > 0:
                tx_desc = (
                    f"Slot Mini {spin_count}× Tiket (Terbaik: [{d_str}])"
                    if spin_count > 1
                    else f"Slot Mini Tiket [{d_str}] ({best_round['tier_label']})"
                )
                ok_pay, err_pay, new_bal = gateway_credit_work_reward(
                    bank_uname, card_fp, total_payout_rp, "SLOT_WIN", tx_desc
                )
            else:
                ok_pay, err_pay, new_bal = True, "", int(bank_info["balance_rp"])
        else:
            bet_desc = (
                f"Paket Slot Mini {spin_count}× (Terbaik: [{d_str}])"
                if spin_count > 1
                else f"Taruhan Slot Mini [{d_str}]"
            )
            win_desc = (
                f"Total Hadiah Slot {spin_count}× ({win_rounds_count} menang)"
                if spin_count > 1
                else f"Hadiah Slot Mini [{d_str}] ({best_round['tier_label']})"
            )
            ok_pay, err_pay, new_bal = gateway_execute_slot_wager(
                bank_uname, card_fp, total_bet_rp, total_payout_rp, bet_desc, win_desc
            )

        if not ok_pay:
            return False, err_pay, None

        # Perbarui profil & statistik hanya setelah settlement bank berhasil
        ticket_delta = 0
        if clean_mode == "ticket":
            prof["free_tickets"] = max(0, int(prof.get("free_tickets", 0)) - spin_count)
            ticket_delta = -spin_count
        else:
            prof["slot_bet_total_rp"] = int(prof.get("slot_bet_total_rp", 0)) + total_bet_rp
            store["stats"]["total_slot_bet_rp"] = int(store["stats"].get("total_slot_bet_rp", 0)) + total_bet_rp
            prof["bet_miss_streak"] = running_miss_streak

        prof["slot_payout_total_rp"] = int(prof.get("slot_payout_total_rp", 0)) + total_payout_rp
        prof["slot_spins"] = int(prof.get("slot_spins", 0)) + spin_count
        prof["slot_spins_today"] = spins_today + spin_count
        prof["last_slot_spin_ts"] = time.time()
        store["stats"]["total_slot_spins"] = int(store["stats"].get("total_slot_spins", 0)) + spin_count
        store["stats"]["total_slot_payout_rp"] = int(store["stats"].get("total_slot_payout_rp", 0)) + total_payout_rp

        if jp_count > 0:
            prof["slot_jackpots"] = int(prof.get("slot_jackpots", 0)) + jp_count
            store["stats"]["total_slot_jackpots"] = int(store["stats"].get("total_slot_jackpots", 0)) + jp_count

        net_rp = total_payout_rp - total_bet_rp
        if net_rp > 0:
            prof["total_earned_rp"] = int(prof.get("total_earned_rp", 0)) + net_rp
            prof["earned_today_rp"] = int(prof.get("earned_today_rp", 0)) + net_rp
        elif clean_mode == "ticket" and total_payout_rp > 0:
            prof["total_earned_rp"] = int(prof.get("total_earned_rp", 0)) + total_payout_rp
            prof["earned_today_rp"] = int(prof.get("earned_today_rp", 0)) + total_payout_rp

        prof["xp"] = int(prof.get("xp", 0)) + total_xp
        _touch_streak(prof)
        new_badge_ids = _evaluate_badges(prof)
        mode_tag = "Tiket" if clean_mode == "ticket" else "Taruhan"
        pity_tag = " [PITY]" if any_pity else ""
        cat_label = f"Slot {spin_count}× ({mode_tag})" if spin_count > 1 else f"Slot ({mode_tag})"
        _record_activity_unlocked(
            store, prof, cat_label, f"[{d_str}] {banner_label}{pity_tag}", net_rp, total_xp, ticket_delta
        )
        _save_profiles_unlocked(store)

    badge_note = ""
    if new_badge_ids:
        badge_names = ", ".join(f"**{_badge_title(b)}**" for b in new_badge_ids)
        badge_note = f"\n\nLencana baru terbuka: {badge_names}!"
    pity_note = " *(Pity Guarantee aktif!)*" if any_pity else ""

    if clean_mode == "ticket":
        msg = (
            f"**{banner_label}** (`{d_str}`) — Hadiah **+{format_rupiah(total_payout_rp)}** & **+{total_xp} XP** "
            f"langsung masuk ke rekening bank Anda! (Saldo: **{format_rupiah(new_bal)}**){badge_note}"
        )
    elif total_payout_rp > 0:
        msg = (
            f"**{banner_label}** (`{d_str}`){pity_note} — Biaya {format_rupiah(total_bet_rp)} → Hadiah **+{format_rupiah(total_payout_rp)}** "
            f"(Bersih **{('+' if net_rp > 0 else '')}{format_rupiah(net_rp)}**, **+{total_xp} XP** | Saldo: **{format_rupiah(new_bal)}**){badge_note}"
        )
    else:
        msg = (
            f"**{banner_label}** (`{d_str}`) — Biaya **-{format_rupiah(total_bet_rp)}** (`+{total_xp} XP` hiburan). "
            f"Saldo bank: **{format_rupiah(new_bal)}**.{badge_note}"
        )

    return True, msg, {
        "spin_nonce": secrets.token_hex(6),
        "spin_count": spin_count,
        "rounds": rounds,
        "best_round_index": best_round["index"],
        "win_rounds_count": win_rounds_count,
        "digits": digits,
        "tier": tier,
        "tier_label": banner_label,
        "mode": clean_mode,
        "bet_rp": total_bet_rp,
        "payout_rp": total_payout_rp,
        "net_rp": net_rp,
        "xp_gained": total_xp,
        "new_balance_rp": new_bal,
        "new_badges": new_badge_ids,
        "new_badge_titles": [_badge_title(b) for b in new_badge_ids],
        "pity_triggered": any_pity,
        "bet_miss_streak": running_miss_streak,
        "pity_threshold": pity_th,
        "near_miss": (digits[0] == digits[1]),
    }


def claim_quick_job(worker_token: str, job_id: str) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None

    job = _JOB_META_MAP.get(job_id)
    if not job:
        return False, "Pekerjaan tidak ditemukan.", None

    bank_uname = bank_info["bank_username"]
    card_fp = bank_info["card_fingerprint"]

    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(
            store, settings, bank_uname,
            account_number=bank_info["account_number"],
            holder_name=bank_info["holder_name"],
        )
        req_ticket = bool(settings.get("ticket_req_quick", False))
        if req_ticket and int(prof.get("free_tickets", 0)) < 1:
            return False, "Tiket Mini Game Anda habis. Tunggu kuota harian atau hubungi Admin Work Hub.", None

        rank = compute_rank_info(int(prof.get("xp", 0)))
        event_mult = float(settings.get("event_multiplier", 1.0))
        base = int(settings.get("quick_job_rewards", {}).get(job_id, job["reward"]))
        reward_rp = _round_rp_100(base * rank["multiplier"] * event_mult)
        xp_gain = int(QUICK_JOB_XP.get(job_id, 12))

        ok_pay, err_pay, new_bal = gateway_credit_work_reward(
            bank_uname, card_fp, reward_rp, "GAJI", f"Work Hub: {job['title']}"
        )
        if not ok_pay:
            return False, err_pay, None

        ticket_delta = 0
        if req_ticket:
            prof["free_tickets"] = max(0, int(prof.get("free_tickets", 0)) - 1)
            ticket_delta = -1

        prof["quick_completed"] = int(prof.get("quick_completed", 0)) + 1
        prof["total_earned_rp"] = int(prof.get("total_earned_rp", 0)) + reward_rp
        prof["earned_today_rp"] = int(prof.get("earned_today_rp", 0)) + reward_rp
        prof["xp"] = int(prof.get("xp", 0)) + xp_gain
        _touch_streak(prof)
        new_badge_ids = _evaluate_badges(prof)

        store["stats"]["total_paid_rp"] = int(store["stats"].get("total_paid_rp", 0)) + reward_rp
        store["stats"]["total_quick_paid_rp"] = int(store["stats"].get("total_quick_paid_rp", 0)) + reward_rp
        _record_activity_unlocked(store, prof, "Tugas Cepat", job["title"], reward_rp, xp_gain, ticket_delta)
        _save_profiles_unlocked(store)

    ticket_note = " (-1 Tiket)" if ticket_delta < 0 else ""
    badge_note = ""
    if new_badge_ids:
        badge_note = " | Lencana baru: " + ", ".join(f"**{_badge_title(b)}**" for b in new_badge_ids)
    return True, (
        f"Selesai **{job['title']}**{ticket_note}! Upah **+{format_rupiah(reward_rp)}** & **+{xp_gain} XP** "
        f"→ Saldo Bank: **{format_rupiah(new_bal)}**{badge_note}"
    ), {"reward_rp": reward_rp, "xp_gained": xp_gain, "ticket_delta": ticket_delta, "new_balance_rp": new_bal, "new_badges": new_badge_ids}


def _complete_interactive_mission(
    worker_token: str,
    mission_key: str,
    category_label: str,
    title_label: str,
    base_reward_key: str,
    xp_key: str,
    counter_key: str,
    ticket_req_key: str,
    validator_fn,
    rotator_fn,
) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None

    bank_uname = bank_info["bank_username"]
    card_fp = bank_info["card_fingerprint"]

    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(
            store, settings, bank_uname,
            account_number=bank_info["account_number"],
            holder_name=bank_info["holder_name"],
        )
        _ensure_challenges_unlocked(prof)
        req_ticket = bool(settings.get(ticket_req_key, False))
        if req_ticket and int(prof.get("free_tickets", 0)) < 1:
            return False, "Tiket Mini Game Anda habis. Tunggu kuota harian atau hubungi Admin Work Hub.", {"correct": False}

        challenge = prof["active_challenges"][mission_key]

        is_correct, feedback = validator_fn(challenge)
        if not is_correct:
            return False, feedback, {"correct": False}

        rank = compute_rank_info(int(prof.get("xp", 0)))
        event_mult = float(settings.get("event_multiplier", 1.0))
        reward_rp = _round_rp_100(int(settings[base_reward_key]) * rank["multiplier"] * event_mult)
        xp_gain = int(settings[xp_key])

        ok_pay, err_pay, new_bal = gateway_credit_work_reward(
            bank_uname, card_fp, reward_rp, "MISI_KERJA", f"{category_label}: {title_label}"
        )
        if not ok_pay:
            return False, err_pay, None

        if req_ticket:
            prof["free_tickets"] = max(0, int(prof.get("free_tickets", 0)) - 1)
            ticket_gain = 0
            ticket_delta = -1
        else:
            max_t = int(settings["max_stored_tickets"])
            cur_t = int(prof.get("free_tickets", 0))
            ticket_gain = 1 if cur_t < max_t else 0
            prof["free_tickets"] = cur_t + ticket_gain
            ticket_delta = ticket_gain

        prof[counter_key] = int(prof.get(counter_key, 0)) + 1
        prof["total_earned_rp"] = int(prof.get("total_earned_rp", 0)) + reward_rp
        prof["earned_today_rp"] = int(prof.get("earned_today_rp", 0)) + reward_rp
        prof["xp"] = int(prof.get("xp", 0)) + xp_gain
        _touch_streak(prof)
        new_badge_ids = _evaluate_badges(prof)

        store["stats"]["total_paid_rp"] = int(store["stats"].get("total_paid_rp", 0)) + reward_rp
        store["stats"]["total_mission_paid_rp"] = int(store["stats"].get("total_mission_paid_rp", 0)) + reward_rp
        _record_activity_unlocked(store, prof, category_label, title_label, reward_rp, xp_gain, ticket_delta)

        # Putar ke tantangan baru agar tidak bisa replay soal yang sama
        prof["active_challenges"][mission_key] = rotator_fn(challenge)
        _save_profiles_unlocked(store)

    if req_ticket:
        ticket_note = " (-1 Tiket)"
    elif ticket_gain:
        ticket_note = " & **+1 Tiket Spin**"
    else:
        ticket_note = " *(tiket sudah penuh)*"
    badge_note = ""
    if new_badge_ids:
        badge_note = "\n\nLencana baru terbuka: " + ", ".join(f"**{_badge_title(b)}**" for b in new_badge_ids) + "!"
    msg = (
        f"**Tepat!** {feedback}\n\n"
        f"Hadiah: **+{format_rupiah(reward_rp)}**, **+{xp_gain} XP**{ticket_note} "
        f"→ Saldo Bank: **{format_rupiah(new_bal)}**{badge_note}"
    )
    return True, msg, {
        "correct": True,
        "reward_rp": reward_rp,
        "xp_gained": xp_gain,
        "ticket_gain": ticket_gain,
        "ticket_delta": ticket_delta,
        "new_balance_rp": new_bal,
        "new_badges": new_badge_ids,
    }


def refresh_curate_challenge(worker_token: str) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None
    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(store, settings, bank_info["bank_username"])
        cur_id = (prof.get("active_challenges", {}).get("curate") or {}).get("id", "")
        new_ch = _build_curate_challenge(exclude_id=cur_id)
        prof["active_challenges"]["curate"] = new_ch
        _save_profiles_unlocked(store)
    return True, "Brief baru telah dimuat.", _public_curate(new_ch)


def submit_curate_answer(worker_token: str, chosen_label: str) -> Tuple[bool, str, Optional[dict]]:
    choice = (chosen_label or "").strip().upper()
    if choice not in ("A", "B", "C"):
        return False, "Pilih salah satu opsi prompt (A, B, atau C) terlebih dahulu.", {"correct": False}

    def _validate(ch: dict) -> Tuple[bool, str]:
        if choice == str(ch.get("correct_label", "")).upper():
            return True, ch.get("explanation", "Pilihan prompt paling sesuai dengan brief klien.")
        return False, f"Opsi **{choice}** belum paling sesuai. Coba periksa kembali detail subjek, gaya, dan pencahayaan pada brief."

    return _complete_interactive_mission(
        worker_token=worker_token,
        mission_key="curate",
        category_label="Kurasi Prompt",
        title_label="Kurasi Prompt AI",
        base_reward_key="curate_base_reward",
        xp_key="curate_xp",
        counter_key="curate_completed",
        ticket_req_key="ticket_req_curate",
        validator_fn=_validate,
        rotator_fn=lambda ch: _build_curate_challenge(exclude_id=ch.get("id", "")),
    )


def refresh_quiz_challenge(worker_token: str) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None
    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(store, settings, bank_info["bank_username"])
        cur_id = (prof.get("active_challenges", {}).get("quiz") or {}).get("id", "")
        new_ch = _build_quiz_challenge(exclude_id=cur_id)
        prof["active_challenges"]["quiz"] = new_ch
        _save_profiles_unlocked(store)
    return True, "Soal baru telah dimuat.", _public_quiz(new_ch)


def submit_quiz_answer(worker_token: str, chosen_label: str) -> Tuple[bool, str, Optional[dict]]:
    choice = (chosen_label or "").strip().upper()
    if choice not in ("A", "B", "C", "D"):
        return False, "Pilih salah satu jawaban (A, B, C, atau D) terlebih dahulu.", {"correct": False}

    def _validate(ch: dict) -> Tuple[bool, str]:
        if choice == str(ch.get("correct_label", "")).upper():
            return True, ch.get("explanation", "Jawaban Anda tepat!")
        return False, f"Jawaban **{choice}** belum tepat. Coba pikirkan kembali konsepnya dan ulangi."

    return _complete_interactive_mission(
        worker_token=worker_token,
        mission_key="quiz",
        category_label="Kuis Kreatif",
        title_label="Kuis Kreatif AI",
        base_reward_key="quiz_base_reward",
        xp_key="quiz_xp",
        counter_key="quiz_completed",
        ticket_req_key="ticket_req_quiz",
        validator_fn=_validate,
        rotator_fn=lambda ch: _build_quiz_challenge(exclude_id=ch.get("id", "")),
    )


def refresh_batch_challenge(worker_token: str) -> Tuple[bool, str, Optional[dict]]:
    ok, err, bank_info = _require_worker(worker_token)
    if not ok or not bank_info:
        return False, err, None
    with _work_lock:
        settings = _load_settings_unlocked()
        store = _load_profiles_unlocked()
        prof, _ = _ensure_profile_unlocked(store, settings, bank_info["bank_username"])
        cur_code = (prof.get("active_challenges", {}).get("batch") or {}).get("code", "")
        new_ch = _build_batch_challenge(exclude_code=cur_code)
        prof["active_challenges"]["batch"] = new_ch
        _save_profiles_unlocked(store)
    return True, "Kode batch operator baru siap diverifikasi.", dict(new_ch)


def submit_batch_code(worker_token: str, entered_code: str) -> Tuple[bool, str, Optional[dict]]:
    cleaned = re.sub(r"\s+", "", str(entered_code or "")).upper()
    if not cleaned:
        return False, "Ketik kode batch yang tertera pada tiket operator terlebih dahulu.", {"correct": False}

    def _validate(ch: dict) -> Tuple[bool, str]:
        expected = re.sub(r"\s+", "", str(ch.get("code", ""))).upper()
        if cleaned == expected:
            return True, f"Tiket batch `{ch.get('code')}` terverifikasi akurat!"
        return False, "Kode batch belum cocok. Periksa kembali setiap huruf & angka (termasuk tanda `-`)."

    return _complete_interactive_mission(
        worker_token=worker_token,
        mission_key="batch",
        category_label="Kode Batch",
        title_label="Verifikasi Kode Batch",
        base_reward_key="batch_base_reward",
        xp_key="batch_xp",
        counter_key="batch_completed",
        ticket_req_key="ticket_req_batch",
        validator_fn=_validate,
        rotator_fn=lambda ch: _build_batch_challenge(exclude_code=ch.get("code", "")),
    )
