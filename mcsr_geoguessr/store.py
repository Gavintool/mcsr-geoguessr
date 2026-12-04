from dataclasses import dataclass, field
from datetime import date
from secrets import token_hex

from sqlalchemy import BigInteger, case, delete, func, literal, select, update
from sqlalchemy.orm import aliased

from .models import (
    Day, DayLocation, Membership, MinecraftAccount, MinecraftAttempt, MinecraftChallenge,
    MinecraftMatchReview, MinecraftResult, Player, PlayerFlag, Result, ResultRound, Team, TeamAssignment,
)
from .scoring import dilute, minecraft_points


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
    deleted = clear_results(db, day) + clear_minecraft(db, day)
    if entry is not None:
        entry.challenge_url = None
        entry.challenge_token = None
    return had_challenge or deleted


def wipe_progress(db):
    cleared = clear_results(db) + clear_minecraft(db)
    days = db.execute(
        update(Day)
        .where(Day.challenge_url.is_not(None) | Day.challenge_token.is_not(None))
        .values(challenge_url=None, challenge_token=None)
    ).rowcount
    return bool(cleared or days)


def clear_minecraft(db, day=None):
    cleared = 0
    for model in (MinecraftAttempt, MinecraftMatchReview, MinecraftResult, MinecraftChallenge):
        statement = delete(model)
        if day is not None:
            statement = statement.where(model.day == day)
        cleared += db.execute(statement).rowcount
    return cleared


def save_minecraft_seed(db, day, seeds, match_id=None):
    challenge = db.get(MinecraftChallenge, day)
    if challenge is None:
        if db.get(Day, day) is None:
            db.add(Day(date=day))
            db.flush()
        db.add(MinecraftChallenge(day=day, revision=token_hex(16), match_id=match_id, **seeds))
        return
    if all(getattr(challenge, name) == value for name, value in seeds.items()):
        return
    played = select(MinecraftResult).where(MinecraftResult.day == day).exists()
    attempted = select(MinecraftAttempt).where(MinecraftAttempt.day == day).exists()
    reviewed = select(MinecraftMatchReview).where(MinecraftMatchReview.day == day).exists()
    if db.scalar(select(played | attempted | reviewed)):
        raise ValueError("This seed is locked because a match review or result has been saved.")
    for name, value in seeds.items():
        setattr(challenge, name, value)
    challenge.revision = token_hex(16)
    challenge.match_id = match_id


def link_minecraft(db, player_id, uuid, username):
    account = db.get(MinecraftAccount, player_id)
    if account is not None:
        if account.uuid != uuid:
            raise ValueError("Your profile already has a different Minecraft account linked.")
        account.username = username
        return
    if db.scalar(select(MinecraftAccount.player_id).where(MinecraftAccount.uuid == uuid)) is not None:
        raise ValueError("This Minecraft account is already linked to another profile.")
    db.add(MinecraftAccount(player_id=player_id, uuid=uuid, username=username))


def minecraft_reviews(db, day):
    return dict(db.execute(select(MinecraftMatchReview.match_id, MinecraftMatchReview.matches_seed)
                           .where(MinecraftMatchReview.day == day)).all())


def review_minecraft_match(db, day, match_id, matches_seed):
    review = db.get(MinecraftMatchReview, (day, match_id))
    if review is None:
        db.add(MinecraftMatchReview(day=day, match_id=match_id, matches_seed=matches_seed))
    elif review.matches_seed != matches_seed:
        has_attempt = select(MinecraftAttempt).where(MinecraftAttempt.day == day).exists()
        if db.scalar(select(has_attempt)):
            raise ValueError("This seed review is locked because a Minecraft attempt has been saved.")
        review.matches_seed = matches_seed


@dataclass
class ArchivedChallenge:
    date: date
    title: str | None
    number: int | None
    result_count: int
    leader: tuple[str, int] | None


