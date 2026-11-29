from .geoguessr import BASE, Challenge, ImportError as RankingsError
from .models import Day, write_session
from .store import import_day


def update_daily(engine, day, create_challenge, fetch_rankings, *, create=True, on_refreshed=None):
    with write_session(engine) as db:
        entry = db.get(Day, day)
        if entry and entry.challenge_token:
            challenge = Challenge(
                entry.challenge_url or f"{BASE}/challenge/{entry.challenge_token}",
                entry.challenge_token,
            )
        elif create:
            challenge = create_challenge()
            import_day(db, day, challenge, [])
        else:
            raise RankingsError("Today’s challenge has not been created yet.")

    # Commit the token before refreshing so a rankings error cannot cause a second creation.
    rankings = fetch_rankings(challenge)
    with write_session(engine) as db:
        entry = db.get(Day, day)
        if entry is None or entry.challenge_token != challenge.token:
            raise RankingsError("The challenge changed during refresh. Refresh rankings again.")
        import_day(db, day, challenge, rankings)
    if on_refreshed:
        on_refreshed(challenge.token)
    if rankings:
        return f"Rankings refreshed for {day.isoformat()}."
    return f"Challenge saved for {day.isoformat()}. GeoGuessr returned no rankings."
