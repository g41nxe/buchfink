# Rundgang: wie Buchfink arbeitet

Stand 26.12.2026. Was dieses Werkzeug kann und wie es funktioniert — in der
Tiefe, in der man es einmal verstehen will, ohne den Code zu lesen. Die
Entscheidungen hinter jedem Absatz stehen in den [ADRs](adr), die Begriffe in
[`CONTEXT.md`](../CONTEXT.md).

Alle Zahlen hier stammen aus der laufenden Datenbank. Keine ist geschätzt.

---

## Wozu

Ein Werkzeug, das jeden Tag nachsieht, ob ein Buch von deiner Liste in der
**Berliner Bibliothek** ausleihbar geworden ist, als Buch oder als Hörbuch, oder
im **Shop** im Preis gefallen — und das nur dann etwas sagt, wenn sich wirklich
etwas geändert hat.

Es sucht dir außerdem Bücher, nach denen du nicht gefragt hast. Genau daran
entscheidet sich, ob so ein Werkzeug nützlich oder lästig ist, und der größte
Teil der Arbeit steckt in der Frage, was davon dich überhaupt erreichen darf.

| | |
| --- | --- |
| Quellen | 3 — Onleihe und OverDrive des VÖBB (Bibliothek), beam-shop.de (Shop) |
| Beobachtete Titel | 52 |
| Bücher im Besitz | 81 |
| Beobachtete Reihen | 5 |
| Autor:innen und Themen | 13 und 3 |
| Beobachtungen seit dem 4. September | 23.479 |
| Steckbriefe | 840 |
| Offene Vorschläge | 187 |

---

## Ein Lauf, Schritt für Schritt

Ein **Lauf** ist ein Durchgang von *nachsehen → vergleichen → berichten*. Ihn
stößt der Hintergrunddienst an, wenn der letzte zu lange her ist, der Knopf in
der Oberfläche oder die Kommandozeile — es ist immer derselbe Weg (ADR 40). Die
Reihenfolge ist nicht beliebig; an drei Stellen ist sie das Ergebnis eines
Fehlers.

**1. Konfiguration aus der Datenbank laden.** Profil und Watchlist stehen in
SQLite, nicht in YAML. Die YAML-Dateien sind Saatgut, einmal importiert, und
ein Weg, alles mitzunehmen (ADR 41).

**2. Jede Quelle fragen, ob sie noch funktioniert.** Vor dem eigentlichen Abruf
bekommt jede Quelle eine bekannte Seite vorgelegt: erkennen die Parser sie noch?

> Eine halb gelesene, umgebaute Website schriebe Unsinn in die Geschichte und
> vergiftete jeden künftigen Vergleich. Eine Quelle, die hier durchfällt, sitzt
> den Lauf aus — die anderen laufen weiter.

**3. Beobachtete Reihen nachschlagen.** Kommt ein neuer Band dazu, steht er
danach auf der Watchlist und wird noch in diesem Lauf geprüft (ADR 35, 45).

**4. Sammeln.** Jede Quelle wird nach den beobachteten Titeln gefragt, dazu nach
Neuem von deinen Autor:innen, in deinen Themen und in den Listen der Bibliothek.
Jede Antwort wird eine *Beobachtung*.

**5. Vergleichen mit dem zuletzt Gesehenen.** Verglichen wird gegen die letzte
gespeicherte Beobachtung, nicht gegen „gestern“. Was sich unterscheidet, ist ein
*Delta*.

> Dadurch ist der Lauf gegenüber seinem Zeitplan gleichgültig: drei ausgefallene
> Läufe kosten nichts, der nächste berichtet alles Angesammelte (ADR 4).

**6. Alles Gesehene in die Aufzeichnung schreiben.** Anhängend, nie
überschreibend — auch das, was du nie zu sehen bekommst.

> Deshalb steht dieser Schritt *vor* allem, was noch schiefgehen kann: ein
> Ausfall darf ein Urteil kosten oder ein Titelbild, niemals Geschichte. Die
> Titelbilder standen einmal davor, und ein `403` auf ein Bild riss den ganzen
> Lauf ab.

