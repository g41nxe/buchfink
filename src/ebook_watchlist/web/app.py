"""The local web application (ADR 3).

Deliberately small: server-rendered Jinja, no build step, no websocket, no
scheduler. It reads the Snapshot and serves the Digests a Run has already
written — it never scrapes and never holds the Run lock, so restarting or
killing it cannot disturb a Run in progress.

No authentication. It is meant to be bound to a trusted home network; put a
password in front of it before exposing it anywhere else.
"""

from __future__ import annotations

import html
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from .. import paths, preferences
from ..catalog import series_watch
from ..config import ConfigError, load_settings
from ..genres import genre_label
from ..judging.facets import GENERAL
from ..models import LinkOutcome, Medium
from ..relations import MEDIA_ANSWERS, OTHER_WATCHED, RelationKind, other_medium_of
from ..sources import registry
from ..store import RunRow, Store
from . import (
    assignments,
    book,
    design,
    discovery,
    editions,
    family_art,
    home,
    intake,
    other_medium,
    owned,
    profile_page,
    settings_form,
    sharpening,
    sorting,
    symbols,
    triage,
    watchlist,
)
from .recheck import Rechecker
from .runs import RunLauncher, journal_status

STATIC = Path(__file__).parent / "static"


def _link(path: str, **params: str) -> str:
    """Eine Adresse mit den Parametern, die etwas sagen.

    Filter und Sortierung stehen beide in der Abfrage und duerfen einander
    nicht abwerfen: wer im Stapel auf "Themen" klickt, behaelt seine
    Reihenfolge (#37). Leere Werte fallen weg — `?reason=` ist dasselbe wie
    nichts und liest sich nur schlechter.

    Hier und nicht in der Vorlage: die rechnet nichts.
    """
    given = {name: value for name, value in params.items() if value}
    return f"{path}?{urlencode(given)}" if given else path


def _pile_rows(pile: triage.Pile, portrait_jobs: Rechecker) -> dict:
    """Was eine Vorschlagszeile zum Rendern braucht — für den Stapel und für
    die nachgeladenen Zeilen (#115) gleich."""
    return {
        "pile": pile,
        "actions": triage.ACTIONS,
        "icons": symbols.RELATION_ICONS,
        # Der Hammer-Knopf je Zeile: ob gerade ein Steckbrief entsteht
        # (26.09.2026).
        "portrait_jobs_by_item": {
            (i.source, i.source_item_id): portrait_jobs.state(
                ("item", i.source, i.source_item_id)
            )
            for i in pile.items
        },
    }


def asset_version() -> str:
    """Der Zeitstempel des gebauten Stylesheets.

    Haengt an der Adresse, damit ein Browser nach einem Neubau nicht seine
    alte Kopie behaelt. Ohne das sieht jede CSS-Aenderung kaputt aus, und
    zwar so ueberzeugend, dass man den Fehler im Template sucht.
    """
    try:
        return str(int((STATIC / "app.css").stat().st_mtime))
    except OSError:  # pragma: no cover - fehlt nur ohne Build
        return "0"
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

#: Adresse einer Calibre-Web-Automated-Installation, falls daneben eine laeuft.
#: Gesetzt erscheint der Punkt in der Kopfzeile, leer nicht — die Adresse gilt
#: nur auf dem Rechner, auf dem beides laeuft, und fest verdrahtet waere sie
#: fuer jeden anderen ein toter Link (ADR 12).
#:
#: Als Jinja-Global und nicht im Kontext jeder Route: der Wert ist auf jeder
#: Seite derselbe, und ihn durch fuenfzehn Kontextwoerterbuecher zu reichen
#: waere fuenfzehnmal dieselbe Zeile.
TEMPLATES.env.globals["cwa_url"] = os.environ.get("EBW_CWA_URL", "").strip()


def _sum_chars(text: str) -> int:
    """Quersumme eines Titels — der Farbton des Platzhalter-Covers.

    Deterministisch, damit dasselbe Buch immer gleich aussieht und zwei
    nebeneinander sich unterscheiden.
    """
    return sum(ord(char) for char in text or "")


def _stars(value: float | None) -> str:
    """Sterne so schreiben, wie man sie sagt.

    Die Spalte traegt seit Ticket 54 Nachkommastellen, weil fremde Stimmen sie
    mitbringen — die Onleihe nennt 2.8. Eigene Urteile sind ganzzahlig, und
    "4.0 von 5" waere fuer sie eine Genauigkeit, die es nicht gibt.
    """
    if value is None:
        return ""
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}".replace(".", ",")


TEMPLATES.env.filters["sum_chars"] = _sum_chars
TEMPLATES.env.filters["stars"] = _stars
# Ein Genre-Code als sein Name, freier Text wie er ist (ADR 37).
TEMPLATES.env.filters["genre_label"] = genre_label
#: Die alten Sortierschlüssel (#70): der Browser hat vielleicht noch einen
#: davon gemerkt, und `_sort_select.html` übersetzt ihn beim Umziehen.
TEMPLATES.env.globals["old_sort_slugs"] = sorting.OLD_SLUGS

#: Digest files are named by the Run that wrote them. Serving anything else
#: from the data directory would turn a read-only page into a file browser.
DIGEST_NAME = re.compile(r"^digest-\d{4}-\d{2}-\d{2}(?:-\d{4})?\.html$")

#: Alte deutsche Adressen, die noch als Lesezeichen existieren koennen.
OLD_ADDRESSES: dict[str, str] = {
    "/uebersicht": "/overview",
    "/vorschlaege": "/suggestions",
    "/profil": "/profile",
}

#: Der Filter der Watchlist auf offene Zuordnungen (`?only=unsure`).
UNSURE = "unsure"
WATCHLIST_UNSURE = f"/watchlist?only={UNSURE}"
#: Der Ruecksprung, wie ihn eine vor #70 geladene Seite noch schickt.
OLD_WATCHLIST_BACK: dict[str, str] = {"/watchlist?nur=unklar": WATCHLIST_UNSURE}

#: FastAPI liest Formularfelder ueber diese Marker. Als Modulkonstante,
#: damit im Funktionskopf kein Aufruf steht (ruff B008).
_SELECTED = Form(default=[])
_SHOWN = Form(default=[])


@dataclass(frozen=True, slots=True)
class DigestFile:
    name: str

    @property
    def label(self) -> str:
        """Der Tag, den der Bericht meint — aus dem Namen, nicht aus der
        Dateizeit.

        Beide standen bisher nebeneinander auf der Uebersicht: links wann die
        Datei geschrieben wurde, rechts als Linktext ihr Name, und darin das
        Datum des Berichts. Zwei aehnlich aussehende Daten, von denen nur eines
        jemanden interessiert. Die Dateizeit ist jetzt weg.
        """
        stamp = self.name[len("digest-") : -len(".html")]
        try:
            if len(stamp) > len("2026-09-08"):
                return f"{datetime.strptime(stamp, '%Y-%m-%d-%H%M'):%d.%m.%Y %H:%M}"
            return f"{datetime.strptime(stamp, '%Y-%m-%d'):%d.%m.%Y}"
        except ValueError:  # pragma: no cover - DIGEST_NAME laesst nichts anderes durch
            return self.name


def digest_files(limit: int = 30) -> list[DigestFile]:
    directory = paths.digests_dir()
    if not directory.exists():
        return []
    found = [
        DigestFile(path.name)
        for path in directory.glob("digest-*.html")
        if DIGEST_NAME.match(path.name)
    ]
    return sorted(found, key=lambda digest: digest.name, reverse=True)[:limit]


@lru_cache(maxsize=4)
def _store_for(path: Path) -> Store:
    """One Store per database file.

    Building it runs the schema migration, so creating one per request would
    re-check the schema on every page load.
    """
    return Store(path)


@dataclass(frozen=True, slots=True)
class SourceHealth:
    """One Source as the Dashboard shows it (Ticket 03)."""

    name: str
    #: Wie die Quelle der Leserin gegenueber heisst. "voebb" war nie ein Wort
    #: fuer sie (Ticket 14) — und welche Quelle eine Bibliothek ist, sagt die
    #: Registry, nicht eine Liste in der Vorlage.
    display: str
    enabled: bool
    ok: bool | None
    last_probe_at: datetime | None
    error: str | None
    consecutive_failures: int

    @property
    def state(self) -> str:
        if not self.enabled:
            return "pausiert"
        if self.ok is None:
            return "ungeprüft"
        return "ok" if self.ok else "Fehler"

    @property
    def note(self) -> str | None:
        """A Source failing for days is a different problem from one that just
        broke: the first needs a human, the second may be a redesign in flight."""
        if self.consecutive_failures > 1:
            return f"seit {self.consecutive_failures} Prüfungen"
        return None

    @property
    def seen(self) -> str:
        return f"{self.last_probe_at:%d.%m. %H:%M}" if self.last_probe_at else "nie"


def source_health(store: Store, settings) -> list[SourceHealth]:
    return [
        SourceHealth(
            name=row.name,
            display=registry.label(settings, row.name),
            enabled=row.enabled,
            ok=row.last_probe_ok,
            last_probe_at=row.last_probe_at,
            error=row.last_error,
            consecutive_failures=row.consecutive_failures or 0,
        )
        for row in store.sources()
    ]


def source_trouble(runs: list[RunRow]) -> list[str]:
    """What the most recent Run complained about.

    Kept alongside the per-Source health: a Source can parse fine and still
    fail mid-collect, and that failure is recorded only on the Run.
    """
    for run in runs:
        if run.finished_at is None:
            continue
        return [part.strip() for part in (run.error or "").split(";") if part.strip()]
    return []


