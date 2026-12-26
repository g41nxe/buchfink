"""Nicht mitten in einer Reihe anfangen (Einstieg aus dem alten Leseprofil).

Die Regel stand als Prosa in ``leseprofil.yaml`` und ging mit dem alten
Sternemodell verloren (#52). Jetzt rechnet sie der Code, vor dem Tor.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ebook_watchlist.catalog.series import MidSeries, series_key
from ebook_watchlist.models import MatchReason, Observation


def find(title: str, *, subtitle: str | None = None, author: str = "Tad Williams",
         isbn: str | None = None, series: str | None = None,
         series_index: str | None = None) -> Observation:
    return Observation(source="beam", source_item_id="1", title=title, subtitle=subtitle,
                       author=author, isbn=isbn, series=series, series_index=series_index,
                       match_reason=MatchReason.GENRE_CATEGORY)


NOBODY = MidSeries(known={}, names={}, authors=frozenset(), followed=frozenset())


@pytest.mark.parametrize(("name", "key"), [
    ("Die Cormoran-Strike-Reihe", "cormoran strike"),
    ("Ein Wayward-Pines-Thriller", "wayward pines"),
    ("Ein Harry-Hole-Krimi", "harry hole"),
    ("Red Rising Saga", "red rising"),
    ("Achtsam morden-Reihe", "achtsam morden"),
    ("Southern-Reach-Trilogie", "southern reach"),
    ("Washington Poe und Tilly Bradshaw ermitteln", "washington poe und tilly bradshaw"),
    ("Art Mayer-Serie", "art mayer"),
    ("Scythe", "scythe"),
    ("Die Flüsse-von-London-Reihe (Peter Grant)", "flüsse von london"),
    ("Seifert und Theurer - Thriller", "seifert und theurer"),
])
def test_a_series_name_has_one_key(name: str, key: str) -> None:
    """Jede Quelle schreibt die Reihe anders; der Schlüssel ist derselbe (ADR 35)."""
    assert series_key(name) == key


def test_a_name_that_is_only_a_suffix_keeps_itself() -> None:
    """„Die Reihe" ist kein leerer Schlüssel."""
    assert series_key("Die Reihe") == "reihe"


def test_a_later_volume_named_in_the_title_is_mid_series() -> None:
    assert NOBODY(find("Otherland. Band 2", subtitle="Fluss aus blauem Feuer"))
    assert NOBODY(find("Happy Hour in der Hölle", subtitle="Bobby Dollar 2"))


def test_the_first_volume_and_a_standalone_are_not() -> None:
    assert not NOBODY(find("Otherland. Band 1"))
    assert not NOBODY(find("Der Schwarm", subtitle="Roman"))
    assert not NOBODY(find("Passagier 23"))
    # Eine nackte Zahl im Titel ist oft Teil des Namens: Einzelbände beide.
    assert not NOBODY(find("Station 11"))
    assert not NOBODY(find("Apartment 16"))


def test_the_dnb_knows_the_volume_the_title_hides() -> None:
    """„Immerkalt — Thriller": dritter Band der Immermorde, sagt nur die DNB."""
    series = MidSeries(known={"978": (1, "3")}, names={}, authors=frozenset(),
                       followed=frozenset())

    assert series(find("Immerkalt", subtitle="Thriller", isbn="978"))
    assert not MidSeries(known={"978": (1, "1")}, names={}, authors=frozenset(),
                         followed=frozenset())(find("Immerkalt", isbn="978"))


def test_the_library_names_the_volume_itself() -> None:
    """OverDrive nennt den Band in der Trefferliste (#83); *Ein Schrei, den
    niemand hört* ist Band 1 und bleibt."""
    assert NOBODY(find("Morning Star", series="Red Rising Saga", series_index="3"))
    assert not NOBODY(find("Ein Schrei, den niemand hört",
                           series="Detective Robert Kett", series_index="1"))


