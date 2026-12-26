import os

# ====== PENTING: set env var SEBELUM import diffusers/torch ======
os.environ["HF_HOME"] = r"D:\huggingface-cache"

# ====== KONFIGURASI JARINGAN ======
# Ubah ke True kalau nanti mau diakses dari ponsel di Wi-Fi yang sama
ENABLE_LAN = False
SERVER_PORT = 7860

# ====== KONFIGURASI MODEL ======
# Detik sejak antrean render kosong sebelum melepas pipeline dan GFPGAN.
# Atur ke 0 untuk menonaktifkan idle-unload.
RENDER_IDLE_UNLOAD_SECONDS = 600

MODELS = {
    "Deliberate v3": {
        "path": r"D:\Models\Deliberate\Versi_3\Deliberate_v3.safetensors",
        "type": "safetensors",
        "scheduler": "dpm",
        "default_steps": 25,
        "default_guidance": 7.0,
        "default_width": 512,
        "default_height": 512,
    },
    "Deliberate v4": {
        "path": r"D:\Models\Deliberate\Versi_4\Deliberate_v4.safetensors",
        "type": "safetensors",
        "scheduler": "dpm",
        "default_steps": 25,
        "default_guidance": 7.0,
        "default_width": 512,
        "default_height": 512,
    },
    "Deliberate v6": {
        "path": r"D:\huggingface-cache\hub\models--XpucT--Deliberate\Deliberate_v6.safetensors",
        "type": "safetensors",
        "scheduler": "dpm",
        "default_steps": 25,
        "default_guidance": 7.0,
        "default_width": 512,
        "default_height": 512,
    },
    "DreamShaper 8": {
        "path": "Lykon/dreamshaper-8",
        "type": "diffusers",
        "scheduler": "deis",
        "default_steps": 25,
        "default_guidance": 7.0,
        "default_width": 512,
        "default_height": 512,
    },
    "DreamShaper 8 LCM": {
        "path": "Lykon/dreamshaper-8-lcm",
        "type": "diffusers",
        "scheduler": "lcm",
        "default_steps": 15,
        "default_guidance": 2.0,
        "default_width": 512,
        "default_height": 512,
    },
    "epiCRealism": {
        "path": "emilianJR/epiCRealism",
        "type": "diffusers",
        "scheduler": "deis",
        "default_steps": 25,
        "default_guidance": 7.0,
        "default_width": 768,
        "default_height": 512,
    },
    "SDXL-Lightning 2steps (OpenVINO)": {
        "path": "rupeshs/SDXL-Lightning-2steps-openvino-int8",
        "type": "openvino-sdxl",
        "scheduler": "lcm",
        "default_steps": 2,
        "default_guidance": 1.0,
        "default_width": 768,
        "default_height": 768,
    },
    "Realistic_Vision_V6.0_NV_B1": {
        "path": r"D:\Models\Realistic_Vision\Realistic_Vision_V6.0_NV_B1_fp16.safetensors",
        "type": "safetensors",
        "scheduler": "DPM++ SDE Karras",
        "default_steps": 25,
        "default_guidance": 7.0,
        "default_width": 512,
        "default_height": 512,
    },
}

ASPECT_RATIOS = [
    ("704×1408 | 1:2", 704, 1408),
    ("768×1344 | 4:7", 768, 1344),
    ("832×1216 | 13:19", 832, 1216),
    ("896×1152 | 7:9", 896, 1152),
    ("960×1088 | 15:17", 960, 1088),
    ("1024×1024 | 1:1", 1024, 1024),
    ("1088×960 | 17:15", 1088, 960),
    ("1152×896 | 9:7", 1152, 896),
    ("1216×832 | 19:13", 1216, 832),
    ("1280×768 | 5:3", 1280, 768),
    ("1344×768 | 7:4", 1344, 768),
    ("1408×704 | 2:1", 1408, 704),
    ("1472×704 | 23:11", 1472, 704),
    ("1536×640 | 12:5", 1536, 640),
    ("1600×640 | 5:2", 1600, 640),
    ("1664×576 | 26:9", 1664, 576),
    ("1728×576 | 3:1", 1728, 576),
    # SD 1.5 compatible
    ("512×512 | 1:1", 512, 512),
    ("512×768 | 2:3", 512, 768),
    ("768×512 | 3:2", 768, 512),
    ("768×768 | 1:1", 768, 768),
    ("832×768 | 13:12", 832, 768),
    ("768×832 | 12:13", 768, 832),
    ("832×832 | 1:1", 832, 832),
]

