from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import requests
import pytest

from mcsr_geoguessr.minecraft import AUTH_URL, GAPCHECK_URL, RANKED_API, recent_ranked_seed, redeem_minecraft_code
from mcsr_geoguessr.ranked_games import Attempt, first_daily_attempt
from mcsr_geoguessr.scoring import minecraft_points


def test_random_seed_requires_recent_ranked_match_with_playable_seeds(monkeypatch):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    sampled = iter([10, 11, 12, 13])
    checked = []

    def get(url, *, params, timeout):
        assert 0 < timeout <= 2
        if url == f"{RANKED_API}/matches":
            assert params == {"type": 2, "count": 100, "sort": "newest"}
            payload = {"data": []}
        elif url == f"{GAPCHECK_URL}/api/matches/random":
            assert params == {"seedType": "RANDOM"}
            payload = {"matchId": next(sampled)}
        else:
            match_id = int(url.rsplit("/", 1)[1])
            checked.append((url, match_id))
            if url.startswith(GAPCHECK_URL):
                payload = {"match": {"matchId": match_id, "rollable": True,
                                     "overworldSeed": "-5", "netherSeed": "0", "endSeed": "-5",
                                     "rngSeed": {"seed": "-5", "matches": 1, "total": 1}}}
            else:
                payload = {"data": {"id": match_id, "type": 3 if match_id == 12 else 2,
                                    "forfeited": False, "decayed": False,
                                    "date": int((now - timedelta(days=15 if match_id == 11 else 1)).timestamp())}}
        return Mock(json=Mock(return_value=payload))

    monkeypatch.setattr("mcsr_geoguessr.minecraft.requests.get", get)
    assert recent_ranked_seed(now, {10}) == (13, {"overworld": -5, "nether": 0, "end": -5, "rng": -5})
    assert checked == [(f"{host}/{path}/{match_id}", match_id) for match_id in (11, 12, 13)
                       for host, path in ((GAPCHECK_URL, "api/matches"), (RANKED_API, "matches"))]


def test_seed_lookup_prefers_the_ranked_feed_outside_the_top_100(monkeypatch):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    recent = {"type": 2, "forfeited": False, "decayed": False, "date": int(now.timestamp()) - 60}
    lower_ranked = [{"eloRank": 101}, {"eloRank": 900}]
    matches = [
        {**recent, "id": 10, "players": lower_ranked},
        {**recent, "id": 11, "players": [{"eloRank": 100}, {"eloRank": 900}]},
        {**recent, "id": 12, "players": lower_ranked},
    ]
    match = {"matchId": 12, "rollable": True, "players": lower_ranked,
             "overworldSeed": "-5", "netherSeed": "0", "endSeed": "-5",
             "rngSeed": {"seed": "-5", "matches": 1, "total": 1}}
    responses = {
        f"{RANKED_API}/matches": {"data": matches},
        f"{GAPCHECK_URL}/api/matches/12": {"match": match},
    }

    def get(url, **kwargs):
        return Mock(json=Mock(return_value=responses[url]))

    monkeypatch.setattr("mcsr_geoguessr.minecraft.requests.get", get)
    assert recent_ranked_seed(now, {10}) == (12, {"overworld": -5, "nether": 0, "end": -5, "rng": -5})


def test_seed_lookup_returns_no_candidate_when_upstream_is_unavailable(monkeypatch):
    monkeypatch.setattr("mcsr_geoguessr.minecraft.requests.get", Mock(side_effect=requests.Timeout))
    assert recent_ranked_seed(datetime.now(timezone.utc), set()) is None


def test_minecraft_scoring_uses_places_and_field_size():
    assert minecraft_points(1, 1) == 5000
    assert [minecraft_points(place, 3) for place in (1, 2, 3)] == [5000, 3333, 1666]


