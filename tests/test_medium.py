"""Buch oder Hörbuch, und in welcher Fassung (ADR 46, #123)."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from conftest import onleihe_fixture, overdrive_fixture
from ebook_watchlist.models import MatchReason, Medium, Observation, Recording
from ebook_watchlist.sources.onleihe import parse as onleihe
from ebook_watchlist.sources.overdrive import parse as overdrive
from ebook_watchlist.sources.recording import recording_of
from ebook_watchlist.store import Store

NOW = datetime(2026, 12, 25, 22, 0)


# --- die Fassung -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (("Todesboot - Ein Fall für Molly Bleck, Band 3 (ungekürzt)",), Recording.UNABRIDGED),
        (("Schöne falsche Welt", "Ungekürzte Lesung"), Recording.UNABRIDGED),
        (("Koma", "Gekürzte Lesung"), Recording.ABRIDGED),
        (("Krabat--Das Hörspiel",), Recording.DRAMA),
        (("Die Pest (Hörspiel)", "Unabridged"), Recording.DRAMA),
        (("Der Hausmann", "Unabridged"), Recording.UNABRIDGED),
        (("Bambi", "Abridged"), Recording.ABRIDGED),
        # Schweigt die Quelle, wird nichts behauptet.
        (("Koma", None), None),
        ((), None),
    ],
)
def test_the_recording_is_read_from_what_the_source_says(texts, expected) -> None:
    """Ein Hörspiel geht vor: OverDrive nennt auch Hörspiele „Unabridged“."""
    assert recording_of(*texts) is expected


# --- die Quellen -----------------------------------------------------------------


def test_the_onleihe_names_the_medium_on_the_detail_page() -> None:
    """Das Hörbuch von *Koma*: „Format: eAudio Stream“, zur Fassung kein Wort."""
    audio = onleihe.parse_detail(onleihe_fixture("detail-audiobook.html"))
    book = onleihe.parse_detail(onleihe_fixture("detail-available.html"))

    assert (audio.title, audio.isbn) == ("Koma", "9783844908190")
    assert (audio.medium, audio.recording) == (Medium.AUDIOBOOK, None)
    assert (book.medium, book.recording) == (Medium.BOOK, None)


def title(**changes) -> dict:
    return {**json.loads(overdrive_fixture("title.json")), **changes}


def test_overdrive_names_medium_and_recording() -> None:
    audio = overdrive.parse_title(title(type={"id": "audiobook"}, edition="Unabridged"))
    drama = overdrive.parse_title(
        title(type={"id": "audiobook"}, edition="Unabridged", title="Krabat--Das Hörspiel"))
    book = overdrive.parse_title(title())

    assert (audio.medium, audio.recording) == (Medium.AUDIOBOOK, Recording.UNABRIDGED)
    assert drama.recording is Recording.DRAMA
    # Ein E-Book hat keine Fassung, was immer unter „edition“ steht.
    assert (book.medium, book.recording) == (Medium.BOOK, None)


# --- der Speicher ----------------------------------------------------------------


def seen(book_id: int | None, isbn: str, medium: Medium, recording=None) -> Observation:
    return Observation(source="onleihe", source_item_id=isbn[-6:], title="Koma",
                       author="Jo Nesbø", match_reason=MatchReason.WATCHLIST, isbn=isbn,
                       book_id=book_id, medium=medium, recording=recording)


def test_medium_and_recording_survive_the_snapshot(store: Store) -> None:
    found = [seen(None, "9783844908190", Medium.AUDIOBOOK, Recording.ABRIDGED),
             seen(None, "9783843706278", Medium.BOOK)]
    store.append(store.start_run("test", "cli", NOW), "test", found, NOW)

    latest = store.latest_observations("test", [o.key for o in found])

    assert {(o.isbn, o.medium, o.recording) for o in latest.values()} == {
        ("9783844908190", Medium.AUDIOBOOK, Recording.ABRIDGED),
        ("9783843706278", Medium.BOOK, None),
    }


def test_an_audiobook_never_gives_the_book_its_isbn(store: Store) -> None:
    """*Koma* trug die ISBN des Hörbuchs, und das Fegen der Reihe hielt das
    E-Book für ein neues Buch (20.11.2026)."""
    book = store.find_or_create_book(isbn=None, title="Koma", author="Jo Nesbø", now=NOW)

    store.learn_isbns([seen(book.id, "9783844908190", Medium.AUDIOBOOK),
                       seen(book.id, "9783843706278", Medium.BOOK)])

    row = store.book(book.id)
    assert row is not None and row.isbn == "9783843706278"
