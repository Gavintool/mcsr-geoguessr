import base64
import json
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from threading import Barrier
from unittest.mock import Mock

import pytest
from itsdangerous import TimestampSigner
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from mcsr_geoguessr.account import AVATAR_UPLOAD_LIMIT, parse_display_name
from mcsr_geoguessr.app import CONNECT_ATTEMPTS, DEFAULT_ORGANIZER_ID, create_app
from mcsr_geoguessr.geoguessr import ImportError as RankingsError, parse_challenge, parse_rankings
from mcsr_geoguessr.models import (
    ConnectVerification, Day, DayLocation, Membership, MinecraftAccount, MinecraftAttempt,
    MinecraftChallenge, MinecraftResult, Player, PlayerAvatar, Result,
    ResultRound, Team, User, write_session,
)
from mcsr_geoguessr.minecraft import GAPCHECK_URL, RANKED_API
from mcsr_geoguessr.scoring import dilute, team_day_score
from mcsr_geoguessr.store import import_day

DATE = "2026-11-29"
LINK = "https://www.geoguessr.com/challenge/sample"


def unexpected_http(*args, **kwargs):
    pytest.fail("Unexpected GeoGuessr HTTP request")


@pytest.fixture
def setup_app(monkeypatch, tmp_path):
    monkeypatch.setattr("mcsr_geoguessr.app.load_dotenv", lambda: None)
    monkeypatch.delenv("GEOGUESSR_ORGANIZER_ID", raising=False)
    monkeypatch.delenv("GEOGUESSR_RANKINGS_CACHE_SECONDS", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr("mcsr_geoguessr.geoguessr.requests.request", unexpected_http)
    monkeypatch.setattr("mcsr_geoguessr.geoguessr.requests.get", unexpected_http)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("SEED_DEMO", "false")
    monkeypatch.setenv("MCSR_AUTO_SEED", "false")
    monkeypatch.setenv("GEOGUESSR_NCFA", "")
    monkeypatch.setenv("GEOGUESSR_TIMEOUT_PLAY", "false")
    monkeypatch.setenv("DAY_TIMEZONE", "America/New_York")
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("ADMIN_KEY", key)
    return key


def csrf(client, path="/admin"):
    return re.search(rb'name="csrf" value="([^"]+)"', client.get(path).data)[1].decode()


def team_points(page, name, points):
    assert re.search(
        rf'<summary>{re.escape(name)}\s*<.*?</summary>.*?</details>\s*</td>\s*<td class="num">{points:,}<',
        page.get_data(as_text=True), re.S,
    )


@pytest.fixture
def minecraft_clock(monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz):
            return cls.current.astimezone(tz)

    monkeypatch.setattr("mcsr_geoguessr.app.datetime", Clock)
    return Clock


def test_minecraft_scheduling_times_combined_standings_and_archive(setup_app, minecraft_clock, monkeypatch):
    app = create_app()
    engine = app.extensions["scoreboard_db"]
    organizer, runner, guest = (app.test_client() for _ in range(3))
    organizer.post("/admin/login", data={"key": setup_app, "csrf": csrf(organizer)})
    with write_session(engine) as db:
        db.add_all([Player(user_id="runner", display_name="Runner"), Player(user_id="rival", display_name="Rival"),
                    Player(user_id="dnf", display_name="DNF runner"), Team(id=1, name="Red", name_key="red")])
        db.flush()
        db.add_all([User(id=10, geoguessr_user_id="runner", status="approved"),
                    Membership(player_id="runner", team_id=1),
                    Membership(player_id="rival", team_id=1),
                    Membership(player_id="dnf", team_id=1),
                    MinecraftAccount(player_id="rival", uuid="a" * 32, username="Rival"),
                    MinecraftAccount(player_id="dnf", uuid="b" * 32, username="DnfRunner")])
    with runner.session_transaction() as browser:
        browser.update(geoguessr_verified=True, user_id=10)

    token = csrf(runner, "/profile")
    link_path = "/profile/minecraft/link"
    get = Mock(return_value=Mock(status_code=403))
    monkeypatch.setattr("mcsr_geoguessr.minecraft.requests.get", get)
    assert guest.post(link_path, data={"csrf": csrf(guest), "code": "012345"}).status_code == 403
    assert runner.post(link_path, data={"code": "012345"}).status_code == 403
    invalid = runner.post(link_path, data={"csrf": token, "code": "12345"}, follow_redirects=True)
    assert b"Enter the six-digit code" in invalid.data
    get.assert_not_called()
    expired = runner.post(link_path, data={"csrf": token, "code": "999999"}, follow_redirects=True)
    assert b"invalid, expired, or already used" in expired.data
    get.reset_mock()
    get.return_value = Mock(status_code=200, json=Mock(return_value={
        "status": "success", "uuid": "e9cb13ee-14ea-4a00-bea8-9f6347444106", "username": "Runner",
    }))
    verified = runner.post(link_path, data={"csrf": token, "code": "012345"}, follow_redirects=True)
    assert b"Linked as <strong>Runner</strong>" in verified.data
    assert b'name="code"' not in verified.data
    assert all("012345" not in response.location for response in verified.history)
    get.assert_called_once_with("https://auth.aristois.net/token/012345", params={"origin": "http://localhost"},
                                timeout=5, allow_redirects=False)

    day = (minecraft_clock.current + timedelta(days=1)).date()
    schedule = {"day": day.isoformat(), "overworld": "-9223372036854775808", "nether": "0"}
    board_path = f"/days/{day}"
    result_path = f"{board_path}/minecraft/result"
    assert f'value="{day}"'.encode() in organizer.get("/admin").data
    assert guest.post("/admin/minecraft", data=schedule).status_code == 403
    seed_form = {**schedule, "csrf": csrf(organizer)}
    assert organizer.post("/admin/minecraft", data=seed_form).status_code == 303
    assert b"-9223372036854775808" not in runner.get(board_path).data

    minecraft_clock.current += timedelta(days=1)
    day_page = runner.get(board_path).data
    token = re.search(rb'name="csrf" value="([^"]+)"', day_page)[1].decode()
    revision = re.search(rb'name="revision" value="([^"]+)"', day_page)[1].decode()
    assert b"-9223372036854775808" in day_page and b"<code>0</code>" in day_page
    assert b"Fetch game" in day_page and b'name="time"' not in day_page
    assert b"-9223372036854775808" not in guest.get(board_path).data
    assert guest.post(result_path, data={"csrf": csrf(guest, "/connect")}).status_code == 403
    assert runner.post(result_path).status_code == 403
    result_form = {"csrf": token, "revision": revision}
    assert b"current Minecraft seed" in runner.post(result_path, data={
        **result_form, "revision": "stale",
    }, follow_redirects=True).data

    uuid = "e9cb13ee14ea4a00bea89f6347444106"
    match = {"id": 55, "date": int(minecraft_clock.current.timestamp()), "season": 12, "type": 3,
             "players": [{"uuid": uuid}], "seed": None}

    def ranked_response(url, **kwargs):
        if url == f"{RANKED_API}/matches":
            previous = {**match, "date": match["date"] - 86400, "season": 11}
            return Mock(json=Mock(return_value={"data": [previous if "season" in kwargs["params"] else match]}))
        if url == f"{RANKED_API}/users/{uuid}/matches":
            return Mock(json=Mock(return_value={"data": [match]}))
        if url == f"{GAPCHECK_URL}/api/matches/55":
            return Mock(json=Mock(return_value={"match": {
                "matchId": 55, "overworldSeed": schedule["overworld"], "netherSeed": schedule["nether"],
                "endSeed": schedule["overworld"], "rngSeed": {"seed": schedule["overworld"], "matches": 1, "total": 1},
            }}))
        assert url == f"{RANKED_API}/matches/55"
        return Mock(json=Mock(return_value={"data": {
            **match, "completions": [{"uuid": uuid, "time": 1_200_000}],
        }}))

    get = Mock(side_effect=ranked_response)
    monkeypatch.setattr("mcsr_geoguessr.ranked_games.requests.get", get)
    with write_session(engine) as db:
        db.add(MinecraftResult(day=day, player_id="runner", time_ms=1_000))
    assert b"Self-reported" in guest.get(f"{board_path}/leaderboards").data
    assert b"Review a Ranked match seed" not in organizer.get("/admin").data
    saved = runner.post(result_path, data={**result_form, "time": "1:00"}, follow_redirects=True)
    assert b"Your first Minecraft attempt is saved." in saved.data
    assert b"Scored time 15:00.000." in saved.data
    with Session(engine) as db:
        assert db.get(MinecraftAttempt, (day, "runner")).time_ms == 900_000
    get.reset_mock()
    assert b"Your first Minecraft attempt is already saved." in runner.post(
        result_path, data=result_form, follow_redirects=True,
    ).data
    get.assert_not_called()
    assert b"seed is locked" in organizer.post("/admin/minecraft", data={
        **seed_form, "nether": "999",
    }, follow_redirects=True).data

    with write_session(engine) as db:
        import_day(db, day, parse_challenge(LINK), parse_rankings([
            {"userId": "runner", "playerName": "Runner", "totalScore": 25000},
        ]))
        db.add_all([MinecraftAttempt(day=day, player_id="rival", match_id=55, time_ms=600_000),
                    MinecraftAttempt(day=day, player_id="dnf", match_id=55)])
    page = guest.get(f"{board_path}/leaderboards")
    team_points(page, "Red", 14166)
    assert b"15:00.000" in page.data and b"20:00.000" not in page.data and b"0:01.000" not in page.data and b"Self-reported" not in page.data
    assert b"2,500 GeoGuessr" in page.data and b"11,666 Minecraft" in page.data
    assert b"5,000</summary>" in page.data
    for path in ("/", board_path, f"{board_path}/leaderboards"):
        standings = guest.get(path)
        assert standings.status_code == 200
        assert b'id="minecraft-standings"' in standings.data
        team_times = standings.data.split(b'<h2 id="minecraft-team-times-heading">')[1].split(b"</table>")[0]
        assert re.search(rb'<td>Red\s*<.*?</td>\s*<td class="num">3</td>\s*<td class="num">40:00\.000</td>',
                         team_times, re.S)
        assert team_times.count(b"https://mc-heads.net/avatar/") == 3
        assert f'src="https://mc-heads.net/avatar/{uuid}/64"'.encode() in team_times
        individual_times = standings.data.split(b'<h2 id="minecraft-standings-heading">')[1].split(b"</table>")[0]
        assert individual_times.count(b"https://mc-heads.net/avatar/") == 3

    minecraft_clock.current += timedelta(days=1)
    archive = guest.get("/archive").data
    assert f'href="{board_path}"'.encode() in archive
    assert b"14,166 pts" in archive and b'<td class="num">3</td>' in archive
    assert organizer.post("/admin/daily/reset", data={
        "day": day.isoformat(), "confirm": "yes", "csrf": csrf(organizer),
    }).status_code == 303
    with Session(engine) as db:
        assert db.get(MinecraftChallenge, day) is None and db.get(MinecraftAttempt, (day, "runner")) is None
        assert db.get(MinecraftResult, (day, "runner")) is None
        assert db.get(MinecraftAccount, "runner").username == "Runner"
    assert board_path.encode() not in guest.get("/archive").data


def test_public_standings_never_render_player_supplied_avatar_urls(setup_app):
    app = create_app()
    guest = app.test_client()
    day = date.fromisoformat(DATE)
    custom_url = "https://example.org/custom-portrait.png"
    provider_url = "https://cdn.geoguessr.com/pins/provider.png"
    with write_session(app.extensions["scoreboard_db"]) as db:
        import_day(db, day, parse_challenge(LINK), parse_rankings([
            {"userId": "linked", "playerName": "Linked Portrait", "totalScore": 20000},
            {"userId": "uploaded", "playerName": "Uploaded Portrait", "totalScore": 15000},
            {"userId": "provider", "playerName": "Provider Portrait", "totalScore": 10000},
        ]))
        db.add(Team(id=1, name="Red", name_key="red"))
        db.get(Player, "linked").custom_avatar_url = custom_url
        db.get(Player, "uploaded").custom_avatar_url = custom_url
        db.get(Player, "provider").avatar_url = provider_url
        db.flush()
        db.add_all([Membership(player_id=player_id, team_id=1)
                    for player_id in ("linked", "uploaded", "provider")])
        db.add(PlayerAvatar(player_id="uploaded", mime_type="image/png", image_data=b"stored",
                            content_hash="a" * 64))

    for path in (f"/days/{DATE}", f"/days/{DATE}/leaderboards"):
        response = guest.get(path)
        assert response.status_code == 200
        assert custom_url.encode() not in response.data
        assert b'<span aria-hidden="true">LP</span>' in response.data
        assert f'src="/avatars/uploaded?v={"a" * 64}"'.encode() in response.data
        assert f'src="{provider_url}"'.encode() in response.data


def test_minecraft_auto_seed_is_saved_once_and_manual_seed_takes_precedence(setup_app, minecraft_clock, monkeypatch):
    monkeypatch.setenv("MCSR_AUTO_SEED", "true")
    lookup = Mock(return_value=(123, {"overworld": 55, "nether": 6, "end": 55, "rng": 55}))
    monkeypatch.setattr("mcsr_geoguessr.app.recent_ranked_seed", lookup)
    app = create_app()
    admin = app.test_client()
    admin.post("/admin/login", data={"key": setup_app, "csrf": csrf(admin)})
    assert b"/m/123" in admin.get("/").data
    second = create_app().test_client()
    assert b"Minecraft times" in second.get("/leaderboards").data
    assert b"/m/123" not in second.get("/").data
    lookup.assert_called_once()

    tomorrow = (minecraft_clock.current + timedelta(days=1)).date()
    admin.post("/admin/minecraft", data={"day": tomorrow.isoformat(), "overworld": "999", "csrf": csrf(admin)})
    minecraft_clock.current += timedelta(days=1)
    assert b"<code>999</code>" in admin.get("/").data
    assert b"/m/123" not in admin.get("/").data
    lookup.assert_called_once()


@pytest.mark.parametrize("midnight", (
    datetime(2026, 7, 1, 4, tzinfo=timezone.utc),
    datetime(2026, 12, 1, 5, tzinfo=timezone.utc),
))
def test_background_worker_publishes_both_dailies_at_eastern_midnight(
    setup_app, minecraft_clock, monkeypatch, midnight,
):
    previous_day = midnight.date() - timedelta(days=1)
    minecraft_clock.current = midnight - timedelta(seconds=20)
    monkeypatch.setenv("MCSR_AUTO_SEED", "true")
    monkeypatch.setenv("GEOGUESSR_NCFA", "fixture-cookie")
    worker = Mock()
    monkeypatch.setattr("mcsr_geoguessr.app.Thread", worker)
    seeds = {"overworld": 55, "nether": 6, "end": 55, "rng": 55}
    ranked = Mock(side_effect=[(123, seeds), (124, seeds)])
    monkeypatch.setattr("mcsr_geoguessr.app.recent_ranked_seed", ranked)
    create = Mock(side_effect=[
        parse_challenge("https://www.geoguessr.com/challenge/previous"),
        parse_challenge("https://www.geoguessr.com/challenge/current"),
    ])
    app = create_app(create_challenge=create, fetch_rankings=lambda _: [], schedule_dailies=True)
    engine = app.extensions["scoreboard_db"]

    waits = iter([20, 60])

    def advance(seconds):
        with Session(engine) as db:
            assert db.get(Day, previous_day).challenge_token == "previous"
            assert db.get(MinecraftChallenge, previous_day).match_id == 123
            if minecraft_clock.current < midnight:
                assert db.get(Day, midnight.date()) is None
                assert db.get(MinecraftChallenge, midnight.date()) is None
            else:
                assert db.get(Day, midnight.date()).challenge_token == "current"
                assert db.get(MinecraftChallenge, midnight.date()).match_id == 124
        assert seconds == next(waits)
        minecraft_clock.current += timedelta(seconds=seconds)

    monkeypatch.setattr("mcsr_geoguessr.app.sleep", advance)
    worker.return_value.start.assert_called_once()
    with pytest.raises(StopIteration):
        worker.call_args.kwargs["target"]()
    assert create.call_count == ranked.call_count == 2


def test_demo_public_and_empty_day(setup_app, monkeypatch):
    monkeypatch.setenv("SEED_DEMO", "1")
    first = create_app()
    app = create_app()
    with Session(app.extensions["scoreboard_db"]) as db:
        assert len(db.scalars(select(Day)).all()) == 1
    first.extensions["scoreboard_db"].dispose()
    client = app.test_client()
    page = client.get("/").get_data(as_text=True)
    assert '<h2 id="podium-heading">Team podium</h2>' in page
    assert re.search(r'podium-place-1.*?<strong class="podium-name">Red</strong>.*?2,481 pts', page, re.S)
    assert "exampletoken" not in page
    team_points(client.get("/"), "Red", 2481)
    assert '<table aria-labelledby="rankings-heading">' not in page
    assert '<td class="standing-team-column unmapped">—</td>' in client.get("/leaderboards").get_data(as_text=True)
    empty = client.get("/days/2000-01-01").get_data(as_text=True)
    assert "The podium will appear when a team posts a result." in empty
    assert "No scores yet." in empty
    assert client.get("/days/20000101").status_code == 404
    assert client.get("/health").data == b"ok\n"


def test_no_admin_key(setup_app, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "")
    client = create_app().test_client()
    assert client.get("/").status_code == 200
    assert b"Emergency organizer login" not in client.get("/admin").data
    for route in ("login", "challenge", "teams", "memberships"):
        assert client.post(f"/admin/{route}", headers={"X-Admin-Key": setup_app}).status_code == 403


def test_login_and_csrf(setup_app):
    client = create_app().test_client()
    assert b"Save and refresh rankings" not in client.get("/admin").data
    for route in ("challenge", "teams", "memberships"):
        assert client.post(f"/admin/{route}").status_code == 403
    assert client.post("/admin/login", data={"key": setup_app}).status_code == 403
    response = client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)},
                           follow_redirects=True)
    assert b"Save and refresh rankings" in response.data
    assert "HttpOnly" in response.history[0].headers["Set-Cookie"]
    assert response.headers["Cache-Control"] == "no-store"
    assert client.post("/admin/teams", data={"name": "Red"}).status_code == 403
    assert client.post("/admin/teams", data={"name": "Red", "csrf": csrf(client)}).status_code == 303


