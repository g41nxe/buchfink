"""„Auch als Hörbuch“ und „Auch als Buch“ (ADR 46, #123, Schritt 5).

Ein Buch, das sie in einem Medium hat, und das im anderen gerade ausleihbar
ist: ein eigener Abschnitt, weder Watchlist noch Stapel.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ebook_watchlist import configuration, paths, transfer
from ebook_watchlist.config import WatchlistEntry, load_settings
from ebook_watchlist.diff import compute_deltas
from ebook_watchlist.http import RateLimited
from ebook_watchlist.matching import Candidate, Query, match
from ebook_watchlist.models import Availability, MatchReason, Medium, Observation, Recording
from ebook_watchlist.relations import ConfigurationError, RelationKind, check_details, media_of
from ebook_watchlist.sources import base
from ebook_watchlist.sources.base import LibrarySource, RunContext
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app, other_medium, watchlist

NOW = datetime.now().replace(microsecond=0)
BOOK, AUDIO = Medium.BOOK, Medium.AUDIOBOOK


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


def slug() -> str:
    return load_settings().slug


def owned(db: Store, title: str = "Koma", *media: Medium, free: bool = True,
          when: datetime = NOW, liked: bool = False) -> int:
    """Ein Buch im Besitz, dessen anderes Medium eine Bibliothek führt."""
    media = media or (BOOK,)
    book = db.find_or_create_book(isbn=None, title=title, author="Jo Nesbø", now=NOW)
    db.put_owned(slug(), book.id, media, now=NOW)
    if liked:
        db.put_relation(slug(), book.id, str(RelationKind.LIKED), now=NOW)
    url = f"https://lib.invalid/media/{book.id}77"
    audio = media == (BOOK,)
    # Mit einem Ende: ohne fertigen Lauf erklärt sich die Startseite nur.
    run_id = db.start_run(slug(), "cli", when)
    db.finish_run(run_id, status="ok", delta_count=0, finished_at=when)
    db.append(run_id, slug(), [Observation(
        source="onleihe", source_item_id=f"{book.id}77", title=title, author="Jo Nesbø",
        match_reason=MatchReason.OWNED, book_id=book.id, url=url, observed_at=when,
        availability=Availability.AVAILABLE if free else Availability.UNAVAILABLE,
        medium=AUDIO if audio else BOOK, recording=Recording.UNABRIDGED if audio else None)], when)
    if audio:
        db.put_audiobooks(book.id, "onleihe", [url], when)
    return book.id


def titles(db: Store) -> list[str]:
    return [offer.title for offer in other_medium.offers(db, load_settings(), now=NOW)]


def relation(db: Store, book_id: int):
    return next(r for r in db.relations_of(slug(), book_id) if r.kind == str(RelationKind.OWNED))


# --- was angeboten wird -------------------------------------------------------------


def test_both_directions_are_offered(db: Store) -> None:
    owned(db, "Als Buch da")
    owned(db, "Als Hörbuch da", AUDIO)

    found = {o.title: o.medium for o in other_medium.offers(db, load_settings(), now=NOW)}

    assert found == {"Als Buch da": AUDIO, "Als Hörbuch da": BOOK}


def test_only_what_can_be_borrowed_right_now(db: Store) -> None:
    owned(db, "Frei")
    owned(db, "Verliehen", free=False)
    owned(db, "Lange nicht nachgesehen", when=NOW - timedelta(days=5))
    owned(db, "Hat beides", BOOK, AUDIO)

    assert titles(db) == ["Frei"]


def test_liked_comes_first_and_disliked_not_at_all(db: Store) -> None:
    owned(db, "Aaa")
    owned(db, "Zzz", liked=True)
    db.put_relation(slug(), owned(db, "Doof"), str(RelationKind.DISLIKED), now=NOW)
    db.put_relation(slug(), owned(db, "Raus"), str(RelationKind.DISMISSED), now=NOW)

    assert titles(db) == ["Zzz", "Aaa"]
    asked = {e.title for e in configuration.load(db, load_settings()).owned.values()}
    assert asked == {"Zzz", "Aaa"}


def test_the_start_page_shows_three_and_the_way_to_all(client: TestClient, db: Store) -> None:
    for n in range(4):
        owned(db, f"Buch {n}")

    home = client.get("/").text
    everything = client.get("/owned/other").text

    assert "Auch als Hörbuch" in home and home.count("data-other-medium") == 3
    assert 'href="/owned/other"' in home
    assert everything.count("data-other-medium") == 4


@pytest.mark.parametrize(("has", "heading", "icon"), [
    (BOOK, "Auch als Hörbuch", "ic-audio"), (AUDIO, "Auch als Buch", "ic-book")])
def test_the_section_wears_the_sign_of_its_medium(
    client: TestClient, db: Store, has: Medium, heading: str, icon: str
) -> None:
    owned(db, "Koma", has)

    body = " ".join(client.get("/").text.split())

    assert f'<use href="#{icon}"/></svg> {heading}' in body


def test_without_an_offer_there_is_no_section(client: TestClient, db: Store) -> None:
    owned(db, free=False)

    assert "Auch als" not in client.get("/").text


# --- was sie dazu sagt --------------------------------------------------------------


def answer(client: TestClient, book_id: int, kind: str, back: str = "/") -> str:
    reply = client.post(f"/owned/{book_id}/other", data={"kind": kind, "back": back})
    assert reply.status_code == 200, reply.text
    return reply.text


def test_no_interest_closes_only_the_other_medium(client: TestClient, db: Store) -> None:
    book_id = owned(db, liked=True)

    body = answer(client, book_id, "dismissed")

    assert titles(db) == []
    kinds = {r.kind for r in db.relations_of(slug(), book_id) if r.active}
    assert kinds == {"owned", "liked"}
    assert media_of(relation(db, book_id)) == (BOOK,)
    assert "Rückgängig" in body


def test_having_it_too_makes_it_both(client: TestClient, db: Store) -> None:
    book_id = owned(db)

    answer(client, book_id, "owned")

    assert media_of(relation(db, book_id)) == (BOOK, AUDIO)


def test_watching_puts_the_other_medium_on_the_watchlist(client: TestClient, db: Store) -> None:
    book_id = owned(db)

    answer(client, book_id, "watching")

    assert titles(db) == []
    entry, = [e for e in watchlist.entries(db, load_settings()) if e.book_id == book_id]
    assert entry.medium is AUDIO and entry.to_have_now and not entry.sources
    row = client.get("/watchlist").text
    assert "das Buch hast du" in row
    # Der Lauf fragt nur nach dem Hörbuch, und jetzt als Watchlist-Titel.
    configured = configuration.load(db, load_settings())
    assert [e.medium for e in configured.watchlist if e.title == "Koma"] == [AUDIO]
    assert book_id not in configured.owned


@pytest.mark.parametrize("kind", ["owned", "dismissed", "watching"])
def test_every_answer_can_be_taken_back(client: TestClient, db: Store, kind: str) -> None:
    book_id = owned(db)
    answer(client, book_id, kind)

    client.post(f"/owned/{book_id}/other", data={
        "kind": "undo", "was": "", "medium": "audiobook", "back": "/"})

    assert titles(db) == ["Koma"] and media_of(relation(db, book_id)) == (BOOK,)


def test_the_watchlist_row_finishes_only_its_medium(client: TestClient, db: Store) -> None:
    book_id = owned(db)
    answer(client, book_id, "watching")

    body = answer(client, book_id, "owned", back="/watchlist")

    assert media_of(relation(db, book_id)) == (BOOK, AUDIO)
    assert 'name="was" value="watching"' in body
    client.post(f"/owned/{book_id}/other", data={
        "kind": "undo", "was": "watching", "medium": "audiobook", "back": "/watchlist"})
    assert [e.medium for e in watchlist.entries(db, load_settings()) if e.book_id == book_id] \
        == [AUDIO]
    assert media_of(relation(db, book_id)) == (BOOK,)


def test_not_there_is_kept_for_the_medium_she_watches(client: TestClient, db: Store) -> None:
    """„stimmt so“ landete an einem Beobachten, das es nicht gab."""
    book_id = owned(db, "Koma", AUDIO)
    db.put_book_source(book_id, "onleihe", outcome="not_found", url=None,
                       resolved_at=NOW, reason="")
    answer(client, book_id, "watching")

    def entry() -> watchlist.Entry:
        return next(e for e in watchlist.entries(db, load_settings()) if e.book_id == book_id)

    assert entry().missing and not entry().missing_known
    client.post(f"/watchlist/{book_id}/missing", data={"title": "Koma"})

    assert entry().missing_known and entry().medium is BOOK
    assert {r.kind for r in db.relations_of(slug(), book_id)} == {"owned"}


def test_the_book_page_names_the_answer_and_takes_it_back(client: TestClient, db: Store) -> None:
    book_id = owned(db)
    answer(client, book_id, "dismissed")

    assert "Hörbuch: kein Interesse" in client.get(f"/book/{book_id}").text
    answer(client, book_id, "removed", back=f"/book/{book_id}")
    assert "kein Interesse" not in client.get(f"/book/{book_id}").text
    assert titles(db) == ["Koma"]


def test_a_book_she_does_not_have_has_no_other_medium(client: TestClient, db: Store) -> None:
    book = db.find_or_create_book(isbn=None, title="Fremd", author=None, now=NOW)
    for book_id in (book.id, 9999):
        assert client.post(f"/owned/{book_id}/other", data={"kind": "owned"}).status_code == 404
    assert client.post(f"/owned/{owned(db)}/other", data={"kind": "mag"}).status_code == 400


def test_a_new_answer_about_the_medium_forgets_the_old_one(db: Store) -> None:
    """„Kein Interesse am Hörbuch“ gilt nicht für das Buch, wenn sie später sagt,
    sie habe nur das Hörbuch."""
    book_id = owned(db)
    db.answer_other_medium(slug(), book_id, "dismissed", now=NOW)
    db.put_owned(slug(), book_id, (AUDIO,), now=NOW)

    assert "other" not in (relation(db, book_id).details or "")


def test_the_export_keeps_the_answer(db: Store) -> None:
    book_id = owned(db)
    db.answer_other_medium(slug(), book_id, "dismissed", now=NOW)

    row, = [r for r in transfer.export(db, load_settings())["owned"] if r["title"] == "Koma"]

    assert row["other"] == "dismissed"
    with pytest.raises(ConfigurationError):
        check_details("owned", {"other": "vielleicht"})


# --- der Lauf -----------------------------------------------------------------------


class Library(LibrarySource):
    name = "onleihe"

    def __init__(self, *, throttled_after: int | None = None) -> None:
        self.searched: list[str] = []
        self.checked: list[str] = []
        self.throttled_after = throttled_after

    def find_audiobooks(self, entry):
        self.searched.append(entry.title)
        return [f"https://lib.invalid/audio/{entry.title}"]

    def check(self, entry):
        if self.throttled_after is not None and len(self.checked) >= self.throttled_after:
            raise RateLimited("zu viel")
        self.checked.append(entry.title)
        url = entry.resolved_links[self.name]
        return Observation(
            source=self.name, source_item_id=url, title=entry.title, author=entry.author,
            match_reason=MatchReason.WATCHLIST, url=url, availability=Availability.AVAILABLE,
            medium=AUDIO if "audio" in url else BOOK)

    def probe(self) -> None: ...


def run(db: Store, library: Library, *names: str, medium: Medium = AUDIO,
        **changes) -> list[Observation]:
    entries = {}
    for title in names:
        book = db.find_or_create_book(isbn=None, title=title, author="Wer", now=NOW)
        entries[book.id] = WatchlistEntry(title=title, author="Wer", medium=medium)
    context = RunContext(profile_slug=slug(), store=db, now=NOW, owned=entries, **changes)
    return library.collect(replace(load_settings(), reference_authors=[], extended_authors=[],
                                   genre_categories=[]), [], context)


def test_owned_books_are_looked_up_quietly(db: Store) -> None:
    library = Library()

    found = run(db, library, "Eins", "Zwei")

    assert [(o.title, o.match_reason) for o in found] == [
        ("Eins", MatchReason.OWNED), ("Zwei", MatchReason.OWNED)]
    assert all(o.book_id for o in found)
    # Es ist keine Nachricht: der Abschnitt zeigt es, der Tagesbericht nicht.
    assert compute_deltas(found, {}, load_settings()) == []


def test_only_so_many_are_asked_and_the_longest_unseen_first(
    db: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Je Buch eine Suche und ein Abruf.
    monkeypatch.setattr(base, "OWNED_CHECKS", 4)
    names = ("Eins", "Zwei", "Drei")
    first = Library()
    db.append(db.start_run(slug(), "cli", NOW), slug(), run(db, first, *names), NOW)
    second = Library()
    run(db, second, *names)

    assert first.checked == ["Eins", "Zwei"]
    assert second.checked[0] == "Drei"


def test_failing_requests_count_too(db: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """Baut die Bibliothek um, darf nicht jeder Lauf alle Bücher durchfragen."""
    monkeypatch.setattr(base, "OWNED_CHECKS", 2)

    class Broken(Library):
        def find_audiobooks(self, entry):
            self.searched.append(entry.title)
            raise ValueError("umgebaut")

    library = Broken()

    assert run(db, library, "Eins", "Zwei", "Drei", "Vier") == []
    assert len(library.searched) == 2


def test_audiobooks_just_found_count_as_well(
    db: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eine Suche, die zwei Fassungen findet, kostet drei Anfragen, nicht eine."""
    monkeypatch.setattr(base, "OWNED_CHECKS", 3)

    class Generous(Library):
        def find_audiobooks(self, entry):
            self.searched.append(entry.title)
            return [f"https://lib.invalid/audio/{entry.title}/{n}" for n in (1, 2)]

    library = Generous()
    run(db, library, "Eins", "Zwei", "Drei")

    assert library.searched == ["Eins"] and len(library.checked) == 2


