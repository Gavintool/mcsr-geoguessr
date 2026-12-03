import re
from datetime import timedelta
from time import monotonic
from uuid import UUID

import requests


SEED_FIELDS = (
    ("overworld", "Overworld"), ("nether", "Nether"), ("end", "End"), ("rng", "RNG"),
)
GAPCHECK_URL = "https://gapcheck.gg"
RANKED_API = "https://api.mcsrranked.com"
AUTH_URL = "https://auth.aristois.net"
AUTH_TEST_UUID = "069a79f444e94726a5befca90e38aaf5"
RECENT_MATCH_AGE = timedelta(days=14)


def parse_seeds(values):
    seeds = {}
    for field, label in SEED_FIELDS:
        value = values.get(field, "").strip()
        if not value and field != "overworld":
            seeds[field] = None
            continue
        if not re.fullmatch(r"-?[0-9]{1,19}", value) or not -(2**63) <= int(value) < 2**63:
            raise ValueError(f"Enter a signed 64-bit number for the {label} seed.")
        seeds[field] = int(value)
    return seeds


def gapcheck_seeds(candidate, match_id):
    try:
        if candidate["matchId"] != match_id:
            return None
        rng = candidate["rngSeed"]
        if rng["matches"] != rng["total"] or not rng["total"]:
            return None
        values = {"overworld": candidate["overworldSeed"], "nether": candidate["netherSeed"],
                  "end": candidate["endSeed"], "rng": rng["seed"]}
        if all(isinstance(value, str) and value.strip() for value in values.values()):
            return parse_seeds(values)
    except (KeyError, TypeError, ValueError):
        pass
    return None


def recent_ranked_seed(now, excluded):
    deadline = monotonic() + 5

    def get(url, **params):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise requests.Timeout()
        response = requests.get(url, params=params, timeout=min(remaining, 2))
        response.raise_for_status()
        return response.json()

    seen = set(excluded)
    earliest = (now - RECENT_MATCH_AGE).timestamp()
    for _ in range(4):
        try:
            match_id = get(f"{GAPCHECK_URL}/api/matches/random", seedType="RANDOM")["matchId"]
            if type(match_id) is not int or match_id <= 0 or match_id in seen:
                continue
            seen.add(match_id)
            candidate = get(f"{GAPCHECK_URL}/api/matches/{match_id}")["match"]
            seeds = gapcheck_seeds(candidate, match_id)
            if seeds is None or not candidate["rollable"]:
                continue
            match = get(f"{RANKED_API}/matches/{match_id}")["data"]
            if (match["id"] == match_id and match["type"] == 2 and not match["forfeited"]
                    and not match["decayed"] and earliest <= match["date"] <= now.timestamp()):
                return match_id, seeds
        except (KeyError, TypeError, ValueError):
            continue
        except requests.RequestException:
            break
    return None


def redeem_minecraft_code(code, origin):
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("Enter the six-digit code shown in Minecraft.")
    try:
        response = requests.get(f"{AUTH_URL}/token/{code}", params={"origin": origin},
                                timeout=5, allow_redirects=False)
    except requests.RequestException:
        raise ValueError("Minecraft verification is unavailable. Try again from your profile.") from None
    if response.status_code in {403, 404}:
        raise ValueError("That Minecraft code is invalid, expired, or already used. Join auth.aristois.net for a new code.")
    if response.status_code == 429:
        raise ValueError("Too many Minecraft verification requests. Wait a moment before trying again.")
    try:
        if response.status_code == 200:
            payload = response.json()
            uuid = UUID(payload["uuid"]).hex
            username = payload["username"]
            if (payload["status"] == "success" and uuid != AUTH_TEST_UUID
                    and isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{1,16}", username)):
                return uuid, username
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ValueError("Minecraft verification is unavailable. Try again from your profile.")


def format_time(time_ms):
    minutes, remainder = divmod(time_ms, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{minutes}:{seconds:02d}.{milliseconds:03d}"
