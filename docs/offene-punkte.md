# Offene Punkte und was unterwegs schiefging

Stand 26.12.2026. Zwei Listen: **was noch fehlt**, und **welche Behauptungen
sich als falsch herausgestellt haben**. Die zweite ist die nützlichere — sie
sagt, wo dieses Projekt zum Irrtum neigt.

---

## 1. Was noch fehlt

Offenes steht in den [GitHub Issues](https://github.com/g41nxe/buchfink/issues),
nicht hier: eine zweite Liste veraltet. Bis zum 19.09.2026 stand sie an dieser
Stelle; was davon übrig war, galt dem alten Urteil und ist mit ADR 33 überholt.

Eine Lücke, die man kennen sollte, bevor man einen Klon ausprobiert: das
Vokabular der Merkmale liegt wegen einer offenen Lizenzfrage nicht im Repository
(#59). Ohne es gibt es keine Sterne.

---

## 2. Behauptungen, die sich als falsch erwiesen haben

Diese Liste ist wichtiger als die erste. Jede Zeile ist ein Fall, in dem etwas
plausibel klang, aufgeschrieben wurde und dann durch Messung fiel.

### Über die eigenen Daten

**Die Sterne in `owned.yaml` sind Maschinenurteile, nicht die der Leserin.**
Ticket 21 hieß zuerst „deine eigenen Sterne". Sie entstanden im Gespräch, von
einem Modell, gegen denselben Maßstab, den das Tor benutzt. Sie als menschlich
zu importieren hätte dreizehn Vorschläge dauerhaft zu Tatsachen gemacht — an
genau der Stelle, die ADR 17 einbaut, um das zu verhindern.

**Und sie tragen kein `confidence`-Feld.** Das Ticket behauptete es. Ein
einziger Eintrag trägt einen `hinweis`, und der bittet um Gegenprüfung der
Identifikation — etwas ganz anderes.

**„Die ISBN verbindet die Quellen."** Aus *einem* Buch geschlossen. Gemessen an
zweien: eines teilt die ISBN, eines nicht. Der Matcher-Rückfall ist der
Normalfall, nicht der Randfall. ADR 18 trägt die Korrektur mit Zahlen.

**316 Funde sind nicht der tägliche Stapel.** Ich hatte sie so
beschriftet. Es ist ein einmaliger Rückstand plus die Abrufmenge je Lauf; der
tägliche Zuwachs war **null**.

### Über Messungen

**„Die Testsuite braucht 88 Sekunden."** Sie brauchte 11,7. Frei erfunden.

**„Google Books findet nichts."** `429 Quota exceeded` ist kein Befund. Mit
Schlüssel: 13 von 30.

**„Die DNB hat keine Reihen und keine Cover."** Eine Aussage über meine
Abfrage, nicht über die DNB: `oai_dc` trägt beides nicht. Mit `MARC21-xml`
kommen Reihen, und Cover liegen hinter einem eigenen Dienst.

**„Der DNB-Cover-Dienst ist nutzbar."** Die DNB sagt selbst, dass sie diese
Bilder weder besitzt noch speichert und dass die Vereinbarung *Bibliotheken*
berechtigt.

### Über den eigenen Entwurf

**„Das Urteil gehört an die `book`-Zeile" (ADR 19).** Hätte dreihundert
ungeprüfte Buch-Zeilen pro Lauf erzwungen — genau das, was ADR 18 abgelehnt
hatte.

**Der Bündelfilter hätte echte Bücher weggeworfen.** „Zahl am Anfang" trifft
`5 Cottages`, `7 Momente in Angst`, `21 – Fremder Schatten`. Die stehen jetzt
als Gegenprobe im Test.

**Der Freitext-Trenner machte „Band 1" zur Autorin.** Der Ausdruck teilt an der
letzten Trennung, weil der Name hinten steht — ein angehängter Bandzusatz sieht
von hinten aus wie ein Name.

**Die Preisregel tut nicht, was sie verspricht.** „Funde nur als Schnäppchen"
heißt praktisch „unter 5,00 €", weil die Buchpreisbindung Streichpreise
verbietet und ein neuer Fund keine Vorgeschichte hat. Angewandt ließ sie neun
Titel eines Selfpublishers durch und schwieg zu einem neuen Nesbø.

### Über den eigenen Entwurf, zweiter Durchgang

**Eine Regel im ADR ist keine Regel im Code.** ADR 20 beschrieb die
Arbeitsteilung zwischen HTMX und Alpine so genau, dass „welche Zeilen sind
angehakt" wörtlich als Alpine-Fall dasteht. Acht Tickets lang wurde Alpine
geholt, gepinnt — und von keinem Template geladen. Es fiel niemandem auf, weil
nichts fehlte: eine ungenutzte Abhängigkeit sieht aus wie eine benutzte.

**Die uneinheitlichen Autorennamen waren kein Anzeigeproblem.** Notiert war
„der Shop liefert `Barnes, S. A.`". Die Ursache war, *wer zuerst da war*: den
Buch-Eintrag legte der einmalige Auflöser aus `dismissed.yaml` an, und
`find_or_create_book` überschrieb nie etwas. Die Regel dafür lag seit Ticket 16
ungenutzt in `cleaning.py`.

### Im Dezember dazugekommen

**„Der Test ist wacklig.“** Er war es nicht. Ein Browser-Test fiel in der CI
sechsmal durch, lokal nie, und bekam deshalb den Stempel „flaky“. Gemessen an
der Stelle, an der es passiert, schlug er 25 von 25 Mal an: ein langer Dateipfad
in einem Hinweis brach nicht um und schob die Seite zur Seite — nur dort, wo
kein Vokabular liegt, und erst nach zwei Sekunden.

**„Ein exakter Treffer ist ein sicherer Treffer.“** *Dune* wurde Band 6. Dessen
Originaltitel steht als „Chapterhouse - Dune“ im Katalog, und das Stück hinter
dem Strich passte exakt.

**„0 von 5 Bänden.“** Gezählt wurden Ausgaben, nicht Bände: *Koma* zweimal, eine
Sammelausgabe extra — und Band 1, den keine Quelle nannte, fehlte wortlos.

**„Hat die Bibliothek nur das Hörbuch, nehmen wir das.“** Der Rückfall gab dem
Buch die ISBN des Hörbuchs, und das E-Book kam als neuer Band noch einmal auf
die Watchlist.

### Fehler in ausgeliefertem Code

- **Alle Autor:innen teilten sich eine Aussaat** — eine neue Referenzautor:in
  meldete ihre ganze Backlist als Neuzugänge.
- **Der Matcher hielt Teilmengen für Treffer** (`token_set_ratio` = 100).
- **Ein Watchlist-Titel wurde bei der ersten Sichtung verschwiegen**, außer er
  war schon billig.
- **Streng an der Vordertür, offen an der Hintertür**: die Erstsichtung
  brauchte einen Deal, ein Preissturz nicht.
- **`beam` und `onleihe` sind dreimal in die Oberfläche gerutscht** — Watchlist,
  Buchseite, Übersicht. Dreimal dieselbe Entscheidung, dreimal eine übersehen.
  Jetzt beantwortet die Registry sie.
- **Der Import erfand Quellennamen** aus `check_library` / `check_shop`.
- **Eine Einschränkung ließ sich setzen, aber nie aufheben.**
- **Das Stylesheet hatte keine Version** — ein Browser behielt seine alte Kopie,
  und das sah überzeugend nach kaputtem Template aus.
- **Ein frischer Klon konnte nicht bauen**: die Fehlermeldung nannte einen
  Befehl, der selbst nicht laufen konnte.
- **Eine Migration verwies auf eine Tabelle, die eine spätere fallen ließ** —
  jedes Upgrade von Version 0 wäre gestorben.
- **Das Ablehnungs-Nachschlagewerk wuchs mit dem Stapel** (~2,5 s je Lauf bei
  dreihundert).
- **`ic-dots` fehlte im Sprite** — ein Menü mit unsichtbarem Griff.

- **Die DNB fragte nie nach den eigenen Büchern.** Gefragt wurde „zuletzt
  gesehen zuerst“, 50 je Lauf — und jeder Lauf sieht Hunderte neuer Funde
  *nach* den Watchlist-Titeln. Die ISBNs der eigenen Bücher wurden bei jedem
  Lauf wieder verdrängt: 34 Bücher mit ISBN, **einer** davon mit Datensatz.
  Aufgefallen erst, als die Reihe aufs Buch sollte und bei einem ankam.
- **„Das kleinere Titelbild überschreibt das größere“** stand in dieser Liste
  und stimmte nicht mehr: alle Stellen prüften längst, ob schon ein Bild da
  ist. Das echte Problem war die Kehrseite — das erste Bild gewann für immer.

---

## 3. Woran man das erkennt

Ein Muster zieht sich durch: **plausibel klingende Aussagen über Daten, die
niemand angesehen hat.** Fast jeder Eintrag oben ist so entstanden — eine
Stichprobe von eins, eine Abfrage mit dem falschen Schema, ein Muster, das an
den vorhandenen Beispielen funktionierte.

Was zuverlässig geholfen hat: **an den echten Daten messen, bevor die Regel
geschrieben wird.** Der Bündelfilter, die Preisregel und die Metadatenquellen
sind alle drei erst durch Zahlen richtig geworden — und alle drei klangen
vorher überzeugend.
