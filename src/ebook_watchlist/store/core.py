"""Der Kern des `Store`: die Datei, die Verbindung, die Sitzung (#103)."""

from __future__ import annotations

from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import (
    create_engine,
    event,
    func,
    select,
)
from sqlalchemy.orm import Session

from ..migrations import migrate
from .rows import (
    Base,
    ObservationRow,
    _tune_sqlite,
)

T = TypeVar("T")


class StoreCore:
    """Besitzt die SQLite-Datei. Das Schema entsteht beim ersten Gebrauch."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._from_journal: dict[Hashable, tuple[int, Any]] = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        self._engine = create_engine(f"sqlite:///{path}")
        event.listen(self._engine, "connect", _tune_sqlite)
        # Einmal je Datei, nicht je Verbindung: der Modus steht dauerhaft in
        # der Datenbank, ihn bei jedem Verbindungsaufbau zu setzen waere Arbeit
        # ohne Wirkung.
        with self._engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        migrate(self._engine, Base.metadata)

    def session(self) -> Session:
        return Session(self._engine)

    def once_per_journal(self, key: Hashable, compute: Callable[[], T]) -> T:
        """``compute`` nur, wenn seit dem letzten Mal beobachtet wurde.

        Der Snapshot ist anhängend (ADR 5): keine Zeile wird geändert oder
        gelöscht, also gilt, was allein aus ihm folgt, bis zur nächsten Nummer
        — auch wenn der Lauf in einem anderen Prozess schreibt. Der Stapel las
        die ganze Tabelle bei jedem Aufruf fünfmal, eine halbe Sekunde lang
        (27.12.2026).

        Nur für Fragen, in die **nichts anderes** eingeht — weder Beziehungen
        noch die DNB. Das Ergebnis ist geteilt: wer es ändern will, kopiert es.
        """
        with self.session() as session:
            newest = session.scalar(select(func.max(ObservationRow.id))) or 0
        known = self._from_journal.get(key)
        if known is None or known[0] != newest:
            known = (newest, compute())
            self._from_journal[key] = known
        return known[1]