**7. Nachschlagen.** Die Deutsche Nationalbibliothek nennt zur ISBN Sprache,
Reihe, Originaltitel und Schlagwörter, Wikidata die Bandlisten der Reihen. Dazu
kommen die Titelbilder.

**8. Das Bewertungstor, dann der Tagesbericht.** Was die Regeln durchgelassen
haben, wird gegen dein Leseprofil gehalten: ein Modell beschreibt jeden neuen
Fund einmal, den Rest rechnet der Code. Übrig bleibt der Tagesbericht. Gibt es
nichts zu sagen, sagt er nichts.

---

## Drei Kanäle, zwei Regeln

Woher ein Fund kommt, entscheidet, was er leisten muss, um dich zu erreichen.
Das ist die wichtigste Regel des ganzen Werkzeugs (ADR 19).

| Kanal | Regel |
| --- | --- |
| **Watchlist** — du hast danach gefragt | immer melden. Der Preis ist nicht das, was dieses Buch interessant macht |
| **Autor:in** — jemand, dem du folgst | nur, wenn es sich lohnt |
| **Thema oder Bibliotheksliste** — ein Regal | nur, wenn es sich lohnt |

> „Ein Watchlist-Titel wird immer gemeldet. Ein Fund muss es sich verdienen.“

**Lohnen** heißt eines von dreien: es ist gerade ausleihbar, es kostet unter
5,00 €, oder eine Sammelausgabe ist billiger als ihre Einzelbände zusammen
(ADR 24). Im Band von 5,00 bis 9,99 € zählt ein Preis erst, wenn er um
mindestens 25 % gefallen ist.

---

## Was dich erreicht — und was nicht

Mehrere Siebe hintereinander, jedes billiger als das nächste. Kein Fund wird
dabei gelöscht: aussortiert wird beim *Melden*, nie beim Sammeln. Ein Buch, das
heute zu teuer ist, wartet still und meldet sich an dem Tag, an dem sein Preis
fällt.

So viele Bücher hält jedes Sieb gerade zurück; dieselben Zahlen stehen über den
Vorschlägen:

| Sieb | zurückgehalten |
| --- | --- |
| weder Schnäppchen noch ausleihbar | 954 |
| mitten in einer Reihe | 233 |
| Kurzgeschichten | 107 |
| nicht gemocht | 79 |
| Sammelausgaben und Gratistitel | 34 |
| KI-erzeugt | 32 |
| unter drei Sternen | 27 |
| in anderen Sprachen | 27 |

**Das Bewertungstor** kommt zuletzt, weil es als einziges Geld kostet. Ein
Modell beschreibt jeden neuen Fund **einmal** mit Merkmalen aus einem festen
Vokabular (der Steckbrief), und der **Code** rechnet daraus die Übereinstimmung
mit deinem Leseprofil: Prozent, Sterne und eine Begründung aus Daten (ADR 33).
Unter drei Sternen kommt ein Fund nicht auf den Stapel; ein Band einer Reihe,
die du magst, bleibt trotzdem stehen (ADR 45). Ein Fund ohne Urteil wird
gezeigt, nie verschwiegen.

Höchstens 40 Steckbriefe pro Lauf. Ein vorhandener kostet nichts und gilt für
alle Ausgaben des Werks, auch für das Hörbuch (ADR 36). Eine neue Fassung deines
Profils rechnet alles sofort neu, ohne das Modell zu fragen.

---

## Bücher und Hörbücher

Erst passt das Buch, dann siehst du, in welchen Medien es zu haben ist. Ein
Hörbuch ist deshalb keine eigene Sache mit eigener Liste, sondern eine weitere
Ausgabe desselben Werks (ADR 46).

- **Die Watchlist** führt ein Buch einmal und prüft beide Medien. Wird das
  Hörbuch frei, meldet es der Tagesbericht mit seiner Fassung: ungekürzt,
  gekürzt, Hörspiel oder „Fassung unbekannt“, wo die Bibliothek nichts sagt.
- **Vorschläge** entstehen auch aus Hörbüchern. Gibt es das Buch auch, steht das
  Hörbuch als Option daneben; sonst steht es allein.