def past_challenges(db, today):
    players = scored_players()
    result_count = func.count(players.c.player_id)
    challenges = db.execute(
        select(Day.date, Day.title, Day.number, result_count.label("result_count"))
        .outerjoin(players, players.c.day == Day.date)
        .outerjoin(MinecraftChallenge, MinecraftChallenge.day == Day.date)
        .where(Day.date < today)
        .group_by(Day.date, Day.title, Day.number, Day.challenge_url, Day.challenge_token, MinecraftChallenge.day)
        .having(Day.challenge_url.is_not(None) | Day.challenge_token.is_not(None)
                | MinecraftChallenge.day.is_not(None) | (result_count > 0))
        .order_by(Day.date.desc())
    ).all()
    leaders = {}
    for (day, team_id, name), points in team_scores(db, before=today).items():
        candidate = (-points, name.casefold(), team_id)
        if day not in leaders or candidate < leaders[day][0]:
            leaders[day] = (candidate, (name, points))
    return [ArchivedChallenge(*row, leaders[row.date][1] if row.date in leaders else None)
            for row in challenges]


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


@dataclass(frozen=True)
class DailyScore:
    geo_raw: int | None
    minecraft_ms: int | None
    geo_placement: int | None
    minecraft_place: int | None
    minecraft_finishers: int | None
    minecraft_played: bool
    minecraft_match: int | None

    @property
    def played(self):
        return self.geo_raw is not None or self.minecraft_played

    @property
    def geo_points(self):
        return dilute(self.geo_raw) if self.geo_raw is not None else 0

    @property
    def minecraft_points(self):
        return minecraft_points(self.minecraft_place, self.minecraft_finishers) if self.minecraft_place is not None else 0

    @property
    def points(self):
        return self.geo_points + self.minecraft_points


@dataclass(frozen=True)
class DailyStanding:
    player: Player
    team: Team | None
    score: DailyScore


@dataclass
class Standing:
    player: Player
    points: int = 0
    days: list[tuple[date, DailyScore]] = field(default_factory=list)


@dataclass
class TeamStanding:
    name: str
    points: int = 0
    days: list[tuple[date, int, int]] = field(default_factory=list)


def player_flags(db):
    selected = {}
    for row in db.scalars(select(PlayerFlag).order_by(PlayerFlag.flag_id)):
        selected.setdefault(row.player_id, []).append(row.flag_id)
    return selected


def assign_team(db, player_id, team_id, effective_day):
    membership = db.get(Membership, player_id)
    previous_team = membership.team_id if membership else None
    if previous_team == team_id:
        return
    baseline = db.get(TeamAssignment, (player_id, date.min))
    if baseline is None:
        db.add(TeamAssignment(player_id=player_id, effective_day=date.min, team_id=previous_team))
    assignment = db.get(TeamAssignment, (player_id, effective_day))
    if assignment is None:
        db.add(TeamAssignment(player_id=player_id, effective_day=effective_day, team_id=team_id))
    else:
        assignment.team_id = team_id
    if team_id is None:
        db.delete(membership)
    elif membership is None:
        db.add(Membership(player_id=player_id, team_id=team_id))
    else:
        membership.team_id = team_id


def with_team_on(statement, player_id, day):
    history = aliased(TeamAssignment)
    effective_day = (
        select(func.max(history.effective_day))
        .where(history.player_id == player_id, history.effective_day <= day)
        .correlate_except(history)
        .scalar_subquery()
    )
    return (
        statement.outerjoin(Membership, Membership.player_id == player_id)
        .outerjoin(TeamAssignment, (TeamAssignment.player_id == player_id)
                   & (TeamAssignment.effective_day == effective_day))
        .outerjoin(Team, Team.id == case(
            (TeamAssignment.player_id.is_not(None), TeamAssignment.team_id), else_=Membership.team_id,
        ))
    )


def scored_players():
    return select(Result.day, Result.player_id).union(
        select(MinecraftResult.day, MinecraftResult.player_id), select(MinecraftAttempt.day, MinecraftAttempt.player_id),
    ).subquery()


