"""Woher ein Lauf seine Konfiguration nimmt (Ticket 05, ADR 10).

Aus der Datenbank — YAML ist nur noch die Saatgutdatei. Was dort *bleibt*, sind
die Einstellungen, die nie eine Beziehung waren: Schwellwerte, welche Quellen
gebaut werden, die Kontaktadresse. Die haben keine Zeile in ADR 18 und gehören
weiterhin in eine Datei, die man versionieren kann.

Was aus der Datenbank kommt, ist alles, was die Leserin über *Bücher* und
*Interessen* sagt — und genau das war vorher über vier Dateien verstreut.

Es gibt bewusst **keinen stillen Rückfall auf YAML**. Eine leere Datenbank
bedeutet "noch nicht importiert", und das gehört gesagt, nicht heimlich
überbrückt: sonst liefe der Lauf monatelang gegen eine Datei, von der alle
annehmen, sie sei abgelöst.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace

from .config import Settings, WatchlistEntry
from .relations import (
    OTHER_DISMISSED,
    OTHER_WATCHED,
    InterestKey,
    RelationKind,
    other_medium_of,
)
from .store import InterestRow, Store


class NotSeeded(Exception):
    """Die Datenbank kennt weder Interessen noch beobachtete Bücher."""


@dataclass(frozen=True, slots=True)
class Configured:
    """Was ein Lauf braucht — Profil, Watchlist, und wer welches Interesse ist."""

    settings: Settings
    watchlist: list[WatchlistEntry]
    #: Interesse-Zeilen nach Wert, damit die Aussaat sie wiederfindet.
    author_interests: dict[str, InterestRow]
    genre_category_interests: dict[str, InterestRow]
    #: Buch-Id -> das andere Medium eines Buchs, das sie hat (ADR 46).
    owned: dict[int, WatchlistEntry] = field(default_factory=dict)

    def interest_for(self, key: str, value: str) -> InterestRow | None:
        if key == InterestKey.AUTHOR:
            return self.author_interests.get(value)
        return self.genre_category_interests.get(value)


def _details(row) -> dict:
    try:
        return json.loads(row.details or "{}")
    except (TypeError, ValueError):  # pragma: no cover - defekte Zeile
        return {}


def load(store: Store, settings: Settings) -> Configured:
    """Die Konfiguration dieses Profils, aus der Datenbank.

    ``settings`` liefert nur, was dort nicht steht: Schwellwerte, Quellen,
    Kontakt, Sweep-Tag — der Inhalt von ``settings.yaml`` (#36).
    """
    interests = store.interests(settings.slug)
    authors = {row.value: row for row in interests if row.key == InterestKey.AUTHOR}
    category_interests = {
        row.value: row for row in interests if row.key == InterestKey.GENRE_CATEGORY
    }

    core, extended = [], []
    for value, row in authors.items():
        (extended if _details(row).get("tier") == "extended" else core).append(value)

    watchlist = []
    for relation in store.relations(settings.slug, kind=str(RelationKind.WATCHING)):
        book = store.book(relation.book_id)
        if book is None:  # pragma: no cover - nur bei geloeschtem Buch
            continue
        details = _details(relation)
        restrict = details.get("restrict")
        watchlist.append(
            WatchlistEntry(
                title=book.title,
                author=book.author,
                isbn=book.isbn,
                # "library" und "shop" statt Quellennamen: wie eine Quelle
                # heisst, entscheidet die Konfiguration (Ticket 05, Review).
                check_library=restrict in (None, "library"),
                check_shop=restrict in (None, "shop"),
                active=True,  # inaktive Beziehungen liefert der Store nicht
                notes=details.get("note"),
            )
        )

    owned = {}
    on_the_list = {
        r.book_id for r in store.relations(settings.slug, kind=str(RelationKind.WATCHING))}
    turned_down = {
        r.book_id
        for kind in (RelationKind.DISLIKED, RelationKind.DISMISSED)
        for r in store.relations(settings.slug, kind=str(kind))
    }
    relations = store.relations(settings.slug, kind=str(RelationKind.OWNED))
    books = store.books_by_id([r.book_id for r in relations])
    for relation in relations:
        book, other = books.get(relation.book_id), other_medium_of(relation)
        # Steht das Buch selbst auf der Liste, werden dort beide Medien geprüft.
        if book is None or other is None or book.id in on_the_list:
            continue
        medium, said = other
        entry = WatchlistEntry(
            title=book.title, author=book.author, isbn=book.isbn, medium=medium)
        if said == OTHER_WATCHED:
            watchlist.append(entry)
        elif said != OTHER_DISMISSED and book.id not in turned_down:
            owned[book.id] = entry

    if not interests and not watchlist:
        raise NotSeeded(
            "die Datenbank kennt weder Interessen noch beobachtete Bücher — "
            "einmalig 'python -m ebook_watchlist.run seed' aufrufen"
        )

    # Die Buchlisten mussten hier frueher eigens geleert werden: sie standen
    # als Freitext in derselben Datei wie die Schwellwerte und haetten sonst
    # neben den Beziehungen weitergegolten. Seit #36 gibt es diese Felder am
    # Typ nicht mehr — das Saatgut liegt getrennt und gilt nur beim Import.
    settings = replace(
        settings,
        reference_authors=core,
        extended_authors=extended,
        genre_categories=list(category_interests),
    )
    return Configured(
        settings=settings,
        watchlist=watchlist,
        author_interests=authors,
        genre_category_interests=category_interests,
        owned=owned,
    )
