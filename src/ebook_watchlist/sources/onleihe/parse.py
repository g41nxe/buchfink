"""Turning Onleihe HTML into values. Pure functions — no network, no config.

Every parser here raises :class:`SourceStructureError` when the markup stops
looking like what the research documented. That loudness is the point: a
silently empty result is indistinguishable from "nothing new today" (ADR 7).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from ...http import NotFound
from ...matching.normalize import volume_of
from ...models import Availability, MatchReason, Medium, Observation, Recording
from ..base import SourceStructureError
from ..recording import plain_title, recording_of
from . import selectors as sel

_INT = re.compile(r"\d+")
_DATE = re.compile(r"\b(\d{2}\.\d{2}\.\d{4})\b")


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _leading_int(node: Tag | None, what: str) -> int:
    if node is None:
        raise SourceStructureError(f"Onleihe detail page: no {what} element")
    match = _INT.search(node.get_text(" ", strip=True))
    if match is None:
        raise SourceStructureError(f"Onleihe detail page: {what} holds no integer")
    return int(match.group())


@dataclass(frozen=True, slots=True)
class Detail:
    """What a ``mediaInfo`` page says about one title."""

    title: str | None
    author: str | None
    copies: int
    available_copies: int
    reservations: int
    available_from: str | None
    #: Die Onleihe benennt die Reihe ausdruecklich - eine der wenigen Quellen,
    #: die das tut (ADR 17).
    series: str | None = None
    isbn: str | None = None
    #: Adresse des Titelbilds. Kostet keine eigene Anfrage — es steht auf der
    #: Seite, die ohnehin fuer die Verfuegbarkeit geholt wird.
    cover_url: str | None = None
    #: Was die Leserschaft der Bibliothek im Schnitt vergeben hat, 0 bis 5.
    rating: int | None = None
    #: Auf wie vielen Stimmen dieser Schnitt ruht.
    votes: int | None = None
    #: Der Klappentext. Kostet wie das Titelbild keine eigene Anfrage.
    blurb: str | None = None
    #: Die Leseprobe als EPUB, fuer den `Portrayer` (#17).
    sample_url: str | None = None
    #: Der Verlag, fuer den Abzug bei Selbstverlag (#28).
    publisher: str | None = None
    #: Die Seitenzahl aus „Umfang: 320 S." — an ihr wird eine Kurzgeschichte
    #: erkannt (#82).
    pages: int | None = None
    #: Die Nummer der Reihenliste aus dem Link „Reihe:" — die Adresse, unter
    #: der die Onleihe die Reihe zeigt (ADR 35).
    series_ref: str | None = None
    #: (Nummer, Name) je Kategorie unter „Kategorie:" — gesammelt, damit die
    #: Genre-Tabelle der Onleihe sich ohne eigene Anfrage füllt (#92).
    categories: tuple[tuple[str, str], ...] = ()
    #: Buch oder Hörbuch, aus „Format:", und die Fassung (ADR 46).
    medium: Medium = Medium.BOOK
    recording: Recording | None = None

    @property
    def availability(self) -> Availability:
        return Availability.AVAILABLE if self.available_copies >= 1 else Availability.UNAVAILABLE


def _labelled_value(page: BeautifulSoup, label: str) -> str | None:
    """Read a ``<b>LABEL:</b><span>VALUE</span>`` bibliographic row."""
    for row in page.select(sel.DESCRIPTION_ROW):
        bold = row.find("b")
        if bold and bold.get_text(strip=True) == label:
            value = row.find("span")
            if value:
                return value.get_text(" ", strip=True).strip(";").strip() or None
    return None


#: Die Onleihe schreibt sie mal mit, mal ohne Bindestriche.
_ISBN13 = re.compile(r"(?<!\d)(97[89]\d{10})(?!\d)")


def _isbn(page: BeautifulSoup) -> str | None:
    """Die Onleihe nennt sie in derselben Beschriftungszeile wie Autor und Reihe."""
    raw = _labelled_value(page, sel.LABEL_ISBN)
    if not raw:
        return None
    match = _ISBN13.search(raw.replace("-", ""))
    return match.group(1) if match else None


def parse_detail(html: str) -> Detail:
    """Read the *Exemplarinformationen* block — the reliable availability signal.

    ``NotFound``, wenn der Titel den Katalog verlassen hat: die Onleihe sagt das
    auf einer gewöhnlichen Seite statt mit einer 404.
    """
    page = soup(html)

    if page.select_one(sel.EXEMPLAR_COUNT) is None and any(
        sel.GONE_MARKER in notice.get_text(" ", strip=True)
        for notice in page.select(sel.DETAIL_NOTICE)
    ):
        raise NotFound(f"Onleihe: {sel.GONE_MARKER}")
    copies = _leading_int(page.select_one(sel.EXEMPLAR_COUNT), "Exemplare")
    available = _leading_int(page.select_one(sel.AVAILABILITY_COUNT), "Verfügbar")
    # A title with no queue can omit the block entirely, so this one is optional.
    reservation_node = page.select_one(sel.RESERVATION_COUNT)
    reservations = _leading_int(reservation_node, "Vormerker") if reservation_node else 0

    title_node = page.select_one(sel.DETAIL_TITLE)
    title = title_node.get_text(" ", strip=True) if title_node else None

    available_from = None
    raw_date = _labelled_value(page, sel.LABEL_AVAILABLE_FROM)
    if raw_date:
        match = _DATE.search(raw_date)
        available_from = match.group(1) if match else None

    categories = _categories(page)
    audio = (_labelled_value(page, sel.LABEL_FORMAT) or "").casefold().startswith(
        sel.AUDIO_FORMAT_PREFIX
    )
    subtitle = page.select_one(sel.DETAIL_SUBTITLE)

    return Detail(
        title=title,
        series=_labelled_value(page, sel.LABEL_SERIES),
        isbn=_isbn(page),
        author=_labelled_value(page, sel.LABEL_AUTHOR),
        copies=copies,
        available_copies=available,
        reservations=reservations,
        available_from=available_from,
        cover_url=_cover(page),
        rating=_rating(page),
        votes=_votes(page),
        blurb=_blurb(page),
        sample_url=_sample(page),
        publisher=_publisher(page),
        pages=_pages(_labelled_value(page, sel.LABEL_PAGES)),
        series_ref=_series_ref(page),
        categories=categories,
        medium=Medium.AUDIOBOOK if audio else Medium.BOOK,
        recording=recording_of(
            title,
            subtitle.get_text(" ", strip=True) if subtitle else None,
            *(name for _, name in categories),
        ) if audio else None,
    )


#: ``simpleMediaList,0-0-0-109-0-0-0-0-0-1730790992-0.html`` → 1730790992.
_SERIES_LIST = re.compile(r"simpleMediaList,[\d-]*-(\d+)-\d+\.html")


def _series_ref(page: BeautifulSoup) -> str | None:
    for row in page.select(sel.DESCRIPTION_ROW):
        bold = row.find("b")
        if bold and bold.get_text(strip=True) == sel.LABEL_SERIES:
            link = row.find("a", href=True)
            hit = _SERIES_LIST.search(link["href"]) if link else None
            return hit.group(1) if hit else None
    return None


#: ``mediaList,0-155-373164461-101-…`` → 155. Nur der Listentyp 101: die
#: Navigationslinks jeder Seite führen auch auf ``mediaList,0-…`` (Review
#: 04.10.2026).
_CATEGORY_LIST = re.compile(r"mediaList,0-(\d+)-\d+-101-")


def _categories(page: BeautifulSoup) -> tuple[tuple[str, str], ...]:
    """Die Kategorien unter „Kategorie:", ohne das Komma, das sie trennt (#92)."""
    for row in page.select(sel.DESCRIPTION_ROW):
        bold = row.find("b")
        if bold and bold.get_text(strip=True) == sel.LABEL_CATEGORY:
            found: list[tuple[str, str]] = []
            for link in row.find_all("a", href=True):
                hit = _CATEGORY_LIST.search(link["href"])
                name = link.get_text(" ", strip=True).rstrip(",").strip()
                if hit and name:
                    found.append((hit.group(1), name))
            return tuple(found)
    return ()


