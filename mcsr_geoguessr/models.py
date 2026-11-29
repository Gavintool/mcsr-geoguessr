from contextlib import contextmanager
from datetime import date

from sqlalchemy import CheckConstraint, Date, ForeignKey, String, Text, text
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


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'denied')", name="user_access_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    geoguessr_user_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), unique=True)
    status: Mapped[str] = mapped_column(String(8), default="pending")


class Membership(Base):
    __tablename__ = "memberships"

    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)


class Result(Base):
    __tablename__ = "results"

    day: Mapped[date] = mapped_column(ForeignKey("days.date"), primary_key=True)
    player_id: Mapped[str] = mapped_column(ForeignKey("players.user_id"), primary_key=True)
    total_score: Mapped[int]
    placement: Mapped[int]


@contextmanager
def write_session(engine):
    with Session(engine) as db, db.begin():
        # Serialize small writes and schema startup across app workers.
        if engine.dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        else:
            db.execute(text("SELECT pg_advisory_xact_lock(2163074831)"))
        yield db
