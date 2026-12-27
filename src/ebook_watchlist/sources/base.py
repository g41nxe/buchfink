"""The Source contract (ADR 7).

A Source raises only when the *site* changed shape — a selector that no longer
matches, an unparseable page. A title that simply is not there returns ``None``
and is not an error. Whatever a Source raises fails that Source alone; the Run
finishes the others and reports the failure in the Digest.
"""

from __future__ import annotations

import dataclasses
import sys
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import ClassVar

from ..catalog.work import work_key
from ..config import Settings, WatchlistEntry
from ..diff import seed_scope
from ..dismissals import Dismissed
from ..dnb import OriginalTitles
from ..http import NotFound, RateLimited
from ..matching import Candidate, Confidence, Query, Resolution, by_original_title, match
from ..models import Attention, LinkOutcome, MatchReason, Medium, Observation
from ..store import Store
from .recording import plain_title

#: How long a failed resolution is trusted before the Source tries again. Long
#: enough not to hammer a search endpoint, short enough that a title the library
#: acquires later is eventually found.
RESOLUTION_RETRY_AFTER = timedelta(days=7)

#: Für wie viele Bücher eine Quelle je Lauf nach Hörbüchern gefragt wird
#: (ADR 46). Die ganze Watchlist auf einmal wären bei zwei Bibliotheken rund
#: neunzig Anfragen; so ist sie nach wenigen Läufen durch.
AUDIOBOOK_SEARCHES = 15
#: Wann nach einem gefundenen Hörbuch wieder gesucht wird: vielleicht ist eine
#: zweite Fassung dazugekommen. Blieb die Suche leer, gilt die Frist des Buchs.
AUDIOBOOK_REFRESH_AFTER = timedelta(days=30)
#: Wie viele Anfragen eine Bibliothek je Lauf für die Bücher bekommt, die die
#: Leserin schon in einem Medium hat. Reihum, das am längsten nicht Gesehene
#: zuerst: rund achtzig Bücher sind so nach wenigen Läufen durch.
OWNED_CHECKS = 30
#: Höchstens so viele Fassungen je Buch und Quelle; jede kostet je Lauf eine
#: Anfrage.
MAX_RECORDINGS = 4


class SourceStructureError(Exception):
    """The page no longer looks the way the parser expects. Loud on purpose."""


