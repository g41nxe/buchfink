"""The Onleihe Library Source — the VÖBB runs it at voebb.onleihe.de.

v1 is entirely login-free: copy counts and queue lengths are public. Personal
holds need an authenticated scrape and are deferred to v2 (ADR 6).
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from urllib.parse import urljoin

from ...config import WatchlistEntry
from ...http import HttpClient, NotFound, RateLimited
from ...matching import Candidate, Confidence, Query, Resolution, match
from ...models import MatchReason, Observation
from ..base import Item, LibrarySource, SourceStructureError, is_audiobook_of
from . import parse
from . import selectors as sel
from .parse import OnleiheList

SOURCE_NAME = "onleihe"

#: Results paginate 20 to a page; resolution never needs to go deep.
CARDS_PER_PAGE = 20
MAX_RESOLUTION_PAGES = 2


def title_id_from_url(url: str) -> str | None:
    """The stable id inside ``mediaInfo,0-0-<ID>-200-…`` — our ``source_item_id``."""
    tail = url.rsplit("/", 1)[-1]
    if not tail.startswith("mediaInfo,"):
        return None
    parts = tail.split(",", 1)[1].split("-")
    return parts[2] if len(parts) > 2 and parts[2].isdigit() else None


def require_title_id(url: str) -> str:
    """The Snapshot is keyed on this, so a URL we cannot key must not slip through
    under a made-up identity — that would silently split one title's history."""
    title_id = title_id_from_url(url)
    if title_id is None:
        raise SourceStructureError(
            f"Onleihe: cannot read a title id out of {url!r} — expected a mediaInfo path"
        )
    return title_id


