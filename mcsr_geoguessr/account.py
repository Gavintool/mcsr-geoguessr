from dataclasses import dataclass
from typing import Literal, TypedDict

from .models import Player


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