@dataclass(frozen=True, slots=True)
class Item:
    """What a Source says about *one* product, asked for by its own id.

    Deliberately not an Observation: nothing here is observed, diffed or
    carried forward. It answers a single question — which book does this
    product number mean — and that question has one caller (Ticket 17).
    """

    source_item_id: str
    title: str
    author: str | None = None
    isbn: str | None = None
    url: str | None = None
    #: Der ganze Klappentext von der Detailseite. Die Kachel traegt nur einen
    #: Anriss, und das Bewertungstor urteilt sonst ueber 200 Zeichen.
    blurb: str | None = None
    #: Das Titelbild von der Detailseite — groesser als das der Kachel. Die
    #: Seite wird fuer den Klappentext ohnehin geholt; es hier fallen zu
    #: lassen hiesse, sie fuer dasselbe Bild ein zweites Mal zu holen.
    cover_url: str | None = None
    #: Die Leseprobe als EPUB, wo die Quelle eine anbietet (#17).
    sample_url: str | None = None
    #: Die Schlagwoerter der Quelle, ohne Autor und Titel (#17).
    keywords: tuple[str, ...] = ()
    #: Der Verlag, fuer den Abzug bei Selbstverlag (#28).
    publisher: str | None = None
    #: Die Seitenzahl, wo die Quelle sie nennt (#73).
    pages: int | None = None
    #: Reihe und ihre Nummer bei der Quelle, wo die Detailseite sie nennt (#83).
    series: str | None = None
    series_ref: str | None = None
    #: (Nummer, Name) der Quellkategorien, wo eine Quelle sie nur an der
    #: Detailseite zeigt (#92) — gesammelt, nicht geurteilt.
    categories: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class RunContext:
    """What a Source may reach for beyond its own configuration.

    Deliberately narrow: resolutions it has made before, and a place to report
    entries it could not place. Sources never touch the Snapshot directly.
    """

    profile_slug: str
    store: Store
    now: datetime
    attention: list[Attention] = field(default_factory=list)
    #: Suggestions waved away for good. Read off the Book Relations, not off a
    #: per-shop id list: "I already own this" is true of the book, so it has to
    #: hold at every Source (ADR 18, Ticket 17).
    dismissed: Dismissed = field(default_factory=Dismissed)
    #: Whether this Run also walks the weekly long tail of Reference Authors.
    sweep_extended: bool = False
    #: Watchlist-Key -> Buch-Id, damit ein Eintrag nicht pro Quelle neu
    #: gesucht wird.
    _books: dict[str, int] = field(default_factory=dict)
    #: Die Werke, zu denen sie etwas gesagt hat, einmal je Lauf gelesen.
    _decided: dict[Medium, set[str]] | None = None
    #: Welches Interesse einen Fund hervorgebracht hat. Ohne das liesse sich
    #: die Aussaat nicht pro Interesse fuehren — genau der Fehler, den der
    #: alte gemeinsame Scope hatte (Ticket 05).
    origin: dict[tuple[str, str], int] = field(default_factory=dict)
    #: Interessen dieses Profils, nach Schluessel und Wert.
    interests: dict[tuple[str, str], int] = field(default_factory=dict)
    #: ``(Quelle, Interesse-Id)`` fuer alles, was in diesem Lauf wirklich
    #: gefegt wurde — unabhaengig davon, ob etwas dabei herauskam. Nur an
    #: den Funden zu erkennen, was gefegt wurde, hiesse: eine Autor:in,
    #: deren Titel alle schon auf der Watchlist stehen, saet nie an und
    #: flutet beim naechsten Mal erneut.
    swept: set[tuple[str, int]] = field(default_factory=set)
    #: Unter welcher Adresse eine Quelle ein Thema gefegt hat — angesät ist es
    #: nur dort (Review 04.10.2026). Autor:innen haben keine.
    addresses: dict[tuple[str, int], str] = field(default_factory=dict)
    #: Wo der Originaltitel einer uebersetzten Ausgabe nachzuschlagen ist
    #: (#77). Der Lauf gibt eine mit, die die DNB fragen darf; ohne sie
    #: antwortet nur, was schon in ``dnb_record`` steht — es wird dann keine
    #: einzige Anfrage gestellt.
    original_titles: OriginalTitles | None = None
    #: ``--watchlist``: nur pruefen, was die Leserin selbst eingetragen hat —
    #: kein Fegen nach Autor:innen, Themen oder Bibliothekslisten. Weder
    #: gefegt noch angesaet zaehlt dann als geschehen (``swept`` bleibt leer),
    #: damit ein spaeterer vollstaendiger Lauf sich verhaelt, als waere dieser
    #: nie gelaufen.
    only_watchlist: bool = False
    #: Wie viele Hörbuch-Suchen eine Quelle in diesem Lauf schon gestellt hat —
    #: für die Watchlist und für die Bücher im Besitz getrennt gezählt: die
    #: Watchlist kommt zuerst und nähme sonst alle (Lauf 429, 27.12.2026).
    audiobook_searches: dict[str, int] = field(default_factory=dict)
    #: Buch-Id -> das andere Medium eines Buchs, das sie hat (ADR 46).
    owned: Mapping[int, WatchlistEntry] = field(default_factory=dict)

    def original_title_lookup(self) -> OriginalTitles:
        return self.original_titles or OriginalTitles(self.store)

    def is_dismissed(self, observation: Observation) -> bool:
        """Whether this find is a book the reader has waved away for good.

        The whole Observation rather than the id, because the id only settles
        it at the shop it came from. The ISBN is what carries the answer to the
        *other* Source — which was the point of moving dismissals onto the book.
        """
        return self.dismissed.covers(
            observation.source, observation.source_item_id, observation.isbn
        )

    def has_decided(self, observation: Observation) -> bool:
        """Ob sie zu diesem Werk schon etwas gesagt hat, nach Autor:in und Titel.

        Für Hörbücher, denn deren ISBN ist nie die des Buchs: beobachtet sie
        das Buch, ist das Hörbuch dort eine Option und kein Fund (ADR 46). Und
        für E-Books, wo das entschiedene Buch noch keine ISBN hat.
        """
        if self._decided is None:
            self._decided = {
                medium: self.store.decided_work_keys(
                    self.profile_slug, without_isbn=medium is Medium.BOOK)
                for medium in Medium
            }
        key = work_key(observation.author, observation.title)
        return key in self._decided[observation.medium]

    def book_for(self, entry: WatchlistEntry) -> int:
        """Die Buch-Zeile zu diesem Watchlist-Eintrag, angelegt falls noetig.

        Der Eintrag kommt in diesem Schnitt noch aus der YAML und traegt keine
        ISBN; die Identitaet entsteht also ueber Titel und Autor:in und wird
        spaeter durch die ISBN geschaerft, sobald eine Beobachtung eine
        mitbringt (ADR 18).
        """
        cached = self._books.get(entry.key)
        if cached is not None:
            return cached
        row = self.store.find_or_create_book(
            isbn=None, title=entry.title, author=entry.author, now=self.now
        )
        self._books[entry.key] = row.id
        return row.id

    def remembered_link(self, source: str, entry: WatchlistEntry) -> tuple[str | None, bool]:
        """``(url, still_valid)`` for a previous resolution of this entry.

        ``still_valid`` is False when there is nothing remembered, or when a
        failed attempt has aged out and deserves another try.
        """
        row = self.store.get_book_source(self.book_for(entry), source)
        if row is None:
            return None, False
        if row.url:
            return row.url, True
        return None, self.now - row.resolved_at < RESOLUTION_RETRY_AFTER

    def remember(self, source: str, entry: WatchlistEntry, resolution: Resolution) -> None:
        best = resolution.best
        accepted = resolution.accepted
        if accepted is not None:
            outcome = LinkOutcome.LINKED
        elif resolution.confidence is Confidence.PROVISIONAL:
            outcome = LinkOutcome.UNSURE
        else:
            # Kandidaten gab es, aber keiner war es. Das ist eine Antwort, keine
            # Frage — und es gehoert nicht auf eine Liste, die um Mithilfe bittet.
            outcome = LinkOutcome.NOT_FOUND
        self.store.put_book_source(
            self.book_for(entry),
            source,
            outcome=str(outcome),
            url=str(accepted.payload) if accepted else None,
            resolved_at=self.now,
            reason=resolution.reason,
            # In welcher Sprache die angenommene Ausgabe ist, wo die Quelle es
            # sagt — die Kachel kennzeichnet eine fremdsprachige (#77).
            **({"language": accepted.language} if accepted and accepted.language else {}),
            # Titel und Autor:in *so, wie diese Quelle sie schreibt* — daran
            # bleibt eine falsche automatische Zuordnung sichtbar (ADR 9).
            matched_title=best.candidate.title if best else None,
            matched_author=best.candidate.author if best else None,
            # Alle, die der Matcher nicht auseinanderhalten konnte — nicht nur
            # der Sieger. Ohne sie stand die Leserin vor einer Auswahl mit
            # genau einer Option, obwohl die Vorlage schon eine Liste war
            # (Ticket 41).
            #
            # **Ohne Preis.** Bei einer Bestaetigung geht es um Identitaet,
            # nicht um ein Angebot, und eine Ablehnung soll halten — sie darf
            # sich nicht auf einen Betrag von vorgestern beziehen.
            candidates=[
                {
                    "title": candidate.title,
                    "author": candidate.author,
                    "url": str(candidate.payload) if candidate.payload else None,
                    "cover_url": candidate.cover_url,
                    # Bestaetigt die Leserin diese Ausgabe, erbt die
                    # Zuordnung ihre Sprache (#77).
                    "language": candidate.language,
                }
                for candidate in resolution.indistinguishable
            ]
            or None,
        )

    def remember_absence(self, source: str, entry: WatchlistEntry, reason: str) -> None:
        """The catalogue simply does not have it — worth not asking again soon."""
        self.store.put_book_source(
            self.book_for(entry),
            source,
            outcome=str(LinkOutcome.NOT_FOUND),
            url=None,
            resolved_at=self.now,
            reason=reason,
        )

    def forget(self, source: str, entry: WatchlistEntry) -> None:
        """Der Titel hat den Katalog verlassen: die alte Adresse gilt nicht mehr.

        Nach der Frist wird neu gesucht — vielleicht kommt er unter einer
        anderen Nummer wieder. Die alte Nummer bleibt stehen: an ihr hängt, dass
        über diesen Fund schon entschieden ist.
        """
        book_id = self.book_for(entry)
        row = self.store.get_book_source(book_id, source)
        self.store.put_book_source(
            book_id,
            source,
            outcome=str(LinkOutcome.NOT_FOUND),
            url=None,
            source_item_id=row.source_item_id if row else None,
            resolved_at=self.now,
            reason="left the catalogue",
        )

    def needs_attention(self, source: str, entry: WatchlistEntry, resolution: Resolution) -> None:
        # Nach dem anderen Medium eines Buchs, das sie hat, wird still gesucht:
        # es steht auf keiner Liste, auf der sie antworten könnte (ADR 46).
        if self.book_for(entry) in self.owned:
            return
        best = resolution.best
        self.attention.append(
            Attention(
                source=source,
                entry_title=entry.title,
                entry_author=entry.author,
                reason=resolution.reason,
                best_guess=best.candidate.title if best else None,
                best_guess_url=best.candidate.payload if best else None,
            )
        )


