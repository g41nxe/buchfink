"""„Hab ich“ gilt je Medium (ADR 46, #123).

Wer das Hörbuch hat, hat nicht das Buch — und umgekehrt. Ohne Angabe zählt ein
Eintrag als Buch: so standen alle da, bevor es Hörbücher gab.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ebook_watchlist import paths, transfer
from ebook_watchlist.config import load_settings
from ebook_watchlist.models import Availability, MatchReason, Medium, Observation, Recording
from ebook_watchlist.relations import ConfigurationError, RelationKind, check_details, media_of
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app, triage

NOW = datetime(2026, 12, 26, 10, 0)
BOTH = (Medium.BOOK, Medium.AUDIOBOOK)


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


def watched(db: Store, title: str = "Koma", *, audiobook: bool = False) -> int:
    slug = load_settings().slug
    book = db.find_or_create_book(isbn=None, title=title, author="Jo Nesbø", now=NOW)
    db.put_relation(slug, book.id, str(RelationKind.WATCHING), now=NOW)
    if audiobook:
        url = f"https://lib.invalid/{book.id}"
        db.append(db.start_run(slug, "cli", NOW), slug, [Observation(
            source="onleihe", source_item_id=f"a{book.id}", title=title, author="Jo Nesbø",
            match_reason=MatchReason.WATCHLIST, book_id=book.id, url=url, observed_at=NOW,
            availability=Availability.UNAVAILABLE, medium=Medium.AUDIOBOOK,
            recording=Recording.UNABRIDGED)], NOW)
        db.put_audiobooks(book.id, "onleihe", [url], NOW)
    return book.id


def owned(db: Store, book_id: int) -> tuple[Medium, ...] | None:
    """In welchen Medien sie es hat — ``None``, wenn gar nicht."""
    for row in db.relations_of(load_settings().slug, book_id):
        if row.kind == str(RelationKind.OWNED) and row.active:
            return media_of(row)
    return None


# --- was gespeichert wird ----------------------------------------------------


def test_an_entry_without_a_medium_is_a_book(db: Store) -> None:
    book_id = watched(db)
    db.put_relation(load_settings().slug, book_id, str(RelationKind.OWNED), now=NOW)

    assert owned(db, book_id) == (Medium.BOOK,)


@pytest.mark.parametrize(("answer", "media"), [
    ("", (Medium.BOOK,)), ("book", (Medium.BOOK,)),
    ("audiobook", (Medium.AUDIOBOOK,)), ("both", BOTH),
])
def test_the_answer_says_which_medium(
    client: TestClient, db: Store, answer: str, media: tuple[Medium, ...]
) -> None:
    book_id = watched(db, audiobook=True)

    client.post(f"/watchlist/{book_id}/finish", data={"kind": "owned", "media": answer})

    assert owned(db, book_id) == media


def test_a_medium_nobody_knows_is_refused(client: TestClient, db: Store) -> None:
    book_id = watched(db)

    for address in (f"/watchlist/{book_id}/finish", f"/book/{book_id}/relation"):
        response = client.post(address, data={"kind": "owned", "active": "1", "media": "vinyl"})
        assert response.status_code == 400
    assert owned(db, book_id) is None
    with pytest.raises(ConfigurationError):
        check_details("owned", {"media": ["vinyl"]})
    with pytest.raises(ConfigurationError):
        check_details("owned", {"media": []})


def test_the_note_survives_the_answer(db: Store) -> None:
    slug = load_settings().slug
    book_id = watched(db)
    db.put_relation(slug, book_id, str(RelationKind.OWNED), now=NOW, note="Englische Ausgabe.")

    db.put_owned(slug, book_id, (Medium.AUDIOBOOK,), now=NOW)

    row = next(r for r in db.relations_of(slug, book_id) if r.kind == "owned")
    assert "Englische Ausgabe." in (row.details or "") and media_of(row) == (Medium.AUDIOBOOK,)


def test_an_old_answer_does_not_return(client: TestClient, db: Store) -> None:
    """Als Hörbuch vermerkt, zurückgenommen, später ohne Nachfrage *Hab ich*:
    dann ist das Buch gemeint, nicht die alte Antwort."""
    book_id = watched(db)
    client.post(f"/watchlist/{book_id}/finish", data={"kind": "owned", "media": "audiobook"})
    client.post("/watchlist/undo", data={"book_id": str(book_id), "kind": "owned"})
    assert owned(db, book_id) is None

    client.post(f"/watchlist/{book_id}/finish", data={"kind": "owned"})

    assert owned(db, book_id) == (Medium.BOOK,)


def test_the_pile_does_not_bring_an_old_answer_back(db: Store) -> None:
    """Im Stapel fragt niemand nach dem Medium: *Hab ich* heißt dort Buch."""
    settings = load_settings()
    find = Observation(source="beam", source_item_id="b1", title="Koma", author="Jo Nesbø",
                       match_reason=MatchReason.GENRE_CATEGORY, isbn="9783843706278",
                       price_cents=499, observed_at=NOW)
    book = db.find_or_create_book(isbn=find.isbn, title="Koma", author="Jo Nesbø", now=NOW)
    db.put_owned(settings.slug, book.id, (Medium.AUDIOBOOK,), now=NOW)
    db.deactivate_relation(settings.slug, book.id, "owned", now=NOW)
    run_id = db.start_run(settings.slug, "cli", NOW)
    db.append(run_id, settings.slug, [find], NOW)
    db.finish_run(run_id, status="ok", delta_count=1, finished_at=NOW)

    assert triage.decide(db, settings, ["beam:b1"], "owned", now=NOW) == 1

    assert owned(db, book.id) == (Medium.BOOK,)


def test_either_medium_finishes_the_entry(client: TestClient, db: Store) -> None:
    book_id = watched(db, audiobook=True)

    body = client.post(f"/watchlist/{book_id}/finish",
                       data={"kind": "owned", "media": "audiobook"}).text

    assert f'id="entry-{book_id}"' not in body
    assert "als Hörbuch vorhanden vermerkt" in body


# --- wann gefragt wird -------------------------------------------------------


def _row(body: str, book_id: int) -> str:
    return body.split(f'id="entry-{book_id}"', 1)[1].split("</li>", 1)[0]


def test_the_row_asks_only_with_an_audiobook(client: TestClient, db: Store) -> None:
    plain, both = watched(db, "Leopard"), watched(db, audiobook=True)

    body = client.get("/watchlist").text

    assert "data-ask-medium" in _row(body, both)
    assert _row(body, both).count("data-ask-medium") == 1  # nur „Hab ich"
    assert "data-ask-medium" not in _row(body, plain)


def test_the_book_page_asks_only_with_an_audiobook(client: TestClient, db: Store) -> None:
    plain, both = watched(db, "Leopard"), watched(db, audiobook=True)

    assert 'data-ask-medium="' not in client.get(f"/book/{plain}").text
    assert 'data-ask-medium="Koma"' in client.get(f"/book/{both}").text


def test_the_book_page_names_what_she_has(client: TestClient, db: Store) -> None:
    book_id = watched(db, audiobook=True)

    client.post(f"/book/{book_id}/relation",
                data={"kind": "owned", "active": "1", "media": "audiobook"})
    body = client.get(f"/book/{book_id}").text

    assert owned(db, book_id) == (Medium.AUDIOBOOK,)
    assert '· Hörbuch</span>' in body
    # Von hier aus lässt es sich ändern und zurücknehmen.
    assert 'data-owned="audiobook"' in body


def test_the_book_page_takes_it_back(client: TestClient, db: Store) -> None:
    book_id = watched(db, audiobook=True)
    client.post(f"/book/{book_id}/relation", data={"kind": "owned", "active": "1", "media": "both"})

    client.post(f"/book/{book_id}/relation", data={"kind": "owned", "active": "1", "media": "none"})

    assert owned(db, book_id) is None


# --- wo es steht -------------------------------------------------------------


def test_my_books_show_the_audiobook(client: TestClient, db: Store) -> None:
    slug = load_settings().slug
    db.put_owned(slug, watched(db, "Leopard"), (Medium.BOOK,), now=NOW)
    assert 'aria-label="Hörbuch"' not in client.get("/owned").text

    db.put_owned(slug, watched(db), BOTH, now=NOW)
    body = client.get("/owned").text

    assert body.count('aria-label="Hörbuch"') == 1 and body.count('aria-label="Buch"') == 1


def test_the_export_keeps_the_medium(db: Store) -> None:
    settings = load_settings()
    book_id = watched(db)
    db.put_owned(settings.slug, watched(db, "Leopard"), (Medium.BOOK,), now=NOW)
    db.put_owned(settings.slug, book_id, (Medium.AUDIOBOOK,), now=NOW)

    data = transfer.export(db, settings)
    rows = {row["title"]: row for row in data["owned"]}
    assert "media" not in rows["Leopard"] and rows["Koma"]["media"] == ["audiobook"]

    db.deactivate_relation(settings.slug, book_id, "owned", now=NOW)
    other = Store(paths.db_path().with_name("anders.db"))
    transfer.import_(other, settings, {"owned": data["owned"]}, now=NOW)
    found = {b.title: b.id for b in other.books()}
    assert owned(other, found["Koma"]) == (Medium.AUDIOBOOK,)
    assert owned(other, found["Leopard"]) == (Medium.BOOK,)


@pytest.mark.parametrize("media", [["vinyl"], [["audiobook"]], [], "audiobook"])
def test_a_broken_medium_changes_nothing(db: Store, media: object) -> None:
    """Geprüft wird, bevor etwas gespeichert ist — auch die Einstellungen."""
    settings = load_settings()
    before = db.saved_settings(settings.slug)

    with pytest.raises(transfer.ImportError_):
        transfer.import_(db, settings, {
            "settings": {"home_offers": 7}, "owned": [{"title": "Koma", "media": media}],
        }, now=NOW)

    assert db.saved_settings(settings.slug) == before