- **„Hab ich“ gilt je Medium.** Ist ein Hörbuch bekannt, fragt der Knopf nach.
  „Mag ich“, „Doof“ und die Sterne gelten der Geschichte, gleich in welchem
  Medium.
- **„Auch als Hörbuch“** auf der Startseite nennt Bücher, die du schon hast und
  die im anderen Medium gerade ausleihbar sind, höchstens drei; alle stehen
  unter `/owned/other`. „Beobachten“, „Hab ich“ und „Kein Interesse“ gelten dort
  nur diesem Medium. Nachgesehen wird bei jedem vollen Lauf reihum, höchstens
  30 Anfragen je Bibliothek; in den Tagesbericht kommt es nicht.
- **Zum Filtern** gibt es auf Watchlist und Vorschlägen das Auswahlfeld „Typ“, bei den
  Vorschlägen daneben „Wo“ (Bibliothek oder Shop).

Hörbücher kommen nur aus der Bibliothek; der Shop verkauft keine.

### Was die Zeichen sagen

| Frage | Zeichen |
| --- | --- |
| **Was** ist es? | Buch oder Kopfhörer, in der Textfarbe, immer vorn |
| **Wo** gibt es das? | Haus für die Bibliothek, Tasche für den Shop, dahinter; blass und durchgestrichen, wo es das nicht gibt |
| **Bekomme ich es gerade?** | immer ein Wort oder ein Preis, nie nur eine Farbe |

Eine Zahl am Haus sagt, wie viele Bibliotheken es führen.

---

## Reihen

Eine Reihe ist eine eigene Sache, und man kann sie beobachten: ihre Bände
stehen dann auf der Watchlist, neue kommen von selbst dazu (ADR 35). Woher die
Bände stammen, steht dabei: von dir, aus der DNB, aus Wikidata, von einer Quelle
oder aus dem Titel.

Der Stand („7 von 13 hast du“) zählt **Bände**, nicht Ausgaben. Gibt es Band 6,
zählen auch 1 bis 5 mit, selbst wenn keine Quelle Band 1 kennt; die Lücke nennt
der Hinweis an der Pille.

Als Vorschlag kommt aus einer fremden Reihe nur ihr Einstieg: mitten hinein will
niemand. Folgst du der Autor:in oder kennst die Reihe schon, gilt das nicht.

---

## Was gespeichert wird

Fünf Begriffe tragen das ganze Datenmodell (ADR 18).

**Beobachtung** — was eine Quelle zu einem Zeitpunkt gesagt hat: Preis,
Verfügbarkeit, Titel, wie *sie* ihn schreibt. Nie das, was wir glauben. Wechselt
ein Shop still die Ausgabe unter derselben Nummer, bleibt das dadurch sichtbar.

**Buch** — ein Buch als Sache an sich, quellenunabhängig. **Eine Buchzeile
entsteht nur dort, wo du eine Beziehung dazu hast**; ein bloßer Fund bleibt eine
Beobachtung. Ausgaben desselben Buchs — Übersetzung, Neuauflage, Hörbuch — sind
zusammen ein **Werk**, und das Werk hat eine Seite (ADR 36, 42).

**Beziehung** — was du zu einem Buch sagst: *in Beobachtung, im Besitz, Mag ich,
Kein Interesse, Ausgeschlossen*. Mehrere gelten gleichzeitig, und sie werden
stillgelegt statt gelöscht: „beobachtet, bis du es gekauft hast“ ist selbst eine
Auskunft.

**Interesse** — wo gesucht werden soll: eine Autor:in oder ein Thema. Ein neues
Interesse wird beim ersten Mal still angesät, je Quelle und für Hörbücher
eigens; sonst meldete eine frisch hinzugefügte Autorin ihre gesamte Backlist als
Neuzugänge.

**Urteil** — gespeichert wird nur, was ein Mensch sagt: deine eigenen Sterne und
der Durchschnitt fremder Leser:innen. Was das Werkzeug selbst von einem Buch
hält, wird aus Steckbrief und Leseprofil **gerechnet**, nie gespeichert; die
Zahlen dafür stehen im [Bewertungsschema](bewertungsschema.yaml).

