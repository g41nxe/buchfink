"""Der Vorschlagsstapel (Ticket 08).

Das ist der Vorgang, den ein Gespräch am schlechtesten kann — zwanzig Titel
einzeln diktiert — und ein Formular am besten.

Eine Entscheidung wirkt **buchweit**, nicht auf eine Produktnummer. Die alte
``dismissed.yaml`` konnte nur "dieser Shop soll das nicht mehr zeigen"; dasselbe
Buch bei der Onleihe wäre trotzdem wieder aufgetaucht (ADR 18).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .. import paths
from ..authorship import ai_authors, is_ai_authored
from ..catalog import series_watch
from ..catalog.bundle_deal import BundleAdvantage, advantage_finder
from ..catalog.one_per_work import collapse
from ..catalog.series import SeriesOf, mid_series_finder
from ..catalog.work import work_key
from ..cleaning import author_key
from ..config import Settings
from ..covers import CoverStore, file_name
from ..deals import is_strong_deal
from ..diff import worth_announcing
from ..judging.judge import load_judge
from ..judging.portrait import VocabularyError, fingerprint, load_vocabulary
from ..judging.ratings import book_subject, subject_of
from ..junk import is_junk, is_short_story
from ..language import is_foreign, language_finder, language_name, language_of_isbn
from ..matching.bundles import looks_like_bundle, volume_titles
from ..models import Availability, MatchReason, Medium, Observation
from ..preferences import book_codes, excluded_by
from ..reasons import (
    genre_category_name,
    is_library_list,
    short_why,
    source_kinds,
    why_shown,
)
from ..relations import RELATION_KINDS, RelationKind, label_of, labelled_actions
from ..sources import registry
from ..store import Store
from . import sorting
from .watchlist import AudiobookOffer, audiobook_offers, medium_choices

#: Was mit einem Stapel geschehen kann. Alle drei schreiben eine Beziehung —
#: "verworfen" ist keine Löschung, sondern eine Aussage über das Buch.
ACTIONS: tuple[tuple[str, str], ...] = labelled_actions(
    RelationKind.DISMISSED, RelationKind.OWNED, RelationKind.WATCHING
)

#: Wie viele Zeilen „Weitere anzeigen“ unten anhängt (#115). Der Stapel ist
#: kein einmaliger Rückstand, sondern dauerhaft dreistellig; eine Seite mit
#: dreihundert Einträgen wäre trotzdem eine Strafe. Also zuerst
#: `suggestions_shown` (zwanzig), dann je zehn auf Wunsch.
#:
#: Nachladen statt Seitenzahlen: jede Entscheidung nimmt eine Zeile aus dem
#: Stapel, und Seite zwei begänne dann bei einem Vorschlag, der nachgerückt ist
#: — er würde übersprungen. Darum schickt der Knopf mit, was schon zu sehen ist.
PAGE_SIZE = 10


@dataclass(frozen=True, slots=True)
class Suggestion:
    source: str
    source_item_id: str
    title: str
    author: str | None
    blurb: str | None
    url: str | None
    isbn: str | None
    price_cents: int | None
    genre_category: str | None
    reason: MatchReason
    deal: bool
    source_label: str
    source_category: str
    #: Warum dieser Fund hier steht — in denselben Worten wie im Digest, aus
    #: einer Stelle (Ticket 14).
    why: str
    why_short: str
    #: Wie gut das Buch zum Leseprofil passt, vom Code aus dem Steckbrief
    #: gerechnet — ``None``, solange es keinen Steckbrief oder kein Profil gibt.
    stars: int | None = None
    percent: int | None = None
    #: Der Dateiname im Cover-Ordner, falls das Bild schon geholt wurde. Eine
    #: Entdeckung hat keine ``book``-Zeile, an der er stehen könnte — er ergibt
    #: sich aus Schlüssel und Adresse und wird deshalb nachgesehen, nicht
    #: gespeichert.
    cover_file: str | None = None
    #: Ein Satz, warum das Buch in Frage kommt. Steht hier **statt** des
    #: Klappentexts: der sagt, wovon das Buch handelt, der Pitch sagt, warum es
    #: für diese Leserin zählt (bewertungsschema.yaml).
    pitch: str | None = None
    #: Was die Sammelausgabe gegenueber den Einzelbaenden spart — ``None``,
    #: wenn es keine ist oder die Baende nicht bekannt sind (ADR 24).
    bundle: BundleAdvantage | None = None
    #: Ob eine Bibliothek den Fund gerade herausgibt. Fuer die Sortierung
    #: gebraucht (#37) — in der Zeile steht es als Zeichen der Quellenart.
    borrowable: bool = False
    #: Wann der Fund zuletzt gesehen wurde. Die Watchlist nennt denselben
    #: Schluessel "zuletzt hinzugefuegt"; ein Fund wird nicht hinzugefuegt,
    #: er taucht auf.
    observed_at: datetime | None = None
    #: Aus einer Liste der Bibliothek („Lucky Day"), nicht aus einem Thema.
    from_list: bool = False
    #: Das Urteil liegt knapp an der Schwelle (#81).
    borderline: bool = False
    #: Steht schon ein Steckbrief? Der Hammer-Knopf fragt dann mit
    #: ``again=1`` neu, statt zum ersten Mal (26.09.2026).
    described: bool = False
    #: Zu welcher Reihe der Fund gehört, als welcher Band (#85).
    series: SeriesOf | None = None
    #: Was eine gemochte Reihe zu ihm sagt: „Fortsetzung von …" (ADR 45).
    series_note: str | None = None
    #: Vielleicht ein neuer Band dieser Reihe, die nur von Hand bekannt ist und
    #: deren Autor:in Beobachten folgt: (Reihe, Name) — zugeordnet wird nur
    #: auf ihren Knopf (ADR 45).
    maybe_series: tuple[int, str] | None = None
    #: Was eine Sammelausgabe enthält, und was sie zu jedem Band gesagt hat (ADR 38).
    contains: tuple[ContainedVolume, ...] = ()
    #: Andere Ausgaben desselben Werks im Stapel, als „Titel (Sprache, Quelle)“
    #: — die Zeile vertritt das Werk (ADR 42).
    also: tuple[str, ...] = ()
    #: Was der Fund ist; ein Hörbuch nur, wenn es das Buch nicht auch gibt.
    medium: Medium = Medium.BOOK
    #: Die Hörbücher des Werks, freie zuerst (ADR 46).
    audiobooks: tuple[AudiobookOffer, ...] = ()
    #: Wo es das Werk als was gibt: (``library`` oder ``shop``, Medium) — auch
    #: wenn die Zeile nur eine der Ausgaben zeigt. Als Paar: ein Buch im Shop
    #: und das Hörbuch in der Bibliothek sind kein Buch in der Bibliothek.
    offers: frozenset[tuple[str, Medium]] = frozenset()

    def exists_as(self, medium: Medium | None, place: str | None = None) -> bool:
        return any(medium in (None, m) and place in (None, p) for p, m in self.offers)

    @property
    def byline(self) -> str | None:
        """„Pierce Brown · Red Rising Saga · Band 1"."""
        if self.series is None:
            return self.author
        return f"{self.author or 'unbekannt'} · {self.series.label}"

    @property
    def is_bundle(self) -> bool:
        """Eine Sammelausgabe — mehrere Baende in einer Ausgabe (ADR 24).

        Abgeleitet und nicht gespeichert: die Auskunft steckt im Titel, und
        eine Spalte dafuer waere eine zweite Wahrheit, die veralten kann.
        """
        return looks_like_bundle(self.title)

    @property
    def volumes(self) -> tuple[str, ...]:
        """Die Bandtitel, wenn der Name sie nennt — sonst leer."""
        return volume_titles(self.title)

    @property
    def key(self) -> str:
        """Was im Formular steht. Quelle und Nummer, nicht die Buch-Id — ein
        Buch gibt es zu diesem Fund ja noch gar nicht."""
        return f"{self.source}:{self.source_item_id}"

    @property
    def price(self) -> str | None:
        if self.price_cents is None:
            return None
        return f"{self.price_cents / 100:.2f} €".replace(".", ",")


