"""Belege für den `Portrayer` — zusammengetragen unmittelbar vor einem Urteil (#17).

Eine Stelle für Lauf und Buchseite: beide sollen dieselbe Frage mit derselben
Grundlage beantworten. Vorher urteilte die Buchseite ohne Detailseite, und
dasselbe Buch bekam von zwei Stellen zwei verschieden gut begründete Urteile.
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import datetime

from .config import Settings
from .dnb import Record
from .http import RateLimited
from .models import Medium, Observation
from .store import ENTRY_TRIGGER, Store


def gather(store: Store, settings: Settings, observations, sources):
    """Was der `Portrayer` zu sehen bekommt — zusammengetragen unmittelbar davor.

    Nur fuer die Buecher, die gleich ein Urteil bekommen; alles hier kostet
    Anfragen, und das Budget des Tors begrenzt, wie viele es sind.

    Zwei Belege neben dem Klappentext (#17): die Schlagwoerter der Detailseite
    und was die DNB schon gesagt hat (Originaltitel, Schlagwoerter des Verlags).
    Die DNB wird hier nicht gefragt — das tut der Lauf an seiner eigenen Stelle,
    mit ihrem eigenen Budget.
    """
    observations = _with_details(store, settings, observations, sources)
    # Die Seitenzahl gehört der ISBN (ADR 34): was eine andere Quelle oder
    # die DNB — eben erst im Lauf gefragt — nennt, gilt auch hier.
    observations = store.with_known_pages(observations)
    observations = _borrowed_pages(store, settings, observations, sources)
    dnb = store.dnb_facts(o.isbn for o in observations if o.isbn)
    backed = []
    for observation in observations:
        facts = dnb.get(observation.isbn or "", Record())
        backed.append(
            replace(
                observation,
                keywords=tuple(dict.fromkeys((*observation.keywords, *facts.keywords))),
                original_title=facts.original_title,
                # Die Detailseite zuerst: sie ist frisch geholt, die DNB hat
                # zu einem neuen Fund vielleicht noch gar nicht geantwortet.
                publisher=observation.publisher or facts.publisher,
            )
        )
    return backed


def _with_details(store: Store, settings: Settings, observations, sources):
    """Die Detailseite holen — eine Anfrage je Buch, und nur hier.

    Fuer den ganzen Klappentext und die Schlagwoerter. Die Leseprobe wird seit
    #68 nicht mehr geholt: der Steckbrief liest sie nicht, und die Funde im Stapel
    (Kleinverlage, Selbstverlag) tragen ohnehin keine — gemessen an acht von
    acht. Trägt eine Quelle sie wieder, ist das ein neues Ticket.

    Angehängt statt überschrieben: der Snapshot wird nie umgeschrieben
    (ADR 5). Der Shop *hat* das gesagt, nur auf einer anderen Seite, und damit
    ist es eine Beobachtung wie jede andere. Preis und Verfügbarkeit kommen
    ebenfalls von dort — weicht der Preis ab, ist das eine echte Änderung und
    keine erfundene.

    Frueher wurde nur geholt, was keinen ganzen Klappentext trug. Seit die
    Seite auch Schlagwoerter liefert, wird sie fuer jedes Buch
    geholt, das beurteilt wird (#17) — ins Journal kommt sie nur, wenn sich
    Klappentext oder Titelbild geaendert haben.
    """
    by_name = {source.name: source for source in sources}
    pending = [o for o in observations if o.source in by_name]
    if not pending:
        return observations

    print(f"{len(pending)} Detailseiten holen …")
    now = datetime.now()
    # Als Eintrag, nicht als Rundgang: die Beobachtungen brauchen eine Zeile
    # im Journal, aber diese Zeile darf nicht als *der* letzte Lauf gelten.
    # Seit das Tor die Klappentexte mitten im Lauf nachlaedt, waere sie sonst
    # genau das — frueher fertig als der Rundgang, der sie angestossen hat,
    # und die Startseite meldete "zuletzt geprueft … 0 Aenderungen"
    # (dieselbe Unterscheidung wie beim engen Lauf, Ticket 51).
    run_id = store.start_run(settings.slug, ENTRY_TRIGGER, now, pid=os.getpid())
    fetched: dict[tuple[str, str], Observation] = {}
    fresh: list[Observation] = []
    for observation in pending:
        source = by_name.get(observation.source)
        if source is None:
            continue
        try:
            item = source.item(observation.source_item_id)
        except RateLimited:
            # 429 heisst Halt, und zwar fuer alles Weitere — dieselbe Regel wie
            # bei den Titelbildern und bei der DNB (ADR 7). Seit das Tor die
            # Texte mitten im Lauf nachlaedt, waeren es sonst vierzig
            # abgelehnte Anfragen hintereinander an dieselbe Quelle.
            print("Klappentexte: die Quelle drosselt — Rest übersprungen", file=sys.stderr)
            break
        except Exception as exc:  # noqa: BLE001 - ein Buch, nicht der Stapel
            print(f"  {observation.title[:44]}: {type(exc).__name__}", file=sys.stderr)
            continue
        if item is None:
            continue
        # Die Quellkategorien stehen auf derselben Seite; mitgezählt, damit die
        # Genre-Tabelle der Quelle sich ohne eigene Anfrage füllt (#92).
        # Buchführung: scheitert sie, gilt die Seite trotzdem (Review 04.10.2026).
        if item.categories:
            try:
                store.note_categories(source.name, item.categories, example=item.title,
                                      now=now)
            except Exception as exc:  # noqa: BLE001 - mitzählen, nicht urteilen
                print(f"  Quellkategorien nicht gezählt: {type(exc).__name__}",
                      file=sys.stderr)
        # Die Detailseite traegt auch das groessere Titelbild (600x600 statt
        # 200x200 auf der Kachel). Sie ist schon geholt — es hier fallen zu
        # lassen hiesse, sie fuer dasselbe Bild ein zweites Mal zu holen.
        fuller = replace(
            observation,
            blurb=item.blurb or observation.blurb,
            cover_url=item.cover_url or observation.cover_url,
            keywords=item.keywords,
            publisher=item.publisher,
            pages=item.pages or observation.pages,
            sample_url=item.sample_url,
            series=item.series or observation.series,
            series_ref=item.series_ref or observation.series_ref,
        )
        fetched[observation.key] = fuller
        # Auch die Seitenzahl kommt ins Journal: der Stapel liest die letzte
        # Beobachtung und erkennt daran Kurzgeschichten (#73).
        # Die Reihe ebenso: sie landet über das Journal in der Zuordnung (#83).
        before = (observation.blurb, observation.cover_url, observation.pages,
                  observation.series)
        if (fuller.blurb, fuller.cover_url, fuller.pages, fuller.series) != before:
            fresh.append(replace(fuller, observed_at=now))

    _journal(store, settings, fresh, run_id, now)
    return [fetched.get(o.key, o) for o in observations]


def _borrowed_pages(store: Store, settings: Settings, observations, sources):
    """Die Seitenzahl von der Detailseite einer anderen Quelle mit derselben ISBN.

    OverDrive nennt nie eine Seitenzahl; *Broken House* kam von dort als
    Autorenfund in den Stapel, beam führt es mit 40 Seiten (#82). Eine Anfrage
    je Buch, und nur für die Bücher, die gleich beschrieben werden — der
    Steckbrief einer Kurzgeschichte, den sie erspart, kostet mehr. Gefragt wird
    nur eine Quelle, die die ISBN schon gezeigt hat; gesucht wird nicht.
    """
    by_name = {source.name: source for source in sources}
    # Ein Hörbuch hat keine Seiten, danach zu fragen lohnt nicht (ADR 46).
    lacking = {o.isbn: o for o in observations
               if o.pages is None and o.isbn and o.medium is not Medium.AUDIOBOOK}
    if not lacking or not by_name:
        return observations
    elsewhere = store.sightings_by_isbn(settings.slug, lacking)
    now = datetime.now()
    borrowed: dict[str, int] = {}
    fresh: list[Observation] = []
    for isbn, own in lacking.items():
        for other in elsewhere.get(isbn, ()):
            source = by_name.get(other.source)
            if source is None or other.source == own.source:
                continue
            try:
                item = source.item(other.source_item_id)
            except RateLimited:
                print("Seitenzahl: die Quelle drosselt — Rest übersprungen", file=sys.stderr)
                break
            except Exception as exc:  # noqa: BLE001 - ein Buch, nicht der Stapel
                print(f"  {own.title[:44]}: {type(exc).__name__}", file=sys.stderr)
                continue
            if item is None or item.pages is None:
                continue
            borrowed[isbn] = item.pages
            # Als Sichtung der anderen Quelle ins Journal: sie hat es gesagt,
            # und der nächste Lauf findet es über die ISBN wieder.
            fresh.append(replace(other, pages=item.pages, observed_at=now))
            break
    if fresh:
        run_id = store.start_run(settings.slug, ENTRY_TRIGGER, now, pid=os.getpid())
        _journal(store, settings, fresh, run_id, now)
    return [
        replace(o, pages=borrowed[o.isbn]) if o.isbn in borrowed and o.pages is None else o
        for o in observations
    ]


def _journal(store: Store, settings: Settings, fresh, run_id: int, now: datetime) -> None:
    if fresh:
        store.append(run_id, settings.slug, fresh, now)
    store.finish_run(run_id, status="ok", delta_count=0, finished_at=datetime.now())