class OnleiheSource(LibrarySource):
    name = SOURCE_NAME
    genre_addresses = sel.GENRES
    finds_audiobooks = True

    def __init__(
        self,
        client: HttpClient,
        name: str = SOURCE_NAME,
        base: str = sel.BASE,
        media: Sequence[str] = sel.DEFAULT_MEDIA,
        lists: Sequence[OnleiheList] = (),
    ) -> None:
        self.client = client
        self.name = name
        self.base = base
        self.media = tuple(media)
        #: Listen, aus denen Vorschläge kommen (#74), etwa „zuletzt zurückgegeben".
        self.lists = tuple(lists)

    def by_author(self, author: str) -> list[Observation]:
        """Was die Onleihe jetzt von dieser Autorin verleihen kann (#74): die
        gewöhnliche Suche, und nur Karten ohne Verliehen-Vermerk. Der Schalter
        „Verfügbarkeit" der Suche taugt nicht — mit ihm lieferte sie fremde
        Titel (gemessen am 26.09.2026)."""
        return parse.author_finds(
            self._search_page(author, 0), author, media=self.media, base=self.base,
            source=self.name,
        )

    def by_series(self, name: str, author: str | None, ref: str | None) -> list[Observation]:
        """Die Reihenliste, die der Link „Reihe:" einer Detailseite nennt (#85)."""
        if ref is None:
            return []
        html = self.client.get(urljoin(self.base, sel.SERIES_LIST_PATH.format(series_id=ref)))
        volumes = parse.series_volumes(html, name, media=self.media, base=self.base,
                                       source=self.name)
        shown, total = parse.title_range(html)
        if total is None or not shown or shown >= total:
            return volumes
        # Mehr Titel, als eine Seite zeigt: weiterblättern wie die
        # Kategorienliste (#86). Liefert eine Folgeseite keine Karten, wird
        # nicht geraten — lieber laut als still abgeschnitten.
        seen = {v.source_item_id for v in volumes}
        pages = min(-(-total // shown), sel.MAX_SERIES_PAGES)
        for page in range(1, pages):
            path = sel.SERIES_PAGE_PATH.format(page=page, series_id=ref)
            try:
                more = parse.series_volumes(self.client.get(urljoin(self.base, path)), name,
                                            media=self.media, base=self.base,
                                            source=self.name)
            except SourceStructureError:
                more = []
            new = [v for v in more if v.source_item_id not in seen]
            # Keine Karten, oder nur schon gelesene: die Seite blättert nicht so,
            # wie angenommen. Dann nicht weiter fragen, sondern es sagen.
            if not new:
                print(f"Onleihe-Reihe {name}: Seite {page + 1} ohne neue Titel, nur "
                      f"{shown * page} von {total} Titeln gelesen (#86)", file=sys.stderr)
                break
            volumes += new
            seen.update(v.source_item_id for v in new)
        return volumes

    def by_category(self, category_path: str) -> list[Observation]:
        """Die Neuzugänge einer Kategorie, frei und als E-Book (#93).

        ``category_path`` ist ein Code der Genre-Liste (ADR 37). Gelesen wird
        nur die erste Seite: 20 Titel, die neuesten zuerst — der Lauf kommt
        täglich, und was gestern neu war, hat er gestern gesehen.
        """
        category = self.genre_address(category_path)
        if category is None:
            return []
        path = sel.CATEGORY_LIST_PATH.format(category=category)
        html = self.client.get(urljoin(self.base, path))
        shelf = OnleiheList(path=path, name=category_path, fiction_only=False)
        return parse.parse_list(html, shelf, media=self.media, base=self.base,
                                source=self.name)

    def extra_discoveries(self) -> list[Observation]:
        """Die erste Seite jeder Liste, etwa „zuletzt zurückgegeben" oder die
        Neuzugänge der Belletristik. Eine Liste, die es nicht mehr gibt,
        kostet nur sich."""
        found: list[Observation] = []
        for onleihe_list in self.lists:
            try:
                html = self.client.get(urljoin(self.base, onleihe_list.path))
                found += parse.parse_list(
                    html, onleihe_list, media=self.media, base=self.base, source=self.name
                )
            except RateLimited:
                raise
            except Exception as exc:  # noqa: BLE001 - eine Liste, nicht die Bibliothek
                print(f"{self.name}: Liste {onleihe_list.name} übersprungen: "
                      f"{type(exc).__name__}", file=sys.stderr)
        return found

    def check(self, entry: WatchlistEntry) -> Observation | None:
        """Availability for an entry whose detail page is already pinned.

        An unpinned entry is skipped here; resolving title+author to a detail
        page is ticket 04's job (ADR 9).
        """
        link = entry.resolved_links.get(self.name)
        if not link:
            return None

        url = urljoin(self.base, link)
        try:
            html = self.client.get(url)
        except NotFound:
            # The title left the catalogue. That is news about one entry, not a
            # broken Source — the other entries must still be checked.
            return None
        try:
            detail = parse.parse_detail(html)
        except SourceStructureError as exc:
            # Eine einzelne Seite, die anders aussieht, ist eine Nachricht über
            # diesen Eintrag (Lauf 309, 29.10.2026: die Prüfseite war lesbar).
            # Ob die Bibliothek als Ganzes bricht, sagt die Probe (`ebw doctor`).
            print(f"{self.name}: {entry.title}: {exc} — übersprungen", file=sys.stderr)
            return None

        return Observation(
            source=self.name,
            source_item_id=require_title_id(url),
            # The *scraped* title, not the watchlist one — a wrong auto-resolve
            # has to be visible in the Digest (ADR 9).
            title=detail.title or entry.title,
            author=detail.author or entry.author,
            match_reason=MatchReason.WATCHLIST,
            watchlist_key=entry.key,
            series=detail.series,
            isbn=detail.isbn,
            medium=detail.medium,
            recording=detail.recording,
            availability=detail.availability,
            reservation_count=detail.reservations,
            available_from=detail.available_from,
            cover_url=detail.cover_url,
            blurb=detail.blurb,
            rating=detail.rating,
            rating_votes=detail.votes,
            url=url,
        )

    # --- resolution (ADR 9) ------------------------------------------------

    def _search_page(self, query: str, page: int) -> str:
        params = dict(sel.SEARCH_PARAMS, pText=query)
        path = sel.SEARCH_PATH if page == 0 else sel.SEARCH_PAGE_PATH.format(page=page)
        # The paged path needs the query re-supplied, otherwise the Onleihe
        # wants a session cookie and answers "Ihre Sitzung ist abgelaufen".
        return self.client.get(urljoin(self.base, path), params=params)

    def _query_for(self, entry: WatchlistEntry) -> str:
        """One free-text box has to carry both fields.

        Only the surname goes in: the Onleihe ranks on a single relevance score
        across title, author and blurb, and a full given name mostly adds noise.
        """
        if not entry.author:
            return entry.title
        surname = entry.author.split(",")[0].strip() if "," in entry.author else None
        surname = surname or entry.author.split()[-1]
        return f"{entry.title} {surname}"

    def _preferred(self, found: list[parse.Candidate]) -> list[parse.Candidate]:
        """Keep only the formats we want.

        Früher blieb alles stehen, wenn das Gesuchte fehlte: hatte die Onleihe
        nur das Hörbuch, wurde es für das Buch gehalten (*Koma*). Ein anderes
        Medium ist eine zweite Option, kein Ersatz (ADR 46).
        """
        if not self.media:
            return found
        return [card for card in found if card.medium in self.media]

    def resolve(self, entry: WatchlistEntry) -> Resolution | None:
        query = Query(title=entry.title, author=entry.author)
        seen: list[Candidate] = []

        for page in range(MAX_RESOLUTION_PAGES):
            found = parse.parse_search_results(self._search_page(self._query_for(entry), page))
            if found is None:
                # "keine Titeltreffer" — an answer, not a malfunction.
                return None if page == 0 else match(query, seen)

            seen.extend(
                Candidate(
                    title=card.title,
                    author=card.author,
                    cover_url=card.cover_url,
                    payload=card.url,
                )
                for card in self._preferred(found)
            )
            resolution = match(query, seen)
            if resolution.confidence is Confidence.AUTO_ACCEPT or len(found) < CARDS_PER_PAGE:
                return resolution

        return match(query, seen)

    def find_audiobooks(self, entry: WatchlistEntry) -> list[str]:
        """Aus der gewöhnlichen Suche: sie zeigt alle Medien nebeneinander."""
        cards = parse.parse_search_results(
            self._search_page(self._query_for(entry), 0), self.base)
        return [
            card.url
            for card in cards or []
            if card.medium in sel.AUDIO_ICONS and is_audiobook_of(entry, card.title, card.author)
        ]

    def item(self, source_item_id: str) -> Item | None:
        """Die Detailseite hinter einer Kennung — fuer Klappentext und Leseprobe (#17)."""
        url = urljoin(self.base, sel.DETAIL_PATH.format(title_id=source_item_id))
        try:
            detail = parse.parse_detail(self.client.get(url))
        except NotFound:
            return None
        if not detail.title:
            return None
        return Item(
            source_item_id=source_item_id,
            title=detail.title,
            author=detail.author,
            isbn=detail.isbn,
            url=url,
            blurb=detail.blurb,
            cover_url=detail.cover_url,
            sample_url=detail.sample_url,
            publisher=detail.publisher,
            pages=detail.pages,
            series=detail.series,
            series_ref=detail.series_ref,
            categories=detail.categories,
        )

    def probe(self) -> None:
        """Known-good pages must still parse. Values are free to change."""
        parse.parse_detail(self.client.get(urljoin(self.base, sel.PROBE_DETAIL_PATH)))
        candidates = parse.parse_search_results(self._search_page(sel.PROBE_QUERY, 0))
        if not candidates:
            raise SourceStructureError(
                f"Onleihe: the probe query {sel.PROBE_QUERY!r} returned no parseable hits"
            )