def test_minecraft_account_redemption_checks_origin_and_rejects_test_identity(monkeypatch):
    response = Mock(status_code=200)
    response.json.return_value = {"status": "success", "uuid": "e9cb13ee-14ea-4a00-bea8-9f6347444106",
                                  "username": "Runner"}
    get = Mock(return_value=response)
    monkeypatch.setattr("mcsr_geoguessr.minecraft.requests.get", get)
    assert redeem_minecraft_code("012345", "https://scoreboard.example") == (
        "e9cb13ee14ea4a00bea89f6347444106", "Runner",
    )
    get.assert_called_once_with(f"{AUTH_URL}/token/012345", params={"origin": "https://scoreboard.example"},
                                timeout=5, allow_redirects=False)
    response.json.return_value.update({"uuid": "069a79f4-44e9-4726-a5be-fca90e38aaf5", "username": "Notch"})
    with pytest.raises(ValueError, match="unavailable"):
        redeem_minecraft_code("012345", "https://scoreboard.example")


@pytest.mark.parametrize(("outcome", "completion", "expected", "expected_id"), [
    ("drawn", None, 900_000, 180),
    ("forfeited", None, 900_000, 180),
    ("finished", 1_200_000, 900_000, 200),
    ("finished", 240_000, 240_000, 200),
])
def test_ranked_lookup_checks_earliest_matching_game_across_pages_and_seasons(
    monkeypatch, outcome, completion, expected, expected_id,
):
    uuid = "e9cb13ee14ea4a00bea89f6347444106"
    other = "f0cb13ee14ea4a00bea89f6347444106"
    start, end = 1000, 2000
    daily_seeds = {"overworld": 4, "nether": 1, "end": 4, "rng": 4}
    requested_details = []

    def match(match_id, timestamp, season=12, *, filtered=False):
        return {"id": match_id, "date": timestamp, "type": 3, "season": season,
                "players": [{"uuid": uuid}, {"uuid": other}], "category": "ANY",
                "seed": {"id": "filtered"} if filtered else {"id": None}}

    def request(url, deadline, *, params=None, allow_missing=False):
        if url == f"{RANKED_API}/matches":
            season = params.get("season", 12)
            return {"data": [match(1000 * season, {12: 1950, 11: 1090, 10: 500}[season], season)]}
        if url == f"{RANKED_API}/users/{uuid}/matches":
            if params["season"] == 11:
                return {"data": [match(180, 1090, 11), match(179, 1015, 11)]}
            if "before" in params:
                assert params["before"] == 201
                return {"data": [match(200, 1300)]}
            return {"data": [match(value, 1950, filtered=True) for value in range(300, 200, -1)]}
        match_id = int(url.rsplit("/", 1)[1])
        if url.startswith(GAPCHECK_URL):
            if match_id == 179 or match_id == 180 and expected_id == 200:
                return {"match": {"matchId": match_id, "overworldSeed": "8", "netherSeed": "1",
                                  "endSeed": "8", "rngSeed": {"seed": "8", "matches": 1, "total": 1}}}
            if match_id == 200:
                return {"match": {"matchId": match_id, "overworldSeed": "4", "netherSeed": "1",
                                  "endSeed": "4", "rngSeed": {"seed": "4", "matches": 1, "total": 1}}}
            return {"match": {"matchId": match_id, "overworldSeed": ""}}
        requested_details.append(match_id)
        assert match_id == expected_id
        candidate = match(180, 1090, 11) if match_id == 180 else match(200, 1300)
        data = {**candidate, "result": {"uuid": None if outcome == "drawn" else other, "time": 120000},
                "forfeited": outcome == "forfeited"}
        if outcome != "forfeited":
            data["completions"] = [{"uuid": uuid, "time": completion}] if completion else []
        return {"data": data}

    monkeypatch.setattr("mcsr_geoguessr.ranked_games.request_json", request)
    assert first_daily_attempt(uuid, start, end, daily_seeds, {}) == Attempt(expected_id, expected)
    assert requested_details == [expected_id]
