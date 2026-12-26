"""Vorschläge aus Hörbuch-Funden (ADR 46, #123, Schritt 4).

Ein Buch, das es in der Bibliothek nur als Hörbuch gibt, ist ein Vorschlag wie
jeder andere — gekennzeichnet, durch dasselbe Tor. Gibt es das Buch auch, steht
das Hörbuch als Option daneben.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ebook_watchlist import paths
from ebook_watchlist.config import Settings, load_settings
from ebook_watchlist.diff import seed_scope, suppress_unseeded_interests
from ebook_watchlist.digest import build_digest
from ebook_watchlist.dismissals import dismissed_books
from ebook_watchlist.dnb import Record
from ebook_watchlist.models import (
    Availability,
    Delta,
    DeltaKind,
    MatchReason,
    Medium,
    Observation,
    Recording,
)
from ebook_watchlist.relations import RelationKind, media_of
from ebook_watchlist.sources.base import LibrarySource, RunContext, sweep_interests
from ebook_watchlist.sources.onleihe import parse as onleihe
from ebook_watchlist.sources.onleihe.source import OnleiheSource
from ebook_watchlist.sources.overdrive import parse as overdrive
from ebook_watchlist.sources.overdrive.source import OverdriveSource
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app, home, triage

NOW = datetime.now().replace(microsecond=0)
FIXTURES = Path(__file__).parent / "fixtures"
BOOK, AUDIO = "9783843706278", "9783844908190"


class Client:
    """Gibt auf jede Adresse dieselbe Seite und merkt sich die Fragen."""

    def __init__(self, text: str) -> None:
        self.text, self.asked = text, []

    def get(self, url: str, params=None, **_) -> str:
        self.asked.append((url, dict(params or {})))
        return self.text


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text("utf-8")


# --- was die Quellen liefern -----------------------------------------------------


def test_the_onleihe_brings_audiobooks_from_the_same_page() -> None:
    # In der Aufnahme sind alle Hörbücher verliehen; eine freie Karte wird eins.
    page = fixture("onleihe/recently-returned.html")
    head, *cards = page.rsplit("ic_ebook", 3)
    client = Client("ic_eaudio".join((head, *cards)))

    found = OnleiheSource(client=client).by_category(  # type: ignore[arg-type]
        "FIC031000")

    media = {o.medium for o in found}
    assert media == {Medium.BOOK, Medium.AUDIOBOOK}
    assert len(client.asked) == 1


def test_overdrive_asks_for_both_media_at_once() -> None:
    client = Client(json.dumps({"items": [
        item("1", "Das Nachthaus"), item("2", "Koma (Ungekürzt)", audio=True)]}))

    found = OverdriveSource(client=client).by_author("Jo Nesbø")  # type: ignore[arg-type]

    (_, params), = client.asked
    assert set(params["format"].split(",")) == {"ebook-epub-adobe", "audiobook-overdrive"}
    # Beide teilen sich die Seite; sie muss für beide reichen.
    assert int(params["perPage"]) == 40
    assert [(o.title, o.medium, o.recording) for o in found] == [
        ("Das Nachthaus", Medium.BOOK, None),
        # Der Titel ist der des Buchs, die Fassung steht für sich.
        ("Koma", Medium.AUDIOBOOK, Recording.UNABRIDGED),
    ]


def test_a_collection_brings_its_audiobooks() -> None:
    found = overdrive.parse_collection(
        json.loads(fixture("overdrive/collection-lucky-day.json")),
        overdrive.Collection(id="1", name="Lucky Day", bisac=()))

    assert {o.medium for o in found} == {Medium.BOOK, Medium.AUDIOBOOK}


def test_a_series_still_brings_only_books() -> None:
    """Was das Fegen einer Reihe findet, kommt auf die Watchlist — als Buch."""
    client = Client(json.dumps({"items": [item("2", "Koma", audio=True)]}))

    library = OverdriveSource(client=client)  # type: ignore[arg-type]
    assert library.by_series("Harry Hole", None, "7") == []
    assert all(v.medium is Medium.BOOK for v in onleihe.series_volumes(
        fixture("onleihe/category-list.html"), "Egal"))


def item(item_id: str, title: str, *, audio: bool = False) -> dict:
    return {
        "id": item_id, "title": title, "firstCreatorName": "Jo Nesbø",
        "type": {"id": "audiobook" if audio else "ebook"}, "languages": [{"id": "de"}],
        "edition": "Unabridged" if audio else None, "availableCopies": 1, "ownedCopies": 1,
        "holdsCount": 0, "bisacCodes": ["FIC022000"], "formats": [],
    }


# --- das erste Mal still ----------------------------------------------------------


def find(item_id: str = "a1", *, source: str = "onleihe", title: str = "Koma",
         isbn: str | None = AUDIO, medium: Medium = Medium.AUDIOBOOK,
         recording: Recording | None = Recording.UNABRIDGED,
         availability: Availability | None = Availability.AVAILABLE,
         price: int | None = None) -> Observation:
    return Observation(
        source=source, source_item_id=item_id, title=title, author="Jo Nesbø",
        match_reason=MatchReason.PROFILE_AUTHOR, isbn=isbn, medium=medium, recording=recording,
        availability=availability, price_cents=price, observed_at=NOW,
        url=f"https://voebb.onleihe.de/berlin/frontend/mediaInfo,0-0-{item_id[1:]}77-200-0.html"
        if source == "onleihe" else f"https://{source}.invalid/media/{item_id[1:]}77")


def book(item_id: str = "b1", **changes) -> Observation:
    return find(item_id, **{"source": "beam", "isbn": BOOK, "medium": Medium.BOOK,
                            "recording": None, "availability": None, "price": 499, **changes})


class Library(LibrarySource):
    name = "onleihe"
    finds_audiobooks = True

    def __init__(self, *found: Observation) -> None:
        self.found = list(found)

    def check(self, entry): ...

    def probe(self) -> None: ...

    def resolve(self, entry): ...

    def by_author(self, author: str) -> list[Observation]:
        return self.found


def swept(db: Store, *found: Observation) -> tuple[list[Observation], RunContext]:
    context = RunContext(profile_slug="test", store=db, now=NOW,
                         interests={("author", "Jo Nesbø"): 7})
    settings = Settings(slug="test", name="Test", reference_authors=["Jo Nesbø"])
    return sweep_interests(Library(*found), settings, context, []), context


def test_the_first_sweep_for_audiobooks_is_silent(db: Store) -> None:
    """Die Autor:innen sind längst angesät, ihre Hörbücher nicht: ohne eigene
    Aussaat meldete der erste Lauf die ganze Backlist."""
    found, context = swept(db, find(), find("a2", medium=Medium.BOOK, isbn=BOOK, recording=None))
    deltas = [Delta(DeltaKind.FIRST_SEEN, o, None) for o in found]

    assert context.swept == {("onleihe", 7), (seed_scope("onleihe", Medium.AUDIOBOOK), 7)}
    heard = suppress_unseeded_interests(deltas, context.origin, {("onleihe", 7)})
    assert [d.current.medium for d in heard] == [Medium.BOOK]
    assert len(suppress_unseeded_interests(deltas, context.origin, context.swept)) == 2


@pytest.mark.parametrize("kind", ["watching", "owned", "dismissed"])
def test_the_audiobook_of_a_book_she_decided_is_no_find(db: Store, kind: str) -> None:
    """Auf der Watchlist ist es dort eine Option; was sie hat, bietet einmal
    der eigene Abschnitt an, nicht der Stapel."""
    row = db.find_or_create_book(isbn=BOOK, title="Koma", author="Jo Nesbø", now=NOW)
    db.put_relation("test", row.id, kind, now=NOW)

    found, _ = swept(db, find(), find("a2", title="Leopard", isbn="9783844908200"))

    assert [o.title for o in found] == ["Leopard"]


# --- der Stapel --------------------------------------------------------------------


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


def seen(db: Store, *found: Observation) -> None:
    run_id = db.start_run("test", "cli", NOW)
    db.append(run_id, "test", list(found), NOW)
    db.finish_run(run_id, status="ok", delta_count=0, finished_at=NOW)


def pile(db: Store, **options) -> triage.Pile:
    return triage.pending(db, load_settings(), **options)


def test_an_audiobook_alone_is_a_suggestion(client: TestClient, db: Store) -> None:
    seen(db, find())

    row, = pile(db).items
    body = client.get("/suggestions").text

    assert row.medium is Medium.AUDIOBOOK
    assert [a.label for a in row.audiobooks] == ["Hörbuch, ungekürzt"]
    line = body.split("/discovery/onleihe/a1", 1)[1].split("</li>", 1)[0]
    assert 'aria-label="Hörbuch"' in line and 'aria-label="Buch"' not in line
    assert ">ausleihbar</span>" in line


def test_book_and_audiobook_are_one_row(client: TestClient, db: Store) -> None:
    """Das Buch vertritt das Werk, auch wenn das Hörbuch gerade nichts kostet."""
    seen(db, find(), book())

    row, = pile(db).items

    assert (row.source, row.medium) == ("beam", Medium.BOOK)
    assert len(row.audiobooks) == 1 and row.also == ()
    body = client.get("/suggestions").text
    assert 'aria-label="Hörbuch"' in body and 'aria-label="Buch"' in body


def test_they_meet_even_if_only_the_book_names_its_original(db: Store) -> None:
    db.save_dnb(BOOK, Record(title="Koma", author="Nesbø, Jo", original_title="Politi"), NOW)
    seen(db, book())
    db.save_dnb(AUDIO, Record(title="Koma", author="Nesbø, Jo"), NOW)
    seen(db, find())

    assert len(pile(db).items) == 1


def test_a_lent_audiobook_waits_like_any_find(db: Store) -> None:
    seen(db, find(availability=Availability.UNAVAILABLE))

    assert pile(db).items == ()


def test_the_pile_filters_by_type(client: TestClient, db: Store) -> None:
    seen(db, find(), book(), find("a2", title="Leopard", isbn="9783844908200"),
         book("b2", title="Schneemann", isbn="9783550920073"))

    def titles(address: str) -> set[str]:
        body = client.get(address).text
        return {t for t in ("Koma", "Leopard", "Schneemann") if f'title="{t}"' in body}

    assert titles("/suggestions") == {"Koma", "Leopard", "Schneemann"}
    assert titles("/suggestions?medium=audiobook") == {"Koma", "Leopard"}
    assert titles("/suggestions?medium=book") == {"Koma", "Schneemann"}
    assert pile(db, medium=Medium.AUDIOBOOK).total == 2

    body = " ".join(client.get("/suggestions?medium=audiobook&reason=profile_author").text.split())
    assert '<option value="audiobook" selected>Hörbuch (2)</option>' in body
    # Der Anlass wirft den Typ nicht weg und umgekehrt.
    assert "reason=profile_author&amp;medium=audiobook" in body or "medium=audiobook" in body


def test_loading_more_keeps_the_type(client: TestClient, db: Store) -> None:
    seen(db, find(), book("b2", title="Schneemann", isbn="9783550920073"))

    body = client.post("/suggestions/more", data={"medium": "audiobook"}).text

    assert "Koma" in body and "Schneemann" not in body


def test_an_empty_type_offers_the_way_back(client: TestClient, db: Store) -> None:
    seen(db, book())

    body = client.get("/suggestions?medium=audiobook").text

    assert 'href="/suggestions"' in body and "alle zeigen" in body


# --- was sie dazu sagt -------------------------------------------------------------


def decide(db: Store, kind: str, key: str = "onleihe:a177", **options) -> int:
    assert triage.decide(db, load_settings(), [key], kind, now=NOW, **options) == 1
    book_id = db.book_by_source_item(*key.split(":"))
    assert book_id is not None
    return book_id


def numbered(**changes) -> Observation:
    """Die Nummer des Funds ist die in seiner Adresse, wie bei den Quellen."""
    return replace(find(**changes), source_item_id="177")


def test_a_decided_audiobook_becomes_an_option_of_its_book(db: Store) -> None:
    seen(db, numbered())

    book_id = decide(db, "watching", "onleihe:177")

    row = db.book(book_id)
    assert row is not None and (row.title, row.isbn) == ("Koma", None)
    # Kein Buch bei der Onleihe — ein Hörbuch.
    assert db.get_book_source(book_id, "onleihe") is None
    links = db.audiobook_links(book_id, "onleihe")
    assert links is not None and len(links.urls) == 1
    assert pile(db).items == ()


def test_other_recordings_go_with_the_decision(db: Store) -> None:
    seen(db, numbered(), find("a2", isbn="9783844908831", recording=Recording.ABRIDGED), book())

    decide(db, "watching", "onleihe:177")

    assert pile(db).items == ()


def test_a_rejected_audiobook_stays_away_and_can_be_taken_back(db: Store) -> None:
    seen(db, numbered(isbn=None))
    decide(db, "dismissed", "onleihe:177")

    assert dismissed_books(db, "test").covers("onleihe", "177")
    assert pile(db).items == ()

    assert home.undo(db, load_settings(), "onleihe:177", "dismissed", now=NOW)
    assert len(pile(db).items) == 1


@pytest.mark.parametrize(("answer", "media"), [
    (None, (Medium.AUDIOBOOK,)), ("audiobook", (Medium.AUDIOBOOK,)), ("book", (Medium.BOOK,)),
    ("both", (Medium.BOOK, Medium.AUDIOBOOK)),
])
def test_owning_a_find_names_the_medium(
    client: TestClient, db: Store, answer: str | None, media: tuple[Medium, ...]
) -> None:
    """Gefragt wird in der Zeile; die Mehrfachauswahl fragt nicht und meint,
    was der Fund ist."""
    seen(db, numbered())

    client.post("/suggestions/onleihe/177/decide",
                data={"kind": "owned"} | ({"media": answer} if answer else {}))

    relation, = db.relations(load_settings().slug, kind=str(RelationKind.OWNED))
    assert media_of(relation) == media


def test_the_row_asks_for_the_medium(client: TestClient, db: Store) -> None:
    seen(db, find(), book("b2", title="Schneemann", isbn="9783550920073"))

    for address in ("/suggestions", "/"):
        body = client.get(address).text
        assert body.count('data-ask-medium="Koma"') == 1
        assert 'data-ask-medium="Schneemann"' not in body


def test_the_page_of_the_find_is_an_audiobooks_page(client: TestClient, db: Store) -> None:
    seen(db, find())

    body = client.get("/discovery/onleihe/a1").text

    assert 'data-medium="Hörbuch"' in body and 'data-medium="Buch"' not in body
    assert "ungekürzt" in body and 'data-ask-medium="Koma"' in body


# --- der Tagesbericht --------------------------------------------------------------


def test_the_report_labels_the_audiobook() -> None:
    first = Delta(DeltaKind.FIRST_SEEN, find(), None)
    back = Delta(DeltaKind.BECAME_AVAILABLE, find("a2"), find("a2"))

    digest = build_digest(profile_name="x", generated_at=NOW, since=None,
                          deltas=[first, back], failures=[])

    details = [e.detail for s in digest.sections for e in s.entries]
    assert len(details) == 2
    assert all(d and d.startswith("Hörbuch, ungekürzt: ") for d in details)


# --- was mit dem Fund mitgeht (Review vom 26.12.2026) --------------------------------


@pytest.mark.parametrize("kind", ["watching", "owned"])
def test_the_book_shows_its_audiobook_at_once(client: TestClient, db: Store, kind: str) -> None:
    """Die Sichtung des Funds trägt keine Buchnummer. Ein besessenes Buch wird
    nie geprüft — ohne Nachschlagen bliebe seine Seite für immer leer."""
    seen(db, numbered())
    book_id = decide(db, kind, "onleihe:177")

    body = client.get(f"/book/{book_id}").text

    assert 'data-medium="Hörbuch"' in body and "ungekürzt" in body
    assert len(db.observations_for_book(load_settings().slug, book_id)) == 1


def test_the_verdict_goes_with_the_find(db: Store, monkeypatch) -> None:
    from ebook_watchlist.judging.portrait import Portrait
    from ebook_watchlist.judging.ratings import book_subject

    monkeypatch.setattr(triage, "_stamp", lambda: "stempel")
    seen(db, numbered())
    db.put_portrait(f"isbn:{AUDIO}", Portrait(known=True, fingerprint="stempel"), now=NOW)

    book_id = decide(db, "watching", "onleihe:177")

    assert db.portrait(book_subject(book_id), "stempel") is not None


def test_the_picture_goes_with_the_find_until_a_book_has_one(db: Store, data_dir: Path) -> None:
    """Quadratisch ist besser als nichts, aber ein Buchbild löst es immer ab —
    auch ein kleineres."""
    from ebook_watchlist import covers

    folder = paths.covers_dir()
    folder.mkdir(parents=True, exist_ok=True)
    audio, small = "https://od.invalid/gross.jpg", "https://beam.invalid/klein.jpg"
    for url in (audio, small):
        (folder / covers.file_name(url)).write_bytes(b"x" * 5000)
    seen(db, replace(numbered(), cover_url=audio))

    book_id = decide(db, "watching", "onleihe:177")
    row = db.book(book_id)
    assert row is not None and row.cover_file == covers.file_name(audio)

    covers.fetch_for_books(db, Client(""), [  # type: ignore[arg-type]
        replace(book(), book_id=book_id, cover_url=small)])
    row = db.book(book_id)
    assert row is not None and row.cover_file == covers.file_name(small)


def test_a_decision_is_no_search(db: Store) -> None:
    """Gesucht hat niemand: der nächste Lauf sucht die anderen Fassungen, und
    was sie entschieden hat, bleibt dabei stehen."""
    from ebook_watchlist.config import WatchlistEntry

    seen(db, numbered())
    book_id = decide(db, "watching", "onleihe:177")
    before = db.audiobook_links(book_id, "onleihe")
    asked = []

    class Searching(Library):
        def find_audiobooks(self, entry):
            asked.append(entry.title)
            return ["https://voebb.onleihe.de/mediaInfo,0-0-999-200-0.html"]

        def check(self, entry):
            return None

    context = RunContext(profile_slug=load_settings().slug, store=db, now=NOW)
    Searching()._audiobooks(WatchlistEntry(title="Koma", author="Jo Nesbø"), context)

    after = db.audiobook_links(book_id, "onleihe")
    assert asked == ["Koma"] and before is not None and after is not None
    assert set(after.urls) > set(before.urls)


def test_watching_a_series_leaves_audiobooks_out(db: Store) -> None:
    from ebook_watchlist.catalog import series_watch

    volumes = [replace(o, series="Harry Hole", series_index="10") for o in (find(), book())]
    seen(db, *volumes)
    series_id = db.series_known()[BOOK][0]

    assert [isbn for isbn, *_ in db.series_volumes(series_id)] == [BOOK]
    assert series_watch.watch(db, load_settings().slug, series_id, now=NOW) == 1


def test_a_bundle_finds_the_book_not_its_audiobook(db: Store) -> None:
    seen(db, book())
    seen(db, find())

    assert set(db.title_index("test").values()) == {BOOK}


# --- der Band eines Hörbuchs (26.12.2026) ------------------------------------------


def test_the_volume_survives_without_an_isbn(db: Store) -> None:
    """„A Shining Rise" ist laut OverDrive Band 2; ohne ISBN gab es keinen Ort,
    an dem der Band stehen blieb, und der Stapel hielt es für einen Einstieg."""
    seen(db, replace(find(isbn=None, title="A Shining Rise"), author="Marie Lu",
                     series="Skyhunter", series_index="2"))

    assert pile(db).items == ()
    assert (1, "mitten in einer Reihe") in pile(db).hidden


def volumes_on(name: str) -> dict[str, str | None]:
    """Titel → Band einer Aufnahme, in der alles frei ist."""
    page = fixture(name).replace("Voraussichtlich verfügbar ab:", "Verfügbar")
    everything = onleihe.OnleiheList("x", "Liste", fiction_only=False)
    return {o.title: o.series_index for o in onleihe.parse_list(page, everything)}


def test_the_onleihe_names_the_volume_in_the_subtitle() -> None:
    volumes = volumes_on("onleihe/search-hits.html")

    assert volumes["Die Schattenschwester"] == "3"
    assert volumes["Die verschwundene Schwester"] == "7"
    assert volumes["Das Mädchen aus Yorkshire"] is None


def test_a_subtitle_that_is_only_a_small_number_is_the_volume() -> None:
    volumes = volumes_on("onleihe/category-list.html")

    assert volumes["Caldera"] == "7"
    assert volumes["Die Kälte"] is None


def test_an_age_in_the_subtitle_is_no_volume() -> None:
    page = fixture("onleihe/category-list.html").replace(
        "Voraussichtlich verfügbar ab:", "Verfügbar").replace("Schweden-Krimi", "Krimi ab 10")
    everything = onleihe.OnleiheList("x", "Liste", fiction_only=False)
    volumes = {o.title: o.series_index for o in onleihe.parse_list(page, everything)}

    assert volumes["Falsche Spur"] is None


def test_type_and_place_mean_the_same_edition(db: Store) -> None:
    """Das Buch gibt es nur im Shop, das Hörbuch nur in der Bibliothek: „Buch in
    der Bibliothek" ist es nicht (Review 26.12.2026)."""
    seen(db, find(), book())

    assert pile(db, medium=Medium.BOOK, place="library").total == 0
    assert pile(db, medium=Medium.AUDIOBOOK, place="shop").total == 0
    both = pile(db, medium=Medium.AUDIOBOOK, place="library")
    assert both.total == 1
    assert both.medium_choices == (("book", "Buch", 0), ("audiobook", "Hörbuch", 1))
    assert both.place_choices == (("library", "Bibliothek", 1), ("shop", "Shop", 0))
