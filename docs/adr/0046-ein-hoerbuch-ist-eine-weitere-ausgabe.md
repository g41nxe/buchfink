# 46. Ein Hörbuch ist eine weitere Ausgabe: erst passt das Buch, dann das Medium

Buchfink sucht künftig auch nach Hörbüchern. Ein Hörbuch ist eine Ausgabe
desselben Werks, keine eigene Sache mit eigener Liste: ob ein Buch passt,
entscheidet das Leseprofil, und danach sieht die Leserin, in welchen Medien es
zu haben ist. Einzelheiten in #123; Grundlage: Grillen am 25.12.2026.

## Kontext

Alle Quellen werden nur nach E-Books gefragt: beam verkauft sie, OverDrive ist
fest auf EPUB gefiltert, die Onleihe auf `media: [ebook]` gestellt.

Trotzdem kamen Hörbücher herein. Die Onleihe filtert nach dem Medium, „but
never filter everything away": hat sie zu einem Watchlist-Titel nur ein
Hörbuch, wird das zugeordnet, ohne dass es jemand sagt. So trug *Koma* die ISBN
des Hörbuchs, und das Fegen der Reihe hielt das E-Book für ein neues Buch
(20.11.2026). Bei *Der Knochenjäger* steht es noch so.

Was die Quellen über Hörbücher wissen, zeigen die gespeicherten Seiten:
OverDrive nennt Sprecher:in, Spieldauer und `Abridged`/`Unabridged`; die
Onleihe trennt die Kategorien Hörbuch und Hörspiel, „ungekürzt“ steht nur
manchmal im Titel.

## Entscheidung

### Ein Buch, ein Eintrag, alle Optionen

- Jede Ausgabe hat ein **Medium**: Buch oder Hörbuch. Das Werk hält beide
  zusammen (ADR 36, 42).
- Die **Watchlist** führt ein Buch einmal und prüft beide Medien. Die Zeile
  zeigt beide Angebote, gemeldet werden beide. Eine Einstellung je Eintrag gibt
  es nicht: die Leserin entscheidet, wenn sie die Optionen sieht.
- **Vorschläge** entstehen auch aus Funden, die es nur als Hörbuch gibt. Sie
  sind gekennzeichnet und gehen durch dasselbe Bewertungstor, mit demselben
  Budget.
- **Gemeinsam** bleiben Leseprofil, *Mag ich*, *Doof*, Sterne, Steckbrief,
  Autor:innen, Themen und Lesesprachen. Sie gelten der Geschichte.

### Vorschläge aus Hörbüchern

*Nachtrag vom 26.12.2026, beim Bauen von Schritt 4.*

- **Keine zusätzliche Anfrage.** Die Onleihe zeigt beide Medien ohnehin auf
  derselben Seite, OverDrive liefert sie in einer gemeinsamen Suche.
- **Ein Werk, eine Zeile.** Gibt es Buch und Hörbuch, vertritt das Buch das
  Werk, und das Hörbuch steht als Option daneben. Nur ohne Buch steht das
  Hörbuch allein.
- **Kein Fund ist das Hörbuch eines Buchs, zu dem sie schon etwas gesagt hat**:
  auf der Watchlist ist es dort eine Option, besessene Bücher bietet der
  Abschnitt unten an. Erkannt wird es an Autor:in und Titel, denn ein Hörbuch
  trägt nie die ISBN des Buchs.
- **Hörbücher säen für sich an.** Der erste Lauf meldet die vorhandenen nicht
  im Tagesbericht; im Stapel stehen sie wie jeder andere Fund.
- Entscheidet sie über einen Hörbuch-Fund, gilt das dem Buch. Es entsteht ohne
  ISBN, und das Hörbuch wird seine Option.

### Die Fassung wird genannt, nicht gefiltert

Ein Hörbuch ist ungekürzt, gekürzt, ein Hörspiel, oder die Quelle sagt es
nicht. Alle vier zählen und tragen ihre Beschriftung. Schweigt die Quelle,
steht „Fassung unbekannt“ da, nie stillschweigend „ungekürzt“.

### „Hab ich“ gilt je Medium

- Besitz hängt an der Ausgabe (ADR 36) und damit am Medium. Was heute *Hab ich*
  trägt, zählt als Buch, gleich ob E-Book oder Papier.
- Ist zu dem Buch ein Hörbuch bekannt, fragt der Knopf nach: Buch, Hörbuch oder
  beides. Sonst bleibt es bei einem Klick, und der heißt Buch: ein gedrucktes
  gibt es immer.
- Gespeichert wird es als Angabe an der Beziehung (`media`, ADR 18), keine
  eigene Art. Ohne Angabe heißt es Buch.
- Wer es in einem der beiden Medien hat, für den ist es in Watchlist und Stapel
  erledigt; das andere Medium bietet der Abschnitt unten an.

### „Auch als Hörbuch“ auf der Startseite

