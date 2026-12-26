"""Der Vorschlagsstapel (Ticket 08).

Der Vorgang, den ein Gespräch am schlechtesten kann und ein Formular am besten.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import describe, give_profile, needs_vocabulary
from ebook_watchlist import paths
from ebook_watchlist.config import load_settings
from ebook_watchlist.judging.ratings import subject_of
from ebook_watchlist.models import MatchReason, Observation
from ebook_watchlist.relations import RelationKind
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app, sorting
from ebook_watchlist.web import triage as view

NOW = datetime(2026, 9, 4, 21, 0)


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


def found(
    db: Store,
    *,
    item_id: str = "1",
    title: str = "Ein Fund",
    author: str = "Wer Auch Immer",
    price: int | None = 399,
    isbn: str | None = None,
    reason: MatchReason = MatchReason.GENRE_CATEGORY,
    source: str = "beam",
    blurb: str | None = "Ein Schiff, allein im Dunkeln.",
) -> Observation:
    observation = Observation(
        source=source,
        source_item_id=item_id,
        title=title,
        author=author,
        match_reason=reason,
        price_cents=price,
        isbn=isbn,
        blurb=blurb,
        category="belletristik/krimi-thriller/psychothriller",
        url=f"https://beam.invalid/{item_id}",
    )
    run_id = db.start_run("test", "cli", NOW)
    db.append(run_id, "test", [observation], NOW)
    return observation


# --- der Stapel -------------------------------------------------------------


def test_the_pile_reads_the_settings_once_not_per_find(
    db: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Je Fund las ``why_shown`` die Einstellungen neu von der Platte — bei 180
    Funden 225-mal, die Hälfte der Ladezeit der Vorschläge (29.10.2026)."""
    from ebook_watchlist import config

    for i in range(5):
        found(db, item_id=str(i), title=f"Fund {i}")
    settings = load_settings()
    reads = []
    real = config.load_settings
    monkeypatch.setattr(config, "load_settings", lambda *a, **k: reads.append(1) or real(*a, **k))

    pile = view.pending(db, settings)

    assert len(pile.items) == 5
    assert len(reads) <= 1


def test_a_discovery_shows_up_with_what_is_known(client: TestClient, db: Store) -> None:
    found(db, title="Der Kannibalenhügel", author="Viktor Sauer")

    body = client.get("/suggestions").text

    assert "Der Kannibalenhügel" in body
    assert "Viktor Sauer" in body
    assert "3,99 €" in body
    assert "Ein Schiff, allein im Dunkeln." in body


def test_the_page_says_why_each_find_is_there(client: TestClient, db: Store) -> None:
    """Dieselben Worte wie im Digest, aus einer Stelle (Ticket 14)."""
    found(db, reason=MatchReason.PROFILE_AUTHOR)
    assert "Autor:in" in client.get("/suggestions").text


def test_junk_never_reaches_the_pile(client: TestClient, db: Store) -> None:
    found(db, item_id="ok", title="Ein echter Fund")
    found(db, item_id="j1", title="3 Gruselkrimis: A / B / C")
    found(db, item_id="j2", title="Gratis dabei", price=0)

    body = client.get("/suggestions").text

    assert "Ein echter Fund" in body
    assert "3 Gruselkrimis" not in body
    # "ausgeblendet" steht seit #31 einmal vor der Aufzaehlung statt am
    # ersten Eintrag — verworfen wird weiterhin nichts.
    assert "ausgeblendet" in body
    assert "Sammelausgaben und Gratistitel" in body


def test_a_find_in_another_language_leaves_the_pile(client: TestClient, db: Store) -> None:
    """Die DNB fuehrt ihn ausdruecklich englisch — kein Kandidat fuer ein
    deutschsprachiges Profil, und keine Aufgabe (#10)."""
    from ebook_watchlist.dnb import Record

    found(db, item_id="de", title="Ein deutscher Fund", isbn="9783000000001")
    found(db, item_id="en", title="An English Find", isbn="9780000000001")
    db.save_dnb("9783000000001", Record(title="Ein deutscher Fund", language="ger"), NOW)
    db.save_dnb("9780000000001", Record(title="An English Find", language="eng"), NOW)

    body = client.get("/suggestions").text

    assert "Ein deutscher Fund" in body
    assert "An English Find" not in body
    assert "1 in anderen Sprachen" in body


def test_the_pile_can_be_filtered_by_origin(client: TestClient, db: Store) -> None:
    found(db, item_id="a", title="Vom Autor", reason=MatchReason.PROFILE_AUTHOR)
    found(db, item_id="t", title="Vom Thema", reason=MatchReason.GENRE_CATEGORY)

    body = client.get("/suggestions?reason=profile_author").text

    assert "Vom Autor" in body
    assert "Vom Thema" not in body


def test_an_old_filter_address_still_filters(client: TestClient, db: Store) -> None:
    """`anlass` hieß der Filter bis #57; ein Lesezeichen führt zum selben Stapel."""
    found(db, item_id="a", title="Vom Autor", reason=MatchReason.PROFILE_AUTHOR)
    found(db, item_id="t", title="Vom Thema", reason=MatchReason.GENRE_CATEGORY)

    body = client.get("/suggestions?anlass=profile_author").text

    assert "Vom Autor" in body and "Vom Thema" not in body


def test_a_watchlist_title_is_not_a_suggestion(client: TestClient, db: Store) -> None:
    found(db, title="Beobachtet", reason=MatchReason.WATCHLIST)
    assert "Beobachtet" not in client.get("/suggestions").text


# --- entscheiden ------------------------------------------------------------


def test_a_decision_creates_the_book_and_the_relation(client: TestClient, db: Store) -> None:
    found(db, item_id="7", title="Der Kannibalenhügel", author="Viktor Sauer")

    client.post("/suggestions/decide", data={"kind": "owned", "keys": ["beam:7"]})

    book = next(b for b in db.books() if b.title == "Der Kannibalenhügel")
    kinds = {row.kind for row in db.relations_of("test", book.id) if row.active}
    assert str(RelationKind.OWNED) in kinds


def test_a_decided_find_never_comes_back(client: TestClient, db: Store) -> None:
    found(db, item_id="7", title="Der Kannibalenhügel")

    client.post("/suggestions/decide", data={"kind": "dismissed", "keys": ["beam:7"]})

    assert "Der Kannibalenhügel" not in client.get("/suggestions").text


