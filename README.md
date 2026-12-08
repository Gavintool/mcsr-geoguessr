# MCSR × GeoGuessr

A daily GeoGuessr and Minecraft speedrunning scoreboard. Play the map and the Minecraft seed, follow individual and team totals, or open the archive to review a specific day.

## Local setup

Use Python 3.12 or newer. The Render runtime is pinned to 3.12.10.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
flask --app mcsr_geoguessr.app run
```

Open [Today](http://localhost:5000/) or use `/days/YYYY-MM-DD` for a particular date. An empty SQLite database gets a demo day with example teams and scores. The demo challenge URL is illustrative. The demo day stays on the date the database was seeded.

## Read the results

- **Daily board** ranks teams by combined daily score and shows each team’s running total beside it. Player portraits sit beneath the team names on the podium and in **Team rankings**. Expand a team to see each member’s contribution.
- **Best score** shows the highest raw individual GeoGuessr total. **Best guess** shows the closest recorded guess to an official location. **Hardest round** shows the round with the lowest average raw score and the number of scores included.
- **Archive** groups saved GeoGuessr challenges and Minecraft seeds by month and counts each player once per day. Select a month to narrow the list. Open a challenge for its saved board or choose **View** in the **Scores** column for its daily standings.
- **Minecraft times** appears below the seed on the daily board and on Leaderboards. It ranks each player's saved attempt by scored time. **Minecraft team times** shows the players whose times went into each team's total for the selected day, ordered by lowest total time. Both tables show Minecraft skin heads for linked accounts and profile portraits for other players.
- **Leaderboards** shows combined daily team and individual points, cumulative team standings, and all-time individual standings. **Total team** shows each player who contributed to the team through the selected date. Expand a team to see daily points and running subtotals. Open a GeoGuessr score for its round breakdown.

On narrow screens, daily individual and Minecraft time tables put the team name beneath the player’s name.

Complete the day's GeoGuessr challenge while using the GeoGuessr profile connected to this site. Once your result appears on the board, you can see Best Guess, Hardest Round, the round breakdowns, and any map pins GeoGuessr supplies. This also applies to organizers.

## Accounts and organizer access

Open **Account** in the top navigation, choose **Connect GeoGuessr**, and enter your profile URL or user ID. Open your GeoGuessr profile, add the Personal Bio widget if needed, and save the code from the connect page in your bio. Return within 15 minutes and choose **Verify bio**. You can remove the code after verification.

After verification, you stay signed in on this browser as long as you keep visiting and the browser keeps the session cookie. Each visit renews the cookie for up to 400 days. Use **Log out** in the **Account** menu to end the session. If the browser loses the cookie, verify your bio with a fresh code. Your access status carries over.

New players enter the organizer’s review queue. The request-access page shows your status, and the board reveals the challenge link after approval.

The organizer connects with the configured GeoGuessr account. The default user ID is `64804d254d58427977b51bf1`. Once verified, open **Organizer** in the top navigation or visit `/admin`. In **Settings**, an admin can grant or remove admin access for other connected accounts. The configured organizer cannot be removed. Denying challenge access also removes admin access. If `ADMIN_KEY` is configured, expand **Emergency organizer login** on `/admin`. HTTP clients can also use `X-Admin-Key` or `Authorization: Bearer …` with that key. [Default organizer’s GeoGuessr profile](https://www.geoguessr.com/user/64804d254d58427977b51bf1)

Approved players and organizers can choose **Play GeoGuessr** to open the challenge in a new tab. Connected players can open their avatar menu or visit `/profile` to change their display name, photo, pronouns, and flags. Uploaded photos, pronouns, and flags appear in public standings. Custom image links appear in your own account menu, not in public standings. Upload a photo to show it publicly; players with only a custom image link show initials instead. Missing or failed portraits also fall back to initials.

The connect, access status, profile, and organizer pages share the board's top navigation and account menu.

**Grant** assigns an unassigned player to a randomly selected existing team. If there are no teams, the player is approved and stays unassigned. After a team exists, grant again or assign the player manually. Repeated approval keeps existing assignments, and denial revokes challenge access while preserving membership. Team changes take effect today. Earlier scores stay with the team credited on their challenge date.

The site defaults to dark mode. Open **Account** or your avatar menu and choose **Light** or **Dark** to save your preference in that browser.

## Daily GeoGuessr challenge

The default map is **A Rainbolt World** by **slashP**, ID `65c86935d327035509fd616f`. The default game has 10 rounds, 30 seconds per round, and no moving, panning, or zooming. [Official map](https://www.geoguessr.com/maps/65c86935d327035509fd616f)

Verification sources:

- The Liquipedia GeoGuessr wiki API wikitext for **A Rainbolt World** lists the official URL as `maplink`, credits slashP, and lists 110K+ locations. [Liquipedia wiki API](https://liquipedia.net/geoguessr/api.php?action=parse&page=A_Rainbolt_World&prop=wikitext&format=json)
- GeoGuessr’s public map endpoint returned the same ID, name, and creator nick, with `published: true` and `coordinateCount: "100K+"`. [GeoGuessr map API](https://www.geoguessr.com/api/maps/65c86935d327035509fd616f)

The hosted app starts a new GeoGuessr challenge at midnight Eastern time when `GEOGUESSR_NCFA` is configured. Opening today’s board at `/` or its dated URL also creates the challenge if the day has no token. After creation, the app imports rankings. With a saved token, the board refreshes rankings at most once per cache window per web process after a successful refresh. The window defaults to 90 seconds and is keyed by date and token. Historical boards display saved results. If a GeoGuessr request fails, the board keeps showing saved data and the organizer dashboard shows the error.

In **Organizer**, use **Create today’s challenge** if it’s missing or **Refresh rankings** once it exists. These actions bypass the cache. **Save a challenge by date** supports attaching an existing challenge or results URL to a date.

For an optional manual run, use `.venv/bin/python -m mcsr_geoguessr.daily`. It uses the same creation lock and refresh path. A saved token survives a failed rankings refresh, so a retry reuses it. Without a configured cookie the command prints a skip message and exits successfully. Other failures exit nonzero.

## Daily Minecraft seed

The hosted app automatically picks one Minecraft seed per day at the same midnight Eastern rollover as GeoGuessr. The seed becomes available to approved players as soon as the app saves it, without organizer approval. The app looks for recent completed Ranked matches between players outside the top 100 and checks GapCheck for the playable seed values. If those matches lack playable values, it samples GapCheck's practice pool and favors matches with lower-ranked players. The selected match must be from the last 14 days. [GapCheck practice](https://gapcheck.gg/practice) · [MCSR Ranked API](https://docs.mcsrranked.com/)

In **Organizer → Minecraft seed**, tomorrow is selected by default. Enter the Overworld seed and any separate Nether, End, or RNG seeds, then choose **Save Minecraft seed**. Blank optional fields use the Overworld seed. You can load another date or fill in today's seed if the automatic pick failed. A scheduled seed takes precedence and becomes visible to approved players on its challenge date. A saved result locks the seed for that date.

1. Open your avatar menu and choose **Minecraft account**. In Minecraft Java Edition, join `auth.aristois.net` in Multiplayer. Enter the six-digit code shown when the server disconnects you, then select **Link Minecraft account** within five minutes. Local and hosted setups use the same flow with no Aristois credentials or callback configuration. [Aristois Minecraft verification](https://auth.aristois.net/)
2. On the daily board, open **Minecraft seed**. Play one Any% Glitchless game in an MCSR Ranked private room with those set seed values. Use the Overworld value for any dimension or RNG setting that has no separate value. [MCSR Ranked private rooms](https://wiki.mcsrranked.com/gameplay/private_rooms)
3. After the match ends, choose **Fetch game** on the board for the date you played. The site checks the match history for that date in `DAY_TIMEZONE` and saves the first eligible attempt automatically. Unfinished runs, including draws and forfeits without a personal completion, count as 15 minutes. Finishes over 15 minutes also count as 15 minutes. You can fetch from an archived board.

Play the daily seed for your first eligible Any% Glitchless set-seed private room of the day. The site skips a match when available seed values show it used a different seed. If the match has no usable seed data, the site relies on you to play the daily seed. [MCSR Ranked API](https://docs.mcsrranked.com/)

## Reset challenge progress during beta

Open **Organizer → Beta resets**.

- **Reset day** clears the saved GeoGuessr challenge, Minecraft seed, and results for one date. Select the date and check the confirmation box. You can also use **Reset day** from an Archive row to fill in that date.
- **Wipe all challenge progress** clears the challenges, seeds, and results for every date. This empties the archive and all-time standings. Type `WIPE PROGRESS` to confirm.

Both actions preserve connected accounts, profile settings, teams, and assignment history. Team and individual totals recalculate from the remaining results. GeoGuessr retains its original games. With automatic setup enabled, the next visit to today's board can create a fresh GeoGuessr challenge. The Minecraft seed returns on the next automatic check after a reset.

## Environment

| Variable | Behavior |
| --- | --- |
| `GEOGUESSR_ORGANIZER_ID` | Optional override for the organizer’s GeoGuessr user ID. Defaults to `64804d254d58427977b51bf1`. |
| `ADMIN_KEY` | Optional emergency organizer login and header-key authentication. |
| `SECRET_KEY` | Optional stable session signing key. If unset, the app derives the signing key from `ADMIN_KEY` when configured and otherwise generates a development key at startup. Set a stable signing key for sessions that must survive restarts or work across processes. |
| `GEOGUESSR_RANKINGS_CACHE_SECONDS` | Successful on-view rankings refresh cache in seconds. Defaults to `90`. Set to `0` to refresh on every eligible visit. |
| `GEOGUESSR_NCFA` | Value of the GeoGuessr `_ncfa` cookie. Keep it server-side. A missing value disables live creation and refresh. |
| `DATABASE_URL` | Defaults to `sqlite:///./data/app.db`. Render supplies its Postgres connection string. |
| `DAY_TIMEZONE` | IANA timezone used for daily rollover. Defaults to `America/New_York`, which follows Eastern standard and daylight saving time. |
| `MCSR_AUTO_SEED` | Enables automatic Minecraft seed selection. Defaults to true when demo seeding is off. Set to `false` for manual scheduling only. |
| `GEOGUESSR_MAP_ID` | Defaults to `65c86935d327035509fd616f`. |
| `GEOGUESSR_ROUNDS` | Defaults to `10`. |
| `GEOGUESSR_TIME_LIMIT` | Seconds per round. Defaults to `30`. |
| `GEOGUESSR_FORBID_MOVING`, `GEOGUESSR_FORBID_ROTATING`, `GEOGUESSR_FORBID_ZOOMING` | Each defaults to `true`. |
| `GEOGUESSR_TIMEOUT_PLAY` | Defaults to false. Enables the timeout-play fallback. |
| `SEED_DEMO` | Defaults to true for SQLite and false for Postgres. Set to `1` to seed an empty database or `false` to disable seeding. |