Ein eigener Abschnitt nennt Bücher, die die Leserin in einem Medium hat und die
im anderen **gerade ausleihbar** sind, in beide Richtungen. Er gehört weder zur
Watchlist noch zum Stapel.

- Höchstens drei, mit einem Weg zu allen; *Mag ich* zuerst, dann nach
  Übereinstimmung; *Doof* fehlt.
- *Beobachten* setzt das andere Medium auf die Watchlist, *Hab ich* erledigt es,
  *Kein Interesse* schließt nur dieses Medium aus. Das Buch selbst und sein
  *Mag ich* bleiben unberührt.
- Ohne Entscheidung bleibt ein Eintrag, solange er ausleihbar ist.

*Nachtrag vom 27.12.2026, beim Bauen von Schritt 5.*

- Was sie zum anderen Medium sagt, steht als `other` an der Beziehung *Hab ich*,
  nicht als eigene Beziehung: das Buch selbst bleibt davon unberührt. Ändert
  sich, in welchem Medium sie es hat, verfällt die Antwort.
- Auch *Ausschließen* nimmt ein Buch heraus, nicht nur *Doof*.
- „Ausleihbar“ gilt drei Tage. Geprüft wird reihum, das am längsten nicht
  Gesehene zuerst, höchstens 30 Anfragen je Bibliothek und Lauf. Die 15 neuen
  Suchen darin sind ein eigenes Kontingent neben dem der Watchlist. Eine
  Drosselung beendet nur diesen Teil.
- Es ist keine Nachricht: der Tagesbericht meldet es erst, wenn sie das andere
  Medium beobachtet.

### Zeichen: erst was, dann wo

Haus und Tasche sagen, wo es etwas gibt; der Kopfhörer sagt, was es ist. In
einer Reihe sahen sie gleichrangig aus. Deshalb gilt überall:

- **Was**: Buch oder Hörbuch, in der Textfarbe, immer vorn.
- **Wo**: Haus (Bibliothek, grün) oder Tasche (Shop, bernstein), dahinter; blass
  und durchgestrichen, wo es das nicht gibt. Eine Zahl zählt, wie viele Quellen
  es führen. Haus und Tasche stehen für nichts anderes.
- **Ob man es gerade bekommt**: ein Wort oder ein Preis, nie nur eine Farbe.

In der Zeile ist das Hörbuch eine zweite Gruppe neben dem Buch, die Zeile wird
davon nicht höher. Die Buchseite hat je Medium eine Karte statt je Quellenart
eine Kachel (#33), und „Ausgaben und Quellen“ je Ausgabe eine Zeile.

### Filter nach Typ

*Nachtrag vom 26.12.2026.* Erst schien ein Filter überflüssig, weil ohnehin
beides gesucht wird. Die Leserin will aber gezielt nachsehen können, was es als
Hörbuch gibt. Watchlist und Vorschläge bekommen ein Auswahlfeld „Typ“: alle,
Buch, Hörbuch. „Hörbuch“ zeigt, wozu ein Hörbuch bekannt ist, „Buch“, was eine
Quelle als Buch führt; was es in beiden gibt, steht unter beiden. Der Filter
ändert nur die Ansicht, nicht, was gesucht oder gemeldet wird. Ein Titel, den
keine Quelle führt, steht nur unter „alle“.

Bei den Vorschlägen steht daneben das Feld „Wo“: Bibliothek oder Shop. Es löste
den Filter „Bibliothekslisten“ ab, der nur zeigte, was aus einer fertigen Liste
der Bibliothek kam, 12 von 64 Büchern, die man dort ausleihen kann. „Typ“, „Wo“
und Anlass lassen sich verbinden.

### Quellen

Zunächst Onleihe und OverDrive, also nur zum Ausleihen. Ob beam Hörbücher führt,
wird beim Bauen einmal geprüft.

Die Bücher im Besitz werden in kleinen Portionen gesucht, etwa 15 je Lauf:
alle auf einmal wären rund 160 Anfragen. Danach werden Gefundene regelmäßig
geprüft und nicht Gefundene selten.

## Verworfen

- **Getrennte Listen** für E-Books und Hörbücher: die Leserin will zu einem
  Buch, das passt, alle Optionen auf einen Blick.
- **Nur ungekürzte Lesungen**, oder gekürzte nur als Ersatz: die Beschriftung
  genügt, um zu entscheiden.
- **Besessene Bücher als Hörbuch im Stapel**: der Stapel zeigt neue Geschichten.

## Folgen

- Der Rückfall der Onleihe auf ein anderes Medium endet: ein Hörbuch ist eine
  zweite Option und gibt dem Buch nie mehr seine ISBN. *Koma* und *Der
  Knochenjäger* werden bereinigt.
- Eine Quelle kann zu einem Buch zwei Zuordnungen haben, je Medium eine. Heute
  ist es höchstens eine je Buch und Quelle.
- Die Zeile vertritt nicht mehr nur eine Ausgabe, sondern zwei Angebote.
- Mehr Anfragen an beide Bibliotheken je Lauf.
