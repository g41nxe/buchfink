"""Phase 1 configuration: ``settings.yaml`` and ``watchlist.yaml`` are the source
of truth (ADR 10). Anything missing or malformed fails loudly — a silently empty
watchlist looks exactly like "no deals today"."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import paths
from .models import Medium


class ConfigError(Exception):
    """Raised for a missing, unreadable, or structurally invalid config file."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Was der Betrieb braucht — der Inhalt von ``settings.yaml`` (#36).

    Drei Felder stehen hier, ohne aus der Datei zu kommen:
    ``reference_authors``, ``extended_authors`` und ``genre_categories``.
    :func:`configuration.load` fuellt sie aus der Datenbank, weil dort steht,
    was gilt (ADR 18). Die Datei nannte sie bis #36 ebenfalls — und das war der
    Schaden: wer sie dort aenderte, aenderte nichts, und man sah es den Feldern
    nicht an, weil sie neben `rating_budget` und `sources` standen.

    Was einmalig zur Erstbefuellung dient, steht in :class:`Seed`.
    """

    slug: str
    name: str
    strong_deal_max_cents: int = 500
    deal_max_cents: int = 1000
    min_discount_pct: int = 25
    #: Wie viele Urteile ein Lauf höchstens einholt (ADR 19, Ticket 20). Der
    #: erste Lauf mit einem Schlüssel trifft einen Rückstand von dreihundert
    #: Entdeckungen; der soll nicht am Stück abgefeuert werden. Was das Budget
    #: übrig lässt, gilt als unbewertet und wird gezeigt — und kommt nicht von
    #: selbst wieder: nachgeholt wird mit ``ebw rate`` oder dem Hammer-Knopf
    #: (#84). Ein normaler Lauf bleibt weit unter 40.
    rating_budget: int = 40
    #: Wie viele ISBNs ein Lauf hoechstens bei der DNB nachschlaegt. Die
    #: DNB dokumentiert keine zulaessige Anfragefrequenz — der Rueckstand
    #: wird deshalb ueber mehrere Laeufe abgearbeitet (Ticket 42).
    dnb_budget: int = 50
    #: Welches Modell die Steckbriefe anlegt. ``None`` heißt: das voreingestellte
    #: kleine.
    rating_model: str | None = None
    #: Wie viele Zeilen die Startseite je Spalte zeigt. Fünf Angebote und drei
    #: Entscheidungen: StoryGraph und BookWyrm ziehen bei fünf dieselbe Linie,
    #: und ein Stapel von drei Entscheidungen bleibt eine Aufgabe statt einer
    #: Liste. Einstellbar, weil das vom Bildschirm abhängt und nicht vom
    #: Werkzeug — der Rest hängt am Verweis darunter (Issue #5).
    home_offers: int = 5
    home_suggestions: int = 3
    #: Wie viele Vorschläge der Stapel zuerst zeigt; weitere lädt ein Knopf
    #: am Listenende nach, zehn zur Zeit (#115).
    suggestions_shown: int = 20
    #: Die Kadenz: alle wie viele Stunden ein Lauf fällig ist (#100). Der
    #: Hintergrunddienst prüft alle 15 Minuten gegen den Beginn des letzten
    #: fertigen Laufs (ADR 40); gemessen ab dem Beginn, damit der tägliche
    #: Lauf nicht um seine eigene Dauer nach hinten wandert. Die Leserin selbst
    #: hält sie nicht auf: ein Knopf läuft sofort.
    run_every_hours: int = 24
    #: Bei jedem Lauf durchgesehen. Aus der **Datenbank**, nicht aus der Datei
    #: (#36): ``settings.yaml`` nennt keine Autor:innen, ``seed.yaml`` nur die
    #: zur Erstbefuellung.
    reference_authors: list[str] = field(default_factory=list)
    #: Einmal die Woche — der lange Schwanz, wo ein versaeumter Tag nichts
    #: kostet. Ebenfalls aus der Datenbank.
    extended_authors: list[str] = field(default_factory=list)
    #: Monday is 0. The day the extended list is swept on.
    extended_sweep_weekday: int = 6
    #: Ebenfalls aus der Datenbank (#36).
    genre_categories: list[str] = field(default_factory=list)
    #: In welchen Sprachen ein Fund in Frage kommt, als Code der DNB (ISO
    #: 639-2: ``ger``, ``eng``, ``fre``). Ein Fund, den die DNB ausdruecklich
    #: in einer anderen Sprache fuehrt, kommt nicht in den Stapel und kostet
    #: kein Urteil (#10). Watchlist-Titel sind ausgenommen.
    languages: tuple[str, ...] = ("ger",)
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Appended to the outgoing User-Agent so a site operator can reach you.
    #: Opt-in — nothing personal is sent unless you put it here yourself.
    contact: str | None = None
    #: Wo Buchfink von außen erreichbar ist, etwa ``http://192.168.178.20:8437``
    #: — für den Link in einer Benachrichtigung (#98). Ohne: kein Link.
    public_url: str | None = None

    def authors_to_sweep(self, include_extended: bool) -> list[str]:
        if not include_extended:
            return list(self.reference_authors)
        extra = [a for a in self.extended_authors if a not in self.reference_authors]
        return [*self.reference_authors, *extra]


@dataclass(frozen=True, slots=True)
class Seed:
    """Das Saatgut — der Inhalt von ``seed.yaml`` (#36).

    Was hier steht, gilt **einmal**: :func:`seed.sow` traegt es in die
    Datenbank, und von da an ist die Datenbank die Wahrheit (ADR 18). Wer die
    Datei danach aendert, aendert nichts — deshalb liegt sie getrennt von den
    Einstellungen und heisst, was sie ist.

    Genau das war der Schaden, um den es in #36 ging: dieselben Felder standen
    in ``profile.yaml`` neben `rating_budget` und `sources` und sahen aus, als
    wuerden sie gelesen.
    """

    reference_authors: list[str] = field(default_factory=list)
    extended_authors: list[str] = field(default_factory=list)
    genre_categories: list[str] = field(default_factory=list)
    #: Buecher, die gefallen haben. Rohstoff fuer das Urteil darueber, ob ein
    #: *gefundener* Titel zur Leserin passt und nicht bloss zu ihrem Regal
    #: (ADR 13) — sie werden beim Import zu Beziehungen.
    liked_books: list[str] = field(default_factory=list)
    #: Die Gegenprobe. Ein Profil, das nur aus Zustimmung gebaut ist, weiss
    #: nicht, wo seine Grenze verlaeuft — am wertvollsten ist hier ein Buch,
    #: das auf dem Papier gepasst haette (ADR 17).
    disliked_books: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not any(
            (
                self.reference_authors,
                self.extended_authors,
                self.genre_categories,
                self.liked_books,
                self.disliked_books,
            )
        )


def load_seed(path: Path | None = None) -> Seed:
    """Das Saatgut, wenn es eines gibt.

    Eine fehlende Datei ist kein Fehler: nach dem Import braucht niemand sie
    mehr, und wer sie wegraeumt, hat recht. Ein *leerer* Import meldet sich
    ohnehin selbst (``NotSeeded``).
    """
    target = path or paths.seed_path()
    if not target.exists():
        return Seed()
    data = _load_yaml(target, "seed.yaml")
    if not isinstance(data, dict):
        raise ConfigError(f"seed.yaml at {target} must be a mapping")
    what = "seed.yaml"
    core_authors, extended_authors = _reference_authors(data, what)
    return Seed(
        reference_authors=core_authors,
        extended_authors=extended_authors,
        genre_categories=_str_list(data, "genre_categories", what),
        liked_books=_str_list(data, "liked_books", what),
        disliked_books=_str_list(data, "disliked_books", what),
    )


@dataclass(frozen=True, slots=True)
class WatchlistEntry:
    title: str
    author: str | None = None
    #: Die ISBN des Buches, sofern eine bekannt ist. Sie entsteht **aus** einer
    #: gelungenen Zuordnung und kann eine offene deshalb nicht lösen — gemessen:
    #: die vier Watchlist-Bücher mit ISBN sind genau die vier aufgelösten. Ihr
    #: Nutzen ist der Widerspruch: eine andere ISBN heißt anderes Buch.
    isbn: str | None = None
    check_library: bool = True
    check_shop: bool = True
    active: bool = True
    notes: str | None = None
    #: Nur dieses Medium prüfen — ``None`` heißt beide. Gesetzt, wo sie das
    #: andere schon hat (ADR 46).
    medium: Medium | None = None
    resolved_links: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Phase 1 identity. Phase 2 replaces this with a database id (ADR 5)."""
        return f"{self.title}|{self.author or ''}".casefold()


@dataclass(frozen=True, slots=True)
class OwnedBook:
    """Eine Zeile aus ``owned.yaml``.

    ``hinweis`` bittet um Gegenprüfung der *Identifikation* ("heißt der Band im
    Handel wirklich so?"). ``stars`` und ``why``, die ältere Dateien noch
    tragen, werden nicht mehr gelesen (#52): es waren Maschinenurteile aus dem
    Gespräch gegen das alte Prosa-Profil.
    """

    title: str
    author: str | None = None
    note: str | None = None
    #: ``["audiobook"]`` oder beide — leer heißt Buch (ADR 46). Nur im Export.
    media: tuple[str, ...] = ()
    #: Was sie zum anderen Medium gesagt hat. Nur im Export.
    other: str | None = None


def _load_yaml(path: Path, what: str) -> Any:
    if not path.exists():
        raise ConfigError(f"{what} not found at {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{what} at {path} is not valid YAML: {exc}") from exc
    if data is None:
        raise ConfigError(f"{what} at {path} is empty")
    return data


def _require(mapping: dict[str, Any], key: str, what: str) -> Any:
    if key not in mapping or mapping[key] in (None, ""):
        raise ConfigError(f"{what} is missing the required field {key!r}")
    return mapping[key]


def _str_list(mapping: dict[str, Any], key: str, what: str) -> list[str]:
    value = mapping.get(key) or []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{what}: {key!r} must be a list of strings")
    return value


def _languages(mapping: dict[str, Any], what: str) -> tuple[str, ...]:
    """Sprachcodes, wie die DNB sie liefert — und nur die.

    Streng, weil ein falscher Code still wirkt: ``de`` statt ``ger`` hiesse,
    dass die DNB *jeden* deutschen Fund als fremd meldet, und der Stapel waere
    ohne Fehlermeldung leer.
    """
    value = mapping.get("languages", ["ger"])
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(code, str) and len(code) == 3 and code.isalpha()
                   and code.islower() for code in value)
    ):
        raise ConfigError(
            f"{what}: 'languages' must be a non-empty list of three-letter ISO 639-2 "
            f"codes as the DNB delivers them (ger, eng, fre …), got {value!r}"
        )
    return tuple(value)