class Source(ABC):
    """Anything a Run can poll."""

    #: Code der Genre-Liste → eigene Adresse dieser Quelle (ADR 37): ein
    #: Regal, ein Thema, eine Kategorienummer. Jede Quelle hält ihre eigene,
    #: neben ihrem Code; die Liste kennt keine Quelle.
    genre_addresses: ClassVar[Mapping[str, str]] = {}
    #: Ob das Fegen dieser Quelle auch Hörbücher bringt (ADR 46) — die säen
    #: für sich an.
    finds_audiobooks: ClassVar[bool] = False

    def genre_address(self, code: str) -> str | None:
        """Die Adresse zu einem Genre — oder zu dem darüber, oder keine.

        Untergenre vor Genre: OverDrive kennt keinen Psychothriller, aber
        Thriller. Ohne Eintrag wird nicht gefegt; geraten wird nicht.
        """
        from ..genres import load_genres

        for candidate in load_genres().lineage(code):
            if candidate in self.genre_addresses:
                return self.genre_addresses[candidate]
        return None

    #: Stable identifier used as ``observation.source`` — never change it for a
    #: live Source, the Snapshot is keyed on it.
    name: str

    @abstractmethod
    def collect(
        self, settings: Settings, watchlist: Sequence[WatchlistEntry], context: RunContext
    ) -> list[Observation]:
        """Everything this Source has to say this Run."""

    def probe(self) -> None:
        """Known-good self-check for ``ebw doctor`` (ticket 08). Raises on failure."""
        return None

    def by_series(self, name: str, author: str | None, ref: str | None) -> list[Observation]:
        """Die Bände einer Reihe, die die Leserin beobachtet (#85).

        ``ref`` ist die eigene Nummer der Reihe bei dieser Quelle; ohne sie
        wird nicht gefragt — gesucht wird die Adresse nicht (ADR 35). Eine
        Quelle, die keine Reihen kennt, lässt das hier stehen.
        """
        return []

    def item(self, source_item_id: str) -> Item | None:
        """Which book this Source's own id means. ``None`` if it no longer knows.

        The reverse of everything else here: not "find me this book", but "tell
        me what you filed under this number". A Source that cannot answer that
        says so by leaving this alone.
        """
        return None


