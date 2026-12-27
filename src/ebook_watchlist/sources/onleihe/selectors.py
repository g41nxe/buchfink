"""Every Onleihe-specific string in one place (ADR 7).

When the Onleihe redesigns, this module is the whole diff. Nothing else in the
codebase may hard-code a selector or a German label for this Source.

Sourced from ``docs/research/voebb-search-interface.md``.
"""

from __future__ import annotations

BASE = "https://voebb.onleihe.de/berlin/frontend/"

SEARCH_PATH = "search,0-0-0-0-0-0-0-0-0-0-0.html"
#: Paged results. ``{page}`` is a 0-based index (0 = page 1).
SEARCH_PAGE_PATH = "search,0-0-0-700-0-0-{page}-1000-0-0-0.html"

#: The form declares POST but honours GET, which keeps pagination stateless.
SEARCH_PARAMS = {
    "cmdId": "703",  # "new search"
    "sK": "1000",  # search-context key, echoed into pagination URLs
    "pMediaType": "-1",  # all media; we filter client-side
}

# --- results page ---------------------------------------------------------

CARD = '[test-id="mediaCard"]'
CARD_TITLE = '[test-id="cardTitle"]'
CARD_SUBTITLE = '[test-id="cardSubTitle"]'
CARD_AUTHOR = '[test-id="cardAuthor"]'
CARD_DETAIL_LINK = 'a[test-id="mediaInfoLink"]'
#: Die Verfügbarkeit auf der Karte, und bei einer verliehenen die Marke
#: „Voraussichtlich verfügbar ab:" davor (#74).
CARD_AVAILABILITY_LABEL = '[test-id="cardLabelAvailability"]'
CARD_AVAILABILITY = '[test-id="cardAvailability"]'
#: Cards carry several ``ic_*`` icons (rating stars among them), so the medium
#: is picked by name rather than by position.
CARD_MEDIUM_ICON = 'svg[test-id^="ic_"]'
#: Friendly names for ``settings.yaml``, mapped to the icon the markup uses.
MEDIUM_BY_NAME = {
    "ebook": "ic_ebook",
    "hoerbuch": "ic_eaudio",
    "hörbuch": "ic_eaudio",
    "hoerspiel": "ic_ehoerspiel",
    "epaper": "ic_epaper",
    "emagazine": "ic_emagazine",
    "evideo": "ic_evideo",
    "elearning": "ic_elearning",
}
MEDIUM_ICONS = frozenset(MEDIUM_BY_NAME.values())
#: Welche davon ein Hörbuch sind (ADR 46).
AUDIO_ICONS = frozenset({"ic_eaudio", "ic_ehoerspiel"})

#: The Onleihe lists the ebook and the audiobook of a novel as two separate
#: titles with the same title and author. Without a preference the matcher
#: cannot tell them apart and every such entry would need a human — so a
#: watchlist means ebooks unless it says otherwise.
DEFAULT_MEDIA: tuple[str, ...] = ("ic_ebook",)
#: Das Vorschaubild der Trefferkarte — klein ("tn…s.jpg"), aber fuer die
#: Auswahl bei einer offenen Zuordnung genug (Ticket 41).
CARD_COVER = "img[src]"
CARD_ABSTRACT = '[test-id="cardAbstract"]'
CARD_AVAILABILITY = '[test-id="cardAvailability"]'
CARD_AVAILABILITY_LABEL = '[test-id="cardLabelAvailability"]'

# --- detail page ----------------------------------------------------------

EXEMPLAR_COUNT = ".exemplar-count"
AVAILABILITY_COUNT = ".availability-count"
RESERVATION_COUNT = ".reservation-count"
#: Ein Titel, den die Bibliothek nicht mehr führt: keine 404, sondern eine Seite
#: ohne Titel, auf der nur dieser Satz steht (27.12.2026).
DETAIL_NOTICE = '[role="alert"]'
GONE_MARKER = "Medium ist nicht verfügbar"
DETAIL_TITLE = '[test-id="cardTitle"]'
DETAIL_SUBTITLE = "h4.headline.subtitle"
#: Das Titelbild. Die Onleihe liefert eins — die abgelegten Beispielseiten
#: zeigten keines, weil sie aus der Zeit vor einem Umbau der Seite stammen.
#: Bis dahin bekam ein Buch, das es nur in der Bibliothek gibt, nie ein Bild.
DETAIL_COVER = "img.img-thumbnail[src]"
#: Was die Leserschaft der Bibliothek sagt. Der Durchschnitt steht nur als
#: Sternbild — gefuellte Sterne zaehlen; die Suchkarte nennt ihn genauer
#: (``cardAverageVote``), aber die sehen wir nur bei der Zuordnung.
DETAIL_RATING = '[test-id="rating"]'
DETAIL_RATING_STAR = ".ic_star"
DETAIL_RATING_FILLED = ".ic_star.active"
#: Die Anzahl steht in einer eigenen Beschreibungsliste, nicht in den
#: ``horizontalDescription``-Zeilen wie Autor:in und Reihe.
DETAIL_VOTES = "dt.user-vote"
#: Der Klappentext. Der Reiter darueber heisst ``#tabContent_1_`` — eine
#: Position, kein Name, und er traegt ausserdem die Biografie der Autorin: 1755
#: Zeichen statt 1372 in der abgelegten Beispielseite. Die Beschreibungsliste
#: darunter trennt beides sauber, und die Beschriftung "Inhalt:" bleibt im
#: ``dt`` zurueck, wo sie niemanden stoert.
DETAIL_ABSTRACT = "dt.abstract"
#: Bibliographic rows are ``<b>LABEL:</b><span>VALUE</span>`` pairs.
DESCRIPTION_ROW = "p.horizontalDescription"

