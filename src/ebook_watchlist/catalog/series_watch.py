"""Eine Reihe beobachten: ihre Bände stehen auf der Watchlist (ADR 35, #85).

Wer eine Reihe lesen will, musste jeden Band einzeln auf die Watchlist setzen —
`watchlist.yaml` beginnt mit einem Abschnitt „Reihen-Einstiege". Jetzt
beobachtet sie die Reihe, und jeder bekannte Band bekommt ein Buch und eine
Beobachtung mit der Angabe ``series``. Nur diese schaltet „Nicht mehr
beobachten" wieder ab; einen Band, den sie selbst auf die Watchlist gesetzt
hat, lässt es in Ruhe.

Ein Band ist danach ein gewöhnlicher Watchlist-Eintrag: geprüft wie jeder
andere, gemeldet zu jedem Preis, ohne Tor.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from .. import paths
from ..cleaning import author_key
from ..covers import CoverStore, file_name
from ..junk import is_short_story
from ..matching.normalize import normalize_title
from ..models import MatchReason, Observation
from ..relations import REMOVED, InterestKey, RelationKind
from ..store import Store

WATCHING = str(RelationKind.WATCHING)
AUTHOR = str(InterestKey.AUTHOR)
#: Vermerk an einem Band, den „Nicht mehr beobachten" entfernt hat — nicht sie.
SERIES_ENDED = "series_ended"


def watched(store: Store, profile_slug: str) -> set[int]:
    """Die Reihen, die sie beobachtet."""
    return store.watched_series(profile_slug)


def watch(store: Store, profile_slug: str, series_id: int, *, now: datetime) -> int:
    """Die Reihe beobachten und ihre bekannten Bände auf die Watchlist setzen.

    Gibt zurück, wie viele Bände dazukamen.
    """
    store.set_series_watch(profile_slug, series_id, active=True, now=now)
    if store.hand_made_series(series_id):
        _follow_author(store, profile_slug, series_id, now)
    return sum(
        _put_on_watchlist(store, profile_slug, series_id, isbn, title, author, now,
                          cover_url=cover_url, revive=True)
        for isbn, title, author, cover_url in store.series_volumes(series_id)
    )


def unwatch(store: Store, profile_slug: str, series_id: int, *, now: datetime) -> None:
    """Nicht mehr beobachten: nur die Bände, die über die Reihe kamen.

    Entfernt, nicht pausiert (#72): ein Band, der nur über die Reihe auf der
    Watchlist stand, verschwindet von ihr, statt ruhend stehen zu bleiben — auch
    ein pausierter. Was sie selbst entfernt hatte, bleibt, wie es ist; nur was
    die Reihe entfernt (``SERIES_ENDED``), holt ein erneutes Beobachten zurück.
    """
    store.set_series_watch(profile_slug, series_id, active=False, now=now)
    for row in store.interests(profile_slug, key=AUTHOR):
        if json.loads(row.details or "{}").get("series") == series_id:
            store.put_interest(profile_slug, AUTHOR, row.value, active=False, now=now,
                               series=series_id)
    for relation in store.relations(profile_slug, kind=WATCHING, active_only=False):
        details = json.loads(relation.details or "{}")
        if details.get("series") != series_id:
            continue
        if not relation.active and details.get(REMOVED):
            continue
        store.set_relation_details(profile_slug, relation.book_id, WATCHING,
                                   {**details, REMOVED: True, SERIES_ENDED: True}, now=now)
        store.deactivate_relation(profile_slug, relation.book_id, WATCHING, now=now)


def _follow_author(store: Store, profile_slug: str, series_id: int, now: datetime) -> None:
    """Ohne Bandliste folgt Beobachten der Autor:in (ADR 45).

    Als gewöhnliches Interesse mit der Angabe ``series``: der erste Durchgang
    sät still an, statt die ganze Backlist zu melden, und „Nicht mehr
    beobachten" nimmt nur dieses Interesse wieder zurück. Eine Autor:in, die
    sie schon hat — oder einmal entfernt hat —, bleibt, wie sie ist.
    """
    authors = [a for _, _, a, _ in store.series_volumes(series_id) if a]
    if not authors:
        return
    mine = {author_key(row.value): row
            for row in store.interests(profile_slug, key=AUTHOR, active_only=False)}
    row = mine.get(author_key(authors[0]))
    if row is None:
        store.put_interest(profile_slug, AUTHOR, authors[0], now=now, series=series_id)
    elif not row.active and json.loads(row.details or "{}").get("series") == series_id:
        store.put_interest(profile_slug, AUTHOR, row.value, now=now, series=series_id)


def maybe_volumes(store: Store, profile_slug: str) -> dict[str, tuple[int, str]]:
    """Autor:in -> (Reihe, Name), wo Beobachten der Autor:in folgt: ihre neuen
    Bücher sind *vielleicht* ein neuer Band (ADR 45)."""
    watched = store.watched_series(profile_slug)
    out: dict[str, tuple[int, str]] = {}
    for row in store.interests(profile_slug, key=AUTHOR):
        series_id = json.loads(row.details or "{}").get("series")
        if series_id in watched and (series := store.series_row(series_id)) is not None:
            out[author_key(row.value)] = (series_id, series.name)
    return out


def add_volumes(
    store: Store,
    profile_slug: str,
    series_id: int,
    found: Iterable[Observation],
    *,
    now: datetime,
) -> int:
    """Was das Fegen einer Reihe fand, auf die Watchlist — wenn sie sie beobachtet.

    Eine Kurzgeschichte bleibt draußen: geprüft wird der Band, wie er als Fund
    geprüft würde, denn erst die Aufnahme macht ihn zum Watchlist-Titel.
    """
    if series_id not in store.watched_series(profile_slug):
        return 0
    known = store.series_known()
    held = _volumes_she_holds(store, profile_slug, known)
    return sum(
        _put_on_watchlist(store, profile_slug, series_id, o.isbn, o.title, o.author, now,
                          cover_url=o.cover_url)
        for o in found
        if o.isbn and not is_short_story(replace(o, match_reason=MatchReason.GENRE_CATEGORY))
        and not _another_edition(known.get(o.isbn) or (series_id, o.series_index), o.isbn, held)
    )


def _volumes_she_holds(
    store: Store, profile_slug: str, known: dict[str, tuple[int, str | None]]
) -> dict[tuple[int, str], set[str]]:
    """(Reihe, Band) -> die ISBNs, unter denen sie den Band schon führt —
    auf der Watchlist, im Regal, gemocht, gleich."""
    isbns = {isbn for isbn in store.books_with_relations(profile_slug) if isbn}
    held: dict[tuple[int, str], set[str]] = {}
    for isbn, (series_id, volume) in known.items():
        if volume and isbn in isbns:
            held.setdefault((series_id, volume), set()).add(isbn)
    return held


def _another_edition(entry, isbn: str, held: dict[tuple[int, str], set[str]]) -> bool:
    """Ein Band ist ein Platz auf der Watchlist, gleich unter welcher Ausgabe:
    *Koma* stand unter der Hörbuch-ISBN der Onleihe und noch einmal unter der
    E-Book-ISBN, die das Fegen bei OverDrive fand (20.11.2026)."""
    if entry is None or not entry[1]:
        return False
    return bool(held.get((entry[0], entry[1]), set()) - {isbn})


def _put_on_watchlist(
    store: Store,
    profile_slug: str,
    series_id: int,
    isbn: str | None,
    title: str,
    author: str | None,
    now: datetime,
    *,
    cover_url: str | None = None,
    revive: bool = False,
) -> bool:
    """Ein Band auf die Watchlist — außer, sie hat schon etwas zu ihm gesagt.

    Das Titelbild bekommt die neue ``book``-Zeile gleich mit, wenn es für den
    Stapel schon geholt wurde: der Name ist die gehashte Adresse, nachgesehen
    wird auf der Platte, geholt nichts (ADR 3). Ohne das stand der Band bis
    zum nächsten Lauf ohne Bild auf der Watchlist (06.10.2026).

    Auch eine stillgelegte Beobachtung ist etwas, das sie gesagt hat: einen
    Band, den sie entfernt oder pausiert hat, setzt das Fegen jedes Laufs nicht
    zurück (Review, 04.10.2026). Nur ``revive`` — sie beobachtet die Reihe
    wieder — holt zurück, was die Reihe selbst entfernt hatte.

    Ohne ISBN — ein Band, den nur Wikidata nennt — sucht ``find_or_create_book``
    über Titel und Autor:in; der Lauf prüft ihn danach wie jeden
    Watchlist-Eintrag ohne ISBN (ADR 45).
    """
    book = store.find_or_create_book(isbn=isbn, title=title, author=author, now=now)
    relations = store.relations_of(profile_slug, book.id)
    if any(r.active for r in relations):
        return False
    watching = next((r for r in relations if r.kind == WATCHING), None)
    if watching is not None:
        details = json.loads(watching.details or "{}")
        ended_by_series = details.get("series") == series_id and details.get(SERIES_ENDED)
        if not (revive and ended_by_series):
            return False
    store.put_relation(profile_slug, book.id, WATCHING, now=now, series=series_id)
    if cover_url and not book.cover_file:
        name = file_name(cover_url)
        if CoverStore(paths.covers_dir()).has(name):
            store.set_cover(book.id, name)
    return True


def sweep(store: Store, profile_slug: str, sources, *, now: datetime) -> int:
    """Jede beobachtete Reihe bei jeder Quelle fegen, unter ihrer Adresse dort.

    Was gefunden wird, kommt in die Zuordnung (Band, Adresse), neue Bände auf
    die Watchlist. Ins Journal kommt es nicht: als Watchlist-Eintrag wird ein
    Band danach wie jeder andere geprüft und beim ersten Mal gemeldet — eine
    Sichtung hier nähme ihm genau diese erste Meldung. Eine Quelle, die
    scheitert, kostet nur sich.
    """
    added = 0
    for series_id in sorted(store.watched_series(profile_slug)):
        row = store.series_row(series_id)
        if row is None:
            continue
        authors = [author for _, _, author, _ in store.series_volumes(series_id) if author]
        author = authors[0] if authors else row.author_key or None
        for source in sources:
            ref = {"overdrive": row.overdrive_ref, "onleihe": row.onleihe_ref}.get(source.name)
            try:
                found = source.by_series(row.name, author, ref)
            except Exception as exc:  # noqa: BLE001 - eine Quelle, nicht der Lauf
                print(f"Reihe {row.name}: {source.name} {type(exc).__name__}", file=sys.stderr)
                continue
            found = [replace(o, series=o.series or row.name) for o in found if o.isbn]
            store.file_series(found)
            added += add_volumes(store, profile_slug, series_id, found, now=now)
    return added


def sweep_wikidata(store: Store, profile_slug: str, wikidata, *, now: datetime) -> int:
    """Die Bandliste jeder beobachteten Reihe, die Wikidata kennt (ADR 45).

    Geholt wird sie im Lauf, nicht beim Klick auf „Reihe beobachten" (ADR 3).
    Nur Bände mit deutschem Titel nennt Wikidata hier; was die Reihe schon
    kennt, wird über den Titel erkannt und nicht doppelt angelegt. Eine
    Nachfrage je beobachteter Reihe und Lauf; ein Ausfall kostet nur die Reihe.
    """
    added = 0
    for series_id in sorted(store.watched_series(profile_slug)):
        row = store.series_row(series_id)
        if row is None or not row.wikidata_ref:
            continue
        try:
            listed = wikidata.volumes(row.wikidata_ref)
        except Exception as exc:  # noqa: BLE001 - eine Reihe, nicht der Lauf
            print(f"Reihe {row.name}: wikidata {type(exc).__name__}", file=sys.stderr)
            continue
        volumes = store.series_volumes(series_id)
        known = {normalize_title(title) for _, title, _, _ in volumes}
        authors = [author for _, _, author, _ in volumes if author]
        if not authors:
            continue  # ohne Autor:in fände der Lauf den Band nicht
        for _, title in listed:
            if normalize_title(title) in known:
                continue
            known.add(normalize_title(title))
            added += _put_on_watchlist(store, profile_slug, series_id, None, title,
                                       authors[0], now)
    return added


@dataclass(frozen=True, slots=True)
class SeriesView:
    """Die Reihe eines Buchs, wie Buch- und Fundseite sie zeigen (#85)."""

    id: int
    label: str
    watched: bool


def view(store: Store, profile_slug: str, isbn: str | None) -> SeriesView | None:
    """„Red Rising Saga · Band 1", und ob sie die Reihe beobachtet."""
    named = store.series_of([isbn]).get(isbn) if isbn else None
    if named is None:
        return None
    return SeriesView(named.id, named.label, named.id in store.watched_series(profile_slug))


@dataclass(frozen=True, slots=True)
class Followed:
    """Eine Reihe, die sie beobachtet, mit ihrem Stand — für die Watchlist."""

    id: int
    name: str
    #: Wie viele Bände es mindestens gibt, und wie viele davon sie hat.
    known: int
    owned: int
    #: Die Nummern, die keine Quelle nennt, obwohl es höhere gibt.
    missing: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class VolumeCount:
    known: int
    owned: int
    missing: tuple[int, ...] = ()


#: Ab hier ist eine Bandangabe eine Jahreszahl oder ein Lesefehler.
MAX_VOLUME = 1000
_VOLUME_RANGE = re.compile(r"(\d+)\s*[–—-]\s*(\d+)")


def _volumes_in(volume: str) -> tuple[str, ...]:
    """„2–3" einer Sammelausgabe sind Band 2 und 3."""
    span = _VOLUME_RANGE.fullmatch(volume.strip())
    if span is None:
        return (volume.strip(),)
    first, last = int(span[1]), int(span[2])
    if not first < last < MAX_VOLUME:
        return (volume.strip(),)
    return tuple(str(n) for n in range(first, last + 1))


def count_volumes(volumes: Mapping[str, str | None], owned: set[str]) -> VolumeCount:
    """Bände zählen, nicht Ausgaben: ISBN -> Bandangabe, und die ISBNs, die sie hat.

    Gibt es Band 6, gibt es auch 1 bis 5, selbst wenn keine Quelle Band 1 nennt.
    Bände ohne Nummer füllen solche Lücken, statt neben ihnen zu zählen.
    """
    numbered: dict[str, bool] = {}
    nameless = nameless_owned = 0
    for isbn, volume in volumes.items():
        if not volume:
            nameless += 1
            nameless_owned += isbn in owned
            continue
        for one in _volumes_in(volume):
            numbered[one] = numbered.get(one, False) or isbn in owned
    whole = {int(v) for v in numbered if v.isdigit() and 0 < int(v) < MAX_VOLUME}
    gaps = [n for n in range(1, max(whole, default=0)) if n not in whole]
    return VolumeCount(
        known=len(numbered) + max(nameless, len(gaps)),
        owned=sum(numbered.values()) + nameless_owned,
        missing=tuple(gaps) if not nameless else (),
    )


def followed(store: Store, profile_slug: str) -> list[Followed]:
    """Die beobachteten Reihen, nach Name.

    Auch die, von denen sie alles hat: die Beobachtung wirkt weiter (ein neuer
    Band kommt auf die Watchlist), war aber unsichtbar, solange sich eine
    Reihe nur über ihre offenen Bände zeigte (29.10.2026).
    """
    ids = store.watched_series(profile_slug)
    if not ids:
        return []
    owned_books = {
        row.book_id for row in store.relations(profile_slug, kind=str(RelationKind.OWNED))
    }
    book_of = store.books_with_relations(profile_slug)
    volume_of = store.series_known()
    out = []
    for series_id in ids:
        row = store.series_row(series_id)
        # Nur, was in dieser Reihe gilt: was sie von Hand umgehängt hat, führt
        # die alte Reihe noch, mit der Bandnummer der neuen.
        isbns = [isbn for isbn, *_ in store.series_volumes(series_id)
                 if volume_of[isbn][0] == series_id]
        count = count_volumes(
            {isbn: volume_of[isbn][1] for isbn in isbns},
            {isbn for isbn in isbns if book_of.get(isbn) in owned_books},
        )
        out.append(Followed(series_id, row.name if row is not None else "Reihe",
                            count.known, count.owned, count.missing))
    return sorted(out, key=lambda f: f.name.casefold())
