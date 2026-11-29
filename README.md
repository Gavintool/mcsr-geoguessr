# MCSR × GeoGuessr

A daily team scoreboard for the Minecraft speedrunning community. The public sheet shows the day's GeoGuessr challenge, team totals, and individual rankings. The MCSR seed slot displays an em dash.

## Local setup

Use Python 3.12 or newer. The Render runtime is pinned to 3.12.10.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
flask --app mcsr_geoguessr.app run
```

Open [Today](http://127.0.0.1:5000/) or use `/days/YYYY-MM-DD` for a particular date. An empty SQLite database gets a demo day with example teams and scores. The demo challenge URL is illustrative. The demo day stays on the date the database was seeded.

Set `ADMIN_KEY` in `.env` and use it at [Organizer](http://127.0.0.1:5000/admin). Create teams, save a challenge for a date, then assign imported players using the team selector and **Save**. Choose the em dash and save to unassign a player. Membership edits apply across dates because the board uses current membership. HTTP clients can authenticate using `X-Admin-Key` or `Authorization: Bearer …`.

## Environment

| Variable | Behavior |
| --- | --- |
| `ADMIN_KEY` | Shared organizer key. Use a long random value in production. Session signing is derived from it, so rotation invalidates existing sessions. An unset value disables admin writes. |
| `GEOGUESSR_NCFA` | Value of the GeoGuessr `_ncfa` cookie. Keep it server-side. A missing value disables live refresh. |
| `DATABASE_URL` | Defaults to `sqlite:///./data/app.db`. Render supplies its Postgres connection string. |
| `DAY_TIMEZONE` | IANA timezone used to determine today's date. Defaults to `America/New_York`. |
| `GEOGUESSR_TIMEOUT_PLAY` | Defaults to false. Enables the timeout-play fallback. |
| `SEED_DEMO` | Defaults to true for SQLite and false for Postgres. Set to `1` to seed an empty database or `false` to disable seeding. |

## Import and scoring

Organizer accepts HTTPS GeoGuessr challenge and results URLs. Refresh uses the unofficial `/api/v3/results/highscores/{token}` endpoint. It follows pagination tokens or continues through the offset endpoint in batches of 26 when a full highscores page has no cursor. The importer accepts integer and object-wrapped scores, including scores nested under the game or player.

A successful refresh upserts scores and placements by day and player. Replacing the challenge token removes the previous challenge's scores for that date. A failed import leaves the saved challenge and rankings intact. Individual placement uses explicit API placements or the order of the API's highscores list. Unordered fixtures sort by descending score, then by case-folded display name and user ID.

`team_day_score` in `mcsr_geoguessr/scoring.py` sums each team's member scores for the day. Unassigned players still appear in individual rankings. Teams with equal totals are listed alphabetically.

When `GEOGUESSR_TIMEOUT_PLAY=true` and the first rankings fetch is empty, the server can start the challenge using the configured GeoGuessr account, submit timeout guesses, and fetch rankings again. This records a run on the cookie account. The loop has a ten-round cap and shares the import's request time budget. Entries whose guess data shows a timeout in every round are filtered out. [Reference bot implementation](https://github.com/ldcWV/daily-geoguessr-bot/blob/main/browser_side.py)

The demo seeder passes its bundled fixture through the ranking parser and import store without calling GeoGuessr. Tests can inject an HTTP client or a ranking fetcher.

## Tests and deployment

```sh
.venv/bin/python -m pytest -q
```

The tests use temporary SQLite databases, synthetic credentials, and mocked GeoGuessr responses. They cover URL validation, pagination, timeout play, session and header auth, refresh, assignments and scoring, and the rendered public sheet.

Tables are created idempotently on startup. Future schema changes require migrations for existing databases. [render.yaml](render.yaml) defines a paid Virginia web service and a persistent Postgres database. Public pages boot without secrets. After deploy, set `ADMIN_KEY` and `GEOGUESSR_NCFA` in the Render dashboard before importing live rankings.