def _pages(value: str | None) -> int | None:
    """„320 S." → 320; was keine Zahl nennt, ist keine Seitenzahl."""
    hit = re.match(r"\s*(\d+)", value or "")
    return int(hit.group(1)) if hit else None


def _publisher(page) -> str | None:
    marker = page.select_one(sel.PUBLISHER_LABEL)
    value = marker.find_next_sibling() if marker is not None else None
    return value.get_text(" ", strip=True) or None if value is not None else None


def _sample(page) -> str | None:
    """Die EPUB-Datei hinter dem Knopf "Leseprobe".

    Der Knopf zeigt auf den Webreader, ``reader.onleihe.de/#/read?url=…``; die
    Datei steht im Fragment, wo ``urlsplit`` keine Abfrage sucht. Deshalb der
    Schnitt am ``url=``.
    """
    link = page.select_one(sel.SAMPLE_LINK)
    href = link.get("href") if link is not None else None
    if not isinstance(href, str):
        return None
    file = href.split("url=", 1)[1].strip()
    return file if file.startswith("https://") else None


def _rating(page) -> int | None:
    """Der Durchschnitt der Leserstimmen, als Zahl gefuellter Sterne.

    Die Seite zeigt ihn **nur** als Sternbild und rundet dabei: die
    Trefferkarte nannte fuer *Autoritaet* 2.8, hier stehen 2 von 5. Fuer eine
    Regel mit dem Angelpunkt "3 ist Durchschnitt" kann das den Ausschlag geben
    — der genauere Wert steht auf der Karte und liesse sich bei der Zuordnung
    mitnehmen (Ticket 51).
    """
    block = page.select_one(sel.DETAIL_RATING)
    if block is None:
        return None
    if not block.select(sel.DETAIL_RATING_STAR):
        return None
    return len(block.select(sel.DETAIL_RATING_FILLED))