def test_an_unsure_match_asks_nobody(db: Store) -> None:
    """Der Tagesbericht fragte sonst nach einem Buch, das auf keiner Liste steht."""

    class Unsure(Library):
        def resolve(self, entry):
            return match(Query(title=entry.title, author="Jo Nesbø"), [
                Candidate(title=entry.title, author=None, payload="https://lib.invalid/1"),
                Candidate(title=entry.title, author=None, payload="https://lib.invalid/2")])

    entry = WatchlistEntry(title="Koma", author="Jo Nesbø", medium=BOOK)
    book = db.find_or_create_book(isbn=None, title="Koma", author="Jo Nesbø", now=NOW)
    quiet = RunContext(profile_slug=slug(), store=db, now=NOW, owned={book.id: entry})
    assert Unsure().watch_owned(quiet) == [] and quiet.attention == []

    # Gegenprobe: von der Watchlist gefragt, ist derselbe Treffer eine Frage.
    db.put_book_source(book.id, "onleihe", outcome="not_found", url=None,
                       resolved_at=NOW - timedelta(days=30), reason="")
    asked = RunContext(profile_slug=slug(), store=db, now=NOW)
    Unsure().watch([entry], asked)
    assert [a.entry_title for a in asked.attention] == ["Koma"]


def test_the_watchlist_does_not_use_up_their_searches(
    db: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lauf 429: die Watchlist war noch nicht durch und nahm alle fünfzehn
    Suchen, für die Bücher im Besitz blieb keine."""
    monkeypatch.setattr(base, "AUDIOBOOK_SEARCHES", 2)
    library = Library()
    book = db.find_or_create_book(isbn=None, title="Besitz", author="Wer", now=NOW)
    context = RunContext(profile_slug=slug(), store=db, now=NOW, owned={
        book.id: WatchlistEntry(title="Besitz", author="Wer", medium=AUDIO)})
    entries = [WatchlistEntry(title=f"Liste {n}", author="Wer", medium=AUDIO) for n in range(4)]

    library.watch(entries, context)
    found = library.watch_owned(context)

    assert library.searched == ["Liste 0", "Liste 1", "Besitz"]
    assert [o.title for o in found] == ["Besitz"]


def test_the_narrow_run_leaves_them_alone(db: Store) -> None:
    library = Library()

    assert run(db, library, "Eins", only_watchlist=True) == [] and library.searched == []


def test_being_throttled_keeps_what_was_found(db: Store) -> None:
    """Eine Zugabe darf die Watchlist dieser Bibliothek nicht mitreißen."""
    found = run(db, Library(throttled_after=1), "Eins", "Zwei")

    assert [o.title for o in found] == ["Eins"]


def test_a_medium_is_asked_for_alone(db: Store) -> None:
    library = Library()
    entry = WatchlistEntry(title="Eins", author="Wer", medium=AUDIO,
                           resolved_links={"onleihe": "https://lib.invalid/book"})
    context = RunContext(profile_slug=slug(), store=db, now=NOW)

    assert [o.medium for o in library.watch([entry], context)] == [AUDIO]
    assert [o.medium for o in library.watch([replace(entry, medium=BOOK)], context)] == [BOOK]
