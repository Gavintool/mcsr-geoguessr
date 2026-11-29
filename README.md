# MCSR × GeoGuessr

A daily team scoreboard for the Minecraft speedrunning community. The public sheet shows the date, team totals, and individual rankings. Approved players and signed-in organizers can open the day's GeoGuessr challenge. The MCSR seed slot displays an em dash.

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

## Accounts and organizer access

Choose **Request access** to sign up with an email, password, and GeoGuessr profile URL or user ID. Signup puts the account in the organizer’s review queue. The board shows the challenge link after approval. The access page shows the current request status, and a denial revokes link access.

Gavin signs in at [Organizer](http://127.0.0.1:5000/admin) with the value of `ADMIN_KEY`. Create teams before reviewing requests if you want assignment to happen on approval. **Grant** assigns a player without a membership to a randomly selected existing team. When there are no teams, approval still grants challenge access and leaves the account unassigned. After a team exists, use **Grant** again or assign the player manually. Existing team assignments are kept on repeated approval. Denial changes challenge access and preserves the current membership. Team edits apply across dates because scoring uses current membership. HTTP clients can authenticate using `X-Admin-Key` or `Authorization: Bearer …`.

All pages start in light mode. Use **Light** or **Dark** in the footer to save a preference in that browser.

## Daily challenge

The default map is **A Rainbolt World** by **slashP**, ID `65c86935d327035509fd616f`. The default game has 10 rounds, 30 seconds per round, and no moving, panning, or zooming. [Official map](https://www.geoguessr.com/maps/65c86935d327035509fd616f)

Verification sources:

- The Liquipedia GeoGuessr wiki API wikitext for **A Rainbolt World** lists the official URL as `maplink`, credits slashP, and lists 110K+ locations. [Liquipedia wiki API](https://liquipedia.net/geoguessr/api.php?action=parse&page=A_Rainbolt_World&prop=wikitext&format=json)
- GeoGuessr’s public map endpoint returned the same ID, name, and creator nick, with `published: true` and `coordinateCount: "100K+"`. [GeoGuessr map API](https://www.geoguessr.com/api/maps/65c86935d327035509fd616f)

Run `python -m mcsr_geoguessr.daily` to create today’s challenge if the date has no token and then import highscores. Render runs this command hourly at minute 0 UTC. The app uses `DAY_TIMEZONE` for the calendar date, so the same schedule works across daylight saving changes. Cron and organizer actions share the same database lock. A saved token survives a failed rankings refresh; subsequent runs reuse it. A missing cookie prints a skip message and exits successfully. Other failures exit nonzero.

In **Organizer**, use **Create today’s challenge** if it’s missing or **Refresh rankings** once it exists. **Save a challenge by date** still supports manually attaching an existing challenge or results URL to a date.

## Environment

| Variable | Behavior |
| --- | --- |
| `ADMIN_KEY` | Shared organizer key. Use a long random value in production. Session signing is derived from it, so rotation invalidates existing sessions. An unset value disables admin writes. |
| `GEOGUESSR_NCFA` | Value of the GeoGuessr `_ncfa` cookie. Keep it server-side. A missing value disables live creation and refresh. |
| `DATABASE_URL` | Defaults to `sqlite:///./data/app.db`. Render supplies its Postgres connection string. |
| `DAY_TIMEZONE` | IANA timezone used to determine today's date. Defaults to `America/New_York`. |
| `GEOGUESSR_MAP_ID` | Defaults to `65c86935d327035509fd616f`. |
| `GEOGUESSR_ROUNDS` | Defaults to `10`. |
| `GEOGUESSR_TIME_LIMIT` | Seconds per round. Defaults to `30`. |
| `GEOGUESSR_FORBID_MOVING`, `GEOGUESSR_FORBID_ROTATING`, `GEOGUESSR_FORBID_ZOOMING` | Each defaults to `true`. |
| `GEOGUESSR_TIMEOUT_PLAY` | Defaults to false. Enables the timeout-play fallback. |
| `SEED_DEMO` | Defaults to true for SQLite and false for Postgres. Set to `1` to seed an empty database or `false` to disable seeding. |

## Import and scoring

Organizer accepts HTTPS GeoGuessr challenge and results URLs. Refresh uses the unofficial `/api/v3/results/highscores/{token}` endpoint. It follows pagination tokens or continues through the offset endpoint in batches of 26 when a full highscores page has no cursor. The importer accepts integer and object-wrapped scores, including scores nested under the game or player.

A successful refresh upserts scores and placements by day and player. Replacing the challenge token removes the previous challenge's scores for that date. A failed import leaves the saved challenge and rankings intact, including a token saved by daily creation before its first import. Individual placement uses explicit API placements or the order of the API's highscores list. Unordered fixtures sort by descending score, then by case-folded display name and user ID.

`team_day_score` in `mcsr_geoguessr/scoring.py` sums each team's member scores for the day. Unassigned players still appear in individual rankings. Teams with equal totals are listed alphabetically.

When `GEOGUESSR_TIMEOUT_PLAY=true` and the first rankings fetch is empty, the server can start the challenge using the configured GeoGuessr account, submit timeout guesses, and fetch rankings again. This records a run on the cookie account. The loop has a ten-round cap and shares the import's request time budget. Entries whose guess data shows a timeout in every round are filtered out. [Reference bot implementation](https://github.com/ldcWV/daily-geoguessr-bot/blob/main/browser_side.py)

The demo seeder passes its bundled fixture through the ranking parser and import store without calling GeoGuessr. It seeds an illustrative token for that day, which the daily job treats as an existing challenge. Tests use a separate empty database to exercise creation.

## Tests and deployment

```sh
.venv/bin/python -m pytest -q
```

The tests use temporary SQLite databases, synthetic credentials, and mocked GeoGuessr responses. They cover URL validation, daily retries, pagination, timeout play, access review and visibility, CSRF, team scoring, and the appearance control.

Tables are created idempotently on startup. Future schema changes require migrations for existing databases. `render.yaml` retains the existing `mcsr-geoguessr` web service and `mcsr-geoguessr-db` database, and adds the hourly `mcsr-geoguessr-daily` cron. Both services use the same Postgres database. Set `ADMIN_KEY` on the web service and `GEOGUESSR_NCFA` on both services in Render. The public board, signup, and pending pages work before either secret is set. [Render Blueprint](render.yaml)