def _votes(page) -> int | None:
    """Wie viele Stimmen dahinterstehen. Ohne sie ist der Schnitt wertlos."""
    label = page.select_one(sel.DETAIL_VOTES)
    value = label.find_next("dd") if label is not None else None
    if value is None:
        return None
    digits = re.sub(r"[^0-9]", "", value.get_text(" ", strip=True))
    return int(digits) if digits else None


def _blurb(page) -> str | None:
    """Der Klappentext, den die Onleihe selbst mitliefert (Ticket 56).

    Ein Buch, das nur die Bibliothek fuehrt, hatte bisher keinen: gemessen ueber
    alle gespeicherten Beobachtungen kamen 2674 Klappentexte aus dem Shop und 0
    von hier — dabei steht er auf der Seite, die fuer die Verfuegbarkeit ohnehin
    geholt wird.

    Gegriffen wird das ``dd`` der Beschreibungsliste, nicht der Reiter
    ``#tabContent_1_``: die Nummer darin ist eine Position und altert so
    schlecht wie jeder Zaehler im Markup. Der Reiter waere auch zu weit — er
    haelt die Biografie der Autorin in derselben Lade, in der abgelegten
    Beispielseite 383 Zeichen davon.

    Abgeschnitten wird nichts: die Beschriftung "Inhalt:" bleibt im ``dt``, und
    die Pressestimmen, die eine der beiden Seiten voranstellt (584 von 1372
    Zeichen), sind zu duenn belegt fuer eine Regel — die Guillemets, an denen
    sie haengen, gebraucht derselbe Text auch fuer den Buchtitel. Die
    Leerzeichen zieht ``clean_blurb`` zusammen, fuer jede Quelle an einer
    Stelle (Ticket 16).
    """
    label = page.select_one(sel.DETAIL_ABSTRACT)
    # Das eigene ``dd``, nicht das naechstbeste: ``find_next`` laeuft durch das
    # ganze Dokument weiter und holte bei einer Beschriftung ohne eigenen Text
    # den Inhalt einer fremden Liste - im Zweifel die Biografie, um die es
    # hier gerade nicht geht.
    text = label.find_next_sibling("dd") if label is not None else None
    if text is None:
        return None
    return text.get_text(" ", strip=True) or None


