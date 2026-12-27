"""Angebote im anderen Medium: „Auch als Hörbuch" und „Auch als Buch" (ADR 46).

Bücher, die die Leserin in einem Medium hat und die eine Bibliothek im anderen
gerade verleiht. Weder Watchlist noch Stapel: was sie dazu sagt, gilt nur dem
anderen Medium; das Buch und ihr *Mag ich* bleiben, wie sie sind.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ..config import Settings
from ..judging.judge import load_judge
from ..judging.ratings import book_subject
from ..models import Availability, Medium, Observation
from ..relations import (
    ACTION_LABELS,
    MEDIUM_LABELS,
    OTHER_DISMISSED,
    OTHER_WATCHED,
    REMOVED,
    RelationKind,
    media_of,
    other_medium_of,
)
from ..sources import registry
from ..store import Store
from .watchlist import AudiobookOffer, audiobook_offers

#: Wie viele die Startseite zeigt; der Rest steht auf einer eigenen Seite.
ON_THE_START_PAGE = 3
#: Wie lange „ausleihbar" gilt. Nachgesehen wird reihum, nicht jeden Tag bei
#: jedem Buch; was älter ist, wäre eine Behauptung.
FRESH_FOR = timedelta(days=3)

#: Die Knöpfe einer Zeile. „Kein Interesse" statt „Ausschließen": es gilt dem
#: Medium, nicht dem Buch.
ACTIONS: tuple[tuple[str, str], ...] = (
    (OTHER_DISMISSED, "Kein Interesse"),
    (str(RelationKind.OWNED), ACTION_LABELS[RelationKind.OWNED]),
    (OTHER_WATCHED, ACTION_LABELS[RelationKind.WATCHING]),
)
UNDO = "undo"

_SAID = {OTHER_WATCHED: "wird beobachtet", OTHER_DISMISSED: "kein Interesse"}
_DONE = {
    OTHER_DISMISSED: "wird nicht mehr angeboten",
    OTHER_WATCHED: "steht auf der Watchlist",
    str(RelationKind.OWNED): "als vorhanden vermerkt",
    REMOVED: "von der Watchlist genommen",
}


@dataclass(frozen=True, slots=True)
class Offer:
    book_id: int
    title: str
    author: str | None
    cover_file: str | None
    #: Was angeboten wird — das andere hat sie.
    medium: Medium
    liked: bool
    #: Bei einem Hörbuch die Fassungen, freie zuerst.
    audiobooks: tuple[AudiobookOffer, ...] = ()
    #: Bei einem Buch: wo es frei ist, und die Adresse dort.
    library: str | None = None
    url: str | None = None
    stars: int | None = None
    percent: int | None = None
    pitch: str | None = None


def offers(store: Store, settings: Settings, *, now: datetime) -> list[Offer]:
    """Alle Angebote: *Mag ich* zuerst, dann nach Übereinstimmung."""
    slug = settings.slug
    wanted: dict[int, Medium] = {}
    for relation in store.relations(slug, kind=str(RelationKind.OWNED)):
        other = other_medium_of(relation)
        if other is not None and other[1] is None:
            wanted[relation.book_id] = other[0]
    for turned_down in (RelationKind.DISLIKED, RelationKind.DISMISSED):
        for relation in store.relations(slug, kind=str(turned_down)):
            wanted.pop(relation.book_id, None)

    def free(seen: Sequence[Observation]) -> list[Observation]:
        return [
            o for o in seen
            if o.availability is Availability.AVAILABLE
            and o.observed_at is not None and now - o.observed_at <= FRESH_FOR
            and registry.category(settings, o.source) == "library"
        ]

    seen = {
        **store.latest_by_book(slug, [i for i, m in wanted.items() if m is Medium.BOOK]),
        **store.audiobooks_by_book(slug, [i for i, m in wanted.items() if m is Medium.AUDIOBOOK]),
    }
    lendable = {book_id: there for book_id, o in seen.items() if (there := free(o))}
    if not lendable:
        return []
    books = store.books_by_id(lendable)
    liked = {r.book_id for r in store.relations(slug, kind=str(RelationKind.LIKED))}
    named = store.series_of(b.isbn for b in books.values() if b.isbn)
    judge = load_judge(store, slug)
    subjects = {i: ([f"isbn:{b.isbn}"] if b.isbn else []) + [book_subject(i)]
                for i, b in books.items()}
    portraits = judge.portraits(store, [s for ss in subjects.values() for s in ss]) if judge else {}

    found = []
    for book_id, book in books.items():
        verdict = judge.verdict_among(portraits, subjects[book_id], book.isbn) if judge else None
        series = named.get(book.isbn or "")
        offer = Offer(
            book_id=book_id,
            title=book.title,
            author=" · ".join(p for p in (book.author, series.label if series else None) if p)
            or None,
            cover_file=book.cover_file,
            medium=wanted[book_id],
            liked=book_id in liked,
            stars=verdict.stars if verdict else None,
            percent=verdict.percent if verdict else None,
            pitch=(verdict.pitch if verdict else None) or book.blurb,
        )
        there = lendable[book_id]
        found.append(
            replace(offer, audiobooks=audiobook_offers(there, settings))
            if offer.medium is Medium.AUDIOBOOK
            else replace(offer, library=registry.label(settings, there[0].source),
                         url=there[0].url)
        )
    return sorted(found, key=lambda o: (not o.liked, -(o.percent or 0), o.title.casefold()))


def heading(found: Sequence[Offer]) -> str:
    """„Auch als Hörbuch", „Auch als Buch" oder beides."""
    media = {offer.medium for offer in found}
    return "Auch als " + " oder ".join(
        MEDIUM_LABELS[m] for m in (Medium.AUDIOBOOK, Medium.BOOK) if m in media)


def answer_label(relation) -> str | None:
    """„Hörbuch: kein Interesse" für die Buchseite — nichts ohne Antwort."""
    if relation is None or not relation.active:
        return None
    other = other_medium_of(relation)
    if other is None or other[1] is None:
        return None
    return f"{MEDIUM_LABELS[other[0]]}: {_SAID[other[1]]}"