class ResolvingSource(Source):
    """A Source that can find a title's own page from just title and author.

    The resolution itself is site-specific; the caching, the retry window and
    the "needs attention" reporting are the same everywhere and live here.
    """

    def check(self, entry: WatchlistEntry) -> Observation | None:
        """Der Stand eines Titels, dessen Adresse bekannt ist.

        ``NotFound`` heißt: er hat den Katalog verlassen. ``None``: diesmal ist
        nichts zu sagen, die Adresse gilt weiter.
        """
        raise NotImplementedError

    def resolve(self, entry: WatchlistEntry) -> Resolution | None:
        """Search for ``entry``. ``None`` means a genuine "not in this catalogue"."""
        return None

    def resolve_in_any_language(self, entry: WatchlistEntry) -> Resolution | None:
        """Dieselbe Suche ohne Sprachfilter — fuer eine Quelle, die einen hat (#77).

        Ein Watchlist-Titel ist nie fremd, gleich in welcher Sprache (#10).
        Eine Quelle, die sonst nur deutsche Ausgaben sucht, sucht deshalb ein
        zweites Mal, wenn die deutsche Suche nichts angenommen hat. Wer keinen
        Filter hat, hat nichts nachzuholen.
        """
        return None

    def wants(self, entry: WatchlistEntry) -> bool:
        """Ob dieser Eintrag an dieser Art Quelle geprueft werden soll.

        ``restrict`` sagt das je Eintrag: "nur Bibliothek", "nur Shop", oder
        beides. Die Unterklassen sagen, welche der beiden Angaben sie meinen.
        """
        return True

    def watch(
        self, watchlist: Sequence[WatchlistEntry], context: RunContext
    ) -> list[Observation]:
        """Nur die Watchlist — ohne Entdeckung.

        Herausgezogen, weil ein Lauf fuer *einen* Eintrag genau diesen Teil
        braucht und sonst nichts (Ticket 51). Vorher stand die Schleife
        zweimal da, einmal je Quellenart, und ``collect`` haengte bei einem
        Shop die Genre-Suche an — dreihundert Funde, wo einer gefragt war.
        """
        observations = []
        for entry in watchlist:
            if not (entry.active and self.wants(entry)) or entry.medium is Medium.AUDIOBOOK:
                continue
            linked = self.linked_entry(entry, context)
            if linked is None:
                continue
            try:
                observation = self.check(linked)
            except NotFound:
                # Eine Nachricht über diesen einen Titel, keine kaputte Quelle.
                # Eine von Hand gesetzte Adresse vergisst nur, wer sie setzte.
                if not entry.resolved_links.get(self.name):
                    context.forget(self.name, entry)
                continue
            if observation is not None:
                book_id = context.book_for(entry)
                if observation.medium is Medium.AUDIOBOOK:
                    context.store.is_no_book(
                        book_id, self.name, linked.resolved_links[self.name], context.now)
                observations.append(dataclasses.replace(observation, book_id=book_id))
        return observations

    def linked_entry(self, entry: WatchlistEntry, context: RunContext) -> WatchlistEntry | None:
        """``entry`` with this Source's link filled in, or ``None`` to skip it."""
        if entry.resolved_links.get(self.name):
            return entry  # a hand-pinned link always wins

        remembered, still_valid = context.remembered_link(self.name, entry)
        if remembered:
            return dataclasses.replace(
                entry, resolved_links={**entry.resolved_links, self.name: remembered}
            )
        if still_valid:
            return None  # we looked recently and came up empty; don't ask again

        resolution = self._resolved(entry, context)
        if resolution is None:
            # Not in the catalogue at all. Remember that, quietly.
            context.remember_absence(self.name, entry, "not in this catalogue")
            return None

        context.remember(self.name, entry, resolution)
        accepted = resolution.accepted
        if accepted is None:
            # Nur ein *plausibler* Treffer ist eine Frage an einen Menschen.
            # "Nichts passt" auf dieselbe Liste zu setzen hat sie mit Zeilen
            # gefuellt, bei denen es nichts zu entscheiden gab (Ticket 04).
            if resolution.confidence is Confidence.PROVISIONAL:
                context.needs_attention(self.name, entry, resolution)
            return None

        return dataclasses.replace(
            entry, resolved_links={**entry.resolved_links, self.name: str(accepted.payload)}
        )

    def _resolved(self, entry: WatchlistEntry, context: RunContext) -> Resolution | None:
        """Die Zuordnung in drei Stufen, die billigste zuerst (#77).

        1. Die Suche der Quelle, wie bisher — deutsch, wo sie filtert.
        2. Bleibt der Titel unaufgeloest, der **Originaltitel** der Kandidaten
           mit derselben Autor:in, aus der DNB. Das findet *Die Hueter des
           Todes* zu *Scythe*. Stimmt der Titel schon, wird nichts gefragt.
        3. Ist dann noch nichts angenommen, dieselbe Suche **ohne
           Sprachfilter** — die englische Ausgabe, wenn die Bibliothek nur
           die fuehrt.

        Deutsch geht vor: eine uebersetzte Ausgabe, die ueber den Originaltitel
        angenommen wird, beendet die Suche, bevor nach der englischen gefragt
        wird.
        """
        resolution = self.resolve(entry)
        if resolution is not None:
            resolution = by_original_title(
                Query(title=entry.title, author=entry.author, identifier=entry.isbn),
                resolution,
                context.original_title_lookup(),
            )
        if resolution is not None and resolution.accepted is not None:
            return resolution

        wider = self.resolve_in_any_language(entry)
        if wider is None:
            return resolution
        if resolution is None or _certainty(wider) > _certainty(resolution):
            return wider
        return resolution