def test_missing_geoguessr_cookie(setup_app):
    client = create_app().test_client()
    response = client.post("/admin/challenge", data={"day": DATE, "url": LINK},
                           headers={"Authorization": f"Bearer {setup_app}"}, follow_redirects=True)
    assert b"The GeoGuessr cookie is not configured." in response.data
    assert b"sample" not in client.get(f"/days/{DATE}").data


def test_import_refresh_assignment_and_unassignment(setup_app):
    scores = {"Alice": 1100, "Bruno": 2300, "Chloe": 5000}

    def fetch(challenge):
        assert challenge.token == "sample"
        return parse_rankings([
            {"userId": name.lower(), "playerName": name, "totalScore": {"amount": score}}
            for name, score in scores.items()
        ])

    app = create_app(fetch_rankings=fetch)
    client = app.test_client()
    login = client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    assert login.status_code == 303
    token = csrf(client)
    today = re.search(rb'id="reset-day"[^>]+value="([^"]+)"', client.get("/admin").data)[1].decode()
    challenge = {"day": today, "url": LINK, "csrf": token}
    assert client.post("/admin/challenge", data=challenge).status_code == 303
    for name in ("Red", "rED"):
        assert client.post("/admin/teams", headers={"X-Admin-Key": setup_app},
                           data={"name": name}).status_code == 303

    engine = app.extensions["scoreboard_db"]
    with Session(engine) as db:
        teams = db.scalars(select(Team)).all()
        assert len(teams) == 1
        team_id = teams[0].id
    for player in ("alice", "bruno"):
        assert client.post("/admin/memberships",
                           data={"player_id": player, "team_id": team_id, "csrf": token}).status_code == 303
    assert client.post("/admin/memberships", data={
        "player_id": "alice", "team_id": team_id + 1, "csrf": token,
    }).status_code == 404
    page = f"/days/{today}"
    team_points(client.get(page), "Red", 340)
    assert b"Chloe" in client.get(page).data
    scores["Alice"] = 6000
    client.post("/admin/challenge", data=challenge)
    team_points(client.get(page), "Red", 830)
    with Session(engine) as db:
        results = {row.player_id: row for row in db.scalars(select(Result))}
        assert len(results) == 3
        assert (results["alice"].total_score, results["alice"].placement) == (6000, 1)

    client.post("/admin/memberships", data={"player_id": "bruno", "team_id": "", "csrf": token})
    team_points(client.get(page), "Red", 600)


