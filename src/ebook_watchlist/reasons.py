"""Warum ein Buch überhaupt vorgeschlagen wird (Ticket 14).

Eine einzige Stelle für die Formulierung, weil Digest und Weboberfläche sonst
dasselbe zweimal und verschieden sagen.

Die Anzeige zeigte bisher einen Preis und einen Regalnamen und überliess der
Leserin, einen Zusammenhang zu erschliessen, den es nicht gibt: *21 — Fremder
Schatten* stand für 10,99 € auf einer Seite mit Deal-Abzeichen, obwohl der
Preis an seiner Aufnahme keinen Anteil hatte. Ausgeschrieben ist der Anlass
nachprüfbar — und man sieht, wie dünn "neu in einem Regal" ist. Genau das ist
das Argument für das Bewertungstor (ADR 19), an der Stelle, an der die Leserin
es sehen kann.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from .models import Availability, MatchReason, Medium, Observation, Recording

if TYPE_CHECKING:
    from .config import Settings

#: Was die Leserin sieht, wo der Code ``genre_category`` sagt. "Regal" war der
#: Begriff des Shops, nicht ihrer.
GENRE_CATEGORY_WORD = "Thema"

_SHELF_NAMES = {
    "psychothriller": "Psychothriller",
    "horror-mystery-allgemein": "Horror & Mystery",
    "science-fiction-allgemein": "Science-Fiction",
    "space-opera": "Space Opera",
    "military-sf": "Military SF",
    "spionage": "Spionage",
}


def genre_category_name(category: str | None) -> str | None:
    """``belletristik/krimi-thriller/psychothriller`` → ``Psychothriller``.

    Unbekannte Pfade werden nicht erraten, sondern lesbar gemacht: der letzte
    Abschnitt ohne Bindestriche. Eine Liste, die jeden Shop-Pfad kennen müsste,
    wäre bei der ersten neuen Kategorie still veraltet.
    """
    if not category:
        return None
    from .genres import load_genres

    if (name := load_genres().name(category)) is not None:
        # Ein Code der Genre-Liste (ADR 37).
        return name
    if "/" not in category and category != category.lower():
        # Kein Pfad, sondern schon ein Name — die Sammlung einer Bibliothek
        # („Lucky Day", #74). ``capitalize`` machte daraus „Lucky day".
        return category.strip()
    last = category.strip("/").rsplit("/", 1)[-1]
    return _SHELF_NAMES.get(last) or last.replace("-", " ").strip().capitalize() or None


def source_kinds(settings: Settings | None = None) -> dict[str, str]:
    """Quelle → ``library`` oder ``shop``, nach ihrer Art in den Einstellungen:
    eine Onleihe namens „voebb" ist eine Bibliothek (Review).

    Wer die Einstellungen schon hat, reicht sie herein: sie zu laden heißt,
    die Datei zu lesen und zu prüfen (29.10.2026)."""
    from . import config
    from .sources.registry import KINDS, category

    if settings is None:
        try:
            settings = config.load_settings()
        except (config.ConfigError, OSError):
            return dict(KINDS)
    return {name: category(settings, name) for name in settings.sources} | {
        k: v for k, v in KINDS.items() if k not in settings.sources
    }


_RECORDINGS = {
    Recording.UNABRIDGED: "Hörbuch, ungekürzt",
    Recording.ABRIDGED: "Hörbuch, gekürzt",
    Recording.DRAMA: "Hörspiel",
}


def medium_label(observation: Observation) -> str:
    """„Buch", „Hörbuch, gekürzt", „Hörspiel" — die Fassung steht immer dabei,
    auch dass sie unbekannt ist (ADR 46)."""
    if observation.medium is not Medium.AUDIOBOOK:
        return "Buch"
    if observation.recording is None:
        return "Hörbuch, Fassung unbekannt"
    return _RECORDINGS[observation.recording]


def _is_library(source: str, kinds: Mapping[str, str] | None) -> bool:
    return (source_kinds() if kinds is None else kinds).get(source) == "library"


def is_library_list(observation: Observation, kinds: Mapping[str, str] | None = None) -> bool:
    """Ein Fund aus einer Liste der Bibliothek — „Lucky Day", „Zuletzt
    zurückgegeben" (#74), kein Thema der Leserin.

    ``kinds`` sind die Arten der Quellen (`source_kinds`): wer viele Funde
    prüft, rechnet sie einmal aus, nicht je Fund.

    Gespeichert wird er mit dem Anlass eines Themas; die Liste trägt einen
    Namen, ein Thema einen Shop-Pfad. Gezeigt werden beide getrennt: sonst
    stand „Lucky Day" in der Bernstein-Pille eines Themas.
    """
    from .genres import load_genres

    return (
        observation.match_reason is MatchReason.GENRE_CATEGORY
        and bool(observation.category)
        and "/" not in (observation.category or "")
        # Ein Thema ist seit ADR 37 ein Code — auch ohne Schrägstrich keine Liste.
        and observation.category not in load_genres()
        and _is_library(observation.source, kinds)
    )


def why_shown(observation: Observation, kinds: Mapping[str, str] | None = None) -> str:
    """Ein Satzteil, der den Anlass benennt — nicht den Match Reason.

    Bei Autor:innen wird die Verbindung zur Leserin genannt, nicht die
    Kategorie: "von Simon Beckett, den du liest" sagt mehr als "Autor:in".
    """
    if observation.match_reason is MatchReason.WATCHLIST:
        return "steht auf deiner Watchlist"
    if observation.match_reason is MatchReason.OWNED:
        return "hast du schon in einem anderen Medium"

    if observation.match_reason is MatchReason.PROFILE_AUTHOR:
        author = (observation.author or "").strip()
        who = f"{author}, der du folgst" if author else "einer Autor:in, der du folgst"
        if _is_library(observation.source, kinds):
            # Neu ist es in der Bibliothek, nicht im Handel: *Eifersucht* stand
            # seit September bei beam, als die Onleihe es aufnahm und der
            # Tagesbericht „neu von Jo Nesbø“ meldete (11.12.2026).
            free = observation.availability is Availability.AVAILABLE
            return f"von {who} – neu in der Bibliothek" + (", sofort ausleihbar" if free else "")
        return f"neu von {who}"

    category_name = genre_category_name(observation.category)
    library = _is_library(observation.source, kinds)
    free = observation.availability is Availability.AVAILABLE
    if category_name and is_library_list(observation, kinds):
        # Eine Sammlung der Bibliothek ist kein Regal im Shop: was darin steht,
        # lässt sich gleich leihen (#74) — wenn ein Exemplar frei ist. Eine
        # Sammlung trägt einen Namen, ein Thema der Leserin einen Shop-Pfad.
        return f"sofort ausleihbar aus „{category_name}“" if free else f"aus „{category_name}“"
    if category_name:
        found = f"neu im {GENRE_CATEGORY_WORD} {category_name}"
        return f"{found}, sofort ausleihbar" if library and free else found
    return f"neu in einem {GENRE_CATEGORY_WORD}, dem du folgst"


def short_why(observation: Observation) -> str:
    """Die Kurzform für ein Etikett in der Oberfläche.

    Ohne das Wort "Thema" davor: die Pille steht immer in Bernstein und neben
    "Autor:in" (Petrol) — die Farbe sagt schon, dass es ein Thema ist, der
    Name selbst braucht den Vorspann nicht (Watchlist, Vorschläge, Startseite).
    """
    if observation.match_reason is MatchReason.WATCHLIST:
        return "Watchlist"
    if observation.match_reason is MatchReason.OWNED:
        return "Hab ich"
    if observation.match_reason is MatchReason.PROFILE_AUTHOR:
        return "Autor:in"
    return genre_category_name(observation.category) or GENRE_CATEGORY_WORD
