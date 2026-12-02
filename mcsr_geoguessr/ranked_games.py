from dataclasses import dataclass
from time import monotonic
from uuid import UUID

import requests

from .minecraft import GAPCHECK_URL, RANKED_API, gapcheck_seeds


@dataclass(frozen=True)
class RankedMatch:
    id: int
    timestamp: int
    players: frozenset[str]
    set_seed_any_percent: bool


@dataclass(frozen=True)
class Attempt:
    match_id: int
    time_ms: int | None


def read_match(data):
    try:
        match_id, timestamp = data["id"], data["date"]
        if type(match_id) is not int or not 0 < match_id < 2**63 or type(timestamp) is not int:
            raise ValueError()
        seed = data.get("seed") or {}
        return RankedMatch(
            match_id, timestamp, frozenset(UUID(player["uuid"]).hex for player in data["players"]),
            data["type"] == 3 and not data.get("decayed") and (data.get("category") or "ANY") == "ANY"
            and (data.get("gameMode") or "default") == "default" and not seed.get("id"),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("Ranked returned incomplete match information. Try again shortly.") from None


def request_json(url, deadline, *, params=None, allow_missing=False):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ValueError("The match lookup timed out. Try again shortly.")
    try:
        response = requests.get(url, params=params, timeout=min(remaining, 3))
        if allow_missing and response.status_code in {400, 404}:
            return None
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            return data
    except (requests.RequestException, ValueError):
        pass
    raise ValueError("The match lookup service is unavailable. Try again shortly.")


def match_detail(match_id, deadline):
    payload = request_json(f"{RANKED_API}/matches/{match_id}", deadline, allow_missing=True)
    if payload is None or payload.get("data") is None:
        raise ValueError(f"Ranked match #{match_id} is unavailable.")
    data = payload["data"]
    match = read_match(data)
    if match.id != match_id:
        raise ValueError("Ranked returned a different match. Try again shortly.")
    return match, data


def validate_review_match(match_id, start, end):
    match, _ = match_detail(match_id, monotonic() + 5)
    if not match.set_seed_any_percent or not start <= match.timestamp < end:
        raise ValueError("Choose an Any% set-seed Ranked private-room match from that challenge date.")


def day_matches(player_uuid, season, start, end, deadline):
    candidates = []
    cursor = None
    for _ in range(10):
        params = {"type": 3, "sort": "newest", "count": 100, "season": season}
        if cursor is not None:
            params["before"] = cursor
        payload = request_json(f"{RANKED_API}/users/{player_uuid}/matches", deadline, params=params,
                               allow_missing=True)
        if payload is None:
            raise ValueError("Ranked has no match history for this Minecraft account yet.")
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise ValueError("Ranked returned incomplete match history. Try again shortly.")
        page = [read_match(row) for row in rows]
        if cursor is not None and any(match.id >= cursor for match in page):
            break
        candidates.extend(match for match in page if start <= match.timestamp < end
                          and player_uuid in match.players and match.set_seed_any_percent)
        if len(rows) < 100 or any(match.timestamp < start for match in page):
            return candidates
        cursor = min(match.id for match in page)
    raise ValueError("Ranked match history could not be checked back to the start of the day.")


def relevant_seasons(start, deadline):
    params = {"type": 3, "count": 1}
    for _ in range(8):
        payload = request_json(f"{RANKED_API}/matches", deadline, params=params)
        rows = payload.get("data")
        if not isinstance(rows, list):
            break
        if rows:
            latest = rows[0]
            if not isinstance(latest, dict):
                break
            season = latest.get("season")
            timestamp = latest.get("date")
            if type(timestamp) is not int or type(season) is not int or season < 1 or season != params.get("season", season):
                break
            if timestamp < start:
                return
            yield season
        else:
            season = params.get("season")
            if season is None:
                break
        if season == 1:
            return
        params["season"] = season - 1
    raise ValueError("Ranked match history could not be checked back to the start of the day.")


def first_daily_attempt(player_uuid, start, end, seeds, reviews):
    deadline = monotonic() + 12
    candidates = [match for season in relevant_seasons(start, deadline)
                  for match in day_matches(player_uuid, season, start, end, deadline)]
    for candidate in sorted(candidates, key=lambda match: (match.timestamp, match.id)):
        matches_seed = reviews.get(candidate.id)
        if matches_seed is None:
            payload = request_json(f"{GAPCHECK_URL}/api/matches/{candidate.id}", deadline, allow_missing=True)
            actual = gapcheck_seeds(payload.get("match"), candidate.id) if payload else None
            if actual is None:
                raise ValueError(f"Match #{candidate.id} needs an organizer seed review before fetch can continue.")
            matches_seed = actual == seeds
        if matches_seed:
            match, data = match_detail(candidate.id, deadline)
            if not match.set_seed_any_percent or not start <= match.timestamp < end or player_uuid not in match.players:
                raise ValueError("Ranked returned conflicting match information. Try again shortly.")
            try:
                times = [row["time"] for row in data["completions"] if UUID(row["uuid"]).hex == player_uuid]
                if len(times) > 1 or any(type(time) is not int or not 0 < time < 2**31 for time in times):
                    raise ValueError()
            except (KeyError, TypeError, ValueError, AttributeError):
                raise ValueError("Ranked returned incomplete finish data. Try again shortly.") from None
            return Attempt(match.id, times[0] if times else None)
    raise ValueError("No Ranked private-room game with the daily seed was found for this date.")