> „Eine 4 von dir ist eine Tatsache. Eine fremde Durchschnittsnote sagt etwas
> über das Buch, nicht darüber, ob es zu dir passt.“

Die zwei Regeln, die zählen: **die Aufzeichnung wird nur angehängt**, und **eine
Buchzeile entsteht nur, wo du eine Beziehung hast**.

---

## Womit du es bedienst

Eine Weboberfläche für alles, was Ansehen und Entscheiden ist. Eine
Kommandozeile für alles, was ein Vorgang ist. Die Oberfläche fragt nie selbst
eine Quelle — sie stellt höchstens einen Auftrag ein (ADR 3, 40).

### Die Seiten

Jede Liste zeigt ein Buch in derselben Zeile: Cover, Titel, Autor:in, was es ist
und wo es das gibt, was es kostet, was du damit tun kannst. Alle Zeilen sind
gleich hoch, und dasselbe Wort steht auf jedem Knopf, der dieselbe Entscheidung
trifft (ADR 29).

| Pfad | Was dort steht |
| --- | --- |
| `/` | Startseite: wann zuletzt geprüft wurde, was jetzt zu haben ist, worüber zu entscheiden ist. Vor dem ersten Lauf erklärt sie sich |
| `/watchlist` | Was du beobachtest, mit Preis und Ausleihstatus, filterbar nach Typ und Reihe; darüber die Reihen, denen du folgst |
| `/suggestions` | Der Stapel: je Zeile entscheiden oder mehrere ankreuzen, filterbar nach Anlass, Ort (Bibliothek oder Shop) und Typ. Zuerst 20 Zeilen, „Weitere 10 anzeigen“ hängt unten an |
| `/work/{isbn}` | Alles über ein Werk: je Medium, wo es zu haben ist, was du dazu sagst, Urteil, Ausgaben, Verlauf. Dieselbe Seite für ein Buch und für einen Fund |
| `/owned` | Meine Bücher: alles, was du als „Hab ich“ führst |
| `/owned/other` | „Auch als Hörbuch“: deine Bücher, die im anderen Medium gerade ausleihbar sind |
| `/profile` | Was Buchfink über deinen Geschmack zu wissen glaubt, dazu Autor:innen und Themen |
| `/intake` | Die Erstaufnahme: Bücher nennen, antippen, was sie verbindet |
| `/overview` | Zustand der Quellen, die letzten Läufe, die Tagesberichte, die Einstellungen |

Start mit `ebw serve` — Oberfläche und Hintergrunddienst zusammen; Näheres in
[betrieb.md](betrieb.md). Die Oberfläche bindet an alle Schnittstellen, damit sie
vom Telefon im selben Netz erreichbar ist, und hat **keine Anmeldung** — sie
gehört nicht ins offene Internet. Die Befehle stehen in der
[README](../README.md#befehle).

---

## Woran wir uns halten

Vier Regeln, die sich durch den ganzen Code ziehen. Jede stammt aus einem
Fehler, nicht aus einem Lehrbuch.

**Wir sind Gast auf fremden Servern.** Eine Anfrage zur Zeit je Server, 2 bis 4
Sekunden Pause dazwischen, ein ehrlicher User-Agent, genau ein
Wiederholungsversuch. Ein `429` beendet die Anfragen an diese Quelle sofort,
statt die Grenze auszutesten (ADR 7). Hörbücher etwa kommen aus denselben
Antworten wie die Bücher, statt jede Suche zu verdoppeln.

**Messen statt behaupten.** Fast jeder Irrtum in diesem Projekt hatte dieselbe
Form: eine plausible Aussage über Daten, die niemand angesehen hatte. Die Liste
steht in [`offene-punkte.md`](offene-punkte.md).

**Nicht raten, sondern fragen.** Was sich nicht zweifelsfrei zuordnen lässt,
wird dir vorgelegt, statt erfunden zu werden (ADR 8).

**Qualität vor Masse.** Lieber wenige, sehr gut passende Vorschläge als
massenweise unpassende. Ein leerer Stapel ist ein gutes Ergebnis, kein Fehler —
und Schweigen ist die Voreinstellung des ganzen Werkzeugs.
