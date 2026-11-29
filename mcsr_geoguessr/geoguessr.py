import re
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from urllib.parse import urlsplit

import requests

BASE = "https://www.geoguessr.com"
DEFAULT_MAP_ID = "65c86935d327035509fd616f"
HOSTS = {"geoguessr.com", "www.geoguessr.com"}
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,128}")
HIGH_LIMIT = 9999
PAGE_SIZE = 26
MAX_PAGES = 400


class ImportError(Exception):
    pass


@dataclass(frozen=True)
class Challenge:
    url: str
    token: str


@dataclass(frozen=True)
class Coordinates:
    round_index: int
    lat: float
    lng: float


@dataclass(frozen=True)
class Round:
    round_index: int
    score: int | None
    guess: Coordinates | None


@dataclass(frozen=True)
class Ranking:
    user_id: str
    name: str
    score: int
    placement: int
    rounds: tuple[Round, ...] = ()
    avatar_url: str | None = None


class Rankings(list[Ranking]):
    def __init__(self, rows, locations: tuple[Coordinates, ...]):
        super().__init__(rows)
        self.locations = locations


def geoguessr_path(value, error):
    try:
        url = urlsplit(value.strip())
    except ValueError:
        raise error from None
    if url.scheme != "https" or url.netloc.lower() not in HOSTS or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        raise error
    return url.path


def parse_profile(value: str) -> str:
    error = ValueError("Enter a GeoGuessr user ID or HTTPS profile URL.")
    if re.fullmatch(r"[A-Za-z0-9_-]{1,255}", value.strip()) and not any(
        ord(char) < 32 for char in value
    ):
        return value.strip()
    path = geoguessr_path(value, error)
    match = re.fullmatch(r"/user/([A-Za-z0-9_-]{1,255})(?:/.*)?", path)
    if not match:
        raise error
    return match[1]


def pin_url(player):
    pin = player.get("pin")
    value = pin.get("url") if isinstance(pin, dict) else None
    if not isinstance(value, str) or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\"
        for char in value
    ):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme == "https" and re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*geoguessr\.com",
        url.netloc.lower(),
    ):
        return value
    return None


def fetch_profile(profile_id):
    try:
        response = requests.get(
            f"{BASE}/api/v3/profiles/profile/{profile_id}", timeout=4, allow_redirects=False,
        )
        if response.status_code == 404:
            raise ImportError("That GeoGuessr profile does not exist.")
        if response.status_code != 200:
            raise ImportError(f"GeoGuessr profile lookup returned HTTP {response.status_code}.")
        payload = response.json()
    except (requests.RequestException, ValueError, UnicodeError):
        raise ImportError("GeoGuessr profiles are temporarily unavailable.") from None

    user = payload.get("user") if isinstance(payload, dict) else None
    nick = user.get("nick") if isinstance(user, dict) else None
    if not isinstance(nick, str) or not nick.strip() or len(nick) > 255 or "\x00" in nick:
        raise ImportError("GeoGuessr returned an invalid profile.")
    if user.get("id", user.get("userId")) != profile_id:
        raise ImportError("GeoGuessr returned a different profile ID.")
    config = payload.get("config")
    bio = config.get("bio") if isinstance(config, dict) else None
    if isinstance(bio, dict):
        bio = bio.get("text")
    return nick, bio if isinstance(bio, str) else "", pin_url(user)


def parse_map_id(value: str) -> str:
    error = ValueError("Enter a GeoGuessr map ID or HTTPS map URL.")
    if re.fullmatch(r"[a-fA-F0-9]{24}", value.strip()):
        return value.strip().lower()
    match = re.fullmatch(r"/maps/([a-fA-F0-9]{24})/?", geoguessr_path(value, error))
    if not match:
        raise error
    return match[1].lower()