def test_a_decided_find_takes_its_cover_along(client: TestClient, db: Store) -> None:
    """Beim Hinzufuegen zur Watchlist ging das Titelbild verloren: der Stapel
    rechnet den Dateinamen aus der Adresse aus, die Watchlist-Zeile fragt die
    `book`-Zeile — und die kannte ihn nicht. Geholt wird nichts (ADR 3), das
    Bild liegt laengst da; es bekommt nur einen Besitzer."""
    from ebook_watchlist import paths
    from ebook_watchlist.covers import file_name
    from ebook_watchlist.models import Observation

    url = "https://beam.invalid/media/9783104911854_200x200.jpg"
    folder = paths.covers_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file_name(url)).write_bytes(b"x")
    run_id = db.start_run("test", "cli", NOW)
    db.append(
        run_id,
        "test",
        [
            Observation(
                source="beam",
                source_item_id="7",
                title="Mit Bild",
                author="Wer Auch Immer",
                match_reason=MatchReason.GENRE_CATEGORY,
                price_cents=399,
                blurb="Ein Schiff, allein im Dunkeln.",
                cover_url=url,
            )
        ],
        NOW,
    )

    client.post("/suggestions/decide", data={"kind": "watching", "keys": ["beam:7"]})

    book_id = db.book_by_source_item("beam", "7")
    assert db.book(book_id).cover_file == file_name(url)


def test_dismissing_suppresses_the_book_at_every_source(client: TestClient, db: Store) -> None:
    """Die alte dismissed.yaml konnte nur "dieser Shop soll das nicht mehr
    zeigen" — dasselbe Buch bei der Onleihe wäre wiedergekommen (ADR 18)."""
    isbn = "9783104911854"
    found(db, item_id="7", title="Der Kannibalenhügel", isbn=isbn)
    found(db, item_id="99", title="Der Kannibalenhügel", isbn=isbn, source="onleihe")

    client.post("/suggestions/decide", data={"kind": "dismissed", "keys": ["beam:7"]})

    pile = view.pending(db, load_settings())
    assert all(item.isbn != isbn for item in pile.items)


def test_several_finds_are_decided_at_once(client: TestClient, db: Store) -> None:
    for number in range(3):
        found(db, item_id=str(number), title=f"Fund {number}")

    client.post(
        "/suggestions/decide",
        data={"kind": "dismissed", "keys": ["beam:0", "beam:1", "beam:2"]},
    )

    body = client.get("/suggestions").text
    assert "Fund 0" not in body and "Fund 2" not in body


def test_an_existing_book_is_matched_rather_than_duplicated(client: TestClient, db: Store) -> None:
    """Jede Buchanlage sucht zuerst — sonst verteilen sich die Beziehungen
    eines Buchs auf zwei Zeilen (ADR 18)."""
    before = len(db.books())
    found(db, item_id="7", title="Die sieben Schwestern", author="Lucinda Riley")

    client.post("/suggestions/decide", data={"kind": "owned", "keys": ["beam:7"]})

    assert len(db.books()) == before


def test_the_source_link_is_recorded(client: TestClient, db: Store) -> None:
    """Sonst stünde derselbe Fund beim nächsten Lauf wieder im Stapel."""
    found(db, item_id="7", title="Der Kannibalenhügel")

    client.post("/suggestions/decide", data={"kind": "owned", "keys": ["beam:7"]})

    book = next(b for b in db.books() if b.title == "Der Kannibalenhügel")
    link = db.get_book_source(book.id, "beam")
    assert link is not None and link.source_item_id == "7"


def test_deciding_nothing_changes_nothing(client: TestClient, db: Store) -> None:
    before = len(db.books())
    client.post("/suggestions/decide", data={"kind": "dismissed"})
    assert len(db.books()) == before


def test_an_unknown_key_is_ignored_not_fatal(client: TestClient, db: Store) -> None:
    response = client.post(
        "/suggestions/decide", data={"kind": "owned", "keys": ["beam:gibtsnicht"]}
    )
    assert response.status_code == 200


def test_an_unknown_action_is_refused(client: TestClient, db: Store) -> None:
    """400 statt 500: die Art ist falsch, nicht der Server. Und geprueft wird,
    bevor irgendetwas entsteht — sonst blieb eine Buch-Zeile ohne Beziehung
    zurueck."""
    found(db, item_id="7")
    response = client.post(
        "/suggestions/decide", data={"kind": "verschlungen", "keys": ["beam:7"]}
    )
    assert response.status_code == 400
    assert db.book_by_source_item("beam", "7") is None


def test_the_title_leads_to_the_page_of_the_find(client: TestClient, db: Store) -> None:
    """Eine Buchseite gibt es vor der Entscheidung nicht (ADR 18) — die
    Fundseite schon, und dort steht die Begruendung des Tors."""
    found(db, item_id="7", title="Der Kannibalenhügel")

    body = client.get("/suggestions").text

    assert 'href="/discovery/beam/7"' in body
    marker = body.index('href="/discovery/beam/7"')
    assert "Der Kannibalenhügel" in body[marker : marker + 400]


def test_clicking_the_title_does_not_tick_the_checkbox(client: TestClient, db: Store) -> None:
    """Die ganze Zeile bleibt das Label fuers Kaestchen — ein Link darin muss
    das Umschalten unterdruecken, sonst waehlt ein Klick auf den Titel aus,
    statt zur Fundseite zu fuehren."""
    found(db, item_id="7")

    body = client.get("/suggestions").text

    start = body.index('href="/discovery/beam/7"')
    assert "stopPropagation" in body[body.rindex("<a", 0, start) : body.index(">", start)]


# --- das Telefon ohne Mehrfachauswahl (#13) ----------------------------------


def _tag_around(body: str, term: str) -> str:
    """Das oeffnende Element, in dem ``merkmal`` steht."""
    pos = body.index(term)
    return body[body.rindex("<", 0, pos) : body.index(">", pos) + 1]


def test_the_phone_has_no_selection_bar(client: TestClient, db: Store) -> None:
    """Die Leiste kostete auf dem Telefon 121 von 812 Pixeln, dauerhaft — fuer
    einen Sonderfall, der am Rechner bequemer ist. Unter ``sm`` faellt sie weg."""
    found(db, item_id="7")

    body = client.get("/suggestions").text

    bar = _tag_around(body, "sticky bottom-0")
    classes = bar.split('class="', 1)[1].split('"', 1)[0].split()
    assert "hidden" in classes
    assert {"sm:block", "sm:flex"} & set(classes)


def test_on_the_phone_a_tap_on_the_row_ticks_nothing(client: TestClient, db: Store) -> None:
    """Die ganze Zeile ist das Label des Kaestchens. Es nur zu verstecken,
    reicht deshalb nicht: ein verborgenes Kaestchen wird beim Tippen auf die
    Zeile trotzdem angehakt. Abgeschaltet reagiert es auf keinen Klick — und
    ohne Alpine bleibt alles wie vorher."""
    found(db, item_id="7")

    body = client.get("/suggestions").text

    checkbox = _tag_around(body, 'name="keys"')
    assert ':disabled="narrow"' in checkbox
    assert "matchMedia" in _tag_around(body, 'id="pile"')


# --- eine Zeile, eine Entscheidung (Issue #9) -------------------------------


