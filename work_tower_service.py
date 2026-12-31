"""Server-authoritative Menara Taktis (Tower Defense) mini-game backed by Work profile transactions."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import random
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import work_coin_pool
import work_service as work
from file_lock import write_json_atomic, write_text_atomic


# ═══════════════════════════════════════════════════════════════
# KONSTANTA UTAMA & AUDIT
# ═══════════════════════════════════════════════════════════════

WAVE_COUNT = 3
UNIT_TYPES = ("archer", "mage", "cannon", "army")
ACTIVE_STATUSES = ("prep", "wave")
FINISH_OUTCOMES = ("defeat", "abandoned")

AUDIT_NAME = "work_tower_audit.jsonl"
AUDIT_CATEGORIES = frozenset({
    "WORK_TOWER_START",
    "WORK_TOWER_WAVE_CLEAR",
    "WORK_TOWER_FINISH",
    "WORK_TOWER_EXPIRE",
    "WORK_TOWER_CONFIG",
    "WORK_TOWER_POOL",
})

RUN_TTL_SECONDS = 900  # 15 menit sejak interaksi terakhir
_CLOSED_RUNS_LIMIT = 64

TOWER_POOL_INSUFFICIENT_MSG = (
    "Kas Menara Taktis sedang tidak mencukupi untuk hadiah maksimal. "
    "Tunggu pengisian kas oleh Admin."
)

# Konstanta generator peta prosedural (rasio 16:9)
MAP_WIDTH = 960
MAP_HEIGHT = 540
PATH_WIDTH = 56
SLOT_RADIUS = 24
MIN_PATH_LENGTH = 1080.0
MIN_SLOTS = 5
MAX_SLOTS = 8
MIN_SLOT_PATH_DIST = float(PATH_WIDTH / 2 + SLOT_RADIUS + 14)  # 66.0
MAX_SLOT_PATH_DIST = 115.0
MIN_SLOT_SEPARATION = float(SLOT_RADIUS * 2 + 34)  # 82.0
SLOT_CANVAS_MARGIN = 48.0
NEAREST_PATH_X_MIN = 60.0
NEAREST_PATH_X_MAX = 900.0

_DEFAULT_CONFIG = {
    "enabled": True,
    "entry_cost": 40,
    "starting_points": 100,
    "base_lives": 10,
    "sell_refund_percent": 75,
    "wave_rewards": [20, 30, 70],
    "archer_cost": 10,
    "mage_tier_costs": [15, 20],
    "cannon_cost": 25,
    "army_tier_costs": [15, 20, 25, 30],
    "revision": 0,
}

_CONFIG_INT_BOUNDS = {
    "entry_cost": (1, 10_000_000),
    "starting_points": (10, 100_000),
    "base_lives": (1, 50),
    "sell_refund_percent": (10, 100),
    "archer_cost": (1, 100_000),
    "cannon_cost": (1, 100_000),
}
_CONFIG_LIST_SPECS = {
    "wave_rewards": (3, 0, 10_000_000, False),
    "mage_tier_costs": (2, 1, 100_000, True),
    "army_tier_costs": (4, 1, 100_000, True),
}
_CONFIG_DATA_KEYS = frozenset({"enabled", *_CONFIG_INT_BOUNDS.keys(), *_CONFIG_LIST_SPECS.keys()})

_STAT_COUNTER_KEYS = (
    "total_in",
    "total_out",
    "rounds_started",
    "rounds_victory",
    "rounds_defeat",
    "rounds_abandoned",
    "rounds_expired",
    "total_topup",
    "total_withdraw",
)

MOB_SPECS = {
    "standard": {
        "type": "standard",
        "name": "Infantry",
        "hp": 65,
        "speed": 58,
        "armor": 0,
        "life_cost": 1,
    },
    "runner": {
        "type": "runner",
        "name": "Pelari Cepat",
        "hp": 42,
        "speed": 96,
        "armor": 0,
        "life_cost": 1,
    },
    "swarm": {
        "type": "swarm",
        "name": "Gerombolan",
        "hp": 36,
        "speed": 74,
        "armor": 0,
        "life_cost": 1,
    },
    "armored": {
        "type": "armored",
        "name": "Berzirah",
        "hp": 135,
        "speed": 46,
        "armor": 12,
        "life_cost": 1,
    },
    "heavy": {
        "type": "heavy",
        "name": "Golem Berat",
        "hp": 240,
        "speed": 38,
        "armor": 14,
        "life_cost": 1,
    },
    "boss": {
        "type": "boss",
        "name": "Panglima Besi",
        "hp": 780,
        "speed": 34,
        "armor": 16,
        "life_cost": 1,
    },
}

_WAVE_TEMPLATES = (
    {
        "wave_index": 1,
        "title": "Gelombang 1 — Penyerbu Awal",
        "groups": (
            {"mob_type": "standard", "count": 8, "spawn_interval_ms": 900, "start_delay_ms": 0},
            {"mob_type": "runner", "count": 6, "spawn_interval_ms": 700, "start_delay_ms": 4500},
        ),
    },
    {
        "wave_index": 2,
        "title": "Gelombang 2 — Gerombolan & Zirah",
        "groups": (
            {"mob_type": "swarm", "count": 12, "spawn_interval_ms": 480, "start_delay_ms": 0},
            {"mob_type": "armored", "count": 6, "spawn_interval_ms": 1250, "start_delay_ms": 3200},
        ),
    },
    {
        "wave_index": 3,
        "title": "Gelombang 3 — Serangan Boss",
        "groups": (
            {"mob_type": "heavy", "count": 6, "spawn_interval_ms": 1400, "start_delay_ms": 0},
            {"mob_type": "runner", "count": 6, "spawn_interval_ms": 750, "start_delay_ms": 3600},
            {"mob_type": "boss", "count": 1, "spawn_interval_ms": 0, "start_delay_ms": 8500},
        ),
    },
)

_MIN_DURATION_RATIO = 0.85
_LEAK_TRAVERSAL_RATIO = 0.6

_logger = logging.getLogger(__name__)


class TowerError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ═══════════════════════════════════════════════════════════════
# WAKTU & VALIDATOR DASAR
# ═══════════════════════════════════════════════════════════════

def _now_dt(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime):
        raise TowerError("Parameter waktu tidak valid.", 400)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _format_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_ts(raw: str) -> datetime:
    if type(raw) is not str or not raw.strip():
        raise work.WorkServiceError("Timestamp ronde Menara Taktis tidak valid.")
    text = raw.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise work.WorkServiceError("Timestamp ronde Menara Taktis rusak.") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _require_strict_int(
    value,
    field_name: str,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    if isinstance(value, bool) or isinstance(value, float) or type(value) is not int:
        raise TowerError(f"{field_name} harus berupa bilangan bulat murni.", 400)
    if min_val is not None and value < min_val:
        raise TowerError(f"{field_name} minimal {min_val}.", 400)
    if max_val is not None and value > max_val:
        raise TowerError(f"{field_name} maksimal {max_val}.", 400)
    return value


def _require_run_id(run_id) -> str:
    if type(run_id) is not str or not run_id.strip():
        raise TowerError("run_id tidak valid.", 400)
    return run_id.strip()


def _require_slot_id(slot_id) -> str:
    if type(slot_id) is not str or not slot_id.strip():
        raise TowerError("slot_id tidak valid.", 400)
    return slot_id.strip()


# ═══════════════════════════════════════════════════════════════
# SPESIFIKASI UNIT & GELOMBANG TERPUSAT
# ═══════════════════════════════════════════════════════════════

def _build_unit_specs(cfg: dict) -> dict:
    return {
        "archer": {
            "type": "archer",
            "name": "Pemanah",
            "role": "Ranged Cepat",
            "max_tier": 1,
            "tiers": [
                {
                    "tier": 1,
                    "cost": cfg["archer_cost"],
                    "range": 175,
                    "fire_interval_ms": 480,
                    "damage": 18,
                    "projectile_speed": 460,
                },
            ],
        },
        "mage": {
            "type": "mage",
            "name": "Penyihir",
            "role": "Magis & Slow",
            "max_tier": 2,
            "tiers": [
                {
                    "tier": 1,
                    "cost": cfg["mage_tier_costs"][0],
                    "range": 145,
                    "fire_interval_ms": 900,
                    "damage": 24,
                    "armor_pierce": 0.75,
                    "slow_ratio": 0.30,
                    "slow_duration_ms": 1800,
                    "projectile_speed": 360,
                },
                {
                    "tier": 2,
                    "cost": cfg["mage_tier_costs"][1],
                    "range": 165,
                    "fire_interval_ms": 780,
                    "damage": 38,
                    "armor_pierce": 1.0,
                    "slow_ratio": 0.45,
                    "slow_duration_ms": 2400,
                    "projectile_speed": 400,
                },
            ],
        },
        "cannon": {
            "type": "cannon",
            "name": "Meriam",
            "role": "Splash AoE",
            "max_tier": 1,
            "tiers": [
                {
                    "tier": 1,
                    "cost": cfg["cannon_cost"],
                    "range": 155,
                    "fire_interval_ms": 1450,
                    "damage": 46,
                    "splash_radius": 68,
                    "projectile_speed": 300,
                },
            ],
        },
        "army": {
            "type": "army",
            "name": "Army",
            "role": "Penghadang Jalur",
            "max_tier": 4,
            "soldier_count": 4,
            "tiers": [
                {
                    "tier": 1,
                    "cost": cfg["army_tier_costs"][0],
                    "soldier_count": 4,
                    "soldier_hp": 70,
                    "soldier_damage": 8,
                    "attack_interval_ms": 850,
                    "respawn_ms": 9000,
                    "rally_radius": 44,
                },
                {
                    "tier": 2,
                    "cost": cfg["army_tier_costs"][1],
                    "soldier_count": 4,
                    "soldier_hp": 105,
                    "soldier_damage": 12,
                    "attack_interval_ms": 780,
                    "respawn_ms": 8200,
                    "rally_radius": 48,
                },
                {
                    "tier": 3,
                    "cost": cfg["army_tier_costs"][2],
                    "soldier_count": 4,
                    "soldier_hp": 145,
                    "soldier_damage": 17,
                    "attack_interval_ms": 720,
                    "respawn_ms": 7400,
                    "rally_radius": 52,
                },
                {
                    "tier": 4,
                    "cost": cfg["army_tier_costs"][3],
                    "soldier_count": 4,
                    "soldier_hp": 195,
                    "soldier_damage": 23,
                    "attack_interval_ms": 660,
                    "respawn_ms": 6500,
                    "rally_radius": 56,
                },
            ],
        },
    }


def _build_wave_specs(cfg: dict) -> list[dict]:
    rewards = cfg["wave_rewards"]
    waves = []
    for idx, template in enumerate(_WAVE_TEMPLATES):
        groups = []
        total_mobs = 0
        spawn_span_ms = 0
        max_speed = 0
        has_boss = False
        for grp in template["groups"]:
            mob_type = grp["mob_type"]
            mob = MOB_SPECS[mob_type]
            count = grp["count"]
            interval_ms = grp["spawn_interval_ms"]
            start_delay_ms = grp["start_delay_ms"]
            total_mobs += count
            last_spawn_ms = start_delay_ms + max(0, count - 1) * interval_ms
            if last_spawn_ms > spawn_span_ms:
                spawn_span_ms = last_spawn_ms
            if mob["speed"] > max_speed:
                max_speed = mob["speed"]
            if mob_type == "boss":
                has_boss = True
            groups.append({
                "mob_type": mob_type,
                "name": mob["name"],
                "count": count,
                "spawn_interval_ms": interval_ms,
                "start_delay_ms": start_delay_ms,
                "hp": mob["hp"],
                "speed": mob["speed"],
                "armor": mob["armor"],
                "life_cost": mob["life_cost"],
            })
        min_duration_s = round((spawn_span_ms / 1000.0) * _MIN_DURATION_RATIO, 2)
        waves.append({
            "wave_index": template["wave_index"],
            "title": template["title"],
            "reward_coin": rewards[idx],
            "total_mobs": total_mobs,
            "spawn_span_ms": spawn_span_ms,
            "min_duration_s": min_duration_s,
            "max_speed": max_speed,
            "has_boss": has_boss,
            "groups": groups,
        })
    return waves


UNIT_SPECS = _build_unit_specs(_DEFAULT_CONFIG)
WAVE_SPECS = _build_wave_specs(_DEFAULT_CONFIG)


def _total_max_reward(cfg: dict) -> int:
    return sum(cfg["wave_rewards"])


def _unit_tier_cost(unit_specs: dict, unit_type: str, tier: int) -> int:
    spec = unit_specs.get(unit_type)
    if not isinstance(spec, dict):
        raise TowerError("unit_type tidak valid.", 400)
    tiers = spec.get("tiers", [])
    if tier < 1 or tier > len(tiers):
        raise TowerError(
            f"Tier untuk unit '{unit_type}' harus antara 1 dan {len(tiers)}.",
            400,
        )
    return int(tiers[tier - 1]["cost"])


# ═══════════════════════════════════════════════════════════════
# GENERATOR PETA PROSEDURAL DETERMINISTIK (960 x 540)
# ═══════════════════════════════════════════════════════════════

def _normalize_seed_int(map_seed) -> int:
    if isinstance(map_seed, bool):
        raise TowerError("map_seed tidak boleh berupa boolean.", 400)
    if type(map_seed) is int:
        return map_seed
    if type(map_seed) is str and map_seed.strip():
        digest = hashlib.sha256(map_seed.strip().encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big")
    raise TowerError("map_seed tidak valid.", 400)


def _polyline_length(pts: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(pts) - 1):
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        total += math.hypot(dx, dy)
    return total


def _closest_point_on_polyline(
    px: float,
    py: float,
    pts: list[tuple[float, float]],
) -> tuple[float, int, float, float]:
    best_dist = float("inf")
    best_seg = 0
    best_x = pts[0][0]
    best_y = pts[0][1]
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        dx = bx - ax
        dy = by - ay
        seg_len_sq = dx * dx + dy * dy
        if seg_len_sq == 0.0:
            t = 0.0
        else:
            t = ((px - ax) * dx + (py - ay) * dy) / seg_len_sq
            t = max(0.0, min(1.0, t))
        qx = ax + t * dx
        qy = ay + t * dy
        dist = math.hypot(px - qx, py - qy)
        if dist < best_dist:
            best_dist = dist
            best_seg = i
            best_x = qx
            best_y = qy
    return best_dist, best_seg, best_x, best_y


def _generate_path_points(rng: random.Random) -> list[tuple[float, float]]:
    bend_count = rng.choice((4, 5))
    go_up_first = rng.choice((True, False))

    y_start = float(rng.randint(190, 350))
    y_end = float(rng.randint(190, 350))

    # Bagi rentang horizontal menjadi kolom teratur agar jalur selalu S-curve tanpa berpotongan.
    usable_left = 110.0
    usable_right = float(MAP_WIDTH - 110)
    span = usable_right - usable_left
    step = span / bend_count

    pts: list[tuple[float, float]] = [(0.0, y_start)]
    prev_x = 0.0
    for i in range(bend_count):
        col_left = usable_left + i * step
        col_right = col_left + step
        is_up = go_up_first if (i % 2 == 0) else (not go_up_first)
        y_band = float(rng.randint(88, 170) if is_up else rng.randint(370, 452))

        entry_x = col_left + rng.uniform(0.05, 0.22) * step
        exit_x = col_right - rng.uniform(0.05, 0.22) * step
        entry_x = max(prev_x + 36.0, min(entry_x, float(MAP_WIDTH - 130)))
        exit_x = max(entry_x + 44.0, min(exit_x, float(MAP_WIDTH - 80)))

        pts.append((entry_x, pts[-1][1]))
        pts.append((entry_x, y_band))
        pts.append((exit_x, y_band))
        prev_x = exit_x

    pts.append((float(MAP_WIDTH), y_end))
    # Pastikan segmen akhir berbentuk L-turn rapi (bukan diagonal tajam).
    last_plateau_x = pts[-2][0]
    last_plateau_y = pts[-2][1]
    exit_turn_x = min(float(MAP_WIDTH - 52), last_plateau_x + max(24.0, (MAP_WIDTH - last_plateau_x) * 0.45))
    if exit_turn_x > last_plateau_x and abs(y_end - last_plateau_y) > 1.0:
        pts[-1] = (exit_turn_x, last_plateau_y)
        pts.append((exit_turn_x, y_end))
        pts.append((float(MAP_WIDTH), y_end))

    return pts


def _is_valid_slot(
    x: float,
    y: float,
    pts: list[tuple[float, float]],
    accepted: list[dict],
) -> dict | None:
    rx = round(x, 1)
    ry = round(y, 1)
    if not (SLOT_CANVAS_MARGIN <= rx <= MAP_WIDTH - SLOT_CANVAS_MARGIN):
        return None
    if not (SLOT_CANVAS_MARGIN <= ry <= MAP_HEIGHT - SLOT_CANVAS_MARGIN):
        return None
    dist, seg_idx, qx, qy = _closest_point_on_polyline(rx, ry, pts)
    if dist < MIN_SLOT_PATH_DIST or dist > MAX_SLOT_PATH_DIST:
        return None
    if not (NEAREST_PATH_X_MIN <= qx <= NEAREST_PATH_X_MAX):
        return None
    for other in accepted:
        if math.hypot(rx - other["x"], ry - other["y"]) < MIN_SLOT_SEPARATION:
            return None
    return {
        "x": rx,
        "y": ry,
        "nearest_path_index": seg_idx,
        "nearest_path_x": round(qx, 1),
        "nearest_path_y": round(qy, 1),
    }


def generate_tower_map(map_seed) -> dict:
    """Bangkitkan peta Tower Defense deterministik pada ruang koordinat logis 960x540."""
    seed_int = _normalize_seed_int(map_seed)
    rng = random.Random(seed_int)

    pts = [(round(x, 1), round(y, 1)) for x, y in _generate_path_points(rng)]
    path_length = _polyline_length(pts)
    attempts = 0
    while path_length < MIN_PATH_LENGTH and attempts < 8:
        pts = [(round(x, 1), round(y, 1)) for x, y in _generate_path_points(rng)]
        path_length = _polyline_length(pts)
        attempts += 1

    target_slots = rng.randint(6, MAX_SLOTS)
    candidates: list[tuple[float, float]] = []

    # 1. Kandidat strategis dekat titik tengah segmen (offset tegak lurus).
    for i in range(len(pts) - 1):
        ax, ay = pts[i]
        bx, by = pts[i + 1]
        dx = bx - ax
        dy = by - ay
        seg_len = math.hypot(dx, dy)
        if seg_len < 40.0:
            continue
        nx = -dy / seg_len
        ny = dx / seg_len
        for frac in (0.35, 0.5, 0.65):
            mx = ax + dx * frac
            my = ay + dy * frac
            offset = rng.uniform(74.0, 92.0)
            candidates.append((mx + nx * offset, my + ny * offset))
            candidates.append((mx - nx * offset, my - ny * offset))

    # 2. Kandidat dekat sudut tikungan.
    for i in range(1, len(pts) - 1):
        vx, vy = pts[i]
        for angle_deg in (45, 135, 225, 315):
            rad = math.radians(angle_deg)
            dist = rng.uniform(78.0, 98.0)
            candidates.append((vx + math.cos(rad) * dist, vy + math.sin(rad) * dist))

    rng.shuffle(candidates)
    accepted: list[dict] = []
    for cx, cy in candidates:
        if len(accepted) >= target_slots:
            break
        slot = _is_valid_slot(cx, cy, pts, accepted)
        if slot is not None:
            accepted.append(slot)

    # 3. Fallback scan grid deterministik agar selalu mencapai minimal 5 slot.
    if len(accepted) < MIN_SLOTS:
        grid: list[tuple[float, float]] = []
        y_val = 52.0
        while y_val <= MAP_HEIGHT - 52.0:
            x_val = 52.0
            while x_val <= MAP_WIDTH - 52.0:
                grid.append((x_val, y_val))
                x_val += 24.0
            y_val += 24.0
        rng.shuffle(grid)
        for gx, gy in grid:
            if len(accepted) >= MIN_SLOTS:
                break
            slot = _is_valid_slot(gx, gy, pts, accepted)
            if slot is not None:
                accepted.append(slot)

    accepted.sort(key=lambda s: (s["x"], s["y"]))
    slots = [
        {"slot_id": f"slot_{idx}", **entry}
        for idx, entry in enumerate(accepted[:MAX_SLOTS], start=1)
    ]

    return {
        "map_seed": map_seed,
        "width": MAP_WIDTH,
        "height": MAP_HEIGHT,
        "path_width": PATH_WIDTH,
        "slot_radius": SLOT_RADIUS,
        "path_length": round(path_length, 1),
        "path_points": [{"x": round(x, 1), "y": round(y, 1)} for x, y in pts],
        "slots": slots,
    }


# ═══════════════════════════════════════════════════════════════
# KONFIGURASI & STORAGE HELPERS
# ═══════════════════════════════════════════════════════════════

def _validate_config(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise TowerError("Konfigurasi Menara Taktis harus berupa objek.", 400)
    unknown = set(raw.keys()) - _CONFIG_DATA_KEYS - {"revision"}
    if unknown:
        raise TowerError(
            f"Field konfigurasi tidak dikenal: {', '.join(sorted(unknown))}.",
            400,
        )
    missing = _CONFIG_DATA_KEYS - set(raw.keys())
    if missing:
        raise TowerError(
            f"Field konfigurasi wajib hilang: {', '.join(sorted(missing))}.",
            400,
        )
    enabled = raw["enabled"]
    if type(enabled) is not bool:
        raise TowerError("enabled harus berupa boolean.", 400)

    cleaned: dict = {"enabled": enabled}
    for key, (low, high) in _CONFIG_INT_BOUNDS.items():
        cleaned[key] = _require_strict_int(raw[key], key, min_val=low, max_val=high)

    for key, (length, low, high, non_decreasing) in _CONFIG_LIST_SPECS.items():
        val = raw[key]
        if not isinstance(val, list) or len(val) != length:
            raise TowerError(f"{key} harus berupa array dengan tepat {length} bilangan bulat.", 400)
        items = [
            _require_strict_int(item, f"{key}[{idx}]", min_val=low, max_val=high)
            for idx, item in enumerate(val)
        ]
        if non_decreasing:
            for idx in range(len(items) - 1):
                if items[idx] > items[idx + 1]:
                    raise TowerError(
                        f"{key} harus tidak menurun ({key}[{idx}] <= {key}[{idx + 1}]).",
                        400,
                    )
        cleaned[key] = items
    return cleaned


def _config(store: dict) -> dict:
    raw = store.get("tower_config")
    if raw is None:
        return copy.deepcopy(_DEFAULT_CONFIG)
    try:
        if not isinstance(raw, dict):
            raise TowerError("Format konfigurasi tidak valid.")
        revision = raw.get("revision", 0)
        if isinstance(revision, bool) or type(revision) is not int or revision < 0:
            raise TowerError("Revisi tidak valid.")
        merged = {
            key: copy.deepcopy(raw[key]) if key in raw else copy.deepcopy(_DEFAULT_CONFIG[key])
            for key in _CONFIG_DATA_KEYS
        }
        validated = _validate_config(merged)
        return {**validated, "revision": revision}
    except TowerError as exc:
        raise work.WorkServiceError("Konfigurasi Menara Taktis sementara tidak tersedia.") from exc


def _tower_pool_balance(store: dict) -> int:
    value = store.get("tower_pool_balance", 0)
    if isinstance(value, bool) or type(value) is not int or value < 0:
        raise work.WorkServiceError("Saldo kas Menara Taktis sementara tidak tersedia.")
    return value


def _tower_pool_stats(store: dict) -> dict:
    raw = store.get("tower_pool_stats", {})
    if not isinstance(raw, dict):
        raise work.WorkServiceError("Statistik kas Menara Taktis sementara tidak tersedia.")
    stats = {}
    for key in _STAT_COUNTER_KEYS:
        val = raw.get(key, 0)
        if isinstance(val, bool) or type(val) is not int or val < 0:
            raise work.WorkServiceError("Statistik kas Menara Taktis sementara tidak tersedia.")
        stats[key] = val
    stats["net"] = stats["total_in"] - stats["total_out"]
    return stats


def _raw_stats_for_write(store: dict) -> dict:
    return copy.deepcopy(_tower_pool_stats(store))


def _active_runs(store: dict) -> dict:
    runs = store.setdefault("tower_active_runs", {})
    if not isinstance(runs, dict):
        raise work.WorkServiceError("Data ronde aktif Menara Taktis tidak valid.")
    return runs


def _closed_runs(store: dict) -> dict:
    closed = store.setdefault("tower_recent_closed_runs", {})
    if not isinstance(closed, dict):
        raise work.WorkServiceError("Data riwayat ronde Menara Taktis tidak valid.")
    return closed


def _record_closed_run(store: dict, run_id: str, status: str) -> None:
    closed = _closed_runs(store)
    closed[run_id] = status
    while len(closed) > _CLOSED_RUNS_LIMIT:
        del closed[next(iter(closed))]


def _remaining_reservation(run: dict) -> int:
    return max(0, run["total_max_reward"] - run["paid_partial_reward"])


def _reserved_pool(store: dict) -> int:
    runs = store.get("tower_active_runs", {})
    if not isinstance(runs, dict):
        raise work.WorkServiceError("Data ronde aktif Menara Taktis tidak valid.")
    return sum(_remaining_reservation(run) for run in runs.values() if isinstance(run, dict))


def _find_user_active_run(store: dict, username: str) -> tuple[str | None, dict | None]:
    runs = store.get("tower_active_runs", {})
    if not isinstance(runs, dict):
        raise work.WorkServiceError("Data ronde aktif Menara Taktis tidak valid.")
    for run_id, run in runs.items():
        if isinstance(run, dict) and run.get("worker") == username:
            return run_id, run
    return None, None


def _public_config_fields(cfg: dict) -> dict:
    return {
        "enabled": cfg["enabled"],
        "entry_cost": cfg["entry_cost"],
        "starting_points": cfg["starting_points"],
        "base_lives": cfg["base_lives"],
        "sell_refund_percent": cfg["sell_refund_percent"],
        "wave_rewards": list(cfg["wave_rewards"]),
        "total_max_reward": _total_max_reward(cfg),
        "archer_cost": cfg["archer_cost"],
        "mage_tier_costs": list(cfg["mage_tier_costs"]),
        "cannon_cost": cfg["cannon_cost"],
        "army_tier_costs": list(cfg["army_tier_costs"]),
        "unit_specs": _build_unit_specs(cfg),
        "wave_specs": _build_wave_specs(cfg),
    }


def _public_run(run: dict | None) -> dict | None:
    if run is None:
        return None
    return {
        "run_id": run["run_id"],
        "status": run["status"],
        "map_seed": run["map_seed"],
        "map_data": copy.deepcopy(run["map_data"]),
        "entry_cost": run["entry_cost"],
        "starting_points": run["starting_points"],
        "base_lives": run["base_lives"],
        "sell_refund_percent": run["sell_refund_percent"],
        "wave_rewards": list(run["wave_rewards"]),
        "total_max_reward": run["total_max_reward"],
        "unit_specs": copy.deepcopy(run["unit_specs"]),
        "wave_specs": copy.deepcopy(run["wave_specs"]),
        "current_wave": run["current_wave"],
        "cleared_waves": run["cleared_waves"],
        "game_points": run["game_points"],
        "lives_remaining": run["lives_remaining"],
        "placements": copy.deepcopy(run["placements"]),
        "wave_payouts": copy.deepcopy(run["wave_payouts"]),
        "paid_partial_reward": run["paid_partial_reward"],
        "remaining_reservation": _remaining_reservation(run),
        "had_unit_in_wave": bool(run.get("had_unit_in_wave", False)),
        "wave_started_at": run.get("wave_started_at"),
        "last_action_at": run["last_action_at"],
        "expires_at": run["expires_at"],
    }


def _main_pool_balance_readonly() -> int | None:
    try:
        data_dir = os.path.dirname(work.WORK_PROFILES_PATH)
        return work_coin_pool.get_pool_status(data_folder=data_dir)["balance_coin"]
    except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError, ValueError) as exc:
        _logger.warning("Saldo kas utama /work gagal dibaca (%s).", type(exc).__name__)
        return None


def _commit(store: dict) -> None:
    write_json_atomic(work.WORK_PROFILES_PATH, store)
    try:
        lines = (
            json.dumps(entry, ensure_ascii=False)
            for entry in reversed(store["audit_log"])
            if isinstance(entry, dict) and entry.get("category") in AUDIT_CATEGORIES
        )
        audit_path = Path(work.WORK_PROFILES_PATH).with_name(AUDIT_NAME)
        write_text_atomic(str(audit_path), "".join(line + "\n" for line in lines))
    except OSError:
        _logger.warning("Ekspor JSONL Menara Taktis akan diperbarui pada transaksi berikutnya.", exc_info=True)


# ═══════════════════════════════════════════════════════════════
# PEMBERSIHAN RONDE KEDALUWARSA (TTL 900 DETIK)
# ═══════════════════════════════════════════════════════════════

def _expire_stale_runs_unlocked(store: dict, *, now: datetime | None = None) -> list[dict]:
    runs = store.get("tower_active_runs")
    if not isinstance(runs, dict) or not runs:
        return []
    now_dt = _now_dt(now)
    expired_ids = []
    for run_id, run in runs.items():
        if not isinstance(run, dict):
            continue
        last_action = _parse_ts(run["last_action_at"])
        if (now_dt - last_action).total_seconds() >= RUN_TTL_SECONDS:
            expired_ids.append(run_id)
    if not expired_ids:
        return []

    pool_balance = _tower_pool_balance(store)
    stats = _raw_stats_for_write(store)
    expired_records = []
    for run_id in expired_ids:
        run = runs.pop(run_id)
        released = _remaining_reservation(run)
        _record_closed_run(store, run_id, "expired")
        stats["rounds_expired"] += 1
        work._append_audit(store, {
            "category": "WORK_TOWER_EXPIRE",
            "title": "Ronde Menara Taktis kedaluwarsa",
            "run_id": run_id,
            "worker": run["worker"],
            "previous_status": run["status"],
            "cleared_waves": run["cleared_waves"],
            "paid_partial_reward": run["paid_partial_reward"],
            "released_reservation_coin": released,
            "tower_pool_before_coin": pool_balance,
            "tower_pool_after_coin": pool_balance,
            "tower_pool_delta_coin": 0,
        })
        expired_records.append(run)
    store["tower_pool_stats"] = stats
    return expired_records


def cleanup_expired_runs(*, now: datetime | None = None) -> int:
    """Bersihkan ronde aktif yang melewati TTL 15 menit dan lepas sisa reservasinya."""
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        expired = _expire_stale_runs_unlocked(store, now=now)
        if expired:
            _commit(store)
        return len(expired)


# ═══════════════════════════════════════════════════════════════
# OTORISASI & STATE PAYLOAD
# ═══════════════════════════════════════════════════════════════

def _authorize(token: str, store: dict, required_role: str) -> dict:
    role, info, error = work._resolve_session_unlocked(token, store, read_only=True)
    if not info:
        raise TowerError(error or "Sesi Work Hub tidak valid. Silakan masuk kembali.", 401)
    if role != required_role:
        message = (
            "Akses khusus Admin Work Hub."
            if required_role == "work_admin"
            else "Menara Taktis khusus pekerja Work Hub."
        )
        raise TowerError(message, 403)
    return info


def resolve_session_role(token: str) -> tuple[str, dict]:
    """Validasi sesi read-only untuk endpoint gabungan GET /state."""
    work._ensure_work_portal_available()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        role, info, error = work._resolve_session_unlocked(token, store, read_only=True)
        if not info or role not in ("worker", "work_admin"):
            raise TowerError(error or "Sesi Work Hub tidak valid. Silakan masuk kembali.", 401)
        return role, info


def authorize_session(token: str, *, admin: bool = False) -> dict:
    """Validasi sesi dan role secara read-only (digunakan sebelum cek Origin/CSRF)."""
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        return _authorize(token, store, "work_admin" if admin else "worker")


def _admin_state_payload(
    store: dict,
    config: dict,
    *,
    actor_username: str | None = None,
    main_pool_balance: int | None = None,
) -> dict:
    pool_balance = _tower_pool_balance(store)
    reserved = _reserved_pool(store)
    available = pool_balance - reserved
    if main_pool_balance is None:
        main_pool_balance = _main_pool_balance_readonly()
    total_max = _total_max_reward(config)
    max_active_payout = total_max if config["enabled"] else 0

    own_balance = 0
    own_run = None
    if actor_username:
        prof = store.get("profiles", {}).get(actor_username)
        if isinstance(prof, dict) and type(prof.get("celeste_coin")) is int:
            own_balance = prof["celeste_coin"]
        _, own_run = _find_user_active_run(store, actor_username)

    runs = store.get("tower_active_runs", {})
    return {
        **_public_config_fields(config),
        "pool_ready": bool(config["enabled"] and available >= total_max),
        "revision": config["revision"],
        "balance_coin": own_balance,
        "active_run": _public_run(own_run),
        "tower_pool_balance": pool_balance,
        "reserved_pool": reserved,
        "available_pool": available,
        "main_pool_balance": main_pool_balance,
        "max_active_payout": max_active_payout,
        "pool_low": available < max_active_payout,
        "pool_stats": _tower_pool_stats(store),
        "active_runs_count": len(runs) if isinstance(runs, dict) else 0,
    }


def get_state(token: str, *, admin: bool = False, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    if not admin:
        work._ensure_worker_bank_gateway()
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "work_admin" if admin else "worker")
        expired = _expire_stale_runs_unlocked(store, now=now)
        if expired:
            _commit(store)
        config = _config(store)
        if admin:
            return _admin_state_payload(store, config, actor_username=info["username"])

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        pool_balance = _tower_pool_balance(store)
        available = pool_balance - _reserved_pool(store)
        total_max = _total_max_reward(config)
        _, own_run = _find_user_active_run(store, info["bank_username"])
        return {
            **_public_config_fields(config),
            "pool_ready": bool(config["enabled"] and available >= total_max),
            "balance_coin": profile["celeste_coin"],
            "active_run": _public_run(own_run),
        }


# ═══════════════════════════════════════════════════════════════
# KONFIGURASI ADMIN
# ═══════════════════════════════════════════════════════════════

def update_config(token: str, data: dict) -> dict:
    work._ensure_work_portal_available()
    if not isinstance(data, dict):
        raise TowerError("Payload konfigurasi tidak valid.", 400)
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        admin = _authorize(token, store, "work_admin")
        current = _config(store)

        if "revision" in data and data["revision"] is not None:
            revision = data["revision"]
            if isinstance(revision, bool) or type(revision) is not int:
                raise TowerError("revision harus berupa bilangan bulat.", 400)
            if revision != current["revision"]:
                raise TowerError("Pengaturan telah berubah. Muat ulang sebelum menyimpan.", 409)

        unknown = set(data.keys()) - _CONFIG_DATA_KEYS - {"revision"}
        if unknown:
            raise TowerError(
                f"Field konfigurasi tidak dikenal: {', '.join(sorted(unknown))}.",
                400,
            )

        merged = {
            key: copy.deepcopy(data[key]) if key in data else copy.deepcopy(current[key])
            for key in _CONFIG_DATA_KEYS
        }
        validated = _validate_config(merged)
        updated = {**validated, "revision": current["revision"]}
        if updated == current:
            return _admin_state_payload(store, current, actor_username=admin["username"])

        updated["revision"] += 1
        store["tower_config"] = updated
        pool_balance = _tower_pool_balance(store)
        work._append_audit(store, {
            "category": "WORK_TOWER_CONFIG",
            "title": "Pengaturan Menara Taktis diubah",
            "admin_username": admin["username"],
            "before": current,
            "after": updated,
            "tower_pool_before_coin": pool_balance,
            "tower_pool_after_coin": pool_balance,
            "tower_pool_delta_coin": 0,
        })
        _commit(store)
        return _admin_state_payload(store, updated, actor_username=admin["username"])


# ═══════════════════════════════════════════════════════════════
# ALUR RONDE SERVER-AUTHORITATIVE
# ═══════════════════════════════════════════════════════════════

def _lookup_owned_active_run(store: dict, run_id: str, username: str, expired_records: list[dict]) -> dict:
    runs = _active_runs(store)
    run = runs.get(run_id)
    if run is None:
        if any(item.get("run_id") == run_id for item in expired_records):
            _commit(store)
            raise TowerError("Ronde Menara Taktis telah kedaluwarsa.", 409)
        closed_status = _closed_runs(store).get(run_id)
        if closed_status is not None:
            if expired_records:
                _commit(store)
            raise TowerError(f"Ronde Menara Taktis sudah ditutup ({closed_status}).", 409)
        if expired_records:
            _commit(store)
        raise TowerError("Ronde Menara Taktis tidak ditemukan.", 404)
    if run.get("worker") != username:
        if expired_records:
            _commit(store)
        raise TowerError("Ronde ini bukan milik akun Anda.", 403)
    return run


def start(token: str, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    now_dt = _now_dt(now)
    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)

        config = _config(store)
        if not config["enabled"]:
            if expired:
                _commit(store)
            raise TowerError("Menara Taktis sedang dinonaktifkan.", 422)

        username = info["bank_username"]
        existing_id, _ = _find_user_active_run(store, username)
        if existing_id is not None:
            if expired:
                _commit(store)
            raise TowerError("Selesaikan atau batalkan ronde Menara Taktis yang masih aktif.", 409)

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        entry_cost = config["entry_cost"]
        total_max = _total_max_reward(config)
        pool_before = _tower_pool_balance(store)
        reserved_before = _reserved_pool(store)
        available_before = pool_before - reserved_before

        if profile["celeste_coin"] < entry_cost:
            if expired:
                _commit(store)
            raise TowerError("Saldo Celeste Coin tidak cukup.", 409)
        if available_before < total_max:
            if expired:
                _commit(store)
            raise TowerError(TOWER_POOL_INSUFFICIENT_MSG, 409)

        user_before = profile["celeste_coin"]
        user_after = user_before - entry_cost
        pool_after = pool_before + entry_cost
        profile["celeste_coin"] = user_after
        store["tower_pool_balance"] = pool_after

        stats = _raw_stats_for_write(store)
        stats["total_in"] += entry_cost
        stats["net"] = stats["total_in"] - stats["total_out"]
        stats["rounds_started"] += 1
        store["tower_pool_stats"] = stats

        run_id = secrets.token_hex(16)
        map_seed = secrets.randbits(31)
        map_data = generate_tower_map(map_seed)
        now_iso = _format_ts(now_dt)
        expires_iso = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))
        run = {
            "run_id": run_id,
            "worker": username,
            "status": "prep",
            "map_seed": map_seed,
            "map_data": map_data,
            "entry_cost": entry_cost,
            "starting_points": config["starting_points"],
            "base_lives": config["base_lives"],
            "sell_refund_percent": config["sell_refund_percent"],
            "wave_rewards": list(config["wave_rewards"]),
            "total_max_reward": total_max,
            "unit_specs": _build_unit_specs(config),
            "wave_specs": _build_wave_specs(config),
            "current_wave": 1,
            "cleared_waves": 0,
            "game_points": config["starting_points"],
            "lives_remaining": config["base_lives"],
            "placements": {},
            "wave_payouts": [],
            "paid_partial_reward": 0,
            "had_unit_in_wave": False,
            "units_placed_count": 0,
            "units_sold_count": 0,
            "wave_started_at": None,
            "last_action_at": now_iso,
            "expires_at": expires_iso,
        }
        _active_runs(store)[run_id] = run

        work._record_activity_unlocked(
            store, profile, "WORK_TOWER_START",
            "Menara Taktis — Ronde Dimulai", -entry_cost, 0,
            run_id=run_id,
            map_seed=map_seed,
            entry_cost=entry_cost,
            reserved_reward_coin=total_max,
            balance_before_coin=user_before,
            balance_after_coin=user_after,
            tower_pool_before_coin=pool_before,
            tower_pool_after_coin=pool_after,
            tower_pool_delta_coin=entry_cost,
        )
        _commit(store)
        return {
            **_public_run(run),
            "balance_coin": user_after,
        }


def place_unit(
    token: str,
    run_id: str,
    slot_id: str,
    unit_type: str,
    tier: int = 1,
    *,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    clean_slot_id = _require_slot_id(slot_id)
    if type(unit_type) is not str or unit_type not in UNIT_TYPES:
        raise TowerError("unit_type harus salah satu dari archer, mage, cannon, atau army.", 400)
    clean_tier = _require_strict_int(tier, "tier", min_val=1)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] not in ACTIVE_STATUSES:
            if expired:
                _commit(store)
            raise TowerError("Ronde Menara Taktis tidak sedang aktif.", 409)

        valid_slots = {slot["slot_id"] for slot in run["map_data"]["slots"]}
        if clean_slot_id not in valid_slots:
            if expired:
                _commit(store)
            raise TowerError("slot_id tidak valid pada peta ronde ini.", 400)

        if clean_slot_id in run["placements"]:
            if expired:
                _commit(store)
            raise TowerError("Slot tersebut sudah terisi unit.", 409)

        try:
            cost = _unit_tier_cost(run["unit_specs"], unit_type, clean_tier)
        except TowerError:
            if expired:
                _commit(store)
            raise

        if run["game_points"] < cost:
            if expired:
                _commit(store)
            raise TowerError("Poin Game tidak mencukupi untuk menempatkan unit ini.", 409)

        now_iso = _format_ts(now_dt)
        placement = {
            "slot_id": clean_slot_id,
            "unit_type": unit_type,
            "tier": clean_tier,
            "purchase_cost": cost,
            "placed_wave": run["current_wave"],
        }
        run["game_points"] -= cost
        run["placements"][clean_slot_id] = placement
        run["units_placed_count"] = int(run.get("units_placed_count", 0)) + 1
        if run["status"] == "wave":
            run["had_unit_in_wave"] = True
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        _commit(store)
        return {
            **_public_run(run),
            "placed_unit": copy.deepcopy(placement),
            "cost_points": cost,
            "balance_coin": profile["celeste_coin"],
        }


def sell_unit(
    token: str,
    run_id: str,
    slot_id: str,
    *,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    clean_slot_id = _require_slot_id(slot_id)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] not in ACTIVE_STATUSES:
            if expired:
                _commit(store)
            raise TowerError("Ronde Menara Taktis tidak sedang aktif.", 409)

        valid_slots = {slot["slot_id"] for slot in run["map_data"]["slots"]}
        if clean_slot_id not in valid_slots:
            if expired:
                _commit(store)
            raise TowerError("slot_id tidak valid pada peta ronde ini.", 400)

        if clean_slot_id not in run["placements"]:
            if expired:
                _commit(store)
            raise TowerError("Slot tersebut kosong.", 409)

        placed = run["placements"].pop(clean_slot_id)
        refund = (int(placed["purchase_cost"]) * int(run["sell_refund_percent"])) // 100
        now_iso = _format_ts(now_dt)
        run["game_points"] += refund
        run["units_sold_count"] = int(run.get("units_sold_count", 0)) + 1
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        _commit(store)
        return {
            **_public_run(run),
            "sold_unit": copy.deepcopy(placed),
            "refund_points": refund,
            "balance_coin": profile["celeste_coin"],
        }


def start_wave(
    token: str,
    run_id: str,
    wave_index: int,
    *,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    idx = _require_strict_int(wave_index, "wave_index", min_val=1, max_val=WAVE_COUNT)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] != "prep":
            if expired:
                _commit(store)
            raise TowerError("Gelombang hanya dapat dimulai dari fase persiapan.", 409)

        expected = run["cleared_waves"] + 1
        if idx != expected:
            if expired:
                _commit(store)
            raise TowerError(f"Urutan gelombang tidak valid (harus gelombang {expected}).", 409)

        now_iso = _format_ts(now_dt)
        run["status"] = "wave"
        run["current_wave"] = idx
        run["wave_started_at"] = now_iso
        run["had_unit_in_wave"] = bool(run["placements"])
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        _commit(store)
        return {
            **_public_run(run),
            "balance_coin": profile["celeste_coin"],
        }


def wave_clear(
    token: str,
    run_id: str,
    wave_index: int,
    telemetry: dict,
    *,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    idx = _require_strict_int(wave_index, "wave_index", min_val=1, max_val=WAVE_COUNT)
    if not isinstance(telemetry, dict):
        raise TowerError("Telemetri gelombang wajib berupa objek.", 400)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] != "wave":
            if expired:
                _commit(store)
            raise TowerError("Ronde tidak sedang berada pada fase gelombang.", 409)

        expected = run["cleared_waves"] + 1
        if idx != expected:
            if expired:
                _commit(store)
            raise TowerError(f"Urutan gelombang tidak valid (harus gelombang {expected}).", 409)

        wave_spec = run["wave_specs"][idx - 1]
        total_mobs = int(wave_spec["total_mobs"])

        try:
            mobs_killed = _require_strict_int(telemetry.get("mobs_killed"), "mobs_killed", min_val=0)
            mobs_leaked = _require_strict_int(telemetry.get("mobs_leaked"), "mobs_leaked", min_val=0)
            if mobs_killed + mobs_leaked != total_mobs:
                raise TowerError(
                    f"mobs_killed + mobs_leaked ({mobs_killed + mobs_leaked}) "
                    f"harus sama dengan total mob gelombang ({total_mobs}).",
                    400,
                )
            if mobs_leaked >= run["lives_remaining"]:
                raise TowerError(
                    "Jumlah mob bocor menghabiskan nyawa. Tutup ronde melalui finish('defeat').",
                    400,
                )
            if mobs_killed > 0 and not run.get("had_unit_in_wave", False):
                raise TowerError(
                    "Tidak dapat membunuh mob tanpa unit terpasang selama gelombang.",
                    400,
                )
        except TowerError:
            if expired:
                _commit(store)
            raise

        wave_started_at = run.get("wave_started_at")
        if not wave_started_at:
            if expired:
                _commit(store)
            raise work.WorkServiceError("Waktu mulai gelombang tidak tersedia.")

        elapsed_s = (now_dt - _parse_ts(wave_started_at)).total_seconds()
        base_min_s = float(wave_spec["min_duration_s"])
        if mobs_killed == 0:
            path_length = float(run["map_data"]["path_length"])
            max_speed = max(1.0, float(wave_spec["max_speed"]))
            min_s = max(base_min_s, round(base_min_s + (path_length / max_speed) * _LEAK_TRAVERSAL_RATIO, 2))
        else:
            min_s = base_min_s
        if elapsed_s < min_s:
            if expired:
                _commit(store)
            raise TowerError("Klaim gelombang terlalu cepat.", 400)

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        reward = int(run["wave_rewards"][idx - 1])
        pool_before = _tower_pool_balance(store)
        if pool_before < reward:
            if expired:
                _commit(store)
            raise work.WorkServiceError("Saldo kas Menara Taktis tidak mencukupi untuk hadiah gelombang.")

        user_before = profile["celeste_coin"]
        user_after = user_before + reward
        pool_after = pool_before - reward
        profile["celeste_coin"] = user_after
        store["tower_pool_balance"] = pool_after

        stats = _raw_stats_for_write(store)
        stats["total_out"] += reward
        stats["net"] = stats["total_in"] - stats["total_out"]

        now_iso = _format_ts(now_dt)
        run["lives_remaining"] -= mobs_leaked
        run["paid_partial_reward"] += reward
        run["cleared_waves"] += 1
        payout_record = {
            "wave_index": idx,
            "reward_coin": reward,
            "mobs_killed": mobs_killed,
            "mobs_leaked": mobs_leaked,
            "lives_after": run["lives_remaining"],
        }
        run["wave_payouts"].append(payout_record)
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        work._record_activity_unlocked(
            store, profile, "WORK_TOWER_WAVE_CLEAR",
            f"Menara Taktis — Gelombang {idx} lulus", reward, 0,
            run_id=clean_run_id,
            wave_index=idx,
            wave_reward_coin=reward,
            mobs_killed=mobs_killed,
            mobs_leaked=mobs_leaked,
            lives_remaining=run["lives_remaining"],
            placements_count=len(run["placements"]),
            units_placed_count=int(run.get("units_placed_count", 0)),
            units_sold_count=int(run.get("units_sold_count", 0)),
            had_unit_in_wave=bool(run.get("had_unit_in_wave", False)),
            elapsed_seconds=round(elapsed_s, 3),
            balance_before_coin=user_before,
            balance_after_coin=user_after,
            tower_pool_before_coin=pool_before,
            tower_pool_after_coin=pool_after,
            tower_pool_delta_coin=-reward,
        )

        if run["cleared_waves"] < WAVE_COUNT:
            run["status"] = "prep"
            run["current_wave"] = run["cleared_waves"] + 1
            run["wave_started_at"] = None
            run["had_unit_in_wave"] = False
            store["tower_pool_stats"] = stats
            _commit(store)
            return {
                **_public_run(run),
                "wave_reward_coin": reward,
                "next_phase": "prep",
                "balance_coin": user_after,
            }

        # Gelombang 3 lulus -> tutup ronde langsung sebagai victory.
        released = _remaining_reservation(run)
        total_reward = run["paid_partial_reward"]
        entry_cost = run["entry_cost"]
        net_coin = total_reward - entry_cost
        stats["rounds_victory"] += 1
        store["tower_pool_stats"] = stats

        _active_runs(store).pop(clean_run_id, None)
        _record_closed_run(store, clean_run_id, "victory")
        work._append_audit(store, {
            "category": "WORK_TOWER_FINISH",
            "title": "Menara Taktis — Menang",
            "run_id": clean_run_id,
            "worker": run["worker"],
            "outcome": "victory",
            "previous_status": "wave",
            "cleared_waves": run["cleared_waves"],
            "lives_remaining": run["lives_remaining"],
            "placements_count": len(run["placements"]),
            "units_placed_count": int(run.get("units_placed_count", 0)),
            "units_sold_count": int(run.get("units_sold_count", 0)),
            "wave_payouts": copy.deepcopy(run["wave_payouts"]),
            "paid_partial_reward": total_reward,
            "total_reward_coin": total_reward,
            "entry_cost": entry_cost,
            "net_coin": net_coin,
            "released_reservation_coin": released,
            "balance_before_coin": user_after,
            "balance_after_coin": user_after,
            "tower_pool_before_coin": pool_after,
            "tower_pool_after_coin": pool_after,
            "tower_pool_delta_coin": 0,
        })
        _commit(store)
        return {
            "run_id": clean_run_id,
            "status": "victory",
            "outcome": "victory",
            "next_phase": "victory",
            "cleared_waves": run["cleared_waves"],
            "lives_remaining": run["lives_remaining"],
            "wave_reward_coin": reward,
            "wave_payouts": copy.deepcopy(run["wave_payouts"]),
            "paid_partial_reward": total_reward,
            "total_reward": total_reward,
            "total_reward_coin": total_reward,
            "entry_cost": entry_cost,
            "net_coin": net_coin,
            "released_reservation_coin": released,
            "balance_coin": user_after,
        }


def finish(
    token: str,
    run_id: str,
    outcome: str,
    *,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    if type(outcome) is not str or outcome not in FINISH_OUTCOMES:
        raise TowerError("outcome harus 'defeat' atau 'abandoned'.", 400)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        if run["status"] not in ACTIVE_STATUSES:
            if expired:
                _commit(store)
            raise TowerError("Ronde Menara Taktis tidak sedang aktif.", 409)

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        pool_balance = _tower_pool_balance(store)
        user_balance = profile["celeste_coin"]
        released = _remaining_reservation(run)
        total_reward = run["paid_partial_reward"]
        entry_cost = run["entry_cost"]
        net_coin = total_reward - entry_cost

        stats = _raw_stats_for_write(store)
        stats["rounds_defeat" if outcome == "defeat" else "rounds_abandoned"] += 1
        store["tower_pool_stats"] = stats

        title = (
            "Menara Taktis — Kalah"
            if outcome == "defeat"
            else "Menara Taktis — Dibatalkan"
        )
        _active_runs(store).pop(clean_run_id, None)
        _record_closed_run(store, clean_run_id, outcome)
        work._record_activity_unlocked(
            store, profile, "WORK_TOWER_FINISH", title, 0, 0,
            run_id=clean_run_id,
            outcome=outcome,
            previous_status=run["status"],
            cleared_waves=run["cleared_waves"],
            lives_remaining=run["lives_remaining"],
            placements_count=len(run["placements"]),
            units_placed_count=int(run.get("units_placed_count", 0)),
            units_sold_count=int(run.get("units_sold_count", 0)),
            wave_payouts=copy.deepcopy(run["wave_payouts"]),
            paid_partial_reward=total_reward,
            total_reward_coin=total_reward,
            entry_cost=entry_cost,
            round_net_coin=net_coin,
            released_reservation_coin=released,
            balance_before_coin=user_balance,
            balance_after_coin=user_balance,
            tower_pool_before_coin=pool_balance,
            tower_pool_after_coin=pool_balance,
            tower_pool_delta_coin=0,
        )
        _commit(store)
        return {
            "run_id": clean_run_id,
            "status": outcome,
            "outcome": outcome,
            "cleared_waves": run["cleared_waves"],
            "lives_remaining": run["lives_remaining"],
            "wave_payouts": copy.deepcopy(run["wave_payouts"]),
            "paid_partial_reward": total_reward,
            "total_reward": total_reward,
            "total_reward_coin": total_reward,
            "entry_cost": entry_cost,
            "net_coin": net_coin,
            "released_reservation_coin": released,
            "balance_coin": user_balance,
        }


# ═══════════════════════════════════════════════════════════════
# TRANSFER KAS ADMIN (TOP-UP / WITHDRAW)
# ═══════════════════════════════════════════════════════════════

def transfer_tower_pool(token: str, action: str, amount: int, *, now: datetime | None = None) -> dict:
    work._ensure_work_portal_available()
    if action == "top_up":
        norm_action = "topup"
    elif action in ("topup", "withdraw"):
        norm_action = action
    else:
        raise TowerError("Aksi kas Menara Taktis tidak valid.", 400)
    if isinstance(amount, bool) or isinstance(amount, float) or type(amount) is not int or amount < 1:
        raise TowerError("Nominal harus berupa bilangan bulat positif.", 400)
    now_dt = _now_dt(now)

    with work._slot_pool_state_lock() as data_dir:
        store = work._load_profiles_unlocked()
        admin = _authorize(token, store, "work_admin")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)

        tower_before = _tower_pool_balance(store)
        reserved = _reserved_pool(store)
        available = tower_before - reserved
        pool_path = work_coin_pool._resolve_pool_path(data_folder=data_dir)
        pool_exists = os.path.exists(pool_path)
        prev_pool_bytes = Path(pool_path).read_bytes() if pool_exists else None

        if norm_action == "topup":
            if not pool_exists:
                if expired:
                    _commit(store)
                raise TowerError("Saldo kas utama /work tidak mencukupi.", 409)
            try:
                pool_state = work_coin_pool._load_state_unlocked(pool_path)
            except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError) as exc:
                raise work.WorkServiceError("Kas utama /work sementara tidak tersedia.") from exc
            main_before = pool_state["balance_coin"]
            if main_before < amount:
                if expired:
                    _commit(store)
                raise TowerError("Saldo kas utama /work tidak mencukupi.", 409)
            pool_delta = -amount
            tower_after = tower_before + amount
        else:
            if tower_before < amount or available < amount:
                if expired:
                    _commit(store)
                raise TowerError(
                    "Saldo bebas kas Menara Taktis tidak mencukupi (dana sedang direservasi ronde aktif).",
                    409,
                )
            try:
                pool_state = work_coin_pool.ensure_pool_initialized_locked(
                    profiles_snapshot=store, data_folder=data_dir
                )
            except (work_coin_pool.WorkCoinPoolError, work_coin_pool.WorkCoinPoolStorageError, OSError) as exc:
                raise work.WorkServiceError("Kas utama /work sementara tidak tersedia.") from exc
            main_before = pool_state["balance_coin"]
            pool_delta = amount
            tower_after = tower_before - amount

        try:
            work_coin_pool.apply_tower_pool_transfer_to_state(
                pool_state, pool_delta, admin["username"], norm_action
            )
        except work_coin_pool.WorkCoinPoolInsufficientBalanceError as exc:
            raise TowerError(str(exc), 409) from exc
        except work_coin_pool.WorkCoinPoolError as exc:
            raise TowerError(str(exc), 400) from exc

        main_after = pool_state["balance_coin"]
        store["tower_pool_balance"] = tower_after
        stats = _raw_stats_for_write(store)
        if norm_action == "topup":
            stats["total_topup"] += amount
        else:
            stats["total_withdraw"] += amount
        store["tower_pool_stats"] = stats

        work._append_audit(store, {
            "category": "WORK_TOWER_POOL",
            "action": norm_action,
            "title": (
                "Top-Up Kas Menara Taktis"
                if norm_action == "topup"
                else "Tarik Kas Menara Taktis"
            ),
            "admin_username": admin["username"],
            "amount_coin": amount,
            "reserved_pool_coin": reserved,
            "tower_pool_before_coin": tower_before,
            "tower_pool_after_coin": tower_after,
            "tower_pool_delta_coin": tower_after - tower_before,
            "main_pool_before_coin": main_before,
            "main_pool_after_coin": main_after,
            "main_pool_delta_coin": main_after - main_before,
        })

        work_coin_pool.save_pool_state_locked(pool_state, data_folder=data_dir)
        try:
            _commit(store)
        except Exception:
            try:
                if prev_pool_bytes is not None:
                    work.write_bytes_atomic(pool_path, prev_pool_bytes)
                elif os.path.exists(pool_path):
                    os.unlink(pool_path)
            except OSError:
                _logger.error(
                    "Gagal memulihkan work_coin_pool.json setelah gagal komit Menara Taktis.",
                    exc_info=True,
                )
            raise

        return {
            **_admin_state_payload(
                store, _config(store), actor_username=admin["username"], main_pool_balance=main_after
            ),
            "action": norm_action,
            "amount_coin": amount,
        }
