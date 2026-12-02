# MCSR × GeoGuessr

A daily GeoGuessr scoreboard for the Minecraft speedrunning community. Follow team totals as they build across challenges, or open the archive to review a specific day.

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

## Read the results

- **Daily board** ranks teams by daily score and shows each team’s running total beside it. Expand a team in **Team rankings** to see each member’s contribution.
- **Best score** shows the highest raw individual GeoGuessr total. **Best guess** shows the closest recorded guess to an official location. **Hardest round** shows the round with the lowest average raw score and the number of scores included.
- **Archive** groups saved challenges by month and shows the top team and player count for each day. Select a month to narrow the list. Open a challenge for its saved board or choose **View** in the **Scores** column for its daily standings.
- **Leaderboards** shows daily team and individual scores, cumulative team standings, and all-time individual standings. Expand a team under **Total team** to see the daily points and running subtotal for each date. On dated boards, team totals run through the selected date. Open a player’s daily score for their round breakdown.

Best Guess, Hardest Round, and the round breakdowns become visible after you have a result for that date. Organizers can see them for any date. Map pins appear when GeoGuessr supplies coordinates.

## Accounts and organizer access

Open **Account** in the top navigation, choose **Connect GeoGuessr**, and enter your profile URL or user ID. Open your GeoGuessr profile, add the Personal Bio widget if needed, and save the code from the connect page in your bio. Return within 15 minutes and choose **Verify bio**. You can remove the code after verification.

After verification, you stay signed in on this browser as long as you keep visiting and the browser keeps the session cookie. Each visit renews the cookie for up to 400 days. Use **Log out** in the **Account** menu to end the session. If the browser loses the cookie, verify your bio with a fresh code. Your access status carries over.

New players enter the organizer’s review queue. The request-access page shows your status, and the board reveals the challenge link after approval.

