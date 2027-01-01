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

# Konstanta generator peta prosedural (rasio 16:9) — 2 jalur bercabang yang menyatu
MAP_WIDTH = 960
MAP_HEIGHT = 540
MAP_BIOMES = ("forest", "desert", "snow")
_MAP_BIOME_LABELS = {"forest": "Hutan", "desert": "Gurun", "snow": "Salju"}
MAP_ARCHETYPES = {
    "classic_merge": "Klasik Kembar",
    "asymmetric_split": "Pincang Asimetris",
    "early_merge_serpent": "Serpentin Panjang",
    "wide_flank": "Sayap Lebar",
    "organic_scurve": "Lembah Berliku",
}
MAP_DIRECTIONS = ("left_to_right", "right_to_left", "bottom_to_top", "top_to_bottom")
_MAP_DIRECTION_WEIGHTS = (30, 20, 25, 25)
_MAP_DIRECTION_EDGES = {
    "left_to_right": ("left", "right"),
    "right_to_left": ("right", "left"),
    "bottom_to_top": ("bottom", "top"),
    "top_to_bottom": ("top", "bottom"),
}
_VERTICAL_DIRECTIONS = ("bottom_to_top", "top_to_bottom")
PATH_WIDTH = 50
SLOT_RADIUS = 24
MIN_PATH_LENGTH = 920.0
MIN_SLOTS = 6
MAX_SLOTS = 9
MIN_SLOT_PATH_DIST = float(PATH_WIDTH / 2 + SLOT_RADIUS + 13)  # 62.0
MAX_SLOT_PATH_DIST = 122.0
MIN_SLOT_SEPARATION = float(SLOT_RADIUS * 2 + 30)  # 78.0
SLOT_CANVAS_MARGIN = 48.0
_RALLY_EDGE_MARGIN = 60.0
_RALLY_SIDE_MARGIN = 28.0

# Konstanta kecepatan simulasi & jangkauan komando Army
MAX_GAME_SPEED = 2.0
ALLOWED_SPEEDS = (1.0, 1.5, 2.0)
ARMY_RALLY_COMMAND_RANGE = 150.0

MOB_TYPES = ("standard", "runner", "swarm", "armored", "heavy", "boss")
DEFAULT_MOB_KILL_POINTS = {
    "standard": 2,
    "runner": 2,
    "swarm": 1,
    "armored": 4,
    "heavy": 5,
    "boss": 15,
}
_MOB_KILL_POINTS_MAX = 100_000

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
    "mob_kill_points": copy.deepcopy(DEFAULT_MOB_KILL_POINTS),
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
_CONFIG_DATA_KEYS = frozenset({
    "enabled",
    *_CONFIG_INT_BOUNDS.keys(),
    *_CONFIG_LIST_SPECS.keys(),
    "mob_kill_points",
})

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
        "kill_points": DEFAULT_MOB_KILL_POINTS["standard"],
    },
    "runner": {
        "type": "runner",
        "name": "Pelari Cepat",
        "hp": 42,
        "speed": 96,
        "armor": 0,
        "life_cost": 1,
        "kill_points": DEFAULT_MOB_KILL_POINTS["runner"],
    },
    "swarm": {
        "type": "swarm",
        "name": "Gerombolan",
        "hp": 36,
        "speed": 74,
        "armor": 0,
        "life_cost": 1,
        "kill_points": DEFAULT_MOB_KILL_POINTS["swarm"],
    },
    "armored": {
        "type": "armored",
        "name": "Berzirah",
        "hp": 135,
        "speed": 46,
        "armor": 12,
        "life_cost": 1,
        "kill_points": DEFAULT_MOB_KILL_POINTS["armored"],
    },
    "heavy": {
        "type": "heavy",
        "name": "Golem Berat",
        "hp": 240,
        "speed": 38,
        "armor": 14,
        "life_cost": 1,
        "kill_points": DEFAULT_MOB_KILL_POINTS["heavy"],
    },
    "boss": {
        "type": "boss",
        "name": "Panglima Besi",
        "hp": 780,
        "speed": 34,
        "armor": 16,
        "life_cost": 1,
        "kill_points": DEFAULT_MOB_KILL_POINTS["boss"],
    },
}

