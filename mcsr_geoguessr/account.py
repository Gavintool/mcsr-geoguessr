from dataclasses import dataclass
from typing import Literal, TypedDict
from unicodedata import category
from urllib.parse import urlsplit

from flask import url_for

from .models import Player


DISPLAY_NAME_LIMIT = 40
AVATAR_LIMIT = 512 * 1024


class ImageAvatar(TypedDict):
    kind: Literal["image"]
    src: str
    alt: str


class MonogramAvatar(TypedDict):
    kind: Literal["monogram"]
    letters: str
    alt: str


Avatar = ImageAvatar | MonogramAvatar


@dataclass(frozen=True)
class AccountView:
    state: Literal["guest", "connected", "organizer-only"]
    player: Player | None = None
    avatar: Avatar | None = None
    organizer: bool = False
    chosen: tuple[str, ...] = ()
    presets: tuple[str, ...] = ()


def account_avatar(name: str, url: str | None = None) -> Avatar:
    if url:
        return {"kind": "image", "src": url, "alt": name}
    initials = []
    for word in name.split():
        initial = next((char for char in word if char.isalpha()), "")
        if initial:
            initials.append(initial.upper())
        if len(initials) == 2:
            break
    return {"kind": "monogram", "letters": "".join(initials)[:2] or "?", "alt": name}


def parse_display_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > DISPLAY_NAME_LIMIT or any(
        category(char) in {"Cc", "Cf"} for char in value
    ):
        raise ValueError("Enter a display name of 1–40 characters without control characters.")
    if name.casefold() in {"organizer", "admin"}:
        raise ValueError("Choose a display name other than Organizer or Admin.")
    return name


def parse_avatar_url(value: str) -> str:
    error = "Enter an HTTPS image URL without credentials, spaces, or control characters."
    if len(value) > 2048 or any(
        char.isspace() or char == "\\" or category(char) in {"Cc", "Cf"} for char in value
    ):
        raise ValueError(error)
    try:
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username is not None:
            raise ValueError(error)
        url.port  # Validate an explicit port.
    except ValueError:
        raise ValueError(error) from None
    return value


def parse_avatar_upload(image: bytes) -> str:
    if len(image) > AVATAR_LIMIT:
        raise ValueError("Upload an image no larger than 512 KiB.")
    if image.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith(b"RIFF") and image[8:16] in {b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"}:
        return "image/webp"
    raise ValueError("Upload a JPEG, PNG, or WebP image.")


def player_avatar(player: Player, upload_hash: str | None = None) -> Avatar:
    upload_url = url_for("avatar_image", user_id=player.user_id, v=upload_hash) if upload_hash else None
    return account_avatar(player.display_name, upload_url or player.custom_avatar_url or player.avatar_url)