def _certainty(resolution: Resolution) -> int:
    """Angenommen vor Frage vor nichts — bei Gleichstand bleibt die erste Suche."""
    return {Confidence.AUTO_ACCEPT: 2, Confidence.PROVISIONAL: 1}.get(resolution.confidence, 0)


def sweep_interests(
    source: ResolvingSource,
    settings: Settings,
    context: RunContext,
    observations: list[Observation],
    *,
    isolate: bool = False,
) -> list[Observation]:
    """Die Autor:innen und Themen der Leserin bei dieser Quelle suchen.

    Eine Stelle für Shop und Bibliothek (#74): was die Watchlist schon abdeckt
    oder für immer verworfen ist, kommt nicht noch einmal, und jeder Fund trägt
    das Interesse, aus dem er kam — damit der erste Durchgang still sät statt
    zu fluten.

    ``isolate``: eine Suche, die scheitert, kostet nur sich — bei einer
    Bibliothek, deren Hauptaufgabe die Watchlist ist. Eine Drosselung (429)
    geht immer durch (ADR 7).
    """
    if context.only_watchlist:
        return observations
    # Discoveries must not collide with what the Watchlist already covers:
    # two Observations of one item in a single Run would leave the diff with
    # no single "latest" to compare against next time.
    seen = {observation.source_item_id for observation in observations}

    def take(discovered: list[Observation], interest_id: int | None) -> None:
        for observation in discovered:
            item_id = observation.source_item_id
            if item_id in seen or context.is_dismissed(observation):
                continue
            if context.has_decided(observation):
                continue
            seen.add(item_id)
            observations.append(observation)
            if interest_id is not None:
                context.origin[(source.name, item_id)] = interest_id

    scopes = [source.name]
    if getattr(source, "finds_audiobooks", False):
        scopes.append(seed_scope(source.name, Medium.AUDIOBOOK))

    def ask(search, value: str) -> list[Observation]:
        if not isolate:
            return search(value)
        try:
            return search(value)
        except RateLimited:
            raise
        except Exception as exc:  # noqa: BLE001 - eine Suche, nicht die Quelle
            print(f"{source.name}: Suche nach {value!r} übersprungen: {type(exc).__name__}",
                  file=sys.stderr)
            return []

    for author in settings.authors_to_sweep(context.sweep_extended):
        interest_id = context.interests.get(("author", author))
        if interest_id is not None:
            context.swept.update((scope, interest_id) for scope in scopes)
        take(ask(source.by_author, author), interest_id)
    from ..genres import load_genres

    for category in settings.genre_categories:
        if category not in load_genres():
            # Ein Pfad aus der Zeit vor ADR 37, den die Migration nicht kannte:
            # er fegt nicht mehr, und das gehört gesagt.
            print(f"{source.name}: Thema {category!r} ist kein Code der Genre-Liste "
                  "— nicht gefegt", file=sys.stderr)
            continue
        address = source.genre_address(category)
        if address is None:
            # Keine Adresse, kein Fegen — und auch kein „angesät": käme die
            # Adresse später dazu, flutete der erste Durchgang sonst.
            continue
        # "thema" ist der gespeicherte Wert des Interesses (#70), kein Wort im Code.
        interest_id = context.interests.get(("thema", category))
        if interest_id is not None:
            for scope in scopes:
                context.swept.add((scope, interest_id))
                context.addresses[(scope, interest_id)] = address
        take(ask(source.by_category, category), interest_id)
    take(source.extra_discoveries(), None)
    return observations