def test_each_row_carries_the_three_decisions(client: TestClient, db: Store) -> None:
    """Neben der Mehrfachauswahl: wer nur diesen einen Fund meint, soll ihn
    nicht erst ankreuzen muessen."""
    found(db, item_id="7", title="Der Kannibalenhügel")

    body = client.get("/suggestions").text

    assert 'hx-post="/suggestions/beam/7/decide"' in body
    for kind in ("dismissed", "owned", "watching"):
        assert f'value="{kind}"' in body


def test_a_row_decision_touches_exactly_one_find(client: TestClient, db: Store) -> None:
    """Der Zeilenknopf betrifft immer genau einen Titel — angehakte Zeilen
    bleiben unberuehrt, auch wenn sie im selben Formular stehen."""
    found(db, item_id="7", title="Der Kannibalenhügel")
    found(db, item_id="8", title="Ein anderer Fund")

    client.post("/suggestions/beam/7/decide", data={"kind": "owned"})

    title = {book.title for book in db.books()}
    assert "Der Kannibalenhügel" in title
    assert "Ein anderer Fund" not in title


def test_a_row_decision_answers_with_nothing_so_the_row_disappears(
    client: TestClient, db: Store
) -> None:
    """htmx tauscht die Zeile gegen die Antwort — leer heisst: weg damit."""
    found(db, item_id="7")

    response = client.post("/suggestions/beam/7/decide", data={"kind": "dismissed"})

    assert response.status_code == 200
    assert response.text.strip() == ""


def test_an_unknown_find_in_a_row_decision_is_refused(client: TestClient, db: Store) -> None:
    response = client.post("/suggestions/beam/gibtsnicht/decide", data={"kind": "owned"})

    assert response.status_code == 404


def test_the_selection_counter_recounts_when_a_row_vanishes(
    client: TestClient, db: Store
) -> None:
    """Verschwindet eine angehakte Zeile, zaehlte der Zaehler sonst Geister."""
    found(db, item_id="7")

    body = client.get("/suggestions").text

    assert "htmx:after-swap.window" in body


# --- die Zusammenstellung für sich -----------------------------------------


def test_the_pile_counts_what_it_does_not_show(db: Store) -> None:
    for number in range(60):
        found(db, item_id=f"n{number}", title=f"Fund {number}")

    pile = view.pending(db, load_settings(), limit=50)

    assert len(pile.items) == 50
    assert pile.total >= 60


# --- flüchtiger Browserzustand (Ticket 23) ----------------------------------


def test_alpine_is_actually_loaded(client: TestClient) -> None:
    """Der Build holte Alpine und kein Template lud es — 55 KB Abhängigkeit
    ohne Nutzen. Entweder eine Seite braucht es, oder es fliegt raus (ADR 20)."""
    assert "vendor/alpine.min.js" in client.get("/suggestions").text


def test_the_pile_counts_what_is_ticked_in_the_browser(client: TestClient, db: Store) -> None:
    """Bei fünfzig Zeilen ist "wie viele habe ich angehakt" die Frage vor jedem
    Knopfdruck — und reiner Browserzustand: kein Server kennt sie."""
    found(db)
    body = client.get("/suggestions").text

    assert 'x-data="{' in body
    assert 'x-text="chosen"' in body
    assert ':disabled="chosen === 0"' in body


@needs_vocabulary
def test_without_alpine_the_page_stays_a_plain_form(client: TestClient, db: Store) -> None:
    """x-cloak verbirgt, was ohne Alpine sinnlos wäre. Fällt das Skript aus,
    fehlt der Zähler — die Seite funktioniert weiter."""
    found(db)
    body = client.get("/suggestions").text

    assert "x-cloak" in body
    assert '<form method="post" action="/suggestions/decide"' in body


# --- die Zeile wie in der Übersicht (Vorschlagsseite) -----------------------


# --- die Zeile, wie in der Übersicht -----------------------------------------


def verdict(db: Store, observation: Observation, *, stars: int, pitch: str) -> None:
    """Dem Fund einen Steckbrief legen, der mit dem Testprofil auf diese Sterne
    kommt. Das Profil liegt beim ersten Aufruf in der Datenbank — ohne es
    urteilt niemand (ADR 33, Punkt 8)."""
    if db.reading_profile(load_settings().slug) is None:
        give_profile(db)
    describe(db, subject_of(observation), stars, pitch)


@needs_vocabulary
def test_the_pitch_replaces_the_blurb(client: TestClient, db: Store) -> None:
    """Der Klappentext sagt, wovon das Buch handelt — der steht im Shop. Hier
    zählt, warum es für diese Leserin in Frage kommt."""
    observed = found(db, title="Der Kannibalenhügel", blurb="Ein Schiff, allein im Dunkeln.")
    verdict(db, observed, stars=4, pitch="Ein Ermittler am Limit, und die Jagd beginnt sofort.")

    body = client.get("/suggestions").text

    assert "Ein Ermittler am Limit" in body
    assert "Ein Schiff, allein im Dunkeln." not in body


def test_without_a_judgement_the_blurb_still_shows(client: TestClient, db: Store) -> None:
    """Solange das Tor nicht gelaufen ist, ist der Klappentext besser als
    nichts."""
    found(db, blurb="Ein Schiff, allein im Dunkeln.")

    assert "Ein Schiff, allein im Dunkeln." in client.get("/suggestions").text


@needs_vocabulary
def test_the_stars_of_the_gate_are_shown(client: TestClient, db: Store) -> None:
    observed = found(db, title="Der Kannibalenhügel")
    verdict(db, observed, stars=4, pitch="Kurz und knapp.")

    body = client.get("/suggestions").text

    assert "4 von 5" in body
    assert "ic-star" in body


def test_an_unjudged_find_shows_no_stars(client: TestClient, db: Store) -> None:
    """Null Sterne wären eine Aussage. "Noch nicht bewertet" ist keine."""
    found(db, title="Der Kannibalenhügel")

    assert "aus deinem Leseprofil gerechnet" not in client.get("/suggestions").text


def test_the_row_carries_a_cover_and_the_source_symbol(client: TestClient, db: Store) -> None:
    """Dieselbe Sprache wie auf der Watchlist: Petrol Bibliothek, die Preisfarbe
    für den Shop (ADR 39)."""
    found(db, title="Der Kannibalenhügel", price=399)

    body = client.get("/suggestions").text

    assert "ic-shop" in body
    assert "ic-tag" in body  # Schnäppchen-Abzeichen auf dem Cover, 3,99 €
    assert "text-price" in body


