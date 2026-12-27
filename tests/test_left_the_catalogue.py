"""Ein Titel verlässt den Katalog: vergessen, neu suchen, nichts Altes behaupten.

*Auslöschung* und *Eifersucht* gab es in der Onleihe nicht mehr; statt einer 404
kam eine fast leere Seite, und jeder Lauf rief die alte Adresse wieder auf
(27.12.2026). Für jede Quelle gleich, denn alle merkten sich die Adresse.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from ebook_watchlist import paths
from ebook_watchlist.config import WatchlistEntry, load_settings
from ebook_watchlist.http import HttpClient, NotFound
from ebook_watchlist.models import Availability, MatchReason, Medium, Observation
from ebook_watchlist.relations import RelationKind
from ebook_watchlist.sources.base import RunContext, SourceStructureError
from ebook_watchlist.sources.beam.source import BeamSource
from ebook_watchlist.sources.onleihe import parse
from ebook_watchlist.sources.onleihe.source import OnleiheSource
from ebook_watchlist.sources.overdrive.source import OverdriveSource
from ebook_watchlist.store import Store
from ebook_watchlist.web import book, watchlist

NOW = datetime(2026, 12, 27, 18, 0)
FIXTURES = Path(__file__).parent / "fixtures" / "onleihe"
#: Der Kern der Seite, wie die Onleihe sie am 27.12.2026 schickte.
GONE = """<html><head><title>Onleihe. Startseite</title></head><body>
<div class="alert alert-info fade show" role="alert">
  <span class="visually-hidden">info: </span> Medium ist nicht verfügbar. </div>
