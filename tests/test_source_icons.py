"""Wo es ein Buch gibt, darf nicht nur die Farbe sagen (Review 28.10., #118).

„Nicht im Katalog“ stand als stumpfes Zeichen in `text-rule` da: 1,35:1 im
Hellen, und den Unterschied zu „gefunden“ trug allein die Farbe. Wer Farben
schlecht unterscheidet, sah zwei gleiche Zeichen.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from ebook_watchlist import web
from ebook_watchlist.web.app import TEMPLATES


def _render(found: bool, count: int = 1, audiobooks: tuple = ()) -> str:
    group = SimpleNamespace(library=True, found=found, url=None, count=count,
                            hint="Onleihe: nicht im Katalog")
    template = TEMPLATES.env.from_string(
        '{% from "_source_icons.html" import source_icons %}'
        '{{ source_icons(groups, audiobooks=audiobooks) }}'
    )
    return template.render(groups=[group], audiobooks=audiobooks)


def test_a_source_without_the_book_is_struck_through() -> None:
    html = _render(found=False)

    assert "data-missing" in html
    assert 'class="sr-only">nicht verfügbar<' in html


def test_a_source_without_the_book_stays_readable() -> None:
    assert "text-rule" not in _render(found=False)


def test_a_source_with_the_book_carries_no_stroke() -> None:
    assert "data-missing" not in _render(found=True)


def _offer(display: str, free: bool = False) -> SimpleNamespace:
    return SimpleNamespace(display=display, label="Hörbuch, ungekürzt", free=free,
                           availability="ausleihbar" if free else "verliehen",
                           url=f"https://{display.lower()}.invalid")


def test_the_medium_stands_before_its_sources() -> None:
    """Zwei Fragen, zwei Arten Zeichen: was es ist und wo es das gibt."""
    html = _render(found=True, audiobooks=(_offer("Onleihe"),))

    order = [html.index(s) for s in ("#ic-book", "#ic-lib", "#ic-audio")]
    assert order == sorted(order)
    assert html.rindex("#ic-lib") > html.index("#ic-audio")


def test_medium_and_missing_source_never_share_a_tone() -> None:
    html = _render(found=False)

    medium = html[: html.index("#ic-book")].rsplit("<svg", 1)[1]
    missing = html[: html.index("data-missing")].rsplit("<span", 1)[1]
    assert "text-ink" in medium and "text-faint" in missing


def test_without_an_audiobook_there_is_no_headphone() -> None:
    assert "#ic-audio" not in _render(found=True)


def test_a_missing_source_carries_no_number() -> None:
    """„2“ neben dem durchgestrichenen Haus las sich wie zweimal vorhanden."""
    assert "tabular-nums" not in _render(found=False, count=2)


def test_the_number_counts_libraries_not_recordings() -> None:
    twice_there = (_offer("Onleihe"), _offer("Onleihe"))

    assert ">2</span>" not in _render(found=True, audiobooks=twice_there)
    assert ">2</span>" in _render(found=True, audiobooks=(_offer("Onleihe"), _offer("OverDrive")))


def test_a_free_audiobook_says_so_in_a_word() -> None:
    assert ">ausleihbar</span>" in _render(found=True, audiobooks=(_offer("Onleihe", free=True),))
    assert ">ausleihbar</span>" not in _render(found=True, audiobooks=(_offer("Onleihe"),))


def test_house_and_bag_mean_only_library_and_shop() -> None:
    """Das Haus stand auch für „Was andere sagen“, „Hab ich“ und die Ausgaben."""
    folder = Path(web.__file__).parent / "templates"
    foreign = {
        "book.html": 'sagen", "ic-lib"', "_editions.html": 'Quellen", "ic-lib"',
        "profile.html": "ic-lib",
    }
    for name, use in foreign.items():
        assert use not in (folder / name).read_text("utf-8")
    assert "ic-shop" not in (folder / "profile.html").read_text("utf-8")


def test_every_row_names_the_medium_first() -> None:
    """Startseite und Stapel schreiben ihre Vorschlagszeile je selbst."""
    folder = Path(web.__file__).parent / "templates"
    for name in ("home.html", "_suggestion_row.html"):
        text = (folder / name).read_text("utf-8")
        assert text.index("{{ medium_sign() }}") < text.index("ic-{{ 'lib'")