def test_a_long_title_is_shortened_in_the_row_and_whole_on_the_find_page(
    client: TestClient, db: Store
) -> None:
    """Ein Viertel der Titel der Quelle traegt einen ganzen Werbesatz hinter
    einem Strich. Ungekuerzt wuchs eine Zeile dadurch auf das Doppelte ihrer
    Nachbarin, und die Liste liess sich nicht mehr ueberfliegen. Verloren geht
    nichts: die Fundseite zeigt den ganzen Titel, einen Klick entfernt."""
    long_title = (
        "Schwarzweiß | Er ist ein kranker Mörder. "
        "Und er hat es auf deine Tochter abgesehen."
    )
    found(db, item_id="lang", title=long_title)

    listing = client.get("/suggestions").text
    before_the_title = listing[: listing.index(long_title)]
    title_paragraph = before_the_title[before_the_title.rindex("<p ") :]
    assert "line-clamp-2" in title_paragraph, title_paragraph

    before_the_pitch = listing[: listing.index("Ein Schiff, allein im Dunkeln.")]
    pitch_paragraph = before_the_pitch[before_the_pitch.rindex("<p ") :]
    assert "line-clamp-3" in pitch_paragraph, pitch_paragraph

    assert long_title in client.get("/discovery/beam/lang").text


def _rows(body: str) -> list[str]:
    return re.findall(r'name="shown" value="([^"]+)"', body)


def test_the_page_starts_with_twenty(client: TestClient, db: Store) -> None:
    """Der Stapel ist dauerhaft dreistellig (#115): zwanzig zum Anfang, die
    Zahl steht in den Einstellungen."""
    for number in range(35):
        found(db, item_id=f"n{number}", title=f"Fund {number}")

    body = client.get("/suggestions").text

    assert load_settings().suggestions_shown == 20
    assert len(_rows(body)) == 20
    assert "Weitere 10 anzeigen" in body


def test_more_appends_the_next_ten_without_repeats(client: TestClient, db: Store) -> None:
    for number in range(35):
        found(db, item_id=f"n{number}", title=f"Fund {number}")
    shown = _rows(client.get("/suggestions").text)

    more = client.post("/suggestions/more", data={"shown": shown, "reason": "", "sort": ""}).text

    added = _rows(more)
    assert len(added) == 10
    assert not set(added) & set(shown)
    assert "Weitere" in more


def test_the_button_goes_when_the_pile_runs_out(client: TestClient, db: Store) -> None:
    for number in range(25):
        found(db, item_id=f"n{number}", title=f"Fund {number}")
    shown = _rows(client.get("/suggestions").text)

    more = client.post("/suggestions/more", data={"shown": shown}).text

    assert len(_rows(more)) == 5
    assert "Weitere" not in more


def test_no_button_when_everything_fits(client: TestClient, db: Store) -> None:
    for number in range(3):
        found(db, item_id=f"n{number}", title=f"Fund {number}")

    assert "Weitere" not in client.get("/suggestions").text


def test_a_loaded_row_decides_like_the_first(client: TestClient, db: Store) -> None:
    for number in range(25):
        found(db, item_id=f"n{number}", title=f"Fund {number}")
    shown = _rows(client.get("/suggestions").text)
    late = _rows(client.post("/suggestions/more", data={"shown": shown}).text)[0]
    source, _, item_id = late.partition(":")

    decided = client.post(f"/suggestions/{source}/{item_id}/decide", data={"kind": "dismissed"})

    assert decided.status_code == 200
    assert late not in _rows(client.get("/suggestions").text)
    assert late not in _rows(client.post("/suggestions/more", data={"shown": shown}).text)


def test_more_keeps_the_filter(client: TestClient, db: Store) -> None:
    for number in range(22):
        found(db, item_id=f"g{number}", title=f"Genre {number}")
    found(db, item_id="a1", title="Autorenfund", reason=MatchReason.PROFILE_AUTHOR)
    shown = _rows(client.get("/suggestions?reason=profile_author").text)

    more = client.post(
        "/suggestions/more", data={"shown": shown, "reason": "profile_author"}
    ).text

    assert shown == ["beam:a1"]
    assert _rows(more) == []


@needs_vocabulary
def test_the_best_stand_at_the_top(client: TestClient, db: Store) -> None:
    """Sonst faengt der Stapel mit dem an, was das Profil gerade abgelehnt hat."""
    weaker = found(db, item_id="a", title="Der schwaechere Fund")
    strong = found(db, item_id="b", title="Der stärkere Fund")
    verdict(db, weaker, stars=3, pitch="Traegt eine Sache.")
    verdict(db, strong, stars=4, pitch="Genau die kaputte Stimme.")

    title = [item.title for item in view.pending(db, load_settings()).items]

    assert title.index("Der stärkere Fund") < title.index("Der schwaechere Fund")


@needs_vocabulary
def test_an_unjudged_find_sinks_below_the_judged(client: TestClient, db: Store) -> None:
    """Ohne Urteil ist es keine Empfehlung, sondern eine offene Frage."""
    found(db, item_id="a", title="Ohne Urteil")
    rated = found(db, item_id="b", title="Mit Urteil")
    verdict(db, rated, stars=3, pitch="Traegt eine Sache.")

    title = [item.title for item in view.pending(db, load_settings()).items]

    assert title.index("Mit Urteil") < title.index("Ohne Urteil")


@needs_vocabulary
def test_what_the_gate_holds_back_is_not_a_task(client: TestClient, db: Store) -> None:
    """Dieselbe Schwelle wie im Digest. Was dich nie erreicht, ist keine
    Aufgabe — und die Seite sagt, wie viel sie deshalb verschweigt."""
    weak = found(db, item_id="a", title="Schwacher Fund")
    strong = found(db, item_id="b", title="Starker Fund")
    verdict(db, weak, stars=2, pitch="Nur Genre-Naehe.")
    verdict(db, strong, stars=3, pitch="Traegt eine Sache ueberzeugend.")

    pile = view.pending(db, load_settings())
    body = client.get("/suggestions").text

    assert [item.title for item in pile.items] == ["Starker Fund"]
    assert pile.hidden_weak == 1
    assert "1 unter drei Sternen" in body
    assert "Schwacher Fund" not in body


def test_an_unjudged_find_is_never_hidden_as_weak(client: TestClient, db: Store) -> None:
    """ "Noch nicht beurteilt" ist etwas anderes als "passt nicht"."""
    found(db, item_id="a", title="Ohne Urteil")

    pile = view.pending(db, load_settings())

    assert [item.title for item in pile.items] == ["Ohne Urteil"]
    assert pile.hidden_weak == 0


@needs_vocabulary
def test_the_page_uses_the_same_threshold_as_the_digest(client: TestClient, db: Store) -> None:
    """Zwei Ansichten desselben Stapels mit zwei Schwellen waeren genau die
    Drift, die dieses Projekt schon dreimal eingefangen hat."""
    from ebook_watchlist.judging.facets import load_weights

    tight = found(db, item_id="a", title="Genau an der Schwelle")
    verdict(db, tight, stars=load_weights().gate_stars, pitch="Gerade so.")

    assert [i.title for i in view.pending(db, load_settings()).items] == ["Genau an der Schwelle"]


