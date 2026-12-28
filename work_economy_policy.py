"""Shared schema for the forward-only Work economy policy on disk."""

from datetime import datetime, timedelta
from pathlib import Path


WORK_ECONOMY_CONFIG_PATH = Path(__file__).with_name("work_economy_v2.json")
WORK_ECONOMY_OVERRIDES_NAME = "work_economy_overrides.json"
WORK_ECONOMY_OVERRIDE_VERSION = 1
MAX_STARTER_COIN = 1_000
MAX_DAILY_MISSION_COIN = 10_000
MAX_WORK_COIN_ADJUST_AMOUNT = 100_000

# Bounds from the Stage 5A Sovereign IPC contract.
_POLICY_RANGES = {
    "idr_per_coin": (100, 100_000),
    "cashout_fee_pct": (0, 50),
    "min_cashout_coin": (1, 100_000),
    "daily_cap_coin": (1, MAX_DAILY_MISSION_COIN),
    "daily_cashout_cap_coin": (0, 1_000_000),
    "topup_spread_pct": (0, 50),
}


def base_work_economy_policy(config):
    """Project the policy fields from the legacy v2 configuration."""
    policy = {
        "idr_per_coin": config["idr_per_coin"],
        "cashout_fee_pct": config["cashout_fee_pct"],
        "min_cashout_coin": config["min_cashout_coin"],
        "daily_cap_coin": config["daily_cap_coin"],
        "daily_cashout_cap_coin": 0,
        "topup_spread_pct": 0,
    }
    for field, value in policy.items():
        minimum = int(field in ("idr_per_coin", "min_cashout_coin", "daily_cap_coin"))
        if type(value) is not int or value < minimum:
            raise ValueError("Invalid base Work economy policy")
    if policy["cashout_fee_pct"] > 100:
        raise ValueError("Invalid base Work economy fee")
    if policy["daily_cap_coin"] > MAX_DAILY_MISSION_COIN:
        raise ValueError("Invalid base Work economy daily cap")
    return policy


def validate_work_economy_policy(policy):
    if type(policy) is not dict or policy.keys() != _POLICY_RANGES.keys():
        raise ValueError("Invalid Work economy policy fields")
    for field, (minimum, maximum) in _POLICY_RANGES.items():
        value = policy[field]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("Invalid Work economy policy value")


def parse_work_economy_override(data):
    """Return only validated policy and metadata from a stored override."""
    version = data["version"]
    policy_version = data["policy_version"]
    updated_at = data["updated_at"]
    if (type(version) is not int or version != WORK_ECONOMY_OVERRIDE_VERSION
            or type(policy_version) is not int or policy_version < 1
            or data["updated_by"] != "Control Plane" or type(updated_at) is not str):
        raise ValueError("Invalid Work economy override metadata")
    if updated_at.endswith("Z"):
        updated_at = updated_at[:-1] + "+00:00"
    timestamp = datetime.fromisoformat(updated_at)
    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("Work economy override timestamp must use UTC")
    policy = {field: data[field] for field in _POLICY_RANGES}
    validate_work_economy_policy(policy)
    return policy, policy_version, timestamp.isoformat()