</body></html>"""
LINKS = {
    "onleihe": "https://voebb.onleihe.de/berlin/frontend/"
               "mediaInfo,0-0-365819992-200-0-0-0-0-0-0-0.html",
    "overdrive": "https://voebb.overdrive.com/media/365819992",
    "beam": "https://www.beam-shop.de/belletristik/365819/ausloeschung",
}


class Page(HttpClient):
    """Jede Adresse liefert dasselbe — oder ist weg."""

    def __init__(self, html: str | None = None) -> None:
        super().__init__()
        self.html = html
        self.asked: list[str] = []

    def get(self, url: str, params=None, **_) -> str:
        self.asked.append(url)
        if self.html is None:
            raise NotFound(f"{url} answered 404")
        return self.html


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


def linked(db: Store, source: str) -> tuple[int, WatchlistEntry]:
    book = db.find_or_create_book(isbn=None, title="Auslöschung", author="Jeff VanderMeer", now=NOW)
    db.put_relation(load_settings().slug, book.id, str(RelationKind.WATCHING), now=NOW)
    db.put_book_source(book.id, source, outcome="confirmed", url=LINKS[source],
                       source_item_id="365819992", resolved_at=NOW - timedelta(days=90), reason="")
    return book.id, WatchlistEntry(title="Auslöschung", author="Jeff VanderMeer")


def context(db: Store, now: datetime = NOW) -> RunContext:
    return RunContext(profile_slug=load_settings().slug, store=db, now=now)


# --- erkennen -----------------------------------------------------------------------


def test_the_onleihe_says_gone_with_an_ordinary_page() -> None:
    with pytest.raises(NotFound):
        parse.parse_detail(GONE)


def test_a_rebuilt_page_stays_a_malfunction() -> None:
    with pytest.raises(SourceStructureError):
        parse.parse_detail(GONE.replace("nicht verfügbar", "gerade in Wartung"))


def test_a_lent_title_with_the_sentence_is_still_there() -> None:
    page = (FIXTURES / "detail-unavailable.html").read_text("utf-8")
    alert = GONE[GONE.index("<div"):GONE.index("</body>")]

    assert parse.parse_detail(page.replace("</body>", alert + "</body>")).title


# --- vergessen und neu suchen -------------------------------------------------------


@pytest.mark.parametrize(("name", "source", "html"), [
    ("onleihe", OnleiheSource, GONE), ("onleihe", OnleiheSource, None),
    ("overdrive", OverdriveSource, None), ("beam", BeamSource, None),
])
def test_every_source_forgets_a_title_that_left(db: Store, name: str, source, html) -> None:
    book_id, entry = linked(db, name)

    assert source(client=Page(html)).watch([entry], context(db)) == []

    row = db.get_book_source(book_id, name)
    assert row is not None and row.url is None and '"not_found"' in row.details
    # An der Nummer hängt noch, dass über diesen Fund entschieden ist.
    assert row.source_item_id == "365819992"


def test_it_is_searched_again_after_a_week(db: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    _, entry = linked(db, "onleihe")
    searched: list[str] = []
    monkeypatch.setattr(OnleiheSource, "resolve",
                        lambda self, e: searched.append(e.title))
    library = OnleiheSource(client=Page(GONE))
    library.watch([entry], context(db))
    monkeypatch.setattr(OnleiheSource, "find_audiobooks", lambda self, e: [])

    library.watch([entry], context(db, NOW + timedelta(days=1)))
    assert searched == []
    library.watch([entry], context(db, NOW + timedelta(days=8)))
    assert searched == ["Auslöschung"]


def test_the_other_entries_are_still_checked(db: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    _, gone = linked(db, "onleihe")
    other = WatchlistEntry(title="Leopard", resolved_links={"onleihe": LINKS["onleihe"]})

    def check(self, entry):
        if entry.title != "Leopard":
            raise NotFound("weg")
        return Observation(source="onleihe", source_item_id="1", title="Leopard",
                           match_reason=MatchReason.WATCHLIST)

    monkeypatch.setattr(OnleiheSource, "check", check)
    monkeypatch.setattr(OnleiheSource, "find_audiobooks", lambda self, e: [])

    assert [o.title for o in OnleiheSource(client=Page()).watch([gone, other], context(db))] \
        == ["Leopard"]


def test_a_recording_that_left_does_not_take_the_others(
    db: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    book_id, _ = linked(db, "onleihe")
    entry = WatchlistEntry(title="Auslöschung", author="Jeff VanderMeer", medium=Medium.AUDIOBOOK)
    db.put_audiobooks(
        book_id, "onleihe", ["https://lib.invalid/weg", "https://lib.invalid/da"], NOW)

    def check(self, e):
        url = e.resolved_links["onleihe"]
        if url.endswith("weg"):
            raise NotFound(url)
        return Observation(source="onleihe", source_item_id="2", title=e.title, url=url,
                           match_reason=MatchReason.WATCHLIST, medium=Medium.AUDIOBOOK)

    monkeypatch.setattr(OnleiheSource, "check", check)

    found = OnleiheSource(client=Page()).watch([entry], context(db))

    assert [o.url for o in found] == ["https://lib.invalid/da"]
    links = db.audiobook_links(book_id, "onleihe")
    assert links is not None
    assert (links.urls, links.searched_at) == (("https://lib.invalid/da",), NOW)


# --- nichts Altes behaupten ---------------------------------------------------------


def test_the_book_page_does_not_lend_it_any_more(db: Store) -> None:
    book_id, entry = linked(db, "onleihe")
    slug = load_settings().slug
    db.append(db.start_run(slug, "cli", NOW), slug, [Observation(
        source="onleihe", source_item_id="365819992", title="Auslöschung", book_id=book_id,
        match_reason=MatchReason.WATCHLIST, availability=Availability.AVAILABLE)], NOW)

    def page() -> book.Page:
        found = book.build(db, load_settings(), book_id)
        assert found is not None
        return found

    assert page().borrowable
    OnleiheSource(client=Page(GONE)).watch([entry], context(db))
    assert not page().borrowable and page().latest_at("onleihe") is None
    # Die Geschichte bleibt stehen.
    assert page().history


def test_the_row_no_longer_quotes_the_library_that_dropped_it(db: Store) -> None:
    book_id, entry = linked(db, "onleihe")
    slug = load_settings().slug
    db.append(db.start_run(slug, "cli", NOW), slug, [Observation(
        source="onleihe", source_item_id="365819992", title="Auslöschung", book_id=book_id,
        match_reason=MatchReason.WATCHLIST, availability=Availability.UNAVAILABLE)], NOW)

    def row() -> watchlist.Entry:
        return next(e for e in watchlist.entries(db, load_settings()) if e.book_id == book_id)

    assert row().availability == "verliehen"
    OnleiheSource(client=Page(GONE)).watch([entry], context(db))
    assert row().availability is None