def test_a_title_beginning_with_a_number_word_is_read_as_a_bundle(
    client: TestClient, db: Store
) -> None:
    """Beim Schreiben dieser Tests selbst hineingelaufen: "Drei Sterne" trifft
    das Bündelmuster, das für "Drei Gruselkrimis" gedacht ist. Ein echter Titel
    wie "Drei Tage im Mai" verschwände genauso — hier festgehalten, damit die
    Grenze des Filters sichtbar bleibt."""
    found(db, item_id="a", title="Drei Sterne")

    pile = view.pending(db, load_settings())

    assert pile.items == ()
    assert pile.hidden_junk == 1


def test_a_suggestion_with_a_fetched_cover_shows_it(client: TestClient, db: Store) -> None:
    """Die Vorlage uebergab fest ``none`` als Bilddatei — der Stapel konnte
    kein Cover zeigen, gleichgueltig was in den Daten stand. Aufgefallen ist es
    erst, als 25 geholte Bilder auf der Seite unsichtbar blieben."""
    from ebook_watchlist import paths
    from ebook_watchlist.covers import file_name

    url = "https://beam.invalid/media/9783104911854_200x200.jpg"
    found(db, title="Mit Bild", blurb="Ein Schiff, allein im Dunkeln.")
    db.session()  # noqa: B018 - nur damit die Datei nach dem Anlegen entsteht
    folder = paths.covers_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file_name(url)).write_bytes(b"x")

    # Die Adresse muss an der Beobachtung stehen, sonst kann die Seite den
    # Namen gar nicht ausrechnen.
    run_id = db.start_run("test", "cli", NOW)
    db.append(
        run_id,
        "test",
        [
            Observation(
                source="beam",
                source_item_id="1",
                title="Mit Bild",
                author="Wer Auch Immer",
                match_reason=MatchReason.GENRE_CATEGORY,
                price_cents=399,
                blurb="Ein Schiff, allein im Dunkeln.",
                cover_url=url,
            )
        ],
        NOW,
    )

    body = client.get("/suggestions").text
    assert f"/covers/{file_name(url)}" in body


# --- Sammelausgaben (ADR 24) ------------------------------------------------


def test_a_bundle_says_so_and_names_its_volumes(client: TestClient, db: Store) -> None:
    """Sonst sieht eine Sammelausgabe aus wie der gesuchte Einzelband — und
    genau das war der Grund fuer ADR 24."""
    found(db, title='Der Kruzifix-Killer / Der Vollstrecker', author='Chris Carter')

    body = client.get('/suggestions').text

    assert '2 Bände' in body
    assert 'Der Kruzifix-Killer, Der Vollstrecker' in body


def test_a_bundle_without_volume_titles_only_states_the_fact(
    client: TestClient, db: Store
) -> None:
    """"3in1 Bundle" nennt keinen Bandtitel. Eine Zahl zu erfinden waere
    schlimmer als die blosse Tatsache — gemessen liest ein Zaehler am Titel
    mindestens drei von neunzehn falsch.

    Als Fund einer Referenzautor:in, nicht vom Themenregal: dort ist ein
    Buendel Ramsch und wird ausgeblendet (ADR 24, junk.py).
    """
    found(
        db,
        title='David Hunter: 3in1 Bundle',
        author='Simon Beckett',
        reason=MatchReason.PROFILE_AUTHOR,
    )

    body = client.get('/suggestions').text

    assert 'Sammelausgabe' in body


def test_an_ordinary_title_carries_no_bundle_badge(client: TestClient, db: Store) -> None:
    found(db, title='Der Kruzifix-Killer', author='Chris Carter')

    body = client.get('/suggestions').text

    assert 'Sammelausgabe' not in body
    assert 'Bände' not in body


# --- sortieren (#37) --------------------------------------------------------


def test_the_stack_offers_every_sort_key(client: TestClient, db: Store) -> None:
    found(db)
    body = client.get("/suggestions").text

    assert "Sortiert nach" in body
    for order in sorting.SUGGESTIONS:
        assert order.label in body


def test_the_address_decides_the_order(client: TestClient, db: Store) -> None:
    # Beide unter der Schnaeppchen-Grenze: was nie gemeldet wuerde, steht
    # auch nicht im Stapel (ADR 19) — und waere dann nicht zu sortieren.
    found(db, item_id="teuer", title="Kostet viel", price=499)
    found(db, item_id="billig", title="Kostet wenig", price=199)

    body = client.get("/suggestions?sort=price").text

    assert body.index("Kostet wenig") < body.index("Kostet viel")


def test_sorting_happens_before_the_page_is_cut(client: TestClient, db: Store) -> None:
    """Sonst zeigte die Seite die ersten fuenfzig einer zufaelligen Reihe,
    nur huebsch geordnet."""
    for number in range(5):
        found(db, item_id=str(number), title=f"Fund {number}", price=100 + number)

    pile = view.pending(db, load_settings(), limit=2, sort="price")

    assert [item.title for item in pile.items] == ["Fund 0", "Fund 1"]
    assert pile.total == 5


def test_the_filter_keeps_the_order(client: TestClient, db: Store) -> None:
    """Wer auf "Themen" klickt, behaelt seine Reihenfolge."""
    found(db)
    body = client.get("/suggestions?sort=price").text

    assert "reason=genre_category" in body
    assert "sort=price" in body


def test_a_decision_returns_to_the_same_order(client: TestClient, db: Store) -> None:
    """Sonst steht man nach dem Ausschliessen in einer anders geordneten Liste
    als der, aus der man gewaehlt hat."""
    discovery = found(db, item_id="weg", title="Nichts fuer mich")

    response = TestClient(
        create_app(), raise_server_exceptions=False, follow_redirects=False
    ).post(
        "/suggestions/decide",
        data={
            "kind": str(RelationKind.DISMISSED),
            "keys": [f"{discovery.source}:{discovery.source_item_id}"],
            "sort": "price",
        },
    )

    assert response.headers["location"] == "/suggestions?sort=price"


def test_the_default_order_stays_out_of_the_links(client: TestClient, db: Store) -> None:
    found(db)
    assert "sort=stars" not in client.get("/suggestions").text


def test_an_old_sort_address_still_sorts(client: TestClient, db: Store) -> None:
    """`?sortiert=preis` stand bis #70 in der Adresse und in Lesezeichen."""
    found(db, item_id="teuer", title="Kostet viel", price=499)
    found(db, item_id="billig", title="Kostet wenig", price=199)

    body = client.get("/suggestions?sortiert=preis").text

    assert body.index("Kostet wenig") < body.index("Kostet viel")
    assert "sort=price" in body