_WAVE_TEMPLATES = (
    {
        "wave_index": 1,
        "title": "Gelombang 1 — Penyerbu Dua Arah",
        "groups": (
            {"mob_type": "standard", "count": 4, "lane_index": 0, "spawn_interval_ms": 1700, "start_delay_ms": 0},
            {"mob_type": "standard", "count": 4, "lane_index": 1, "spawn_interval_ms": 1700, "start_delay_ms": 850},
            {"mob_type": "runner", "count": 3, "lane_index": 0, "spawn_interval_ms": 1350, "start_delay_ms": 4500},
            {"mob_type": "runner", "count": 3, "lane_index": 1, "spawn_interval_ms": 1350, "start_delay_ms": 5150},
        ),
    },
    {
        "wave_index": 2,
        "title": "Gelombang 2 — Gerombolan & Zirah",
        "groups": (
            {"mob_type": "swarm", "count": 6, "lane_index": 0, "spawn_interval_ms": 920, "start_delay_ms": 0},
            {"mob_type": "swarm", "count": 6, "lane_index": 1, "spawn_interval_ms": 920, "start_delay_ms": 460},
            {"mob_type": "armored", "count": 3, "lane_index": 0, "spawn_interval_ms": 2400, "start_delay_ms": 3200},
            {"mob_type": "armored", "count": 3, "lane_index": 1, "spawn_interval_ms": 2400, "start_delay_ms": 4400},
        ),
    },
    {
        "wave_index": 3,
        "title": "Gelombang 3 — Serangan Boss",
        "groups": (
            {"mob_type": "heavy", "count": 3, "lane_index": 0, "spawn_interval_ms": 2600, "start_delay_ms": 0},
            {"mob_type": "heavy", "count": 3, "lane_index": 1, "spawn_interval_ms": 2600, "start_delay_ms": 1300},
            {"mob_type": "runner", "count": 3, "lane_index": 0, "spawn_interval_ms": 1400, "start_delay_ms": 3600},
            {"mob_type": "runner", "count": 3, "lane_index": 1, "spawn_interval_ms": 1400, "start_delay_ms": 4300},
            {"mob_type": "boss", "count": 1, "lane_index": None, "spawn_interval_ms": 0, "start_delay_ms": 8500},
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


def _require_finite_number(value, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TowerError(f"{field_name} harus berupa angka finite.", 400)
    num = float(value)
    if not math.isfinite(num):
        raise TowerError(f"{field_name} harus berupa angka finite.", 400)
    return num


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
            "rally_command_range": int(ARMY_RALLY_COMMAND_RANGE),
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


def _boss_lane_for_seed(map_seed) -> int:
    if map_seed is None:
        return 0
    return _normalize_seed_int(map_seed) % 2


def _build_mob_specs(cfg: dict) -> dict:
    kill_pts = cfg.get("mob_kill_points") or DEFAULT_MOB_KILL_POINTS
    specs = copy.deepcopy(MOB_SPECS)
    for mob_type, spec in specs.items():
        spec["kill_points"] = int(kill_pts.get(mob_type, DEFAULT_MOB_KILL_POINTS[mob_type]))
    return specs


def _build_wave_specs(cfg: dict, *, map_seed=None) -> list[dict]:
    rewards = cfg["wave_rewards"]
    mob_specs = _build_mob_specs(cfg)
    boss_lane = _boss_lane_for_seed(map_seed)
    waves = []
    for idx, template in enumerate(_WAVE_TEMPLATES):
        groups = []
        total_mobs = 0
        spawn_span_ms = 0
        max_speed = 0
        has_boss = False
        for grp in template["groups"]:
            mob_type = grp["mob_type"]
            mob = mob_specs[mob_type]
            count = grp["count"]
            interval_ms = grp["spawn_interval_ms"]
            start_delay_ms = grp["start_delay_ms"]
            lane_idx = boss_lane if grp.get("lane_index") is None else int(grp["lane_index"])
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
                "lane_index": lane_idx,
                "path_id": f"lane_{lane_idx}",
                "spawn_interval_ms": interval_ms,
                "start_delay_ms": start_delay_ms,
                "hp": mob["hp"],
                "speed": mob["speed"],
                "armor": mob["armor"],
                "life_cost": mob["life_cost"],
                "kill_points": int(mob.get("kill_points", 0)),
            })
        min_duration_s = round(((spawn_span_ms / 1000.0) / MAX_GAME_SPEED) * _MIN_DURATION_RATIO, 2)
        waves.append({
            "wave_index": template["wave_index"],
            "title": template["title"],
            "reward_coin": rewards[idx],
            "total_mobs": total_mobs,
            "spawn_span_ms": spawn_span_ms,
            "min_duration_s": min_duration_s,
            "max_speed": max_speed,
            "has_boss": has_boss,
            "boss_lane_index": boss_lane if has_boss else None,
            "boss_path_id": f"lane_{boss_lane}" if has_boss else None,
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


def _kill_points_for_mob(run: dict, mob_type: str) -> int:
    mob_specs = run.get("mob_specs")
    if isinstance(mob_specs, dict):
        spec = mob_specs.get(mob_type)
        if isinstance(spec, dict):
            return int(spec.get("kill_points", 0))
    return 0


def _wave_expected_counts(wave_spec: dict) -> dict[str, int]:
    expected: dict[str, int] = {}
    for grp in wave_spec.get("groups", []):
        m = grp["mob_type"]
        expected[m] = expected.get(m, 0) + int(grp["count"])
    return expected


def _wave_spawned_by_elapsed(wave_spec: dict, elapsed_ms: float) -> dict[str, int]:
    spawned: dict[str, int] = {}
    for grp in wave_spec.get("groups", []):
        m = grp["mob_type"]
        count = int(grp["count"])
        start_delay_ms = float(grp.get("start_delay_ms", 0))
        interval_ms = float(grp.get("spawn_interval_ms", 0))
        if elapsed_ms < start_delay_ms:
            grp_spawned = 0
        elif interval_ms <= 0:
            grp_spawned = count
        else:
            grp_spawned = min(count, int((elapsed_ms - start_delay_ms) // interval_ms) + 1)
        spawned[m] = spawned.get(m, 0) + grp_spawned
    return spawned


def _claim_wave_kills_unlocked(
    run: dict,
    wave_index: int,
    claim_kills,
    now_dt: datetime,
    *,
    apply: bool = True,
) -> dict:
    if not isinstance(claim_kills, dict):
        raise TowerError("claim_kills harus berupa objek {mob_type: count}.", 400)
    if run["status"] != "wave":
        raise TowerError("Klaim poin kill hanya dapat dilakukan selama fase gelombang.", 409)
    expected_wave = run["cleared_waves"] + 1
    if wave_index != expected_wave:
        raise TowerError(
            f"Urutan gelombang tidak valid (harus gelombang {expected_wave}).",
            409,
        )

    wave_spec = run["wave_specs"][wave_index - 1]
    expected_counts = _wave_expected_counts(wave_spec)
    clean: dict[str, int] = {}
    for mob_type, raw_delta in claim_kills.items():
        if type(mob_type) is not str or mob_type not in expected_counts:
            raise TowerError(
                f"Jenis musuh '{mob_type}' tidak ada pada gelombang {wave_index}.",
                400,
            )
        clean[mob_type] = _require_strict_int(
            raw_delta, f"claim_kills[{mob_type}]", min_val=0
        )

    if sum(clean.values()) == 0:
        return {"earned_points": 0, "claimed_delta": {}}

    if not run.get("had_unit_in_wave", False):
        raise TowerError(
            "Tidak dapat mengklaim poin kill tanpa unit terpasang selama gelombang.",
            400,
        )

    claimed = run.get("wave_kills_claimed")
    if not isinstance(claimed, dict):
        claimed = {}
        if apply:
            run["wave_kills_claimed"] = claimed

    wave_started_at = run.get("wave_started_at")
    if not wave_started_at:
        raise work.WorkServiceError("Waktu mulai gelombang tidak tersedia.")
    elapsed_wall_s = (now_dt - _parse_ts(wave_started_at)).total_seconds()
    elapsed_game_ms = (elapsed_wall_s * MAX_GAME_SPEED + 1.0) * 1000.0
    spawned_max = _wave_spawned_by_elapsed(wave_spec, elapsed_game_ms)

    earned = 0
    applied_delta: dict[str, int] = {}
    for mob_type, delta in clean.items():
        if delta == 0:
            continue
        prev = int(claimed.get(mob_type, 0))
        new_total = prev + delta
        if new_total > expected_counts[mob_type]:
            raise TowerError(
                f"Klaim kill '{mob_type}' ({new_total}) melebihi jumlah musuh gelombang ({expected_counts[mob_type]}).",
                400,
            )
        max_spawned = spawned_max.get(mob_type, 0)
        if new_total > max_spawned:
            raise TowerError(
                f"Klaim kill '{mob_type}' ({new_total}) melampaui jadwal spawn gelombang ({max_spawned}).",
                400,
            )

    for mob_type, delta in clean.items():
        if delta == 0:
            continue
        prev = int(claimed.get(mob_type, 0))
        if apply:
            claimed[mob_type] = prev + delta
        earned += delta * _kill_points_for_mob(run, mob_type)
        applied_delta[mob_type] = delta

    if apply:
        run["game_points"] += earned
        run["wave_points_earned"] = int(run.get("wave_points_earned", 0)) + earned
        now_iso = _format_ts(now_dt)
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))
    return {"earned_points": earned, "claimed_delta": applied_delta}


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


def _round_path_corners(
    anchors: list[tuple[float, float]], radius: float,
) -> list[tuple[float, float]]:
    points = [anchors[0]]
    for a, corner, b in zip(anchors, anchors[1:], anchors[2:]):
        incoming = min(radius / math.dist(a, corner), 0.43)
        outgoing = min(radius / math.dist(corner, b), 0.43)
        start = tuple(c + (p - c) * incoming for p, c in zip(a, corner))
        end = tuple(c + (p - c) * outgoing for p, c in zip(b, corner))
        # Sample the quadratic only around the corner. Straight runs need just their endpoints.
        steps = max(3, math.ceil((math.dist(start, corner) + math.dist(corner, end)) / 14))
        for i in range(steps + 1):
            t = i / steps
            u = 1 - t
            points.append(tuple(u * u * p + 2 * u * t * c + t * t * q
                                for p, c, q in zip(start, corner, end)))
    points.append(anchors[-1])
    return points


def _generate_lane_geometry(rng: random.Random, archetype: str, direction: str) -> tuple[list, dict]:
    vertical = direction in _VERTICAL_DIRECTIONS
    depth, width = (MAP_HEIGHT, MAP_WIDTH) if vertical else (MAP_WIDTH, MAP_HEIGHT)
    half_width = width / 2
    # Layouts use fractions of travel depth and signed offsets from the arena center.
    # Keep entry and approach aligned with the gate and fortress in either orientation.
    merge_ranges = {
        "classic_merge": (0.50, 0.57),
        "asymmetric_split": (0.55, 0.63),
        "early_merge_serpent": (0.30, 0.38),
        "wide_flank": (0.68, 0.76),
        "organic_scurve": (0.47, 0.64),
    }
    merge_u = rng.uniform(*merge_ranges[archetype])
    merge_v = rng.uniform(-0.12, 0.12)
    gate_u = 76 / depth
    approach_u = 1 - 88 / depth
    flank = rng.choice((-1, 1))
    base_v = rng.uniform(-0.23, 0.23)
    radius = 60 if archetype == "organic_scurve" else rng.uniform(18, 31)

    branches = []
    for side in (-1, 1):
        start_v = side * rng.uniform(0.29, 0.49)
        near = side * rng.uniform(0.24, 0.33)
        far = side * rng.uniform(0.77, 0.83)
        span = merge_u - gate_u
        if archetype == "early_merge_serpent":
            bends = [(0.30, far)]
        elif archetype == "wide_flank":
            bends = [(0.22, far), (0.66, far * rng.uniform(0.91, 1.02))]
        elif archetype == "asymmetric_split" and side == flank:
            bends = [(0.36, start_v * 0.8)]
        elif archetype == "organic_scurve":
            bends = [(0.30, far * 0.96), (0.71, near * 1.18)]
        else:
            bends = [(0.15, far), (0.47, far * 0.96), (0.66, near)]
            if archetype == "asymmetric_split":
                bends.append((0.84, far))
        anchors = [(0, start_v), (gate_u, start_v)]
        anchors.extend((gate_u + span * (u + rng.uniform(-0.035, 0.035)), v) for u, v in bends)
        branches.append([*anchors, (merge_u, merge_v)])

    swing = rng.uniform(0.62, 0.74) * flank
    if vertical:
        swing *= 0.70
    trunk = [(merge_u, merge_v)]
    turn_start = merge_u
    if archetype == "early_merge_serpent":
        # Let both gates feed a forward exit before the trunk swings back across the arena.
        turn_start += 54 / depth
        trunk.append((turn_start, merge_v))
        turns = [(0.13, swing), (0.48, -swing), (0.82, swing * 0.84)]
    elif archetype == "asymmetric_split":
        turns = [(0.26, swing), (0.63, -swing * 0.77)]
    elif archetype == "organic_scurve":
        turns = [(0.34, swing), (0.72, -swing * 0.64)]
        base_v = -swing * rng.uniform(0.25, 0.55)
    elif archetype == "classic_merge":
        turns = [(0.31, swing), (0.69, swing * 0.80)]
    else:
        turns = []
    span = approach_u - turn_start
    trunk.extend((turn_start + span * (u + rng.uniform(-0.04, 0.04)), v) for u, v in turns)
    trunk.extend([(approach_u, base_v), (1, base_v)])

    def to_canvas(layout):
        points = []
        for u, v in layout:
            along = u * depth
            across = (1 + v) * half_width
            if direction in ("right_to_left", "bottom_to_top"):
                along = depth - along
            points.append((across, along) if vertical else (along, across))
        return points

    # Keep the junction an exact vertex on both lanes, with one shared exit polyline.
    shared = _round_path_corners(to_canvas(trunk), radius)
    lanes = [
        [(round(x, 1), round(y, 1)) for x, y in
         _round_path_corners(to_canvas(branch), radius)[:-1] + shared]
        for branch in branches
    ]
    mx, my = shared[0]
    return [("lane_0", lanes[0]), ("lane_1", lanes[1])], {"x": round(mx, 1), "y": round(my, 1)}


def _closest_point_on_polylines(
    px: float,
    py: float,
    polylines: list[tuple[str, list[tuple[float, float]]]],
) -> tuple[str, float, int, float, float]:
    best_id = polylines[0][0]
    best_dist = float("inf")
    best_seg = 0
    best_x = polylines[0][1][0][0]
    best_y = polylines[0][1][0][1]
    for path_id, pts in polylines:
        dist, seg_idx, qx, qy = _closest_point_on_polyline(px, py, pts)
        if dist < best_dist:
            best_id = path_id
            best_dist = dist
            best_seg = seg_idx
            best_x = qx
            best_y = qy
    return best_id, best_dist, best_seg, best_x, best_y


def _is_safe_rally_point(x: float, y: float, direction: str) -> bool:
    if direction in _VERTICAL_DIRECTIONS:
        return (_RALLY_EDGE_MARGIN <= y <= MAP_HEIGHT - _RALLY_EDGE_MARGIN
                and _RALLY_SIDE_MARGIN <= x <= MAP_WIDTH - _RALLY_SIDE_MARGIN)
    return (_RALLY_EDGE_MARGIN <= x <= MAP_WIDTH - _RALLY_EDGE_MARGIN
            and _RALLY_SIDE_MARGIN <= y <= MAP_HEIGHT - _RALLY_SIDE_MARGIN)


def _is_valid_slot(
    x: float,
    y: float,
    polylines: list[tuple[str, list[tuple[float, float]]]],
    accepted: list[dict],
    direction: str,
) -> dict | None:
    rx = round(x, 1)
    ry = round(y, 1)
    if not (SLOT_CANVAS_MARGIN <= rx <= MAP_WIDTH - SLOT_CANVAS_MARGIN):
        return None
    if not (SLOT_CANVAS_MARGIN <= ry <= MAP_HEIGHT - SLOT_CANVAS_MARGIN):
        return None
    best_id, dist, seg_idx, qx, qy = _closest_point_on_polylines(rx, ry, polylines)
    if dist < MIN_SLOT_PATH_DIST or dist > MAX_SLOT_PATH_DIST:
        return None
    if not _is_safe_rally_point(qx, qy, direction):
        return None
    for other in accepted:
        if math.hypot(rx - other["x"], ry - other["y"]) < MIN_SLOT_SEPARATION:
            return None
    return {
        "x": rx,
        "y": ry,
        "nearest_path_id": best_id,
        "nearest_path_index": seg_idx,
        "nearest_path_x": round(qx, 1),
        "nearest_path_y": round(qy, 1),
    }


def _generate_map_slots(rng, polylines, merge_point, direction) -> list[dict]:
    target_slots = rng.randint(7, MAX_SLOTS)
    candidates = []
    # Sample along the road at a fixed interval, including rounded sections.
    for _, pts in polylines:
        distance_to_sample = rng.uniform(24, 48)
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            dx, dy = bx - ax, by - ay
            length = math.hypot(dx, dy)
            while distance_to_sample < length:
                fraction = distance_to_sample / length
                x, y = ax + dx * fraction, ay + dy * fraction
                offset = rng.uniform(72, 103) / length
                candidates.extend([(x - dy * offset, y + dx * offset), (x + dy * offset, y - dx * offset)])
                distance_to_sample += 46
            distance_to_sample -= length

    merge_candidates = []
    for angle in range(0, 360, 30):
        rad = math.radians(angle)
        distance = rng.uniform(74, 108)
        merge_candidates.append((merge_point["x"] + math.cos(rad) * distance,
                                 merge_point["y"] + math.sin(rad) * distance))

    rng.shuffle(merge_candidates)
    rng.shuffle(candidates)
    accepted = []
    for x, y in merge_candidates + candidates:
        slot = _is_valid_slot(x, y, polylines, accepted, direction)
        if slot is not None:
            accepted.append(slot)
            if len(accepted) == target_slots:
                break

    if len(accepted) < MIN_SLOTS:
        grid = [(x, y) for y in range(52, MAP_HEIGHT - 51, 20) for x in range(52, MAP_WIDTH - 51, 20)]
        rng.shuffle(grid)
        for x, y in grid:
            slot = _is_valid_slot(x, y, polylines, accepted, direction)
            if slot is not None:
                accepted.append(slot)
                if len(accepted) == MIN_SLOTS:
                    break

    return accepted


def generate_tower_map(map_seed) -> dict:
    """Bangkitkan peta Tower Defense 2 jalur bercabang yang menyatu secara deterministik (960x540)."""
    seed_int = _normalize_seed_int(map_seed)
    biome = random.Random(f"tower-biome:{seed_int}").choice(MAP_BIOMES)
    direction = random.Random(f"tower-direction:{seed_int}").choices(
        MAP_DIRECTIONS, weights=_MAP_DIRECTION_WEIGHTS, k=1,
    )[0]
    archetype = random.Random(f"tower-archetype:{seed_int}").choice(tuple(MAP_ARCHETYPES))
    spawn_edge, base_edge = _MAP_DIRECTION_EDGES[direction]
    labels = ("Jalur Kiri", "Jalur Kanan") if direction in _VERTICAL_DIRECTIONS else ("Jalur Atas", "Jalur Bawah")

    # Retry only the geometry and slots. The direction and biome are independent of retries.
    attempts = [(archetype, f"tower-layout:{seed_int}:{attempt}") for attempt in range(5)]
    attempts.append(("classic_merge", "tower-classic-fallback"))
    for archetype, layout_seed in attempts:
        rng = random.Random(layout_seed)
        polylines, merge_point = _generate_lane_geometry(rng, archetype, direction)
        if any(_polyline_length(pts) < MIN_PATH_LENGTH for _, pts in polylines):
            continue
        accepted = _generate_map_slots(rng, polylines, merge_point, direction)
        if len(accepted) >= MIN_SLOTS:
            break
    else:
        raise work.WorkServiceError("Peta Menara Taktis tidak dapat dibangkitkan.")

    accepted.sort(key=lambda s: (s["x"], s["y"]))
    slots = [
        {"slot_id": f"slot_{idx}", **entry}
        for idx, entry in enumerate(accepted[:MAX_SLOTS], start=1)
    ]

    paths = [
        {
            "path_id": path_id,
            "label": label,
            "path_points": [{"x": x, "y": y} for x, y in pts],
            "path_length": round(_polyline_length(pts), 1),
            "spawn_x": pts[0][0],
            "spawn_y": pts[0][1],
        }
        for (path_id, pts), label in zip(polylines, labels)
    ]

    return {
        "map_seed": map_seed,
        "biome": biome,
        "biome_label": _MAP_BIOME_LABELS[biome],
        "archetype": archetype,
        "archetype_label": MAP_ARCHETYPES[archetype],
        "direction": direction,
        "spawn_edge": spawn_edge,
        "base_edge": base_edge,
        "base_point": paths[0]["path_points"][-1].copy(),
        "width": MAP_WIDTH,
        "height": MAP_HEIGHT,
        "path_width": PATH_WIDTH,
        "slot_radius": SLOT_RADIUS,
        "merge_point": merge_point,
        "paths": paths,
        "path_length": paths[0]["path_length"],
        "path_points": copy.deepcopy(paths[0]["path_points"]),
        "slots": slots,
    }


def _map_polylines(map_data: dict) -> list[tuple[str, list[tuple[float, float]]]]:
    paths = map_data.get("paths")
    if isinstance(paths, list) and paths:
        out: list[tuple[str, list[tuple[float, float]]]] = []
        for idx, p in enumerate(paths):
            if not isinstance(p, dict):
                continue
            pts_raw = p.get("path_points")
            if isinstance(pts_raw, list) and len(pts_raw) >= 2:
                pid = str(p.get("path_id") or f"lane_{idx}")
                pts = [(float(pt["x"]), float(pt["y"])) for pt in pts_raw]
                out.append((pid, pts))
        if out:
            return out
    pts_raw = map_data.get("path_points")
    if isinstance(pts_raw, list) and len(pts_raw) >= 2:
        pts = [(float(pt["x"]), float(pt["y"])) for pt in pts_raw]
        return [("lane_0", pts)]
    raise work.WorkServiceError("Data jalur peta Menara Taktis tidak valid.")


def _resolve_army_rally_point(
    map_data: dict,
    slot: dict,
    rally_x,
    rally_y,
    rally_path_id,
    *,
    require_coords: bool = False,
) -> dict:
    direction = map_data.get("direction", "left_to_right")
    polylines = _map_polylines(map_data)
    poly_map = {pid: pts for pid, pts in polylines}

    if rally_path_id is not None:
        if type(rally_path_id) is not str or rally_path_id not in poly_map:
            raise TowerError("rally_path_id tidak valid pada peta ronde ini.", 400)

    sx = float(slot["x"])
    sy = float(slot["y"])

    if rally_x is None and rally_y is None:
        if require_coords:
            raise TowerError("rally_x dan rally_y wajib diisi.", 400)
        if rally_path_id is None:
            default_pid = str(slot.get("nearest_path_id") or polylines[0][0])
            if default_pid not in poly_map:
                default_pid = polylines[0][0]
            qx = float(slot["nearest_path_x"])
            qy = float(slot["nearest_path_y"])
            if not _is_safe_rally_point(qx, qy, direction):
                raise TowerError("Titik kumpul Army harus berada dalam rentang aman jalur.", 400)
            return {
                "rally_x": round(qx, 1),
                "rally_y": round(qy, 1),
                "rally_path_id": default_pid,
            }
        dist, _, qx, qy = _closest_point_on_polyline(sx, sy, poly_map[rally_path_id])
        if not _is_safe_rally_point(qx, qy, direction):
            raise TowerError("Titik kumpul Army harus berada dalam rentang aman jalur.", 400)
        if dist > ARMY_RALLY_COMMAND_RANGE + 0.5:
            raise TowerError("Jalur tersebut berada di luar jangkauan komando Army.", 400)
        return {
            "rally_x": round(qx, 1),
            "rally_y": round(qy, 1),
            "rally_path_id": rally_path_id,
        }

    if (rally_x is None) != (rally_y is None):
        raise TowerError("rally_x dan rally_y harus dikirim bersamaan.", 400)

    rx = _require_finite_number(rally_x, "rally_x")
    ry = _require_finite_number(rally_y, "rally_y")

    if rally_path_id is not None:
        chosen_pid = rally_path_id
        dist, _, qx, qy = _closest_point_on_polyline(rx, ry, poly_map[chosen_pid])
    else:
        chosen_pid, dist, _, qx, qy = _closest_point_on_polylines(rx, ry, polylines)

    max_path_snap = float(map_data.get("path_width", PATH_WIDTH)) / 2.0 + 6.0
    if dist > max_path_snap:
        raise TowerError("Titik kumpul Army harus berada di atas jalur musuh.", 400)
    if not (_is_safe_rally_point(rx, ry, direction) and _is_safe_rally_point(qx, qy, direction)):
        raise TowerError("Titik kumpul Army harus berada dalam rentang aman jalur.", 400)
    if math.hypot(qx - sx, qy - sy) > ARMY_RALLY_COMMAND_RANGE + 0.5:
        raise TowerError(
            f"Titik kumpul Army melebihi jangkauan komando ({int(ARMY_RALLY_COMMAND_RANGE)} px).",
            400,
        )
    return {
        "rally_x": round(qx, 1),
        "rally_y": round(qy, 1),
        "rally_path_id": chosen_pid,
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

    mob_kp_raw = raw["mob_kill_points"]
    if not isinstance(mob_kp_raw, dict):
        raise TowerError("mob_kill_points harus berupa objek.", 400)
    expected_kp_keys = set(MOB_TYPES)
    unknown_kp = set(mob_kp_raw.keys()) - expected_kp_keys
    if unknown_kp:
        raise TowerError(
            f"Jenis musuh mob_kill_points tidak dikenal: {', '.join(sorted(unknown_kp))}.",
            400,
        )
    missing_kp = expected_kp_keys - set(mob_kp_raw.keys())
    if missing_kp:
        raise TowerError(
            f"Jenis musuh mob_kill_points wajib hilang: {', '.join(sorted(missing_kp))}.",
            400,
        )
    cleaned["mob_kill_points"] = {
        mob_type: _require_strict_int(
            mob_kp_raw[mob_type],
            f"mob_kill_points[{mob_type}]",
            min_val=0,
            max_val=_MOB_KILL_POINTS_MAX,
        )
        for mob_type in MOB_TYPES
    }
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
        "mob_kill_points": dict(cfg["mob_kill_points"]),
        "max_game_speed": MAX_GAME_SPEED,
        "allowed_speeds": list(ALLOWED_SPEEDS),
        "unit_specs": _build_unit_specs(cfg),
        "wave_specs": _build_wave_specs(cfg),
        "mob_specs": _build_mob_specs(cfg),
    }


def _public_run(run: dict | None) -> dict | None:
    if run is None:
        return None
    map_data = copy.deepcopy(run["map_data"])
    map_data.setdefault("biome", "forest")
    map_data.setdefault("biome_label", _MAP_BIOME_LABELS[map_data["biome"]])
    map_data.setdefault("direction", "left_to_right")
    map_data.setdefault("archetype", "classic_merge")
    map_data.setdefault("archetype_label", MAP_ARCHETYPES.get(map_data["archetype"], MAP_ARCHETYPES["classic_merge"]))
    return {
        "run_id": run["run_id"],
        "status": run["status"],
        "map_seed": run["map_seed"],
        "map_data": map_data,
        "entry_cost": run["entry_cost"],
        "starting_points": run["starting_points"],
        "base_lives": run["base_lives"],
        "sell_refund_percent": run["sell_refund_percent"],
        "wave_rewards": list(run["wave_rewards"]),
        "total_max_reward": run["total_max_reward"],
        "unit_specs": copy.deepcopy(run["unit_specs"]),
        "wave_specs": copy.deepcopy(run["wave_specs"]),
        "mob_specs": copy.deepcopy(run.get("mob_specs") or {}),
        "current_wave": run["current_wave"],
        "cleared_waves": run["cleared_waves"],
        "game_points": run["game_points"],
        "lives_remaining": run["lives_remaining"],
        "placements": copy.deepcopy(run["placements"]),
        "wave_payouts": copy.deepcopy(run["wave_payouts"]),
        "paid_partial_reward": run["paid_partial_reward"],
        "remaining_reservation": _remaining_reservation(run),
        "had_unit_in_wave": bool(run.get("had_unit_in_wave", False)),
        "wave_kills_claimed": copy.deepcopy(run.get("wave_kills_claimed") or {}),
        "wave_points_earned": int(run.get("wave_points_earned", 0)),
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


def _commit(store: dict, *, export_audit: bool = True) -> None:
    write_json_atomic(work.WORK_PROFILES_PATH, store)
    if not export_audit:
        return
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
        expired = _expire_stale_runs_unlocked(store)
        current = _config(store)

        if "revision" not in data or data["revision"] is None:
            if expired:
                _commit(store)
            raise TowerError("Pengaturan telah berubah. Muat ulang sebelum menyimpan.", 409)
        revision = data["revision"]
        if isinstance(revision, bool) or type(revision) is not int:
            if expired:
                _commit(store)
            raise TowerError("revision harus berupa bilangan bulat.", 400)
        if revision != current["revision"]:
            if expired:
                _commit(store)
            raise TowerError("Pengaturan telah berubah. Muat ulang sebelum menyimpan.", 409)

        unknown = set(data.keys()) - _CONFIG_DATA_KEYS - {"revision"}
        if unknown:
            if expired:
                _commit(store)
            raise TowerError(
                f"Field konfigurasi tidak dikenal: {', '.join(sorted(unknown))}.",
                400,
            )

        merged = {
            key: copy.deepcopy(data[key]) if key in data else copy.deepcopy(current[key])
            for key in _CONFIG_DATA_KEYS
        }
        try:
            validated = _validate_config(merged)
        except TowerError:
            if expired:
                _commit(store)
            raise
        updated = {**validated, "revision": current["revision"]}
        if updated == current:
            if expired:
                _commit(store)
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
            "wave_specs": _build_wave_specs(config, map_seed=map_seed),
            "mob_specs": _build_mob_specs(config),
            "current_wave": 1,
            "cleared_waves": 0,
            "game_points": config["starting_points"],
            "lives_remaining": config["base_lives"],
            "placements": {},
            "wave_payouts": [],
            "paid_partial_reward": 0,
            "had_unit_in_wave": False,
            "wave_kills_claimed": {},
            "wave_points_earned": 0,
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
    claim_kills: dict | None = None,
    rally_x=None,
    rally_y=None,
    rally_path_id=None,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    clean_slot_id = _require_slot_id(slot_id)
    if type(unit_type) is not str or unit_type not in UNIT_TYPES:
        raise TowerError("unit_type harus salah satu dari archer, mage, cannon, atau army.", 400)
    clean_tier = _require_strict_int(tier, "tier", min_val=1)
    if claim_kills is not None and not isinstance(claim_kills, dict):
        raise TowerError("claim_kills harus berupa objek {mob_type: count}.", 400)
    if unit_type != "army" and (
        rally_x is not None or rally_y is not None or rally_path_id is not None
    ):
        raise TowerError("Titik kumpul hanya berlaku untuk unit Army.", 400)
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

        slot_map = {slot["slot_id"]: slot for slot in run["map_data"]["slots"]}
        slot_obj = slot_map.get(clean_slot_id)
        if slot_obj is None:
            if expired:
                _commit(store)
            raise TowerError("slot_id tidak valid pada peta ronde ini.", 400)

        if clean_slot_id in run["placements"]:
            if expired:
                _commit(store)
            raise TowerError("Slot tersebut sudah terisi unit.", 409)

        try:
            cost = _unit_tier_cost(run["unit_specs"], unit_type, clean_tier)
            rally_info = (
                _resolve_army_rally_point(
                    run["map_data"],
                    slot_obj,
                    rally_x,
                    rally_y,
                    rally_path_id,
                    require_coords=False,
                )
                if unit_type == "army"
                else None
            )
        except TowerError:
            if expired:
                _commit(store)
            raise

        earned_points = 0
        should_claim = False
        if claim_kills:
            has_nonzero = any(
                (isinstance(v, bool) or isinstance(v, float) or type(v) is not int or v != 0)
                for v in claim_kills.values()
            )
            if has_nonzero or run["status"] == "wave":
                should_claim = True
                try:
                    claim_res = _claim_wave_kills_unlocked(
                        run, run["current_wave"], claim_kills, now_dt, apply=False
                    )
                    earned_points = claim_res["earned_points"]
                except TowerError:
                    if expired:
                        _commit(store)
                    raise

        if run["game_points"] + earned_points < cost:
            if expired:
                _commit(store)
            raise TowerError("Poin Game tidak mencukupi untuk menempatkan unit ini.", 409)

        if should_claim:
            _claim_wave_kills_unlocked(
                run, run["current_wave"], claim_kills, now_dt, apply=True
            )

        now_iso = _format_ts(now_dt)
        placement = {
            "slot_id": clean_slot_id,
            "unit_type": unit_type,
            "tier": clean_tier,
            "purchase_cost": cost,
            "placed_wave": run["current_wave"],
        }
        if rally_info is not None:
            placement.update(rally_info)
        run["game_points"] -= cost
        run["placements"][clean_slot_id] = placement
        run["units_placed_count"] = int(run.get("units_placed_count", 0)) + 1
        if run["status"] == "wave":
            run["had_unit_in_wave"] = True
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        _commit(store, export_audit=bool(expired))
        return {
            **_public_run(run),
            "placed_unit": copy.deepcopy(placement),
            "cost_points": cost,
            "earned_points": earned_points,
            "game_points": run["game_points"],
            "wave_kills_claimed": copy.deepcopy(run.get("wave_kills_claimed") or {}),
            "wave_points_earned": int(run.get("wave_points_earned", 0)),
            "balance_coin": profile["celeste_coin"],
        }


def set_army_rally(
    token: str,
    run_id: str,
    slot_id: str,
    rally_x,
    rally_y,
    *,
    rally_path_id=None,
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

        slot_map = {slot["slot_id"]: slot for slot in run["map_data"]["slots"]}
        slot_obj = slot_map.get(clean_slot_id)
        if slot_obj is None:
            if expired:
                _commit(store)
            raise TowerError("slot_id tidak valid pada peta ronde ini.", 400)

        placement = run["placements"].get(clean_slot_id)
        if placement is None:
            if expired:
                _commit(store)
            raise TowerError("Slot tersebut kosong.", 409)

        if placement.get("unit_type") != "army":
            if expired:
                _commit(store)
            raise TowerError("Titik kumpul hanya dapat diatur untuk unit Army.", 400)

        try:
            rally_info = _resolve_army_rally_point(
                run["map_data"],
                slot_obj,
                rally_x,
                rally_y,
                rally_path_id,
                require_coords=True,
            )
        except TowerError:
            if expired:
                _commit(store)
            raise

        now_iso = _format_ts(now_dt)
        placement.update(rally_info)
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        _commit(store, export_audit=bool(expired))
        return {
            **_public_run(run),
            "updated_unit": copy.deepcopy(placement),
            "balance_coin": profile["celeste_coin"],
        }


def claim_wave_kills(
    token: str,
    run_id: str,
    wave_index: int,
    kills: dict,
    *,
    now: datetime | None = None,
) -> dict:
    work._ensure_work_portal_available()
    work._ensure_worker_bank_gateway()
    clean_run_id = _require_run_id(run_id)
    idx = _require_strict_int(wave_index, "wave_index", min_val=1, max_val=WAVE_COUNT)
    if not isinstance(kills, dict):
        raise TowerError("kills harus berupa objek {mob_type: count}.", 400)
    now_dt = _now_dt(now)

    with work._profile_state_lock():
        store = work._load_profiles_unlocked()
        info = _authorize(token, store, "worker")
        expired = _expire_stale_runs_unlocked(store, now=now_dt)
        run = _lookup_owned_active_run(store, clean_run_id, info["bank_username"], expired)

        try:
            res = _claim_wave_kills_unlocked(run, idx, kills, now_dt)
        except TowerError:
            if expired:
                _commit(store)
            raise

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        if res["claimed_delta"] or expired:
            _commit(store, export_audit=bool(expired))
        return {
            **_public_run(run),
            "earned_points": res["earned_points"],
            "claimed_delta": res["claimed_delta"],
            "game_points": run["game_points"],
            "wave_kills_claimed": copy.deepcopy(run.get("wave_kills_claimed") or {}),
            "wave_points_earned": int(run.get("wave_points_earned", 0)),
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
        _commit(store, export_audit=bool(expired))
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
        run["wave_kills_claimed"] = {}
        run["wave_points_earned"] = 0
        run["last_action_at"] = now_iso
        run["expires_at"] = _format_ts(now_dt + timedelta(seconds=RUN_TTL_SECONDS))

        profile = work._ensure_profile_unlocked(store, work.get_work_economy_config(), info)
        _commit(store, export_audit=bool(expired))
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
        expected_counts = _wave_expected_counts(wave_spec)
        raw_kills_by_type = telemetry.get("kills_by_type")
        raw_leaks_by_type = telemetry.get("leaks_by_type")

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

            reconcile_kills: dict[str, int] | None = None
            if raw_kills_by_type is not None or raw_leaks_by_type is not None:
                if not isinstance(raw_kills_by_type, dict) or not isinstance(raw_leaks_by_type, dict):
                    raise TowerError(
                        "kills_by_type dan leaks_by_type wajib dikirim bersama sebagai objek.",
                        400,
                    )
                unknown_k = set(raw_kills_by_type.keys()) - set(expected_counts.keys())
                unknown_l = set(raw_leaks_by_type.keys()) - set(expected_counts.keys())
                if unknown_k or unknown_l:
                    raise TowerError("Jenis musuh pada rincian gelombang tidak valid.", 400)
                claimed_so_far = run.get("wave_kills_claimed") if isinstance(run.get("wave_kills_claimed"), dict) else {}
                clean_k: dict[str, int] = {}
                clean_l: dict[str, int] = {}
                for mob_type, exp_count in expected_counts.items():
                    k_val = _require_strict_int(
                        raw_kills_by_type.get(mob_type, 0),
                        f"kills_by_type[{mob_type}]",
                        min_val=0,
                    )
                    l_val = _require_strict_int(
                        raw_leaks_by_type.get(mob_type, 0),
                        f"leaks_by_type[{mob_type}]",
                        min_val=0,
                    )
                    if k_val + l_val != exp_count:
                        raise TowerError(
                            f"kills_by_type + leaks_by_type untuk '{mob_type}' ({k_val + l_val}) "
                            f"harus sama dengan {exp_count}.",
                            400,
                        )
                    prev_claimed = int(claimed_so_far.get(mob_type, 0))
                    if prev_claimed > k_val:
                        raise TowerError(
                            f"Jumlah klaim '{mob_type}' ({prev_claimed}) melebihi kills_by_type ({k_val}).",
                            400,
                        )
                    clean_k[mob_type] = k_val
                    clean_l[mob_type] = l_val
                if sum(clean_k.values()) != mobs_killed or sum(clean_l.values()) != mobs_leaked:
                    raise TowerError(
                        "Total kills_by_type / leaks_by_type tidak sesuai mobs_killed / mobs_leaked.",
                        400,
                    )
                reconcile_kills = clean_k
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
            paths = run["map_data"].get("paths")
            if isinstance(paths, list) and paths:
                shortest_path_length = min(float(p["path_length"]) for p in paths)
            else:
                shortest_path_length = float(run["map_data"]["path_length"])
            max_speed = max(1.0, float(wave_spec["max_speed"]))
            traversal_s = (shortest_path_length / (max_speed * MAX_GAME_SPEED)) * _LEAK_TRAVERSAL_RATIO
            min_s = max(base_min_s, round(base_min_s + traversal_s, 2))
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

        if reconcile_kills is not None:
            claimed_map = run.get("wave_kills_claimed")
            if not isinstance(claimed_map, dict):
                claimed_map = {}
                run["wave_kills_claimed"] = claimed_map
            extra_pts = 0
            for mob_type, k_total in reconcile_kills.items():
                prev_claimed = int(claimed_map.get(mob_type, 0))
                delta = k_total - prev_claimed
                if delta > 0:
                    claimed_map[mob_type] = k_total
                    extra_pts += delta * _kill_points_for_mob(run, mob_type)
            if extra_pts > 0:
                run["game_points"] += extra_pts
                run["wave_points_earned"] = int(run.get("wave_points_earned", 0)) + extra_pts

        cleared_claims = copy.deepcopy(run.get("wave_kills_claimed") or {})
        cleared_wave_pts = int(run.get("wave_points_earned", 0))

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
            "wave_points_earned": cleared_wave_pts,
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
            wave_points_earned=cleared_wave_pts,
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
            run["wave_kills_claimed"] = {}
            run["wave_points_earned"] = 0
            store["tower_pool_stats"] = stats
            _commit(store)
            return {
                **_public_run(run),
                "wave_reward_coin": reward,
                "game_points": run["game_points"],
                "wave_kills_claimed": cleared_claims,
                "wave_points_earned": cleared_wave_pts,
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
            "game_points": run["game_points"],
            "wave_kills_claimed": cleared_claims,
            "wave_points_earned": cleared_wave_pts,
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