def test_failed_refresh_preserves_existing_challenge(setup_app):
    def fetch(challenge):
        if challenge.token != "sample":
            raise RankingsError("Offline.")
        return parse_rankings([{"userId": "a", "playerName": "Alice", "totalScore": 3000}])

    client = create_app(fetch_rankings=fetch).test_client()
    headers = {"X-Admin-Key": setup_app}
    client.post("/admin/challenge", data={"day": DATE, "url": LINK}, headers=headers)
    response = client.post("/admin/challenge", data={"day": DATE, "url": LINK + "2"},
                           headers=headers, follow_redirects=True)
    assert b"Offline." in response.data
    assert LINK.encode() not in client.get(f"/days/{DATE}").data
    assert client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)}).status_code == 303
    assert LINK.encode() in client.get(f"/days/{DATE}").data


def test_scoring():
    assert dilute(19318) == 1931
    assert dilute(9) == 0
    assert team_day_score(iter([12, 45, 3])) == 5
    assert team_day_score([]) == 0


def test_replacing_challenge_clears_previous_rankings(setup_app):
    def fetch(challenge):
        if challenge.token == "sample":
            return parse_rankings([{"userId": "a", "playerName": "Alice", "totalScore": 1000}])
        return []

    client = create_app(fetch_rankings=fetch).test_client()
    headers = {"X-Admin-Key": setup_app}
    for url in (LINK, LINK + "2"):
        assert client.post("/admin/challenge", data={"day": DATE, "url": url}, headers=headers).status_code == 303
    assert client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)}).status_code == 303
    page = client.get(f"/days/{DATE}").data
    assert (LINK + "2").encode() in page
    assert b"No scores yet" in page


@pytest.fixture
def profiles(setup_app, monkeypatch):
    profiles = {
        "runner": {"nick": "Runner", "bio": None},
        DEFAULT_ORGANIZER_ID: {"nick": "Organizer", "bio": None},
    }

    def get(url, **kwargs):
        assert url.startswith("https://www.geoguessr.com/api/v3/profiles/profile/")
        assert kwargs == {"timeout": 4, "allow_redirects": False}
        profile_id = url.rsplit("/", 1)[-1]
        if profile_id not in profiles:
            return Mock(status_code=404)
        profile = profiles[profile_id]
        return Mock(status_code=200, json=Mock(return_value={
            "user": {"id": profile_id, "nick": profile["nick"], "pin": profile.get("pin")},
            "config": {"bio": profile["bio"]},
        }))

    monkeypatch.setattr("mcsr_geoguessr.geoguessr.requests.get", get)
    return profiles


def start_connect(client, profile="runner"):
    return client.post("/connect", data={
        "profile": profile, "csrf": csrf(client, "/connect"),
    }, follow_redirects=True)


def verification_code(response):
    return re.search(rb'aria-label="Verification code" value="([^"]+)"', response.data)[1].decode()


def verify(client):
    return client.post("/connect/verify", data={"csrf": csrf(client, "/connect")}, follow_redirects=True)


def connect(client, profiles, profile_id="runner"):
    code = verification_code(start_connect(client, f"https://geoguessr.com/user/{profile_id}/stats?tab=games"))
    profiles[profile_id]["bio"] = {"text": f"Playing with MCSR. {code}"}
    return verify(client)


def test_verified_session_survives_a_year_between_visits(profiles, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _: int(now.timestamp()))
    monkeypatch.setattr("mcsr_geoguessr.app.datetime", Mock(wraps=datetime, now=lambda tz: now.astimezone(tz)))
    client = create_app().test_client()
    assert b"Access requested" in connect(client, profiles).data
    first_cookie = client.get_cookie("session")

    now += timedelta(days=365)
    assert client.get("/request-access").status_code == 200
    assert first_cookie.expires > now
    renewed_cookie = client.get_cookie("session")

    now += timedelta(days=365)
    assert renewed_cookie.expires > now
    assert client.get("/request-access").status_code == 200
    assert client.post("/logout", data={"csrf": csrf(client, "/request-access")}).status_code == 303
    assert client.get("/request-access").location == "/connect"


def test_emergency_organizer_session_expires_within_a_day(setup_app, monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda _: int(now.timestamp()))
    client = create_app().test_client()
    assert client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)}).status_code == 303
    assert b'id="beta-resets"' in client.get("/admin").data
    first_cookie = client.get_cookie("session")

    now += timedelta(days=1)
    assert b'id="beta-resets"' not in client.get("/admin").data
    assert first_cookie.expires < now


def test_demo_account_access_and_scoring(setup_app, profiles, monkeypatch):
    monkeypatch.setenv("SEED_DEMO", "1")
    demo_link = b'https://www.geoguessr.com/challenge/exampletoken'

    def fetch(challenge):
        assert challenge.token == "exampletoken"
        return parse_rankings([{"userId": "runner", "playerName": "Runner", "totalScore": 31000}])

    app = create_app(fetch_rankings=fetch)
    organizer, runner, anonymous = (app.test_client() for _ in range(3))
    assert demo_link not in anonymous.get("/").data
    assert runner.post("/connect").status_code == 403
    assert runner.post("/connect/verify").status_code == 403
    assert b"Access requested" in connect(runner, profiles).data
    assert runner.post("/logout").status_code == 403
    assert demo_link not in runner.get("/").data

    engine = app.extensions["scoreboard_db"]
    with Session(engine) as db:
        user = db.scalar(select(User))
        assert (user.status, user.geoguessr_user_id) == ("pending", "runner")
        user_id = user.id
    grant = f"/admin/users/{user_id}/grant"
    deny = f"/admin/users/{user_id}/deny"
    for action in (grant, deny):
        assert anonymous.post(action).status_code == 403
        assert runner.post(action, data={"csrf": csrf(runner, "/request-access")}).status_code == 403

    organizer.post("/admin/login", data={"key": setup_app, "csrf": csrf(organizer)})
    assert demo_link in organizer.get("/").data
    assert b'Runner<br><span class="note">runner' in organizer.get("/admin").data
    assert organizer.post(grant).status_code == 403
    assert organizer.post(grant, data={"csrf": csrf(organizer)}).status_code == 303
    with Session(engine) as db:
        membership = db.get(Membership, "runner")
        original_team = membership.team_id
        team_name = db.get(Team, original_team).name
        assert team_name in {"Red", "Blue", "Green"}

    assert demo_link in runner.get("/").data
    organizer.post(grant, data={"csrf": csrf(organizer)})
    with Session(engine) as db:
        assert db.get(Membership, "runner").team_id == original_team
    response = organizer.post("/admin/daily/refresh", data={"csrf": csrf(organizer)}, follow_redirects=True)
    assert b"Rankings refreshed" in response.data
    total = {"Red": 2481, "Blue": 2144, "Green": 1890}[team_name] + 3100
    team_points(anonymous.get("/"), team_name, total)
    organizer.post(deny, data={"csrf": csrf(organizer)})
    page = runner.get("/").data
    assert b"Access denied" in page
    assert demo_link not in page
    with Session(engine) as db:
        assert db.get(Membership, "runner").team_id == original_team


def test_grant_without_teams_then_assign(setup_app, profiles):
    app = create_app()
    runner, organizer = app.test_client(), app.test_client()
    connect(runner, profiles)
    engine = app.extensions["scoreboard_db"]
    with Session(engine) as db:
        user_id = db.scalar(select(User.id))
    grant = f"/admin/users/{user_id}/grant"
    organizer.post("/admin/login", data={"key": setup_app, "csrf": csrf(organizer)})
    response = organizer.post(grant, data={"csrf": csrf(organizer)}, follow_redirects=True)
    assert b"Create a team first" in response.data
    assert b"Unassigned" in response.data
    assert b"Access granted" in runner.get("/request-access").data
    with Session(engine) as db:
        assert db.get(Membership, "runner") is None
        assert db.scalar(select(Team)) is None
    organizer.post("/admin/teams", data={"name": "Red", "csrf": csrf(organizer)})
    organizer.post(grant, data={"csrf": csrf(organizer)})
    with Session(engine) as db:
        assert db.get(Membership, "runner").team_id == db.scalar(select(Team.id))


def test_reconnect_requires_fresh_proof_and_updates_nick(profiles):
    app = create_app()
    original, other = app.test_client(), app.test_client()
    assert b"Access requested" in connect(original, profiles).data
    with original.session_transaction() as state:
        user_id = state["user_id"]
        assert "connect_id" not in state
    start_connect(other)
    assert b"exact code was not found" in verify(other).data
    with other.session_transaction() as state:
        assert "user_id" not in state
    profiles["runner"]["nick"] = "New nick"
    assert b"Access requested" in connect(other, profiles).data
    with other.session_transaction() as state:
        assert state["user_id"] == user_id
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.scalars(select(User.id)).all() == [user_id]
        assert db.get(Player, "runner").display_name == "New nick"


def test_verify_missing_expired_wrong_bio_and_attempt_limit(profiles, monkeypatch):
    clock = 1000
    monkeypatch.setattr("mcsr_geoguessr.app.time", lambda: clock)
    client = create_app().test_client()
    assert b"does not exist" in start_connect(client, "unknown").data
    assert b"missing or expired" in verify(client).data
    code = verification_code(start_connect(client))
    assert b"exact code was not found" in verify(client).data
    profiles["runner"]["bio"] = code + "-extra"
    for _ in range(CONNECT_ATTEMPTS - 1):
        assert b"exact code was not found" in verify(client).data
    profiles["runner"]["bio"] = code
    assert b"Too many verification attempts" in verify(client).data
    with client.session_transaction() as state:
        assert "user_id" not in state

    code = verification_code(start_connect(client))
    clock += 900
    profiles["runner"]["bio"] = code
    assert b"missing or expired" in verify(client).data
    code = verification_code(start_connect(client))
    profiles["runner"]["bio"] = code
    assert b"Access requested" in verify(client).data


