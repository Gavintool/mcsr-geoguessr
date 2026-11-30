from dataclasses import dataclass, field

from sqlalchemy import delete, func, select, update

from .models import Day, DayLocation, Membership, Player, PlayerFlag, Result, ResultRound, Team
from .scoring import dilute, team_day_score


def clear_results(db, day=None):
    cleared = 0
    for model in (ResultRound, DayLocation, Result):
        statement = delete(model)
        if day is not None:
            statement = statement.where(model.day == day)
        cleared += db.execute(statement).rowcount
    return cleared


def reset_challenge(db, day):
    entry = db.get(Day, day)
    had_challenge = entry is not None and bool(entry.challenge_url or entry.challenge_token)
    deleted = clear_results(db, day)
    if entry is not None:
        entry.challenge_url = None
        entry.challenge_token = None
    return had_challenge or deleted


def wipe_progress(db):
    cleared = clear_results(db)
    days = db.execute(
        update(Day)
        .where(Day.challenge_url.is_not(None) | Day.challenge_token.is_not(None))
        .values(challenge_url=None, challenge_token=None)
    ).rowcount
    return bool(cleared or days)


def past_challenges(db, today):
    result_count = func.count(Result.player_id)
    return db.execute(
        select(Day.date, Day.title, Day.number, result_count.label("result_count"))
        .outerjoin(Result, Result.day == Day.date)
        .where(Day.date < today)
        .group_by(Day.date, Day.title, Day.number, Day.challenge_url, Day.challenge_token)
        .having(Day.challenge_url.is_not(None) | Day.challenge_token.is_not(None) | (result_count > 0))
        .order_by(Day.date.desc())
    ).all()


def update_linked_identity(player, name, avatar_url):
    player.geoguessr_name = name
    if not player.custom_display_name:
        player.display_name = name
    if avatar_url:
        player.avatar_url = avatar_url


def import_day(db, day, challenge, rankings):
    entry = db.get(Day, day)
    if entry is None:
        entry = Day(date=day)
        db.add(entry)
    elif entry.challenge_token != challenge.token:
        clear_results(db, day)
    entry.challenge_url = challenge.url
    entry.challenge_token = challenge.token
    db.flush()

    known = set(db.scalars(select(DayLocation.round_index).where(DayLocation.day == day)))
    for point in getattr(rankings, "locations", ()):
        if point.round_index not in known:
            db.add(DayLocation(day=day, round_index=point.round_index, lat=point.lat, lng=point.lng))

    # Prefer the first occurrence when upstream pages overlap.
    unique = {}
    for row in rankings:
        unique.setdefault(row.user_id, row)
    players = {player.user_id: player for player in db.scalars(
        select(Player).where(Player.user_id.in_(unique))
    )}
    results = {result.player_id: result for result in db.scalars(
        select(Result).where(Result.day == day)
    )}
    round_updates = []
    for row in unique.values():
        player = players.get(row.user_id)
        if player is None:
            player = Player(user_id=row.user_id)
            db.add(player)
        update_linked_identity(player, row.name, row.avatar_url)
        result = results.get(row.user_id)
        if result is None:
            result = Result(day=day, player_id=row.user_id)
            db.add(result)
        result.total_score = row.score
        result.placement = row.placement
        round_updates.extend((row.user_id, detail) for detail in row.rounds)

    db.flush()
    existing = {(item.player_id, item.round_index): item for item in db.scalars(
        select(ResultRound).where(ResultRound.day == day)
    )} if round_updates else {}
    for player_id, detail in round_updates:
        item = existing.get((player_id, detail.round_index))
        if item is None:
            item = ResultRound(day=day, player_id=player_id, round_index=detail.round_index)
            db.add(item)
        if detail.score is not None:
            item.score = detail.score
        if detail.guess is not None:
            item.guess_lat, item.guess_lng = detail.guess.lat, detail.guess.lng


@dataclass
class Standing:
    player: Player
    points: int = 0
    days: list = field(default_factory=list)


def player_flags(db):
    selected = {}
    for row in db.scalars(select(PlayerFlag).order_by(PlayerFlag.flag_id)):
        selected.setdefault(row.player_id, []).append(row.flag_id)
    return selected


def board(db, day):
    members = db.execute(
        select(Player, Team, Result)
        .outerjoin(Membership, Membership.player_id == Player.user_id)
        .outerjoin(Team, Team.id == Membership.team_id)
        .outerjoin(Result, (Result.player_id == Player.user_id) & (Result.day == day))
        .order_by(Player.display_name, Player.user_id)
    ).all()
    rankings = sorted(
        (row for row in members if row.Result),
        key=lambda row: (row.Result.placement, row.Player.user_id),
    )
    contributions = {}
    for player, team, result in members:
        if team is not None:
            contributions.setdefault(team.id, []).append((player, result))
    teams = []
    for team in db.scalars(select(Team)):
        rows = contributions.get(team.id, ())
        points = team_day_score(result.total_score for _, result in rows if result is not None)
        teams.append((team.name, points, rows))
    teams.sort(key=lambda team: (
        -team[1], not any(result is not None for _, result in team[2]), team[0].casefold(),
    ))
    return teams, rankings


def total_standings(db):
    standings = {}
    for player, day, raw in db.execute(
        select(Player, Result.day, Result.total_score)
        .join(Result, Result.player_id == Player.user_id)
        .order_by(Result.day.desc())
    ):
        standing = standings.setdefault(player.user_id, Standing(player))
        points = dilute(raw)
        standing.points += points
        standing.days.append((day, points))
    return sorted(standings.values(), key=lambda row: (
        -row.points, row.player.display_name.casefold(), row.player.user_id,
    ))


def reveal_board(db, day, viewer, organizer):
    can_reveal = True
    if not organizer:
        if viewer is None:
            return None, []
        can_reveal = select(Result).where(
            Result.day == day, Result.player_id == viewer.geoguessr_user_id,
        ).exists()
        if not db.scalar(select(can_reveal)):
            return None, []
    locations = db.scalars(select(DayLocation).where(
        DayLocation.day == day, can_reveal,
    ).order_by(DayLocation.round_index)).all()
    rounds = db.execute(
        select(ResultRound, Player).join(Player, Player.user_id == ResultRound.player_id)
        .where(ResultRound.day == day, can_reveal)
        .order_by(ResultRound.round_index, Player.display_name, Player.user_id)
    ).all()
    return locations, rounds