#: Wohin „Reihe beobachten" zurückführt: Buch-, Fundseite oder Watchlist.
SERIES_BACK = re.compile(r"/book/\d+|/discovery/[a-z]+/[\w-]+|/watchlist")


def create_app() -> FastAPI:
    app = FastAPI(title="Buchfink", docs_url=None, redoc_url=None)
    # Build output is not in the repository (ADR 20), so say so plainly rather
    # than serving an unstyled page that looks like a CSS bug.
    if not (STATIC / "app.css").is_file():
        raise RuntimeError(
            "web assets are missing — run: uv run python -m ebook_watchlist.web.build"
        )
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    # Titelbilder liegen im Datenverzeichnis, nicht im Paket (Ticket 15).
    # StaticFiles verweigert Pfade ausserhalb des Wurzelordners, also kann
    # ein Dateiname von aussen nicht in das Datenverzeichnis greifen.
    covers = paths.covers_dir()
    covers.mkdir(parents=True, exist_ok=True)
    app.mount("/covers", StaticFiles(directory=covers), name="covers")
    # Bilder und Zeichen der Familien liegen neben dem Vokabular, nicht in Git
    # (#55, #59). Gelesen wird beim Start; fehlen sie, fehlen sie überall.
    art = family_art.load()
    TEMPLATES.env.globals["family_art"] = art
    if art.pictures:
        app.mount(
            family_art.PICTURES_URL,
            StaticFiles(directory=family_art.PICTURES_DIR),
            name="familien",
        )

    # Die Arbeit selbst tut der Hintergrunddienst (ADR 40); diese drei stellen
    # nur ein und lesen den Stand. Zustand halten sie keinen.
    launcher = RunLauncher()
    rechecker = Rechecker("recheck")
    portrait_jobs = Rechecker("portrait")

    def _start_portrait(key, again: str) -> None:
        """Den Auftrag anstoßen; mit ``again=1`` auch, wenn schon ein Steckbrief steht.

        Läuft schon einer, bleibt es bei ihm — ein zweiter Klick macht ihn
        nicht teurer.
        """
        portrait_jobs.start(key, again=again == "1")

    def _portrait_status(
        request: Request, key, url: str, *, dom_id: str = "portrait-status",
        compact: bool = False,
    ) -> Response:
        """Das Fragment neben *Steckbrief*, solange einer entsteht.

        Ist der Job fertig, kommt keine Zeile zurück, sondern die Bitte, die
        Seite neu zu laden: danach hat sich nicht eine Zeile geändert, sondern
        der ganze Abschnitt. Solange er läuft, fragt die Seite alle zwei
        Sekunden nach (ADR 3, kein Websocket).

        ``dom_id``/``compact``: der kompakte Hammer-Knopf in Watchlist- und
        Vorschlagszeilen (viele auf einer Seite) braucht eine eigene Kennung
        je Zeile, statt der festen auf Buch- und Fundseite (je eine Seite,
        ein Steckbrief).
        """
        job = portrait_jobs.state(key)
        if job is None or not job.busy:
            return Response(status_code=204, headers={"HX-Refresh": "true"})
        template = "_judge_button.html" if compact else "_portrait_status.html"
        return TEMPLATES.TemplateResponse(
            request, template, {"url": url, "job": job, "present": False, "dom_id": dom_id}
        )

    def _run_in_progress(store: Store, settings) -> bool:
        """Ob gerade ein grosser Lauf jedes Buch anfasst — fuer den Kopf der Seite."""
        return launcher.state(store, settings.slug).busy

    @app.exception_handler(ConfigError)
    def broken_configuration(request: Request, exc: ConfigError) -> HTMLResponse:
        """Eine unlesbare ``settings.yaml`` ist eine Auskunft, kein Absturz.

        Die Ansichtsseiten fingen das je einzeln ab, die Formulare gar nicht —
        dort gab es einen Traceback statt der Seite, die den Grund nennt. Hier
        gilt es für jede Route, auch für die, die es noch nicht gibt.
        """
        return TEMPLATES.TemplateResponse(
            request,
            "error.html",
            {"message": str(exc), "asset_version": asset_version()},
            status_code=500,
        )

    @app.get("/", response_class=HTMLResponse)
    def start_page(
        request: Request,
        undo_discovery: str = "",
        discovery_kind: str = "",
        undo: int | None = None,
        kind: str = "",
        undo_other: int | None = None,
        medium: str = "",
        was: str = "",
        old_undo_discovery: str = Query("", alias="rueckgaengig"),
        old_discovery_kind: str = Query("", alias="art"),
    ) -> HTMLResponse:
        """Was heute zählt — nicht der Zustand des Werkzeugs, der steht auf
        der Übersicht (Issue #5).

        Zwei Arten von Rücknahme, weil die Seite zwei Arten von Zeilen zeigt:
        ``undo_discovery``/``discovery_kind`` nennen einen entschiedenen Fund,
        ``undo``/``kind`` einen abgeschlossenen Watchlist-Eintrag (#22).
        ``rueckgaengig``/``art`` sind die alten Namen der ersten beiden (#70).
        """
        undo_discovery = undo_discovery or old_undo_discovery
        discovery_kind = discovery_kind or old_discovery_kind
        settings = load_settings()
        store = _store_for(paths.db_path())
        return TEMPLATES.TemplateResponse(
            request,
            "home.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "view": home.build(store, settings, now=datetime.now()),
                "undo": (
                    home.undo_for(store, undo_discovery, discovery_kind)
                    if undo_discovery
                    else None
                ),
                "undo_entry": (
                    watchlist.undo_for(store, settings.slug, undo, kind) if undo else None
                ),
                "undo_other": other_medium.undo_for(store, undo_other, kind, medium, was)
                if undo_other else None,
                "other_actions": other_medium.ACTIONS,
                "closings": watchlist.CLOSINGS,
                # Der juengste Tagesbericht ist der Weg hinter "N Aenderungen";
                # der Lauf-Knopf ist derselbe wie auf der Uebersicht.
                "digest": next(iter(digest_files(limit=1)), None),
                "run_state": launcher.state(store, settings.slug),
                "actions": triage.ACTIONS,
                "icons": symbols.RELATION_ICONS,
                "arguments": home.ARGUMENTS,
            },
        )

    @app.get("/_design", response_class=HTMLResponse)
    def design_page(request: Request) -> HTMLResponse:
        try:
            settings, store = load_settings(), _store_for(paths.db_path())
            real = design.real_rows(store, settings)
            intake_cards = design.real_intake(store, settings)
            real_fit = design.real_fit(store, settings)
        except ConfigError:
            real, intake_cards, real_fit = {"watchlist": [], "suggestions": []}, None, None
        return TEMPLATES.TemplateResponse(
            request,
            "design.html",
            {
                "asset_version": asset_version(),
                "real": real,
                "intake_cards": intake_cards,
                "real_fit": real_fit,
                "now": datetime.now(),
                "portrait_jobs_by_book": {},
                "portrait_jobs_by_item": {},
                **design.context(datetime.now()),
            },
        )

    @app.get("/overview", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        return _dashboard(request)

    def _dashboard(
        request: Request, *, message: str | None = None, error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        try:
            settings = load_settings()
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )

        store = _store_for(paths.db_path())
        runs = store.recent_runs(settings.slug)
        return TEMPLATES.TemplateResponse(
            request,
            "dashboard.html",
            {
                "settings_fields": settings_form.FIELDS,
                "settings_values": settings_form.shown(settings),
                "settings_message": message,
                "settings_error": error,
                "settings": settings,
                "asset_version": asset_version(),
                "runs": runs,
                "run_state": launcher.state(store, settings.slug),
                # Nicht run.status: ein abgeschossener Lauf steht dort fuer
                # immer als "running", weil der Prozess, der das haette
                # richtigstellen sollen, eben weg ist (Ticket 10).
                "run_status": journal_status(runs),
                "digests": digest_files(),
                "sources": source_health(store, settings),
                "trouble": source_trouble(runs),
            },
            status_code=status_code,
        )

    @app.post("/settings", response_class=HTMLResponse)
    async def save_settings(request: Request) -> HTMLResponse:
        """Die Einstellungen von der Übersicht speichern (#100, #104).

        Gespeichert, zur Probe geladen — mit denselben Regeln wie die Datei —
        und bei einem Fehler alles zurückgenommen. So gibt es genau eine
        Stelle, die sagt, was gilt.
        """
        form = {key: str(value) for key, value in (await request.form()).items()}
        store = _store_for(paths.db_path())
        slug = load_settings().slug
        try:
            values = settings_form.parse(form)
        except settings_form.BadInput as exc:
            return _dashboard(request, error=str(exc), status_code=400)
        before = store.saved_settings(slug)
        store.save_settings(slug, values, now=datetime.now())
        try:
            load_settings()
        except ConfigError as exc:
            store.save_settings(
                slug, {key: before.get(key) for key in values}, now=datetime.now()
            )
            return _dashboard(request, error=f"Nicht gespeichert: {exc}", status_code=400)
        return _dashboard(request, message="Einstellungen gespeichert.")

    # --- Watchlist (Ticket 06) ---------------------------------------------

    def _watchlist_page(
        request: Request,
        message: str | None = None,
        only: str = "",
        undo: int | None = None,
        kind: str = "",
        sort: str = "",
        existing: int | None = None,
        already: str = "",
        series: int | None = None,
        medium: str = "",
        undo_other: other_medium.Undo | None = None,
    ) -> HTMLResponse:
        settings = load_settings()
        store = _store_for(paths.db_path())
        # Der aufgeloeste Schluessel, nicht der aus der Adresse: die Seite soll
        # auch bei einem Tippfehler die Reihenfolge anzeigen, die sie benutzt.
        order, chosen = sorting.chosen(sorting.WATCHLIST, sort)
        rows = watchlist.entries(store, settings, sort=order.slug)
        # Die Auswahl aus der ganzen Liste, der Filter danach (#85): sonst
        # verschwände mit dem Filter die Möglichkeit, ihn zu wechseln.
        series_choices = watchlist.series_choices(rows)
        medium_choices = watchlist.medium_choices(rows)
        wanted = _wanted_medium(medium)
        if series is not None:
            rows = [e for e in rows if e.series is not None and e.series.id == series]
        if wanted is not None:
            rows = [e for e in rows if e.exists_as(wanted)]
        kept = {"series": str(series) if series is not None else "", "medium": wanted or ""}
        open_count = sum(1 for entry in rows if entry.needs_choice)
        only_unsure = only == UNSURE
        return TEMPLATES.TemplateResponse(
            request,
            "watchlist.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "entries": [e for e in rows if e.needs_choice] if only_unsure else rows,
                # Der Hammer-Knopf je Zeile: ob gerade ein Steckbrief entsteht
                # (26.09.2026) — ein Zugriff fuer die ganze Liste, wie beim
                # engen Lauf.
                "portrait_jobs_by_book": {
                    e.book_id: portrait_jobs.state(("book", e.book_id)) for e in rows
                },
                "message": message,
                "open_choices": open_count,
                "only_unsure": only_unsure,
                "closings": watchlist.CLOSINGS,
                "icons": symbols.RELATION_ICONS,
                "undo": watchlist.undo_for(store, settings.slug, undo, kind) if undo else None,
                "undo_other": undo_other,
                "existing": watchlist.existing_notice(
                    store, settings.slug, existing, already_watched=already == "1"
                ),
                # Dieselbe Statuszeile wie auf der Startseite (`_status_bar.html`):
                # die Watchlist ist genau der Ort, an dem man "nur die Quellen
                # dazu abfragen" will, ohne erst auf die Uebersicht zu wechseln.
                "status": home.last_run_status(store, settings.slug, datetime.now()),
                "run_state": launcher.state(store, settings.slug),
                "orders": sorting.WATCHLIST,
                "sort": order.slug,
                "series_choices": series_choices,
                "series": series,
                "medium_choices": medium_choices,
                "medium": wanted or "",
                "followed_series": series_watch.followed(store, settings.slug),
                "links": {
                    "everything": _link("/watchlist", sort=chosen),
                    "all": _link("/watchlist", sort=chosen, **kept),
                    "unsure": _link("/watchlist", only=UNSURE, sort=chosen, **kept),
                },
            },
        )

    @app.get("/watchlist", response_class=HTMLResponse)
    def watchlist_page(
        request: Request,
        only: str = "",
        undo: int | None = None,
        kind: str = "",
        sort: str = "",
        existing: int | None = None,
        already: str = "",
        old_only: str = Query("", alias="nur"),
        old_sort: str = Query("", alias="sortiert"),
        series: str = "",
        medium: str = "",
        undo_other: int | None = None,
        was: str = "",
    ) -> HTMLResponse:
        # `nur=unklar` und `sortiert` sind die alten Namen (#70); ein
        # Lesezeichen führt weiter zur selben Liste.
        only = only or (UNSURE if old_only == "unklar" else "")
        sort = sort or old_sort
        try:
            return _watchlist_page(
                request, only=only, undo=undo, kind=kind, sort=sort,
                existing=existing, already=already,
                # „Alle Reihen" schickt einen leeren Wert.
                series=int(series) if series.isdigit() else None,
                # `medium` ist hier das Medium der Antwort, kein Filter.
                medium="" if undo_other else medium,
                undo_other=other_medium.undo_for(
                    _store_for(paths.db_path()), undo_other, kind, medium, was)
                if undo_other else None,
            )
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )

    @app.post("/watchlist/add")
    def watchlist_add(title: str = Form(...), author: str = Form("")) -> RedirectResponse:
        # Die Anfrage selbst sucht nichts (ADR 3) — sie stoesst einen engen
        # Lauf an, und der sucht im Hintergrund. "Gesucht wird beim naechsten
        # Lauf" war die ehrliche Auskunft, solange es nur den grossen gab
        # (Ticket 51).
        if not title.strip():
            return RedirectResponse("/watchlist", status_code=303)
        settings = load_settings()
        added = watchlist.add(
            _store_for(paths.db_path()),
            settings.slug,
            title=title,
            author=author,
            now=datetime.now(),
        )
        book_id = added.book_id
        rechecker.start(book_id)
        # Und gleich ein Steckbrief dazu (#38, #48): das Tor beschreibt nur
        # Funde, und ein Watchlist-Titel ist keiner. Er ruht auf Titel und
        # Autor:in, denn mehr gibt es in dieser Sekunde nicht.
        portrait_jobs.start(("book", book_id))
        # Gab es das Buch schon, sagt die Liste es: sonst hält die Leserin es für
        # neu und wundert sich, dass es zugleich im Besitz ist.
        if added.existed:
            target = _link(
                "/watchlist",
                existing=str(book_id),
                already="1" if added.already_watched else "",
            )
            return RedirectResponse(target, status_code=303)
        return RedirectResponse("/watchlist", status_code=303)

    @app.post("/watchlist/{book_id}/active")
    def watchlist_active(
        book_id: int, active: str = Form(""), back: str = Form("/watchlist")
    ) -> RedirectResponse:
        """Pausieren und fortsetzen — nie loeschen (ADR 18)."""
        settings = load_settings()
        store = _store_for(paths.db_path())
        wanted = active == "1"
        if wanted:
            store.put_relation(
                settings.slug, book_id, str(RelationKind.WATCHING), now=datetime.now()
            )
            watchlist.watch_again(store, settings.slug, book_id, now=datetime.now())
        else:
            store.deactivate_relation(
                settings.slug, book_id, str(RelationKind.WATCHING), now=datetime.now()
            )
        return RedirectResponse(_page_back(back), status_code=303)

    @app.post("/book/{book_id}/restrict")
    def book_restrict(book_id: int, restrict: str = Form("")) -> RedirectResponse:
        """An welchen Quellen dieses Buch geprueft wird.

        Auf der Buchseite und nicht mehr in der Watchlist-Zeile: das ist eine
        **Einstellung**, keine Handlung, und sie stand dort im selben Menue
        wie die Abschluesse — was aus dem Menue eine Resterampe machte
        (docs/research/row-actions-and-overflow-menus.md, Ticket 48).
        """
        settings = load_settings()
        # Leer heisst "alle eingeschalteten Quellen", nicht "keine". Ein
        # unbekannter Wert scheitert in der Validierung des Ladens (Ticket 05).
        watchlist.set_restriction(
            _store_for(paths.db_path()),
            settings.slug,
            book_id,
            restrict or None,
            now=datetime.now(),
        )
        return RedirectResponse(f"/book/{book_id}", status_code=303)

    @app.post("/watchlist/{book_id}/recheck")
    def watchlist_recheck(
        request: Request, book_id: int, back: str = "/watchlist"
    ) -> HTMLResponse:
        """Genau diesen einen Eintrag jetzt pruefen (Ticket 51).

        Wer gerade bestaetigt, berichtigt oder aufgenommen hat, wartet sonst
        bis zum naechsten grossen Lauf — und der kann an diesem Titel schon
        vorbei sein.
        """
        rechecker.start(book_id)
        return _entry_row(request, book_id, back=back)

    @app.get("/watchlist/{book_id}/recheck")
    def watchlist_recheck_status(
        request: Request, book_id: int, back: str = "/watchlist"
    ) -> HTMLResponse:
        """Dasselbe Fragment, das der POST liefert — htmx fragt hier nach."""
        return _entry_row(request, book_id, back=back)

    def _entry_row(request: Request, book_id: int, back: str = "/watchlist") -> HTMLResponse:
        """Die eine Zeile, frisch gelesen, mit dem Stand ihres engen Laufs.

        Beide Routen liefern genau dieses Fragment, damit Knopf und Anzeige
        nicht auseinanderlaufen koennen — dieselbe Regel wie beim grossen Lauf.
        """
        settings = load_settings()
        store = _store_for(paths.db_path())
        entry = next(
            (e for e in watchlist.entries(store, settings) if e.book_id == book_id), None
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="kein solcher Eintrag")
        return TEMPLATES.TemplateResponse(
            request,
            "_watchlist_row.html",
            {
                "entry": entry,
                "check": rechecker.state(book_id),
                "now": datetime.now(),
                "settings": settings,
                "closings": watchlist.CLOSINGS,
                "icons": symbols.RELATION_ICONS,
                "portrait_jobs_by_book": {book_id: portrait_jobs.state(("book", book_id))},
                # Die nachgeladene Zeile muss wissen, auf welcher Seite sie steht:
                # sonst fuehrt der Weg zurueck von der Startseite auf die
                # Watchlist (#22).
                "back": _page_back(back),
            },
        )

    def _page_back(target: str) -> str:
        """Startseite oder Watchlist — ein Formularfeld ist kein Ziel.

        Beide Seiten zeigen dieselbe Zeile mit denselben Zeichen (#22), und nach
        einer Entscheidung soll man dort stehen, wo man sie getroffen hat.
        """
        return "/" if target == "/" else "/watchlist"

    def _wanted_medium(value: str) -> Medium | None:
        """Der Filter nach Typ. Ein unbekannter filtert nichts, wie eine
        unbekannte Reihenfolge."""
        return Medium(value) if value in set(Medium) else None

    def _wanted_place(value: str) -> str | None:
        """Der Filter nach Ort: Bibliothek oder Shop."""
        return value if value in dict(triage.PLACES) else None

    def _media(answer: str) -> tuple[Medium, ...]:
        """Die Antwort auf „Was hast du davon?" (ADR 46)."""
        if answer not in MEDIA_ANSWERS:
            raise HTTPException(status_code=400, detail="unbekanntes Medium")
        return MEDIA_ANSWERS[answer]

    @app.post("/watchlist/{book_id}/finish")
    def watchlist_finish(
        book_id: int, kind: str = Form(...), back: str = Form("/watchlist"),
        media: str = Form(""),
    ) -> RedirectResponse:
        """Gekauft, oder nicht mehr interessant — und damit von der Liste.

        Setzt die Beziehung **und** legt das Beobachten still. Beides einzeln
        zu tun war der Mangel: ``owned`` stand neben einem aktiven
        ``watching``, und das Buch wurde weiter gemeldet (Ticket 48).
        """
        watchlist.finish(
            _store_for(paths.db_path()),
            load_settings().slug,
            book_id,
            kind,
            now=datetime.now(),
            media=_media(media),
        )
        # Der Weg zurueck steht danach ueber der Liste: die zwei Zeichen stehen
        # jetzt offen in der Zeile statt hinter einem Menue, und eine Handlung
        # ohne Nachfrage braucht einen Weg zurueck (ADR 30, #22).
        target = _page_back(back)
        return RedirectResponse(f"{target}?undo={book_id}&kind={kind}", status_code=303)

    @app.post("/watchlist/undo")
    def watchlist_undo(
        book_id: int = Form(...), kind: str = Form(...), back: str = Form("/watchlist")
    ) -> RedirectResponse:
        """Einen Abschluss zuruecknehmen — der Eintrag steht wieder auf der Liste.

        Stillgelegt, nicht geloescht (ADR 18): ``owned`` bleibt als Zeile
        stehen und ruht, ``watching`` gilt wieder.
        """
        watchlist.unfinish(
            _store_for(paths.db_path()),
            load_settings().slug,
            book_id,
            kind,
            now=datetime.now(),
        )
        return RedirectResponse(_page_back(back), status_code=303)

    @app.post("/watchlist/{book_id}/confirm")
    def watchlist_confirm(
        book_id: int, source: str = Form(...), url: str = Form(...)
    ) -> RedirectResponse:
        """Eine unklare Zuordnung von Hand festmachen.

        Das ist der Vorgang, der im Texteditor und im Gespraech gleichermassen
        schlecht ist: eine URL suchen und in eine YAML kleben. Hier ist es ein
        Klick, und das Ergebnis heisst ``confirmed`` statt ``linked`` — ein
        Mensch hat entschieden, keine Heuristik.
        """
        _store_for(paths.db_path()).put_book_source(
            book_id,
            source,
            outcome=str(LinkOutcome.CONFIRMED),
            url=url,
            resolved_at=datetime.now(),
            reason="von Hand bestätigt",
        )
        return RedirectResponse("/watchlist", status_code=303)

    def _back(target: str) -> str:
        """Nur zurueck auf die Watchlist — ein Formularfeld ist kein Ziel.

        Ohne die Pruefung liesse sich ueber ein untergeschobenes Feld auf eine
        fremde Adresse umleiten.
        """
        target = OLD_WATCHLIST_BACK.get(target, target)
        return target if target in ("/watchlist", WATCHLIST_UNSURE) else "/watchlist"

    @app.post("/series/{series_id}/watch")
    def series_watch_toggle(
        series_id: int, watch: str = Form("1"), back: str = Form("/watchlist")
    ) -> RedirectResponse:
        """Eine Reihe beobachten oder nicht mehr (#85). Gesucht wird nichts:
        die Bände stehen danach auf der Watchlist, der nächste Lauf prüft sie
        (ADR 3)."""
        store = _store_for(paths.db_path())
        settings = load_settings()
        if watch == "1":
            series_watch.watch(store, settings.slug, series_id, now=datetime.now())
        else:
            series_watch.unwatch(store, settings.slug, series_id, now=datetime.now())
        return RedirectResponse(_series_back(back), status_code=303)

    def _series_back(target: str) -> str:
        """Zurück auf die Seite, von der aus beobachtet wurde — nur eine eigene."""
        return target if SERIES_BACK.fullmatch(target) else "/watchlist"

    @app.post("/watchlist/{book_id}/rename")
    def watchlist_rename(
        book_id: int, title: str = Form(...), author: str = Form("")
    ) -> RedirectResponse:
        """Den Titel berichtigen, unter dem ein Buch gefuehrt wird (ADR 27).

        Die erste Bearbeitungsmoeglichkeit, die die Watchlist ueberhaupt hat.
        Sieben Titel mussten am 6.9. korrigiert werden, und jede einzelne
        Korrektur lief ueber SQL von Hand — ein Hinweis ohne Abhilfe waere
        nur ein Vorwurf gewesen.
        """
        store = _store_for(paths.db_path())
        if store.rename_book(book_id, title=title, author=author or None):
            # Der Sinn der Berichtigung ist, dass gesucht wird — und zwar
            # jetzt, nicht beim naechsten grossen Lauf (Ticket 51).
            rechecker.start(book_id)
        return RedirectResponse("/watchlist", status_code=303)

    @app.post("/watchlist/{book_id}/missing")
    def watchlist_missing(book_id: int, title: str = Form(...)) -> RedirectResponse:
        """„Kenne ich" — und das haelt.

        Gemerkt wird der Titel, nicht das Buch: nach einer Umbenennung ist es
        eine neue Behauptung ueber eine neue Eingabe, und der Hinweis kommt
        wieder (ADR 27).
        """
        store = _store_for(paths.db_path())
        settings = load_settings()
        relations = store.relations_of(settings.slug, book_id)
        # An die Beziehung, aus der die Zeile stammt: beobachtet sie nur das
        # andere Medium eines Buchs, das sie hat, ist es `owned` (ADR 46).
        kind = next(
            (r.kind for r in relations
             if r.kind == str(RelationKind.OWNED) and r.active
             and (other := other_medium_of(r)) and other[1] == OTHER_WATCHED),
            str(RelationKind.WATCHING),
        )
        existing = next((r for r in relations if r.kind == kind), None)
        details = json.loads(existing.details or "{}") if existing else {}
        details["known_missing"] = title
        store.set_relation_details(settings.slug, book_id, kind, details, now=datetime.now())
        return RedirectResponse("/watchlist", status_code=303)

    @app.post("/watchlist/{book_id}/assign")
    def watchlist_assign(
        book_id: int,
        source: str = Form(...),
        url: str = Form(""),
        action: str = Form(...),
        back: str = Form("/watchlist"),
    ) -> RedirectResponse:
        """Bestaetigen, ablehnen, oder eine Ablehnung zuruecknehmen.

        Auf der Watchlist und nicht auf einer eigenen Seite: der Titel, wie die
        Leserin ihn geschrieben hat, steht beim Entscheiden direkt darueber
        (Ticket 41).
        """
        store = _store_for(paths.db_path())
        now = datetime.now()
        if action == "confirm" and url:
            assignments.confirm(store, book_id, source, url, now)
            # Bestaetigt heisst: die Adresse steht. Der Preis dazu soll nicht
            # bis zum naechsten grossen Lauf warten (Ticket 51).
            rechecker.start(book_id)
        elif action == "none":
            assignments.reject_all(store, book_id, source, now)
        elif action == "restore":
            assignments.restore(store, book_id, source, now)
        # Dorthin zurueck, wo entschieden wurde. Vorher stand hier fest
        # ``?only=unsure``: wer aus der vollen Liste heraus bestaetigte, landete
        # danach in der gefilterten — und sah seinen Eintrag nicht mehr.
        target = _back(back)
        # War es die letzte offene Frage, fuehrt der Filter in eine leere
        # Liste. Das ist kein Fehler, aber eine Sackgasse: die Seite sagt
        # "Nichts offen" und verlangt einen weiteren Klick, um wieder etwas
        # zu sehen. Dann lieber gleich die ganze Liste.
        if target == WATCHLIST_UNSURE and not any(
            entry.needs_choice for entry in watchlist.entries(store, load_settings())
        ):
            target = "/watchlist"
        return RedirectResponse(target, status_code=303)


    # --- Buchseite (Ticket 07) ---------------------------------------------

    def _has_relation(store: Store, slug: str, book_id: int | None) -> bool:
        return book_id is not None and any(
            row.active for row in store.relations_of(slug, book_id)
        )

    @app.get("/work/{ref}", response_class=HTMLResponse)
    def work_page(request: Request, ref: str) -> HTMLResponse:
        """Eine Seite je Werk (#111, ADR 42), genannt nach einer Ausgabe.

        ``ref`` ist eine ISBN oder, für einen Fund ohne, ``quelle:nummer``.
        Gibt es zur Ausgabe ein Buch mit geltender Beziehung, ist es die
        Buchseite, sonst die des Funds — beide mit allen Ausgaben und Quellen
        des Werks. Diese Adresse leitet nie weiter: die alten tun es hierher.
        """
        settings = load_settings()
        store = _store_for(paths.db_path())
        if ":" in ref:
            source, _, item_id = ref.partition(":")
            return _discovery_page(request, source, item_id)
        book_id = store.book_by_isbn(ref)
        if _has_relation(store, settings.slug, book_id):
            assert book_id is not None
            return _book_page(request, book_id)
        seen = store.sightings_by_isbn(settings.slug, [ref]).get(ref) or []
        if not seen:
            # Ein Buch ohne Beobachtung — etwa frisch aus dem Saatgut — ist
            # trotzdem eine Seite: die Buchseite.
            if book_id is not None:
                return _book_page(request, book_id)
            raise HTTPException(status_code=404, detail="keine solche Ausgabe")
        newest = max(seen, key=lambda o: (o.observed_at is not None, o.observed_at or 0))
        return _discovery_page(request, newest.source, newest.source_item_id)

    @app.get("/book/{book_id}", response_class=HTMLResponse)
    def book_page(request: Request, book_id: int) -> Response:
        """Mit ISBN dauerhaft zur Werkseite (ADR 42); ohne bleibt diese Adresse."""
        store = _store_for(paths.db_path())
        found = store.book(book_id)
        if found is not None and found.isbn:
            return RedirectResponse(f"/work/{found.isbn}", status_code=301)
        return _book_page(request, book_id)

    def _book_page(request: Request, book_id: int) -> HTMLResponse:
        try:
            settings = load_settings()
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )
        store = _store_for(paths.db_path())
        page = book.build(store, settings, book_id)
        if page is None:
            raise HTTPException(status_code=404, detail="kein solches Buch")
        return TEMPLATES.TemplateResponse(
            request,
            "book.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "page": page,
                "kinds": book.KINDS,
                "icons": symbols.RELATION_ICONS,
                "restrictions": watchlist.RESTRICTIONS,
                "price_points": book.price_points(page.history),
                "portrait_job": portrait_jobs.state(("book", book_id)),
                "run_in_progress": _run_in_progress(store, settings),
                "sharpening": sharpening.build(store, settings, book_id),
                "editions": editions.build(store, settings, page.isbn),
            },
        )

    @app.post("/book/{book_id}/portrait")
    def book_portray(
        request: Request, book_id: int, again: str = "",
        dom_id: str = "portrait-status", compact: bool = False,
    ) -> Response:
        """Den Steckbrief dieses Buchs anlegen lassen (#45).

        Im Hintergrund wie das Urteil. Gibt es schon einen, kostet der Klick
        keinen Aufruf: dasselbe Buch trägt immer denselben Steckbrief — es sei
        denn, die Leserin bittet mit ``again=1`` ausdrücklich um einen neuen.
        """
        _start_portrait(("book", book_id), again)
        return _portrait_status(
            request, ("book", book_id), f"/book/{book_id}/portrait",
            dom_id=dom_id, compact=compact,
        )

    @app.get("/book/{book_id}/portrait")
    def book_portray_status(
        request: Request, book_id: int, dom_id: str = "portrait-status",
        compact: bool = False,
    ) -> Response:
        """Hier fragt die Seite nach, solange der Steckbrief entsteht."""
        return _portrait_status(
            request, ("book", book_id), f"/book/{book_id}/portrait",
            dom_id=dom_id, compact=compact,
        )

    @app.post("/book/{book_id}/edit")
    def book_edit(
        book_id: int,
        title: str = Form(...),
        author: str = Form(""),
    ) -> RedirectResponse:
        """Titel und Autor:in von der Buchseite aus aendern (ADR 27).

        Bisher gab es das Umbenennen nur auf der Watchlist, und dort nur,
        wenn keine Quelle den Titel fand. Es ist aber eine Eigenschaft
        *dieses Buchs*.

        Aendert sich der Titel, fallen die Zuordnungen weg und der enge Lauf
        sucht sofort neu (Ticket 51). Die Notiz bleibt unberuehrt: sie kommt
        aus der Watchlist-Datei und geht in keine Entscheidung ein.
        """
        store = _store_for(paths.db_path())
        if store.rename_book(book_id, title=title, author=author or None):
            rechecker.start(book_id)
        return RedirectResponse(f"/book/{book_id}", status_code=303)

    @app.post("/book/{book_id}/series")
    def book_series(
        book_id: int, name: str = Form(""), volume: str = Form("")
    ) -> RedirectResponse:
        """Die Reihe dieses Buchs von Hand setzen oder zurücknehmen (ADR 45).

        Je ISBN wie jede Herkunft; ein Buch ohne ISBN bekommt das Formular
        nicht, und hier ändert sich dann nichts.
        """
        store = _store_for(paths.db_path())
        book_row = store.book(book_id)
        if book_row is None:
            raise HTTPException(status_code=404, detail="kein solches Buch")
        if book_row.isbn:
            store.assign_series(book_row.isbn, name, book_row.author, volume)
        return RedirectResponse(f"/book/{book_id}", status_code=303)

    @app.post("/book/{book_id}/recheck")
    def book_recheck(request: Request, book_id: int) -> HTMLResponse:
        """Diesen einen Eintrag jetzt pruefen — von seiner eigenen Seite aus.

        Den engen Lauf gab es bisher nur im Menue der Watchlist-Zeile
        (Ticket 51). Gebraucht wird er hier: wer gerade einen Titel berichtigt
        oder eine Zuordnung bestaetigt hat, steht auf der Buchseite.
        """
        rechecker.start(book_id)
        return _book_status(request, book_id)

    @app.get("/book/{book_id}/recheck")
    def book_recheck_status(request: Request, book_id: int) -> HTMLResponse:
        """Dasselbe Fragment, das der POST liefert — htmx fragt hier nach."""
        return _book_status(request, book_id)

    def _book_status(request: Request, book_id: int) -> HTMLResponse:
        settings = load_settings()
        page = book.build(_store_for(paths.db_path()), settings, book_id)
        if page is None:
            raise HTTPException(status_code=404, detail="kein solches Buch")
        return TEMPLATES.TemplateResponse(
            request,
            "_book_status.html",
            {
                "page": page,
                "check": rechecker.state(book_id),
                "now": datetime.now(),
                "settings": settings,
            },
        )

    @app.post("/book/{book_id}/relation")
    def book_relation(
        book_id: int, kind: str = Form(...), active: str = Form(""), media: str = Form("")
    ) -> RedirectResponse:
        """Eine Beziehung setzen oder stilllegen.

        ``media`` gehört zu *Hab ich*; ``none`` heißt dort „hab ich nicht mehr".

        Stilllegen statt loeschen: dass ein Buch einmal beobachtet wurde, ist
        selbst eine Auskunft (ADR 18).
        """
        store, settings = _store_for(paths.db_path()), load_settings()
        gone = media == "none"
        book.set_relation(store, settings, book_id, kind, active=active == "1" and not gone,
                          now=datetime.now(), media=_media("" if gone else media))
        # Nachschärfen braucht den Steckbrief (#51). Wer *Mag ich* oder *Doof*
        # sagt und ein Profil hat, bekommt ihn im Hintergrund; gibt es ihn
        # schon, kostet das nichts.
        if (
            active == "1"
            and kind in (str(RelationKind.LIKED), str(RelationKind.DISLIKED))
            and store.reading_profile(settings.slug) is not None
        ):
            portrait_jobs.start(("book", book_id))
        return RedirectResponse(f"/book/{book_id}", status_code=303)

    # --- Nachschärfen (#51) --------------------------------------------------

    def _sharpen(book_id: int, action) -> RedirectResponse:
        try:
            action(_store_for(paths.db_path()), load_settings())
        except intake.IntakeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(f"/book/{book_id}#sharpening", status_code=303)

    @app.post("/book/{book_id}/sharpen/liked")
    def sharpen_liked(
        book_id: int, family: str = Form(...), on: str = Form("")
    ) -> RedirectResponse:
        """Ein Merkmal oder Erzählmuster dieses Buchs antippen — oder lösen."""
        return _sharpen(book_id, lambda store, settings: sharpening.set_liked(
            store, settings, book_id, family, on=on == "1", now=datetime.now()))

    @app.post("/book/{book_id}/sharpen/boost")
    def sharpen_boost(
        book_id: int, family: str = Form(...), on: str = Form("")
    ) -> RedirectResponse:
        """Ein gemochtes Merkmal verstärken — oder die Verstärkung zurücknehmen."""
        return _sharpen(book_id, lambda store, settings: sharpening.set_boosted(
            store, settings, book_id, family, on=on == "1", now=datetime.now()))

    @app.post("/book/{book_id}/sharpen/counterweight")
    async def sharpen_counterweight(request: Request, book_id: int) -> RedirectResponse:
        """Gegengewichte aus einem *Doof*-Buch; je Familie ihr Umfang.

        Asynchron nur, um die Felder `scope-<familie>` zu lesen, deren Namen
        vorher niemand kennt. Die Arbeit selbst läuft im Threadpool wie in jeder
        anderen Route — sonst hielte der Zugriff auf SQLite alle Anfragen an.
        """
        form_data = await request.form()
        scopes = {
            str(f): str(form_data.get(f"scope-{f}") or GENERAL)
            for f in form_data.getlist("family")
        }
        return await run_in_threadpool(
            _sharpen, book_id, lambda store, settings: sharpening.add_counterweights(
                store, settings, book_id, scopes, now=datetime.now()))

    @app.post("/book/{book_id}/sharpen/counterweight/remove")
    def sharpen_counterweight_remove(book_id: int, family: str = Form(...)) -> RedirectResponse:
        """Ein Gegengewicht aus diesem *Doof*-Buch zurücknehmen (#51)."""
        return _sharpen(book_id, lambda store, settings: sharpening.remove_counterweight(
            store, settings, book_id, family, now=datetime.now()))

    @app.post("/book/{book_id}/sharpen/reasons")
    async def sharpen_reasons(request: Request, book_id: int) -> RedirectResponse:
        """Deine Sicht auf ein gelesenes Buch: was nicht stimmt, was fehlte (#79).

        Asynchron nur, um die mehrfachen Felder zu lesen, wie beim Gegengewicht.
        """
        form_data = await request.form()
        drop = [str(f) for f in form_data.getlist("drop")]
        add = [str(f) for f in form_data.getlist("add")]
        return await run_in_threadpool(
            _sharpen, book_id, lambda store, settings: sharpening.set_reasons(
                store, settings, book_id, drop, add, now=datetime.now()))

    @app.post("/book/{book_id}/stars")
    def book_stars(book_id: int, stars: str = Form("")) -> RedirectResponse:
        """Die eigenen Sterne der Leserin setzen — oder zurücknehmen.

        Ein leeres Feld nimmt zurück und schreibt keine Null: "nicht bewertet"
        und "passt überhaupt nicht" sind zwei verschiedene Auskünfte.
        """
        try:
            value = int(stars) if stars else None
        except ValueError:
            raise HTTPException(status_code=400, detail="keine Sternzahl") from None
        try:
            book.set_stars(
                _store_for(paths.db_path()), load_settings(), book_id, value, now=datetime.now()
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(f"/book/{book_id}", status_code=303)

    # --- Die Seite zu einem Fund (Issue #9) ---------------------------------

    @app.get("/discovery/{source}/{item_id}", response_class=HTMLResponse)
    def discovery_page(request: Request, source: str, item_id: str) -> Response:
        """Die Buchseite ohne das, was es vor einer Entscheidung nicht gibt.

        Sobald der Fund eine Buch-Zeile mit einer *geltenden* Beziehung hat,
        ist die Buchseite die reichere Ansicht — dann fuehrt diese Adresse
        dorthin, statt eine aermere Fassung desselben Buchs zu zeigen.

        Auf die Beziehung kommt es an, nicht auf die Zeile: eine
        zurueckgenommene Entscheidung legt sie stumm und laesst Buch und
        Verknuepfung stehen (ADR 18). Der Fund steht danach wieder im Stapel,
        und sein Titel muss dorthin fuehren, wo ueber ihn entschieden wird —
        nicht auf eine Buchseite, auf der nichts mehr gilt. Die Frage nach der
        Beziehung bindet die Weiterleitung ausserdem ans Profil; die
        Nummernsuche allein tut das nicht.
        """
        settings = load_settings()
        store = _store_for(paths.db_path())
        book_id = store.book_by_source_item(source, item_id)
        if _has_relation(store, settings.slug, book_id):
            assert book_id is not None
            found = store.book(book_id)
            target = (
                f"/work/{found.isbn}" if found is not None and found.isbn else f"/book/{book_id}"
            )
            return RedirectResponse(target, status_code=303)
        seen = store.observations_for_item(settings.slug, source, item_id, limit=1)
        if seen and seen[0].isbn:
            # Mit ISBN gehört der Fund zu einem Werk, und das hat eine Seite (ADR 42).
            return RedirectResponse(f"/work/{seen[0].isbn}", status_code=301)
        return _discovery_page(request, source, item_id)

    def _discovery_page(request: Request, source: str, item_id: str) -> HTMLResponse:
        settings = load_settings()
        store = _store_for(paths.db_path())
        page = discovery.build(store, settings, source, item_id)
        if page is None:
            raise HTTPException(status_code=404, detail="kein solcher Fund")
        return TEMPLATES.TemplateResponse(
            request,
            "discovery.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "page": page,
                "actions": triage.ACTIONS,
                "icons": symbols.RELATION_ICONS,
                "portrait_job": portrait_jobs.state(("item", source, item_id)),
                "run_in_progress": _run_in_progress(store, settings),
                "editions": editions.build(store, settings, page.isbn),
            },
        )

    @app.post("/discovery/{source}/{item_id}/series", response_class=HTMLResponse)
    def discovery_series(source: str, item_id: str, series_id: int = Form(...)) -> HTMLResponse:
        """Einen Fund der Reihe zuordnen, deren Autor:in Beobachten folgt (ADR 45).

        Der Knopf zu „vielleicht ein neuer Band der …“: von Hand, wie auf der
        Buchseite; ohne Band, den kennt nur sie. Zurück kommt die Zeile, die
        ihn ersetzt.
        """
        store = _store_for(paths.db_path())
        settings = load_settings()
        seen = store.observations_for_item(settings.slug, source, item_id, limit=1)
        row = store.series_row(series_id)
        if not seen or row is None or not seen[0].isbn:
            raise HTTPException(status_code=404, detail="kein solcher Fund")
        store.assign_series(seen[0].isbn, row.name, seen[0].author, None)
        return HTMLResponse(
            f'<span class="basis-full text-xs text-soft">als Band der {html.escape(row.name)} '
            "zugeordnet</span>"
        )

    @app.post("/discovery/{source}/{item_id}/portrait")
    def discovery_portray(
        request: Request, source: str, item_id: str, again: str = "",
        dom_id: str = "portrait-status", compact: bool = False,
    ) -> Response:
        """Einen Fund beschreiben lassen — derselbe Weg wie auf der Buchseite (#48)."""
        key = ("item", source, item_id)
        _start_portrait(key, again)
        return _portrait_status(
            request, key, f"/discovery/{source}/{item_id}/portrait",
            dom_id=dom_id, compact=compact,
        )

    @app.get("/discovery/{source}/{item_id}/portrait")
    def discovery_portray_status(
        request: Request, source: str, item_id: str,
        dom_id: str = "portrait-status", compact: bool = False,
    ) -> Response:
        key = ("item", source, item_id)
        return _portrait_status(
            request, key, f"/discovery/{source}/{item_id}/portrait",
            dom_id=dom_id, compact=compact,
        )

    # --- Triage (Ticket 08) -------------------------------------------------

    @app.get("/suggestions", response_class=HTMLResponse)
    def triage_page(
        request: Request,
        reason: str = "",
        sort: str = "",
        old_reason: str = Query("", alias="anlass"),
        old_sort: str = Query("", alias="sortiert"),
        medium: str = "",
        place: str = "",
    ) -> HTMLResponse:
        # `anlass` ist der alte Name des Filters (#57), `sortiert` der der
        # Sortierung (#70); eine Adresse als Lesezeichen führt weiter zum
        # selben Stapel.
        reason = reason or old_reason
        # Der Filter „Bibliothekslisten" ging in „Wo: Bibliothek" auf.
        if reason == "library_list":
            reason, place = "", "library"
        sort = sort or old_sort
        try:
            settings = load_settings()
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )
        order, chosen = sorting.chosen(sorting.SUGGESTIONS, sort)
        wanted, where = _wanted_medium(medium), _wanted_place(place)
        pile = triage.pending(
            _store_for(paths.db_path()),
            settings,
            reason=reason or None,
            sort=order.slug,
            limit=settings.suggestions_shown,
            medium=wanted,
            place=where,
        )
        return TEMPLATES.TemplateResponse(
            request,
            "triage.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                **_pile_rows(pile, portrait_jobs),
                "reason": reason,
                "medium": wanted or "",
                "place": where or "",
                "orders": sorting.SUGGESTIONS,
                "sort": order.slug,
                # Das Formular schickt es mit, damit die Entscheidung in
                # derselben Reihenfolge endet, in der sie getroffen wurde.
                "chosen": chosen,
                # Ein Filter wirft die Sortierung nicht weg und umgekehrt.
                "links": {
                    "everything": _link("/suggestions", sort=chosen),
                    "all": _link("/suggestions", sort=chosen, medium=wanted or "",
                                 place=where or ""),
                    **{
                        origin: _link("/suggestions", reason=origin, sort=chosen,
                                      medium=wanted or "", place=where or "")
                        for origin in ("profile_author", "genre_category")
                    },
                },
            },
        )

    @app.post("/suggestions/more", response_class=HTMLResponse)
    def triage_more(
        request: Request,
        shown: list[str] = _SHOWN,
        reason: str = Form(""),
        sort: str = Form(""),
        medium: str = Form(""),
        place: str = Form(""),
    ) -> HTMLResponse:
        """Die nächsten zehn Vorschläge, angehängt unter die sichtbaren (#115).

        Der Knopf schickt die Schlüssel der Zeilen mit, die schon dastehen —
        keine Seitenzahl: eine Entscheidung dazwischen hätte die Zählung
        verschoben. Die Antwort ersetzt den Knopf: neue Zeilen und, wenn noch
        etwas kommt, ein neuer Knopf.
        """
        order, chosen = sorting.chosen(sorting.SUGGESTIONS, sort)
        pile = triage.pending(
            _store_for(paths.db_path()),
            load_settings(),
            reason=reason or None,
            sort=order.slug,
            skip=frozenset(shown),
            medium=_wanted_medium(medium),
            place=_wanted_place(place),
        )
        return TEMPLATES.TemplateResponse(
            request,
            "_suggestion_more.html",
            {**_pile_rows(pile, portrait_jobs), "reason": reason, "chosen": chosen},
        )

    @app.post("/suggestions/decide")
    def triage_decide(
        kind: str = Form(...),
        keys: list[str] = _SELECTED,
        reason: str = Form(""),
        sort: str = Form(""),
        back: str = Form("/suggestions"),
        old_sort: str = Form("", alias="sortiert"),
        medium: str = Form(""),
        media: str = Form(""),
        place: str = Form(""),
    ) -> RedirectResponse:
        """Eine Entscheidung auf die Auswahl anwenden.

        Alle drei schreiben eine Beziehung auf Buchebene — "verworfen" ist
        keine Loeschung, sondern eine Aussage ueber das Buch, und sie gilt
        dadurch bei *jeder* Quelle statt nur fuer eine Produktnummer (ADR 18).

        Zurueck dorthin, wo entschieden wurde: von der Startseite aus auf die
        Startseite, mit dem Angebot, es rueckgaengig zu machen — ein Klick
        ohne Nachfrage braucht einen Weg zurueck (ADR 30). Von der Fundseite
        aus auf die Buchseite: der Fund *ist* jetzt ein Buch (ADR 18), und in
        den Stapel zurueckzuspringen hiesse, die eigene Entscheidung dort zu
        suchen, wo sie gerade verschwunden ist. Ein Formularfeld ist kein Ziel;
        was nicht zu diesen beiden Faellen passt, fuehrt in den Stapel.
        """
        sort = sort or old_sort  # der alte Name des Felds (#70)
        store = _store_for(paths.db_path())
        try:
            triage.decide(store, load_settings(), keys, kind, now=datetime.now(),
                          media=_media(media) if media else None)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # "buch" hieß der Rücksprung zur Buchseite bis #70; eine Seite, die
        # noch offen war, schickt ihn so.
        if back in ("book", "buch") and len(keys) == 1:
            source, _, item_id = keys[0].partition(":")
            book_id = store.book_by_source_item(source, item_id)
            if book_id is not None:
                return RedirectResponse(f"/book/{book_id}", status_code=303)
        if back == "/":
            if len(keys) == 1:
                return RedirectResponse(
                    "/?" + urlencode({"undo_discovery": keys[0], "discovery_kind": kind}),
                    status_code=303,
                )
            return RedirectResponse("/", status_code=303)
        # Filter *und* Reihenfolge ueberleben die Entscheidung: nach dem
        # Ausschliessen von drei Funden steht man sonst in einer anders
        # geordneten Liste als der, aus der man sie gewaehlt hat (#37).
        return RedirectResponse(
            _link(
                "/suggestions", reason=reason, sort=sorting.OLD_SLUGS.get(sort, sort),
                medium=_wanted_medium(medium) or "", place=_wanted_place(place) or "",
            ),
            status_code=303,
        )

    @app.post("/suggestions/{source}/{item_id}/decide", response_class=HTMLResponse)
    def triage_decide_one(
        source: str, item_id: str, kind: str = Form(...), media: str = Form("")
    ) -> HTMLResponse:
        """Genau diesen einen Fund entscheiden (Issue #9).

        Eine eigene Route statt eines Knopfes im grossen Formular: die Seite
        ist *ein* Formular, ein Absende-Knopf darin schickte die angehakte
        Auswahl statt seiner Zeile — und ein Knopf kann nicht gleichzeitig
        `kind` und `keys` senden. Also htmx, wie beim Lauf-Panel.

        Die Antwort ist leer: htmx tauscht die Zeile dagegen aus, und damit
        ist sie weg. Die Auswahl der uebrigen Zeilen bleibt unberuehrt.
        """
        try:
            decided = triage.decide(
                _store_for(paths.db_path()),
                load_settings(),
                [f"{source}:{item_id}"],
                kind,
                now=datetime.now(),
                media=_media(media) if media else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not decided:
            raise HTTPException(status_code=404, detail="kein solcher Fund")
        return HTMLResponse("")

    @app.post("/suggestions/undo")
    def triage_undo(
        key: str = Form(...), kind: str = Form(...), back: str = Form("/")
    ) -> RedirectResponse:
        """Eine Entscheidung zuruecknehmen: die Beziehung wird stillgelegt,
        nicht geloescht (ADR 18) — und der Fund steht wieder im Stapel."""
        home.undo(
            _store_for(paths.db_path()), load_settings(), key, kind, now=datetime.now()
        )
        return RedirectResponse("/" if back == "/" else "/suggestions", status_code=303)

    # --- Meine Bücher (#71) --------------------------------------------------

    @app.get("/owned/other", response_class=HTMLResponse)
    def other_medium_page(
        request: Request, undo_other: int | None = None, kind: str = "",
        medium: str = "", was: str = "",
    ) -> HTMLResponse:
        """Alle Angebote im anderen Medium (ADR 46)."""
        settings, store = load_settings(), _store_for(paths.db_path())
        found = other_medium.offers(store, settings, now=datetime.now())
        return TEMPLATES.TemplateResponse(
            request,
            "other_medium.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "offers": found,
                "heading": other_medium.heading(found) if found else "Im anderen Medium",
                "other_actions": other_medium.ACTIONS,
                "icons": symbols.RELATION_ICONS,
                "undo_other": other_medium.undo_for(store, undo_other, kind, medium, was)
                if undo_other else None,
            },
        )

    @app.post("/owned/{book_id}/other")
    def answer_other_medium(
        book_id: int, kind: str = Form(...), back: str = Form("/"),
        medium: str = Form(""), was: str = Form(""),
    ) -> RedirectResponse:
        """Was sie zum anderen Medium sagt — das Buch selbst bleibt (ADR 46)."""
        store, slug, now = _store_for(paths.db_path()), load_settings().slug, datetime.now()
        # Ein Formularfeld ist kein Ziel.
        if back not in ("/", "/watchlist", "/owned/other", f"/book/{book_id}"):
            back = "/"
        try:
            if kind == other_medium.UNDO:
                other_medium.undo(store, slug, book_id, Medium(medium), was, now=now)
                return RedirectResponse(back, status_code=303)
            answered, before = other_medium.answer(store, slug, book_id, kind, now=now)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if back.startswith("/book/"):
            return RedirectResponse(back, status_code=303)
        return RedirectResponse(
            _link(back, undo_other=str(book_id), kind=kind, medium=str(answered),
                  was=before or ""),
            status_code=303,
        )

    @app.get("/owned", response_class=HTMLResponse)
    def owned_page(
        request: Request, sort: str = "", old_sort: str = Query("", alias="sortiert")
    ) -> HTMLResponse:
        """Alles, was die Leserin als *Hab ich* führt — nur zum Ansehen."""
        try:
            settings = load_settings()
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )
        # `sortiert` ist der alte Name (#70).
        order, _ = sorting.chosen(sorting.OWNED, sort or old_sort)
        return TEMPLATES.TemplateResponse(
            request,
            "owned.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "books": owned.build(_store_for(paths.db_path()), settings, order.slug),
                "orders": sorting.OWNED,
                "sort": order.slug,
            },
        )

    # --- Profiluebersicht (Ticket 09) ---------------------------------------

    @app.get("/profile", response_class=HTMLResponse)
    def profile_overview(request: Request) -> HTMLResponse:
        """Fast nur lesend: Merkmale und Gegengewichte ändern sich am Buch, nie
        hier (ADR 33). Die eine Ausnahme sind Genres und Autor:innen (ADR 37):
        ein Genre ist eine Kategorie und eine Autor:in ein Name, keine
        Eigenschaft eines Buchs — sie lassen sich hier mögen und nicht mögen.
        """
        try:
            settings = load_settings()
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )
        return TEMPLATES.TemplateResponse(
            request,
            "profile.html",
            {
                "settings": settings,
                "asset_version": asset_version(),
                "view": profile_page.build(_store_for(paths.db_path()), settings),
                "preferences": preferences.view(_store_for(paths.db_path()), settings.slug),
            },
        )

    @app.post("/profile/preference")
    def profile_preference(
        kind: str = Form(...), value: str = Form(""), action: str = Form("add")
    ) -> RedirectResponse:
        """Ein Genre oder eine Autor:in mögen, nicht mögen, zurücknehmen (#91)."""
        preferences.change(
            _store_for(paths.db_path()), load_settings().slug, kind, value,
            add=action != "remove", now=datetime.now(),
        )
        return RedirectResponse("/profile#preferences", status_code=303)

    # --- Erstaufnahme (#47) --------------------------------------------------

    # Erkennen, welches Buch gemeint ist: während die Leserin das dritte Buch
    # tippt, arbeiten die ersten beiden noch, jedes unter seinem Schlüssel.
    identifier = Rechecker("identify")

    def _intake_jobs(entries) -> dict:
        """Der Stand je Eintrag — und wer noch keinen Steckbrief hat und nicht
        gefragt wird, wird jetzt gefragt. So holt die Seite nach einem Abbruch
        oder einem Neustart des Servers nach, was offen war. Ein Fehler wird
        nicht von selbst wiederholt; dafür steht "Nochmal" da."""
        jobs = {}
        for e in entries:
            if e.state != "asking":
                continue
            job = identifier.state(("intake", e.id))
            jobs[e.id] = job if job is not None else identifier.start(("intake", e.id))
        return jobs

    def _intake_side(request: Request, kind: str, error: str | None = None) -> Response:
        """Eine Seite der Erstaufnahme als Bruchstück, nach jeder Handlung."""
        page = intake.build(_store_for(paths.db_path()), load_settings())
        side = page.liked if kind == str(RelationKind.LIKED) else page.disliked
        return TEMPLATES.TemplateResponse(
            request,
            "_intake_side.html",
            {"side": side, "page": page, "jobs": _intake_jobs(side.entries),
             "error": error, "oob": True},
        )

    def _intake_answer(request: Request, kind: str, error: str | None = None) -> Response:
        """Mit htmx das Bruchstück, ohne die ganze Seite neu."""
        if request.headers.get("HX-Request"):
            return _intake_side(request, kind, error)
        return RedirectResponse("/intake", status_code=303)

    @app.get("/intake", response_class=HTMLResponse)
    def intake_page(request: Request) -> HTMLResponse:
        """Bücher nennen und bestätigen — die ersten Schritte zum Leseprofil."""
        page = intake.build(_store_for(paths.db_path()), load_settings())
        return TEMPLATES.TemplateResponse(
            request,
            "intake.html",
            {
                "page": page,
                "jobs": _intake_jobs((*page.liked.entries, *page.disliked.entries)),
                "asset_version": asset_version(),
            },
        )

    @app.post("/intake/entry")
    def intake_add(
        request: Request, side: str = Form(...), title: str = Form(""), author: str = Form("")
    ) -> Response:
        try:
            entry = intake.add(
                _store_for(paths.db_path()), load_settings(), side, title, author,
                now=datetime.now(),
            )
        except intake.IntakeError as exc:
            if side not in intake.SIDES:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return _intake_answer(request, side, str(exc))
        identifier.start(("intake", entry))
        return _intake_answer(request, side)

    def _intake_row(entry_id: int):
        row = _store_for(paths.db_path()).intake_entry(entry_id)
        if row is None:
            raise HTTPException(status_code=404)
        return row

    @app.get("/intake/entry/{entry_id}")
    def intake_entry_state(request: Request, entry_id: int) -> Response:
        """Hier fragt ein Eintrag nach, solange das Modell arbeitet (ADR 3)."""
        e = intake.entry(_store_for(paths.db_path()), _intake_row(entry_id))
        return TEMPLATES.TemplateResponse(
            request, "_intake_entry.html", {"e": e, "jobs": _intake_jobs((e,))}
        )

    @app.post("/intake/entry/{entry_id}/confirm")
    def intake_confirm(request: Request, entry_id: int) -> Response:
        row = _intake_row(entry_id)
        try:
            intake.confirm(_store_for(paths.db_path()), load_settings(), entry_id,
                           now=datetime.now())
        except intake.IntakeError as exc:
            return _intake_answer(request, row.side, str(exc))
        return _intake_answer(request, row.side)

    @app.post("/intake/entry/{entry_id}/retype")
    def intake_retype(
        request: Request, entry_id: int, title: str = Form(""), author: str = Form("")
    ) -> Response:
        row = _intake_row(entry_id)
        try:
            intake.retype(_store_for(paths.db_path()), entry_id, title, author)
        except intake.IntakeError as exc:
            return _intake_answer(request, row.side, str(exc))
        identifier.start(("intake", entry_id))
        return _intake_answer(request, row.side)

    @app.post("/intake/entry/{entry_id}/retry")
    def intake_retry(request: Request, entry_id: int) -> Response:
        row = _intake_row(entry_id)
        identifier.start(("intake", entry_id))
        return _intake_answer(request, row.side)

    @app.post("/intake/entry/{entry_id}/remove")
    def intake_remove(request: Request, entry_id: int) -> Response:
        row = _intake_row(entry_id)
        intake.remove(_store_for(paths.db_path()), load_settings(), entry_id, now=datetime.now())
        return _intake_answer(request, row.side)

    # --- Erstaufnahme, Bildschirme 3 bis 5 (#50) ------------------------------

    #: Die Schritte nach dem Nennen, mit ihrer Adresse.
    _STEPS = {3: "/intake/common", 4: "/intake/lost",
                 5: "/intake/profile"}

    def _choosing(request: Request, step: int, *, fragment: bool) -> Response:
        """Bildschirm 3 oder 4 — ganz, oder als Bruchstück nach einem Tipp."""
        choice = intake.choosing(_store_for(paths.db_path()), load_settings())
        context = {"choice": choice, "step": step}
        if fragment:
            return TEMPLATES.TemplateResponse(request, "_intake_choices.html", context)
        return TEMPLATES.TemplateResponse(
            request, "intake_choice.html", {**context, "asset_version": asset_version()}
        )

    @app.get("/intake/common", response_class=HTMLResponse)
    def intake_common(request: Request) -> Response:
        """Bildschirm 3: was deine Bücher gemeinsam haben."""
        return _choosing(request, 3, fragment=False)

    @app.get("/intake/lost", response_class=HTMLResponse)
    def intake_lost(request: Request) -> Response:
        """Bildschirm 4: was dich an den enttäuschenden Büchern verloren hat."""
        return _choosing(request, 4, fragment=False)

    def _after_choice(request: Request, step: int) -> Response:
        if request.headers.get("HX-Request"):
            return _choosing(request, step, fragment=True)
        return RedirectResponse(_STEPS.get(step, "/intake/common"),
                                status_code=303)

    @app.post("/intake/choice")
    def intake_choose(
        request: Request,
        side: str = Form(...),
        family: str = Form(...),
        on: str = Form(""),
        step: int = Form(3),
    ) -> Response:
        """Eine Familie antippen oder wieder lösen — sofort gespeichert."""
        try:
            intake.choose(
                _store_for(paths.db_path()), load_settings(), side, family, on=bool(on),
            )
        except (intake.IntakeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _after_choice(request, step)

    @app.post("/intake/scope")
    def intake_scope(
        request: Request, family: str = Form(...), scope: str = Form(...),
    ) -> Response:
        """Die Nachfrage beim Gegengewicht: nur hier, überall, oder mit dem Genre."""
        try:
            intake.set_scope(_store_for(paths.db_path()), load_settings(), family, scope)
        except intake.IntakeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _after_choice(request, 4)

    @app.get("/intake/profile", response_class=HTMLResponse)
    def intake_profile(request: Request) -> Response:
        """Bildschirm 5: dein Profil — bestätigen."""
        store, settings = _store_for(paths.db_path()), load_settings()
        choice = intake.choosing(store, settings)
        return TEMPLATES.TemplateResponse(
            request, "intake_profile.html",
            {"choice": choice, "step": 5, "asset_version": asset_version(),
             # Genres und Autor:innen der Bücher, zum Anhaken (#91).
             "suggest": intake.book_suggestions(store, settings),
             "preferences": preferences.view(store, settings.slug)},
        )

    @app.post("/intake/profile")
    async def intake_adopt(request: Request) -> RedirectResponse:
        """Bestätigt wird die erste Fassung; nichts gemocht heißt neu anfangen.

        Facetten wählt niemand aus: das Werkzeug bildet sie aus dem, was
        angetippt ist (24.09.2026). Auch Gegengewichte werden hier nicht mehr
        gewählt — was auf Schritt 4 angetippt ist, wird übernommen.
        """
        # Asynchron nur, um die angehakten Listen zu lesen (wie beim
        # Nachschärfen); die Arbeit läuft im Threadpool.
        form_data = await request.form()

        def listed(name: str) -> list[str]:
            return [str(v) for v in form_data.getlist(name)]

        adopted = await run_in_threadpool(
            intake.adopt,
            _store_for(paths.db_path()), load_settings(), now=datetime.now(),
            liked_genres=listed("liked_genre"), disliked_genres=listed("disliked_genre"),
            liked_authors=listed("liked_author"), disliked_authors=listed("disliked_author"),
        )
        return RedirectResponse("/profile" if adopted else "/intake", status_code=303)

    # --- Jetzt laufen (Ticket 10) -------------------------------------------

    def _run_panel(request: Request, decide, refresh_when_over: bool = False) -> HTMLResponse:
        try:
            settings = load_settings()
        except ConfigError as exc:
            return TEMPLATES.TemplateResponse(
                request,
                "error.html",
                {"message": str(exc), "asset_version": asset_version()},
                status_code=500,
            )
        store = _store_for(paths.db_path())
        state = decide(store, settings.slug)
        headers = {"HX-Refresh": "true"} if refresh_when_over and not state.busy else None
        return TEMPLATES.TemplateResponse(
            request, "_run_panel.html", {"run_state": state}, headers=headers
        )

    @app.post("/run", response_class=HTMLResponse)
    def start_run(request: Request, only_watchlist: bool = False) -> HTMLResponse:
        """Einen Lauf starten — als eigener Prozess, nie hier drin (ADR 3).

        ``only_watchlist``: der zweite Knopf auf der Übersicht, „nur
        Watchlist prüfen" — kein Fegen nach Autor:innen, Themen oder
        Bibliothekslisten (``ebw run --watchlist``).

        Antwortet mit demselben Bruchstueck, das auch die Abfrage liefert: so
        koennen der Knopf und der Zustand, den er erzeugt, sich nicht
        widersprechen.
        """
        return _run_panel(
            request,
            lambda store, slug: launcher.start(store, slug, only_watchlist=only_watchlist),
        )

    @app.get("/run/status", response_class=HTMLResponse)
    def run_status(request: Request) -> HTMLResponse:
        """Was der laufende Lauf gerade tut. Abgefragt, nicht geschoben (ADR 3).

        Nur ein Panel, das abfragt, fragt hier — und es fragt nur, solange ein
        Lauf laeuft. Eine Antwort "laeuft nicht mehr" heisst also: dieser Lauf
        ist eben zu Ende, und der Rest der Seite ist veraltet. Einmal neu zu
        laden ist billiger, als vier Abschnitten das Abfragen beizubringen.
        """
        return _run_panel(
            request, lambda store, slug: launcher.state(store, slug), refresh_when_over=True
        )

    @app.get("/digest/{name}", response_class=HTMLResponse)
    def digest(name: str) -> HTMLResponse:
        # The Run already rendered this through the HTML renderer; serving the
        # file is what keeps there from being a second implementation.
        if not DIGEST_NAME.match(name):
            raise HTTPException(status_code=404, detail="no such digest")
        path = paths.digests_dir() / name
        if not path.is_file():
            raise HTTPException(status_code=404, detail="no such digest")
        return HTMLResponse(path.read_text(encoding="utf-8"))

    # Die Routen hießen bis zum 24.09.2026 deutsch; seitdem englisch wie jeder
    # Bezeichner (ADR 22). Die drei Seiten, die jemand als Lesezeichen haben
    # kann, leiten dauerhaft weiter — mit ihrer Abfrage, damit Filter und
    # Sortierung mitkommen.
    def _redirect_to(new: str):
        def redirect(request: Request) -> RedirectResponse:
            query = request.url.query
            return RedirectResponse(new + (f"?{query}" if query else ""), status_code=301)

        return redirect

    for old, new in OLD_ADDRESSES.items():
        app.add_api_route(old, _redirect_to(new), methods=["GET"], include_in_schema=False)

    return app


app = create_app()
