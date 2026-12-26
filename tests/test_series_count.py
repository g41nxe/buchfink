"""Wie viele Bände einer Reihe sie hat (#85, Nachtrag vom 26.12.2026).

Gezählt wurden Ausgaben: *Koma* stand unter zwei ISBNs und zählte doppelt, und
bei *Dune* fehlte Band 1, ohne dass es jemand sagte („0 von 5" bei sechs
Bänden).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from ebook_watchlist import paths
from ebook_watchlist.catalog.series_watch import count_volumes, followed
from ebook_watchlist.models import MatchReason, Observation
from ebook_watchlist.store import Store

NOW = datetime(2026, 12, 26, 12, 0)


@pytest.mark.parametrize(("volumes", "owned", "known", "has", "missing"), [
    # Dune: Band 1 kennt keine Quelle, aber Band 6 gibt es.
    ({"b2": "2", "b3": "3", "b4": "4", "b5": "5", "b6": "6"}, set(), 6, 0, (1,)),
    # Zwei Ausgaben desselben Bands sind ein Band.
    ({"a": "1", "b": "2", "b-audio": "2"}, {"b", "b-audio"}, 2, 1, ()),
    # Eine Sammelausgabe ist kein weiterer Band, sie enthält welche.
    ({"a": "1", "ab": "1–2", "b": "2", "c": "3"}, {"ab"}, 3, 2, ()),
    # Bände ohne Nummer füllen die Lücken, statt neben ihnen zu stehen.
    ({"x": None, "y": None, "c": "3"}, {"x", "y"}, 3, 2, ()),
    # Vorgeschichten und Zwischenbände zählen für sich.
    ({"f": "0", "a": "1", "z": "1.5", "b": "2"}, {"z"}, 4, 1, ()),
    # Eine Jahreszahl ist keine Bandnummer.
    ({"a": "1", "j": "2024"}, set(), 2, 0, ()),
    ({}, set(), 0, 0, ()),
])
def test_volumes_are_counted_not_editions(volumes, owned, known, has, missing) -> None:
    count = count_volumes(volumes, owned)

    assert (count.known, count.owned, count.missing) == (known, has, missing)


def test_a_volume_moved_elsewhere_no_longer_counts(data_dir: Path) -> None:
    """Von Hand zu Reihe B, Band 9 gelegt: A hat deshalb keine neun Bände."""
    db = Store(paths.db_path())
    found = [Observation(
        source="overdrive", source_item_id=str(n), title=f"Teil {n}", author="Wer",
        match_reason=MatchReason.WATCHLIST, isbn=f"978300000020{n}", series="Reihe A",
        series_index=str(n), observed_at=NOW) for n in (1, 2, 3)]
    db.append(db.start_run("test", "cli", NOW), "test", found, NOW)
    db.file_series(found)
    series_id = db.series_known()["9783000000201"][0]
    db.set_series_watch("test", series_id, active=True, now=NOW)
    db.assign_series("9783000000203", "Reihe B", "Wer", "9")

    count, = followed(db, "test")

    assert (count.name, count.known, count.missing) == ("Reihe A", 2, ())