def test_the_stored_volume_outranks_the_finds_own() -> None:
    """Was zur ISBN gespeichert ist, ist schon nach Herkunft entschieden —
    die DNB vor OverDrive (ADR 35)."""
    series = MidSeries(known={"978": (1, "1")}, names={}, authors=frozenset(),
                       followed=frozenset())

    assert not series(find("Red Rising", isbn="978", series="Red Rising Saga",
                           series_index="3"))


def test_an_author_she_follows_may_continue_a_series() -> None:
    """„Reihen von Autor:innen, die ich ausdrücklich mag — dort kenne ich den Stand."""
    series = MidSeries(known={}, names={}, authors=frozenset({"tad williams"}),
                       followed=frozenset())

    assert not series(find("Otherland. Band 2", author="Tad Williams"))
    assert series(find("Shadow. Band 2", author="Jemand Anderes"))


def test_a_series_she_already_reads_may_continue() -> None:
    series = MidSeries(known={"978": (3, "2")}, names={},
                       authors=frozenset(), followed=frozenset({3}))

    assert not series(find("Wayward", author="Blake Crouch", isbn="978"))


def test_a_followed_series_is_recognised_under_another_name() -> None:
    """Onleihe schreibt „Die Cormoran-Strike-Reihe", die eigenen Bücher stehen
    unter „Cormoran Strike" — derselbe Schlüssel, und dieselbe Autorin."""
    series = MidSeries(known={}, names={("cormoran strike", "robert galbraith"): 7},
                       authors=frozenset(), followed=frozenset({7}))

    assert not series(find("Böses Blut", author="Robert Galbraith",
                           series="Die Cormoran-Strike-Reihe", series_index="5"))


def test_the_same_name_by_another_author_is_another_series() -> None:
    """„Die Chroniken" von A liest sie; Band 4 von „Die Chroniken" einer
    anderen Autorin ist trotzdem ein Folgeband (ADR 35, Review 04.10.2026)."""
    series = MidSeries(known={}, names={("chroniken", "eine autorin"): 1,
                                        ("chroniken", "ein anderer"): 2},
                       authors=frozenset(), followed=frozenset({1}))

    assert series(find("Der vierte Teil", author="Ein Anderer", series="Die Chroniken",
                       series_index="4"))


def test_a_watchlist_title_is_never_mid_series() -> None:
    watched = replace(find("Otherland. Band 3"), match_reason=MatchReason.WATCHLIST)

    assert not NOBODY(watched)


# --- Der Titel als Zeuge der Reihe (ADR 38) -----------------------------------

from ebook_watchlist.catalog.series import series_from_title  # noqa: E402


@pytest.mark.parametrize(("title", "subtitle", "expected"), [
    # Untertitel „Name n", „Name Band n", Zusatz hinter „|" abgeschnitten.
    ("Spät dran am Jüngsten Tag", "Bobby Dollar 3", ("Bobby Dollar", "3")),
    ("Das Reich der Grasländer 1", "Der letzte König von Osten Ard 2",
     ("Der letzte König von Osten Ard", "2")),
    ("Die Kinder des Seefahrers 1", "Der letzte König von Osten Ard Band 4",
     ("Der letzte König von Osten Ard", "4")),
    ("Der Drachenbeinthron",
     "Das Geheimnis der Großen Schwerter 1 | Der Auftakt der High-Fantasy-Reihe",
     ("Das Geheimnis der Großen Schwerter", "1")),
    ("Das Moor des Vergessens", "Mysterien der Heide - Band 2", ("Mysterien der Heide", "2")),
    ("Die Schatten unter dem Schnee", "Asterion-Zyklus 2", ("Asterion-Zyklus", "2")),
    ("Folge meinem Willen", "Thriller: Natalie Price ermittelt 4",
     ("Natalie Price ermittelt", "4")),
    # Titel „Name. Band n", „Name - Band n: …".
    ("Otherland. Band 2", "Fluss aus blauem Feuer", ("Otherland", "2")),
    ("The Heritage Universe - Band 3: Der kalte Tod", None, ("The Heritage Universe", "3")),
    ("Crissis Tagebücher. Band 3", None, ("Crissis Tagebücher", "3")),
    ("Clarissa Hyde: Band 42 – Geheimbund der Wölfe", None, ("Clarissa Hyde", "42")),
    # Der Titel geht dem Untertitel vor, wenn beide etwas sagen.
    ("Otherland. Band 2", "Bobby Dollar 3", ("Otherland", "2")),
])
def test_the_title_names_the_series_in_two_forms(title, subtitle, expected) -> None:
    assert series_from_title(title, subtitle) == expected


