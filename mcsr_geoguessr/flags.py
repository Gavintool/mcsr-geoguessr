from dataclasses import dataclass
from unicodedata import category
from urllib.parse import quote


PRONOUN_PRESETS = ("he/him", "she/her", "they/them", "he/they", "she/they", "any", "ask me")
PRONOUN_LIMIT = 32


@dataclass(frozen=True)
class Flag:
    label: str
    source: str


def commons(label, filename):
    return Flag(label, "https://commons.wikimedia.org/wiki/File:" + quote(filename.replace(" ", "_")))


FLAGS = {
    "progress": commons("Progress Pride", 'LGBTQ+ rainbow flag Quasar "Progress" variant.svg'),
    "intersex-progress": commons("Intersex-inclusive Progress Pride", "Intersex-inclusive pride flag.svg"),
    "rainbow": commons("Rainbow Pride", "Gay Pride Flag.svg"),
    "philadelphia": commons("Philadelphia Pride", "Philadelphia Pride Flag.svg"),
    "lesbian": commons("Lesbian", "Lesbian pride flag 2018.svg"),
    "gay-men": commons("Gay men", "5-striped New Gay Male Pride Flag.svg"),
    "bisexual": commons("Bisexual", "Bisexual Pride Flag.svg"),
    "transgender": commons("Transgender", "Transgender Pride flag.svg"),
    "queer": commons("Queer (2015, pastelmemer, CC BY-SA 4.0)", "Queer Flag.svg"),
    "questioning": commons("Questioning (question mark)", "Questioning Flag.svg"),
    "intersex": commons("Intersex", "Intersex Pride Flag.svg"),
    "asexual": commons("Asexual", "Asexual Pride Flag.svg"),
    "aromantic": commons("Aromantic", "Aromantic Pride Flag.svg"),
    "aroace": commons("Aroace", "Aroace flag.svg"),
    "pansexual": commons("Pansexual", "Pansexuality Pride Flag.svg"),
    "polysexual": commons("Polysexual", "Polysexuality Pride Flag.svg"),
    "omnisexual": commons("Omnisexual", "Omnisexuality flag.svg"),
    "nonbinary": commons("Nonbinary", "Nonbinary flag.svg"),
    "genderfluid": commons("Genderfluid", "Genderfluidity Pride-Flag.svg"),
    "genderqueer": commons("Genderqueer", "Genderqueer Pride Flag.svg"),
    "agender": commons("Agender", "Agender pride flag.svg"),
    "bigender": commons("Bigender", "Bigender flag.svg"),
    "demisexual": commons("Demisexual", "Demisexual Pride Flag.svg"),
    "demiromantic": commons("Demiromantic", "Demiromantic Pride Flag.svg"),
    "graysexual": commons("Graysexual", "Grey asexuality flag.svg"),
    "grayromantic": commons("Grayromantic", "Greyromantic.svg"),
    "polyamory": commons("Polyamory (Red Howell, 2022)", "Tricolor Polyamory Pride Flag.svg"),
    "bear": commons("Bear Brotherhood", "Bear Brotherhood flag.svg"),
    "demiboy": commons("Demiboy", "Demiboy Flag.svg"),
    "demigirl": commons("Demigirl", "Demigirl Flag.svg"),
    "neutrois": commons("Neutrois", "Neutrois Flag.svg"),
    "pangender": commons("Pangender", "Pangender flag.svg"),
    "abrosexual": commons("Abrosexual", "Abrosexual flag.svg"),
    "sapphic": commons("Sapphic", "Sapphic Flag alternate with violet.svg"),
}


def parse_preferences(preset, custom, flags):
    if preset and preset not in PRONOUN_PRESETS:
        raise ValueError("Choose a listed pronoun preset or enter your own pronouns.")
    if len(custom.strip()) > PRONOUN_LIMIT or any(category(char) in {"Cc", "Cf"} for char in custom):
        raise ValueError("Enter up to 32 characters without control characters for custom pronouns.")
    if set(flags) - FLAGS.keys():
        raise ValueError("Choose flags from the list.")
    return custom.strip() or preset or None, tuple(dict.fromkeys(flags))
