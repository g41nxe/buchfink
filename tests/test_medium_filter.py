"""Der Filter nach Typ auf der Watchlist (#123, Schritt 3b, ADR 46)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ebook_watchlist import paths
from ebook_watchlist.config import load_settings
from ebook_watchlist.models import MatchReason, Medium, Observation
from ebook_watchlist.relations import RelationKind
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app

NOW = datetime(2026, 12, 26, 12, 0)


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


def watched(db: Store, title: str, *, book: bool = False, audiobook: bool = False) -> int:
    slug = load_settings().slug
    row = db.find_or_create_book(isbn=None, title=title, author="Wer", now=NOW)
    db.put_relation(slug, row.id, str(RelationKind.WATCHING), now=NOW)
    if book:
        db.put_book_source(row.id, "beam", outcome="linked", url=f"https://b.invalid/{row.id}",
                           resolved_at=NOW, reason="")
    if audiobook:
        url = f"https://lib.invalid/{row.id}"
        db.append(db.start_run(slug, "cli", NOW), slug, [Observation(
            source="onleihe", source_item_id=f"a{row.id}", title=title, author="Wer",
            match_reason=MatchReason.WATCHLIST, book_id=row.id, url=url, observed_at=NOW,
            medium=Medium.AUDIOBOOK)], NOW)
        db.put_audiobooks(row.id, "onleihe", [url], NOW)
    return row.id


def shown(client: TestClient, ids: dict[str, int], address: str) -> set[str]:
    body = client.get(address).text
    return {name for name, book_id in ids.items() if f'id="entry-{book_id}"' in body}


@pytest.fixture
def ids(db: Store) -> dict[str, int]:
    return {
        "book": watched(db, "Nur Buch", book=True),
        "audio": watched(db, "Nur Hören", audiobook=True),
        "both": watched(db, "Beides", book=True, audiobook=True),
        "none": watched(db, "Unbekannt"),
    }


def test_each_type_shows_what_exists_in_it(client: TestClient, ids: dict[str, int]) -> None:
    assert shown(client, ids, "/watchlist") == set(ids)
    assert shown(client, ids, "/watchlist?medium=book") == {"book", "both"}
    assert shown(client, ids, "/watchlist?medium=audiobook") == {"audio", "both"}


def test_an_unknown_type_shows_everything(client: TestClient, ids: dict[str, int]) -> None:
    assert shown(client, ids, "/watchlist?medium=vinyl") == set(ids)


def test_the_choice_carries_its_count_and_stays_with_the_order(
    client: TestClient, ids: dict[str, int]
) -> None:
    body = client.get("/watchlist?medium=audiobook&sort=price").text

    assert '<option value="audiobook" selected>Hörbuch (2)</option>' in " ".join(body.split())
    # Umsortieren behält den Filter, Filtern die Reihenfolge.
    assert body.count('name="medium" value="audiobook"') >= 1
    assert 'name="sort" value="price"' in body


def test_without_audiobooks_there_is_nothing_to_choose(client: TestClient, db: Store) -> None:
    watched(db, "Nur Buch", book=True)

    assert '<select name="medium"' not in client.get("/watchlist").text


def test_an_empty_choice_offers_the_way_back(client: TestClient, db: Store) -> None:
    watched(db, "Nur Buch", book=True)

    body = client.get("/watchlist?medium=audiobook").text

    assert "Kein Titel mit Hörbuch" in body and "alle zeigen" in body
