"""Alles, was über ein Buch bekannt ist, an einer Stelle (Ticket 07).

Diese Seite zahlt das Modell aus ADR 18 zum ersten Mal aus: dieselben Angaben
lagen vorher über vier Dateien verstreut, die einander nicht kannten —
*Cold Eternity* als Titel in ``owned.yaml``, als Produktnummer in
``dismissed.yaml``, und einmal als Zeile in ``watchlist.yaml``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from ..catalog import series_watch
from ..catalog.series_watch import SeriesView
from ..cleaning import is_truncated
from ..config import Settings
from ..deals import is_strong_deal
from ..evidence import gather as gather_evidence
from ..http import HttpClient, build_user_agent
from ..judging.facets import Reason
from ..judging.judge import load_judge
from ..judging.portrait import (
    Portrait,
    PortrayalUnavailable,
    Vocabulary,
    VocabularyError,
    fingerprint,
    load_vocabulary,
    worth_asking_again,
)
from ..judging.portrayer import build_portrayer
from ..judging.ratings import (
    BY_ONLEIHE_READERS,
    BY_READER,
    FOREIGN_ORIGINS,
    HUMAN_ORIGINS,
    LABELS,
    book_subject,
    subject_of,
)
from ..models import Availability, LinkOutcome, MatchReason, Medium
from ..reasons import is_library_list, medium_label, short_why, why_shown
from ..relations import (
    RELATION_KINDS,
    RelationKind,
    labelled_actions,
    media_answer,
    media_label,
    media_of,
)
from ..sources import build_sources, registry
from ..store import Store
from . import other_medium
from .comparison import Comparison, compare
from .spider import Spider, book_spiders, unknown_families
from .watchlist import AudiobookOffer, SourceState, audiobook_offers

#: Die Reihenfolge, in der Urteile auf der Seite stehen: was ein Mensch gesagt
#: hat, zuerst.
#: Zuletzt die fremden Stimmen: sie sind Auskunft ueber das Buch, nicht ueber
#: die Passung zum Profil (Ticket 54).
ORIGIN_ORDER: tuple[str, ...] = (BY_READER, BY_ONLEIHE_READERS)

#: Was die Leserin über ein Buch sagen kann, in der Reihenfolge, in der es auf
#: der Seite steht. Mehrere gelten gleichzeitig — das ist der Normalfall.
#:
#: Knopfwörter, nicht Zustandsnamen: hier stehen Knöpfe, und derselbe Knopf
#: heißt im Stapel und auf der Fundseite genauso (ADR 29 mit Nachtrag). Was
#: gerade gilt, sagt die Farbe des Knopfs, nicht sein Wort.
#: Vorn die drei, die es auch im Stapel gibt, in derselben Reihenfolge;
#: hinten die beiden Urteile nach dem Lesen. Sie beantworten eine andere
#: Frage — nicht "was tue ich damit?", sondern "wie war es?".
KINDS: tuple[tuple[str, str], ...] = labelled_actions(
    RelationKind.WATCHING,
    RelationKind.OWNED,
    RelationKind.DISMISSED,
    RelationKind.LIKED,
    RelationKind.DISLIKED,
)

#: Herkuenfte, deren Urteil an einer *Ausgabe* haengt statt am Buch der
#: Leserin: fremde Leserstimmen (Ticket 54). Das Urteil des Werkzeugs steht hier
#: nicht mehr — es wird aus dem Steckbrief gerechnet, nicht gespeichert (#48).
_AT_THE_FIND: frozenset[str] = FOREIGN_ORIGINS

#: Nur für den Vergleich zweier Zeitstempel, von denen einer fehlen darf.
_EPOCH = datetime.min

_AVAILABILITY = {
    Availability.AVAILABLE: "ausleihbar",
    Availability.UNAVAILABLE: "verliehen",
    Availability.UNKNOWN: "unklar",
}


def _details(row) -> dict:
    try:
        return json.loads(row.details or "{}")
    except (TypeError, ValueError):  # pragma: no cover - defekte Zeile
        return {}


@dataclass(frozen=True, slots=True)
class Relation:
    kind: str
    label: str
    active: bool
    note: str | None
    since: datetime | None

    @property
    def is_history(self) -> bool:
        """Abgelegt, aber nicht vergessen.

        Eine deaktivierte Beziehung ist selbst eine Auskunft — "beobachtet, bis
        du es gekauft hast" (ADR 18).
        """
        return not self.active


@dataclass(frozen=True, slots=True)
class Sighting:
    """Eine Zeile der Geschichte."""

    when: datetime | None
    #: Der Quellname — die **Identitaet**, nicht die Beschriftung. Beides war
    #: hier dasselbe Feld, solange es eine Bibliothek gab; mit zweien suchte
    #: die Onleihe-Kachel ihre Sichtung unter "Bibliothek" und fand die von
    #: OverDrive. Die Seite behauptete dann "verliehen" fuer einen Titel, den
    #: die Onleihe gar nicht fuehrt.
    name: str
    #: Die *Art* der Quelle, wie sie der Leserin gezeigt wird: "voebb" war nie
    #: ein Wort fuer sie (Ticket 14).
    source: str
    price: str | None
    availability: str | None
    #: Wie *diese* Quelle das Buch damals nannte — aber nur, wenn es von
    #: unserem Titel abweicht. Sonst wiederholte die Spalte in jeder Zeile
    #: dasselbe, und der eine interessante Fall ginge darin unter.
    other_title: str | None
    deal: bool
    #: Derselbe Betrag als Zahl. Der Text ist fuers Auge ("4,99 €"), die Zahl
    #: fuers Sortieren: die Kachel nennt den guenstigsten Shop (#33), und
    #: als Text waere "12,99 €" kleiner als "4,99 €".
    price_cents: int | None = None
    #: Wie viele vor der Leserin warten, und ab wann das Exemplar wieder da
    #: ist. Beides lag bisher ungenutzt in der Beobachtung (#34).
    reservation_count: int | None = None
    available_from: str | None = None
    #: „Hörbuch, gekürzt" — bei einem Buch nichts (ADR 46).
    audiobook: str | None = None

    @property
    def hold(self) -> str | None:
        """Was die Wartezeit sagt — oder nichts.

        Bei einem ausleihbaren Titel wartet niemand, und "0 Vormerkungen"
        waere eine Antwort auf eine Frage, die sich nicht stellt. Sonst zaehlt
        zuerst das Datum: "frei ab 12.10." sagt mehr als eine Zahl, denn
        danach richtet man sich. Erst wenn keines bekannt ist, sagt die Zahl
        wenigstens, wie lang die Schlange ist.
        """
        if self.availability == "ausleihbar":
            return None
        if self.available_from:
            return f"frei ab {self.available_from}"
        if self.reservation_count:
            single = self.reservation_count == 1
            return f"{self.reservation_count} Vormerkung{'' if single else 'en'}"
        return None


@dataclass(frozen=True, slots=True)
class Origin:
    """Was dieses Buch hereingebracht hat — in den Worten des Digests.

    Ein Watchlist-Titel braucht das nicht: warum er da ist, weiß die Leserin,
    sie hat ihn hingeschrieben. Eine Entdeckung ist der ganze Grund, aus dem
    die Frage überhaupt gestellt wird — und wer sie nicht über den Digest
    öffnet, bekam bisher keine Antwort darauf.
    """

    why: str
    short: str
    #: Autor:in oder Thema — dieselbe Farbtrennung wie in der Triage.
    author_driven: bool
    when: datetime | None
    #: Aus einer Liste der Bibliothek („Lucky Day"), nicht aus einem Thema.
    from_list: bool = False


@dataclass(frozen=True, slots=True)
class Judgement:
    """Ein gespeichertes Urteil über dieses Buch, mit der Angabe, wer es gefällt hat.

    Nur, was ein Mensch sagt: die eigenen Sterne der Leserin und der Durchschnitt
    fremder Leser:innen. Die Übereinstimmung mit dem Profil rechnet der Code und
    steht als ``FitView`` daneben (ADR 33).
    """

    origin: str
    label: str
    stars: float
    reason: str
    when: datetime | None
    #: Auf wie vielen Stimmen die Angabe ruht — nur bei fremden Urteilen.
    votes: int | None = None

    @property
    def is_human(self) -> bool:
        return self.origin in HUMAN_ORIGINS

    @property
    def is_foreign(self) -> bool:
        """Fremde Leserstimmen — weder das Werkzeug noch die Leserin.

        Sie sagen etwas ueber das *Buch*, nicht ueber die Passung zum Profil,
        und duerfen deshalb nicht neben einem Modellurteil stehen, als waeren
        sie dasselbe (Ticket 54).
        """
        return self.origin in FOREIGN_ORIGINS


#: Wie viele Zeilen die Tabelle "Beobachtungen" zeigt. Der Snapshot ist
#: anhaengend (ADR 5) und wird nie kuerzer — die Seite muss es sein.
HISTORY_ROWS = 5


def _series_label(series: str | None, index: str | None) -> str | None:
    """„Southern Reach · Band 2" — oder nur die Reihe, wenn niemand den Band
    kennt. Der Rückfall für Bücher ohne Zuordnung je ISBN; dieselbe Form wie
    `series.SeriesOf.label`."""
    if not series:
        return None
    return f"{series} · Band {index}" if index else series


@dataclass(frozen=True, slots=True)
class Category:
    """Was eine Quellen*art* ueber dieses Buch sagt (#33).

    Der Kopf zeigt je Art zuerst, wer das Buch fuehrt, und danach in **einer**
    Zeile, wer nachgesehen und nichts gefunden hat.

    ``best`` ist die Quelle, die die Frage beantwortet: bei Bibliotheken die
    ausleihbare, bei Shops die guenstigste. Kennt keine das Buch, ist sie
    ``None`` — dann gibt es keinen Namen zu nennen.

    ``sources`` bleibt vollstaendig, beste zuerst.
    """

    category: str
    best: SourceState | None
    sighting: Sighting | None
    sources: tuple[SourceState, ...]

    @property
    def library(self) -> bool:
        return self.category == "library"

    @property
    def found(self) -> tuple[SourceState, ...]:
        return tuple(state for state in self.sources if state.is_found)

    @property
    def missing(self) -> tuple[tuple[str, str], ...]:
        """Je Auskunft („nicht im Katalog", „unklar") die Quellen, die sie geben."""
        names: dict[str, list[str]] = {}
        for state in self.sources:
            if not state.is_found:
                names.setdefault(state.label, []).append(state.display)
        return tuple((label, ", ".join(who)) for label, who in names.items())


#: Der schlechteste Rang: diese Quelle hat nachgesehen und nichts gefunden.
#: Nur er heisst "kein Name zu nennen" — ein verliehenes Exemplar ist
#: gefunden, es ist nur gerade nicht da.
NOT_FOUND = 2


@dataclass(frozen=True, slots=True)
class TraitView:
    """Ein Merkmal, wie es auf der Seite steht."""

    name: str
    sentence: str
    evidence: str


@dataclass(frozen=True, slots=True)
class FamilyView:
    """Eine Merkmalsfamilie mit den Merkmalen, die das Buch aus ihr trägt."""

    name: str
    traits: tuple[TraitView, ...]


@dataclass(frozen=True, slots=True)
class PortraitView:
    """Der Steckbrief, nach Familien geordnet (#45).

    Nach Familien, weil die Leserin so gefragt wird: "brutal", "verstörend"
    und "schonungslos" unterscheidet sie nicht, und hier stehen sie unter
    "hart" beisammen.
    """

    known: bool
    families: tuple[FamilyView, ...] = ()
    #: Die Erzählmuster, unter ihrer Grundhandlung (#49).
    patterns: tuple[FamilyView, ...] = ()
    genre: str | None = None
    subgenre: str | None = None
    pitch: str | None = None
    #: Nur wenn das Modell das Buch unter einem anderen Namen kennt.
    original_title: str | None = None
    violations: tuple[str, ...] = ()


def _portrait_view(portrait: Portrait, vocabulary: Vocabulary, book) -> PortraitView:
    if not portrait.known:
        return PortraitView(known=False, violations=portrait.violations)
    families: dict[str, list[TraitView]] = {}
    patterns: dict[str, list[TraitView]] = {}
    for trait in portrait.traits:
        term = vocabulary.terms.get(trait.term)
        if term is None:  # pragma: no cover - ein Merkmal, das es nicht mehr gibt
            continue
        target = patterns if vocabulary.is_pattern(trait.term) else families
        target.setdefault(vocabulary.family_of(trait.term).name, []).append(
            TraitView(term.name, trait.sentence, trait.evidence)
        )
    original = portrait.original_title
    if original and original.strip().casefold() == (book.title or "").strip().casefold():
        original = None
    return PortraitView(
        known=True,
        families=tuple(FamilyView(name, tuple(traits)) for name, traits in families.items()),
        patterns=tuple(FamilyView(name, tuple(traits)) for name, traits in patterns.items()),
        genre=portrait.genre,
        subgenre=portrait.subgenre,
        pitch=portrait.pitch,
        original_title=original,
        violations=portrait.violations,
    )


@dataclass(frozen=True, slots=True)
class FitView:
    """Die Übereinstimmung mit dem Leseprofil, aus dem Code gerechnet (#46)."""

    stars: int
    #: Ganze Prozent; ordnet später die Liste.
    percent: int
    #: Gegen welche Fassung des Leseprofils gerechnet wurde.
    version: int
    reasons: tuple[Reason, ...]
    #: Das Buch über der Geschmacksform, Merkmale und Erzählmuster (#79).
    spiders: tuple[Spider, ...] = ()
    #: Wie viele Familien des Buchs die Form nicht kennt: sie zählen nicht.
    unknown: int = 0
    #: Überblick, Brücke und Wasserfall (26.09.2026).
    comparison: Comparison | None = None
    #: Knapp an der Schwelle des Stapels (#81).
    borderline: bool = False
    #: Was das Buch ist, in einem Satz — oben auf der Seite, vor allem Warum (#110).
    pitch: str | None = None
    #: Was eine gemochte Reihe zum Buch sagt, und ob sie die Sterne hebt (ADR 45).
    series_note: str | None = None
    lifted: bool = False

    @property
    def for_names(self) -> tuple[str, ...]:
        """Was für das Buch spricht, das Stärkste zuerst — für die Zeile „passt:“."""
        if self.comparison is None:
            return ()
        strongest = tuple(p.name for p in self.comparison.strongest if p.side == "for")
        return strongest + tuple(n for n in self.comparison.also_for if n not in strongest)

    @property
    def against_names(self) -> tuple[str, ...]:
        return self.comparison.against if self.comparison is not None else ()


#: So lang darf der Satz oben werden (#110): einer, nicht ein Absatz.
PITCH_CHARS = 180


def one_sentence(text: str | None, limit: int = PITCH_CHARS) -> str | None:
    """Der Pitch, auf höchstens ``limit`` Zeichen — an einer Wortgrenze, mit „…“."""
    if not text:
        return None
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:–—-")
    return cut + "…"


def _fit_view(
    store: Store, settings: Settings, portrait: Portrait, isbn: str | None = None
) -> FitView | None:
    """Ohne Profil in der Datenbank wird nicht geurteilt (ADR 33, Punkt 8).

    Über ``load_judge``, damit die Buchseite mit derselben Geschmacksform
    rechnet wie das Tor — gelernt aus Profil und bewerteten Büchern.
    """
    judge = load_judge(store, settings.slug)
    if judge is None:
        return None
    verdict = judge.verdict(portrait, isbn)
    if verdict is None or verdict.percent is None:
        return None
    spiders = (
        book_spiders(portrait, judge.form, judge.vocabulary, judge.weights)
        if judge.form is not None
        else ()
    )
    return FitView(
        stars=verdict.stars,
        percent=verdict.percent,
        version=judge.profile.version,
        reasons=verdict.reasons,
        spiders=tuple(s for s in spiders if s is not None),
        unknown=(
            unknown_families(portrait, judge.form, judge.vocabulary, judge.weights)
            if judge.form is not None
            else 0
        ),
        comparison=compare(portrait, judge),
        borderline=verdict.borderline,
        pitch=one_sentence(portrait.pitch),
        series_note=verdict.series_note,
        lifted=verdict.lifted,
    )


@dataclass(frozen=True, slots=True)
class Page:
    book_id: int
    title: str
    author: str | None
    series: str | None
    isbn: str | None
    cover_file: str | None
    relations: tuple[Relation, ...]
    sources: tuple[SourceState, ...]
    history: tuple[Sighting, ...]
    judgements: tuple[Judgement, ...]
    #: Warum dieser Fund überhaupt hereinkam — nur bei Entdeckungen (Ticket 22).
    origin: Origin | None
    #: An welcher Art Quelle geprüft wird — ``None`` heißt: an allen. Steht
    #: hier und nicht mehr in der Watchlist-Zeile: das ist eine Einstellung
    #: dieses Buchs, keine Handlung an der Liste (Ticket 48).
    restrict: str | None = None
    #: Ob das Buch überhaupt beobachtet wird — sonst gibt es nichts zu prüfen.
    watching: bool = False
    #: Der Klappentext, wie er an der ``book``-Zeile steht (Ticket 52).
    blurb: str | None = None
    #: Was die Leserin sich selbst zu dem Buch notiert hat.
    note: str | None = None
    #: Die jüngste Beobachtung je Quelle — daraus baut der Kopf seine Kacheln.
    latest: tuple[Sighting, ...] = ()
    #: Die Hörbücher dazu, freie zuerst (ADR 46).
    audiobooks: tuple[AudiobookOffer, ...] = ()
    #: In welchen Medien sie es hat — leer, wenn gar nicht (ADR 46).
    owned_media: tuple[Medium, ...] = ()
    #: Was sie zum anderen Medium gesagt hat: „Hörbuch: kein Interesse".
    other_answer: str | None = None
    #: Der Steckbrief, sobald es einen gibt (#45).
    portrait: PortraitView | None = None
    #: Ein „unbekannt“, das ohne Text entstand, und inzwischen liegt einer bei: der
    #: Knopf zum Anlegen steht dann wieder da (``worth_asking_again``).
    portrait_retry: bool = False
    #: Die Übereinstimmung mit dem Leseprofil, sobald es Profil und Steckbrief gibt.
    fit: FitView | None = None

    @property
    def price(self) -> str | None:
        """Der zuletzt gesehene Preis, gleich von welcher Quelle."""
        for sighting in self.latest:
            if sighting.price:
                return sighting.price
        return None

    @property
    def seen(self) -> datetime | None:
        return max((s.when for s in self.latest if s.when), default=None)

    @property
    def deal(self) -> bool:
        """Schnaeppchen — dieselbe Regel wie in den Listen."""
        return any(sighting.deal for sighting in self.latest)

    @property
    def borrowable(self) -> bool:
        return any(sighting.availability == "ausleihbar" for sighting in self.latest)

    def latest_at(self, name: str) -> Sighting | None:
        """Die juengste Sichtung dieser Quelle, oder ``None``.

        Gefragt wird nach dem Quellnamen. Nach der Beschriftung zu fragen war
        richtig, solange keine zwei Quellen dieselbe trugen — seit es zwei
        Bibliotheken gibt, beantwortete es die Frage einer anderen Quelle.
        """
        for sighting in self.latest:
            if sighting.name == name:
                return sighting
        return None

    @property
    def categories(self) -> tuple[Category, ...]:
        """Je Quellenart alle ihre Quellen, die beste zuerst (#33)."""
        categories = []
        for category in registry.CATEGORY_ORDER:
            sources = [state for state in self.sources if state.category == category]
            if not sources:
                continue
            sources.sort(key=lambda state: self._rank(category, state))
            best = sources[0]
            sighting = self.latest_at(best.name)
            if self._rank(category, best)[0] >= NOT_FOUND:
                # Keine Quelle dieser Art kennt das Buch: die Kachel sagt das,
                # ohne einen Namen zu nennen, den es nicht gibt. *Gefuehrt und
                # gerade verliehen* gehoert nicht hierher — das heisst warten,
                # nicht anderswo suchen.
                best, sighting = None, None
            categories.append(Category(category, best, sighting, tuple(sources)))
        return tuple(categories)

    def _rank(self, category: str, state: SourceState) -> tuple[int, int]:
        """Je kleiner, desto eher beantwortet diese Quelle die Frage der Art.

        Bibliothek: ausleihbar schlaegt alles, danach zaehlt ueberhaupt
        gefunden. Shop: der guenstigste Preis; ohne Preis ist der Fund nur ein
        Eintrag im Katalog und kommt dahinter.
        """
        sighting = self.latest_at(state.name)
        found = state.outcome in ("linked", "confirmed")
        if category == "library":
            if sighting and sighting.availability == "ausleihbar":
                return (0, 0)
            return (1 if found else NOT_FOUND, 0)
        if sighting and sighting.price_cents is not None:
            return (0, sighting.price_cents)
        return (1 if found else NOT_FOUND, 0)

    @property
    def my_stars(self) -> int | None:
        """Was die Leserin selbst vergeben hat — sonst ``None``.

        Ausdrücklich nicht ``0``: keine Bewertung und "passt überhaupt nicht"
        sind zwei verschiedene Auskünfte, und eine Reihe grauer Sterne würde
        die zweite behaupten, wo gar nichts gesagt wurde.
        """
        for judgement in self.judgements:
            if judgement.origin == BY_READER:
                return judgement.stars
        return None

    @property
    def asks_medium(self) -> bool:
        """Ob „Hab ich" nachfragt: nur, wo es ein Hörbuch gibt oder sie eins hat."""
        return bool(self.audiobooks) or Medium.AUDIOBOOK in self.owned_media

    @property
    def owned_answer(self) -> str:
        return media_answer(self.owned_media) if self.owned_media else ""

    @property
    def owned_label(self) -> str:
        return media_label(self.owned_media)

    @property
    def active_kinds(self) -> set[str]:
        return {row.kind for row in self.relations if row.active}

    @property
    def has_history(self) -> bool:
        return bool(self.history)

    @property
    def recent_history(self) -> tuple[Sighting, ...]:
        """Die letzten Sichtungen — mehr zeigt die Tabelle nicht.

        Ein Buch, das seit elf Laeufen dasselbe kostet, hatte elf Zeilen mit
        elfmal demselben Betrag, und alles darunter rutschte aus dem Bild. Was
        sich geaendert hat, steht ohnehin darueber in der Preisliste; hier geht
        es um den letzten Stand, nicht um ein Archiv.
        """
        return self.history[:HISTORY_ROWS]

    @property
    def hidden_history(self) -> int:
        """Wie viele aeltere Sichtungen die Tabelle nicht zeigt."""
        return max(0, len(self.history) - HISTORY_ROWS)

    @property
    def mismatch(self) -> tuple[SourceState, ...]:
        """Quellen, deren eigener Titel nicht nach demselben Buch klingt.

        Kein Urteil, nur ein Hinweis: der Vergleich ist absichtlich stumpf —
        er soll auffallen lassen, was ein Mensch nachsehen sollte, nicht selbst
        entscheiden (ADR 8).
        """
        mine = _words(self.title)
        odd = []
        for state in self.sources:
            if not state.matched_title:
                continue
            theirs = _words(state.matched_title)
            if mine and theirs and not (mine & theirs):
                odd.append(state)
        return tuple(odd)
    #: Die Reihe aus der Zuordnung je ISBN, mit dem Knopf zum Beobachten (#85).
    series_view: SeriesView | None = None
    #: Die Reihen derselben Autor:in — Vorschläge für die Zuordnung von Hand
    #: (ADR 45).
    series_choices: tuple[str, ...] = ()
    #: Was gerade gilt, zum Vorbelegen des Formulars.
    series_name: str | None = None
    series_volume: str | None = None


def _words(text: str) -> set[str]:
    return {word for word in text.casefold().split() if len(word) > 3}


def _price(cents: int | None) -> str | None:
    if cents is None:
        return None
    return f"{cents / 100:.2f} €".replace(".", ",")


def _origin(seen) -> Origin | None:
    """Die jüngste Sichtung, die keine Watchlist-Prüfung war.

    Ein Buch, das nur über die Watchlist beobachtet wird, hat keine solche
    Sichtung — und bekommt deshalb keine Zeile, ohne dass es dafür eine eigene
    Regel bräuchte. Die Formulierung kommt aus :mod:`ebook_watchlist.reasons`,
    damit Digest, Triage und diese Seite nicht dreimal dasselbe verschieden
    sagen (Ticket 14).
    """
    for observation in seen:
        if observation.match_reason in (MatchReason.WATCHLIST, MatchReason.OWNED):
            continue
        return Origin(
            why=why_shown(observation),
            short=short_why(observation),
            author_driven=observation.match_reason is MatchReason.PROFILE_AUTHOR,
            when=observation.observed_at,
            from_list=is_library_list(observation),
        )
    return None


def _judgements(
    store: Store, book, seen, *, isbn: str | None = None
) -> tuple[Judgement, ...]:
    """Alle Urteile, die zu diesem Buch gehören — an drei Sorten Schlüssel.

    Was ein Mensch gesagt hat, hängt am Buch. Das Tor schlüsselt dagegen am
    Fund, weil es dreihundert Funde bewertet, von denen die wenigsten je eine
    Buchzeile bekommen (ADR 18) — sein Urteil ist deshalb über die ISBN oder
    über die Produktnummern der Quellen zu finden, unter denen dieses Buch
    gesichtet wurde.

    ``book`` darf ``None`` sein: die Discovery-Seite zeigt einen Fund, zu dem
    es noch keine Buch-Zeile gibt. Dann bleibt genau das übrig, was am Fund
    hängt — das Urteil des Tors und fremde Leserstimmen zur ISBN.
    """
    of_book = book_subject(book.id) if book is not None else None
    subjects = {of_book} if of_book else set()
    if isbn := (book.isbn if book is not None else isbn):
        subjects.add(f"isbn:{isbn}")
    subjects.update(subject_of(observation) for observation in seen)

    rows = store.ratings_for(subjects)
    found: dict[str, object] = {}
    for (subject, origin), row in rows.items():
        # Am *Fund* darf hängen, was über eine Ausgabe spricht: das Urteil des
        # Tors und fremde Leserstimmen, die zu einer ISBN gehören. Was ein
        # Mensch gesagt hat, hängt dagegen am Buch — unter einem Fund-Schlüssel
        # gäbe es das nur, wenn jemand es dort hinschriebe (Ticket 54).
        if origin not in _AT_THE_FIND and subject != of_book:
            continue
        previous = found.get(origin)
        if previous is None or (row.rated_at or _EPOCH) > (previous.rated_at or _EPOCH):
            found[origin] = row

    return tuple(
        Judgement(
            origin=origin,
            label=LABELS[origin],
            stars=row.stars,
            reason=row.reason,
            when=row.rated_at,
            votes=row.votes,
        )
        for origin in ORIGIN_ORDER
        if (row := found.get(origin)) is not None
    )


def _latest_per_source(history: tuple[Sighting, ...]) -> tuple[Sighting, ...]:
    """Je Quelle die juengste Sichtung, in der Reihenfolge der Geschichte.

    Der Kopf zeigt je Quelle eine Kachel; welche Zeile dafuer gilt, ist die
    neueste — nicht die erste, die zufaellig oben steht.
    """
    newest: dict[str, Sighting] = {}
    for sighting in history:
        # Ein Hörbuch ist eine eigene Ausgabe mit eigener Karte (ADR 46).
        if sighting.audiobook:
            continue
        # Nach dem Namen, nicht nach der Beschriftung: zwei Bibliotheken tragen
        # dieselbe, und die eine verschwand still hinter der anderen.
        previous = newest.get(sighting.name)
        if previous is None or (sighting.when or datetime.min) > (previous.when or datetime.min):
            newest[sighting.name] = sighting
    return tuple(newest.values())


def build(store: Store, settings: Settings, book_id: int) -> Page | None:
    """Die Seite zu einem Buch, oder ``None``, wenn es das nicht gibt."""
    book = store.book(book_id)
    if book is None:
        return None

    known = {row.kind: row for row in store.relations_of(settings.slug, book_id)}
    relations = tuple(
        Relation(
            kind=kind,
            label=label,
            active=known[kind].active,
            note=_details(known[kind]).get("note"),
            since=known[kind].created_at,
        )
        for kind, label in KINDS
        if kind in known
    )

    sources = tuple(
        SourceState(
            name=link.source,
            outcome=_details(link).get("outcome", ""),
            url=link.url,
            matched_title=_details(link).get("matched_title"),
            matched_author=_details(link).get("matched_author"),
            reason=_details(link).get("reason", ""),
            category=registry.category(settings, link.source),
            display=registry.label(settings, link.source),
        )
        for link in store.book_sources(book_id)
    )

    seen = store.observations_for_book(settings.slug, book_id)
    history = tuple(
        Sighting(
            when=observation.observed_at,
            name=observation.source,
            source=registry.label(settings, observation.source),
            price=_price(observation.price_cents),
            price_cents=observation.price_cents,
            reservation_count=observation.reservation_count,
            available_from=observation.available_from,
            availability=_AVAILABILITY.get(observation.availability)
            if observation.availability
            else None,
            other_title=(
                observation.title if observation.title.strip() != book.title.strip() else None
            ),
            deal=is_strong_deal(observation.price_cents, settings),
            audiobook=medium_label(observation)
            if observation.medium is Medium.AUDIOBOOK else None,
        )
        for observation in seen
    )

    # Ein unlesbares Vokabular kostet nur den Steckbrief, nicht die Seite.
    portrait = None
    portrait_retry = False
    fit_view = None
    try:
        vocabulary = load_vocabulary()
    except VocabularyError:
        vocabulary = None
    if vocabulary is not None:
        stored = _stored_portrait(store, book, fingerprint(vocabulary))
        if stored is not None:
            portrait = _portrait_view(stored, vocabulary, book)
            fit_view = _fit_view(store, settings, stored, book.isbn)
            portrait_retry = worth_asking_again(stored, text_now=bool(book.blurb))

    series = series_watch.view(store, settings.slug, book.isbn)
    named = store.series_of([book.isbn]).get(book.isbn) if book.isbn else None
    return Page(
        book_id=book.id,
        title=book.title,
        author=book.author,
        series=series.label if series else _series_label(book.series, book.series_index),
        series_view=series,
        series_choices=tuple(store.series_names_by(book.author)),
        series_name=named.name if named else None,
        series_volume=named.volume if named else None,
        isbn=book.isbn,
        cover_file=book.cover_file,
        relations=relations,
        sources=sources,
        history=history,
        judgements=_judgements(store, book, seen),
        origin=_origin(seen),
        blurb=book.blurb,
        note=_details(known[str(RelationKind.WATCHING)]).get("note")
        if str(RelationKind.WATCHING) in known
        else None,
        # Wer den Titel nicht mehr führt, sagt auch nichts mehr über ihn.
        latest=tuple(
            sighting for sighting in _latest_per_source(history)
            if sighting.name not in {
                state.name for state in sources if state.outcome == LinkOutcome.NOT_FOUND}
        ),
        audiobooks=audiobook_offers(
            store.audiobooks_by_book(settings.slug, [book_id]).get(book_id, ()), settings),
        owned_media=media_of(known[str(RelationKind.OWNED)])
        if str(RelationKind.OWNED) in known and known[str(RelationKind.OWNED)].active
        else (),
        other_answer=other_medium.answer_label(known.get(str(RelationKind.OWNED))),
        restrict=_details(known[str(RelationKind.WATCHING)]).get("restrict")
        if str(RelationKind.WATCHING) in known
        else None,
        watching=str(RelationKind.WATCHING) in known
        and known[str(RelationKind.WATCHING)].active,
        portrait=portrait,
        portrait_retry=portrait_retry,
        fit=fit_view,
    )


def portrait_subject(book) -> str:
    """Woran der Steckbrief eines Buchs hängt.

    Die ISBN, wo es eine gibt — dieselbe Form wie beim Urteil des Tors, damit
    der Lauf später denselben Steckbrief wiederfindet, den die Buchseite
    angelegt hat. Sonst das Buch selbst.
    """
    return f"isbn:{book.isbn}" if book.isbn else book_subject(book.id)


def _stored_portrait(store: Store, book, vocabulary_fingerprint: str) -> Portrait | None:
    """Der Steckbrief dieses Buchs, unter der ISBN oder unter dem Buch.

    Ein Watchlist-Titel bekommt seine ISBN oft erst, wenn ein Lauf ihn
    auflöst. Der Steckbrief von vorher liegt dann am Buch und gilt weiter;
    ihn neu anzulegen kostete einen Aufruf für dasselbe Ergebnis.
    """
    found = store.portrait(portrait_subject(book), vocabulary_fingerprint)
    if found is None and book.isbn:
        found = store.portrait(book_subject(book.id), vocabulary_fingerprint)
    return found


def portray(
    store: Store, settings: Settings, book_id: int, *, now: datetime, again: bool = False,
    portrayer=None,
) -> str:
    """Den Steckbrief dieses Buchs anlegen, falls es noch keinen gibt (#45).

    Einmal je Buch: liegt schon einer mit passendem Fingerabdruck vor, wird
    nicht gefragt. Gespeichert wird erst bei Erfolg (ADR 7).

    ``again``: die Leserin hat ausdrücklich um einen neuen gebeten, weil der alte
    das Buch dünn beschreibt. Dann wird gefragt, auch wenn einer steht; der neue
    kommt dazu und gilt fortan, der alte bleibt in der Tabelle (ADR 5).

    Belege werden hier nicht geholt. Der Steckbrief soll ohne Vorgeschichte
    auskommen, wie bei der Erstaufnahme (#44); steht ein Klappentext am Buch,
    geht er mit.

    Zurück kommt der Grund, warum es nicht ging — leer heißt: der Steckbrief
    steht.

    ``portrayer``: der Lauf reicht seinen eigenen Weg zum Modell herein, damit
    er nicht ein zweites Mal gebaut wird (und Tests ihn ersetzen können).
    """
    book = store.book(book_id)
    if book is None:  # pragma: no cover - nur bei geloeschtem Buch
        return "Dieses Buch gibt es nicht mehr."
    try:
        vocabulary = load_vocabulary()
    except VocabularyError as exc:
        return str(exc)
    subject = portrait_subject(book)
    stored = _stored_portrait(store, book, fingerprint(vocabulary))
    if (
        stored is not None
        and not again
        and not worth_asking_again(stored, text_now=bool(book.blurb))
    ):
        return ""

    portrayer = portrayer or build_portrayer(settings.rating_model, vocabulary)
    if portrayer is None:
        return (
            "Kein Weg zum Modell: weder ein API-Schlüssel in der Umgebung "
            "noch eine angemeldete Claude-Code-Installation."
        )
    try:
        portrait = portrayer.portray(book.title, book.author, book.blurb)
    except PortrayalUnavailable as exc:
        return str(exc)
    store.put_portrait(subject, portrait, now=now)
    return ""


def set_relation(
    store: Store, settings: Settings, book_id: int, kind: str, *, active: bool, now: datetime,
    media: Sequence[Medium] = (Medium.BOOK,),
) -> None:
    """Eine Beziehung setzen oder stilllegen — nie löschen (ADR 18)."""
    if kind not in RELATION_KINDS:
        raise ValueError(f"unbekannte Beziehung {kind!r}")
    if kind == str(RelationKind.OWNED) and active:
        store.put_owned(settings.slug, book_id, media, now=now)
        return
    store.put_relation(settings.slug, book_id, kind, active=active, now=now)
    if kind == str(RelationKind.WATCHING) and active:
        from .watchlist import watch_again

        watch_again(store, settings.slug, book_id, now=now)


def price_points(history: tuple[Sighting, ...]) -> list[Sighting]:
    """Nur die Sichtungen, bei denen sich der Preis geändert hat.

    Eine Zeile je Lauf wäre nach einem Jahr eine Wand aus derselben Zahl. Was
    interessiert, ist die Änderung — und mit nur einem Punkt bleibt es eben
    ein Punkt, statt ein Diagramm zu behaupten.

    Ältestes zuerst, anders als die Tabelle darunter: eine Preisliste ist eine
    Entwicklung und liest sich von links nach rechts. Die Tabelle beantwortet
    dagegen "was war zuletzt".
    """
    seen: list[Sighting] = []
    last: str | None = None
    for sighting in reversed(history):
        if sighting.price is None or sighting.price == last:
            continue
        seen.append(sighting)
        last = sighting.price
    return seen




def evidence_sources(settings: Settings, store: Store) -> list:
    """Die eingeschalteten Quellen, mit Kontaktadresse wie im Rundgang."""
    client = HttpClient(user_agent=build_user_agent(settings.contact))
    return [s for s in build_sources(settings, client) if store.is_enabled(s.name)]


def portray_observation(
    store: Store,
    settings: Settings,
    observation,
    *,
    now: datetime,
    subject: str | None = None,
    blurb: str | None = None,
    with_evidence: bool = True,
    again: bool = False,
) -> str:
    """Zu einem Fund den Steckbrief anlegen — für die Fundseite (#48).

    ``again``: wie bei :func:`portray` — die Leserin hat um einen neuen gebeten.

    Einmal je Fund: liegt schon einer mit passendem Fingerabdruck vor, wird
    nicht gefragt. Gespeichert wird **erst bei Erfolg** (ADR 7). Vorher werden
    dieselben Belege geholt wie im Lauf (#17): Detailseite, Leseprobe,
    Schlagwörter — ein Steckbrief aus dem abgeschnittenen Kachel-Text bliebe
    für immer dünn.

    Zurück kommt der Grund, warum es nicht ging — leer heißt: der Steckbrief steht.
    """
    try:
        vocabulary = load_vocabulary()
    except VocabularyError as exc:
        return str(exc)
    subject = subject or subject_of(observation)
    stored = store.portrait(subject, fingerprint(vocabulary))
    # Ein Steckbrief, der steht, kostet nichts — auch ein „unbekannt“, das schon
    # mit der Leseprobe gefragt wurde. Ein „unbekannt“ ohne Text darf noch einmal,
    # sobald einer da ist, eins mit Text einmal mit der Probe (#76); ob es sie
    # gibt, weiß erst die Detailseite (unten).
    if stored is not None and not again and (stored.known or stored.with_sample):
        return ""
    portrayer = build_portrayer(settings.rating_model, vocabulary, settings)
    if portrayer is None:
        return (
            "Kein Weg zum Modell: weder ein API-Schlüssel in der Umgebung "
            "noch eine angemeldete Claude-Code-Installation."
        )
    if with_evidence:
        observation = gather_evidence(
            store, settings, [observation], evidence_sources(settings, store)
        )[0]
    thin = not observation.blurb or is_truncated(observation.blurb)
    if thin and blurb:
        observation = replace(observation, blurb=blurb)
    if (
        stored is not None
        and not again
        and not worth_asking_again(
            stored,
            text_now=bool(observation.blurb or observation.keywords),
            sample_now=bool(observation.sample_url),
        )
    ):
        return ""
    try:
        if stored is not None and not again and stored.with_text:
            # Mit demselben Text noch einmal zu fragen brächte dasselbe: gleich
            # die zweite Stufe.
            portrait = portrayer.with_sample(observation, stored)
            if portrait is stored:
                return ""
        else:
            portrait = portrayer.portray_find(observation)
    except PortrayalUnavailable as exc:
        # Das Tor scheitert nie zu (ADR 7): der Grund wird genannt, das Buch
        # bleibt sichtbar und unbeschrieben.
        return str(exc)
    store.put_portrait(subject, portrait, now=now)
    return ""


def set_stars(
    store: Store, settings: Settings, book_id: int, stars: int | None, *, now: datetime
) -> None:
    """Die eigenen Sterne der Leserin setzen oder zurücknehmen.

    Sie stehen unter ihrer eigenen Herkunft und damit neben dem Modellurteil,
    nicht darüber: keines überschreibt das andere (ADR 17, Ticket 21). Der
    Profilfassung wird mitgeschrieben, damit später nachvollziehbar bleibt, wovon
    hier die Rede war — verfallen tut ihr Urteil deswegen nicht.
    """
    # Ihre Sterne gelten dem Werk (ADR 36): an den anderen Ausgaben fallen
    # ältere weg, damit dort dieselben gelten — nicht ein zweites Urteil daneben.
    own = book_subject(book_id)
    for other in store.work_book_subjects(own) - {own}:
        store.drop_rating(other, BY_READER)
    if stars is None:
        store.drop_rating(own, BY_READER)
        return
    if not 0 <= stars <= 5:
        raise ValueError(f"Sterne müssen zwischen 0 und 5 liegen, nicht {stars}")
    # Festgehalten wird, gegen welche Fassung des Profils sie das sagte, damit
    # später nachvollziehbar bleibt, wovon die Rede war. Verfallen tut ihr
    # Urteil deswegen nicht. Ohne Profil: 0, unter keiner bekannten Fassung.
    profile = store.reading_profile(settings.slug)
    version = profile.version if profile is not None else 0
    store.put_rating(
        book_subject(book_id),
        stars=stars,
        confidence="belegt",
        reason="",
        profile_version=version,
        now=now,
        origin=BY_READER,
    )