def test_organizer_connect_without_emergency_key(profiles, monkeypatch):
    monkeypatch.delenv("ADMIN_KEY")
    monkeypatch.setenv("SEED_DEMO", "1")
    app = create_app()
    client = app.test_client()
    page = connect(client, profiles, DEFAULT_ORGANIZER_ID)
    assert b'href="https://www.geoguessr.com/challenge/exampletoken"' in page.data
    assert b"remove the code" in page.data
    with client.session_transaction() as state:
        assert state["admin"] is True
        user_id = state["user_id"]
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.get(User, user_id).status == "approved"
        assert db.scalars(select(ConnectVerification)).all() == []
    dashboard = client.get("/admin").data
    assert b"Save and refresh rankings" in dashboard
    assert b"Emergency organizer login" not in dashboard
    assert client.post("/admin/teams").status_code == 403
    assert client.post("/admin/teams", data={"name": "Gold", "csrf": csrf(client)}).status_code == 303
    assert b'target="_blank"' in page.data
    assert b'rel="noopener"' in page.data
    assert b'target="_blank"' in dashboard


def test_admin_can_grant_and_remove_admin_access(setup_app, profiles, monkeypatch):
    monkeypatch.setenv("SEED_DEMO", "1")
    app = create_app()
    owner, runner, stranger = app.test_client(), app.test_client(), app.test_client()
    connect(owner, profiles, DEFAULT_ORGANIZER_ID)
    assert b"Access requested" in connect(runner, profiles).data
    engine = app.extensions["scoreboard_db"]
    with Session(engine) as db:
        runner_row = db.scalar(select(User).where(User.geoguessr_user_id == "runner"))
        owner_row = db.scalar(select(User).where(User.geoguessr_user_id == DEFAULT_ORGANIZER_ID))
        runner_id, owner_id = runner_row.id, owner_row.id
        assert runner_row.is_admin is False
        assert owner_row.is_admin is True

    grant = {"user_id": runner_id, "action": "grant"}
    assert stranger.post("/admin/admins", data={**grant, "csrf": csrf(stranger)}).status_code == 403
    assert runner.post("/admin/admins", data={**grant, "csrf": csrf(runner, "/request-access")}).status_code == 403
    assert b"Save and refresh rankings" not in runner.get("/admin").data

    granted = owner.post("/admin/admins", data={**grant, "csrf": csrf(owner)}, follow_redirects=True)
    assert b"Admin access granted." in granted.data
    assert b"Every connected account already has admin access." in granted.data
    with Session(engine) as db:
        user = db.get(User, runner_id)
        assert user.is_admin is True
        assert user.status == "approved"
    board = runner.get("/")
    assert b'target="_blank"' in board.data
    assert b"exampletoken" in board.data
    assert b"Save and refresh rankings" in runner.get("/admin").data
    assert runner.post("/admin/teams", data={"name": "Gold", "csrf": csrf(runner)}).status_code == 303

    removed = owner.post("/admin/admins", data={
        "user_id": runner_id, "action": "remove", "csrf": csrf(owner),
    }, follow_redirects=True)
    assert b"Admin access removed." in removed.data
    with Session(engine) as db:
        assert db.get(User, runner_id).is_admin is False
        assert db.get(User, runner_id).status == "approved"
    assert b"Save and refresh rankings" not in runner.get("/admin").data
    assert b"exampletoken" in runner.get("/").data
    assert b">Settings</a>" not in runner.get("/").data

    kept = owner.post("/admin/admins", data={
        "user_id": owner_id, "action": "remove", "csrf": csrf(owner),
    }, follow_redirects=True)
    assert b"configured organizer keeps admin access" in kept.data
    with Session(engine) as db:
        assert db.get(User, owner_id).is_admin is True

    owner.post(f"/admin/users/{runner_id}/grant", data={"csrf": csrf(owner)})
    owner.post("/admin/admins", data={**grant, "csrf": csrf(owner)})
    owner.post(f"/admin/users/{runner_id}/deny", data={"csrf": csrf(owner)})
    with Session(engine) as db:
        denied = db.get(User, runner_id)
        assert denied.status == "denied"
        assert denied.is_admin is False
    denied_page = runner.get("/").data
    assert b"Access denied" in denied_page
    assert b"exampletoken" not in denied_page


def test_startup_adds_admin_column(setup_app):
    first = create_app()
    engine = first.extensions["scoreboard_db"]
    with engine.begin() as db:
        db.exec_driver_sql("ALTER TABLE users DROP COLUMN is_admin")
        db.exec_driver_sql("INSERT INTO players (user_id, display_name) VALUES ('runner', 'Runner')")
        db.exec_driver_sql("INSERT INTO users (geoguessr_user_id, status) VALUES ('runner', 'approved')")
    engine.dispose()
    app = create_app()
    with Session(app.extensions["scoreboard_db"]) as db:
        user = db.scalar(select(User))
        assert user.is_admin is False
        assert user.status == "approved"


def test_theme_and_public_access_without_keys(profiles, monkeypatch):
    monkeypatch.delenv("ADMIN_KEY")
    client = create_app().test_client()
    connect(client, profiles)
    for path in ("/signup", "/login"):
        assert client.get(path).location == "/connect"
    for path in ("/", "/connect", "/request-access", "/admin", "/profile"):
        page = client.get(path).data
        head = page.split(b"</head>")[0]
        assert b'localStorage.getItem("theme")' in head
        assert head.index(b'document.documentElement.dataset.theme') < head.index(b'rel="stylesheet"')
        assert b'data-appearance="light"' in page
        assert b'data-appearance="dark"' in page
        assert b'<nav class="tabs" aria-label="Scoreboard">' in page
    assert b"Access requested" in client.get("/request-access").data


def test_header_account_states_and_avatar_persistence(setup_app, profiles):
    app = create_app()
    client = app.test_client()

    def header(path):
        response = client.get(path)
        assert response.headers["Cache-Control"] == "no-store"
        return response.data.split(b'<header class="masthead">', 1)[1].split(b"</header>", 1)[0]

    guest = header("/")
    assert b'data-account-state="guest"' in guest
    assert b'href="/connect">Connect GeoGuessr</a>' in guest
    assert b'data-appearance="dark"' in guest

    client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    emergency = header("/admin")
    assert b'data-account-state="organizer-only"' in emergency
    assert b'aria-label="Organizer"' in emergency and b'>O</span>' in emergency
    assert b'href="/admin">Organizer</a>' in emergency and b">Log out</button>" in emergency
    assert b'data-appearance="dark"' in emergency and b'name="pronouns"' not in emergency

    client.post("/logout", data={"csrf": csrf(client)})
    connect(client, profiles)
    connected = header("/connect")
    assert b'data-account-state="connected"' in connected
    assert b'aria-label="Runner"' in connected and b'>R</span>' in connected
    for field in (b'name="pronouns"', b'name="custom_pronouns"', b'name="flags"',
                  b'Intersex-inclusive Progress Pride', b'data-appearance="light"', b">Log out</button>"):
        assert field in connected

    avatar = "https://cdn.geoguessr.com/pins/runner.png"
    profiles["runner"]["pin"] = {"url": avatar}
    connect(client, profiles)
    assert f'<img src="{avatar}" alt="Runner"'.encode() in header("/admin")
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.get(Player, "runner").avatar_url == avatar


def test_daily_creates_once_even_after_failed_refresh(setup_app, monkeypatch):
    cookie = "fixture-cookie"
    monkeypatch.setenv("GEOGUESSR_NCFA", cookie)
    for name in ("MAP_ID", "ROUNDS", "TIME_LIMIT", "FORBID_MOVING", "FORBID_ROTATING", "FORBID_ZOOMING"):
        monkeypatch.delenv(f"GEOGUESSR_{name}", raising=False)
    requests = []
    fail_refresh = True

    class Response:
        def __init__(self, payload, status_code=200):
            self.payload = payload
            self.status_code = status_code

        def json(self):
            return self.payload

    def request(method, url, **kwargs):
        assert kwargs["headers"] == {"Cookie": f"_ncfa={cookie}"}
        requests.append((method, url, kwargs.get("json")))
        if method == "POST":
            return Response({"token": "daily-example"})
        return Response([], 503 if fail_refresh else 200)

    monkeypatch.setattr("mcsr_geoguessr.geoguessr.requests.request", request)
    app = create_app()
    client = app.test_client()
    client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    result = client.post("/admin/daily/create", data={"csrf": csrf(client)}, follow_redirects=True)
    assert b"GeoGuessr returned HTTP 503." in result.data
    assert b'href="https://www.geoguessr.com/challenge/daily-example"' in result.data
    fail_refresh = False
    assert "returned no rankings" in app.extensions["update_daily"]()
    assert requests == [
        ("POST", "https://www.geoguessr.com/api/v3/challenges", {
            "map": "65c86935d327035509fd616f", "rounds": 10, "roundCount": 10, "timeLimit": 30,
            "forbidMoving": True, "forbidRotating": True, "forbidZooming": True,
        }),
        ("GET", "https://www.geoguessr.com/api/v3/results/highscores/daily-example", None),
        ("GET", "https://www.geoguessr.com/api/v3/results/highscores/daily-example", None),
    ]
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.scalar(select(Day.challenge_token)) == "daily-example"