@dataclass(frozen=True, slots=True)
class Undo:
    """Was die Seite zurückzunehmen anbietet."""

    book_id: int
    title: str
    medium: Medium
    #: Was davor galt: auf der Watchlist, oder nichts.
    was: str
    done: str


def undo_for(store: Store, book_id: int, kind: str, medium: str, was: str) -> Undo | None:
    """Nichts, wenn die Adresse etwas nennt, das es nicht gibt."""
    book = store.book(book_id)
    if book is None or kind not in _DONE or medium not in set(Medium):
        return None
    named = Medium(medium)
    return Undo(book_id, f"{book.title} ({MEDIUM_LABELS[named]})", named, was, _DONE[kind])


def answer(
    store: Store, profile_slug: str, book_id: int, kind: str, *, now: datetime
) -> tuple[Medium, str | None]:
    """Eine Antwort zum anderen Medium. Zurück kommt, was davor galt.

    ``LookupError``, wenn sie das Buch nicht hat oder ihr kein Medium fehlt;
    ``ValueError`` bei einer Antwort, die es nicht gibt.
    """
    if kind not in _DONE:
        raise ValueError(f"unbekannte Antwort {kind!r}")
    relation = _owned(store, profile_slug, book_id)
    other = other_medium_of(relation)
    if other is None:
        raise LookupError("sie hat das Buch in beiden Medien")
    if kind == str(RelationKind.OWNED):
        store.put_owned(profile_slug, book_id, tuple(Medium), now=now)
    else:
        store.answer_other_medium(
            profile_slug, book_id, None if kind == REMOVED else kind, now=now)
    return other


def undo(
    store: Store, profile_slug: str, book_id: int, medium: Medium, was: str, *, now: datetime
) -> None:
    """Zurück zu dem, was vor der Antwort galt."""
    relation = _owned(store, profile_slug, book_id)
    left = tuple(m for m in media_of(relation) if m is not medium)
    if left and left != media_of(relation):
        store.put_owned(profile_slug, book_id, left, now=now)
    store.answer_other_medium(
        profile_slug, book_id, was if was == OTHER_WATCHED else None, now=now)


def _owned(store: Store, profile_slug: str, book_id: int):
    for relation in store.relations_of(profile_slug, book_id):
        if relation.kind == str(RelationKind.OWNED) and relation.active:
            return relation
    raise LookupError("dieses Buch hat sie nicht")