def _cover(page) -> str | None:
    """Die Adresse des Titelbilds, falls die Seite eins nennt.

    Ein Buch, das es nur in der Bibliothek gibt, hatte bis dahin nie ein Bild:
    Cover kamen ausschliesslich aus dem Shop, und dort steht nicht jeder Titel.
    Bei *Autoritaet* und *Akzeptanz* — beide sofort ausleihbar — fiel es auf.
    """
    node = page.select_one(sel.DETAIL_COVER)
    if node is None:
        return None
    src = node.get("src")
    return src if isinstance(src, str) and src.strip() else None


@dataclass(frozen=True, slots=True)
class Candidate:
    """One result card, ready for the matcher (ticket 04)."""

    title: str
    author: str | None
    subtitle: str | None
    medium: str | None
    url: str
    blurb: str | None = None
    #: Das Vorschaubild der Karte, fuer die Auswahl bei einer offenen
    #: Zuordnung (Ticket 41).
    cover_url: str | None = None
    #: Ob die Karte frei ist: eine verliehene trägt „Voraussichtlich verfügbar
    #: ab …" (#74). ``None`` bei einer Karte ohne Titel oder Link.
    available: bool | None = None


def _card_text(card: Tag, selector: str) -> str | None:
    node = card.select_one(selector)
    if node is None:
        return None
    return node.get_text(" ", strip=True) or None


def _medium_of(card: Tag) -> str | None:
    """The format icon — cards also carry rating stars, so match by name."""
    for icon in card.select(sel.CARD_MEDIUM_ICON):
        name = icon.get("test-id")
        if isinstance(name, str) and name in sel.MEDIUM_ICONS:
            return name
    return None


def _medium_and_recording(card: Candidate) -> tuple[Medium, Recording | None]:
    """Buch oder Hörbuch nach dem Zeichen der Karte, die Fassung nach ihrem Text."""
    if card.medium not in sel.AUDIO_ICONS:
        return Medium.BOOK, None
    if card.medium == sel.MEDIUM_BY_NAME["hoerspiel"]:
        return Medium.AUDIOBOOK, Recording.DRAMA
    return Medium.AUDIOBOOK, recording_of(card.title, card.subtitle)


def _card_volume(card: Candidate) -> str | None:
    """Der Band aus dem Untertitel der Karte.

    Er steht im letzten Abschnitt („Roman - Die sieben Schwestern 7", „Die
    Schattenschwester Band 3"); manchmal ist er der ganze Untertitel („7").
    """
    subtitle = (card.subtitle or "").strip()
    if re.fullmatch(r"\d{1,2}", subtitle):
        return subtitle
    if re.search(r"\bab\s+\d{1,2}\b", subtitle, re.IGNORECASE):
        return None  # „ab 10" ist ein Alter
    number = volume_of(subtitle.split(" - ")[-1])
    return str(number) if number else None


def _card_available(card: Tag) -> bool | None:
    """Frei oder verliehen, nach der Karte (#74).

    Eine verliehene Karte trägt die Marke „Voraussichtlich verfügbar ab:" vor
    dem Datum. Eine freie trägt „Verfügbar" — aber als ``<p>`` in einem
    ``<small>``, und ``lxml`` schließt das ``<small>`` davor: der Text steht
    dann neben dem Feld, nicht darin. Deshalb entscheidet die Marke.
    """
    label = card.select_one(sel.CARD_AVAILABILITY_LABEL)
    if label is not None and "ab" in label.get_text(" ", strip=True).casefold():
        return False
    if label is not None or card.select_one(sel.CARD_AVAILABILITY) is not None:
        return True
    return None