def test_sorting_by_occasion_works_against_the_real_type(
    client: TestClient, db: Store
) -> None:
    """Der Schlüssel vergleicht `str(item.reason)` mit "profile_author".

    Die Einheitsprobe in ``test_web_sorting`` reicht eine Zeichenkette herein
    und hätte einen Typwechsel nie bemerkt — hier kommt ein echter
    ``MatchReason`` durch die ganze Seite.
    """
    found(db, item_id="thema", title="Aus dem Regal", reason=MatchReason.GENRE_CATEGORY)
    found(db, item_id="autor", title="Von wem ich lese", reason=MatchReason.PROFILE_AUTHOR)

    body = client.get("/suggestions?sort=reason").text

    assert body.index("Von wem ich lese") < body.index("Aus dem Regal")


def test_a_book_by_an_ai_author_never_reaches_the_stack(
    client: TestClient, db: Store
) -> None:
    """Und es kostet kein Urteil: gefiltert wird vor dem Tor (#31)."""
    found(db, item_id="ki", title="Die Glocke von Kirchberg", author="Matze K",
          blurb="Der Autor verwendet zum Erstellen seiner Texte meistens "
                "künstliche Intelligenz.")
    found(db, item_id="echt", title="Ein handgeschriebener Fund", author="Wer Auch Immer")

    body = client.get("/suggestions").text

    assert "Ein handgeschriebener Fund" in body
    assert "Die Glocke von Kirchberg" not in body
    assert "1 KI-erzeugt" in body


def test_the_whole_work_goes_not_just_the_declaring_title(
    client: TestClient, db: Store
) -> None:
    """Die Angabe steht nur auf der Detailseite, und die wird allein für
    Bücher geholt, die gleich beurteilt werden — ohne den Schluss auf die
    Autorenschaft bliebe der Rest des Werks stehen."""
    found(db, item_id="mit", title="Mit Detailseite", author="Matze K",
          blurb="Matze K. ist ein deutscher KI-Autor.")
    found(db, item_id="ohne", title="Nur ein Teaser", author="Matze K",
          blurb="Im Jahr 2100 verändert sich Pegau.")

    body = client.get("/suggestions").text

    assert "Nur ein Teaser" not in body
    assert "2 KI-erzeugt" in body




# --- das Urteil rechnet der Code (#48) ------------------------------------------


@needs_vocabulary
def test_the_stack_orders_by_percent_not_by_stars(client: TestClient, db: Store) -> None:
    """Zwei Funde mit denselben Sternen stehen nach ihrer Prozentzahl."""
    middling = found(db, item_id="a", title="Der mittlere Fund")
    strong = found(db, item_id="b", title="Der starke Fund")
    verdict(db, middling, stars=4, pitch="Trägt drei Muster.")
    verdict(db, strong, stars=5, pitch="Trägt die Facette.")

    items = view.pending(db, load_settings()).items

    assert [i.title for i in items] == ["Der starke Fund", "Der mittlere Fund"]
    assert items[0].percent > items[1].percent


@needs_vocabulary
def test_the_row_shows_the_percent_beside_the_stars(client: TestClient, db: Store) -> None:
    verdict(db, found(db, title="Der Kannibalenhügel"), stars=4, pitch="Kurz und knapp.")

    body = client.get("/suggestions").text

    assert "56 %" in body  # die ganze Facette "gezeichnete Figur · hart"
    assert "aus deinem Leseprofil gerechnet" in body


@needs_vocabulary
def test_a_new_profile_reorders_the_stack_without_asking_the_model(
    client: TestClient, db: Store
) -> None:
    """Eine neue Fassung wirkt sofort auf alles, weil der Code rechnet
    (Abnahme in #48)."""
    from ebook_watchlist.judging.facets import Liked, ReadingProfile

    verdict(db, found(db, item_id="a", title="Trägt eine Sache"), stars=2, pitch="Eins.")
    assert view.pending(db, load_settings()).hidden_weak == 1

    # Jetzt mag sie auch das Poetische, über das die Form vorher nichts wusste.
    give_profile(db, profile=ReadingProfile(
        facets=(), counterweights=(),
        liked=(Liked("brooding"), Liked("lyrical")),
    ))

    pile = view.pending(db, load_settings())

    assert [i.title for i in pile.items] == ["Trägt eine Sache"]
    assert pile.hidden_weak == 0


def test_without_a_profile_nothing_is_judged_and_the_page_says_so(
    client: TestClient, db: Store
) -> None:
    """Ohne Leseprofil keine Sterne, kein Vorfilter, und die Seite nennt den
    Weg (ADR 33, Punkt 8)."""
    found(db, item_id="b", title="Beta")
    found(db, item_id="a", title="Alpha")

    pile = view.pending(db, load_settings())
    body = client.get("/suggestions").text

    assert pile.no_profile and all(i.stars is None for i in pile.items)
    assert "data-no-profile" in body and "Erstaufnahme machen" in body


@needs_vocabulary
def test_with_a_profile_the_page_does_not_send_her_back_to_the_intake(
    client: TestClient, db: Store
) -> None:
    give_profile(db)
    found(db, title="Ein Fund")

    assert "data-no-profile" not in client.get("/suggestions").text


def test_the_hidden_count_names_the_threshold_of_the_scheme() -> None:
    assert view.Pile((), 0, 0, hidden_weak=2, threshold=4).hidden == ((2, "unter vier Sternen"),)


