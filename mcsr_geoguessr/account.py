from dataclasses import dataclass
from io import BytesIO
from typing import Literal, TypedDict
from unicodedata import category
from urllib.parse import urlsplit

from flask import url_for
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import MinecraftAccount, Player, PlayerAvatar


DISPLAY_NAME_LIMIT = 40
AVATAR_UPLOAD_LIMIT_MIB = 8
AVATAR_UPLOAD_LIMIT = AVATAR_UPLOAD_LIMIT_MIB * 1024 * 1024
AVATAR_REQUEST_LIMIT = AVATAR_UPLOAD_LIMIT + 32 * 1024
AVATAR_MAX_EDGE = 512
AVATAR_SIZE_ERROR = f"Upload a profile picture no larger than {AVATAR_UPLOAD_LIMIT_MIB} MiB."


class ImageAvatar(TypedDict):
    kind: Literal["image"]
    src: str
    alt: str
    letters: str


class MonogramAvatar(TypedDict):
    kind: Literal["monogram"]
    letters: str
    alt: str


Avatar = ImageAvatar | MonogramAvatar


@dataclass(frozen=True)
class StandingPortraits:
    profiles: dict[str, Avatar]
    minecraft_heads: dict[str, str]


@dataclass(frozen=True)
class AccountView:
    state: Literal["guest", "connected", "organizer-only"]
    player: Player | None = None
    avatar: Avatar | None = None
    organizer: bool = False
    chosen: tuple[str, ...] = ()
    presets: tuple[str, ...] = ()


def account_avatar(name: str, url: str | None = None) -> Avatar:
    initials = []
    for word in name.split():
        initial = next((char for char in word if char.isalpha()), "")
        if initial:
            initials.append(initial.upper())
        if len(initials) == 2:
            break
    letters = "".join(initials)[:2] or "?"
    if url:
        return {"kind": "image", "src": url, "alt": name, "letters": letters}
    return {"kind": "monogram", "letters": letters, "alt": name}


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


def parse_avatar_upload(image: bytes) -> tuple[bytes, str]:
    if len(image) > AVATAR_UPLOAD_LIMIT:
        raise ValueError(AVATAR_SIZE_ERROR)
    try:
        with Image.open(BytesIO(image), formats=("JPEG", "PNG", "WEBP")) as source:
            source_format = source.format
            source.draft("RGB", (AVATAR_MAX_EDGE, AVATAR_MAX_EDGE))
            avatar = ImageOps.exif_transpose(source)
            preserve_alpha = source_format == "PNG" and avatar.has_transparency_data
            avatar = avatar.convert("RGBA" if preserve_alpha else "RGB")
            avatar.thumbnail((AVATAR_MAX_EDGE, AVATAR_MAX_EDGE), Image.Resampling.LANCZOS)
            avatar.info.clear()
            output = BytesIO()
            if preserve_alpha:
                avatar.save(output, format="PNG", optimize=True)
                return output.getvalue(), "image/png"
            avatar.save(output, format="JPEG", quality=85, optimize=True)
            return output.getvalue(), "image/jpeg"
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Upload a valid JPEG, PNG, or WebP image.") from None


def player_avatar(
    player: Player, upload_hash: str | None = None, *, public_standings: bool = False,
) -> Avatar:
    if upload_hash:
        image_url = url_for("avatar_image", user_id=player.user_id, v=upload_hash)
    elif player.custom_avatar_url:
        image_url = None if public_standings else player.custom_avatar_url
    else:
        image_url = player.avatar_url
    return account_avatar(player.display_name, image_url)


def standing_portraits(
    db: Session, player_ids: set[str], minecraft_ids: list[str],
) -> StandingPortraits:
    profiles = db.execute(
        select(Player, PlayerAvatar.content_hash).outerjoin(PlayerAvatar)
        .where(Player.user_id.in_(player_ids))
    )
    accounts = db.execute(
        select(MinecraftAccount.player_id, MinecraftAccount.uuid).where(MinecraftAccount.player_id.in_(minecraft_ids))
    ) if minecraft_ids else ()
    return StandingPortraits(
        profiles={
            player.user_id: player_avatar(player, upload_hash, public_standings=True)
            for player, upload_hash in profiles
        },
        minecraft_heads={player_id: f"https://mc-heads.net/avatar/{uuid}/64" for player_id, uuid in accounts},
    )
