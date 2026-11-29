from collections import deque
from unittest.mock import Mock

import pytest

from mcsr_geoguessr import geoguessr
from mcsr_geoguessr.geoguessr import GeoGuessr, ImportError, parse_challenge, parse_rankings

CHALLENGE = parse_challenge("https://geoguessr.com/challenge/sample")


def item(name, score, **extra):
    return {"userId": name, "playerName": name, "totalScore": score, **extra}


class FakeHTTP:
    def __init__(self, *responses):
        self.responses = deque(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        assert kwargs.pop("headers") == {"Cookie": "_ncfa=fixture-cookie"}
        assert kwargs.pop("allow_redirects") is False
        assert 0 < kwargs.pop("timeout") <= 4
        self.calls.append((method, url.split("/api/v3")[1], kwargs))
        payload = self.responses.popleft()
        if isinstance(payload, int):
            return Mock(status_code=payload)
        return Mock(status_code=200, json=Mock(return_value=payload))


@pytest.mark.parametrize("url", [
    "https://www.geoguessr.com/challenge/AbC_1-2",
    "https://geoguessr.com/results/AbC_1-2/?friends=false",
])
def test_valid_url(url):
    result = parse_challenge(url)
    assert result.token == "AbC_1-2"
    assert result.url.startswith("https://www.geoguessr.com/")
    assert "?" not in result.url


@pytest.mark.parametrize("url", [
    "http://geoguessr.com/challenge/abc", "https://geoguessr.com.evil/challenge/abc",
    "https://geoguessr.com@evil.test/challenge/abc", "https://geoguessr.com:443/challenge/abc",
    "/challenge/abc", "https://geoguessr.com/challenge/",
    "https://geoguessr.com/challenge/abc/def", "https://geoguessr.com/results/a%2fb",
    "https://geoguessr.com/challenge/a\nb",
])
def test_invalid_url(url):
    with pytest.raises(ValueError, match="GeoGuessr HTTPS"):
        parse_challenge(url)


@pytest.mark.parametrize(("url", "valid"), [
    ("https://www.geoguessr.com/pins/runner.png", True),
    ("https://avatars.images.geoguessr.com/pins/runner.png", True),
    ("", False),
    ("javascript:alert(1)", False),
    ("//cdn.geoguessr.com/pin.png", False),
    ("http://cdn.geoguessr.com/pin.png", False),
    ("https://cdn.geoguessr.com.example.org/pin.png", False),
    ("https://fakegeoguessr.com/pin.png", False),
    ("https://cdn.geoguessr.com@example.org/pin.png", False),
    ("https://example.org\\@cdn.geoguessr.com/pin.png", False),
    ("https://cdn.geo\nguessr.com/pin.png", False),
])
def test_profile_and_rankings_validate_pin_urls(monkeypatch, url, valid):
    user = {"id": "runner", "nick": "Runner", "pin": {"url": url}}
    payload = {"user": user, "config": {"bio": {"text": "Hello"}}}
    monkeypatch.setattr(geoguessr.requests, "get", lambda *args, **kwargs: Mock(
        status_code=200, json=Mock(return_value=payload),
    ))
    expected = url if valid else None
    assert geoguessr.fetch_profile("runner") == ("Runner", "Hello", expected)
    player = dict(user, totalScoreInPoints=4200)
    for row in ({"player": player, "rank": 0}, {"game": {"player": player}}):
        assert parse_rankings([row])[0].avatar_url == expected


def test_cursor_and_nested_scores_preserve_api_order():
    http = FakeHTTP(
        {"items": [item("alice", 10)], "paginationToken": "next"},
        {"items": [
            item("bruno", {"amount": 40}),
            {"game": {"player": {"userId": "c", "playerName": "chloe", "totalScore": {"amount": 30}}}},
            {"game": {"totalScore": 20}, "playerName": "devon", "userId": "d"},
        ]},
    )
    rows = GeoGuessr("fixture-cookie", http=http).fetch(CHALLENGE)
    assert [(row.name, row.score, row.placement) for row in rows] == [
        ("alice", 10, 1), ("bruno", 40, 2), ("chloe", 30, 3), ("devon", 20, 4),
    ]
    assert http.calls == [
        ("GET", "/results/highscores/sample", {"params": {"friends": "false", "limit": 9999, "minRounds": 1}}),
        ("GET", "/results/highscores/sample", {"params": {"friends": "false", "limit": 9999, "minRounds": 1, "paginationToken": "next"}}),
    ]


def test_full_page_switches_to_offset_pagination(monkeypatch):
    monkeypatch.setattr(geoguessr, "HIGH_LIMIT", 2)
    http = FakeHTTP(
        {"items": [item("a", 30), item("b", 28)]},
        [item(str(n), 26 - n) for n in range(26)],
        {"items": [item("last", 0)]},
    )
    rows = GeoGuessr("fixture-cookie", http=http).fetch(CHALLENGE)
    assert (len(rows), rows[-1].placement) == (29, 29)
    assert [call[1] for call in http.calls[1:]] == [
        "/results/scores/sample/2/26", "/results/scores/sample/28/26",
    ]


def test_unordered_fixture_ties_and_explicit_placements():
    rows = parse_rankings([item("b", 3), item("a", 3), item("z", 4)])
    assert [(row.user_id, row.placement) for row in rows] == [("z", 1), ("a", 2), ("b", 3)]
    assert parse_rankings([item("a", 3, placement=5)])[0].placement == 5


def test_current_highscores_shape_and_nested_timeout_filtering():
    rows = parse_rankings([
        {"isIncognito": False, "game": {"player": {
            "id": "synthetic-timeout", "nick": "Timed Out", "totalScoreInPoints": 0,
            "guesses": [{"timedOut": True}, {"timedOut": True}],
        }}},
        {"isIncognito": False, "game": {"player": {
            "id": "synthetic-player", "nick": "Example Player", "totalScoreInPoints": 4200,
            "guesses": [{"timedOut": True}, {"timedOut": False}],
        }}},
    ], api_order=True)
    assert [(row.user_id, row.name, row.score, row.placement) for row in rows] == [
        ("synthetic-player", "Example Player", 4200, 2),
    ]


def test_legacy_fields_take_precedence_over_current_fields():
    rows = parse_rankings([item("legacy-player", {"amount": 100}, game={"player": {
        "id": "synthetic-player", "nick": "Example Player", "totalScoreInPoints": 4200,
    }})])
    assert (rows[0].user_id, rows[0].score) == ("legacy-player", 100)


@pytest.mark.parametrize("missing_field", ["id", "totalScoreInPoints"])
def test_current_highscores_shape_requires_player_id_and_score(missing_field):
    player = {"id": "synthetic-player", "nick": "Example Player", "totalScoreInPoints": 4200}
    del player[missing_field]
    with pytest.raises(ImportError, match="invalid player, score, or placement"):
        parse_rankings([{"id": "item-id", "game": {"id": "game-id", "player": player}}])


def test_timeout_play_is_opt_in_and_filters_all_timeout_runs():
    http = FakeHTTP({"items": []})
    assert GeoGuessr("fixture-cookie", http=http).fetch(CHALLENGE) == []
    assert len(http.calls) == 1

    http = FakeHTTP(
        {"items": []}, {"token": "game-token"}, {"state": "started"},
        {"state": "finished"},
        {"items": [
            item("timed-out", 0, game={"player": {"guesses": [{"timedOut": True}]}}),
            item("real", 6, guesses=[{"timedOut": True}, {"timedOut": False}]),
        ]},
    )
    rows = GeoGuessr("fixture-cookie", timeout_play=True, http=http).fetch(CHALLENGE)
    assert [row.user_id for row in rows] == ["real"]
    assert http.calls[1] == ("POST", "/challenges/sample", {})
    assert http.calls[2] == ("GET", "/games/game-token", {"params": {"client": "web"}})
    assert http.calls[3][2]["json"] == {"lat": 0, "lng": 0, "timedOut": True, "token": "game-token"}


def test_timeout_play_round_cap():
    http = FakeHTTP({"items": []}, {"token": "game-token"}, *[{"state": "started"}] * 20)
    with pytest.raises(ImportError, match="round limit"):
        GeoGuessr("fixture-cookie", timeout_play=True, http=http).fetch(CHALLENGE)
    assert len(http.calls) == 22


def test_bad_payload_and_repeated_cursor():
    with pytest.raises(ImportError, match="invalid player"):
        parse_rankings([item("a", {"amount": -1})])
    page = {"items": [], "paginationToken": "repeated"}
    with pytest.raises(ImportError, match="invalid pagination token"):
        GeoGuessr("fixture-cookie", http=FakeHTTP(page, page)).fetch(CHALLENGE)


def test_missing_cookie_and_upstream_auth():
    with pytest.raises(ImportError, match="cookie is not configured"):
        GeoGuessr("", http=FakeHTTP()).fetch(CHALLENGE)
    with pytest.raises(ImportError, match="rejected authentication"):
        GeoGuessr("fixture-cookie", http=FakeHTTP(401)).fetch(CHALLENGE)


def test_timeout_play_refetches_if_game_rejects_late_guess():
    http = FakeHTTP(
        {"items": []}, {"token": "game-token"}, {"state": "started"},
        409, {"items": [item("alice", 10)]},
    )
    rows = GeoGuessr("fixture-cookie", timeout_play=True, http=http).fetch(CHALLENGE)
    assert [row.user_id for row in rows] == ["alice"]


def test_profile_and_map_parsing():
    from mcsr_geoguessr.geoguessr import DEFAULT_MAP_ID, parse_map_id, parse_profile

    assert parse_profile("profile_id-42") == "profile_id-42"
    assert parse_profile("https://www.geoguessr.com/user/profile_id-42") == "profile_id-42"
    assert parse_profile("https://geoguessr.com/user/profile_id-42/stats?x=1") == "profile_id-42"
    assert parse_map_id(DEFAULT_MAP_ID) == DEFAULT_MAP_ID
    assert parse_map_id(f"https://www.geoguessr.com/maps/{DEFAULT_MAP_ID}?x=1") == DEFAULT_MAP_ID
    for url in (
        "https://geoguessr.com.example.org/user/profile",
        "https://geoguessr.com@example.org/user/profile",
        "https://example.org@geoguessr.com/user/profile",
        "http://geoguessr.com/user/profile",
        "https://geoguessr.com/user/",
        "https://geoguessr.com/user/profile%2Fextra",
    ):
        with pytest.raises(ValueError):
            parse_profile(url)
    with pytest.raises(ValueError):
        parse_map_id(f"https://example.org/maps/{DEFAULT_MAP_ID}")


def test_highscores_parses_optional_round_data_without_renumbering():
    game = {
        "roundCount": 5,
        "rounds": [
            {"lat": 23.112345, "lng": 109.75},
            {"lat": float("nan"), "lng": 20},
            {"lat": -90, "lng": 180},
            {"lat": True, "lng": 10},
            {"lat": 10, "lng": -180.1},
        ],
        "player": {
            "id": "runner", "nick": "Runner", "totalScoreInPoints": 3259,
            "guesses": [
                {"lat": 24.99876, "lng": -104.25, "roundScore": {"amount": 1250}},
                {"roundScoreInPoints": 2009},
                {"lat": 0, "lng": 0},
                {"lat": 91, "lng": 10, "roundScore": {"amount": True}},
                {"lat": 0, "lng": 0, "roundScoreInPoints": 0, "timedOut": True},
            ],
        },
    }
    items = [
        {"game": game},
        {"game": {"player": {
            "id": "timeout", "nick": "Timeout", "totalScoreInPoints": 0,
            "guesses": [{"timedOut": True}],
        }}},
    ]
    rows = GeoGuessr("fixture-cookie", http=FakeHTTP({"items": items})).fetch(CHALLENGE)
    assert [(point.round_index, point.lat, point.lng) for point in rows.locations] == [
        (1, 23.112345, 109.75), (3, -90.0, 180.0),
    ]
    assert len(rows) == 1
    assert rows[0].score == 3259
    assert [(round_.round_index, round_.score, round_.guess) for round_ in rows[0].rounds] == [
        (1, 1250, geoguessr.Coordinates(1, 24.99876, -104.25)),
        (2, 2009, None),
        (3, None, geoguessr.Coordinates(3, 0.0, 0.0)),
        (5, 0, None),
    ]
    assert geoguessr.parse_locations(items) == rows.locations
