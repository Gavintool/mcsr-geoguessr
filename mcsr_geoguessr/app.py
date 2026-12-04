import hashlib
import hmac
import os
import random
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from threading import Lock, Thread
from time import monotonic, sleep, time
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, redirect, render_template, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadSignature
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from werkzeug.exceptions import RequestEntityTooLarge

from .account import (
    AVATAR_REQUEST_LIMIT, AVATAR_SIZE_ERROR, AVATAR_UPLOAD_LIMIT, AVATAR_UPLOAD_LIMIT_MIB,
    AccountView, account_avatar, parse_avatar_upload, parse_avatar_url, parse_display_name, player_avatar,
)
from .daily_service import update_daily
from .flags import FLAGS, PRONOUN_LIMIT, PRONOUN_PRESETS, parse_preferences
from .geoguessr import BASE, DEFAULT_MAP_ID, GeoGuessr, ImportError as RankingsError
from .geoguessr import fetch_profile, parse_challenge, parse_map_id, parse_profile
from .minecraft import (
    GAPCHECK_URL, SEED_FIELDS, format_time, parse_seeds, recent_ranked_seed, redeem_minecraft_code,
)
from .models import (
    Base, ConnectVerification, Day, Membership, MinecraftAccount, MinecraftAttempt, MinecraftChallenge,
    Player, PlayerAvatar, PlayerFlag, Team, User, migrate_players, migrate_users, write_session,
)
from .ranked_games import first_daily_attempt, validate_review_match
from .scoring import MINECRAFT_MAX_POINTS, dilute, format_distance, round_highlights
from .seed import seed_demo
from .store import (
    assign_team, board, import_day, link_minecraft, minecraft_reviews, minecraft_team_times, past_challenges, player_flags,
    reset_challenge, reveal_board, review_minecraft_match, save_minecraft_seed, team_standings,
    total_standings, update_linked_identity, wipe_progress,
)


DEFAULT_ORGANIZER_ID = "64804d254d58427977b51bf1"
CONNECT_SECONDS = 15 * 60
CONNECT_ATTEMPTS = 5
VERIFIED_SESSION_LIFETIME = timedelta(days=400)


class GeoGuessrSessionInterface(SecureCookieSessionInterface):
    def open_session(self, app, request):
        browser_session = super().open_session(app, request)
        if browser_session is None or browser_session:
            return browser_session

        cookie = request.cookies.get(self.get_cookie_name(app))
        if not cookie:
            return browser_session
        serializer = self.get_signing_serializer(app)
        try:
            data = serializer.loads(cookie, max_age=int(VERIFIED_SESSION_LIFETIME.total_seconds()))
        except BadSignature:
            return browser_session
        if data.get("geoguessr_verified"):
            return self.session_class(data)
        return browser_session

    def get_expiration_time(self, app, browser_session):
        if browser_session.permanent and browser_session.get("geoguessr_verified"):
            return datetime.now(timezone.utc) + VERIFIED_SESSION_LIFETIME
        return super().get_expiration_time(app, browser_session)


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


def profile_return_path(value):
    if (value.startswith("/") and not value.startswith("//")
            and "\\" not in value and not any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return value
    return url_for("profile")


def map_pin(round_index, lat, lng, label, **extra):
    return dict(round=round_index, lat=lat, lng=lng, label=label,
                maps=f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat},{lng}",
                **extra)