def parse_challenge(value: str) -> Challenge:
    error = ValueError("Enter a GeoGuessr HTTPS challenge or results URL.")
    path = geoguessr_path(value, error)
    match = re.fullmatch(r"/(challenge|results)/(" + TOKEN.pattern + r")/?", path)
    if not match:
        raise error
    kind, token = match.groups()
    return Challenge(f"{BASE}/{kind}/{token}", token)


def fields(item):
    if not isinstance(item, dict):
        raise ImportError("GeoGuessr returned an invalid ranking.")
    game = item.get("game")
    game = game if isinstance(game, dict) else {}
    player = game.get("player", item.get("player"))
    player = player if isinstance(player, dict) else {}
    return item, game, player


def coordinates(item, index):
    if not isinstance(item, dict):
        return None
    lat, lng = item.get("lat"), item.get("lng")
    if (type(lat) in (float, int) and type(lng) in (float, int)
            and -90 <= lat <= 90 and -180 <= lng <= 180
            and isfinite(lat) and isfinite(lng)):
        return Coordinates(index, float(lat), float(lng))
    return None


def parse_locations(items) -> tuple[Coordinates, ...]:
    found = {}
    for item in items:
        _, game, _ = fields(item)
        rounds = game.get("rounds")
        if isinstance(rounds, list):
            for index, location in enumerate(rounds, 1):
                point = coordinates(location, index)
                if point is not None:
                    found.setdefault(index, point)
    return tuple(found[index] for index in sorted(found))


def parse_rounds(guesses):
    rounds = []
    for index, guess in enumerate(guesses if isinstance(guesses, list) else (), 1):
        if not isinstance(guess, dict):
            continue
        score = guess.get("roundScore")
        if isinstance(score, dict):
            score = score.get("amount")
        if type(score) is not int or not 0 <= score <= 2**31 - 1:
            score = guess.get("roundScoreInPoints")
        if type(score) is not int or not 0 <= score <= 2**31 - 1:
            score = None
        point = None if guess.get("timedOut") is True else coordinates(guess, index)
        if score is not None or point is not None:
            rounds.append(Round(index, score, point))
    return tuple(rounds)


def parse_rankings(items: list, *, api_order: bool = False) -> Rankings:
    rows = []
    for index, item in enumerate(items, 1):
        levels = fields(item)

        def field(*keys):
            return next(
                (level[key] for level in levels for key in keys if level.get(key) is not None),
                None,
            )

        guesses = field("guesses")
        if isinstance(guesses, list) and guesses and all(
            isinstance(guess, dict) and guess.get("timedOut") is True for guess in guesses
        ):
            continue
        user_id = field("userId")
        if user_id is None:
            user_id = levels[-1].get("id")
        name = field("playerName", "nick", "displayName")
        score = field("totalScore")
        if isinstance(score, dict):
            score = score.get("amount")
        elif score is None:
            score = field("totalScoreInPoints")
        place = field("placement", "rank", "position")
        if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 255 or not (
            isinstance(name, str) and name.strip() and len(name) <= 255
        ) or type(score) is not int or not 0 <= score <= 2**31 - 1 or (
            place is not None and (type(place) is not int or not 0 <= place <= 2**31 - 2)
        ) or "\x00" in user_id or "\x00" in name:
            raise ImportError("GeoGuessr returned an invalid player, score, or placement.")
        avatar_url = pin_url(levels[-1])
        rows.append((user_id, name, score, place, index, parse_rounds(guesses), avatar_url))

    if any(row[3] == 0 for row in rows):
        rows = [(uid, name, score, place + 1 if place is not None else None, *rest)
                for uid, name, score, place, *rest in rows]
    if not api_order and all(row[3] is None for row in rows):
        rows.sort(key=lambda row: (-row[2], row[1].casefold(), row[0]))
        rows = [(uid, name, score, index, index, *rest)
                for index, (uid, name, score, _, _, *rest) in enumerate(rows, 1)]
    return Rankings(
        (Ranking(uid, name, score, place if place is not None else index, rounds, avatar_url)
         for uid, name, score, place, index, rounds, avatar_url in rows),
        parse_locations(items),
    )