# --- German literals ------------------------------------------------------

HITS_MARKER = "Titeltreffer"
NO_HITS_MARKER = "keine Titeltreffer"
SESSION_EXPIRED_MARKER = "Ihre Sitzung ist abgelaufen"
LABEL_AVAILABLE_FROM = "Voraussichtlich verfügbar ab:"
LABEL_AUTHOR = "Autor*in:"
LABEL_YEAR = "Jahr:"
LABEL_SERIES = "Reihe:"
LABEL_ISBN = "ISBN:"
LABEL_PAGES = "Umfang:"
#: „eBook EPUB (Adobe DRM)", bei einem Hörbuch „eAudio Stream".
LABEL_FORMAT = "Format:"
AUDIO_FORMAT_PREFIX = "eaudio"
#: Die Kategorien eines Titels: eine flache Liste von Links, kein Pfad (#92).
LABEL_CATEGORY = "Kategorie:"
#: Die Liste einer Reihe, wie der Link „Reihe:" sie nennt (#85).
SERIES_LIST_PATH = "simpleMediaList,0-0-0-109-0-0-0-0-0-{series_id}-0.html"
#: Eine Folgeseite der Reihenliste (#86): die Seite im siebten Feld, sortiert
#: nach „Im Bestand seit“ — so blättert die Kategorienliste (gemessen am
#: 28.10.2026). An einer langen Reihe ungeprüft: die VÖBB-Onleihe führte keine.
SERIES_PAGE_PATH = "simpleMediaList,0-0-0-109-0-0-{page}-2004-0-{series_id}-0.html"
#: Höchstens so viele Seiten je Reihe, also 100 Titel.
MAX_SERIES_PAGES = 5

#: Die Liste einer Kategorie, nach „Im Bestand seit“ (2004): die neuesten
#: Zugänge zuerst — so ist sie auch voreingestellt (gemessen am 28.10.2026 an
#: „Thriller“, 912 Titel, 20 je Seite). Die Seite stünde im siebten Feld.
CATEGORY_LIST_PATH = "mediaList,0-{category}-0-101-0-0-0-2004-0-0-0.html"

#: Code der Genre-Liste → Kategorie der Onleihe (ADR 37). Die Nummern hat
#: `ebw categories` aus den Detailseiten gesammelt (#92, #93). Was hier fehlt,
#: fegt die Onleihe nicht; ein Untergenre ohne eigene Kategorie nimmt die
#: seines Obergenres (Spionage → Thriller, Regionalkrimi → Krimi).
GENRES: dict[str, str] = {
    "FIC031000": "189",  # Thriller
    "FIC031080": "187",  # Psycho-Thriller
    "FIC022000": "155",  # Krimi & Thriller — eine eigene Krimi-Kategorie gibt es nicht
    "FIC028000": "552",  # Science Fiction
    "FIC055000": "552",  # Dystopien stehen dort unter Science Fiction
    "FIC009000": "549",  # Fantasy
    "FIC015000": "550",  # Horror
    "FIC027000": "623",  # Liebe & Beziehung
    "FIC016000": "619",  # Humor
    "FIC014000": "616",  # Historisches
    "FIC019000": "160",  # Romane & Erzählungen
    "BIO000000": "149",  # Biografien & Erinnerungen
}

# --- doctor probe ---------------------------------------------------------

#: A query and a title that must stay parseable. We assert the *fields* parse,
#: never their values — copies and queue lengths change by the hour.
PROBE_QUERY = "Die sieben Schwestern"
PROBE_DETAIL_PATH = "mediaInfo,0-0-373164461-200-0-0-0-0-0-0-0.html"

#: Die Detailseite zu einer Kennung. Dieselbe Form wie die Probe oben; die
#: Nullen sind Suchzustand, den die Seite nicht braucht (#17).
DETAIL_PATH = "mediaInfo,0-0-{title_id}-200-0-0-0-0-0-0-0.html"

#: Der Verlag: ein ``b.publisher`` als Marke, der Name im Link daneben (#28).
PUBLISHER_LABEL = "b.publisher"

#: Der Knopf "Leseprobe" — ein Link auf den Webreader, die EPUB-Datei steht
#: in dessen Adresse hinter ``url=`` (#17).
SAMPLE_LINK = 'a[href*="reader.onleihe.de"][href*="url="]'