def _web_address(data: dict, key: str, what: str) -> str | None:
    """Eine Adresse, unter der Buchfink von außen erreichbar ist (#98) — oder nichts.

    Für den Link in einer Benachrichtigung: `localhost` trägt auf dem Telefon
    nicht. Ein abschließender Schrägstrich fällt weg, damit `…/book/3` stimmt.
    """
    value = data.get(key)
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not value.startswith(("http://", "https://")):
        raise ConfigError(f"{what}: {key!r} must start with http:// or https://, got {value!r}")
    return value.rstrip("/")


def _positive_int(mapping: dict[str, Any], key: str, default: int, what: str) -> int:
    value = mapping.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{what}: {key!r} must be a positive integer, got {value!r}")
    return value


def _percentage(mapping: dict[str, Any], key: str, default: int, what: str) -> int:
    """A discount threshold. Zero is a real setting — "any drop in the band
    counts" — so it is allowed here, unlike for the price ceilings."""
    value = mapping.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 100:
        raise ConfigError(f"{what}: {key!r} must be a whole percentage from 0 to 99, got {value!r}")
    return value


def _reference_authors(data: dict[str, Any], what: str) -> tuple[list[str], list[str]]:
    """``reference_authors`` is either a plain list or a core/extended split::

        reference_authors:
          core: [...]       # every Run
          extended: [...]   # once a week
    """
    raw = data.get("reference_authors")
    if raw is None or isinstance(raw, list):
        return _str_list(data, "reference_authors", what), []
    if not isinstance(raw, dict):
        raise ConfigError(
            f"{what}: 'reference_authors' must be a list, or a mapping of core/extended"
        )
    unknown = set(raw) - {"core", "extended"}
    if unknown:
        raise ConfigError(
            f"{what}: 'reference_authors' has unknown key(s) {sorted(unknown)} "
            "— expected 'core' and/or 'extended'"
        )
    return (
        _str_list(raw, "core", f"{what}: reference_authors"),
        _str_list(raw, "extended", f"{what}: reference_authors"),
    )