@pytest.fixture
def reset_day_app(setup_app, monkeypatch):
    monkeypatch.setenv("GEOGUESSR_NCFA", "fixture-cookie")
    replacement = Mock(return_value=parse_challenge("https://www.geoguessr.com/challenge/replacement"))
    fetch = Mock(side_effect=RankingsError("GeoGuessr returned HTTP 503."))
    app = create_app(create_challenge=replacement, fetch_rankings=fetch)
    client = app.test_client()
    client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    page = client.get("/admin").data
    today = date.fromisoformat(re.search(rb'id="reset-day"[^>]+value="([^"]+)"', page)[1].decode())
    yesterday = today - timedelta(days=1)
    engine = app.extensions["scoreboard_db"]
    with Session(engine) as db, db.begin():
        db.add_all([Player(user_id="runner", display_name="Runner"), Team(id=1, name="Red", name_key="red")])
        for day in (today, yesterday):
            db.add(Day(date=day, title="Race", number=12, mcsr_seed="123", challenge_url=LINK,
                       challenge_token="sample"))
        db.flush()
        db.add_all([Membership(player_id="runner", team_id=1),
                    User(id=1, geoguessr_user_id="runner", status="approved")])
        for day in (today, yesterday):
            db.add(Result(day=day, player_id="runner", placement=1, total_score=12345))
        db.flush()
        for day in (today, yesterday):
            db.add(DayLocation(day=day, round_index=1, lat=30.125, lng=40.25))
            db.add(ResultRound(day=day, player_id="runner", round_index=1, score=1234))
    return app, client, today, replacement


def test_reset_today_clears_challenge_and_rankings_and_allows_recreate(reset_day_app):
    app, client, today, replacement = reset_day_app
    token = csrf(client)
    refresh = client.post("/admin/daily/refresh", data={"csrf": token}, follow_redirects=True)
    assert b"HTTP 503" in refresh.data
    response = client.post("/admin/daily/reset", data={
        "day": today.isoformat(), "confirm": "yes", "csrf": token,
    }, follow_redirects=True)
    assert f"Reset {today.isoformat()}.".encode() in response.data
    assert "Create today’s challenge".encode() in response.data
    assert b"HTTP 503" not in response.data
    replacement.assert_not_called()
    with Session(app.extensions["scoreboard_db"]) as db:
        entry = db.get(Day, today)
        assert (entry.challenge_url, entry.challenge_token) == (None, None)
        assert (entry.title, entry.number, entry.mcsr_seed) == ("Race", 12, "123")
        for model in (Result, ResultRound, DayLocation):
            assert db.scalars(select(model.day)).all() == [today - timedelta(days=1)]
        assert db.get(Day, today - timedelta(days=1)).challenge_token == "sample"
        assert db.get(Team, 1).name == "Red"
        assert db.get(Player, "runner").display_name == "Runner"
        assert db.get(Membership, "runner").team_id == 1
        assert db.get(User, 1).status == "approved"
    client.post("/admin/daily/create", data={"csrf": token})
    replacement.assert_called_once_with()
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.get(Day, today).challenge_token == "replacement"


def test_archive_lists_past_challenges_and_links_to_organizer_reset(reset_day_app):
    app, organizer, today, _ = reset_day_app
    yesterday = today - timedelta(days=1)
    earlier = today - timedelta(days=2)
    with write_session(app.extensions["scoreboard_db"]) as db:
        db.add(Day(date=earlier, challenge_url=LINK + "-earlier", title="Earlier challenge"))
        db.add(Day(date=today - timedelta(days=3), title="Cleared challenge"))
        db.add(Day(date=today + timedelta(days=1), challenge_url=LINK + "-future"))

    guest = app.test_client()
    archive = guest.get("/archive")
    assert archive.status_code == 200 and archive.headers["Cache-Control"] == "no-store"
    dates = re.findall(rb'<time datetime="([^"]+)">', archive.data)
    assert dates == [yesterday.isoformat().encode(), earlier.isoformat().encode()]
    assert f'href="/days/{yesterday}"'.encode() in archive.data
    assert b"Day 12" in archive.data and b"Earlier challenge" in archive.data
    assert b"Cleared challenge" not in archive.data and LINK.encode() not in archive.data
    assert b"Reset day" not in archive.data
    nav = re.search(rb'<nav class="tabs".*?</nav>', organizer.get("/archive").data, re.S)[0]
    assert b'href="/admin">Organizer</a>' in nav
    reset_path = f"/admin?reset_day={yesterday.isoformat()}#beta-resets"
    assert f'href="{reset_path}"'.encode() in organizer.get("/archive").data
    page = organizer.get(reset_path).data
    assert b'<details class="reset-option" open>' in page
    assert f'id="reset-day" name="day" type="date" value="{yesterday}"'.encode() in page
    organizer.post("/admin/daily/reset", data={
        "day": yesterday.isoformat(), "confirm": "yes", "csrf": csrf(organizer),
    })
    assert f'href="/days/{yesterday}"'.encode() not in guest.get("/archive").data
    assert f'href="/days/{earlier}"'.encode() in guest.get("/archive").data


def test_team_totals_and_archive_preserve_dated_assignments(reset_day_app):
    app, organizer, today, _ = reset_day_app
    guest = app.test_client()
    yesterday = today - timedelta(days=1)
    older = yesterday.replace(day=1) - timedelta(days=1)
    with write_session(app.extensions["scoreboard_db"]) as db:
        db.add(Team(id=2, name="Blue", name_key="blue"))
        db.add(Player(user_id="newcomer", display_name="Newcomer"))
        db.add(Day(date=older, title="Older challenge"))
        db.flush()
        db.add_all([
            Result(day=older, player_id="runner", placement=2, total_score=19),
            Result(day=older, player_id="newcomer", placement=1, total_score=29),
        ])

    assert b'<td class="num total-points">2,469</td>' in guest.get("/").data
    token = csrf(organizer)
    change = {"player_id": "runner", "team_id": "2", "csrf": token}
    assert organizer.post("/admin/memberships", data=change).status_code == 303
    assert organizer.post("/admin/memberships", data={**change, "player_id": "newcomer"}).status_code == 303

    board_page = guest.get("/")
    team_points(board_page, "Blue", 1234)
    assert b'<td class="num total-points">1,235</td>' in board_page.data
    archived_board = guest.get(f"/days/{yesterday}")
    team_points(archived_board, "Red", 1234)
    assert b"Blue" not in archived_board.data
    assert b'<td class="num total-points">1,235</td>' in archived_board.data

    standings = guest.get("/leaderboards").data
    red_roster = re.search(rb"<summary>Red(.*?)</summary>", standings, re.S)[1]
    blue_roster = re.search(rb"<summary>Blue(.*?)</summary>", standings, re.S)[1]
    assert red_roster.count(b'aria-label="Runner"') == 1
    assert b'aria-label="Newcomer"' not in red_roster
    assert b'aria-label="Runner"' in blue_roster and b'aria-label="Newcomer"' not in blue_roster
    daily_blue = re.search(rb"<summary>Blue(.*?)</summary>", standings.split(b'id="daily-standings"')[1], re.S)[1]
    assert b'aria-label="Newcomer"' in daily_blue
    red = re.search(rb'<table class="score-history" aria-label="Red score history">(.*?)</table>', standings, re.S)[1]
    assert f'href="/days/{yesterday}#teams-heading"'.encode() in red
    assert re.search(rb'<td class="num">1,234</td>\s*<td class="num">1,235</td>', red)
    dated = guest.get(f"/days/{yesterday}/leaderboards").data
    assert b'aria-label="Blue score history"' not in dated
    assert b'<td class="num total-points">1,235</td>' in dated
    older_scores = guest.get(f"/days/{older}/leaderboards").data
    assert re.search(rb'Newcomer\s*</span>\s*</span>\s*</td>\s*<td class="standing-team-column unmapped">', older_scores)

    archive = guest.get(f"/archive?month={older.isoformat()[:7]}").data
    assert b"Older challenge" in archive and b"Race" not in archive
    assert f'href="/days/{older}/leaderboards#daily-standings"'.encode() in archive
    assert b"1 pts" in archive
    assert guest.get("/archive?month=2026-13").status_code == 404
    assert guest.get("/archive?month=0001-01").status_code == 200

    assert organizer.post("/admin/memberships", data={**change, "team_id": ""}).status_code == 303
    assert b'aria-label="Blue score history"' not in guest.get("/leaderboards").data
    team_points(guest.get(f"/days/{yesterday}"), "Red", 1234)
    organizer.post("/admin/daily/reset", data={"day": yesterday, "confirm": "yes", "csrf": token})
    assert b'<td class="num total-points">1</td>' in guest.get("/leaderboards").data
    assert f'href="/days/{yesterday}"'.encode() not in guest.get("/archive").data


def test_wipe_requires_organizer_and_confirmation_and_preserves_profiles(reset_day_app, setup_app):
    app, organizer, today, _ = reset_day_app
    guest = app.test_client()
    path = "/admin/daily/wipe"
    form = {"confirmation": "WIPE PROGRESS"}
    assert guest.get(path).status_code == 405
    assert guest.post(path, data={**form, "csrf": csrf(guest)}).status_code == 403
    assert guest.post(path, data=form, headers={"X-Admin-Key": setup_app}).status_code == 403
    assert organizer.post(path, data=form).status_code == 403
    token = csrf(organizer)
    response = organizer.post(path, data={"csrf": token}, follow_redirects=True)
    assert b"Type WIPE PROGRESS to confirm clearing" in response.data
    engine = app.extensions["scoreboard_db"]
    with write_session(engine) as db:
        assert db.get(Result, (today, "runner")).total_score == 12345
        db.get(Player, "runner").pronouns = "they/them"

    for expected in (b"All saved challenge links", b"There was no challenge progress to wipe."):
        result = organizer.post(path, data={**form, "csrf": token}, follow_redirects=True)
        assert expected in result.data
    assert b"No past challenges yet." in guest.get("/archive").data
    assert b"2,468" not in guest.get("/leaderboards").data
    with Session(engine) as db:
        for model in (Result, ResultRound, DayLocation):
            assert db.scalars(select(model)).all() == []
        for day in db.scalars(select(Day)):
            assert (day.challenge_url, day.challenge_token) == (None, None)
            assert (day.title, day.number, day.mcsr_seed) == ("Race", 12, "123")
        assert db.get(Player, "runner").pronouns == "they/them"
        assert db.get(User, 1).status == "approved"
        assert db.get(Membership, "runner").team_id == 1
        assert db.get(Team, 1).name == "Red"