def create_app(*, fetch_rankings=None, create_challenge=None, schedule_dailies=False):
    load_dotenv()
    app = Flask(__name__)
    app.session_interface = GeoGuessrSessionInterface()
    admin_key = os.getenv("ADMIN_KEY", "")
    cookie = os.getenv("GEOGUESSR_NCFA", "")
    organizer_id = parse_profile(os.getenv("GEOGUESSR_ORGANIZER_ID") or DEFAULT_ORGANIZER_ID)
    cache_seconds = max(0, int(os.getenv("GEOGUESSR_RANKINGS_CACHE_SECONDS") or "90"))
    rankings_lock = Lock()
    refreshed = {}
    daily_error = {}
    zone = ZoneInfo(os.getenv("DAY_TIMEZONE") or "America/New_York")
    url = database_url()
    sqlite = url.drivername == "sqlite"
    seed_enabled = flag("SEED_DEMO", sqlite)
    auto_seed = flag("MCSR_AUTO_SEED", not seed_enabled)
    minecraft_lock = Lock()
    seed_retry = (None, 0)
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY") or (
            hmac.digest(admin_key.encode(), b"mcsr-session-v1", hashlib.sha256)
            if admin_key else secrets.token_bytes(32)
        ),
        SESSION_COOKIE_SECURE=os.getenv("RENDER") == "true",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        GEOGUESSR_COOKIE_CONFIGURED=bool(cookie),
        MAX_CONTENT_LENGTH=AVATAR_REQUEST_LIMIT,
    )
    engine = create_engine(
        url, pool_pre_ping=True, hide_parameters=True,
        connect_args={"timeout": 10} if sqlite else {},
    )
    if sqlite:
        @event.listens_for(engine, "connect")
        def enforce_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    app.extensions["scoreboard_db"] = engine
    geoguessr = GeoGuessr(cookie, flag("GEOGUESSR_TIMEOUT_PLAY"))
    can_refresh = bool(cookie) or fetch_rankings is not None
    fetch_rankings = fetch_rankings or geoguessr.fetch

    def create_from_config():
        try:
            rounds = int(os.getenv("GEOGUESSR_ROUNDS") or "10")
            time_limit = int(os.getenv("GEOGUESSR_TIME_LIMIT") or "30")
        except ValueError:
            raise ValueError("GeoGuessr rounds and time limit must be positive integers.") from None
        if rounds < 1 or time_limit < 1:
            raise ValueError("GeoGuessr rounds and time limit must be positive integers.")
        settings = {
            "map": parse_map_id(os.getenv("GEOGUESSR_MAP_ID") or DEFAULT_MAP_ID),
            "rounds": rounds,
            "roundCount": rounds,
            "timeLimit": time_limit,
            "forbidMoving": flag("GEOGUESSR_FORBID_MOVING", True),
            "forbidRotating": flag("GEOGUESSR_FORBID_ROTATING", True),
            "forbidZooming": flag("GEOGUESSR_FORBID_ZOOMING", True),
        }
        return geoguessr.create(settings)

    def today():
        return datetime.now(zone).date()

    def day_bounds(day):
        midnight = datetime.min.time()
        return (int(datetime.combine(day, midnight, zone).timestamp()),
                int(datetime.combine(day + timedelta(days=1), midnight, zone).timestamp()))

    def ensure_minecraft_seed(day):
        nonlocal seed_retry
        if not auto_seed or not minecraft_lock.acquire(blocking=False):
            return
        try:
            retry_day, retry_at = seed_retry
            if retry_day == day and monotonic() < retry_at:
                return
            with Session(engine) as db:
                if db.get(MinecraftChallenge, day) is not None:
                    return
                excluded = set(db.scalars(select(MinecraftChallenge.match_id).where(
                    MinecraftChallenge.match_id.is_not(None),
                )))
            found = recent_ranked_seed(datetime.now(timezone.utc), excluded)
            if found is None:
                seed_retry = (day, monotonic() + 600)
                return
            match_id, seeds = found
            with write_session(engine) as db:
                if today() == day and db.get(MinecraftChallenge, day) is None:
                    used = select(MinecraftChallenge).where(MinecraftChallenge.match_id == match_id).exists()
                    if not db.scalar(select(used)):
                        save_minecraft_seed(db, day, seeds, match_id)
                        return match_id
        finally:
            minecraft_lock.release()

    def create_today_challenge():
        if not cookie:
            raise RankingsError("The GeoGuessr cookie is not configured.")
        return (create_challenge or create_from_config)()

    def mark_refreshed(day, token):
        refreshed[day] = (token, monotonic() + cache_seconds)

    def refresh_daily(day, *, create, cached=False):
        if cached:
            with Session(engine) as db:
                entry = db.get(Day, day)
                token = entry.challenge_token if entry else None
            cached_token, expires = refreshed.get(day, (None, 0))
            if (not token and not create) or (
                token and cached_token == token and monotonic() < expires
            ):
                return
        refreshed.clear()
        daily_error.clear()
        try:
            message = update_daily(
                engine, day, create_today_challenge, fetch_rankings, create=create,
                on_refreshed=lambda token: mark_refreshed(day, token),
            )
        except (ValueError, RankingsError) as error:
            daily_error[day] = str(error)
            raise
        return message

    def daily(*, create=True):
        with rankings_lock:
            return refresh_daily(today(), create=create)

    def publish_daily_challenges():
        while True:
            day = today()
            try:
                match_id = ensure_minecraft_seed(day)
                if match_id is not None:
                    app.logger.info("Published the Minecraft seed for %s from Ranked match %s.", day, match_id)
            except SQLAlchemyError:
                app.logger.exception("Could not publish the Minecraft seed for %s.", day)

            if cookie and today() == day and rankings_lock.acquire(blocking=False):
                try:
                    with Session(engine) as db:
                        entry = db.get(Day, day)
                        missing = entry is None or not entry.challenge_token
                    if missing:
                        refresh_daily(day, create=True)
                except (ValueError, RankingsError) as error:
                    app.logger.warning("Could not update the GeoGuessr challenge for %s. %s", day, error)
                except SQLAlchemyError:
                    app.logger.exception("Could not update the GeoGuessr challenge for %s.", day)
                finally:
                    rankings_lock.release()

            _, midnight = day_bounds(day)
            remaining = midnight - datetime.now(timezone.utc).timestamp()
            sleep(max(0, min(60, remaining)))

    app.extensions["update_daily"] = daily

    try:
        with write_session(engine) as db:
            Base.metadata.create_all(db.connection())
            migrate_users(db.connection())
            migrate_players(db.connection())
            if seed_enabled:
                seed_demo(db, today())
    except Exception:
        engine.dispose()
        raise RuntimeError("Could not initialize the scoreboard database.") from None

    @app.errorhandler(SQLAlchemyError)
    def database_error(_):
        return "The scoreboard database is temporarily unavailable.", 503

    @app.errorhandler(RequestEntityTooLarge)
    def request_too_large(_):
        if request.endpoint == "profile" and request.method == "POST":
            flash(AVATAR_SIZE_ERROR)
            return redirect(url_for("profile"), code=303)
        return "The submitted form is too large.", 413

    @app.get("/health")
    def health():
        return "ok\n", 200

    def connected_user(db):
        # Sessions issued by the former email login do not prove profile control.
        if session.get("geoguessr_verified") and "user_id" in session:
            return db.get(User, session["user_id"])
        return None

    def account_is_admin(user):
        return user is not None and (user.is_admin or user.geoguessr_user_id == organizer_id)

    def can_play_minecraft(user):
        return user is not None and (user.status == "approved" or account_is_admin(user))

    def session_is_admin(db):
        # Emergency key login has no verified GeoGuessr account.
        if session.get("admin") and not session.get("geoguessr_verified"):
            return True
        return account_is_admin(connected_user(db))

    @app.get("/")
    @app.get("/days/<day>")
    def public(day=None):
        try:
            board_today = today()
            current_day = board_today if day is None else iso_day(day)
        except ValueError:
            abort(404)
        if current_day == board_today:
            ensure_minecraft_seed(current_day)
        if (
            current_day == board_today and can_refresh and rankings_lock.acquire(blocking=False)
        ):
            try:
                refresh_daily(current_day, create=bool(cookie), cached=True)
            except (ValueError, RankingsError):
                pass
            finally:
                rankings_lock.release()
        with Session(engine) as db:
            entry = db.get(Day, current_day)
            archived = current_day < board_today
            teams, rankings = board(db, current_day, archived=archived)
            viewer = connected_user(db)
            organizer = session_is_admin(db)
            can_play = can_play_minecraft(viewer)
            minecraft_account = db.get(MinecraftAccount, viewer.geoguessr_user_id) if can_play else None
            minecraft_attempt = (db.get(MinecraftAttempt, (current_day, minecraft_account.player_id))
                                 if minecraft_account is not None else None)
            requested_player = request.args.get("player")
            geo_rankings = [row for row in rankings if row.score.geo_raw is not None]
            selected = next((row for row in geo_rankings if row.player.user_id == requested_player), None)
            round_index = request.args.get("round", type=int)
            if round_index is not None and not 1 <= round_index < 2**31:
                abort(404)
            locations, rounds = reveal_board(db, current_day, viewer)
            closest, hardest = round_highlights(locations or (), rounds)
            best_score = max(geo_rankings, key=lambda row: (row.score.geo_raw, -row.score.geo_placement), default=None)
            podium = [team for team in teams if any(score.played for _, score in team[2])][:3]
            details = []
            if selected or round_index is not None:
                details = [
                    (detail, player) for detail, player in rounds
                    if (selected is None or player.user_id == selected.player.user_id)
                    and (round_index is None or detail.round_index == round_index)
                ]
            official = [point for point in locations or ()
                        if round_index is None or point.round_index == round_index]
            pins = [
                map_pin(point.round_index, point.lat, point.lng, "Official location")
                for point in official
            ]
            pins.extend(
                map_pin(detail.round_index, detail.guess_lat, detail.guess_lng,
                        player.display_name, guess=True)
                for detail, player in details if detail.guess_lat is not None and detail.guess_lng is not None
            )
            return render_template(
                "public.html", day=current_day, entry=entry, teams=teams, rankings=rankings,
                podium=podium, archived=archived, minecraft_team_totals=minecraft_team_times(teams),
                team_totals={row.name: row.points for row in team_standings(db, current_day)},
                viewer=viewer, organizer=organizer, flags_by_player=player_flags(db),
                is_today=current_day == board_today,
                minecraft=db.get(MinecraftChallenge, current_day) if current_day <= board_today else None,
                can_submit=can_play, minecraft_account=minecraft_account, minecraft_attempt=minecraft_attempt,
                locations=locations, pins=pins, details=details, selected=selected,
                round_index=round_index, best_score=best_score, closest=closest,
                hardest=hardest, format_distance=format_distance,
            )

    @app.post("/days/<day>/minecraft/result")
    def fetch_minecraft_game(day):
        require_csrf()
        try:
            current_day = iso_day(day)
        except ValueError:
            abort(404)
        try:
            with Session(engine) as db:
                viewer = connected_user(db)
                if not can_play_minecraft(viewer):
                    abort(403, "Approved player access required.")
                if current_day > today():
                    raise ValueError("Minecraft games can be fetched from the challenge date onward.")
                player_id = viewer.geoguessr_user_id
                account = db.get(MinecraftAccount, player_id)
                if account is None:
                    raise ValueError("Link your Minecraft account in Profile before fetching a game.")
                if db.get(MinecraftAttempt, (current_day, player_id)) is not None:
                    raise ValueError("Your first Minecraft attempt is already saved.")
                challenge = db.get(MinecraftChallenge, current_day)
                if challenge is None or challenge.revision != request.form.get("revision"):
                    raise ValueError("Reload the board to fetch a game for the current Minecraft seed.")
                uuid, revision = account.uuid, challenge.revision
                seeds = {name: getattr(challenge, name) for name, _ in SEED_FIELDS}
                seeds = {name: seeds["overworld"] if seed is None else seed for name, seed in seeds.items()}
                reviews = minecraft_reviews(db, current_day)
            attempt = first_daily_attempt(uuid, *day_bounds(current_day), seeds, reviews)
            with write_session(engine) as db:
                viewer = connected_user(db)
                if not can_play_minecraft(viewer) or viewer.geoguessr_user_id != player_id:
                    abort(403, "Approved player access required.")
                if db.get(MinecraftAttempt, (current_day, player_id)) is not None:
                    raise ValueError("Your first Minecraft attempt is already saved.")
                challenge = db.get(MinecraftChallenge, current_day)
                if (challenge is None or challenge.revision != revision
                        or minecraft_reviews(db, current_day) != reviews):
                    raise ValueError("The daily challenge changed during fetch. Try again from the board.")
                db.add(MinecraftAttempt(
                    day=current_day, player_id=player_id, match_id=attempt.match_id, time_ms=attempt.time_ms,
                ))
            flash("Your first Minecraft attempt is saved." if attempt.time_ms is not None
                  else "Your first Minecraft attempt is saved as Did not finish.")
        except ValueError as error:
            flash(str(error))
        return redirect(url_for("public", day=day), code=303)

    @app.get("/leaderboards")
    @app.get("/days/<day>/leaderboards")
    def leaderboards(day=None):
        board_today = today()
        try:
            current_day = board_today if day is None else iso_day(day)
        except ValueError:
            abort(404)
        if current_day == board_today:
            ensure_minecraft_seed(current_day)
        with Session(engine) as db:
            archived = current_day < board_today
            teams, rankings = board(db, current_day, archived=archived)
            return render_template(
                "leaderboards.html", day=current_day, teams=teams, rankings=rankings,
                team_totals=team_standings(db, current_day), totals=total_standings(db),
                has_minecraft=(current_day <= board_today and db.get(MinecraftChallenge, current_day) is not None)
                or any(row.score.minecraft_played for row in rankings),
                minecraft_team_totals=minecraft_team_times(teams),
                archived=archived, flags_by_player=player_flags(db),
                viewer=connected_user(db), organizer=session_is_admin(db),
            )

    @app.get("/archive")
    def archive():
        month = request.args.get("month", "")
        if month:
            try:
                iso_day(f"{month}-01")
            except ValueError:
                abort(404)
        with Session(engine) as db:
            months = {
                key: list(rows) for key, rows in groupby(
                    past_challenges(db, today()), key=lambda row: row.date.isoformat()[:7],
                )
            }
            return render_template(
                "archive.html", months=months, month=month,
                viewer=connected_user(db), organizer=session_is_admin(db),
            )

    @app.route("/profile", methods=["GET", "POST"])
    def profile():
        if request.method == "POST":
            require_csrf()
            with Session(engine) as db:
                if connected_user(db) is None:
                    abort(403)
            submitted_profile = {
                "name": request.form.get("display_name"),
                "pronouns": request.form.get("pronouns", ""),
                "custom_pronouns": request.form.get("custom_pronouns", ""),
                "flags": request.form.getlist("flags"),
                "avatar_url": request.form.get("custom_avatar_url", ""),
                "clear_avatar": request.form.get("clear_avatar") == "1",
            }
            submitted_name = submitted_profile["name"]
            next_path = profile_return_path(request.form.get("next", ""))
            upload = request.files.get("avatar_upload")
            clear_avatar = submitted_profile["clear_avatar"]
            custom_url = submitted_profile["avatar_url"]
            image_data = mime_type = None
            try:
                name = parse_display_name(submitted_name) if submitted_name else None
                if upload is not None and upload.filename:
                    image_data, mime_type = parse_avatar_upload(upload.stream.read(AVATAR_UPLOAD_LIMIT + 1))
                elif custom_url and not clear_avatar:
                    custom_url = parse_avatar_url(custom_url)
                pronouns, flags = parse_preferences(
                    submitted_profile["pronouns"], submitted_profile["custom_pronouns"], submitted_profile["flags"],
                )
            except ValueError as error:
                return render_template(
                    "profile.html", profile_error=str(error), submitted_profile=submitted_profile,
                    next_path=next_path,
                ), 400
            with write_session(engine) as db:
                viewer = connected_user(db)
                if viewer is None:
                    abort(403)
                player = db.get(Player, viewer.geoguessr_user_id)
                if submitted_name is not None:
                    linked_name = player.geoguessr_name
                    player.custom_display_name = name is not None and (
                        linked_name is None or name != linked_name.strip()
                    )
                    player.display_name = (
                        name if player.custom_display_name else linked_name or player.display_name
                    )
                if image_data is not None:
                    db.merge(PlayerAvatar(
                        player_id=player.user_id, mime_type=mime_type, image_data=image_data,
                        content_hash=hashlib.sha256(image_data).hexdigest(),
                    ))
                    player.custom_avatar_url = None
                elif clear_avatar or custom_url:
                    db.execute(delete(PlayerAvatar).where(PlayerAvatar.player_id == player.user_id))
                    player.custom_avatar_url = None if clear_avatar else custom_url
                player.pronouns = pronouns
                db.execute(delete(PlayerFlag).where(PlayerFlag.player_id == player.user_id))
                db.add_all(PlayerFlag(player_id=player.user_id, flag_id=flag_id) for flag_id in flags)
            flash("Profile saved.")
            return redirect(next_path, code=303)
        with Session(engine) as db:
            viewer = connected_user(db)
            if viewer is None:
                return redirect(url_for("connect"))
            return render_template("profile.html")

    @app.post("/profile/minecraft/link")
    def verify_minecraft_link():
        require_csrf()
        with Session(engine) as db:
            viewer = connected_user(db)
            if viewer is None:
                abort(403)
            player_id = viewer.geoguessr_user_id
        try:
            scheme = "https" if app.config["SESSION_COOKIE_SECURE"] else request.scheme
            uuid, username = redeem_minecraft_code(request.form.get("code", "").strip(), f"{scheme}://{request.host}")
            with write_session(engine) as db:
                viewer = connected_user(db)
                if viewer is None or viewer.geoguessr_user_id != player_id:
                    abort(403)
                link_minecraft(db, player_id, uuid, username)
            flash(f"Minecraft account linked as {username}.")
        except ValueError as error:
            flash(str(error))
        return redirect(url_for("profile"), code=303)

    @app.get("/avatars/<user_id>")
    def avatar_image(user_id):
        with Session(engine) as db:
            upload = db.get(PlayerAvatar, user_id)
            if upload is None:
                abort(404)
            response = Response(upload.image_data, mimetype=upload.mime_type)
            response.set_etag(upload.content_hash)
        response.cache_control.public = True
        response.cache_control.max_age = 300
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response.make_conditional(request)

    @app.after_request
    def protect_private_cache(response):
        if request.path.startswith("/admin") or (
            request.endpoint in {"public", "leaderboards", "archive", "profile", "connect", "verify_connect",
                                 "request_access", "logout", "fetch_minecraft_game", "verify_minecraft_link"}
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    def header_auth():
        scheme, _, key = request.headers.get("Authorization", "").partition(" ")
        return bool(admin_key) and (
            matches(request.headers.get("X-Admin-Key"), admin_key)
            or (scheme.lower() == "bearer" and matches(key, admin_key))
        )

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def require_admin():
        if header_auth():
            return
        with Session(engine) as db:
            if not session_is_admin(db):
                abort(403, "Organizer login required.")
        require_csrf()

    def require_csrf():
        if not session.get("csrf") or not matches(request.form.get("csrf"), session["csrf"]):
            abort(403, "Invalid form token. Reload the page and try again.")

    @app.context_processor
    def form_helpers():
        return {"csrf_token": csrf_token, "dilute": dilute, "flag_registry": FLAGS,
                "seed_fields": SEED_FIELDS, "format_time": format_time, "gapcheck_url": GAPCHECK_URL,
                "minecraft_max_points": MINECRAFT_MAX_POINTS,
                "pronoun_limit": PRONOUN_LIMIT, "avatar_upload_limit_mib": AVATAR_UPLOAD_LIMIT_MIB}

    @app.context_processor
    def account_context():
        linked_minecraft = None
        with Session(engine) as db:
            user = connected_user(db)
            if user is not None:
                player = db.get(Player, user.geoguessr_user_id)
                chosen = tuple(db.scalars(select(PlayerFlag.flag_id).where(
                    PlayerFlag.player_id == player.user_id
                )))
                upload_hash = db.scalar(select(PlayerAvatar.content_hash).where(
                    PlayerAvatar.player_id == player.user_id
                ))
                account = AccountView(
                    state="connected", player=player,
                    avatar=player_avatar(player, upload_hash),
                    organizer=account_is_admin(user), chosen=chosen, presets=PRONOUN_PRESETS,
                )
                if request.endpoint == "profile":
                    linked_minecraft = db.get(MinecraftAccount, player.user_id)
            elif session.get("admin") and not session.get("geoguessr_verified"):
                account = AccountView(
                    state="organizer-only", avatar=account_avatar("Organizer"), organizer=True,
                )
            else:
                account = AccountView(state="guest")
        return {"account": account, "linked_minecraft": linked_minecraft}

    @app.route("/signup", methods=["GET", "POST"])
    @app.route("/login", methods=["GET", "POST"])
    def legacy_login():
        if request.method == "POST":
            require_csrf()
        return redirect(url_for("connect"), code=303)

    @app.route("/connect", methods=["GET", "POST"])
    def connect():
        verification_id = session.get("connect_id")
        if request.method == "POST":
            require_csrf()
            profile = request.form.get("profile", "")
            try:
                profile_id = parse_profile(profile)
                fetch_profile(profile_id)
            except (ValueError, RankingsError) as error:
                flash(str(error))
                return redirect(url_for("connect"), code=303)
            now = int(time())
            new_id = secrets.token_urlsafe(32)
            with write_session(engine) as db:
                db.execute(delete(ConnectVerification).where(
                    (ConnectVerification.expires_at <= now)
                    | (ConnectVerification.session_id == verification_id)
                ))
                db.add(ConnectVerification(
                    session_id=new_id, profile_id=profile_id,
                    code="mcsr-" + secrets.token_urlsafe(16),
                    expires_at=now + CONNECT_SECONDS, attempts=0,
                ))
            session["connect_id"] = new_id
            return redirect(url_for("connect"), code=303)

        with Session(engine) as db:
            verification = db.get(ConnectVerification, verification_id) if verification_id else None
            if verification and (verification.expires_at <= time()
                                 or verification.attempts >= CONNECT_ATTEMPTS):
                verification = None
            return render_template("connect.html", verification=verification, base=BASE)

    @app.post("/connect/verify")
    def verify_connect():
        require_csrf()
        verification_id = session.get("connect_id")
        with write_session(engine) as db:
            verification = db.get(ConnectVerification, verification_id) if verification_id else None
            if not verification or verification.expires_at <= time():
                flash("Your verification code is missing or expired. Start again for a new code.")
                return redirect(url_for("connect"), code=303)
            if verification.attempts >= CONNECT_ATTEMPTS:
                flash("Too many verification attempts. Start again for a new code.")
                return redirect(url_for("connect"), code=303)
            verification.attempts += 1
            last_attempt = verification.attempts == CONNECT_ATTEMPTS
            profile_id, code = verification.profile_id, verification.code
        try:
            nick, bio, avatar_url = fetch_profile(profile_id)
        except RankingsError as error:
            flash(str(error))
            return redirect(url_for("connect"), code=303)
        if not re.search(r"(?<![\w-])" + re.escape(code) + r"(?![\w-])", bio):
            flash(
                "The exact code was not found in your GeoGuessr bio. Start again for a new code."
                if last_attempt else
                "The exact code was not found in your GeoGuessr bio. Save it there and try again."
            )
            return redirect(url_for("connect"), code=303)

        with write_session(engine) as db:
            verification = db.get(ConnectVerification, verification_id)
            if not verification or verification.expires_at <= time():
                flash("Your verification code is missing or expired. Start again for a new code.")
                return redirect(url_for("connect"), code=303)
            db.delete(verification)
            player = db.get(Player, profile_id)
            if player is None:
                player = Player(user_id=profile_id)
                db.add(player)
            update_linked_identity(player, nick, avatar_url)
            db.flush()
            user = db.scalar(select(User).where(User.geoguessr_user_id == profile_id))
            if user is None:
                user = User(geoguessr_user_id=profile_id, status="pending")
                db.add(user)
            organizer = profile_id == organizer_id or user.is_admin
            if organizer:
                user.status = "approved"
            if profile_id == organizer_id:
                user.is_admin = True
            db.flush()
            user_id, approved = user.id, user.status == "approved"
            admin_account = user.is_admin
        session.clear()
        session.permanent = True
        session["user_id"] = user_id
        session["geoguessr_verified"] = True
        if admin_account:
            session["admin"] = True
        flash("GeoGuessr connected. You can remove the code from your bio.")
        return redirect(url_for("public" if approved else "request_access"), code=303)

    @app.get("/request-access")
    def request_access():
        with Session(engine) as db:
            viewer = connected_user(db)
            if viewer is None:
                return redirect(url_for("connect"))
            return render_template("access.html", viewer=viewer)

    @app.post("/logout")
    def logout():
        require_csrf()
        session.clear()
        return redirect(url_for("public"), code=303)

    @app.get("/admin")
    def admin():
        configured = bool(admin_key)
        with Session(engine) as db:
            session_admin = session_is_admin(db)
            logged_in = session_admin or header_auth()
            context = {
                "configured": configured,
                "logged_in": logged_in,
                "organizer": session_admin,
                "organizer_id": organizer_id,
                "csrf": csrf_token() if configured or logged_in else "",
            }
            if logged_in:
                day = today()
                tomorrow = day + timedelta(days=1)
                try:
                    seed_day = max(day, iso_day(request.args.get("seed_day", "")))
                except ValueError:
                    seed_day = tomorrow
                reset_date = request.args.get("reset_day")
                try:
                    reset_target = iso_day(reset_date) if reset_date else None
                except ValueError:
                    reset_target = None
                context.update(
                    day=day,
                    tomorrow=tomorrow, seed_day=seed_day,
                    minecraft=db.get(MinecraftChallenge, seed_day),
                    auto_seed=auto_seed,
                    reset_target=reset_target,
                    entry=db.get(Day, day),
                    daily_error=daily_error.get(day),
                    teams=db.scalars(select(Team).order_by(Team.name_key)).all(),
                    users=db.execute(
                        select(User, Player.display_name, Team.name)
                        .join(Player, Player.user_id == User.geoguessr_user_id)
                        .outerjoin(Membership, Membership.player_id == User.geoguessr_user_id)
                        .outerjoin(Team, Team.id == Membership.team_id)
                        .order_by(Player.display_name, User.geoguessr_user_id)
                    ).all(),
                    cookie_configured=bool(cookie),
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
            abort(403, "Emergency organizer login is unavailable.")
        require_csrf()
        if not matches(request.form.get("key"), admin_key):
            flash("Incorrect admin key.")
        else:
            session.clear()
            session.permanent = True
            session["admin"] = True
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/daily/<action>")
    def manage_daily(action):
        require_admin()
        if action not in {"create", "refresh"}:
            abort(404)
        try:
            flash(daily(create=action == "create"))
        except (ValueError, RankingsError) as error:
            flash(str(error))
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/daily/reset")
    def reset_day():
        require_admin()
        require_csrf()
        try:
            day = iso_day(request.form.get("day", ""))
        except ValueError:
            flash("Enter a date in YYYY-MM-DD format.")
            return redirect(url_for("admin"), code=303)
        if request.form.get("confirm") != "yes":
            flash("Confirm that you want to delete the saved challenge link and rankings.")
            return redirect(url_for("admin"), code=303)

        with rankings_lock:
            with write_session(engine) as db:
                reset = reset_challenge(db, day)
            refreshed.pop(day, None)
            daily_error.pop(day, None)

        if reset:
            flash(f"Reset {day.isoformat()}. The saved challenge link, rankings, and Minecraft seed have been cleared.")
        else:
            flash(f"There was nothing to reset for {day.isoformat()}.")
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/daily/wipe")
    def wipe_daily_progress():
        require_admin()
        require_csrf()
        if request.form.get("confirmation") != "WIPE PROGRESS":
            flash("Type WIPE PROGRESS to confirm clearing every saved challenge and result.")
            return redirect(url_for("admin"), code=303)

        with rankings_lock:
            with write_session(engine) as db:
                wiped = wipe_progress(db)
            refreshed.clear()
            daily_error.clear()

        if wiped:
            flash("All saved challenge links, rankings, round data, and Minecraft seeds were cleared.")
        else:
            flash("There was no challenge progress to wipe.")
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/users/<int:user_id>/<action>")
    def review_access(user_id, action):
        require_admin()
        if action not in {"grant", "deny"} or not 0 < user_id < 2**31:
            abort(404)
        with write_session(engine) as db:
            user = db.get(User, user_id)
            if user is None:
                abort(404)
            if action == "deny":
                user.status = "denied"
                if user.geoguessr_user_id != organizer_id:
                    user.is_admin = False
                flash("Access denied.")
            else:
                user.status = "approved"
                if db.get(Membership, user.geoguessr_user_id) is None:
                    teams = db.scalars(select(Team)).all()
                    if teams:
                        team = random.choice(teams)
                        assign_team(db, user.geoguessr_user_id, team.id, today())
                    else:
                        flash("Access granted. Create a team first to assign this user.")
                        return redirect(url_for("admin"), code=303)
                flash("Access granted.")
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/admins")
    def set_admin_access():
        require_admin()
        action = request.form.get("action")
        if action not in {"grant", "remove"}:
            abort(400, "Choose whether to grant or remove admin access.")
        try:
            user_id = int(request.form.get("user_id", ""))
            if not 0 < user_id < 2**31:
                raise ValueError
        except (TypeError, ValueError):
            abort(400, "Select a connected account.")
        with write_session(engine) as db:
            user = db.get(User, user_id)
            if user is None:
                abort(404, "Account not found.")
            if action == "remove" and user.geoguessr_user_id == organizer_id:
                flash("The configured organizer keeps admin access.")
                return redirect(url_for("admin"), code=303)
            user.is_admin = action == "grant"
            if user.is_admin:
                user.status = "approved"
            flash("Admin access granted." if user.is_admin else "Admin access removed.")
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
            with rankings_lock:
                rankings = fetch_rankings(challenge)
                with write_session(engine) as db:
                    import_day(db, day, challenge, rankings)
                if day == today():
                    daily_error.pop(day, None)
                    mark_refreshed(day, challenge.token)
            flash(f"Rankings refreshed for {day.isoformat()}." if rankings else
                  f"Challenge saved for {day.isoformat()}. GeoGuessr returned no rankings.")
        except (ValueError, RankingsError) as error:
            flash(str(error))
        return redirect(url_for("admin"), code=303)

    @app.post("/admin/minecraft")
    def manage_minecraft_seed():
        require_admin()
        day = None
        try:
            day = iso_day(request.form.get("day", ""))
        except ValueError:
            flash("Enter a date in YYYY-MM-DD format.")
        if day is not None:
            try:
                seeds = parse_seeds(request.form)
                with write_session(engine) as db:
                    if day < today():
                        raise ValueError("Choose today or a future date for the Minecraft seed.")
                    save_minecraft_seed(db, day, seeds)
                flash(f"Minecraft seed saved for {day.isoformat()}.")
            except ValueError as error:
                flash(str(error))
        return redirect(url_for("admin", seed_day=day, _anchor="minecraft-seed"), code=303)

    @app.post("/admin/minecraft/match")
    def review_ranked_match():
        require_admin()
        try:
            try:
                day = iso_day(request.form.get("day", ""))
            except ValueError:
                raise ValueError("Enter a challenge date in YYYY-MM-DD format.") from None
            match = request.form.get("match_id", "").strip()
            decision = request.form.get("decision")
            if not re.fullmatch(r"[0-9]{1,19}", match) or not 0 < int(match) < 2**63:
                raise ValueError("Enter a valid Ranked match ID.")
            if decision not in {"daily", "different"}:
                raise ValueError("Choose whether the game used the daily seed.")
            with Session(engine) as db:
                challenge = db.get(MinecraftChallenge, day)
                if day > today() or challenge is None:
                    raise ValueError("Choose a published Minecraft challenge date.")
                revision = challenge.revision
            match_id = int(match)
            validate_review_match(match_id, *day_bounds(day))
            with write_session(engine) as db:
                challenge = db.get(MinecraftChallenge, day)
                if challenge is None or challenge.revision != revision:
                    raise ValueError("The Minecraft seed changed during review. Check the match again.")
                review_minecraft_match(db, day, match_id, decision == "daily")
            flash(f"Seed review saved for Ranked match #{match_id}.")
        except ValueError as error:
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
            assign_team(db, player_id, team_id, today())
        flash("Team assignment saved.")
        return redirect(url_for("admin"), code=303)

    if schedule_dailies and (auto_seed or cookie):
        Thread(target=publish_daily_challenges, name="daily-challenges", daemon=True).start()
    return app
