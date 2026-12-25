"""Die Watchlist kennt zu jedem Buch auch seine Hörbücher (ADR 46, #123)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import onleihe_fixture, overdrive_fixture
from ebook_watchlist import paths
from ebook_watchlist.config import WatchlistEntry, load_settings
from ebook_watchlist.diff import compare
from ebook_watchlist.digest import SECTION_LIBRARY, build_digest
from ebook_watchlist.models import (
    Availability,
    DeltaKind,
    LinkOutcome,
    MatchReason,
    Medium,
    Observation,
    Recording,
)
from ebook_watchlist.relations import RelationKind
from ebook_watchlist.sources import base
from ebook_watchlist.sources.base import LibrarySource, RunContext
from ebook_watchlist.sources.onleihe.source import OnleiheSource
from ebook_watchlist.sources.overdrive.source import OverdriveSource
from ebook_watchlist.sources.recording import plain_title
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app, home, watchlist

NOW = datetime(2026, 12, 25, 23, 0)
KOMA = WatchlistEntry(title="Koma", author="Jo Nesbø")
UNABRIDGED, ABRIDGED = "https://lib.invalid/audio-1", "https://lib.invalid/audio-2"


# --- Zusätze im Titel ------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "plain"),
    [
        ("Schöne falsche Welt (ungekürzt)", "Schöne falsche Welt"),
        ("Dunkelste Nacht - Band 1 (Ungekürzte Lesung)", "Dunkelste Nacht - Band 1"),
        ("Koma - gekürzte Fassung", "Koma"),
        ("Krabat--Das Hörspiel", "Krabat"),
        ("Die Pest (Hörspiel)", "Die Pest"),
        ("Koma", "Koma"),
        # Was nur aus dem Zusatz besteht, bleibt stehen.
        ("Das Hörspiel", "Das Hörspiel"),
    ],
)
def test_the_recording_does_not_belong_to_the_title(title: str, plain: str) -> None:
    assert plain_title(title) == plain


# --- die Quellen -----------------------------------------------------------------


class Scripted:
    def __init__(self, *pages: str) -> None:
        self.pages, self.requests = list(pages), []

    def get(self, url: str, params: dict | None = None) -> str:
        self.requests.append((url, params))
        return self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]


def test_the_onleihe_finds_audiobooks_in_its_ordinary_search() -> None:
    client = Scripted(onleihe_fixture("search-hits.html"))
    onleihe = OnleiheSource(client=client)  # type: ignore[arg-type]

    found = onleihe.find_audiobooks(
        WatchlistEntry(title="Die sieben Schwestern", author="Lucinda Riley"))

    assert found
    assert all(url.startswith("https://voebb.onleihe.de/") for url in found)
    assert len(client.requests) == 1


def overdrive_hits(*changes: dict) -> str:
    title = json.loads(overdrive_fixture("title.json"))
    return json.dumps({"items": [{**title, **c} for c in changes]})


def test_overdrive_is_asked_for_audiobooks_and_every_recording_counts() -> None:
    """Ungekürzt, gekürzt und Hörspiel tragen denselben Titel. Die Zuordnung
    eines Buchs kann sie nicht unterscheiden — hier zählen alle."""
    audio = {"type": {"id": "audiobook"}, "firstCreatorName": "Jo Nesbø"}
    client = Scripted(overdrive_hits(
        {**audio, "id": "1", "title": "Koma", "edition": "Unabridged"},
        {**audio, "id": "2", "title": "Koma (gekürzt)", "edition": "Abridged"},
        {**audio, "id": "3", "title": "Schneemann", "edition": "Unabridged"},
        {**audio, "id": "4", "title": "Koma", "firstCreatorName": "Robin Cook"},
    ))
    overdrive = OverdriveSource(client=client)  # type: ignore[arg-type]

    found = overdrive.find_audiobooks(KOMA)

    assert [url.rsplit("/", 1)[-1] for url in found or []] == ["1", "2"]
    (_, params), = client.requests
    assert "audiobook" in params.values() and "ebook-epub-adobe" not in params.values()


# --- der Lauf --------------------------------------------------------------------


class Library(LibrarySource):
    """Eine Bibliothek mit einem Buch und seinen Hörbüchern."""

    name = "onleihe"

    def __init__(self, audiobooks: list[str], *, book_is_audio: bool = False) -> None:
        self.audiobooks, self.book_is_audio, self.searched = audiobooks, book_is_audio, []

    def linked_entry(self, entry, context):
        return super().linked_entry(
            replace(entry, resolved_links={self.name: "https://lib.invalid/book"}), context)

    def find_audiobooks(self, entry):
        self.searched.append(entry.title)
        return self.audiobooks

    def check(self, entry):
        url = entry.resolved_links[self.name]
        audio = "audio" in url or self.book_is_audio
        return Observation(
            source=self.name, source_item_id=f"{entry.title} {url[-6:]}",
            title=entry.title, author=entry.author,
            match_reason=MatchReason.WATCHLIST, url=url, availability=Availability.AVAILABLE,
            medium=Medium.AUDIOBOOK if audio else Medium.BOOK,
        )


def context(store: Store, now: datetime = NOW) -> RunContext:
    return RunContext(profile_slug="test", store=store, now=now)


def test_the_watchlist_checks_the_book_and_each_of_its_audiobooks(store: Store) -> None:
    library = Library([UNABRIDGED, ABRIDGED])

    seen = library.watch([KOMA], context(store))

    assert [o.medium for o in seen] == [Medium.BOOK, Medium.AUDIOBOOK, Medium.AUDIOBOOK]
    assert len({o.book_id for o in seen}) == 1 and seen[0].book_id is not None


def test_audiobooks_are_searched_once_and_then_remembered(store: Store) -> None:
    """Gefunden: erst nach einem Monat wieder, falls eine Fassung dazukam.
    Nicht gefunden: nach einer Woche, wie beim Buch."""
    library, nothing = Library([UNABRIDGED]), Library([])
    library.watch([KOMA], context(store))
    assert len(library.watch([KOMA], context(store, NOW + timedelta(days=8)))) == 2
    assert library.searched == ["Koma"]
    library.watch([KOMA], context(store, NOW + timedelta(days=31)))
    assert library.searched == ["Koma", "Koma"]

    other = WatchlistEntry(title="Leopard", author="Jo Nesbø")
    for days in (0, 1, 8):
        nothing.watch([other], context(store, NOW + timedelta(days=days)))
    assert nothing.searched == ["Leopard", "Leopard"]


def test_a_run_searches_audiobooks_for_only_so_many_books(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """43 Bücher bei zwei Bibliotheken wären auf einen Schlag 86 Anfragen."""
    monkeypatch.setattr(base, "AUDIOBOOK_SEARCHES", 2)
    library = Library([UNABRIDGED])
    books = [WatchlistEntry(title=f"Buch {n}", author="Wer") for n in range(5)]

    seen = library.watch(books, context(store))
    library.watch(books, context(store))

    assert len(seen) == 5 + 2
    assert library.searched == ["Buch 0", "Buch 1", "Buch 2", "Buch 3"]


def test_an_audiobook_linked_as_the_book_moves_to_the_audiobooks(store: Store) -> None:
    """*Koma* war bei der Onleihe als Buch zugeordnet, ist dort aber ein Hörbuch.
    Die Zuordnung wandert, und das Buch wird neu gesucht."""
    run = context(store)
    book_id = run.book_for(KOMA)
    store.put_book_source(book_id, "onleihe", outcome=str(LinkOutcome.LINKED),
                          url="https://lib.invalid/book", resolved_at=NOW)

    Library([], book_is_audio=True).watch([KOMA], run)

    assert store.get_book_source(book_id, "onleihe") is None
    links = store.audiobook_links(book_id, "onleihe")
    assert links is not None and links.urls == ("https://lib.invalid/book",)


# --- was gemeldet wird -----------------------------------------------------------


def audio(**changes) -> Observation:
    return replace(Observation(
        source="onleihe", source_item_id="a1", title="Koma", author="Jo Nesbø",
        match_reason=MatchReason.WATCHLIST, medium=Medium.AUDIOBOOK, url=UNABRIDGED,
        availability=Availability.AVAILABLE, isbn="9783844908190"), **changes)


def test_a_lent_audiobook_is_no_news() -> None:
    """Sonst stünden im ersten Lauf Dutzende verliehene Hörbücher im Bericht."""
    assert compare(audio(availability=Availability.UNAVAILABLE), None) == []


def test_a_free_audiobook_is_reported_as_one() -> None:
    first, = compare(audio(recording=Recording.ABRIDGED), None)
    back, = compare(audio(), audio(availability=Availability.UNAVAILABLE, reservation_count=2))
    assert (first.kind, back.kind) == (DeltaKind.FIRST_SEEN, DeltaKind.BECAME_AVAILABLE)

    digest = build_digest(profile_name="x", generated_at=NOW, since=None,
                          deltas=[first, back], failures=[])

    section, = digest.sections
    assert section.title == SECTION_LIBRARY
    assert [e.detail for e in section.entries] == [
        "Hörbuch, gekürzt: jetzt verfügbar",
        "Hörbuch, Fassung unbekannt: jetzt verfügbar (zuvor 2 Vormerkungen)",
    ]


# --- was die Seiten zeigen -------------------------------------------------------


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


def koma(db: Store, *found: Observation) -> int:
    """*Koma* auf der Watchlist: das Buch verliehen, dazu die Hörbücher."""
    slug = load_settings().slug
    book = db.find_or_create_book(isbn="9783843706278", title="Koma", author="Jo Nesbø", now=NOW)
    db.put_relation(slug, book.id, str(RelationKind.WATCHING), now=NOW)
    lent = audio(source_item_id="b1", medium=Medium.BOOK, isbn="9783843706278", url="https://b",
                 availability=Availability.UNAVAILABLE)
    db.append(db.start_run(slug, "cli", NOW), slug,
              [replace(o, book_id=book.id, observed_at=NOW) for o in (lent, *found)], NOW)
    db.put_audiobooks(book.id, "onleihe", [o.url for o in found if o.url], NOW)
    return book.id


def row(db: Store, title: str = "Koma") -> watchlist.Entry:
    return next(e for e in watchlist.entries(db, load_settings()) if e.title == title)


def test_the_row_offers_the_audiobook_beside_the_book(client: TestClient, db: Store) -> None:
    koma(db, audio(recording=Recording.UNABRIDGED))

    entry = row(db)
    body = client.get("/watchlist").text

    # Das Buch bleibt verliehen: ein Hörbuch sagt nichts über das Buch.
    assert entry.availability == "verliehen" and not entry.borrowable
    offer, = entry.audiobooks
    assert (offer.label, offer.availability, offer.free) == (
        "Hörbuch, ungekürzt", "ausleihbar", True)
    assert "Hörbuch, ungekürzt" in body


def test_free_audiobooks_come_first_and_twins_are_named_once(db: Store) -> None:
    koma(db, audio(availability=Availability.UNAVAILABLE),
         audio(source_item_id="a2", url=ABRIDGED, recording=Recording.DRAMA),
         audio(source_item_id="a3", url="https://lib.invalid/audio-3",
               availability=Availability.UNAVAILABLE))

    entry = row(db)

    assert [(o.label, o.availability) for o in entry.audiobooks] == [
        ("Hörspiel", "ausleihbar"), ("Hörbuch, Fassung unbekannt", "verliehen")]


def test_a_free_audiobook_is_something_to_have_now(db: Store) -> None:
    koma(db, audio())

    assert [e.title for e in home.build(db, load_settings(), now=NOW).offers] == ["Koma"]


def test_an_audiobook_leaves_the_books_blurb_alone(db: Store) -> None:
    book_id = koma(db, audio(blurb="Gelesen von Achim Buch. " * 20))

    book = db.book(book_id)
    assert book is not None and book.blurb is None


def test_the_work_page_names_book_and_audiobook(client: TestClient, db: Store) -> None:
    koma(db, audio(recording=Recording.ABRIDGED))

    for isbn in ("9783843706278", "9783844908190"):
        body = client.get(f"/work/{isbn}").text
        assert "Ausgaben und Quellen" in body
        assert "Hörbuch, gekürzt" in body
        assert "9783843706278" in body and "9783844908190" in body


def test_the_head_has_one_card_per_medium(client: TestClient, db: Store) -> None:
    """Was es ist, trägt die Karte; wo es das gibt, die Zeile darin."""
    book_id = koma(db, audio(recording=Recording.ABRIDGED))
    db.put_book_source(book_id, "onleihe", outcome="linked", url="https://b",
                       resolved_at=NOW, reason="")

    head = client.get("/work/9783843706278").text.split("data-editions", 1)[0]
    book, audiobook = head.split('data-medium="Buch"', 1)[1].split('data-medium="Hörbuch"', 1)

    assert "gekürzt" not in book
    assert "gekürzt" in audiobook and "ausleihbar" in audiobook


def test_without_an_audiobook_the_head_has_one_card(client: TestClient, db: Store) -> None:
    koma(db)

    assert 'data-medium="Hörbuch"' not in client.get("/work/9783843706278").text


def test_both_libraries_with_the_same_recording_are_kept(db: Store) -> None:
    book_id = koma(db, audio())
    twin = audio(source="overdrive", source_item_id="o1", url="https://od.invalid/1")
    slug = load_settings().slug
    db.append(db.start_run(slug, "cli", NOW), slug,
              [replace(twin, book_id=book_id, observed_at=NOW)], NOW)
    db.put_audiobooks(book_id, "overdrive", ["https://od.invalid/1"], NOW)

    assert len({o.display for o in row(db).audiobooks}) == 2


def test_an_audiobook_belongs_to_the_work_of_its_book(db: Store) -> None:
    """Die DNB nennt den Originaltitel beim Buch, beim Hörbuch nicht. Über den
    Titel allein wären es zwei Werke mit zwei Seiten."""
    from ebook_watchlist.dnb import Record

    db.save_dnb("9783843706278", Record(title="Koma", author="Nesbø, Jo",
                                        original_title="Politi"), NOW)
    koma(db, audio(title="Koma (ungekürzt)"))
    db.save_dnb("9783844908190", Record(title="Koma", author="Nesbø, Jo",
                                        original_title="Koma"), NOW)

    assert db.work_siblings(["9783843706278"])["9783843706278"] == {
        "9783843706278", "9783844908190"}


def test_renaming_a_book_forgets_its_audiobooks(db: Store) -> None:
    book_id = koma(db, audio())

    db.rename_book(book_id, title="Leopard")

    assert db.audiobook_links(book_id, "onleihe") is None
    entry = row(db, "Leopard")
    assert entry.audiobooks == ()