def test_reset_requires_confirmation(reset_day_app):
    app, client, today, _ = reset_day_app
    response = client.post("/admin/daily/reset", data={
        "day": today.isoformat(), "csrf": csrf(client),
    }, follow_redirects=True)
    assert b"Confirm that you want to delete" in response.data
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.get(Day, today).challenge_url == LINK
        assert db.get(Day, today).challenge_token == "sample"
        assert db.get(Result, (today, "runner")).total_score == 12345


def test_reset_requires_organizer_and_csrf(reset_day_app, setup_app):
    app, client, today, _ = reset_day_app
    form = {"day": today.isoformat(), "confirm": "yes"}
    guest = app.test_client()
    assert guest.post("/admin/daily/reset", data={**form, "csrf": csrf(guest)}).status_code == 403
    assert client.post("/admin/daily/reset", data=form).status_code == 403
    assert guest.post("/admin/daily/reset", data=form, headers={"X-Admin-Key": setup_app}).status_code == 403


@pytest.mark.parametrize(("day", "message"), [
    ("2000-01-01", b"There was nothing to reset for 2000-01-01."),
    ("20000101", b"Enter a date in YYYY-MM-DD format."),
])
def test_reset_handles_missing_day_and_invalid_date(reset_day_app, day, message):
    _, client, _, _ = reset_day_app
    response = client.post("/admin/daily/reset", data={
        "day": day, "confirm": "yes", "csrf": csrf(client),
    }, follow_redirects=True)
    assert response.status_code == 200
    assert message in response.data


@pytest.mark.parametrize("path", ("/admin/daily/reset", "/admin/daily/wipe"))
def test_reset_rolls_back_rankings_deletion_if_challenge_update_fails(reset_day_app, path):
    app, client, today, _ = reset_day_app
    engine = app.extensions["scoreboard_db"]
    with engine.begin() as db:
        db.exec_driver_sql("""
            CREATE TRIGGER fail_reset BEFORE UPDATE OF challenge_token ON days
            WHEN NEW.challenge_token IS NULL
            BEGIN SELECT RAISE(ABORT, 'reset failed'); END
        """)
    response = client.post(path, data={
        "day": today.isoformat(), "confirm": "yes", "confirmation": "WIPE PROGRESS",
        "csrf": csrf(client),
    })
    assert response.status_code == 503
    with Session(engine) as db:
        entry = db.get(Day, today)
        assert (entry.challenge_url, entry.challenge_token) == (LINK, "sample")
        assert db.get(Result, (today, "runner")).total_score == 12345


def test_daily_missing_cookie_and_cli_exit_status(setup_app, monkeypatch, capsys):
    from mcsr_geoguessr.daily import main

    client = create_app(create_challenge=unexpected_http).test_client()
    client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    response = client.post("/admin/daily/create", data={"csrf": csrf(client)}, follow_redirects=True)
    assert b"The GeoGuessr cookie is not configured." in response.data
    public = client.get("/")
    assert public.status_code == 200
    assert b"cookie" not in public.data
    assert main() == 0
    assert "Daily challenge skipped" in capsys.readouterr().out
    monkeypatch.setenv("DATABASE_URL", "invalid")
    assert main() != 0
    assert "Daily challenge failed" in capsys.readouterr().err



def test_public_first_open_cache_expiry_and_forced_refresh(setup_app, monkeypatch):
    monkeypatch.setenv("GEOGUESSR_NCFA", "fixture-cookie")
    clock = 1000
    monkeypatch.setattr("mcsr_geoguessr.app.monotonic", lambda: clock)
    challenge = parse_challenge(LINK)
    create = Mock(return_value=challenge)
    fetch = Mock(return_value=parse_rankings([
        {"userId": "runner", "playerName": "Runner", "totalScore": 12345},
    ]))
    app = create_app(fetch_rankings=fetch, create_challenge=create)
    client = app.test_client()
    assert client.get("/days/2000-01-01").status_code == 200
    create.assert_not_called()
    fetch.assert_not_called()
    page = client.get("/")
    assert page.status_code == 200
    assert b"12,345 <span>pts</span>" in page.data
    assert LINK.encode() not in page.data
    with Session(app.extensions["scoreboard_db"]) as db:
        day = db.scalar(select(Day.date))
    client.get(f"/days/{day}")
    fetch.assert_called_once_with(challenge)

    clock += 90
    client.get("/")
    assert fetch.call_count == 2
    headers = {"X-Admin-Key": setup_app}
    client.post("/admin/daily/refresh", headers=headers)
    client.get("/")
    assert fetch.call_count == 3
    create.assert_called_once()


def test_public_refresh_failure_preserves_data_and_reports_to_organizer(setup_app, monkeypatch):
    monkeypatch.setenv("GEOGUESSR_NCFA", "fixture-cookie")
    monkeypatch.setenv("SEED_DEMO", "1")
    fetch = Mock(side_effect=RankingsError("GeoGuessr returned HTTP 503."))
    client = create_app(fetch_rankings=fetch, create_challenge=unexpected_http).test_client()
    page = client.get("/")
    assert page.status_code == 200
    assert b"2,481" in page.data
    assert b"HTTP 503" not in page.data
    assert b"HTTP 503" in client.get("/admin", headers={"X-Admin-Key": setup_app}).data



