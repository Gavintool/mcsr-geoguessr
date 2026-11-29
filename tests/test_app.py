import re
import secrets

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from mcsr_geoguessr.app import create_app
from mcsr_geoguessr.geoguessr import ImportError as RankingsError, parse_rankings
from mcsr_geoguessr.models import Day, Membership, Result, Team, User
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


def csrf(client, path="/admin"):
    return re.search(rb'name="csrf" value="([^"]+)"', client.get(path).data)[1].decode()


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
    assert "exampletoken" not in page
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
    assert LINK.encode() not in client.get(f"/days/{DATE}").data
    assert client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)}).status_code == 303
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
    assert client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)}).status_code == 303
    page = client.get(f"/days/{DATE}").data
    assert (LINK + "2").encode() in page
    assert b"No rankings yet" in page


def signup(client, password, email="Runner@example.com", profile="runner"):
    return client.post("/signup", data={
        "email": email, "password": password, "profile": profile,
        "csrf": csrf(client, "/signup"),
    }, follow_redirects=True)


def test_demo_account_access_and_scoring(setup_app, monkeypatch):
    monkeypatch.setenv("SEED_DEMO", "1")
    demo_link = b'https://www.geoguessr.com/challenge/exampletoken'

    def fetch(challenge):
        assert challenge.token == "exampletoken"
        return parse_rankings([{"userId": "runner", "playerName": "Runner", "totalScore": 31000}])

    app = create_app(fetch_rankings=fetch)
    organizer, runner, anonymous = (app.test_client() for _ in range(3))
    password = secrets.token_urlsafe(16)
    assert demo_link not in anonymous.get("/").data
    assert runner.post("/signup").status_code == 403
    assert b"Access requested" in signup(
        runner, password, profile="https://geoguessr.com/user/runner/stats?tab=games"
    ).data
    assert runner.post("/logout").status_code == 403
    runner.post("/logout", data={"csrf": csrf(runner, "/request-access")})
    assert runner.post("/login", data={"email": "runner@example.com", "password": password}).status_code == 403
    result = runner.post("/login", data={
        "email": "RUNNER@example.com", "password": password, "csrf": csrf(runner, "/login"),
    }, follow_redirects=True)
    assert b"Access requested" in result.data
    assert demo_link not in runner.get("/").data

    engine = app.extensions["scoreboard_db"]
    with Session(engine) as db:
        user = db.scalar(select(User))
        assert (user.email, user.status, user.geoguessr_user_id) == ("runner@example.com", "pending", "runner")
        assert user.password_hash != password
        user_id = user.id
    grant = f"/admin/users/{user_id}/grant"
    deny = f"/admin/users/{user_id}/deny"
    for action in (grant, deny):
        assert anonymous.post(action).status_code == 403
        assert runner.post(action, data={"csrf": csrf(runner, "/")}).status_code == 403

    organizer.post("/admin/login", data={"key": setup_app, "csrf": csrf(organizer)})
    assert demo_link in organizer.get("/").data
    assert b"runner@example.com" in organizer.get("/admin").data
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
    total = {"Red": 24810, "Blue": 21440, "Green": 18905}[team_name] + 31000
    assert f'{team_name}</td><td class="num">{total:,}'.encode() in anonymous.get("/").data
    organizer.post(deny, data={"csrf": csrf(organizer)})
    page = runner.get("/").data
    assert b"Access denied" in page
    assert demo_link not in page


def test_grant_without_teams_then_assign(setup_app):
    app = create_app()
    runner, organizer = app.test_client(), app.test_client()
    signup(runner, secrets.token_urlsafe(16))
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


def test_accounts_require_unique_casefolded_email_and_profile(setup_app):
    app = create_app()
    password = secrets.token_urlsafe(16)
    signup(app.test_client(), password)
    assert b"That email is already registered." in signup(
        app.test_client(), password, email="RUNNER@EXAMPLE.COM", profile="another"
    ).data
    assert b"That GeoGuessr account is already linked." in signup(
        app.test_client(), password, email="other@example.com"
    ).data


def test_theme_and_public_access_without_keys(setup_app, monkeypatch):
    monkeypatch.setenv("ADMIN_KEY", "")
    client = create_app().test_client()
    signup(client, secrets.token_urlsafe(16))
    for path in ("/", "/signup", "/login", "/request-access", "/admin"):
        page = client.get(path).data
        head = page.split(b"</head>")[0]
        assert b'localStorage.getItem("theme")' in head
        assert head.index(b'document.documentElement.dataset.theme') < head.index(b'rel="stylesheet"')
        assert b'data-appearance="light"' in page
        assert b'data-appearance="dark"' in page
    assert b"Access requested" in client.get("/request-access").data


def test_daily_creates_once_even_after_failed_refresh(setup_app, monkeypatch):
    cookie = secrets.token_urlsafe(24)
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
            "map": "65c86935d327035509fd616f", "rounds": 10, "timeLimit": 30,
            "forbidMoving": True, "forbidRotating": True, "forbidZooming": True,
        }),
        ("GET", "https://www.geoguessr.com/api/v3/results/highscores/daily-example", None),
        ("GET", "https://www.geoguessr.com/api/v3/results/highscores/daily-example", None),
    ]
    with Session(app.extensions["scoreboard_db"]) as db:
        assert db.scalar(select(Day.challenge_token)) == "daily-example"


def test_daily_missing_cookie_and_cli_exit_status(setup_app, monkeypatch, capsys):
    from mcsr_geoguessr.daily import main

    client = create_app().test_client()
    client.post("/admin/login", data={"key": setup_app, "csrf": csrf(client)})
    response = client.post("/admin/daily/create", data={"csrf": csrf(client)}, follow_redirects=True)
    assert b"The GeoGuessr cookie is not configured." in response.data
    assert client.get("/").status_code == 200
    assert main() == 0
    assert "Daily challenge skipped" in capsys.readouterr().out
    monkeypatch.setenv("DATABASE_URL", "invalid")
    assert main() != 0
    assert "Daily challenge failed" in capsys.readouterr().err