#: Was die Leserin in der Oberfläche einstellt (#104). Steht ein Wert in der
#: Datenbank, gilt er; sonst der aus ``settings.yaml``, sonst die Voreinstellung.
#: Quellen, Sprachen und Kontakt bleiben in der Datei: das ist Betrieb.
EDITABLE: tuple[str, ...] = (
    "run_every_hours", "home_offers", "home_suggestions", "suggestions_shown",
    "strong_deal_max_cents", "deal_max_cents", "min_discount_pct", "rating_budget",
    "dnb_budget", "public_url", "languages",
)


def _saved(slug: str) -> dict:
    """Die gespeicherten Einstellungen, ohne den Store zu bauen.

    Direkt über `sqlite3` und nur lesend: `load_settings` läuft bei jeder
    Anfrage, und ein `Store` prüfte dabei jedes Mal das Schema. Gibt es die
    Datei oder die Tabelle noch nicht, ist eben nichts gespeichert.
    """
    import json
    import sqlite3

    db = paths.db_path()
    if not db.is_file():
        return {}
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as connection:
            rows = connection.execute(
                "SELECT key, value FROM setting WHERE profile_slug = ?", (slug,)
            ).fetchall()
    except sqlite3.Error:
        return {}
    return {key: json.loads(value) for key, value in rows if key in EDITABLE}