def test_a_pile_with_an_unreadable_vocabulary_does_not_blame_the_missing_profile(
    client: TestClient, db: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Es gibt ein Profil, nur das Vokabular fehlt: "erst die Erstaufnahme
    machen" wäre dann falsch."""
    from ebook_watchlist.judging import judge as judging
    from ebook_watchlist.judging.facets import Liked, ReadingProfile

    db.put_reading_profile(
        load_settings().slug, ReadingProfile((), (), (Liked("quest"),)), cause="Test", now=NOW
    )
    monkeypatch.setattr(judging, "load_vocabulary", lambda: (_ for _ in ()).throw(
        judging.VocabularyError("fehlt")))
    found(db, title="Ein Fund")

    pile = view.pending(db, load_settings())

    assert not pile.no_profile
    assert "data-no-profile" not in client.get("/suggestions").text


def test_a_short_story_is_hidden_and_counted(client: TestClient, db: Store) -> None:
    """Kurzgeschichten stehen nicht im Stapel; die Zeile darüber nennt ihre Zahl (#73)."""
    from dataclasses import replace

    discovery = found(db, item_id="k", title="BattleTech - Onikuma")
    db.append(db.start_run("test", "cli", NOW), "test", [replace(discovery, pages=48,
                                                                 observed_at=NOW)], NOW)

    pile = view.pending(db, load_settings())

    assert "BattleTech - Onikuma" not in [i.title for i in pile.items]
    assert pile.hidden_short == 1
    assert "1 Kurzgeschichte" in client.get("/suggestions").text


def test_a_short_story_is_known_by_its_isbn(db: Store) -> None:
    """*Broken House* bei OverDrive ohne Seitenzahl; beam kennt dieselbe ISBN
    mit 40 Seiten — auch dieser Fund verlässt den Stapel (ADR 34)."""
    from dataclasses import replace

    at_shop = found(db, item_id="605720", title="Broken House", isbn="9783104038230",
                    price=1099, reason=MatchReason.PROFILE_AUTHOR)
    db.append(db.start_run("test", "cli", NOW), "test",
              [replace(at_shop, source="overdrive", source_item_id="4927425",
                       price_cents=None, observed_at=NOW),
               replace(at_shop, pages=40, observed_at=NOW)], NOW)

    pile = view.pending(db, load_settings())

    assert not pile.items
    # Ein Buch, eine Kurzgeschichte — nicht eine je Quelle.
    assert pile.hidden_short == 1



def test_a_book_shown_from_one_source_is_not_counted_as_hidden(db: Store) -> None:
    """*Broken House* bei beam zu teuer, bei OverDrive frei: es steht im Stapel
    und zählt deshalb nicht als „zu teuer" ausgeblendet."""
    from dataclasses import replace

    from ebook_watchlist.models import Availability

    at_shop = found(db, item_id="605720", title="Broken House", isbn="9783104038230",
                    price=1099, reason=MatchReason.PROFILE_AUTHOR)
    today = datetime.now()
    db.append(db.start_run("test", "cli", today), "test", [replace(
        at_shop, source="overdrive", source_item_id="4927425", price_cents=None,
        availability=Availability.AVAILABLE, observed_at=today)], today)

    pile = view.pending(db, load_settings())

    assert [s.source for s in pile.items] == ["overdrive"]
    assert pile.hidden_priced == 0


def test_an_old_library_availability_does_not_count(client: TestClient, db: Store) -> None:
    """Ein Bibliotheksfund, der seit Tagen nicht mehr gesehen wurde, ist nicht
    mehr sicher frei — zu leihen verspricht der Stapel nur Frisches (Review)."""
    from dataclasses import replace
    from datetime import timedelta

    from ebook_watchlist.models import Availability

    alt = found(db, item_id="alt", title="Längst weg", source="onleihe", price=None)
    db.append(db.start_run("test", "cli", NOW), "test",
              [replace(alt, availability=Availability.AVAILABLE,
                       observed_at=datetime.now() - timedelta(days=5))], NOW)

    assert "Längst weg" not in [i.title for i in view.pending(db, load_settings()).items]


def test_one_book_at_two_sources_is_one_suggestion(db: Store) -> None:
    """„Broken House" stand zweimal im Stapel, bei beam und bei OverDrive — mit
    derselben ISBN. Es bleibt eine Zeile, und die ausleihbare geht vor."""
    from dataclasses import replace

    from ebook_watchlist.models import Availability

    at_shop = found(db, item_id="605720", title="Broken House - Düstere Ahnung",
                    isbn="9783104038230", price=299, reason=MatchReason.PROFILE_AUTHOR)
    # Heute gesehen: eine alte Verfügbarkeit einer Bibliothek zählt nicht.
    today = datetime.now()
    run_id = db.start_run("test", "cli", today)
    db.append(run_id, "test", [replace(
        at_shop, source="overdrive", source_item_id="4927425", price_cents=None,
        title="Broken House--Düstere Ahnung", availability=Availability.AVAILABLE,
    )], today)

    pile = view.pending(db, load_settings())

    assert [(s.source, s.title) for s in pile.items] == [
        ("overdrive", "Broken House--Düstere Ahnung")
    ]
    assert pile.total == 1


def test_a_later_volume_leaves_the_pile_and_is_counted(db: Store) -> None:
    """Nicht mitten in einer Reihe anfangen — außer bei einer Autorin, der die
    Leserin folgt."""
    found(db, item_id="a", title="Shadow. Band 2", author="Jemand Anderes")
    found(db, item_id="b", title="Otherland. Band 2", author="Tad Williams")
    db.put_interest("test", "author", "Tad Williams", now=NOW)

    pile = view.pending(db, load_settings())

    assert [s.title for s in pile.items] == ["Otherland. Band 2"]
    assert (1, "mitten in einer Reihe") in pile.hidden


def test_a_library_list_is_not_shown_as_a_genre(client: TestClient, db: Store) -> None:
    """„Lucky Day" stand in der Bernstein-Pille eines Themas und unter dem
    Filter „Themen" (26.09.2026). Eine Liste der Bibliothek ist ihre eigene
    Herkunft."""
    from dataclasses import replace

    from ebook_watchlist.models import Availability

    shelf = found(db, item_id="t", title="Ein Thriller")
    today = datetime.now()
    run_id = db.start_run("test", "cli", today)
    db.append(run_id, "test", [replace(
        shelf, source="overdrive", source_item_id="l", title="Der Hausmann", price_cents=None,
        category="Lucky Day", availability=Availability.AVAILABLE,
    )], today)

    pile = view.pending(db, load_settings())
    by_title = {s.title: s for s in pile.items}
    assert by_title["Der Hausmann"].from_list
    assert not by_title["Ein Thriller"].from_list

    themes = view.pending(db, load_settings(), reason="genre_category")
    assert [s.title for s in themes.items] == ["Ein Thriller"]


@pytest.fixture
def both_places(db: Store) -> None:
    """Je ein Fund im Shop, in der Bibliothek (aus Thema und Liste) und in beiden."""
    from dataclasses import replace

    from ebook_watchlist.models import Availability

    shop = found(db, item_id="s", title="Nur Shop")
    both = found(db, item_id="b", title="Beides", isbn="9783104038230", price=299)
    lent = replace(shop, source="overdrive", price_cents=None,
                   availability=Availability.AVAILABLE)
    today = datetime.now()
    db.append(db.start_run("test", "cli", today), "test", [
        replace(lent, source_item_id="t", title="9mm Cut", category="FIC031000"),
        replace(lent, source_item_id="l", title="Der Hausmann", category="Lucky Day"),
        replace(lent, source_item_id="b", title=both.title, isbn=both.isbn),
    ], today)


def titles_in(body: str) -> set[str]:
    return {t for t in ("Nur Shop", "Beides", "9mm Cut", "Der Hausmann") if f'title="{t}"' in body}


def test_the_pile_filters_by_place(client: TestClient, both_places: None) -> None:
    """„Bibliothekslisten" zeigte 12 von 64 Büchern der Bibliothek (26.12.2026)."""
    library = {"Beides", "9mm Cut", "Der Hausmann"}
    assert titles_in(client.get("/suggestions").text) == library | {"Nur Shop"}
    assert titles_in(client.get("/suggestions?place=library").text) == library
    assert titles_in(client.get("/suggestions?place=shop").text) == {"Beides", "Nur Shop"}
    # Ein unbekannter Ort filtert nichts; das alte Lesezeichen führt zur Bibliothek.
    assert len(titles_in(client.get("/suggestions?place=mars").text)) == 4
    assert titles_in(client.get("/suggestions?reason=library_list").text) == library


def test_place_reason_and_order_keep_each_other(client: TestClient, both_places: None) -> None:
    body = " ".join(client.get("/suggestions?place=library&reason=genre_category&sort=price")
                    .text.split())

    assert '<option value="library" selected>Bibliothek (2)</option>' in body
    assert '<option value="shop">Shop (2)</option>' in body
    assert "Bibliothekslisten" not in body
    assert "reason=profile_author&amp;sort=price&amp;place=library" in body
    assert '<input type="hidden" name="place" value="library">' in body


def test_a_decision_and_loading_more_keep_the_place(
    client: TestClient, both_places: None
) -> None:
    more = client.post("/suggestions/more", data={"place": "shop"}).text
    assert titles_in(more) == {"Beides", "Nur Shop"}

    answer = client.post("/suggestions/decide", follow_redirects=False, data={
        "kind": "dismissed", "keys": "beam:s", "place": "shop"})
    assert answer.headers["location"] == "/suggestions?place=shop"


def test_one_place_alone_is_no_choice(client: TestClient, db: Store) -> None:
    found(db, title="Nur Shop")

    assert '<select name="place"' not in client.get("/suggestions").text


def test_an_empty_place_offers_the_way_back(client: TestClient, db: Store) -> None:
    found(db, title="Nur Shop")

    body = client.get("/suggestions?place=library").text

    assert "in der Bibliothek" in body and "alle zeigen" in body


def test_a_chosen_place_stays_visible_when_nothing_else_is_left(
    client: TestClient, db: Store
) -> None:
    """Sonst filterte die Seite, ohne es zu zeigen."""
    found(db, title="Nur Shop")

    assert '<option value="shop" selected>' in client.get("/suggestions?place=shop").text


def test_the_find_page_does_not_show_a_library_list_as_a_genre(
    client: TestClient, db: Store
) -> None:
    from dataclasses import replace

    from ebook_watchlist.models import Availability

    shelf = found(db, item_id="t", title="Ein Thriller")
    db.append(db.start_run("test", "cli", NOW), "test", [replace(
        shelf, source="overdrive", source_item_id="l", title="Der Hausmann", price_cents=None,
        category="Lucky Day", availability=Availability.AVAILABLE,
    )], NOW)

    body = client.get("/discovery/overdrive/l").text

    assert "Lucky Day" in body and "bg-amber/15 text-amber\">Lucky Day" not in body
    assert 'href="#ic-lib"/></svg>Lucky Day' in body


def test_a_borderline_verdict_says_knapp() -> None:
    """Ein Urteil nah an der Schwelle trägt „knapp“ (#81) — wo immer Sterne stehen."""
    from ebook_watchlist.web.app import TEMPLATES

    render = TEMPLATES.env.from_string(
        '{% from "_verdict_stars.html" import verdict_stars %}'
        "{{ verdict_stars(3, 41, borderline=b) }}").render

    assert "knapp" in render(b=True) and "knapp" not in render(b=False)


def test_a_bundle_on_the_pile_names_its_volumes(client: TestClient, db: Store) -> None:
    """Auch die Karte sagt, was drinsteckt und was sie dazu gesagt hat (ADR 38)."""
    found(db, item_id="2", title="Kakerlaken", author="Jo Nesbø", isbn="9783548920726",
          reason=MatchReason.PROFILE_AUTHOR)
    found(db, item_id="3", title="Rotkehlchen", author="Jo Nesbø", isbn="9783548920665",
          reason=MatchReason.PROFILE_AUTHOR)
    found(db, item_id="4", title="Kakerlaken / Rotkehlchen", author="Jo Nesbø",
          isbn="9783843713474", reason=MatchReason.PROFILE_AUTHOR)
    book = db.find_or_create_book(isbn="9783548920665", title="Rotkehlchen",
                                  author="Jo Nesbø", now=NOW)
    db.put_relation("test", book.id, "owned", now=NOW)

    page = client.get("/suggestions").text

    assert "Enthält" in page
    assert "Rotkehlchen</span> (im Besitz)" in page.replace("\n", "")


@needs_vocabulary
def test_a_volume_of_a_liked_series_is_not_held_back(client: TestClient, db: Store) -> None:
    """Ein Band einer gemochten Reihe fällt nie unter die Schwelle (ADR 45, #121);
    die Zeile sagt, warum er dasteht."""
    liked = db.find_or_create_book(isbn="9783000000011", title="Kriegsklingen",
                                   author="Joe Abercrombie", now=NOW)
    db.put_relation(load_settings().slug, liked.id, str(RelationKind.LIKED), now=NOW)
    db.assign_series("9783000000011", "Klingen-Saga", "Joe Abercrombie", "1")
    db.assign_series("9783000000012", "Klingen-Saga", "Joe Abercrombie", "2")
    weak = found(db, title="Feuerklingen", author="Joe Abercrombie", isbn="9783000000012")
    verdict(db, weak, stars=2, pitch="Nur Genre-Nähe.")

    pile = view.pending(db, load_settings())

    assert [(i.title, i.stars) for i in pile.items] == [("Feuerklingen", 3)]
    assert pile.hidden_weak == 0
    assert "Fortsetzung von „Kriegsklingen“" in client.get("/suggestions").text


def test_a_find_of_a_followed_author_may_be_a_new_volume(client: TestClient, db: Store) -> None:
    """Reihe nur von Hand, beobachtet: ein neues Buch der Autor:in kommt mit
    „vielleicht ein neuer Band der …“ und einem Knopf zum Zuordnen. Von selbst
    zugeordnet wird nichts (ADR 45)."""
    from ebook_watchlist.catalog import series_watch

    slug = load_settings().slug
    db.find_or_create_book(isbn="9783000000011", title="Kriegsklingen",
                           author="Joe Abercrombie", now=NOW)
    db.assign_series("9783000000011", "Klingen-Saga", "Joe Abercrombie", "1")
    series_id = db.series_of(["9783000000011"])["9783000000011"].id
    series_watch.watch(db, slug, series_id, now=NOW)
    new = found(db, item_id="n", title="Schattenklingen", author="Joe Abercrombie",
                isbn="9783000000019")

    pile = view.pending(db, load_settings())
    body = client.get("/suggestions").text

    assert pile.items[0].maybe_series == (series_id, "Klingen-Saga")
    assert "vielleicht ein neuer Band der Klingen-Saga" in body
    assert "9783000000019" not in db.series_of(["9783000000019"])

    client.post(f"/discovery/{new.source}/{new.source_item_id}/series",
                data={"series_id": str(series_id)})

    assert db.series_of(["9783000000019"])["9783000000019"].id == series_id
    assert view.pending(db, load_settings()).items[0].maybe_series is None