_NUMBER_WORDS = {2: "zwei", 3: "drei", 4: "vier", 5: "fünf"}


@dataclass(frozen=True, slots=True)
class Pile:
    items: tuple[Suggestion, ...]
    #: Wie viele es insgesamt sind, auch wenn die Seite weniger zeigt.
    total: int
    hidden_junk: int
    #: Wie viele danach noch kommen — dafür steht der Knopf „Weitere anzeigen“.
    rest: int = 0
    #: Vom Bewertungstor unter dem Schwellwert einsortiert. Nicht verworfen:
    #: das Urteil steht auf der Buchseite, und eine neue Profilversion holt sie
    #: zurück.
    hidden_weak: int = 0
    #: Ab wie vielen Sternen ein Fund im Stapel bleibt.
    threshold: int = 3
    #: Es gibt noch kein Leseprofil: nichts wird beurteilt, der Stapel ist
    #: unsortiert, und die Seite sagt, dass erst die Erstaufnahme nötig ist.
    no_profile: bool = False
    #: Weder Schnäppchen noch ausleihbar — würde nie gemeldet, steht also auch
    #: nicht im Stapel. Verschwunden ist nichts: fällt der Preis, ist das Buch
    #: wieder da (ADR 19).
    hidden_priced: int = 0
    #: Funde, die die DNB ausdruecklich in einer anderen Sprache fuehrt (#10).
    hidden_language: int = 0
    #: Funde von einer Autorenschaft, die ihre Texte selbst als KI-erzeugt
    #: angibt (#31). Ausgeblendet wie die anderen, nicht verworfen.
    hidden_ai: int = 0
    #: Folgebände einer Reihe, die die Leserin nicht verfolgt (`series`).
    hidden_series: int = 0
    #: Kurzgeschichten nach der Seitenzahl der Detailseite (#73).
    hidden_short: int = 0
    #: Ein Genre oder eine Autor:in, die sie nicht mag (#91).
    hidden_disliked: int = 0
    #: Wonach sich nach Typ filtern lässt; leer ohne Hörbücher (ADR 46).
    medium_choices: tuple[tuple[str, str, int], ...] = ()
    #: Dasselbe nach Ort; leer, solange alles vom selben kommt.
    place_choices: tuple[tuple[str, str, int], ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.items

    @property
    def _below_threshold(self) -> str:
        if self.threshold == 1:
            return "unter einem Stern"
        return f"unter {_NUMBER_WORDS.get(self.threshold, str(self.threshold))} Sternen"

    @property
    def hidden(self) -> tuple[tuple[int, str], ...]:
        """Was der Stapel zurueckhaelt, mit Namen — ausgeblendet, nicht verworfen.

        Als Liste statt als eine Bedingung je Zaehler in der Vorlage: die
        Kommas dazwischen standen von Hand, und der fuenfte Zaehler (#31)
        haette die fuenfte Sonderregel gebraucht. Vergessen worden war dabei
        schon der vierte — im leeren Stapel hing die ganze Zeile an zweien von
        ihnen, und "in anderen Sprachen" stand dort gar nicht.
        """
        pairs = (
            (self.hidden_junk, "Sammelausgaben und Gratistitel"),
            (self.hidden_priced, "weder Schnäppchen noch ausleihbar"),
            (self.hidden_weak, self._below_threshold),
            (self.hidden_language, "in anderen Sprachen"),
            (self.hidden_ai, "KI-erzeugt"),
            (self.hidden_series, "mitten in einer Reihe"),
            (self.hidden_short, "Kurzgeschichten" if self.hidden_short != 1 else "Kurzgeschichte"),
            (self.hidden_disliked, "nicht gemocht"),
        )
        return tuple((count, word) for count, word in pairs if count)


def _cover_file(observation: Observation, covers: CoverStore | None = None) -> str | None:
    """Das Titelbild, falls es schon im Ordner liegt.

    Nachgesehen statt gespeichert: der Name ergibt sich allein aus der Adresse,
    und eine Entdeckung hat keine ``book``-Zeile, an der er stehen könnte. Wird
    aus dem Vorschlag später ein Buch, zeigt dessen ``cover_file`` auf dieselbe
    Datei — das Bild wird kein zweites Mal geholt.

    Die Oberfläche lädt nie selbst nach (ADR 3): geholt wird beim Bewerten, und
    nur für das, was durchkommt.

    Der Ordner wird mitgegeben, wo mehrere Zeilen nacheinander fragen: ihn je
    Zeile neu zu bestimmen kostet ein ``Path.resolve`` — gemessen 0,22 ms je
    Fund, 6,6 fuer eine Stapelseite.
    """
    if not observation.cover_url:
        return None
    name = file_name(observation.cover_url)
    folder = covers if covers is not None else CoverStore(paths.covers_dir())
    return name if folder.has(name) else None


@dataclass(frozen=True, slots=True)
class ContainedVolume:
    """Ein Band eines Sammelausgabe, wie Fundseite und Karte ihn zeigen (ADR 38)."""

    isbn: str
    title: str
    #: Das Regalschild ihrer Beziehung („in Beobachtung", „im Besitz"), sonst nichts.
    relation: str | None


def contained_view(
    store: Store, profile_slug: str, isbn: str | None, title: str, author: str | None,
    *, index: dict[tuple[str, str], str] | None = None,
    books: dict[str, int] | None = None,
) -> tuple[ContainedVolume, ...]:
    """Die Bände eines Sammelausgabe mit dem, was sie dazu gesagt hat.

    Gezeigt wird, was gefunden wurde; eine Sammelausgabe, deren Bände keine
    Quelle kennt, bekommt keine Zeile und keine Schätzung (ADR 38). ``index``
    und ``books`` kommen mit, wo der Stapel viele nacheinander fragt.
    """
    if not looks_like_bundle(title):
        return ()
    volumes = store.contained_volumes(profile_slug, isbn, title, author, index)
    if not volumes:
        return ()
    if books is None:
        books = store.books_with_relations(profile_slug)
    kinds = _active_kinds(store, profile_slug)
    return tuple(
        ContainedVolume(found_isbn, found_title, _shelf_label(kinds.get(books.get(found_isbn))))
        for found_isbn, found_title in volumes
    )


def _active_kinds(store: Store, profile_slug: str) -> dict[int, set[str]]:
    """Buch-Id -> die Arten, die gerade gelten — einmal für alle Bände."""
    kinds: dict[int, set[str]] = {}
    for relation in store.relations(profile_slug):
        kinds.setdefault(relation.book_id, set()).add(relation.kind)
    return kinds


#: Mehrere Beziehungen gelten zugleich (`relations.RelationKind`); das
#: Regalschild zeigt eine. Was sie hat, vor dem, was sie vorhat, vor dem, was
#: sie nicht will: „im Besitz" sagt mehr als „in Beobachtung".
_SHELF_ORDER = (RelationKind.OWNED, RelationKind.WATCHING, RelationKind.LIKED,
                RelationKind.DISLIKED, RelationKind.DISMISSED)


def _shelf_label(kinds: set[str] | None) -> str | None:
    if not kinds:
        return None
    return next((label_of(kind) for kind in _SHELF_ORDER if str(kind) in kinds), None)


def _suggestion(
    observation: Observation,
    settings: Settings,
    verdict=None,
    bundle=None,
    covers: CoverStore | None = None,
    described: bool = False,
    kinds: Mapping[str, str] | None = None,
) -> Suggestion:
    return Suggestion(
        source=observation.source,
        source_item_id=observation.source_item_id,
        title=observation.title,
        author=observation.author,
        blurb=observation.blurb,
        url=observation.url,
        isbn=observation.isbn,
        price_cents=observation.price_cents,
        genre_category=genre_category_name(observation.category),
        reason=observation.match_reason,
        deal=is_strong_deal(observation.price_cents, settings),
        source_label=registry.label(settings, observation.source),
        source_category=(place := registry.category(settings, observation.source)),
        offers=frozenset({(place, observation.medium)}),
        why=why_shown(observation, kinds),
        why_short=short_why(observation),
        stars=verdict.stars if verdict else None,
        percent=verdict.percent if verdict else None,
        cover_file=_cover_file(observation, covers),
        pitch=(verdict.pitch or None) if verdict else None,
        bundle=bundle,
        borrowable=observation.availability is Availability.AVAILABLE,
        observed_at=observation.observed_at,
        from_list=is_library_list(observation, kinds),
        borderline=bool(verdict and verdict.borderline),
        described=described,
        series_note=verdict.series_note if verdict else None,
        medium=observation.medium,
        audiobooks=audiobook_offers([observation], settings)
        if observation.medium is Medium.AUDIOBOOK else (),
    )


#: Wie lange eine Verfügbarkeit einer Bibliothek im Stapel gilt. Ein Fund aus
#: einer Liste oder Sammlung wird nur gesehen, solange er darin steht; danach
#: bliebe er für immer „ausleihbar" (Review, #74). Eine Sammlung wird täglich
#: gelesen, drei Tage lassen einem ausgefallenen Lauf Luft.
LIBRARY_FRESH_DAYS = 3


def _fresh(observation: Observation, library_sources: set[str], now: datetime) -> Observation:
    """Die Verfügbarkeit eines Bibliotheksfunds, oder „unbekannt", wenn sie alt ist."""
    if (
        observation.source in library_sources
        and observation.availability is Availability.AVAILABLE
        and observation.observed_at is not None
        and now - observation.observed_at > timedelta(days=LIBRARY_FRESH_DAYS)
    ):
        return replace(observation, availability=Availability.UNKNOWN)
    return observation


#: Der Filter „Wo": Bibliothek oder Shop. Er löste „Bibliothekslisten" ab, das
#: nur zeigte, was aus einer fertigen Liste kam — 12 von 64 (26.12.2026).
PLACES: tuple[tuple[str, str], ...] = (("library", "Bibliothek"), ("shop", "Shop"))


def _has_reason(
    observation: Observation, reason: str, kinds: Mapping[str, str] | None = None
) -> bool:
    """Ob der Fund diesen Anlass hat. Eine Liste der Bibliothek ist wie ein
    Thema gespeichert, aber keins (`reasons.is_library_list`)."""
    return str(observation.match_reason) == reason and not is_library_list(observation, kinds)


def _one_per_work(
    store: Store, settings: Settings, items: list[Suggestion], language_of
) -> list[Suggestion]:
    """Ein Werk, eine Zeile (ADR 42) — auch wenn es in mehreren Ausgaben oder
    bei mehreren Quellen auftaucht.

    Vertreten wird es von der Ausgabe in der höchsten Lesesprache, darunter
    wie bisher von der, die am wenigsten kostet. Die anderen stehen als
    „auch als …“ in der Zeile. Dieselbe ISBN bei zwei Quellen ist dabei nur
    der einfachste Fall eines Werks.
    """
    def code(item: Suggestion) -> str | None:
        return (language_of(item.isbn) or language_of_isbn(item.isbn)) if item.isbn else None

    siblings = store.work_siblings(item.isbn for item in items if item.isbn)
    rows = []
    for winner, others in collapse(
        items, isbn_of=lambda item: item.isbn, siblings=siblings, language_of=code,
        languages=settings.languages, cost=_cost,
    ):
        also = tuple(dict.fromkeys(
            f"{o.title} ({', '.join(x for x in (_language_word(code(o)), o.source_label) if x)})"
            for o in others
            if (o.isbn, o.source) != (winner.isbn, winner.source)
            and o.medium is not Medium.AUDIOBOOK
        ))
        # Hörbücher sind keine andere Ausgabe unter „auch als", sondern eine
        # Option neben dem Buch, mit eigenem Zeichen (ADR 46).
        audiobooks = tuple(sorted(
            dict.fromkeys(a for item in (winner, *others) for a in item.audiobooks),
            key=lambda offer: not offer.free))
        offers = winner.offers.union(*(item.offers for item in others))
        rows.append(replace(winner, also=also, audiobooks=audiobooks, offers=offers))
    return rows


def _language_word(code: str | None) -> str | None:
    return language_name(code) if code else None


def _cost(item: Suggestion) -> tuple[bool, int, int]:
    """Das Buch vor dem Hörbuch, dann was am wenigsten kostet."""
    price = item.price_cents if item.price_cents is not None else 10**9
    return (item.medium is Medium.AUDIOBOOK, 0 if item.borrowable else 1, price)


def pending(
    store: Store,
    settings: Settings,
    *,
    reason: str | None = None,
    limit: int = PAGE_SIZE,
    sort: str | None = None,
    skip: frozenset[str] = frozenset(),
    medium: Medium | None = None,
    place: str | None = None,
) -> Pile:
    """Die Funde, zu denen noch nichts gesagt wurde.

    Entschieden ist ein Fund, sobald es ein Buch mit einer Beziehung gibt, das
    diese Quelle unter dieser Nummer führt — oder das dieselbe ISBN trägt. Der
    zweite Weg ist der Grund, warum eine Entscheidung bei *jeder* Quelle wirkt.

    ``skip`` sind die Schlüssel der Zeilen, die schon zu sehen sind: beim
    Nachladen kommen die nächsten ``limit`` dahinter (#115).
    """
    decided_items = store.decided_items(settings.slug)
    decided_isbns = set(store.books_with_relations(settings.slug))
    # Ein Werk, das sie hat, mag, doof fand oder ausschloss, kommt auch in
    # anderer Sprache nicht wieder (ADR 36).
    decided_isbns |= store.decided_works(settings.slug)
    decided_keys = store.decided_work_keys(settings.slug)
    decided_nameless = store.decided_work_keys(settings.slug, without_isbn=True)
    found = store.latest_discoveries(settings.slug)
    # Ein Hörbuch trägt nie die ISBN des Buchs: gefragt wird nach dem Werk.
    audio_siblings = store.work_siblings(
        o.isbn for o in found if o.isbn and o.medium is Medium.AUDIOBOOK)
    # Die Seitenzahl gehört der ISBN: was beam nennt, gilt auch für denselben
    # Fund bei OverDrive (ADR 34).
    found = store.with_known_pages(found)
    # Das Urteil rechnet der Code aus dem Steckbrief (ADR 33, #48): ein Zugriff
    # für den ganzen Stapel, nicht einer je Zeile.
    judge = load_judge(store, settings.slug)
    portraits = judge.portraits(store, [subject_of(o) for o in found]) if judge else {}
    # Was sie nicht mag, kommt nicht in den Stapel (#91): nach Autor:in, nach
    # den BISAC-Codes des Verlags, sonst nach dem Code des Steckbriefs.
    profile = store.reading_profile(settings.slug)
    bisac = store.bisac_codes(o.isbn for o in found if o.isbn)
    # Einmal fuer den ganzen Stapel: Titel -> guenstigster bekannter Preis.
    # Der Buendelvorteil braucht die Preise *anderer* Buecher (ADR 24).
    # Eine Stelle rechnet den Buendelvorteil aus — dieselbe, die der
    # Tagesbericht benutzt (ADR 24).
    find_advantage = advantage_finder(store, settings)
    # Einmal fuer die ganze Seite: der Ordner der Titelbilder wird sonst je
    # Zeile neu aufgeloest.
    covers = CoverStore(paths.covers_dir())
    language_of = language_finder(store)
    ai_author_names = ai_authors(store)
    mid_series = mid_series_finder(store, settings.slug)

    items: list[Suggestion] = []
    # Je Grund die *Bücher*, nicht die Funde: dasselbe Buch bei zwei Quellen
    # ist eine Kurzgeschichte, nicht zwei — und ein Buch, das eine andere
    # Quelle zeigt, ist gar nicht ausgeblendet.
    hidden: dict[str, set[str]] = {
        why: set()
        for why in ("junk", "priced", "weak", "language", "ai", "short", "series", "disliked")
    }
    now = datetime.now()
    # Einmal für den ganzen Stapel: je Fund gelesen, kosteten die Einstellungen
    # die Hälfte der Ladezeit (29.10.2026).
    kinds = source_kinds(settings)
    library_sources = {name for name, kind in kinds.items() if kind == "library"}
    for observation in found:
        if (observation.source, observation.source_item_id) in decided_items:
            continue
        if observation.isbn and observation.isbn in decided_isbns:
            continue
        own_key = work_key(observation.author, observation.title)
        if own_key in decided_nameless:
            continue
        if observation.medium is Medium.AUDIOBOOK and (
            own_key in decided_keys
            or audio_siblings.get(observation.isbn or "", set()) & decided_isbns
        ):
            continue
        if is_junk(observation):
            hidden["junk"].add(subject_of(observation))
            continue
        # Wie eine Sammelausgabe eine Frage der Form, nicht des Geschmacks (#73).
        if is_short_story(observation, portraits.get(subject_of(observation))):
            hidden["short"].add(subject_of(observation))
            continue
        # Vor der Preisregel und vor dem Urteil: ein Fund in fremder Sprache
        # ist kein Kandidat, gleich was er kostet oder wie er bewertet wurde.
        if is_foreign(observation, settings, language_of):
            hidden["language"].add(subject_of(observation))
            continue
        # Aus demselben Grund und an derselben Stelle: wer seine Texte von
        # einer Maschine schreiben laesst, ist kein Kandidat (#31).
        if is_ai_authored(observation, ai_author_names):
            hidden["ai"].add(subject_of(observation))
            continue
        portrait = portraits.get(subject_of(observation))
        codes = book_codes(bisac.get(observation.isbn or "", ()),
                           portrait.genre_code if portrait else None)
        if excluded_by(profile, observation, codes):
            hidden["disliked"].add(subject_of(observation))
            continue
        # Nicht mitten in einer Reihe anfangen — dieselbe Regel wie im Lauf.
        if mid_series(observation):
            hidden["series"].add(subject_of(observation))
            continue
        # Dieselbe Regel wie im Digest, aus einer Stelle: was dich nie
        # erreichen würde, ist keine Aufgabe. Und was hier nicht steht, kostet
        # weder eine Anfrage für den Klappentext noch ein Urteil.
        advantage = find_advantage(observation)
        observation = _fresh(observation, library_sources, now)
        if not worth_announcing(observation, settings, bundle_advantage=advantage):
            hidden["priced"].add(subject_of(observation))
            continue
        # Dieselbe Schwelle wie im Digest: was das Tor zurückhält, ist keine
        # Aufgabe. Ein Fund **ohne** Urteil bleibt — "noch nicht beurteilt" ist
        # etwas anderes als "passt nicht".
        subject = subject_of(observation)
        verdict = judge.verdict(portraits.get(subject), observation.isbn) if judge else None
        if verdict is not None and verdict.withholds(judge.threshold):
            hidden["weak"].add(subject_of(observation))
            continue
        if reason and not _has_reason(observation, reason, kinds):
            continue
        items.append(
            _suggestion(observation, settings, verdict, advantage, covers,
                       described=subject in portraits, kinds=kinds)
        )

    items = _one_per_work(store, settings, items, language_of)
    # Jedes Feld zählt, was nach der Wahl im anderen übrig bleibt; ob es etwas
    # zu wählen gibt, entscheidet der ganze Stapel — sonst verschwände das
    # Feld, sobald das andere gewählt ist.
    by_medium = tuple(
        (value, name, sum(item.exists_as(Medium(value), place) for item in items))
        for value, name, _ in medium_choices(items)
    )
    by_place = tuple(
        (value, name, sum(item.exists_as(medium, value) for item in items))
        for value, name in PLACES
    ) if place or len({where for item in items for where, _ in item.offers}) > 1 else ()
    items = [item for item in items if item.exists_as(medium, place)]
    named = store.series_of(item.isbn for item in items if item.isbn)
    maybe = series_watch.maybe_volumes(store, settings.slug)
    items = [
        replace(item, series=named.get(item.isbn or ""),
                maybe_series=maybe.get(author_key(item.author or ""))
                if item.isbn and item.isbn not in named else None)
        for item in items
    ]
    # Die Bände der Sammelausgaben, mit einem Titelindex für alle (ADR 38).
    if any(item.is_bundle for item in items):
        index = store.title_index(settings.slug)
        books = store.books_with_relations(settings.slug)
        items = [
            replace(item, contains=contained_view(store, settings.slug, item.isbn, item.title,
                                                  item.author, index=index, books=books))
            if item.is_bundle else item
            for item in items
        ]

    # Sortiert wird **vor** dem Abschneiden: sonst zeigte die Seite die
    # ersten fuenfzig einer zufaelligen Reihe, nur huebsch geordnet.
    # Voreingestellt steht das Beste oben und Unbewertetes am Ende — es ist
    # keine Empfehlung, sondern eine offene Frage (#37).
    ordered = sorting.apply(sorting.SUGGESTIONS, items, sort)
    unseen = [item for item in ordered if item.key not in skip]

    shown = {_subject_of_item(item) for item in items}
    counts = {why: len(books - shown) for why, books in hidden.items()}
    return Pile(
        items=tuple(unseen[:limit]),
        total=len(items),
        rest=max(len(unseen) - limit, 0),
        hidden_junk=counts["junk"],
        hidden_priced=counts["priced"],
        hidden_weak=counts["weak"],
        hidden_language=counts["language"],
        hidden_ai=counts["ai"],
        hidden_short=counts["short"],
        hidden_series=counts["series"],
        hidden_disliked=counts["disliked"],
        threshold=judge.threshold if judge else 3,
        # Nur, wenn es wirklich kein Profil gibt: ein unlesbares Vokabular ist
        # etwas anderes, und "erst die Erstaufnahme machen" wäre dann falsch.
        medium_choices=by_medium,
        place_choices=by_place,
        no_profile=judge is None and store.reading_profile(settings.slug) is None,
    )


def decide(
    store: Store,
    settings: Settings,
    keys: list[str],
    kind: str,
    *,
    now: datetime,
    media: Sequence[Medium] | None = None,
) -> int:
    """Eine Entscheidung auf mehrere Funde anwenden.

    ``media`` ist die Antwort auf „Was hast du davon?" bei *Hab ich*; ohne sie
    ist gemeint, was der Fund ist (ADR 46).

    Jeder Fund wird zu einem Buch — gegen vorhandene Bücher geprüft, bevor ein
    neues entsteht (ADR 18) — und bekommt die Beziehung. Die Verknüpfung zur
    Quelle wird mitgeschrieben, damit derselbe Fund beim nächsten Lauf nicht
    wieder im Stapel steht.
    """
    # Zuerst die Art, dann irgendetwas anlegen: `put_relation` prueft sie auch,
    # aber erst nachdem `find_or_create_book` die Zeile geschrieben hat — eine
    # unbekannte Art hinterliess so ein Buch ohne jede Beziehung, und das
    # leitete den Fund von seiner eigenen Seite weg.
    if kind not in RELATION_KINDS:
        raise ValueError(f"unbekannte Beziehung {kind!r}")

    wanted = set(keys)
    if not wanted:
        return 0

    by_key = {
        f"{observation.source}:{observation.source_item_id}": observation
        for observation in store.latest_discoveries(settings.slug)
    }

    decided = 0
    for key in wanted:
        observation = by_key.get(key)
        if observation is None:
            continue
        audio = observation.medium is Medium.AUDIOBOOK
        book = store.find_or_create_book(
            # Ein Hörbuch gibt dem Buch nie seine ISBN (ADR 46).
            isbn=None if audio else observation.isbn,
            title=observation.title,
            author=observation.author,
            series=observation.series,
            now=now,
        )
        if kind == str(RelationKind.OWNED):
            # Nie eine frühere, zurückgenommene Antwort (ADR 46).
            store.put_owned(settings.slug, book.id, media or (observation.medium,), now=now)
        else:
            store.put_relation(settings.slug, book.id, kind, now=now)
        if audio:
            # Eine Option des Buchs, nicht das Buch bei dieser Quelle.
            known = store.audiobook_links(book.id, observation.source)
            if observation.url:
                store.put_audiobooks(
                    book.id, observation.source,
                    (*(known.urls if known else ()), observation.url),
                    # Eine Entscheidung ist keine Suche: der nächste Lauf holt
                    # sie nach und findet die anderen Fassungen.
                    known.searched_at if known else datetime.min)
            if book.isbn is None:
                _keep_portrait(store, observation, book.id, now)
        else:
            store.put_book_source(
                book.id,
                observation.source,
                outcome="confirmed",
                url=observation.url,
                source_item_id=observation.source_item_id,
                resolved_at=now,
                reason="aus der Triage",
            )
        # Das Titelbild liegt schon auf der Platte — geholt wurde es fuer den
        # Stapel, und geholt wird hier nichts (ADR 3). Ohne diese Zeile verlor
        # ein Fund beim Uebergang zur Watchlist sein Bild: der Stapel rechnet
        # den Dateinamen aus der Adresse aus, die Watchlist-Zeile fragt die
        # `book`-Zeile — und die kannte ihn nicht.
        cover = _cover_file(observation)
        if cover and not book.cover_file:
            store.set_cover(book.id, cover)
        decided += 1
    return decided


def _stamp() -> str | None:
    """Unter welchem Fingerabdruck Steckbriefe gerade gelten."""
    try:
        return fingerprint(load_vocabulary())
    except VocabularyError:
        return None


def _keep_portrait(store: Store, observation: Observation, book_id: int, now: datetime) -> None:
    """Der Steckbrief hängt an der ISBN des Hörbuchs, und die bekommt das Buch
    nicht. Ohne Abschrift stünde es unbeurteilt da und kostete einen neuen."""
    stamp = _stamp()
    portrait = store.portrait(subject_of(observation), stamp) if stamp else None
    if portrait is not None:
        store.put_portrait(book_subject(book_id), portrait, now=now)


def _subject_of_item(item: Suggestion) -> str:
    """Dieselbe Identität wie `ratings.subject_of`, für eine fertige Zeile."""
    if item.isbn:
        return f"isbn:{item.isbn}"
    return f"item:{item.source}:{item.source_item_id}"
