from contextlib import contextmanager
from datetime import date

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, ForeignKey, ForeignKeyConstraint, LargeBinary, String, Text,
    false, inspect, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class Base(DeclarativeBase):
    pass


class Day(Base):
    __tablename__ = "days"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    title: Mapped[str | None] = mapped_column(String(255))
    number: Mapped[int | None]
    challenge_url: Mapped[str | None] = mapped_column(Text)
    challenge_token: Mapped[str | None] = mapped_column(String(128))
    mcsr_seed: Mapped[str | None] = mapped_column(Text)


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    name_key: Mapped[str] = mapped_column(String(300), unique=True)


class Player(Base):
    __tablename__ = "players"

    user_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(255))
    geoguessr_name: Mapped[str | None] = mapped_column(String(255))
    custom_display_name: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    pronouns: Mapped[str | None] = mapped_column(String(32))
    avatar_url: Mapped[str | None] = mapped_column(Text)
    custom_avatar_url: Mapped[str | None] = mapped_column(Text)


class PlayerAvatar(Base):
    __tablename__ = "player_avatars"

    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    mime_type: Mapped[str] = mapped_column(String(32))
    image_data: Mapped[bytes] = mapped_column(LargeBinary)
    content_hash: Mapped[str] = mapped_column(String(64))


class PlayerFlag(Base):
    __tablename__ = "player_flags"

    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    flag_id: Mapped[str] = mapped_column(String(40), primary_key=True)


def migrate_players(connection):
    columns = {column["name"] for column in inspect(connection).get_columns("players")}
    if "pronouns" not in columns:
        connection.exec_driver_sql("ALTER TABLE players ADD COLUMN pronouns VARCHAR(32)")
    if "avatar_url" not in columns:
        connection.exec_driver_sql("ALTER TABLE players ADD COLUMN avatar_url TEXT")
    if "geoguessr_name" not in columns:
        connection.exec_driver_sql("ALTER TABLE players ADD COLUMN geoguessr_name VARCHAR(255)")
        connection.exec_driver_sql("UPDATE players SET geoguessr_name = display_name")
    if "custom_display_name" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE players ADD COLUMN custom_display_name BOOLEAN NOT NULL DEFAULT FALSE"
        )
    if "custom_avatar_url" not in columns:
        connection.exec_driver_sql("ALTER TABLE players ADD COLUMN custom_avatar_url TEXT")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'denied')", name="user_access_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    geoguessr_user_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), unique=True)
    status: Mapped[str] = mapped_column(String(8), default="pending")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class ConnectVerification(Base):
    __tablename__ = "connect_verifications"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(255))
    code: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[int] = mapped_column(index=True)
    attempts: Mapped[int]


def migrate_users(connection):
    columns = {column["name"] for column in inspect(connection).get_columns("users")}
    legacy = columns & {"email", "password_hash"}
    if legacy and connection.dialect.name == "sqlite":
        # SQLite cannot directly drop a column covered by a UNIQUE constraint.
        # No tables reference users, so rebuild it inside the startup transaction.
        connection.exec_driver_sql("ALTER TABLE users RENAME TO users_legacy")
        User.__table__.create(connection)
        connection.exec_driver_sql(
            "INSERT INTO users (id, geoguessr_user_id, status) "
            "SELECT id, geoguessr_user_id, status FROM users_legacy"
        )
        connection.exec_driver_sql("DROP TABLE users_legacy")
        return
    if legacy:
        # PostgreSQL drops constraints on the removed columns automatically.
        for column in sorted(legacy):
            connection.exec_driver_sql(f"ALTER TABLE users DROP COLUMN {column}")
    if "is_admin" not in columns:
        connection.exec_driver_sql(
            "ALTER TABLE users ADD COLUMN is_admin BOOLEAN NOT NULL DEFAULT FALSE"
        )


class Membership(Base):
    __tablename__ = "memberships"

    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)


class TeamAssignment(Base):
    __tablename__ = "team_assignments"

    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    effective_day: Mapped[date] = mapped_column(Date, primary_key=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))


class Result(Base):
    __tablename__ = "results"

    day: Mapped[date] = mapped_column(ForeignKey("days.date"), primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    total_score: Mapped[int]
    placement: Mapped[int]


class MinecraftChallenge(Base):
    __tablename__ = "minecraft_challenges"

    day: Mapped[date] = mapped_column(ForeignKey("days.date"), primary_key=True)
    overworld: Mapped[int] = mapped_column(BigInteger)
    nether: Mapped[int | None] = mapped_column(BigInteger)
    end: Mapped[int | None] = mapped_column(BigInteger)
    rng: Mapped[int | None] = mapped_column(BigInteger)
    match_id: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[str] = mapped_column(String(32))


class MinecraftResult(Base):
    __tablename__ = "minecraft_results"
    __table_args__ = (CheckConstraint("time_ms > 0", name="minecraft_time_positive"),)

    day: Mapped[date] = mapped_column(ForeignKey("minecraft_challenges.day"), primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    time_ms: Mapped[int]


class MinecraftAccount(Base):
    __tablename__ = "minecraft_accounts"

    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    uuid: Mapped[str] = mapped_column(String(32), unique=True)
    username: Mapped[str] = mapped_column(String(16))


class MinecraftMatchReview(Base):
    __tablename__ = "minecraft_match_reviews"

    day: Mapped[date] = mapped_column(ForeignKey("minecraft_challenges.day"), primary_key=True)
    match_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    matches_seed: Mapped[bool]


class MinecraftAttempt(Base):
    __tablename__ = "minecraft_attempts"
    __table_args__ = (CheckConstraint("time_ms > 0", name="minecraft_attempt_time_positive"),)

    day: Mapped[date] = mapped_column(ForeignKey("minecraft_challenges.day"), primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("minecraft_accounts.player_id"), primary_key=True)
    match_id: Mapped[int] = mapped_column(BigInteger)
    time_ms: Mapped[int | None]


class DayLocation(Base):
    __tablename__ = "day_locations"

    day: Mapped[date] = mapped_column(ForeignKey("days.date"), primary_key=True)
    round_index: Mapped[int] = mapped_column(primary_key=True)
    lat: Mapped[float]
    lng: Mapped[float]


class ResultRound(Base):
    __tablename__ = "result_rounds"
    __table_args__ = (ForeignKeyConstraint(("day", "player_id"), ("results.day", "results.player_id")),)

    day: Mapped[date] = mapped_column(primary_key=True)
    player_id: Mapped[str] = mapped_column(primary_key=True)
    round_index: Mapped[int] = mapped_column(primary_key=True)
    score: Mapped[int | None]
    guess_lat: Mapped[float | None]
    guess_lng: Mapped[float | None]


@contextmanager
def write_session(engine):
    with Session(engine) as db, db.begin():
        # Serialize small writes and schema startup across app workers.
        if engine.dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        else:
            db.execute(text("SELECT pg_advisory_xact_lock(2163074831)"))
        yield db
