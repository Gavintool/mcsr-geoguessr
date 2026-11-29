import hashlib
import hmac
import os
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .geoguessr import GeoGuessr, ImportError as RankingsError, parse_challenge
from .models import Base, Day, Membership, Player, Team, write_session
from .seed import seed_demo
from .store import board, import_day


def flag(name, default=False):
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean.")


def database_url():
    try:
        url = make_url(os.getenv("DATABASE_URL") or "sqlite:///./data/app.db")
        if url.drivername in {"postgres", "postgresql", "postgresql+psycopg"}:
            return url.set(drivername="postgresql+psycopg")
        if url.drivername == "sqlite":
            if url.database and url.database != ":memory:":
                Path(url.database).parent.mkdir(parents=True, exist_ok=True)
            return url
    except Exception:
        raise RuntimeError("Could not configure DATABASE_URL.") from None
    raise RuntimeError("DATABASE_URL must use SQLite or PostgreSQL.")


def iso_day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Enter a date in YYYY-MM-DD format.")
    return parsed


def matches(value, expected):
    return isinstance(value, str) and hmac.compare_digest(value.encode(), expected.encode())


def create_app(*, fetch_rankings=None):
    load_dotenv()
    app = Flask(__name__)
    admin_key = os.getenv("ADMIN_KEY", "")
    zone = ZoneInfo(os.getenv("DAY_TIMEZONE") or "America/New_York")
    url = database_url()
    sqlite = url.drivername == "sqlite"
    app.config.update(
        SECRET_KEY=hmac.digest(admin_key.encode(), b"mcsr-session-v1", hashlib.sha256)
        if admin_key else secrets.token_bytes(32),
        SESSION_COOKIE_SECURE=os.getenv("RENDER") == "true",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        MAX_CONTENT_LENGTH=32 * 1024,
    )
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    if sqlite:
        @event.listens_for(engine, "connect")
        def enforce_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    app.extensions["scoreboard_db"] = engine
    if fetch_rankings is None:
        fetch_rankings = GeoGuessr(
            os.getenv("GEOGUESSR_NCFA", ""), flag("GEOGUESSR_TIMEOUT_PLAY")
        ).fetch

    def today():
        return datetime.now(zone).date()

    seed_enabled = flag("SEED_DEMO", sqlite)
    try:
        with write_session(engine) as db:
            Base.metadata.create_all(db.connection())
            if seed_enabled:
                seed_demo(db, today())
    except Exception:
        engine.dispose()
        raise RuntimeError("Could not initialize the scoreboard database.") from None

    @app.errorhandler(SQLAlchemyError)
    def database_error(_):
        return "The scoreboard database is temporarily unavailable.", 503

    @app.get("/health")
    def health():
        return "ok\n", 200

    @app.get("/")
    @app.get("/days/<day>")
    def public(day=None):
        try:
            current_day = today() if day is None else iso_day(day)
        except ValueError:
            abort(404)
        with Session(engine) as db:
            entry = db.get(Day, current_day)
            teams, rankings = board(db, current_day)
            return render_template(
                "public.html", day=current_day, entry=entry, teams=teams, rankings=rankings
            )

    @app.after_request
    def protect_admin_cache(response):
        if request.path.startswith("/admin"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def header_auth():
        scheme, _, key = request.headers.get("Authorization", "").partition(" ")
        return matches(request.headers.get("X-Admin-Key"), admin_key) or (
            scheme.lower() == "bearer" and matches(key, admin_key)
        )

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def require_admin():
        if not admin_key:
            abort(503, "The admin key is not configured.")
        if header_auth():
            return
        if not session.get("admin"):
            abort(403, "Organizer login required.")
        require_csrf()

    def require_csrf():
        if not session.get("csrf") or not matches(request.form.get("csrf"), session["csrf"]):
            abort(403, "Invalid form token. Reload the organizer page and try again.")

    @app.get("/admin")
    def admin():
        configured = bool(admin_key)
        logged_in = configured and (session.get("admin") or header_auth())
        context = {"configured": configured, "logged_in": logged_in, "csrf": csrf_token() if configured else ""}
        if logged_in:
            with Session(engine) as db:
                day = today()
                context.update(
                    day=day,
                    entry=db.get(Day, day),
                    teams=db.scalars(select(Team).order_by(Team.name_key)).all(),
                    players=db.execute(
                        select(Player, Membership.team_id)
                        .outerjoin(Membership, Membership.player_id == Player.user_id)
                        .order_by(Player.display_name, Player.user_id)
                    ).all(),
                )
        return render_template("admin.html", **context)

    @app.post("/admin/login")
    def login():
        if not admin_key:
            abort(503, "The admin key is not configured.")
        require_csrf()
        if not matches(request.form.get("key"), admin_key):
            flash("Incorrect admin key.")
        else:
            session.clear()
            session.permanent = True
            session["admin"] = True
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/challenge")
    def challenge():
        require_admin()
        try:
            try:
                day = iso_day(request.form.get("day", ""))
            except ValueError:
                raise ValueError("Enter a date in YYYY-MM-DD format.") from None
            challenge = parse_challenge(request.form.get("url", ""))
            rankings = fetch_rankings(challenge)
            with write_session(engine) as db:
                import_day(db, day, challenge, rankings)
            flash(f"Rankings refreshed for {day.isoformat()}." if rankings else
                  f"Challenge saved for {day.isoformat()}. GeoGuessr returned no rankings.")
        except (ValueError, RankingsError) as error:
            flash(str(error))
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/teams")
    def create_team():
        require_admin()
        name = request.form.get("name", "").strip()
        if not 1 <= len(name) <= 100 or any(ord(char) < 32 for char in name):
            flash("Enter a team name between 1 and 100 characters.")
        else:
            with write_session(engine) as db:
                key = name.casefold()
                if db.scalar(select(Team.id).where(Team.name_key == key)) is None:
                    db.add(Team(name=name, name_key=key))
                    flash("Team added.")
                else:
                    flash("A team with that name already exists.")
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/memberships")
    def assign():
        require_admin()
        player_id = request.form.get("player_id", "")
        value = request.form.get("team_id")
        try:
            team_id = None if value == "" else int(value)
            if team_id is not None and not 0 < team_id < 2**31:
                raise ValueError
        except (TypeError, ValueError):
            abort(400, "Select a valid team.")
        with write_session(engine) as db:
            if "\x00" in player_id or not db.get(Player, player_id):
                abort(404, "Player not found.")
            if team_id is not None and not db.get(Team, team_id):
                abort(404, "Team not found.")
            membership = db.get(Membership, player_id)
            if team_id is None:
                if membership:
                    db.delete(membership)
            elif membership:
                membership.team_id = team_id
            else:
                db.add(Membership(player_id=player_id, team_id=team_id))
        flash("Team assignment saved.")
        return redirect(url_for("admin"), code=303)

    return app
