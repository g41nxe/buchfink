"""Die Seite zu einem Fund (Issue #9).

Ein unentschiedener Fund hat keine Buch-Zeile — ADR 18 legt sie erst an, wenn
die Leserin etwas über ihn gesagt hat. Er hat aber alles andere: Titel, Autor,
Klappentext, den Anlass, die Übereinstimmung mit dem Leseprofil und eine
Geschichte über mehrere Läufe. Diese Seite ist deshalb die Buchseite ohne die
Teile, die es noch nicht gibt, und der einzige Ort, an dem die **Begründung**
des Tors ausgeschrieben steht (ADR 19 wollte sie nachprüfbar machen; der
Stapel zeigt nur den Pitch).

Sie baut auf denselben Bausteinen wie ``book.py`` — ``Sighting``, ``Judgement``,
``Origin`` und deren Erzeuger —, damit dieselbe Auskunft nicht zweimal
verschieden entsteht.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..catalog import series_watch
from ..catalog.series_watch import SeriesView
from ..config import Settings
from ..deals import is_strong_deal
from ..judging.portrait import VocabularyError, fingerprint, load_vocabulary
from ..judging.ratings import subject_of
from ..models import Medium
from ..reasons import genre_category_name, medium_label
from ..sources import registry
from ..store import Store
from .book import (
    _AVAILABILITY,
    HISTORY_ROWS,
    FitView,
    Judgement,
    Origin,
    Sighting,
    _fit_view,
    _judgements,
    _origin,
    _price,
    portray_observation,
)
from .triage import ContainedVolume, _cover_file, contained_view
from .watchlist import audiobook_offers


@dataclass(frozen=True, slots=True)
class Page:
    """Was die Seite über einen Fund weiß."""

    source: str
    source_item_id: str
    title: str
    author: str | None
    series: str | None
    isbn: str | None
    cover_file: str | None
    blurb: str | None
    #: Die Quelle, die ihn gefunden hat — Name, Art und Adresse dort.
    source_label: str
    source_category: str
    url: str | None
    origin: Origin | None
    judgements: tuple[Judgement, ...]
    #: Die vom Code gerechnete Übereinstimmung — ``None`` ohne Profil oder
    #: Steckbrief.
    fit: FitView | None
    #: Ob der Fund schon einen Steckbrief hat; sonst steht der Knopf dafür da.
    described: bool
    history: tuple[Sighting, ...]
    genre_category: str | None
    deal: bool
    medium: Medium
    #: „ungekürzt", „Hörspiel" … — bei einem Buch nichts (ADR 46).
    recording: str | None

    @property
    def audiobook(self) -> bool:
        return self.medium is Medium.AUDIOBOOK

    @property
    def key(self) -> str:
        """Was die Entscheidungs-Formulare schicken — Quelle und Nummer, denn
        eine Buch-Nummer gibt es noch nicht."""
        return f"{self.source}:{self.source_item_id}"

    @property
    def price(self) -> str | None:
        return self.history[0].price if self.history else None

    @property
    def availability(self) -> str | None:
        """Was die Quelle zuletzt zur Ausleihe sagte — bei einem Shop nichts."""
        return self.history[0].availability if self.history else None

    @property
    def last_seen(self) -> datetime | None:
        """Wann die Quelle zuletzt gesprochen hat."""
        return self.history[0].when if self.history else None

    @property
    def recent_history(self) -> tuple[Sighting, ...]:
        """Die letzten Sichtungen — dieselbe Grenze wie auf der Buchseite."""
        return self.history[:HISTORY_ROWS]

    @property
    def hidden_history(self) -> int:
        return max(0, len(self.history) - HISTORY_ROWS)
    #: Die Reihe aus der Zuordnung je ISBN, mit dem Knopf zum Beobachten (#85).
    series_view: SeriesView | None = None
    #: Was eine Sammelausgabe enthält, und was sie zu jedem Band gesagt hat (ADR 38).
    contains: tuple[ContainedVolume, ...] = ()


def portray(
    store: Store, settings: Settings, source: str, item_id: str, *, now: datetime,
    again: bool = False,
) -> str:
    """Zu einem Fund von seiner Seite aus den Steckbrief anlegen (#48).

    Dieselbe Funktion wie im Lauf und auf der Buchseite, nur der Fund ist ein
    anderer: hier der, um den es auf der Seite geht, in seiner jüngsten Fassung.
    Zurück kommt der Grund, warum es nicht ging — leer heißt: der Steckbrief steht.
    """
    seen = store.observations_for_item(settings.slug, source, item_id)
    if not seen:
        return "Diesen Fund hat noch niemand gesehen — es gibt nichts zu beschreiben."
    return portray_observation(store, settings, seen[0], now=now, again=again)


def build(store: Store, settings: Settings, source: str, item_id: str) -> Page | None:
    """Die Seite zu einem Fund, oder ``None``, wenn ihn nie jemand gesehen hat."""
    seen = store.observations_for_item(settings.slug, source, item_id)
    if not seen:
        return None

    newest = seen[0]
    history = tuple(
        Sighting(
            when=observation.observed_at,
            name=observation.source,
            source=registry.label(settings, observation.source),
            price=_price(observation.price_cents),
            availability=_AVAILABILITY.get(observation.availability)
            if observation.availability
            else None,
            # Ein Titel, der sich unter derselben Nummer ändert, heißt: die
            # Quelle hat die Ausgabe getauscht. Das ist eine Auskunft, keine
            # Kleinigkeit (ADR 18) — deshalb steht sie in der Zeile.
            other_title=(
                observation.title
                if observation.title.strip() != newest.title.strip()
                else None
            ),
            deal=is_strong_deal(observation.price_cents, settings),
            audiobook=medium_label(observation)
            if observation.medium is Medium.AUDIOBOOK else None,
        )
        for observation in seen
    )

    # Ein unlesbares Vokabular kostet nur die Übereinstimmung, nicht die Seite.
    fit, described = None, False
    try:
        vocabulary = load_vocabulary()
    except VocabularyError:
        vocabulary = None
    if vocabulary is not None:
        stored = store.portrait(subject_of(newest), fingerprint(vocabulary))
        described = stored is not None
        if stored is not None:
            fit = _fit_view(store, settings, stored, newest.isbn)

    series = series_watch.view(store, settings.slug, newest.isbn)
    return Page(
        source=source,
        source_item_id=item_id,
        title=newest.title,
        author=newest.author,
        series=series.label if series else newest.series,
        series_view=series,
        contains=contained_view(store, settings.slug, newest.isbn, newest.title, newest.author),
        isbn=newest.isbn,
        cover_file=_cover_file(newest),
        blurb=newest.blurb,
        source_label=registry.label(settings, source),
        source_category=registry.category(settings, source),
        url=newest.url,
        origin=_origin(seen),
        judgements=_judgements(store, None, seen, isbn=newest.isbn),
        fit=fit,
        described=described,
        history=history,
        genre_category=genre_category_name(newest.category),
        deal=is_strong_deal(newest.price_cents, settings),
        medium=newest.medium,
        recording=next((o.recording for o in audiobook_offers([newest], settings)), None)
        if newest.medium is Medium.AUDIOBOOK else None,
    )
