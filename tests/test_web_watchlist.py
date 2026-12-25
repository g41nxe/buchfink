"""Die Watchlist verwalten — das erste schreibende Bild (Ticket 06)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import describe, give_profile, needs_vocabulary
from ebook_watchlist import paths
from ebook_watchlist.config import load_settings
from ebook_watchlist.models import LinkOutcome, MatchReason, Observation
from ebook_watchlist.relations import RelationKind
from ebook_watchlist.store import Store
from ebook_watchlist.web import create_app, sorting
from ebook_watchlist.web import watchlist as view
from test_web_home import finished_run

NOW = datetime(2026, 9, 4, 20, 0)


@pytest.fixture
def client(data_dir: Path) -> TestClient:
    # follow_redirects, weil jede Schreibaktion auf die Liste zurueckleitet.
    return TestClient(create_app(), raise_server_exceptions=False, follow_redirects=True)


@pytest.fixture
def db(data_dir: Path) -> Store:
    return Store(paths.db_path())


# --- die Liste --------------------------------------------------------------


def test_the_watched_books_are_listed(client: TestClient) -> None:
    body = client.get("/watchlist").text
    assert "Die sieben Schwestern" in body


def test_the_page_is_reachable_from_the_dashboard(client: TestClient) -> None:
    """Eine Seite ohne Weg dorthin ist keine Seite."""
    assert '/watchlist' in client.get("/overview").text


# --- aufnehmen --------------------------------------------------------------


def test_a_book_can_be_added_by_title_and_author(client: TestClient, db: Store) -> None:
    client.post("/watchlist/add", data={"title": "Providence", "author": "Max Barry"})

    titles = {book.title for book in db.books()}
    assert "Providence" in titles


def test_adding_does_not_search_the_sources(client: TestClient, db: Store) -> None:
    """Die Oberflaeche scrapt nie (ADR 3). Sie schreibt die Beziehung; der
    naechste Lauf sucht das Buch — und bis dahin sagt die Seite das."""
    body = client.post(
        "/watchlist/add", data={"title": "Providence", "author": "Max Barry"}
    ).text

    book = next(b for b in db.books() if b.title == "Providence")
    assert db.book_sources(book.id) == []
    assert "noch nicht gesucht" in body


def test_an_empty_title_is_refused_quietly(client: TestClient, db: Store) -> None:
    before = len(db.books())
    client.post("/watchlist/add", data={"title": "   ", "author": "Wer auch immer"})
    assert len(db.books()) == before


def test_adding_the_same_book_twice_does_not_duplicate_it(
    client: TestClient, db: Store
) -> None:
    for _ in range(2):
        client.post("/watchlist/add", data={"title": "Providence", "author": "Max Barry"})
    assert [b.title for b in db.books()].count("Providence") == 1


def test_a_new_title_says_nothing_about_existing(client: TestClient) -> None:
    body = client.post(
        "/watchlist/add", data={"title": "Providence", "author": "Max Barry"}
    ).text

    assert "gab es schon" not in body and "steht schon auf der Watchlist" not in body


def test_a_book_that_already_exists_says_so_and_how_the_reader_holds_it(
    client: TestClient, db: Store
) -> None:
    """Wer „Auslöschung" eintippt, das er schon besitzt, soll nicht glauben, es
    sei neu — und nicht überrascht sein, dass es jetzt auch beobachtet wird."""
    book = db.find_or_create_book(isbn=None, title="Auslöschung", author="Jeff VanderMeer",
                                  now=NOW)
    db.put_relation(load_settings().slug, book.id, str(RelationKind.OWNED), now=NOW)

    body = client.post(
        "/watchlist/add", data={"title": "auslöschung", "author": "Jeff VanderMeer"}
    ).text

    assert "gab es schon" in body and "im Besitz" in body
    assert f'href="/book/{book.id}"' in body
    assert [b.title for b in db.books()].count("Auslöschung") == 1


def test_a_book_that_is_already_watched_says_nothing_changed(
    client: TestClient, db: Store
) -> None:
    client.post("/watchlist/add", data={"title": "Providence", "author": "Max Barry"})

    body = client.post(
        "/watchlist/add", data={"title": "Providence", "author": "Max Barry"}
    ).text

    assert "steht schon auf der Watchlist" in body and "gab es schon" not in body


def test_a_made_up_address_shows_no_notice(client: TestClient) -> None:
    body = client.get("/watchlist?existing=99999").text

    assert "gab es schon" not in body and "steht schon auf der Watchlist" not in body


# --- pausieren und fortsetzen ----------------------------------------------


def test_pausing_never_deletes(client: TestClient, db: Store) -> None:
    """Dass ein Buch einmal beobachtet wurde, ist selbst eine Auskunft (ADR 18)."""
    book = db.books()[0]

    client.post(f"/watchlist/{book.id}/active", data={"active": "0"})

    active = db.relations("test", kind=str(RelationKind.WATCHING))
    assert book.id not in {row.book_id for row in active}
    kept = [r for r in db.relations_of("test", book.id) if r.kind == RelationKind.WATCHING]
    assert kept and kept[0].active is False


def test_a_paused_entry_can_be_resumed(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/active", data={"active": "0"})

    client.post(f"/watchlist/{book.id}/active", data={"active": "1"})

    active = db.relations("test", kind=str(RelationKind.WATCHING))
    assert book.id in {row.book_id for row in active}


def test_a_paused_entry_still_shows_on_the_page(client: TestClient, db: Store) -> None:
    """Sonst waere Pausieren von Loeschen nicht zu unterscheiden."""
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/active", data={"active": "0"})

    body = client.get("/watchlist").text
    assert book.title in body
    assert "· pausiert" in body


# --- die Statuszeile (dieselbe wie auf der Startseite) ----------------------


def test_the_watchlist_page_shows_when_it_was_last_checked(
    client: TestClient, db: Store
) -> None:
    finished_run(db, finished_at=datetime.now())

    body = client.get("/watchlist").text

    assert "zuletzt geprüft" in body


def test_the_watchlist_page_does_not_show_the_home_only_counts(
    client: TestClient, db: Store
) -> None:
    """Aenderungen und offene Vorschlaege gehoeren zur Startseite — hier waeren
    sie ein zweiter Grund, dieselbe Zeile zu bauen (27.09.2026)."""
    finished_run(db, finished_at=datetime.now(), deltas=3)

    body = client.get("/watchlist").text

    assert "Änderung" not in body
    assert "Vorschläge offen" not in body


def test_a_failed_last_run_is_named_on_the_watchlist_too(
    client: TestClient, db: Store
) -> None:
    finished_run(db, finished_at=datetime.now(), error="beam: kaputt")

    body = client.get("/watchlist").text

    assert "letzter Lauf fehlgeschlagen" in body


# --- die Zeichen der Zeile (#22) ---------------------------------------


def test_the_row_offers_actions_instead_of_a_menu(client: TestClient) -> None:
    """Dieselben Zeichen wie auf der Vorschlagsseite, nur eines mehr: das Menue
    verbarg, was man tun kann, und niemand oeffnet es zum Nachsehen."""
    body = client.get("/watchlist").text

    for label in ("Ausschließen", "Hab ich", "jetzt nachsehen"):
        assert f'aria-label="{label}"' in body
    assert "ic-dots" not in body


def test_a_paused_entry_is_marked_as_such(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/active", data={"active": "0"})

    body = client.get("/watchlist").text

    assert "· pausiert" in body


def test_finishing_an_entry_offers_to_take_it_back(client: TestClient, db: Store) -> None:
    """Kein Dialog vorher, ein Weg zurueck danach — wie auf der Startseite
    (ADR 30)."""
    book = db.books()[0]

    body = client.post(
        f"/watchlist/{book.id}/finish", data={"kind": str(RelationKind.OWNED)}
    ).text

    assert book.title in body
    assert "Rückgängig" in body


def test_taking_a_finished_entry_back_puts_it_on_the_list_again(
    client: TestClient, db: Store
) -> None:
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/finish", data={"kind": str(RelationKind.OWNED)})

    client.post(
        "/watchlist/undo",
        data={"book_id": str(book.id), "kind": str(RelationKind.OWNED)},
    )

    watching = db.relations("test", kind=str(RelationKind.WATCHING))
    assert book.id in {row.book_id for row in watching}
    owned = db.relations("test", kind=str(RelationKind.OWNED))
    assert book.id not in {row.book_id for row in owned}


# --- auf eine Art Quelle einschraenken --------------------------------------


def test_an_entry_can_be_restricted_to_one_kind_of_source(
    client: TestClient, db: Store
) -> None:
    book = db.books()[0]

    client.post(f"/book/{book.id}/restrict", data={"restrict": "library"})

    relation = next(
        r for r in db.relations_of("test", book.id) if r.kind == RelationKind.WATCHING
    )
    assert '"restrict": "library"' in relation.details


def test_an_empty_restriction_means_every_source_not_none(
    client: TestClient, db: Store
) -> None:
    book = db.books()[0]
    client.post(f"/book/{book.id}/restrict", data={"restrict": "shop"})

    client.post(f"/book/{book.id}/restrict", data={"restrict": ""})

    relation = next(
        r for r in db.relations_of("test", book.id) if r.kind == RelationKind.WATCHING
    )
    assert "restrict" not in relation.details


def test_an_unknown_restriction_is_refused(client: TestClient, db: Store) -> None:
    """Jede Schreibaktion geht durch dieselbe Pruefung wie der Lader (Ticket 05)."""
    book = db.books()[0]
    response = client.post(f"/book/{book.id}/restrict", data={"restrict": "beam"})

    assert response.status_code == 500
    relation = next(
        r for r in db.relations_of("test", book.id) if r.kind == RelationKind.WATCHING
    )
    assert "beam" not in relation.details


def test_restricting_keeps_the_note(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    db.put_relation(
        "test", book.id, str(RelationKind.WATCHING), now=NOW, note="wichtig"
    )

    client.post(f"/book/{book.id}/restrict", data={"restrict": "library"})

    relation = next(
        r for r in db.relations_of("test", book.id) if r.kind == RelationKind.WATCHING
    )
    assert "wichtig" in relation.details


# --- eine unklare Zuordnung von Hand festmachen -----------------------------


def test_an_unsure_link_asks_for_a_decision(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    db.put_book_source(
        book.id,
        "beam",
        outcome=str(LinkOutcome.UNSURE),
        url="https://beam.invalid/1",
        resolved_at=NOW,
        matched_title="Die sieben Schwestern - Band 2",
        matched_author="Lucinda Riley",
        reason="zwei gleich gute Treffer",
    )

    body = client.get("/watchlist").text
    assert "Die sieben Schwestern - Band 2" in body
    # Die Karte traegt jetzt den Titel selbst; "Das ist es" gab es, als es
    # genau eine Option gab (Ticket 41).
    assert "Welches Buch ist das richtige?" in body


def test_the_question_says_which_source_is_asking(client: TestClient, db: Store) -> None:
    """Die Entscheidung gilt für *eine* Quelle: derselbe Titel kann im Shop
    richtig zugeordnet sein und in der Bibliothek offen. Ohne den Namen steht
    die Frage da, als ginge es um das Buch überhaupt."""
    book = db.books()[0]
    db.put_book_source(
        book.id,
        "onleihe",
        outcome=str(LinkOutcome.UNSURE),
        url="https://voebb.invalid/1",
        resolved_at=NOW,
        matched_title="Achtsam morden im Hier und Jetzt",
        matched_author="Dusse, Karsten",
        reason="der gesuchte Titel steckt im gefundenen",
    )

    body = client.get("/watchlist").text

    # Im Fragetext selbst, nicht irgendwo auf der Seite: die Quellenkacheln
    # nennen die Onleihe ohnehin.
    question = body[body.index("Welches Buch ist das richtige?") :][:400]
    assert "Onleihe" in question


def test_a_not_found_link_asks_nobody(client: TestClient, db: Store) -> None:
    """Nicht im Katalog ist eine Antwort, keine Frage — genau die Verwechslung,
    die die alte Aufmerksamkeitsliste unbrauchbar machte (Ticket 04)."""
    book = db.books()[0]
    db.put_book_source(book.id, "onleihe", outcome=str(LinkOutcome.NOT_FOUND), resolved_at=NOW)

    body = client.get("/watchlist").text
    assert "Das ist es" not in body
    assert "nicht im Katalog" in body


def test_picking_a_candidate_records_that_a_human_decided(
    client: TestClient, db: Store
) -> None:
    """``confirmed`` statt ``linked``: ein Mensch hat entschieden, keine Heuristik."""
    book = db.books()[0]
    db.put_book_source(
        book.id, "beam", outcome=str(LinkOutcome.UNSURE), resolved_at=NOW,
        matched_title="Irgendwas", url="https://beam.invalid/1",
    )

    client.post(
        f"/watchlist/{book.id}/confirm",
        data={"source": "beam", "url": "https://beam.invalid/1"},
    )

    link = db.get_book_source(book.id, "beam")
    assert '"outcome": "confirmed"' in link.details
    assert link.url == "https://beam.invalid/1"


def test_an_edition_in_another_language_is_marked_on_the_row(
    client: TestClient, db: Store
) -> None:
    """Abnahme #77: ein englischer Titel, den die Bibliothek nur auf Englisch
    führt, wird gefunden — und als englisch gekennzeichnet. Sonst hielte die
    Leserin „ausleihbar" für die deutsche Ausgabe."""
    book = db.books()[0]
    db.put_book_source(
        book.id, "overdrive", outcome=str(LinkOutcome.LINKED), url="https://od.invalid/1",
        resolved_at=NOW, language="eng",
    )

    body = client.get("/watchlist").text

    assert "englisch" in body