DEFAULT_ASPECT_RATIO = "1024×1024 | 1:1"

# ====== PATH PENYIMPANAN ======
# OUTPUT_FOLDER adalah root proyek (memuat DATA_FOLDER sensitif); jangan masukkan ke Gradio allowed_paths (gunakan USERS_FOLDER).
OUTPUT_FOLDER = r"D:\CelesteImperia"
DATA_FOLDER = os.path.join(OUTPUT_FOLDER, "data")
USERS_FOLDER = os.path.join(OUTPUT_FOLDER, "users")

USERS_PATH = os.path.join(DATA_FOLDER, "users.json")
SETTINGS_PATH = os.path.join(DATA_FOLDER, "app_settings.json")
LEGACY_LEDGER_PATH = os.path.join(OUTPUT_FOLDER, "credit_ledger.json")

CREDIT_CONFIG = {
    "ledger_path": os.path.join(DATA_FOLDER, "credit_ledger.json"),
    "daily_quota": 100,
    "max_per_run": 40,
    "size_tiers": [
        (512 * 512, 2),
        (768 * 512, 3),
        (768 * 768, 4),
        (1024 * 1024, 8),
    ],
    "above_max_cost": 16,
}

# Nilai default awal untuk app_settings.json (nanti bisa diedit Admin di Tahap 2)
DEFAULT_SETTINGS = {
    
    "subscription_plans": {
        "pro": {
            "price_7d": 190000,
            "price_30d": 49000,
        },
        "ultra": {
            "price_7d": 270000,
            "price_30d": 99000,
        },
    },
    # Persentase bonus sekali pakai untuk pembelian 30 hari (dihitung dari kuota harian tier)
    "subscription_30d_bonus_pct": 20,

    # Wajibkan verifikasi OTP 6 digit di Celeste Bank saat checkout langganan PRO/ULTRA
    "checkout_require_otp": True,

    # Rekening tujuan settlement di Celeste Bank (username atau nomor rekening 8801-XXXX-XXXX)
    "merchant_bank_account": "",

    # Pengaturan Hybrid Priority Render Queue (Tier + FIFO + Aging anti-starvation)
    "queue_settings": {
        "tier_base_priority": {
            "admin": 1000,
            "ultra": 300,
            "pro": 200,
            "free": 100,
        },
        "aging_points_per_minute": 25.0,
        "max_aging_bonus": 250.0,
        "admin_strict_priority": True,
    },

    "allow_registration": True,
    "default_user_tier": "free",
    "size_tiers": [
        [512 * 512, 2],
        [768 * 512, 3],
        [768 * 768, 4],
        [1024 * 1024, 8],
    ],
    "above_max_cost": 16,
    "img2img_cost_multiplier": 1.5,
    "model_multipliers": {
        "DreamShaper 8 LCM": 1.0,
        "Deliberate v3": 1.0,
        "Deliberate v4": 1.2,
        "Deliberate v6": 1.3,
        "DreamShaper 8": 1.2,
        "epiCRealism": 1.4,
        "Realistic_Vision_V6.0_NV_B1": 1.5,
        "SDXL-Lightning 2steps (OpenVINO)": 2.0,
    },
    "tiers": {
        "free": {
            "label": "Free",
            "daily_quota": 30,
            "max_per_run": 10,
            "max_area": 512 * 768,
            "max_steps": 25,
            "max_count": 1,
            "allowed_models": [
                "DreamShaper 8 LCM",
                "Deliberate v3",
            ],
            "allow_face_restore": False,
            "allow_img2img": False,
            "allow_recipe_load": False,
            "recipe_own_only": True,
            "allow_negative_edit": False,
            "allow_steps_edit": False,
            "allow_guidance_edit": False,
            "allow_seed_edit": False,
            "allow_model_info": False,
            "allow_parsed_preview": False,
            "allow_lora": False,
            "allow_advanced_stats": False,
            "can_unlimited": False,
            "can_manage_credits": False,
            "can_view_all_history": False,
            "can_manage_settings": False,
        },
        "pro": {
            "label": "Pro",
            "daily_quota": 120,
            "max_per_run": 24,
            "max_area": 832 * 832,
            "max_steps": 30,
            "max_count": 4,
            "allowed_models": [
                "DreamShaper 8 LCM",
                "Deliberate v3",
                "Deliberate v4",
                "Deliberate v6",
                "DreamShaper 8",
                "epiCRealism",
                "Realistic_Vision_V6.0_NV_B1",
            ],
            "allow_face_restore": True,
            "allow_img2img": False,
            "allow_recipe_load": False,
            "recipe_own_only": True,
            "allow_negative_edit": True,
            "allow_steps_edit": True,
            "allow_guidance_edit": False,
            "allow_seed_edit": True,
            "allow_model_info": False,
            "allow_parsed_preview": False,
            "allow_lora": False,
            "allow_advanced_stats": False,
            "can_unlimited": False,
            "can_manage_credits": False,
            "can_view_all_history": False,
            "can_manage_settings": False,
        },
        "ultra": {
            "label": "Ultra",
            "daily_quota": 300,
            "max_per_run": 60,
            "max_area": 1024 * 1024,
            "max_steps": 40,
            "max_count": 10,
            "allowed_models": list(MODELS.keys()),
            "allow_face_restore": True,
            "allow_img2img": True,
            "allow_recipe_load": True,
            "recipe_own_only": True,
            "allow_negative_edit": True,
            "allow_steps_edit": True,
            "allow_guidance_edit": True,
            "allow_seed_edit": True,
            "allow_model_info": False,
            "allow_parsed_preview": False,
            "allow_lora": False,
            "allow_advanced_stats": True,
            "can_unlimited": False,
            "can_manage_credits": False,
            "can_view_all_history": False,
            "can_manage_settings": False,
        },
        "admin": {
            "label": "Admin",
            "daily_quota": 1000,
            "max_per_run": 10000,
            "max_area": None,
            "max_steps": 50,
            "max_count": 1000,
            "allowed_models": list(MODELS.keys()),
            "allow_face_restore": True,
            "allow_img2img": True,
            "allow_recipe_load": True,
            "recipe_own_only": False,
            "allow_negative_edit": True,
            "allow_steps_edit": True,
            "allow_guidance_edit": True,
            "allow_seed_edit": True,
            "allow_model_info": True,
            "allow_parsed_preview": True,
            "allow_lora": True,
            "allow_advanced_stats": True,
            "can_unlimited": True,
            "can_manage_credits": True,
            "can_view_all_history": True,
            "can_manage_settings": True,
        },
    },
}

os.makedirs(OUTPUT_FOLDER, exist_ok=True)
os.makedirs(DATA_FOLDER, exist_ok=True)
os.makedirs(USERS_FOLDER, exist_ok=True)

DEFAULT_NEGATIVE = (
    "(worst quality:1.4), (low quality:1.4), normal quality, lowres, blurry, "
    "jpeg artifacts, bad anatomy, bad hands, extra fingers, missing fingers, "
    "extra limbs, deformed, cropped, duplicate, watermark, text, logo"
)

# Cache model supaya tidak reload tiap generate kalau modelnya sama
_state = {"pipe": None, "model_name": None}