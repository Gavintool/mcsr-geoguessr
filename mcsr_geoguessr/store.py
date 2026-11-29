from sqlalchemy import delete, select

from .models import Day, Membership, Player, Result, Team
from .scoring import team_day_score


def import_day(db, day, challenge, rankings):
    entry = db.get(Day, day)
    if entry is None:
        entry = Day(date=day)
        db.add(entry)
    elif entry.challenge_token != challenge.token:
        db.execute(delete(Result).where(Result.day == day))
    entry.challenge_url = challenge.url
    entry.challenge_token = challenge.token

    # Keep the first occurrence if an upstream page overlaps another page.
    unique = {}
    for row in rankings:
        unique.setdefault(row.user_id, row)
    ids = tuple(unique)
    players = {player.user_id: player for player in db.scalars(
        select(Player).where(Player.user_id.in_(ids))
    )}
    results = {result.player_id: result for result in db.scalars(
        select(Result).where(Result.day == day, Result.player_id.in_(ids))
    )}
    for row in unique.values():
        player = players.get(row.user_id)
        if player is None:
            player = Player(user_id=row.user_id)
            db.add(player)
        player.display_name = row.name

        result = results.get(row.user_id)
        if result is None:
            result = Result(day=day, player_id=row.user_id)
            db.add(result)
        result.total_score = row.score
        result.placement = row.placement


def board(db, day):
    rankings = db.execute(
        select(Result.placement, Player.display_name, Team.name.label("team_name"),
               Result.total_score, Team.id.label("team_id"))
        .join(Player, Player.user_id == Result.player_id)
        .outerjoin(Membership, Membership.player_id == Player.user_id)
        .outerjoin(Team, Team.id == Membership.team_id)
        .where(Result.day == day)
        .order_by(Result.placement, Result.player_id)
    ).all()
    scores = {}
    for row in rankings:
        if row.team_id is not None:
            scores.setdefault(row.team_id, []).append(row.total_score)
    teams = [(team.name, team_day_score(scores.get(team.id, ()))) for team in db.scalars(select(Team))]
    teams.sort(key=lambda team: (-team[1], team[0].casefold()))
    return teams, rankings