The organizer connects with the configured GeoGuessr account. The default user ID is `64804d254d58427977b51bf1`. Once verified, open **Organizer** in the top navigation or visit `/admin`. In **Settings**, an admin can grant or remove admin access for other connected accounts. The configured organizer cannot be removed. Denying challenge access also removes admin access. If `ADMIN_KEY` is configured, expand **Emergency organizer login** on `/admin`. HTTP clients can also use `X-Admin-Key` or `Authorization: Bearer …` with that key. [Default organizer’s GeoGuessr profile](https://www.geoguessr.com/user/64804d254d58427977b51bf1)

Approved players and organizers can play the challenge in a new tab. Connected players can open their avatar menu or visit `/profile` to change their display name, photo, pronouns, and flags. Pronouns and flags appear alongside player names in standings and team contributions.

**Grant** assigns an unassigned player to a randomly selected existing team. If there are no teams, the player is approved and stays unassigned. After a team exists, grant again or assign the player manually. Repeated approval keeps existing assignments, and denial revokes challenge access while preserving membership. Team changes take effect today. Earlier scores stay with the team credited on their challenge date.

The site defaults to dark mode. Open **Account** or your avatar menu and choose **Light** or **Dark** to save your preference in that browser.

## Daily challenge

The default map is **A Rainbolt World** by **slashP**, ID `65c86935d327035509fd616f`. The default game has 10 rounds, 30 seconds per round, and no moving, panning, or zooming. [Official map](https://www.geoguessr.com/maps/65c86935d327035509fd616f)

Verification sources:

- The Liquipedia GeoGuessr wiki API wikitext for **A Rainbolt World** lists the official URL as `maplink`, credits slashP, and lists 110K+ locations. [Liquipedia wiki API](https://liquipedia.net/geoguessr/api.php?action=parse&page=A_Rainbolt_World&prop=wikitext&format=json)
- GeoGuessr’s public map endpoint returned the same ID, name, and creator nick, with `published: true` and `coordinateCount: "100K+"`. [GeoGuessr map API](https://www.geoguessr.com/api/maps/65c86935d327035509fd616f)

Opening today’s board at `/` or its dated URL creates a challenge if the day has no token and `GEOGUESSR_NCFA` is configured. It then imports rankings. With a saved token, the board refreshes rankings at most once per cache window per web process after a successful refresh. The window defaults to 90 seconds and is keyed by date and token. Historical boards display saved results. If a GeoGuessr request fails, the board keeps showing saved data and the organizer dashboard shows the error.

In **Organizer**, use **Create today’s challenge** if it’s missing or **Refresh rankings** once it exists. These actions bypass the cache. **Save a challenge by date** supports attaching an existing challenge or results URL to a date.

For an optional manual run, use `.venv/bin/python -m mcsr_geoguessr.daily`. It uses the same creation lock and refresh path. A saved token survives a failed rankings refresh, so a retry reuses it. Without a configured cookie the command prints a skip message and exits successfully. Other failures exit nonzero.

## Reset challenge progress during beta

Open **Organizer → Beta resets**.

- **Reset day** clears the saved challenge link, rankings, and round data for one date. Select the date and check the confirmation box. You can also use **Reset day** from an Archive row to fill in that date.
- **Wipe all challenge progress** clears saved challenge links, rankings, and round data for every date. This empties the archive and all-time standings. Type `WIPE PROGRESS` to confirm.

Both actions preserve connected accounts, profile settings, teams, and assignment history. Team and individual totals recalculate from the remaining results. GeoGuessr retains its original games. With daily creation configured, the next visit to today’s board can create a fresh challenge.

## Environment

| Variable | Behavior |
| --- | --- |
| `GEOGUESSR_ORGANIZER_ID` | Optional override for the organizer’s GeoGuessr user ID. Defaults to `64804d254d58427977b51bf1`. |
| `ADMIN_KEY` | Optional emergency organizer login and header-key authentication. |
| `SECRET_KEY` | Optional stable session signing key. If unset, the app derives the signing key from `ADMIN_KEY` when configured and otherwise generates a development key at startup. Set a stable signing key for sessions that must survive restarts or work across processes. |
| `GEOGUESSR_RANKINGS_CACHE_SECONDS` | Successful on-view rankings refresh cache in seconds. Defaults to `90`. Set to `0` to refresh on every eligible visit. |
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

A successful refresh stores scores, placements, and available round details. It fills missing official locations as they become available. Replacing or resetting a challenge clears its saved results, round details, and locations. A failed import leaves the saved challenge and rankings intact, including a token saved by daily creation before its first import. Individual placement uses explicit API placements or the order of the API's highscores list. Unordered fixtures sort by descending score, then by case-folded display name and user ID.

Each raw daily total is divided by ten and rounded down for the scoreboard. For example, 19,318 raw becomes 1,931 points. A team’s daily score adds the points of the players assigned to it on that challenge date. Its running total adds those daily scores. Total individual standings add each player’s daily points across stored dates. Unassigned players still appear in individual rankings. Among teams tied on daily points, teams with a result come first, then names sort alphabetically within each group.

For dates before assignment history was introduced, the app uses the existing roster as its starting point. The app creates the history table at startup in SQLite and PostgreSQL.

When `GEOGUESSR_TIMEOUT_PLAY=true` and the first rankings fetch is empty, the server can start the challenge using the configured GeoGuessr account, submit timeout guesses, and fetch rankings again. This records a run on the cookie account. The loop has a ten-round cap and shares the import's request time budget. Entries whose guess data shows a timeout in every round are filtered out. [Reference bot implementation](https://github.com/ldcWV/daily-geoguessr-bot/blob/main/browser_side.py)

The demo seeder passes its bundled fixture through the ranking parser and import store without calling GeoGuessr. It seeds an illustrative token for that day, which the daily update path treats as an existing challenge. Tests use a separate empty database to exercise creation.

## Tests and deployment

```sh
.venv/bin/python -m pytest -q tests
```

The tests use temporary SQLite databases, synthetic credentials, and mocked GeoGuessr responses. They cover daily refresh, access and spoiler visibility, team scoring, the archive, and reset permissions and rollback.

Startup creates tables and migrates existing SQLite and PostgreSQL databases, preserving account IDs, access status, and raw results. Players who previously signed in with email must verify their GeoGuessr profiles.

`render.yaml` defines the `mcsr-geoguessr` web service and `mcsr-geoguessr-db` PostgreSQL database. The Blueprint has no hourly cron. Configure `GEOGUESSR_NCFA` on the web service for live challenge creation and rankings. Public boards and profile verification work without it. [Render Blueprint](render.yaml)

Keep the session signing key stable across deploys. If you run the web service without `ADMIN_KEY`, set a stable `SECRET_KEY` before players connect.