def minecraft_rankings():
    has_attempt = select(MinecraftAttempt).where(
        MinecraftAttempt.day == MinecraftResult.day, MinecraftAttempt.player_id == MinecraftResult.player_id,
    ).exists()
    attempts = select(MinecraftAttempt.day, MinecraftAttempt.player_id, MinecraftAttempt.time_ms,
                      MinecraftAttempt.match_id).union_all(
        select(MinecraftResult.day, MinecraftResult.player_id, MinecraftResult.time_ms, literal(None, BigInteger()))
        .where(~has_attempt),
    ).subquery()
    place = func.rank().over(
        partition_by=attempts.c.day, order_by=(case((attempts.c.time_ms.is_(None), 1), else_=0), attempts.c.time_ms),
    )
    finishers = func.count(attempts.c.time_ms).over(partition_by=attempts.c.day)
    return select(attempts, case((attempts.c.time_ms.is_not(None), place)).label("place"),
                  finishers.label("finishers")).subquery()


def with_activity_scores(statement, player_id, day):
    minecraft = minecraft_rankings()
    return (
        statement.add_columns(Result.total_score, minecraft.c.time_ms, Result.placement,
                              minecraft.c.place, minecraft.c.finishers, minecraft.c.player_id.is_not(None),
                              minecraft.c.match_id)
        .outerjoin(Result, (Result.player_id == player_id) & (Result.day == day))
        .outerjoin(minecraft, (minecraft.c.player_id == player_id) & (minecraft.c.day == day))
    )


def board(db, day, *, archived):
    statement = with_activity_scores(select(Player, Team).select_from(Player), Player.user_id, day)
    members = db.execute(
        with_team_on(statement, Player.user_id, day)
        .order_by(Player.display_name, Player.user_id)
    ).all()
    contributions = {}
    rankings = []
    for player, team, *values in members:
        score = DailyScore(*values)
        if score.played:
            rankings.append(DailyStanding(player, team, score))
        if team is not None and (not archived or score.played):
            contributions.setdefault(team.id, []).append((player, score))
    if any(row.score.minecraft_played for row in rankings):
        rankings.sort(key=lambda row: (-row.score.points, row.player.display_name.casefold(), row.player.user_id))
    else:
        rankings.sort(key=lambda row: (row.score.geo_placement, row.player.user_id))
    teams = []
    for team in db.scalars(select(Team)):
        rows = contributions.get(team.id, ())
        if archived and not rows:
            continue
        points = sum(score.points for _, score in rows)
        teams.append((team.name, points, rows))
    teams.sort(key=lambda team: (
        -team[1], not any(score.played for _, score in team[2]), team[0].casefold(),
    ))
    return teams, rankings


def minecraft_team_times(teams):
    totals = []
    for name, _, members in teams:
        times = [score.minecraft_ms for _, score in members if score.minecraft_ms is not None]
        if times:
            totals.append((name, len(times), sum(times)))
    return sorted(totals, key=lambda row: (row[2], row[0].casefold()))


def team_scores(db, *, before=None, through=None):
    players = scored_players()
    statement = with_activity_scores(
        select(players.c.day, Team.id, Team.name).select_from(players), players.c.player_id, players.c.day,
    )
    statement = with_team_on(statement, players.c.player_id, players.c.day).where(Team.id.is_not(None))
    if before is not None:
        statement = statement.where(players.c.day < before)
    if through is not None:
        statement = statement.where(players.c.day <= through)
    scores = {}
    for day, team_id, name, *values in db.execute(statement.order_by(players.c.day)):
        key = (day, team_id, name)
        scores[key] = scores.get(key, 0) + DailyScore(*values).points
    return scores


def team_standings(db, through):
    standings = {}
    for (day, team_id, name), points in team_scores(db, through=through).items():
        standing = standings.setdefault(team_id, TeamStanding(name))
        standing.points += points
        standing.days.append((day, points, standing.points))
    return sorted(standings.values(), key=lambda row: (-row.points, row.name.casefold()))


def total_standings(db):
    standings = {}
    players = scored_players()
    statement = with_activity_scores(
        select(Player, players.c.day).select_from(players).join(Player, Player.user_id == players.c.player_id),
        players.c.player_id, players.c.day,
    )
    for player, day, *values in db.execute(statement.order_by(players.c.day.desc())):
        standing = standings.setdefault(player.user_id, Standing(player))
        score = DailyScore(*values)
        standing.points += score.points
        standing.days.append((day, score))
    return sorted(standings.values(), key=lambda row: (
        -row.points, row.player.display_name.casefold(), row.player.user_id,
    ))


def reveal_board(db, day, viewer):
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