def is_audiobook_of(entry: WatchlistEntry, title: str, author: str | None) -> bool:
    """Ob ein Treffer sicher ein Hörbuch dieses Buchs ist.

    Jeder für sich geprüft: ungekürzt und gekürzt tragen denselben Titel, und
    nebeneinander wären sie eine Frage. Ohne ISBN, denn ein Hörbuch hat immer
    eine andere. Was unsicher ist, wird nicht angeboten — ein Buch ohne
    Hörbuch ist kein Mangel, ein falsches schon (ADR 46).
    """
    candidate = Candidate(title=plain_title(title), author=author, payload=title)
    return match(Query(title=entry.title, author=entry.author), [candidate]).accepted is not None


class LibrarySource(ResolvingSource):
    """Reports whether a title can be borrowed right now — and, since #74,
    suggests what can be borrowed: by the reader's authors, on her shelves,
    and from the library's own lists."""

    @abstractmethod
    def check(self, entry: WatchlistEntry) -> Observation | None: ...

    def wants(self, entry: WatchlistEntry) -> bool:
        return entry.check_library

    def find_audiobooks(self, entry: WatchlistEntry) -> list[str] | None:
        """Die Adressen der Hörbücher zu diesem Titel, jede Fassung für sich.

        ``None`` heißt: diese Quelle kennt keine Hörbücher und wird nicht
        gefragt. Eine leere Liste ist eine Antwort (ADR 46).
        """
        return None

    def watch(
        self, watchlist: Sequence[WatchlistEntry], context: RunContext
    ) -> list[Observation]:
        """Das Buch, und danach seine Hörbücher (ADR 46)."""
        found = super().watch(watchlist, context)
        seen = {observation.key for observation in found}
        for entry in watchlist:
            if not (entry.active and self.wants(entry)) or entry.medium is Medium.BOOK:
                continue
            for observation in self._audiobooks(entry, context):
                if observation.key not in seen:
                    seen.add(observation.key)
                    found.append(observation)
        return found

    def watch_owned(self, context: RunContext) -> list[Observation]:
        """Das andere Medium der Bücher, die sie hat — für „Auch als Hörbuch".

        Eine Zugabe hinter allem anderen: in Portionen, und eine Drosselung
        beendet nur sie. Was die Watchlist und das Fegen fanden, bleibt.
        """
        if context.only_watchlist or not context.owned:
            return []
        slug, ids = context.profile_slug, list(context.owned)
        last_seen: dict[int, datetime] = {}
        for seen in (context.store.audiobooks_by_book(slug, ids),
                     context.store.latest_by_book(slug, ids)):
            for book_id, observations in seen.items():
                if context.owned[book_id].medium is not observations[0].medium:
                    continue
                times = [o.observed_at for o in observations
                         if o.source == self.name and o.observed_at]
                if times:
                    last_seen[book_id] = max(times)
        found: list[Observation] = []
        spent = 0
        for book_id in sorted(ids, key=lambda i: last_seen.get(i, datetime.min)):
            if spent >= OWNED_CHECKS:
                break
            entry = context.owned[book_id]
            context._books[entry.key] = book_id
            # Gezählt werden die Anfragen, nicht die Antworten: eine Seite, die
            # scheitert, hat die Bibliothek genauso gekostet.
            known_before = self._recordings_of(book_id, context)
            requests = self._requests_for(entry, book_id, context)
            if not requests:
                continue
            spent += requests
            try:
                if entry.medium is Medium.AUDIOBOOK:
                    seen_now = self._audiobooks(
                        entry, context, empty_for=AUDIOBOOK_REFRESH_AFTER,
                        budget=self._owned_budget)
                else:
                    seen_now = ResolvingSource.watch(self, [entry], context)
            except RateLimited:
                print(f"{self.name}: gedrosselt — Bücher im Besitz übersprungen",
                      file=sys.stderr)
                break
            except Exception as exc:  # noqa: BLE001 - eine Zugabe, nicht die Bibliothek
                print(f"{self.name}: {entry.title}: {type(exc).__name__} — übersprungen",
                      file=sys.stderr)
                continue
            found += [dataclasses.replace(o, match_reason=MatchReason.OWNED) for o in seen_now]
            # Eine Suche hat ihre Treffer gleich mit abgerufen; vorher war nur
            # sie selbst gezählt.
            spent += max(self._recordings_of(book_id, context) - known_before, 0)
        return found

    @property
    def _owned_budget(self) -> str:
        return f"{self.name}:owned"

    def _recordings_of(self, book_id: int, context: RunContext) -> int:
        links = context.store.audiobook_links(book_id, self.name)
        return len(links.urls) if links else 0

    def _requests_for(
        self, entry: WatchlistEntry, book_id: int, context: RunContext
    ) -> int:
        """Wie viele Anfragen dieses Buch jetzt mindestens kostet; ``0``: keine."""
        if entry.medium is Medium.BOOK:
            url, still_valid = context.remembered_link(self.name, entry)
            return 0 if url is None and still_valid else 1
        known = context.store.audiobook_links(book_id, self.name)
        due = known is None or context.now - known.searched_at >= AUDIOBOOK_REFRESH_AFTER
        may_search = context.audiobook_searches.get(self._owned_budget, 0) < AUDIOBOOK_SEARCHES
        return (len(known.urls) if known else 0) + (due and may_search)

    def _audiobooks(
        self, entry: WatchlistEntry, context: RunContext,
        *, empty_for: timedelta = RESOLUTION_RETRY_AFTER, budget: str | None = None,
    ) -> list[Observation]:
        """Der Stand der bekannten Hörbücher; gesucht wird nur, was fällig ist.

        Ein Hörbuch ist eine Zugabe: scheitert eine Seite, kostet es dieses
        eine, nicht den Lauf. Eine Drosselung geht durch (ADR 7).
        """
        book_id = context.book_for(entry)
        known = context.store.audiobook_links(book_id, self.name)
        urls = known.urls if known else ()
        patience = AUDIOBOOK_REFRESH_AFTER if urls else empty_for
        budget = budget or self.name
        spent = context.audiobook_searches.get(budget, 0)
        due = known is None or context.now - known.searched_at >= patience
        try:
            if due and spent < AUDIOBOOK_SEARCHES:
                searched = self.find_audiobooks(entry)
                if searched is None:
                    return []
                context.audiobook_searches[budget] = spent + 1
                # Was sie selbst als Fund entschieden hat, bleibt dabei.
                urls = tuple(dict.fromkeys((*searched, *urls)))[:MAX_RECORDINGS]
                context.store.put_audiobooks(book_id, self.name, urls, context.now)
            found, gone = [], set()
            for url in urls:
                try:
                    found.append(self.check(dataclasses.replace(
                        entry, resolved_links={**entry.resolved_links, self.name: url})))
                except NotFound:
                    gone.add(url)
            if gone and (known := context.store.audiobook_links(book_id, self.name)):
                context.store.put_audiobooks(
                    book_id, self.name, [u for u in known.urls if u not in gone],
                    known.searched_at)
        except RateLimited:
            raise
        except Exception as exc:  # noqa: BLE001 - eine Zugabe, nicht die Bibliothek
            print(f"{self.name}: Hörbuch zu {entry.title}: {type(exc).__name__}: {exc} "
                  "— übersprungen", file=sys.stderr)
            return []
        return [
            dataclasses.replace(observation, book_id=book_id)
            for observation in found
            if observation is not None and observation.medium is Medium.AUDIOBOOK
        ]

    def by_author(self, author: str) -> list[Observation]:
        """What this library can lend right now by one Reference Author."""
        return []

    def by_category(self, category_path: str) -> list[Observation]:
        """What this library newly holds on one of the reader's shelves."""
        return []

    def extra_discoveries(self) -> list[Observation]:
        """Finds from the library's own lists (Lucky Day, zuletzt zurückgegeben)."""
        return []

    def collect(
        self, settings: Settings, watchlist: Sequence[WatchlistEntry], context: RunContext
    ) -> list[Observation]:
        found = sweep_interests(
            self, settings, context, self.watch(watchlist, context), isolate=True
        )
        known = {observation.key for observation in found}
        return found + [o for o in self.watch_owned(context) if o.key not in known]


class ShopSource(ResolvingSource):
    """Reports price and catalogue presence."""

    @abstractmethod
    def check(self, entry: WatchlistEntry) -> Observation | None: ...

    def wants(self, entry: WatchlistEntry) -> bool:
        return entry.check_shop

    def by_author(self, author: str) -> list[Observation]:
        """Everything this shop stocks by one Reference Author."""
        return []

    def by_category(self, category_path: str) -> list[Observation]:
        """The newest arrivals on one of the shop's own shelves."""
        return []

    def extra_discoveries(self) -> list[Observation]:
        return []

    def collect(
        self, settings: Settings, watchlist: Sequence[WatchlistEntry], context: RunContext
    ) -> list[Observation]:
        return sweep_interests(self, settings, context, self.watch(watchlist, context))