def parse_search_results(html: str, base: str = sel.BASE) -> list[Candidate] | None:
    """Candidates from a results page.

    Returns ``None`` for a genuine "no hits" — that is an answer, not a failure.
    Raises when the page claims hits but yields no parseable cards.
    """
    page = soup(html)
    text = page.get_text(" ", strip=True)

    if sel.SESSION_EXPIRED_MARKER in text:
        raise SourceStructureError(
            "Onleihe search: session expired — pagination must re-supply the query params"
        )

    cards = page.select(sel.CARD)
    if not cards:
        if sel.NO_HITS_MARKER in text:
            return None
        raise SourceStructureError(
            "Onleihe search: no result cards and no 'keine Titeltreffer' marker — "
            "the results markup changed (or a captcha was served)"
        )

    candidates: list[Candidate] = []
    for card in cards:
        title = _card_text(card, sel.CARD_TITLE)
        link = card.select_one(sel.CARD_DETAIL_LINK)
        href = link.get("href") if link else None
        if not title or not href:
            raise SourceStructureError(
                "Onleihe search: a result card is missing its title or detail link"
            )
        candidates.append(
            Candidate(
                title=title,
                author=_card_text(card, sel.CARD_AUTHOR),
                subtitle=_card_text(card, sel.CARD_SUBTITLE),
                blurb=_card_text(card, sel.CARD_ABSTRACT),
                medium=_medium_of(card),
                url=urljoin(base, str(href)),
                cover_url=_card_cover(card, base),
                available=_card_available(card),
            )
        )
    return candidates


def _card_cover(card: Tag, base: str) -> str | None:
    image = card.select_one(sel.CARD_COVER)
    source = image.get("src") if image is not None else None
    return urljoin(base, source) if isinstance(source, str) and source else None


def total_hits(html: str) -> int | None:
    """The ``… ergab 49 Titeltreffer`` count, when the page states one."""
    text = soup(html).get_text(" ", strip=True)
    if sel.NO_HITS_MARKER in text:
        return 0
    match = re.search(rf"(\d+)\s+{sel.HITS_MARKER}", text)
    return int(match.group(1)) if match else None


# --- Listen als Vorschlagsquelle (#74) ------------------------------------------


@dataclass(frozen=True, slots=True)
class OnleiheList:
    """Eine Liste der Onleihe, aus der Vorschläge kommen — etwa „zuletzt
    zurückgegeben". ``path`` ist die Adresse relativ zum Frontend."""

    path: str
    name: str
    #: Nur Karten, die sich als Belletristik zu erkennen geben — bei einer
    #: gemischten Liste wie „zuletzt zurückgegeben". Die Neuzugänge der
    #: Kategorie Belletristik brauchen den Filter nicht.
    fiction_only: bool = True


#: Woran eine Karte als Belletristik zu erkennen ist. Die Karten tragen kein
#: Genre; Untertitel und Anriss sagen es oft („Roman", „Kriminalroman", „der
#: sechste Laos-Krimi"). Bewusst streng: lieber einen Roman verpassen, als dass
#: Kochbücher und Formelsammlungen Steckbriefe kosten.
_FICTION = re.compile(
    r"(roman|krimi|thriller|erzählung|novelle|fantasy|science[- ]fiction|horror|dystopie)",
    re.IGNORECASE,
)

#: Die ISBN steckt in der Adresse des Titelbilds: ``…/tn9783641088286s.jpg``.
_COVER_ISBN = re.compile(r"/tn(97[89]\d{10})[a-z]?\.")


def _natural_author(author: str | None) -> str | None:
    """„Cotterill, Colin" → „Colin Cotterill"; mehrere mit Semikolon getrennt."""
    if not author:
        return None
    names = []
    for part in author.split(";"):
        last, _, first = part.partition(",")
        names.append(f"{first.strip()} {last.strip()}".strip() if first else last.strip())
    return ", ".join(n for n in names if n) or None


def parse_list(
    html: str,
    onleihe_list: OnleiheList,
    *,
    media: tuple[str, ...] = sel.DEFAULT_MEDIA,
    base: str = sel.BASE,
    source: str = "onleihe",
) -> list[Observation]:
    """Die Karten einer Liste als Funde: E-Book oder Hörbuch (ADR 46), frei, bei
    gemischten Listen nur Belletristik. Eine verliehene Karte trägt ihren Vermerk und fällt weg.
    """
    found_items = []
    for card in parse_search_results(html, base) or []:
        if card.medium not in (*media, *sel.AUDIO_ICONS) or card.available is False:
            continue
        if onleihe_list.fiction_only and not _FICTION.search(
            f"{card.subtitle or ''} {card.blurb or ''}"
        ):
            continue
        item_id = _title_id(card.url)
        if item_id is None:
            continue
        isbn = _COVER_ISBN.search(card.cover_url or "")
        medium, recording = _medium_and_recording(card)
        found_items.append(
            Observation(
                source=source,
                source_item_id=item_id,
                title=plain_title(card.title) if medium is Medium.AUDIOBOOK else card.title,
                author=_natural_author(card.author),
                match_reason=MatchReason.GENRE_CATEGORY,
                category=onleihe_list.name,
                series_index=_card_volume(card),
                isbn=isbn.group(1) if isbn else None,
                medium=medium,
                recording=recording,
                availability=Availability.AVAILABLE,
                cover_url=card.cover_url,
                blurb=card.blurb,
                url=card.url,
            )
        )
    return found_items