def load_settings(path: Path | None = None) -> Settings:
    """Was der Betrieb braucht, aus ``settings.yaml`` (#36) — und darüber, was die
    Leserin in der Oberfläche geändert hat (#104).

    Autor:innen, Themen und Buchlisten stehen hier **nicht**: was davon gilt,
    steht in der Datenbank, und was einmalig hineinging, in ``seed.yaml``.

    Die gespeicherten Werte kommen *vor* der Prüfung dazu: für sie gelten
    dieselben Regeln wie für die Datei. Mit ausdrücklichem ``path`` nur die
    Datei — so liest man eine Datei, nicht den Stand dieser Installation.
    """
    explicit = path is not None
    path = path or paths.settings_path()
    data = _load_yaml(path, "settings.yaml")
    if not isinstance(data, dict):
        raise ConfigError(f"settings.yaml at {path} must be a mapping")
    if not explicit and data.get("slug"):
        data = {**data, **_saved(str(data["slug"]))}

    what = "settings.yaml"
    _reject_seed_keys(data)
    weekday = data.get("extended_sweep_weekday", 6)
    if not isinstance(weekday, int) or isinstance(weekday, bool) or not 0 <= weekday <= 6:
        raise ConfigError(
            f"{what}: 'extended_sweep_weekday' must be 0 (Monday) to 6 (Sunday), got {weekday!r}"
        )

    settings = Settings(
        slug=str(_require(data, "slug", what)),
        name=str(_require(data, "name", what)),
        strong_deal_max_cents=_positive_int(data, "strong_deal_max_cents", 500, what),
        deal_max_cents=_positive_int(data, "deal_max_cents", 1000, what),
        min_discount_pct=_percentage(data, "min_discount_pct", 25, what),
        rating_budget=_positive_int(data, "rating_budget", 40, what),
        dnb_budget=_positive_int(data, "dnb_budget", 50, what),
        rating_model=str(data["rating_model"]) if data.get("rating_model") else None,
        home_offers=_positive_int(data, "home_offers", 5, what),
        home_suggestions=_positive_int(data, "home_suggestions", 3, what),
        suggestions_shown=_positive_int(data, "suggestions_shown", 20, what),
        run_every_hours=_positive_int(data, "run_every_hours", 24, what),
        extended_sweep_weekday=weekday,
        languages=_languages(data, what),
        sources=data.get("sources") or {},
        contact=str(data["contact"]) if data.get("contact") else None,
        public_url=_web_address(data, "public_url", what),
    )
    if settings.strong_deal_max_cents >= settings.deal_max_cents:
        raise ConfigError(
            "settings.yaml: strong_deal_max_cents must be below deal_max_cents "
            f"({settings.strong_deal_max_cents} >= {settings.deal_max_cents})"
        )
    if not isinstance(settings.sources, dict):
        raise ConfigError("settings.yaml: 'sources' must be a mapping of source name to options")
    _check_source_names(settings)
    return settings


#: Was in ``seed.yaml`` gehoert und frueher hier stand (#36).
_SEED_KEYS = (
    "reference_authors",
    "extended_authors",
    "genre_categories",
    "liked_books",
    "disliked_books",
)


def _reject_seed_keys(data: dict[str, Any]) -> None:
    """Ein Saatgut-Schluessel in den Einstellungen ist ein Fehler, kein Rest.

    Ihn zu uebergehen hiesse, genau den Zustand wiederherzustellen, den #36
    beendet hat: ein Feld, das dasteht, gelesen aussieht und nichts tut. Wer
    von Hand umzieht und eine Zeile vergisst, soll es beim naechsten Aufruf
    hoeren statt in einem Monat zu bemerken, dass eine Autor:in fehlt.
    """
    leftover = [name for name in _SEED_KEYS if name in data]
    if leftover:
        raise ConfigError(
            f"settings.yaml: {', '.join(leftover)} gehoert nach seed.yaml — "
            "was dort steht, gilt nur beim Import, und hier gilt es gar nicht"
        )


