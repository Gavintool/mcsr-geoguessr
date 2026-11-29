from sqlalchemy import select

from .geoguessr import parse_challenge, parse_rankings
from .models import Day, Membership, Player, Team
from .store import import_day


def seed_demo(db, day):
    if any(db.scalar(select(column).limit(1)) is not None
           for column in (Day.date, Team.id, Player.user_id)):
        return
    teams = {name: Team(name=name, name_key=name.casefold()) for name in ("Red", "Blue", "Green")}
    db.add_all(teams.values())
    players = (
        ("alice", "Red", 12450), ("bruno", "Blue", 11980), ("chloe", "Red", 12360),
        ("devon", "Green", 10405), ("erin", "Blue", 9460), ("feng", None, 8120),
        ("gia", "Green", 8500),
    )
    rankings = parse_rankings([
        {"userId": f"demo-{name}", "playerName": name, "totalScore": {"amount": score}}
        for name, _, score in players
    ])
    import_day(db, day, parse_challenge("https://www.geoguessr.com/challenge/exampletoken"), rankings)
    db.flush()
    db.get(Day, day).title = "Daily challenge"
    for name, team, _ in players:
        if team:
            db.add(Membership(player_id=f"demo-{name}", team_id=teams[team].id))