@pytest.mark.parametrize(("title", "subtitle"), [
    # Eine nackte Zahl im Titel ist ein geteilter Band, keine Reihe.
    ("Die Hexenholzkrone 1", None),
    ("Station 11", None),
    # Ein Strukturwort allein ist kein Name.
    ("Sternkreuzer Proxima - Im Bauch des Wals", "Folge 26"),
    ("Im Schatten der Nacht", "Band 1"),
    # Zwei Bände hinter der Zahl: eine Sammelausgabe, keine Nummer.
    ("Kakerlaken / Rotkehlchen", "Zwei Kriminalromane in einem eBook - Band 2 und 3"),
    ("Blutmond", "Harry Hole ermittelt"),
    ("Blutmond", None),
    ("1984", None),
    # Review 06.10.2026: der Bindestrich zwischen zwei Bänden, auch im Titel.
    ("Kakerlaken / Rotkehlchen", "Harry Hole - Band 2-3"),
    ("Kakerlaken / Rotkehlchen", "Harry Hole Band 2 - 3"),
    ("Otherland. Band 2 und 3", None),
    ("Harry Hole - Band 2-3: Doppelband", None),
    # Eine Zahl über 99, ein Bandwort mitten im Wort, ein Strukturwort mit Punkt.
    ("Irgendwas", "Episode 100"),
    ("Irgendwas", "Nr. 5"),
    ("Irgendwas", "Teil 2 Buch 3"),
])
def test_what_is_not_a_series_witness(title, subtitle) -> None:
    assert series_from_title(title, subtitle) is None


@pytest.mark.parametrize(("title", "series"), [
    ("Die Akademie der Götter, 12", "Die Akademie der Götter"),
    ("Frau Honig 3: Wenn der Wind weht", "Frau Honig"),
    ("Dreaming Back to You (»Back to You«-Reihe 3)", "»Back to You«-Reihe"),
    ("Die Hüter der flüsternden Schlüssel (2). Ruf des Magitoriums",
     "Die Hüter der flüsternden Schlüssel"),
    ("Wasser - Die Elemente der Magie 3", "Die Elemente der Magie"),
])
def test_a_number_right_after_the_series_name_is_the_volume(title: str, series: str) -> None:
    """Eine nackte Zahl im Titel zählt nicht — außer sie steht hinter dem Namen
    der Reihe, den die Quelle selbst nennt (26.12.2026)."""
    assert NOBODY(find(title, series=series))


@pytest.mark.parametrize(("title", "series"), [
    ("Die Hüter der flüsternden Schlüssel (1). Verlorene Magie",
     "Die Hüter der flüsternden Schlüssel"),
    ("Die 12 Häuser der Magie-Trilogie", "Die 12 Häuser der Magie"),
    ("Oktoberrevolution 1967", "Memoranda"),
    ("Babel-17", "Carcosa"),
    ("Metro 2033", "Metro"),
    # Eine Anzahl, kein Band: dahinter steht, was gezählt wird.
    ("Sherlock Holmes: 12 Fälle", "Sherlock Holmes"),
    ("Station 11", None),
    ("Zwölf Nächte", "Zwölf Nächte"),
])
def test_other_numbers_are_no_volume(title: str, series: str | None) -> None:
    assert not NOBODY(find(title, series=series))
