# Doppy · Fallberichte für den Seilbahnservice

Was wurde an der Anlage beobachtet? Was ist belegt, was bleibt ungeklärt? Doppy erstellt nach einer Support-Sitzung einen deutschen Fallbericht aus Gesprächstranskript, bestätigten Beschriftungen (OCR) und Notizen. Der Auftrag besteht aus einem Ziel und einer Fallnummer. Ein erfolgreicher Lauf liefert eine fertige [report.json](examples/DM-101/report.json).

**Einstieg für die Bewertung** · [Autonomer Lauf mit Fehlerkorrektur](examples/DM-107/trace.jsonl) · [Langes Gespräch](examples/DM-106/trace.jsonl) · [Auswertung](EVALUATION.md) · [Systemprompt](system-v2.md) · [Tests](test_agent.py)

## Weshalb ein Agent?

In [run](agent.py) entscheidet das Modell in jeder Runde über genau einen Funktionsaufruf. Es sieht das Ergebnis seiner letzten Aktion, kann weitere Belege beschaffen, einen Fehler korrigieren, speichern oder abbrechen. Die Reihenfolge ist offen. Der Host setzt Grenzen für Zugriffe und Vollständigkeit. Es gibt keinen Chatdialog und keine manuelle Auswahl der nächsten Funktion im Modellbetrieb.

```mermaid
flowchart TD
    A[Ziel und Fallnummer] --> B[Modell wählt Funktion]
    B --> C{Host prüft Aufruf}
    C -->|Lesen| D[Übersicht oder Belegseite]
    C -->|Speichern| E{Quellen und Aussagen zulässig?}
    C -->|Abgelehnt| F[Fehlerrückmeldung]
    E -->|Nein| F
    E -->|Ja| G[Bericht schreiben und zurücklesen]
    D --> H{Schritte übrig?}
    F --> H
    H -->|Ja| B
    H -->|Nein| I[Abbruch]
    B -->|stop| I
    G --> J[Erfolg mit SHA-256]
```

| Funktion | Berechtigung und Ergebnis |
|---|---|
| read_case | Liest Anlage, verfügbare und isolierte Quellen sowie den bestätigten Abschlussstatus. |
| read_source | Liefert eine Seite einer Quelle mit maximal 3.000 Zeichen und der nächsten Seitennummer. |
| save_report | Prüft die Belege und schreibt genau eine lokale Datei in den aktuellen Laufordner. |
| save_quotes | Das Modell benennt Codes in Reihenfolge, bewertet Widersprüche und wählt eine Empfehlung. Der Host prüft die Codes und übernimmt wörtliche Belege. |
| save_gap | Erzeugt nur bei vollständig fehlenden oder isolierten Quellen einen Lückenbericht. |
| stop | Beendet einen unlösbaren Auftrag ohne Erfolgsmeldung. |

Nach maximal zwölf Entscheidungen endet die Schleife auch bei wiederholten Fehlern. Ungültige Modellformate und Transportfehler führen zum Abbruch. Der API-Modus verwendet 45 Sekunden Socket-Timeout. Die lokale Inferenz hat ein Budget von 600 Ausgabetokens je Entscheidung. Es gibt kein globales Zeitlimit. Ein Lauf mit zu vielen Belegseiten kann das Schrittlimit erreichen.

Nach dem ersten Lesezugriff begrenzt der Host die angebotenen Schreibwerkzeuge anhand der gelesenen Seiten. Bei Meldungen mit Anzeigecodes im Format Großbuchstabe und zwei bis fünf Ziffern bietet er einen Zitatbericht an. Nach der letzten Seite liefert er dem Modell zusätzlich eine Liste erkannter Codes als Lesehilfe. Das Modell entscheidet über die Einordnung und kann weitere Seiten lesen, den Bericht einreichen oder abbrechen. Der Host vergleicht die Liste der Codes mit ihrem ersten Auftreten in Gespräch, OCR und Notizen. Er übernimmt die erste und letzte Zeile jeder Quelle sowie Zeilen mit Codes. Das bewahrt insbesondere Zeitangaben und die Zuordnung zur Quelle. Bei mehr als 1.500 Zeichen fordert der Host einen kompakten Freitextbericht an. Die Auswahl der Auszüge kann wichtige Zwischeninformationen auslassen. Ob zwei Aussagen sachlich im Widerspruch stehen, beurteilt das Modell.

## In einer Minute prüfen

Im Repo-Hauptverzeichnis mit Python ab 3.9 ausführen. Für diese Prüfungen genügt die Standardbibliothek. Die Dateien in examples sind bereits erzeugte Modellläufe. Die Prüfung ruft kein Modell auf.

```sh
python3 -m unittest -v
python3 evaluate.py
```

### Neue autonome Läufe mit lokalem Modell

Für Macs mit Apple Silicon, getestet mit Python 3.11. Der erste Lauf lädt rund 2,3 GB Modellgewichte in den ignorierten Ordner runs/model. [Der Adapter](local_model.py) nutzt eine festgelegte Revision von Qwen3-4B-Instruct-2507 in 4 Bit und greedy decoding. Es ist kein API-Schlüssel erforderlich.

```sh
python3.11 -m venv runs/venv
runs/venv/bin/python -m pip install -r requirements-local.txt
runs/venv/bin/python agent.py DM-101 --local
runs/venv/bin/python benchmark.py --local
```

Der Benchmark gibt zuerst den Ordner aus. Den ausgegebenen Pfad als Argument an `python3 evaluate.py PFAD` übergeben. Einzelne Fälle sind etwa mit `python3 benchmark.py --local 106 107` innerhalb der aktivierten Umgebung möglich. Die Gesamtauswertung erwartet alle acht Fälle. Jeder Durchlauf nutzt einen frischen Ordner. Der Einzelaufruf von agent.py beendet sich nur bei bestätigter Speicherung mit Exitcode 0.