## Import and scoring

Organizer accepts HTTPS GeoGuessr challenge and results URLs. Refresh uses the unofficial `/api/v3/results/highscores/{token}` endpoint. It follows pagination tokens or continues through the offset endpoint in batches of 26 when a full highscores page has no cursor. The importer accepts integer and object-wrapped scores, including scores nested under the game or player.

A successful refresh stores scores, placements, and available round details. It fills missing official locations as they become available. Replacing or resetting a challenge clears its saved results, round details, and locations. A failed import leaves the saved challenge and rankings intact, including a token saved by daily creation before its first import. Individual placement uses explicit API placements or the order of the API's highscores list. Unordered fixtures sort by descending score, then by case-folded display name and user ID.

GeoGuessr points are the raw score divided by ten, rounded down. For example, 19,318 raw becomes 1,931 points, and a perfect default 10-round game earns 5,000. In Minecraft, scored time determines place. With three players who have saved times, first earns 5,000, second earns 3,333, and third earns 1,666. Identical times share a place and its points. The 15-minute rule also applies to previously saved attempts. Points update as more attempts are imported. Existing self-reported results remain marked as such and use the same placement scale until replaced by an imported attempt.

Daily individual points add the two activities. A team’s daily score adds the points of players assigned to it on that date. Cumulative standings add daily scores, and unassigned players still appear in individual rankings. Among teams tied on daily points, teams with a result come first, then names sort alphabetically within each group.

