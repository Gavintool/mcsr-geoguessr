import re
from datetime import timedelta
from random import shuffle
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
TOP_LADDER_RANK = 100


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
    started = monotonic()
    deadline = started + 4
    earliest = (now - RECENT_MATCH_AGE).timestamp()
    latest = now.timestamp()
    seen = set(excluded)

    def get(url, **params):
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {}
        try:
            response = requests.get(url, params=params, timeout=min(remaining, 2))
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else {}
        except (requests.RequestException, ValueError):
            return {}

    def eligible(match, match_id):
        return (isinstance(match, dict) and match.get("id") == match_id and match.get("type") == 2
                and match.get("forfeited") is False and match.get("decayed") is False
                and type(match.get("date")) is int and earliest <= match["date"] <= latest)

    def playable(match_id):
        seen.add(match_id)
        candidate = get(f"{GAPCHECK_URL}/api/matches/{match_id}").get("match")
        seeds = gapcheck_seeds(candidate, match_id)
        if seeds is not None and candidate.get("rollable") is True:
            return seeds, best_ladder_rank(candidate)

    # Check the general match feed before sampling GapCheck's practice pool.
    matches = get(f"{RANKED_API}/matches", type=2, count=100, sort="newest").get("data")
    preferred = []
    if isinstance(matches, list):
        for match in matches:
            match_id = match.get("id") if isinstance(match, dict) else None
            if (type(match_id) is int and 0 < match_id < 2**63 and match_id not in seen
                    and eligible(match, match_id) and best_ladder_rank(match) > TOP_LADDER_RANK):
                preferred.append(match_id)
    shuffle(preferred)
    for match_id in preferred[:3]:
        if match_id not in seen:
            candidate = playable(match_id)
            if candidate is not None and candidate[1] > TOP_LADDER_RANK:
                return match_id, candidate[0]

    fallback = None
    fallback_rank = -1
    deadline = started + 10
    for _ in range(4):
        match_id = get(f"{GAPCHECK_URL}/api/matches/random", seedType="RANDOM").get("matchId")
        if type(match_id) is not int or not 0 < match_id < 2**63 or match_id in seen:
            continue
        candidate = playable(match_id)
        if candidate is None:
            continue
        seeds, rank = candidate
        if rank <= fallback_rank:
            continue
        match = get(f"{RANKED_API}/matches/{match_id}").get("data")
        if eligible(match, match_id):
            if rank > TOP_LADDER_RANK:
                return match_id, seeds
            fallback, fallback_rank = (match_id, seeds), rank
    return fallback


def best_ladder_rank(match):
    players = match.get("players")
    if not isinstance(players, list) or len(players) != 2:
        return 0
    ranks = [player.get("eloRank") if isinstance(player, dict) else None for player in players]
    if any(type(rank) is not int or rank < 1 for rank in ranks):
        return 0
    return min(ranks)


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
