import re
import secrets

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from mcsr_geoguessr.app import create_app
from mcsr_geoguessr.geoguessr import ImportError as RankingsError, parse_rankings
from mcsr_geoguessr.models import Day, Result, Team
from mcsr_geoguessr.scoring import team_day_score

DATE = "2026-11-29"
LINK = "https://www.geoguessr.com/challenge/sample"


@pytest.fixture
def setup_app(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("SEED_DEMO", "false")
    monkeypatch.setenv("GEOGUESSR_NCFA", "")
    monkeypatch.setenv("GEOGUESSR_TIMEOUT_PLAY", "false")
    monkeypatch.setenv("DAY_TIMEZONE", "America/New_York")
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("ADMIN_KEY", key)
    return key


def csrf(client):
    return re.search(rb'name="csrf" value="([^"]+)"', client.get("/admin").data)[1].decode()


def test_demo_public_and_empty_day(setup_app, monkeypatch):
    monkeypatch.setenv("SEED_DEMO", "1")
    first = create_app()
    app = create_app()
    with Session(app.extensions["scoreboard_db"]) as db:
        assert len(db.scalars(select(Day)).all()) == 1
    first.extensions["scoreboard_db"].dispose()
    client = app.test_client()
    page = client.get("/").get_data(as_text=True)
    assert '<dt>MCSR seed</dt>\n      <dd class="empty">—</dd>' in page
    assert 'href="https://www.geoguessr.com/challenge/exampletoken"' in page
    assert 'Red</td><td class="num">24,810' in page
    assert '<table aria-labelledby="rankings-heading">' in page
    assert '<td class="unmapped">—</td>' in page
    empty = client.get("/days/2000-01-01").get_data(as_text=True)
    assert '<dt>GeoGuessr</dt>' in empty and "No rankings yet." in empty
    assert client.get("/days/20000101").status_code == 404
    assert client.get("/health").data == b"ok\n"


def test_no_admin_key(setup_app, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "")
    client = create_app().test_client()
    assert client.get("/").status_code == 200
    assert b"The admin key is not configured." in client.get("/admin").data
    for route in ("login", "challenge", "teams", "memberships"):
        assert client.post(f"/admin/{route}", headers={"X-Admin-Key": setup_app}).status_code == 503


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
    challenge = {"day": DATE, "url": LINK, "csrf": token}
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
    page = f"/days/{DATE}"
    assert b'Red</td><td class="num">3,400' in client.get(page).data
    assert b"Chloe" in client.get(page).data
    scores["Alice"] = 6000
    client.post("/admin/challenge", data=challenge)
    assert b'Red</td><td class="num">8,300' in client.get(page).data
    with Session(engine) as db:
        results = {row.player_id: row for row in db.scalars(select(Result))}
        assert len(results) == 3
        assert (results["alice"].total_score, results["alice"].placement) == (6000, 1)

    client.post("/admin/memberships", data={"player_id": "bruno", "team_id": "", "csrf": token})
    assert b'Red</td><td class="num">6,000' in client.get(page).data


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
    assert LINK.encode() in client.get(f"/days/{DATE}").data


def test_scoring():
    assert team_day_score(iter([12, 45, 3])) == 60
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
    page = client.get(f"/days/{DATE}").data
    assert (LINK + "2").encode() in page
    assert b"No rankings yet" in page