For dates before assignment history was introduced, the app uses the existing roster as its starting point. The app creates the history table at startup in SQLite and PostgreSQL.

When `GEOGUESSR_TIMEOUT_PLAY=true` and the first rankings fetch is empty, the server can start the challenge using the configured GeoGuessr account, submit timeout guesses, and fetch rankings again. This records a run on the cookie account. The loop has a ten-round cap and shares the import's request time budget. Entries whose guess data shows a timeout in every round are filtered out. [Reference bot implementation](https://github.com/ldcWV/daily-geoguessr-bot/blob/main/browser_side.py)

The demo seeder passes its bundled fixture through the ranking parser and import store without calling GeoGuessr. It seeds an illustrative token for that day, which the daily update path treats as an existing challenge. Tests use a separate empty database to exercise creation.

## Tests and deployment

```sh
.venv/bin/python -m pytest -q tests
```

The tests use temporary SQLite databases, synthetic credentials, and mocked HTTP. They cover daily refresh, access and spoiler visibility, Minecraft account linking, automatic first-attempt import, the 15-minute scoring cap, combined scoring, the archive, and reset permissions and rollback.

Startup creates tables and migrates existing SQLite and PostgreSQL databases, preserving account IDs, access status, and raw results. Players who previously signed in with email must verify their GeoGuessr profiles.

`render.yaml` defines the `mcsr-geoguessr` web service and `mcsr-geoguessr-db` PostgreSQL database. While running, the web service checks for both dailies at local midnight, on startup, and once a minute. If creation fails, the scheduler retries a missing GeoGuessr challenge on the next check and a missing Minecraft seed after a ten-minute cooldown. Opening today’s board also checks for both dailies, including in local runs that use the app factory directly. Configure `GEOGUESSR_NCFA` on the web service for live challenge creation and rankings. Public boards, profile verification, and Minecraft seed selection work without that cookie. Minecraft linking, seed selection, and match fetch use public HTTPS services without API keys. [Render Blueprint](render.yaml)

Keep the session signing key stable across deploys. If you run the web service without `ADMIN_KEY`, set a stable `SECRET_KEY` before players connect.
