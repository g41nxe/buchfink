"""Was nur aus dem Snapshot folgt, wird nicht bei jedem Aufruf neu gelesen."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from ebook_watchlist.migrations import MIGRATIONS, _the_journal_gets_its_missing_indexes
from ebook_watchlist.models import MatchReason, Observation
from ebook_watchlist.store import Store

NOW = datetime(2026, 12, 27, 12, 0)


@pytest.fixture
def db(tmp_path: Path) -> Store:
    return Store(tmp_path / "s.db")


def seen(db: Store, item: str, title: str, price: int = 399) -> None:
    db.append(db.start_run("test", "cli", NOW), "test", [Observation(
        source="beam", source_item_id=item, title=title, author="Wer", isbn=f"978000000000{item}",
        price_cents=price, match_reason=MatchReason.GENRE_CATEGORY)], NOW)


def test_an_answer_holds_until_something_is_observed(db: Store) -> None:
    asked: list[int] = []

    def ask() -> int:
        return db.once_per_journal("frage", lambda: asked.append(1) or len(asked))

    assert (ask(), ask()) == (1, 1)
    seen(db, "1", "Eins")
    assert (ask(), ask()) == (2, 2)


def test_a_run_in_another_process_is_noticed(db: Store) -> None:
    """Der Lauf schreibt aus einem anderen Prozess in dieselbe Datei."""
    seen(db, "1", "Eins")
    assert [o.title for o in db.latest_discoveries("test")] == ["Eins"]

    seen(Store(db.path), "2", "Zwei")

    assert {o.title for o in db.latest_discoveries("test")} == {"Eins", "Zwei"}
    assert db.latest_prices_by_title("test", "beam") == {"Eins": 399, "Zwei": 399}
    assert set(db.prices_by_isbn("test", "beam")) == {"9780000000001", "9780000000002"}
    assert len(db.title_index("test")) == 2


def test_the_list_belongs_to_the_caller(db: Store) -> None:
    seen(db, "1", "Eins")
    db.latest_discoveries("test").clear()

    assert len(db.latest_discoveries("test")) == 1


def test_an_old_database_gets_the_indexes(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    Store(path)
    with sqlite3.connect(path) as connection:
        connection.execute("DROP INDEX ix_observation_isbn")
        connection.execute("DROP INDEX ix_observation_book_id")
        connection.execute("DROP INDEX ix_observation_url")
        before = MIGRATIONS.index(_the_journal_gets_its_missing_indexes)
        connection.execute(f"PRAGMA user_version = {before}")

    Store(path)

    with sqlite3.connect(path) as connection:
        names = {row[1] for row in connection.execute("PRAGMA index_list(observation)")}
    assert {f"ix_observation_{c}" for c in ("isbn", "book_id", "url")} <= names