def page_items(payload):
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ImportError("GeoGuessr returned an invalid rankings page.")
    return items


class GeoGuessr:
    def __init__(self, cookie: str, timeout_play: bool = False, http=None):
        self.cookie = cookie
        self.timeout_play = timeout_play
        self.http = http

    def _client(self):
        if not self.cookie:
            raise ImportError("The GeoGuessr cookie is not configured.")
        if re.search(r"[\s;,\x00-\x1f\x7f]", self.cookie):
            raise ImportError("The GeoGuessr cookie configuration is invalid.")
        deadline = monotonic() + 25

        def call(method, path, *, game_submission=False, **kwargs):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ImportError("The GeoGuessr request reached its time limit.")
            try:
                response = (self.http or requests).request(
                    method, f"{BASE}/api/v3{path}",
                    headers={"Cookie": f"_ncfa={self.cookie}"},
                    timeout=min(4, remaining / 2), allow_redirects=False, **kwargs,
                )
                if response.status_code in (401, 403):
                    raise ImportError("GeoGuessr rejected authentication. Check the configured cookie.")
                if game_submission and response.status_code in (400, 409):
                    # The unofficial endpoint can reject a guess after the game ends.
                    return None
                if not 200 <= response.status_code < 300:
                    raise ImportError(f"GeoGuessr returned HTTP {response.status_code}.")
                return response.json()
            except (requests.RequestException, ValueError, UnicodeError):
                raise ImportError("GeoGuessr could not be reached or returned invalid JSON.") from None

        return call

    def create(self, settings):
        call = self._client()
        payload = call("POST", "/challenges", json=settings)
        token = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise ImportError("GeoGuessr returned an invalid challenge token.")
        return Challenge(f"{BASE}/challenge/{token}", token)

    def fetch(self, challenge: Challenge) -> Rankings:
        call = self._client()
        items = self._highscores(call, challenge.token)
        if not items and self.timeout_play:
            self._play(call, challenge.token)
            items = self._highscores(call, challenge.token)
        return parse_rankings(items, api_order=True)

    def _highscores(self, call, token):
        path = f"/results/highscores/{token}"
        params = {"friends": "false", "limit": HIGH_LIMIT, "minRounds": 1}
        items = []
        cursors = set()
        for _ in range(MAX_PAGES):
            payload = call("GET", path, params=params)
            page = page_items(payload)
            items.extend(page)
            cursor = payload.get("paginationToken") if isinstance(payload, dict) else None
            if cursor:
                if not isinstance(cursor, str) or cursor in cursors:
                    raise ImportError("GeoGuessr returned an invalid pagination token.")
                cursors.add(cursor)
                params = {**params, "paginationToken": cursor}
                continue
            if len(page) < HIGH_LIMIT:
                return items
            break
        else:
            raise ImportError("GeoGuessr rankings exceeded the pagination limit.")

        for _ in range(MAX_PAGES):
            page = page_items(call("GET", f"/results/scores/{token}/{len(items)}/{PAGE_SIZE}"))
            items.extend(page)
            if len(page) < PAGE_SIZE:
                return items
        raise ImportError("GeoGuessr rankings exceeded the pagination limit.")

    def _play(self, call, token):
        game = call("POST", f"/challenges/{token}")
        game_token = game.get("token") if isinstance(game, dict) else None
        if not isinstance(game_token, str) or not TOKEN.fullmatch(game_token):
            raise ImportError("GeoGuessr returned an invalid game token.")
        path = f"/games/{game_token}"
        for _ in range(10):
            game = call("GET", path, params={"client": "web"})
            if isinstance(game, dict) and game.get("state") in ("finished", "completed"):
                return
            game = call("POST", path, game_submission=True, json={
                "lat": 0, "lng": 0, "timedOut": True, "token": game_token,
            })
            if game is None:
                return
            if isinstance(game, dict) and game.get("state") in ("finished", "completed"):
                return
        raise ImportError("GeoGuessr timeout play reached its round limit.")