### Alternativ mit der OpenAI-API

Der Standardadapter nutzt Function Calling. Er sendet die vom Modell abgerufenen Belege an OpenAI und kann Kosten verursachen. Die Variablen stehen in [.env.example](.env.example). Bash liest den Schlüssel verdeckt ein. Eine .env-Datei wird nicht automatisch geladen.

```bash
read -rs -p "OpenAI API key: " OPENAI_API_KEY
export OPENAI_API_KEY
export OPENAI_MODEL=gpt-4.1-mini
python3 agent.py DM-101
unset OPENAI_API_KEY
```

Der HTTP-Adapter wurde mit simulierten Antworten einschließlich eines mehrstufigen Ablaufs getestet. Die lokalen Modellläufe belegen keine erfolgreiche Verbindung zum OpenAI-Dienst. Der optionale Modus `--stdio` ist für externe Steuerung über JSON-Zeilen vorgesehen.

## Einordnung in Doppelmayr Remote Support

```mermaid
flowchart LR
    R[RealWear] <-->|Bild und Ton| L[LiveKit / WebRTC]
    L <--> W[Support-Webapp]
    R -->|Offlineclips| A[Backend]
    W -->|Gespräch, Bilder, Notizen| A
    A <--> P[(PostgreSQL und Dateispeicher)]
    A --> D[Dispatcher]
    D --> V[Whisper und Medienaufbereitung]
    V --> O[Doppy über OpenClaw]
    O -->|Fallbericht| A
    A -->|Fallübersicht| W
```

Das Diagramm beschreibt den Kontext der ursprünglichen Anwendung. Dieses Repo isoliert den Schritt der Berichtserstellung. Die synthetischen Eingaben entsprechen Ausschnitten aus context.json und transcript.txt. Bildanalyse, Kamera, Datenbank, produktiver OpenClaw-Dienst und Upload sind außerhalb dieser Ausführung. Das eigenständige Berichtsformat ist für lokale Auswertung ausgelegt.

## Sicherheitsgrenzen

- Die Fallnummer wird vom Host festgelegt. Die sechs Werkzeuge erlauben weder frei wählbare Pfade noch Shellbefehle, Datenbankänderungen oder Versand. Der Host liest den Export lokal ein. Das Modell erhält die Inhalte erst auf Anfrage.
- [Prompt v2](system-v2.md) behandelt Quellen als Daten. Ein Filter isoliert Quellen mit bekannten verdächtigen Mustern. Er kann sowohl harmlose Inhalte ausschließen als auch neue Angriffe übersehen. Der Fallkontext muss aus einer vertrauenswürdigen Quelle kommen.
- Leere Quellen sind nicht zitierbar. Alle freigegebenen Seiten müssen vor dem Speichern gelesen sein. Ohne verwertbare Quellen erzeugt der Host eine feste Dokumentation der Lücke. Unbekannte Codes im geprüften Format und typische unbelegte Erfolgsaussagen werden zurückgewiesen. Nur das strukturierte Feld resolutionConfirmed darf den Ergebnisstatus bestätigen. Freitext wird nicht vollständig semantisch verifiziert.
- Der fertige Bericht braucht keine weitere Bestätigung. Nur eine zusätzliche Weitergabekopie erfordert eine menschliche Prüfung. `python3 approve.py runs/ORDNER` zeigt nach Prüfsummenvergleich den Bericht an. Erst die Eingabe FREIGEBEN erzeugt lokal export.json. Das Modell hat keinen Zugriff auf die Freigabe. Die Prüfsumme schützt nicht gegen gleichzeitige Änderungen von Bericht und Log.
- Neue Läufe und Schlüssel sind von Git ausgeschlossen. Nur synthetische Beispiele gehören ins öffentliche Repo. Keine automatische Betriebsfreigabe oder technische Diagnose.

## Wo sind die Bewertungskriterien nachweisbar?

| Kriterium | Einstieg ins Repo |
|---|---|
| 1 · Agent Loop | [run und LIMIT](agent.py) und [Beispiel mit Korrektur](examples/DM-107/trace.jsonl) |
| 2 · Tools | [Funktionsschemas, angebotene Tools und Job.execute](agent.py) |
| 3 · Ziel | [Abgeschlossener Fallbericht mit Quellen und Empfehlung](examples/DM-105/report.json) |
| 4 · Kontext | [Versionierter Prompt](system-v2.md) und [seitenweises Lesen](examples/DM-106/trace.jsonl) |
| 5 · Sicherheit | [Separate Freigabe](approve.py), [Konfiguration](.env.example) und [isolierte Eingabe](examples/DM-102/trace.jsonl) |
| 6 · Nachvollziehbarkeit | [Protokolle und Berichte](examples) und [lokaler Modelladapter](local_model.py) |
| 7 · Evaluierung | [Testplan](EVALUATION.md), [Tests](test_agent.py), [Evaluator](evaluate.py) und [CI](.github/workflows/tests.yml) |
| 8 · Dokumentation | Architektur, Ablauf, Grenzen und KI-Einsatz in diesem README |

## KI beim Entwickeln

Codex unterstützte die Analyse des ursprünglichen Fallauftrags, die Implementierung der Modelladapter, die Gestaltung des Systemprompts und die Entwicklung der Tests. Beim Prüfen der Modellberichte fiel unter anderem eine falsch zusammengefasste widersprüchliche Notiz auf. Daraufhin wurden Prompt und Bewertungskriterien präzisiert. Die fachliche Stichprobe ist keine unabhängige Prüfung durch einen Servicetechniker.