def test_startup_migrates_legacy_accounts_and_requires_new_proof(profiles, monkeypatch):
    monkeypatch.setenv("SEED_DEMO", "1")
    first = create_app()
    engine = first.extensions["scoreboard_db"]
    with engine.begin() as db:
        db.exec_driver_sql("DROP TABLE users")
        db.exec_driver_sql("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                email VARCHAR(320) UNIQUE NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                geoguessr_user_id VARCHAR(255) UNIQUE NOT NULL REFERENCES players (user_id),
                status VARCHAR(8) NOT NULL
            )
        """)
        db.exec_driver_sql("INSERT INTO players (user_id, display_name) VALUES ('runner', 'Old nick')")
        db.exec_driver_sql(
            "INSERT INTO users VALUES (12, 'legacy@example.test', 'unused', 'runner', 'approved')"
        )
    engine.dispose()

    create_app().extensions["scoreboard_db"].dispose()
    app = create_app()
    client = app.test_client()
    with client.session_transaction() as state:
        state["user_id"] = 12
    link = b'href="https://www.geoguessr.com/challenge/exampletoken"'
    assert link not in client.get("/").data
    assert client.get("/request-access").location == "/connect"
    assert link in connect(client, profiles).data
    with client.session_transaction() as state:
        assert state["user_id"] == 12
    profiles["second"] = {"nick": "Second runner", "bio": None}
    assert b"Access requested" in connect(app.test_client(), profiles, "second").data


def test_concurrent_first_opens_across_app_instances(setup_app, monkeypatch):
    monkeypatch.setenv("GEOGUESSR_NCFA", "fixture-cookie")
    create = Mock(return_value=parse_challenge(LINK))
    apps = [create_app(fetch_rankings=lambda _: [], create_challenge=create) for _ in range(2)]
    start = Barrier(2, timeout=5)

    def open_board(app):
        start.wait()
        return app.test_client().get("/").status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(open_board, apps)) == [200, 200]
    create.assert_called_once()


def round_item(user_id, raw, *, lat=None, guess=None):
    return {"game": {
        "roundCount": 2,
        "rounds": [{"lat": lat, "lng": -79.65432}],
        "player": {
            "id": user_id, "nick": user_id.title(), "totalScoreInPoints": raw,
            "guesses": [
                {"lat": guess, "lng": -80.87654, "roundScore": {"amount": 3456}},
                {"roundScoreInPoints": 1239},
            ],
        },
    }}


@pytest.fixture
def spoilers(setup_app, profiles):
    payloads = {
        "sample": [round_item("runner", 19319, lat=41.123456, guess=42.234567)],
        "historical": [
            round_item("runner", 5009, lat=43.345678, guess=44.456789),
            round_item("other", 919),
        ],
        "scores-only": [round_item("runner", 4695)],
    }
    profiles["other"] = {"nick": "Other", "bio": None}
    profiles["spectator"] = {"nick": "Spectator", "bio": None}
    app = create_app(fetch_rankings=lambda challenge: parse_rankings(payloads[challenge.token]))
    admin = app.test_client()
    admin.post("/admin/login", data={"key": setup_app, "csrf": csrf(admin)})
    today = date.fromisoformat(re.search(rb'id="reset-day"[^>]+value="([^"]+)"', admin.get("/admin").data)[1].decode())
    historical = today - timedelta(days=1)
    empty_map = today - timedelta(days=2)
    for day, token in ((today, "sample"), (historical, "historical"), (empty_map, "scores-only")):
        assert admin.post("/admin/challenge", data={
            "day": day.isoformat(), "url": LINK.removesuffix("sample") + token, "csrf": csrf(admin),
        }).status_code == 303
    admin.post("/admin/teams", data={"name": "Red", "csrf": csrf(admin)})
    with write_session(app.extensions["scoreboard_db"]) as db:
        team_id = db.scalar(select(Team.id))
        db.add_all(Membership(player_id=uid, team_id=team_id) for uid in ("runner", "other"))
    runner, other, spectator, guest = (app.test_client() for _ in range(4))
    for client, uid in ((runner, "runner"), (other, "other"), (spectator, "spectator")):
        assert b"Access requested" in connect(client, profiles, uid).data
    return app, admin, runner, other, spectator, guest, historical, empty_map


def test_day_and_historical_map_spoilers(spoilers):
    app, admin, runner, other, spectator, guest, historical, _ = spoilers
    with write_session(app.extensions["scoreboard_db"]) as db:
        db.scalar(select(User).where(User.geoguessr_user_id == "other")).is_admin = True
    for path, official, guess, allowed, blocked in (
        ("/", b"41.123456", b"42.234567", (runner,), (guest, spectator, other, admin)),
        (f"/days/{historical}", b"43.345678", b"44.456789", (runner, other), (guest, spectator, admin)),
    ):
        for client in blocked:
            for suffix in ("", "?player=runner", "?round=1", "?player=runner&round=1"):
                page = client.get(path + suffix)
                assert page.status_code == 200 and page.headers["Cache-Control"] == "no-store"
                assert b"after you have a result for this day" in page.data
                assert page.data.count(b"Revealed after your result.") == 2
                for hidden in (official, guess, b"-79.65432", b"-80.87654", b"round-pins",
                               b"3,456", b"https://www.google.com/maps/"):
                    assert hidden not in page.data
        for client in allowed:
            page = client.get(path)
            assert page.headers["Cache-Control"] == "no-store"
            assert official in page.data and b"round-pins" in page.data
            assert f'href="{path}?player=runner&amp;round=1#locations"'.encode() in page.data
            assert f'href="{path}?round=2#locations">Round 2'.encode() in page.data
            assert b"1,239 avg pts" in page.data
            assert f'href="{path}?round=1#locations"'.encode() in page.data
            round_page = client.get(path + "?round=1")
            assert all(value in round_page.data for value in (official, guess, b"Round 1", b"3,456"))
            pins = json.loads(re.search(
                rb'<script type="application/json" id="round-pins">(.*?)</script>', round_page.data,
            )[1])
            street_view = "https://www.google.com/maps/@?api=1&map_action=pano&viewpoint="
            assert [(pin["lat"], pin["lng"], pin.get("guess", False), pin["maps"]) for pin in pins] == [
                (float(official), -79.65432, False, f"{street_view}{official.decode()},-79.65432"),
                (float(guess), -80.87654, True, f"{street_view}{guess.decode()},-80.87654"),
            ]
            assert b'<td class="num">345</td>' in round_page.data
            assert f'href="{path}?player=runner#locations"'.encode() in page.data
            player_page = client.get(path + "?player=runner")
            assert b'aria-label="Round breakdown"' in player_page.data
            assert b'<td class="num">1,239</td>' in player_page.data
            assert guess in player_page.data


def test_map_script_sets_view_before_accessing_pin_icons(spoilers):
    _, _, _, _, _, guest, _, _ = spoilers
    script = guest.get("/static/map.js")
    assert script.status_code == 200
    icon_access = script.data.index(b"marker.getElement()")
    assert script.data.index(b"map.fitBounds(") < icon_access
    assert script.data.index(b"map.setView(") < icon_access
    assert b"scrollWheelZoom: true" in script.data
    assert b"basemaps.cartocdn.com" not in script.data
    assert b"World_Street_Map" in script.data
    assert b'window.open(pin.maps, "_blank", "noopener,noreferrer")' in script.data
    assert b"Inspect round" in script.data


def test_leaderboards_contributions_and_map_empty_states(spoilers):
    _, _, runner, _, _, guest, historical, empty_map = spoilers
    for path, daily, team in (("/leaderboards", 1931, 1931), (f"/days/{historical}/leaderboards", 500, 591)):
        page = guest.get(path)
        assert page.status_code == 200
        assert all(heading in page.data for heading in (b"Daily individual", b"Daily team", b"Total individual", b"Total team"))
        assert f'{daily:,}</a>'.encode() in page.data
        team_points(page, "Red", team)
        assert b"2,900</summary>" in page.data  # 1931 + 500 + 469, each floored on its own day.
        assert b"round-pins" not in page.data and b"-79.65432" not in page.data
        assert f'/days/{historical}?player=runner#locations'.encode() in page.data
    board_page = guest.get(f"/days/{historical}")
    details = re.search(rb"<summary>Red\s*<.*?</summary>(.*?)</details>", board_page.data, re.S)[1]
    assert all(value in details for value in (b"Runner", b"500</a>", b"Other", b"91</a>"))
    empty = runner.get(f"/days/{empty_map}?player=runner")
    assert b"no official locations" in empty.data
    assert b"no guess locations" in empty.data
    assert b"3,456</td>" in empty.data and b"round-pins" not in empty.data


def test_profile_preferences_set_change_clear_and_reject_invalid(spoilers):
    _, _, runner, _, _, guest, historical, _ = spoilers
    assert guest.get("/profile").location.endswith("/connect")
    assert guest.post("/profile", data={"csrf": csrf(guest, "/connect")}).status_code == 403
    page = runner.get("/profile")
    assert page.headers["Cache-Control"] == "no-store"
    flag_pickers = re.findall(rb'<fieldset\b[^>]*>\s*<legend>([^<]+)</legend>(.*?)</fieldset>', page.data, re.S)
    assert [legend for legend, options in flag_pickers] == [b"Flags", b"Flags"]
    picker = flag_pickers[-1][1]
    assert b'type="search"' in picker and b"Filter by name or code" in picker
    assert b'data-flag="rainbow"' in picker
    assert b"Intersex-inclusive Progress Pride" in picker
    assert b"https://commons.wikimedia.org/" in picker
    for flag_id in (b"us", b"hk", b"xk", b"gb-nir"):
        assert b'data-flag="' + flag_id + b'"' in picker
        assert b'name="flags" value="' + flag_id + b'"' in picker
        assert b"https://flagcdn.com/" + flag_id + b".svg" in picker
    assert b'class="flag-options"' in picker
    assert page.data.count(b'Save profile</button>') == 2
    assert b'id="account-profile-form"' in page.data
    assert b'form="account-profile-form">Save profile</button>' in page.data
    assert b"JPEG, PNG or WebP up to 8 MiB." in page.data
    css = runner.get("/static/style.css").data
    assert re.search(rb'\.flag-options\s*\{[^}]*max-height:[^}]*\}', css)
    assert re.search(rb'\.flag-options\s*\{[^}]*overflow-y:\s*auto', css)
    assert re.search(rb'\.profile-save\s*\{[^}]*position:\s*sticky', css)

    def save(**fields):
        return runner.post("/profile", data={"csrf": csrf(runner, "/profile"), **fields})

    path = f"/days/{historical}?round=1"
    assert f'name="next" value="{path}"'.encode() in runner.get(path).data
    safe = save(next=path)
    assert safe.status_code == 303 and safe.location == path
    for unsafe in ("https://example.org", "//example.org", "/\\example.org", "/\t/example.org"):
        response = save(next=unsafe)
        assert response.status_code == 303 and response.location == "/profile"

    flags = ["rainbow", "intersex", "intersex", "us", "hk"]
    assert save(pronouns="they/them", flags=flags).status_code == 303
    page = runner.get("/profile")
    assert b'value="they/them" selected' in page.data
    for flag_id in set(flags):
        assert f'value="{flag_id}" checked'.encode() in page.data
    for path in ("/", f"/days/{historical}/leaderboards"):
        public_page = guest.get(path).data
        player_line = re.search(
            rb'Runner <span class="pronouns">they/them</span>(\s*<img[^>]*>\s*)+', public_page,
        )[0]
        assert b"/static/flags/intersex.svg" in player_line
        assert b"https://flagcdn.com/us.svg" in player_line
        assert b"https://flagcdn.com/hk.svg" in player_line
    assert b'/static/flags/rainbow.svg' in runner.get("/?player=runner").data

    for invalid in (dict(flags=["us", "zz"]), dict(custom_pronouns="a\x7fb"), dict(custom_pronouns="x" * 33)):
        assert save(**invalid).status_code == 400
        preserved = runner.get("/profile").data
        assert b'value="rainbow" checked' in preserved and b'value="hk" checked' in preserved
    assert save(custom_pronouns="  ze/zir  ", flags=["queer"]).status_code == 303
    changed = runner.get("/profile").data
    assert b'value="ze/zir"' in changed and b'value="queer" checked' in changed
    assert b'value="rainbow" checked' not in changed
    assert save().status_code == 303
    public_page = guest.get("/").data
    assert b'ze/zir' not in public_page and b'/static/flags/queer.svg' not in public_page


def test_same_token_fills_missing_locations_without_overwriting_and_replace_clears(setup_app):
    items = [round_item("runner", 4695)]
    app = create_app(fetch_rankings=lambda _: parse_rankings(items))
    client = app.test_client()
    client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    runner = app.test_client()
    path = f"/days/{DATE}?player=runner"

    def save(url=LINK):
        return client.post("/admin/challenge", data={"day": DATE, "url": url, "csrf": csrf(client)})

    assert save().status_code == 303
    with write_session(app.extensions["scoreboard_db"]) as db:
        db.add(User(id=10, geoguessr_user_id="runner", status="approved"))
    with runner.session_transaction() as browser:
        browser.update(geoguessr_verified=True, user_id=10)
    assert b"no official locations" in runner.get(path).data
    items[:] = [round_item("runner", 4695, lat=41.123456, guess=42.234567)]
    avatar = "https://images.geoguessr.com/pins/runner.png"
    items[0]["game"]["player"]["pin"] = {"url": avatar}
    save()
    assert b"41.123456" in runner.get(path).data
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.get(Player, "runner").avatar_url == avatar
    items[:] = [round_item("runner", 4695, lat=40.56789)]
    items[0]["game"]["rounds"].append({"lat": 60.54321, "lng": 30.12345})
    save()
    page = runner.get(path).data
    assert b"41.123456" in page and b"60.54321" in page and b"40.56789" not in page
    items[:] = [{"userId": "other", "playerName": "Other", "totalScore": 919}]
    save(LINK + "2")
    page = runner.get(path).data
    assert b"Other" in page and b"round-pins" not in page and b"41.123456" not in page
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.scalars(select(DayLocation)).all() == []
        assert db.scalars(select(ResultRound)).all() == []
        assert db.get(Player, "runner").avatar_url == avatar


def test_startup_adds_pronouns_and_avatar_to_existing_players(setup_app):
    engine = create_app().extensions["scoreboard_db"]
    with engine.begin() as db:
        db.exec_driver_sql("ALTER TABLE players DROP COLUMN pronouns")
        db.exec_driver_sql("ALTER TABLE players DROP COLUMN avatar_url")
        db.exec_driver_sql("ALTER TABLE players DROP COLUMN geoguessr_name")
        db.exec_driver_sql("ALTER TABLE players DROP COLUMN custom_display_name")
        db.exec_driver_sql("ALTER TABLE players DROP COLUMN custom_avatar_url")
        db.exec_driver_sql("DROP TABLE player_avatars")
        db.exec_driver_sql("INSERT INTO players (user_id, display_name) VALUES ('runner', 'Runner')")
    engine.dispose()
    app = create_app()
    with Session(app.extensions["scoreboard_db"]) as db:
        player = db.get(Player, "runner")
        assert player.display_name == "Runner" and player.pronouns is None
        assert player.avatar_url is None
        assert player.geoguessr_name == "Runner" and not player.custom_display_name
        assert player.custom_avatar_url is None
        assert db.get(PlayerAvatar, "runner") is None


def test_individual_rankings_have_their_own_page(setup_app):
    rankings = parse_rankings([
        {"userId": f"runner-{index}", "playerName": f"Runner {index:02}", "totalScore": 2000 - index}
        for index in range(1, 12)
    ])
    client = create_app(fetch_rankings=lambda _: rankings).test_client()
    client.post("/admin/challenge", data={"day": DATE, "url": LINK}, headers={"X-Admin-Key": setup_app})
    path = f"/days/{DATE}"
    board_page = client.get(path)
    assert b"Runner 01" in board_page.data
    assert b"Runner 10" not in board_page.data and b"Runner 11" not in board_page.data
    assert f'href="{path}/leaderboards"'.encode() in board_page.data
    full_page = client.get(path + "/leaderboards")
    assert b"Runner 11" in full_page.data
    assert f'href="{path}?player=runner-11#locations"'.encode() in full_page.data


@pytest.mark.parametrize("name", ["", "   ", "x" * 41, "a\tb", "a\u200db", " OrGaNiZeR ", "ADMIN"])
def test_display_name_parser_rejects_invalid_names(name):
    with pytest.raises(ValueError):
        parse_display_name(name)


def test_custom_display_name_survives_import_and_reconnect(spoilers, profiles):
    app, _, runner, _, _, guest, historical, _ = spoilers
    engine = app.extensions["scoreboard_db"]

    for path in ("/", "/profile"):
        page = runner.get(path).data
        for field in ("display_name", "avatar_upload", "custom_avatar_url", "clear_avatar"):
            assert f'name="{field}"'.encode() in page
        assert b'enctype="multipart/form-data"' in page
        assert b"GeoGuessr username" in page and b"Runner" in page
    assert b'name="display_name"' not in guest.get("/").data

    def save(name):
        return runner.post("/profile", data={
            "csrf": csrf(runner, "/profile"), "display_name": name,
        })

    assert save("  Daily Runner  ").status_code == 303
    for name in ("   ", "x" * 41, "Bad\u200bName", "organizer", "Admin"):
        assert save(name).status_code == 400
    board = guest.get("/").data
    assert re.search(rb"<li>\s*<span class=\"standing-player\">.*?<span>\s*Daily Runner", board, re.S)
    assert re.search(rb'<dd class="highlight-detail">\s*Daily Runner', board)
    assert b'aria-label="Daily Runner" title="Daily Runner"' in guest.get("/leaderboards").data

    rankings = parse_rankings([
        {"userId": "runner", "playerName": "Imported Runner", "totalScore": 5009},
        {"userId": "other", "playerName": "Imported Other", "totalScore": 919},
    ])
    with write_session(engine) as db:
        import_day(db, historical, parse_challenge(LINK), rankings)
    with Session(engine) as db:
        player = db.get(Player, "runner")
        assert (player.display_name, player.geoguessr_name) == ("Daily Runner", "Imported Runner")
        other = db.get(Player, "other")
        assert (other.display_name, other.geoguessr_name) == ("Imported Other", "Imported Other")

    profiles["runner"]["nick"] = "Reconnected Runner"
    connect(runner, profiles)
    page = runner.get("/profile").data
    assert b'value="Daily Runner"' in page and b"Reconnected Runner" in page
    assert save("").status_code == 303
    assert save("Daily Runner").status_code == 303
    assert save("  Reconnected Runner  ").status_code == 303
    with Session(engine) as db:
        player = db.get(Player, "runner")
        assert player.display_name == player.geoguessr_name == "Reconnected Runner"
        assert not player.custom_display_name

    assert save("Daily Runner").status_code == 303
    assert save("").status_code == 303
    with Session(engine) as db:
        player = db.get(Player, "runner")
        assert player.display_name == "Reconnected Runner" and not player.custom_display_name


def test_custom_avatar_upload_url_and_clear(spoilers, profiles):
    app, _, runner, _, _, guest, historical, _ = spoilers
    engine = app.extensions["scoreboard_db"]
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aRZkAAAAASUVORK5CYII="
    )
    avatar_url = "https://example.org/avatar.png"
    pin_url = "https://images.geoguessr.com/pins/runner.png"
    imported_pin = "https://images.geoguessr.com/pins/new.png"

    def save(**fields):
        return runner.post("/profile", data={"csrf": csrf(runner, "/profile"), **fields})

    assert save(custom_avatar_url=avatar_url).status_code == 303
    assert save(custom_avatar_url="").status_code == 303
    assert f'src="{avatar_url}"'.encode() in runner.get("/").data
    assert save(avatar_upload=(BytesIO(png), "avatar.png", "text/plain"),
                custom_avatar_url="javascript:ignored", clear_avatar="1",
                display_name="Daily Runner", pronouns="they/them").status_code == 303

    with Session(engine) as db:
        upload = db.get(PlayerAvatar, "runner")
        assert upload.mime_type == "image/png"
        stored_bytes = upload.image_data
        assert db.get(Player, "runner").custom_avatar_url is None
        version = upload.content_hash
    path = f"/avatars/runner?v={version}"
    assert path.encode() in runner.get("/").data
    assert path.encode() in runner.get("/profile").data
    for route in ("/", "/leaderboards", f"/days/{historical}/leaderboards"):
        standings = guest.get(route).data
        assert re.search(rb'aria-label="Daily Runner"[^>]*>\s*<span aria-hidden="true">DR</span>\s*'
                         + rb'<img src="' + re.escape(path.encode()) + rb'"', standings)
    image = guest.get(path)
    assert image.data == stored_bytes and image.mimetype == "image/png"
    with Image.open(BytesIO(image.data)) as stored:
        stored.load()
        assert stored.format == "PNG" and stored.size == (1, 1) and stored.mode == "RGBA"
    assert image.cache_control.public and image.cache_control.max_age == 300
    assert image.headers["X-Content-Type-Options"] == "nosniff"
    assert guest.get(path, headers={"If-None-Match": image.headers["ETag"]}).status_code == 304

    for unsafe in ("http://example.org/a", "javascript:alert(1)", "data:image/png;base64,x",
                   "file:///a.png", "https://user:pass@example.org/a", "https://example.org/a b",
                   "https://example.org/a\\b", "https://example.org/a\u200b", "https://" + "x" * 2048):
        response = save(custom_avatar_url=unsafe, display_name="Changed")
        assert response.status_code == 400 and b"Enter an HTTPS image URL" in response.data
    for invalid in (b"<svg/>", b"<html>image</html>", png[:20]):
        response = save(
            avatar_upload=(BytesIO(invalid), "avatar.png"), display_name="Changed",
            pronouns="they/them", flags=["rainbow"], custom_avatar_url=avatar_url,
        )
        assert response.status_code == 400
        assert b"Upload a valid JPEG, PNG, or WebP image." in response.data
        assert b'value="Changed"' in response.data and b'value="rainbow" checked' in response.data
        assert b'value="they/them" selected' in response.data and f'value="{avatar_url}"'.encode() in response.data
    page = runner.get("/profile").data
    assert all(value in page for value in (path.encode(), b'value="Daily Runner"', b'value="they/them" selected'))

    profiles["runner"]["pin"] = {"url": pin_url}
    connect(runner, profiles)
    with Session(engine) as db:
        assert db.get(Player, "runner").avatar_url == pin_url
    items = [round_item("runner", 5009)]
    items[0]["game"]["player"]["pin"] = {"url": imported_pin}
    with write_session(engine) as db:
        import_day(db, historical, parse_challenge(LINK), parse_rankings(items))
    assert path.encode() in runner.get("/").data

    assert save(custom_avatar_url=avatar_url).status_code == 303
    assert guest.get(path).status_code == 404
    assert f'src="{avatar_url}"'.encode() in runner.get("/").data
    assert save(clear_avatar="1", custom_avatar_url=avatar_url).status_code == 303
    assert f'src="{imported_pin}"'.encode() in runner.get("/").data
    assert f'src="{imported_pin}"'.encode() in guest.get("/leaderboards").data
    with write_session(engine) as db:
        db.get(Player, "runner").avatar_url = None
    assert save(avatar_upload=(BytesIO(png), "avatar.png")).status_code == 303
    assert save(clear_avatar="1").status_code == 303
    assert guest.get(path).status_code == 404
    assert b'>DR</span>' in runner.get("/").data


def test_large_profile_photo_and_upload_limits(spoilers):
    app, _, runner, _, _, guest, _, _ = spoilers
    photo = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.effect_noise((2400, 1800), 90).convert("RGB").save(photo, "JPEG", quality=96, exif=exif)
    assert 512 * 1024 < photo.tell() < AVATAR_UPLOAD_LIMIT
    original_size = photo.tell()
    photo.seek(0)
    token = csrf(runner, "/profile")
    response = runner.post("/profile", data={"csrf": token, "avatar_upload": (photo, "phone.jpg")})
    assert response.status_code == 303
    served = guest.get("/avatars/runner")
    assert served.status_code == 200 and served.mimetype == "image/jpeg"
    assert len(served.data) < original_size
    with Image.open(BytesIO(served.data)) as stored:
        stored.load()
        assert stored.size == (384, 512)
        assert 274 not in stored.getexif()

    message = b"Upload a profile picture no larger than 8 MiB."
    response = runner.post("/profile", data={
        "csrf": token, "avatar_upload": (BytesIO(b"x" * (AVATAR_UPLOAD_LIMIT + 1)), "too-big.jpg"),
    })
    assert response.status_code == 400 and message in response.data

    response = runner.post("/profile", data={
        "csrf": token,
        "avatar_upload": (BytesIO(b"x" * app.config["MAX_CONTENT_LENGTH"]), "too-big.jpg"),
        "next": "//example.org",
    })
    assert response.status_code == 303 and response.location == "/profile"
    page = runner.get(response.location)
    assert message in page.data
    for body in (response.data, page.data):
        assert b"Request Entity Too Large" not in body
        assert b"The data value transmitted exceeds the capacity limit." not in body
    assert guest.get("/avatars/runner").data == served.data