def _check_source_names(settings: Settings) -> None:
    """Zwei Quellen duerfen nicht gleich heissen (#14).

    Sonst stehen in der Zuordnung zwei Zeilen "Onleihe", und welche welche ist,
    steht nirgends — eine Falschaussage, die niemand bemerkt. Sie steckt in der
    Datei, nicht im Betrieb, also faellt sie beim Lesen auf und nicht erst,
    wenn ein Lauf etwas Falsches behauptet.

    Hier und nicht in der Registry: die Registry beantwortet Fragen zu *einer*
    Quelle, der Widerspruch entsteht zwischen zweien.
    """
    from .sources import registry

    seen: dict[str, str] = {}
    for name in settings.sources:
        label = registry.label(settings, name)
        if first := seen.get(label):
            raise ConfigError(
                f"settings.yaml: '{first}' und '{name}' heissen beide "
                f"\"{label}\" — gib einer von beiden ein eigenes 'name:'"
            )
        seen[label] = name


def load_dismissals(path: Path | None = None) -> dict[str, frozenset[str]]:
    """Suggestions the reader has permanently waved away, per Source::

        beam:
          - "1278797"

    The one config file that is genuinely optional — an absent file just means
    nothing has been dismissed yet.
    """
    path = path or paths.dismissed_path()
    if not path.exists():
        return {}

    data = _load_yaml(path, "dismissed.yaml")
    if not isinstance(data, dict):
        raise ConfigError(f"dismissed.yaml at {path} must map a source name to a list of ids")

    dismissals: dict[str, frozenset[str]] = {}
    for source, ids in data.items():
        if not isinstance(ids, list):
            raise ConfigError(f"dismissed.yaml: entries for {source!r} must be a list")
        dismissals[str(source)] = frozenset(str(item) for item in ids)
    return dismissals


def load_owned(path: Path | None = None) -> list[OwnedBook]:
    """Bücher im Besitz — ``owned.yaml`` (Ticket 21).

    Ein Eintrag nennt Titel und Autor:in. Die Sterne und Begründungen, die die
    Datei früher trug, sind Maschinenurteile gegen das alte Prosa-Profil und
    werden ignoriert, nicht abgelehnt (#52).

    Optional wie ``dismissed.yaml``: wer nichts einträgt, besitzt nichts, was
    das Werkzeug wissen müsste.
    """
    path = path or paths.owned_path()
    if not path.exists():
        return []

    data = _load_yaml(path, "owned.yaml")
    if not isinstance(data, list):
        raise ConfigError(f"owned.yaml at {path} must be a list of entries")

    owned: list[OwnedBook] = []
    for index, raw in enumerate(data, start=1):
        what = f"owned.yaml entry #{index}"
        if not isinstance(raw, dict):
            raise ConfigError(f"{what} must be a mapping")
        owned.append(
            OwnedBook(
                title=str(_require(raw, "title", what)).strip(),
                author=str(raw.get("author") or "").strip() or None,
                note=str(raw["hinweis"]).strip() if raw.get("hinweis") else None,
            )
        )
    return owned


def load_watchlist(path: Path | None = None) -> list[WatchlistEntry]:
    path = path or paths.watchlist_path()
    data = _load_yaml(path, "watchlist.yaml")
    if isinstance(data, dict):
        data = data.get("entries")
    if not isinstance(data, list):
        raise ConfigError(f"watchlist.yaml at {path} must be a list of entries")

    entries: list[WatchlistEntry] = []
    for index, raw in enumerate(data, start=1):
        what = f"watchlist.yaml entry #{index}"
        if not isinstance(raw, dict):
            raise ConfigError(f"{what} must be a mapping")
        links = raw.get("resolved_links") or {}
        if not isinstance(links, dict):
            raise ConfigError(f"{what}: 'resolved_links' must be a mapping of source to URL")
        # Blank-but-present fields are a common hand-editing slip; treating them
        # as absent keeps every consumer from having to re-check.
        author = str(raw.get("author") or "").strip() or None
        entries.append(
            WatchlistEntry(
                title=str(_require(raw, "title", what)).strip(),
                author=author,
                check_library=bool(raw.get("check_library", True)),
                check_shop=bool(raw.get("check_shop", True)),
                active=bool(raw.get("active", True)),
                notes=str(raw["notes"]) if raw.get("notes") else None,
                resolved_links={str(k): str(v) for k, v in links.items()},
            )
        )

    seen: set[str] = set()
    for entry in entries:
        if entry.key in seen:
            raise ConfigError(
                f"watchlist.yaml has a duplicate entry: {entry.title} / {entry.author}"
            )
        seen.add(entry.key)
    return entries