def test_a_german_edition_carries_no_language_mark(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    db.put_book_source(
        book.id, "overdrive", outcome=str(LinkOutcome.LINKED), url="https://od.invalid/1",
        resolved_at=NOW, language="ger",
    )

    entry = view.entries(db, load_settings())[0]

    assert entry.other_languages == ()


def test_an_open_question_marks_no_language(db: Store) -> None:
    """Gekennzeichnet wird die Ausgabe, die gilt — nicht eine, die zur Wahl steht."""
    book = db.books()[0]
    db.put_book_source(
        book.id, "overdrive", outcome=str(LinkOutcome.UNSURE), url="https://od.invalid/1",
        resolved_at=NOW, language="eng",
    )

    assert view.entries(db, load_settings())[0].other_languages == ()


def test_confirming_an_english_candidate_keeps_its_language(
    client: TestClient, db: Store
) -> None:
    book = db.books()[0]
    db.put_book_source(
        book.id, "overdrive", outcome=str(LinkOutcome.UNSURE), resolved_at=NOW,
        candidates=[{"title": "Scythe", "author": "Neal Shusterman",
                     "url": "https://od.invalid/1", "cover_url": None, "language": "eng"}],
    )

    client.post(
        f"/watchlist/{book.id}/assign",
        data={"source": "overdrive", "url": "https://od.invalid/1", "action": "confirm"},
    )

    details = db.get_book_source(book.id, "overdrive").details
    assert '"outcome": "confirmed"' in details
    assert '"language": "eng"' in details


# --- die Zusammenstellung fuer sich ----------------------------------------


def test_entries_put_the_questions_first(db: Store) -> None:
    """Was ein Mensch entscheiden muss, steht oben."""
    quiet, asking = db.books()[0], db.find_or_create_book(
        isbn=None, title="Zzz Letzter", author="Wer", now=NOW
    )
    db.put_relation("test", asking.id, str(RelationKind.WATCHING), now=NOW)
    db.put_book_source(asking.id, "beam", outcome=str(LinkOutcome.UNSURE), resolved_at=NOW)

    rows = view.entries(db, load_settings())

    assert rows[0].book_id == asking.id
    assert rows[0].needs_attention
    assert any(row.book_id == quiet.id for row in rows)


def test_an_entry_shows_the_last_price_it_was_seen_at(db: Store) -> None:
    rows = {row.title: row for row in view.entries(db, load_settings())}
    swarm = rows.get("Der Schwarm")
    if swarm is not None and swarm.latest is not None:
        assert swarm.price is not None


# --- zwei Bibliotheken, eine Zeile ------------------------------------------


def test_one_library_lending_it_out_does_not_hide_the_other_one_having_it(
    db: Store,
) -> None:
    """Die Zeile zeigte die Beobachtung mit der hoechsten id — also die der
    zuletzt eingefuegten Quelle, und das ist die Reihenfolge in `profile.yaml`.
    Mit zwei Bibliotheken entschied der Zufall, welche von beiden die Zeile
    beschreibt: sagte die eine "ausleihbar" und die andere "verliehen", stand
    dort die falsche von beiden.

    "Ausleihbar" ist eine Aussage ueber das *Buch*: hat eine der Bibliotheken
    es da, hat die Leserin es da."""
    from ebook_watchlist.models import Availability, MatchReason, Observation

    settings = load_settings()
    book = db.find_or_create_book(isbn=None, title="Dark Matter", author="Crouch", now=NOW)
    db.put_relation(settings.slug, book.id, str(RelationKind.WATCHING), now=NOW)

    def sighting(source: str, availability: Availability) -> None:
        run_id = db.start_run(settings.slug, "cli", NOW)
        db.append(
            run_id,
            settings.slug,
            [
                Observation(
                    source=source,
                    source_item_id="1",
                    title="Dark Matter",
                    match_reason=MatchReason.WATCHLIST,
                    book_id=book.id,
                    availability=availability,
                    observed_at=NOW,
                )
            ],
            NOW,
        )

    sighting("onleihe", Availability.AVAILABLE)
    # Zuletzt eingefuegt, also frueher der Gewinner.
    sighting("overdrive", Availability.UNAVAILABLE)

    row = next(e for e in view.entries(db, settings) if e.book_id == book.id)

    assert row.availability == "ausleihbar"
    assert row.borrowable


def test_a_library_without_a_price_does_not_erase_the_shop_price(db: Store) -> None:
    """Eine Bibliothek nennt keinen Preis. War ihre Beobachtung die juengste,
    stand in der Zeile nichts — obwohl der Shop einen genannt hatte."""
    from ebook_watchlist.models import Availability, MatchReason, Observation

    settings = load_settings()
    book = db.find_or_create_book(isbn=None, title="Ein Buch", author="Wer", now=NOW)
    db.put_relation(settings.slug, book.id, str(RelationKind.WATCHING), now=NOW)

    sources = (("beam", 499, None), ("overdrive", None, Availability.UNKNOWN))
    for source, price, available in sources:
        run_id = db.start_run(settings.slug, "cli", NOW)
        db.append(
            run_id,
            settings.slug,
            [
                Observation(
                    source=source,
                    source_item_id="1",
                    title="Ein Buch",
                    match_reason=MatchReason.WATCHLIST,
                    book_id=book.id,
                    price_cents=price,
                    availability=available,
                    observed_at=NOW,
                )
            ],
            NOW,
        )

    row = next(e for e in view.entries(db, settings) if e.book_id == book.id)

    assert row.price == "4,99 €"


# --- je Quellenart ein Zeichen mit Zahl (#35) -------------------------------


def state(name: str, kind: str, found: bool = True) -> view.SourceState:
    return view.SourceState(
        name=name,
        outcome=str(LinkOutcome.LINKED if found else LinkOutcome.NOT_FOUND),
        url=f"https://{name}.invalid/1" if found else None,
        matched_title=None,
        matched_author=None,
        reason="",
        category=kind,
        display=name.capitalize(),
    )


def test_two_libraries_become_one_symbol_with_a_count() -> None:
    """Acht Zeichen in einer Zeile sind kein Ueberblick mehr, sondern ein
    Muster — und welche Bibliothek welches ist, sieht man ohnehin nicht. Die
    Zahl nennt, wie viele das Buch fuehren, nicht wie viele gefragt wurden."""
    groups = view.source_groups(
        (state("onleihe", "library", found=False),
         state("overdrive", "library"),
         state("beam", "shop"))
    )

    assert [(g.category, g.count, g.found) for g in groups] == [
        ("library", 1, True), ("shop", 1, True)]


def test_a_category_nobody_found_stays_dull() -> None:
    groups = view.source_groups(
        (state("onleihe", "library", found=False),
         state("overdrive", "library", found=False))
    )

    assert groups[0].found is False


def test_the_symbol_links_to_the_source_that_has_it() -> None:
    """Eine Quelle hat es: dorthin fuehrt der Klick. Mehrere: die Erste von
    ihnen, denn eine Zeile hat nur ein Ziel."""
    groups = view.source_groups(
        (state("onleihe", "library", found=False), state("overdrive", "library"))
    )

    assert groups[0].url == "https://overdrive.invalid/1"


def test_the_hint_names_every_source_of_the_category() -> None:
    """Die Zahl sagt wie viele, der Hinweis welche."""
    groups = view.source_groups(
        (state("onleihe", "library", found=False), state("overdrive", "library"))
    )

    assert groups[0].hint == "Overdrive: gefunden · Onleihe: nicht im Katalog"


# --- die Bewertung in der Zeile (#16) ---------------------------------------


@needs_vocabulary
def test_the_row_carries_the_verdict_of_the_code(client: TestClient, db: Store) -> None:
    """Dieselbe Spalte wie im Stapel: Sterne, Prozent und Pitch, vom Code aus
    dem Steckbrief gerechnet (#48). Die Zeile sagte bisher nur, was ein Buch
    kostet — nicht, ob es sich lohnt."""
    book = db.books()[0]
    db.append(
        db.start_run("test", "cli", NOW),
        "test",
        [Observation(source="beam", source_item_id="1", title=book.title,
                     match_reason=MatchReason.WATCHLIST, book_id=book.id,
                     isbn="9783000000042", price_cents=999, observed_at=NOW)],
        NOW,
    )
    give_profile(db)
    describe(db, "isbn:9783000000042", 4, "Ein Forscher, 1977 tief in einer Mine.")

    entry = next(e for e in view.entries(db, load_settings()) if e.book_id == book.id)

    assert (entry.stars, entry.percent) == (4, 56)
    assert entry.pitch == "Ein Forscher, 1977 tief in einer Mine."
    assert "Ein Forscher" in client.get("/watchlist").text


@needs_vocabulary
def test_a_title_without_a_find_carries_its_portrait_at_the_book(db: Store) -> None:
    """Beim Hinzufügen gibt es keinen Fund, an dem der Steckbrief hängen könnte
    (#38) — er hängt am Buch."""
    from ebook_watchlist.judging.ratings import book_subject

    book = db.books()[0]
    give_profile(db)
    describe(db, book_subject(book.id), 3, "Am Buch.")

    entry = next(e for e in view.entries(db, load_settings()) if e.book_id == book.id)

    assert (entry.stars, entry.pitch) == (3, "Am Buch.")


def test_a_title_nobody_judged_shows_no_stars(db: Store) -> None:
    """Null Sterne waeren eine Aussage, "noch nicht bewertet" ist keine."""
    entry = view.entries(db, load_settings())[0]

    assert entry.stars is None
    assert entry.pitch is None


# --- sortieren (#37) --------------------------------------------------------


def test_the_list_offers_every_sort_key(client: TestClient) -> None:
    """Ein Auswahlfeld, und darin stehen die Schluessel mit ihrer Richtung."""
    body = client.get("/watchlist").text

    assert "Sortiert nach" in body
    for order in sorting.WATCHLIST:
        assert order.label in body


def test_the_address_decides_the_order(client: TestClient, db: Store) -> None:
    old = view.add(db, "test", title="Zuerst da", author=None, now=datetime(2026, 1, 1))
    new = view.add(db, "test", title="Eben erst", author=None, now=datetime(2026, 9, 1))
    assert old != new

    body = client.get("/watchlist?sort=new").text

    assert body.index("Eben erst") < body.index("Zuerst da")


def test_the_chosen_order_is_the_one_the_field_shows(client: TestClient) -> None:
    """Sonst sortiert die Seite nach dem einen und behauptet das andere."""
    body = client.get("/watchlist?sort=price").text
    assert 'value="price" selected' in body


def test_an_unknown_order_falls_back_instead_of_failing(client: TestClient) -> None:
    """Ein Tippfehler in der Adresse ist kein Grund, die Liste zu verweigern
    (ADR 7)."""
    response = client.get("/watchlist?sort=gibtsnicht")

    assert response.status_code == 200
    assert f'value="{sorting.WATCHLIST[0].slug}" selected' in response.text


def test_the_filter_for_open_assignments_keeps_the_order(
    client: TestClient, db: Store
) -> None:
    """Ein Filter wirft die Reihenfolge nicht weg."""
    book = db.books()[0]
    db.put_book_source(
        book.id, "beam", outcome=str(LinkOutcome.UNSURE), resolved_at=NOW,
        matched_title="Irgendwas", url="https://beam.invalid/1",
    )

    body = client.get("/watchlist?sort=price").text

    assert "only=unsure" in body
    assert "sort=price" in body


def test_an_old_address_keeps_its_order_and_filter(client: TestClient, db: Store) -> None:
    """Wer `?sortiert=preis` oder `?nur=unklar` als Lesezeichen hat, landet
    weiter in derselben Liste (#70)."""
    book = db.books()[0]
    db.put_book_source(
        book.id, "beam", outcome=str(LinkOutcome.UNSURE), resolved_at=NOW,
        matched_title="Irgendwas", url="https://beam.invalid/1",
    )

    body = client.get("/watchlist?sortiert=preis&nur=unklar").text

    assert 'value="price" selected' in body
    assert 'name="only" value="unsure"' in body
    assert "sort=price" in body


def test_the_remembered_order_moves_from_the_old_key(client: TestClient) -> None:
    """Der Browser merkte sich die Wahl bis #70 unter `sortiert:…`; der
    neue Schlüssel liest ihn einmal und übernimmt ihn."""
    body = client.get("/watchlist").text

    assert '"sort:/watchlist"' in body
    assert '"sortiert:/watchlist"' in body


def test_the_default_order_stays_out_of_the_links(client: TestClient) -> None:
    """`?sort=open` an jedem Verweis waere Laerm: die Voreinstellung gilt
    ohnehin."""
    assert "sort=open" not in client.get("/watchlist").text


# --- von der Watchlist nehmen, ohne Urteil (#72) ------------------------------------------


def test_removing_takes_the_entry_off_without_saying_anything_about_the_book(
    client: TestClient, db: Store
) -> None:
    book = db.books()[0]

    body = client.post(f"/watchlist/{book.id}/finish", data={"kind": "removed"}).text

    assert f'id="entry-{book.id}"' not in body
    assert "von der Watchlist genommen" in body and "Rückgängig" in body
    kinds = {r.kind: r for r in db.relations_of("test", book.id)}
    # Kein Besitz, kein Ausschließen, kein Urteil: es darf wieder vorgeschlagen werden.
    assert set(kinds) == {str(RelationKind.WATCHING)}
    assert not kinds[str(RelationKind.WATCHING)].active


def test_a_removed_entry_comes_back_with_undo(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/finish", data={"kind": "removed"})

    client.post("/watchlist/undo", data={"book_id": str(book.id), "kind": "removed"})

    assert f'id="entry-{book.id}"' in client.get("/watchlist").text


def test_a_removed_entry_is_not_a_paused_one(client: TestClient, db: Store) -> None:
    """Pausiert bleibt auf der Liste; entfernt nicht."""
    paused = db.books()[0]
    removed = db.find_or_create_book(isbn=None, title="Zweites Buch", author="B",
                                      now=datetime(2026, 9, 26, 12, 0))
    db.put_relation("test", removed.id, str(RelationKind.WATCHING),
                    now=datetime(2026, 9, 26, 12, 0))
    client.post(f"/watchlist/{paused.id}/active", data={"active": "0"})
    client.post(f"/watchlist/{removed.id}/finish", data={"kind": "removed"})

    body = client.get("/watchlist").text

    assert f'id="entry-{paused.id}"' in body
    assert f'id="entry-{removed.id}"' not in body


def test_watching_again_brings_a_removed_book_back(client: TestClient, db: Store) -> None:
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/finish", data={"kind": "removed"})

    client.post(f"/watchlist/{book.id}/active", data={"active": "1"})

    assert f'id="entry-{book.id}"' in client.get("/watchlist").text


def test_the_row_offers_to_take_the_entry_off_the_list(client: TestClient, db: Store) -> None:
    body = client.get("/watchlist").text

    assert 'aria-label="von der Watchlist nehmen"' in body



def test_a_removed_book_taken_up_again_can_be_paused(client: TestClient, db: Store) -> None:
    """Entfernt, wieder aufgenommen, pausiert: steht als pausiert da (Review)."""
    book = db.books()[0]
    client.post(f"/watchlist/{book.id}/finish", data={"kind": "removed"})
    client.post(f"/watchlist/{book.id}/active", data={"active": "1"})

    client.post(f"/watchlist/{book.id}/active", data={"active": "0"})

    assert f'id="entry-{book.id}"' in client.get("/watchlist").text