#: „Titel 1-20 von 34" über einer Liste.
_TITLE_RANGE = re.compile(r"Titel\s+(\d+)\s*-\s*(\d+)\s+von\s+(\d+)")


def title_range(html: str) -> tuple[int | None, int | None]:
    """Wie viele Titel die Seite zeigt und wie viele die Liste hat."""
    hit = _TITLE_RANGE.search(soup(html).get_text(" ", strip=True))
    if not hit:
        return None, None
    return int(hit.group(2)) - int(hit.group(1)) + 1, int(hit.group(3))


def series_volumes(
    html: str,
    series: str,
    *,
    media: tuple[str, ...] = sel.DEFAULT_MEDIA,
    base: str = sel.BASE,
    source: str = "onleihe",
) -> list[Observation]:
    """Die Karten einer Reihenliste als Bände: E-Books, auch verliehene.

    Den Band liest `_card_volume` aus dem Untertitel.
    """
    volumes = []
    for card in parse_search_results(html, base) or []:
        item_id = _title_id(card.url)
        if card.medium not in media or item_id is None:
            continue
        isbn = _COVER_ISBN.search(card.cover_url or "")
        medium, recording = _medium_and_recording(card)
        volumes.append(
            Observation(
                source=source,
                source_item_id=item_id,
                title=card.title,
                author=_natural_author(card.author),
                match_reason=MatchReason.WATCHLIST,
                isbn=isbn.group(1) if isbn else None,
                medium=medium,
                recording=recording,
                availability=Availability.AVAILABLE if card.available else Availability.UNAVAILABLE,
                cover_url=card.cover_url,
                url=card.url,
                series=series,
                series_index=_card_volume(card),
            )
        )
    return volumes


def _title_id(url: str) -> str | None:
    """``mediaInfo,0-0-361212177-200-…`` → ``361212177``."""
    hit = re.search(r"mediaInfo,\d+-\d+-(\d+)-", url)
    return hit.group(1) if hit else None


def author_finds(
    html: str,
    author: str,
    *,
    media: tuple[str, ...] = sel.DEFAULT_MEDIA,
    base: str = sel.BASE,
    source: str = "onleihe",
) -> list[Observation]:
    """Die freien E-Books und Hörbücher dieser Autorin auf einer Trefferseite
    (#74, ADR 46). Beide stehen dort ohnehin nebeneinander.

    Nur, wo sie wirklich die Autorin ist: die Suche findet auch Nennungen im
    Klappentext oder als Übersetzerin.
    """
    from ...matching import author_matches

    funde = []
    for card in parse_search_results(html, base) or []:
        if card.medium not in (*media, *sel.AUDIO_ICONS) or card.available is False:
            continue
        name = _natural_author(card.author)
        if not author_matches(author, name):
            continue
        kennung = _title_id(card.url)
        if kennung is None:
            continue
        isbn = _COVER_ISBN.search(card.cover_url or "")
        medium, recording = _medium_and_recording(card)
        funde.append(
            Observation(
                source=source,
                source_item_id=kennung,
                title=plain_title(card.title) if medium is Medium.AUDIOBOOK else card.title,
                author=name,
                match_reason=MatchReason.PROFILE_AUTHOR,
                series_index=_card_volume(card),
                isbn=isbn.group(1) if isbn else None,
                medium=medium,
                recording=recording,
                availability=Availability.AVAILABLE,
                cover_url=card.cover_url,
                blurb=card.blurb,
                url=card.url,
            )
        )
    return funde

