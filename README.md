# Soly-Ingestion

Der Service spielt JSONL-Sensordaten nach Ereignisvertrag v1 in Kafka ein.
Er ist als Git-Submodule unter `Soly/ingestion/` eingebunden.

## JSONL-Replay

Nach `dev.sh setup` kann der synthetische Datensatz in ein vorab angelegtes
Kafka-Topic geschrieben werden. Das Beispiel verwendet einen lokalen Broker
und ein eigenes Topic für den Testlauf.

```bash
.venv/bin/python -m soly_ingestion.replay \
  --input examples/replay/events.jsonl \
  --metadata examples/replay/metadata.json \
  --profile contracts/v1/examples/sensor-profile.json \
  --installation-id demo_001 --broker localhost:9092 --topic soly-replay-demo \
  --start 2026-10-06T11:00:00Z --end 2026-10-06T11:00:20Z \
  --speed 0 --drain-ticks 2
```

In PowerShell nach `dev.ps1 setup` steht der Einstieg auch als
`& .\.venv\Scripts\python.exe -m soly_ingestion.replay --help` bereit. Im
Laufzeitimage lässt sich das Modul mit `python -m soly_ingestion.replay`
aufrufen. Eingabe und Profil bei Bedarf schreibgeschützt einbinden.

- Die Eingabe akzeptiert JSONL und gzip-komprimiertes JSONL (`.gz`).
  Legacy-Zeilen benötigen eine v1-Metadatendatei. Ihre Snapshot-Zeilen sind
  physische, bei 1 beginnende Zeilennummern. Initialisierungs-Snapshots
  verwenden den Replay-Start als Gültigkeitsgrenze. Das Sensorprofil muss
  dieselbe Anlagenkennung wie die vertrauenswürdige CLI-Konfiguration tragen.
- Die halboffenen Grenzen `[start, end)` gelten für die effektive Gültigkeit
  (`ts` bei einer Änderung, `valid_from` bei einem Snapshot). Auch Zeilen
  außerhalb des Bereichs werden validiert. Der Snapshot behält seinen
  ursprünglichen Messzeitpunkt im kanonischen UTC-Format.
- `--speed 0` sendet ohne künstliche Wartezeit. Positive Werte skalieren die
  Wartezeit seit dem Replay-Start, etwa `1` für Echtzeit. Die Reihenfolge der
  Messzeilen bleibt erhalten. Bei aufsteigender Eingabe werden Messungen auf
  einem Rasterpunkt vor dessen Tick gesendet.
- Ticks liegen alle 10 Sekunden auf dem UTC-Raster. `--drain-ticks` ergänzt
  höchstens 360 Rasterpunkte ab dem ersten Rasterpunkt bei oder nach `end`.
  Der Nachlauf sendet ausschließlich Ticks. Den tatsächlichen Flink-Wasserstand
  und Fensterabschluss prüft später der Processing-Job.
- `--timeout` begrenzt die Zustellfrist, die Wartezeit bei voller Queue und
  die abschließende Bestätigungsphase pro Vorgang (Standard 10 Sekunden).
  Exitcode `0` setzt einen gültigen vollständigen Eingabelauf und bestätigte
  Zustellungen voraus. Exitcode `1` steht für einen Laufzeitfehler und `2`
  für ungültige CLI-Argumente. Bei einem Fehler kann Kafka bereits einen
  Teil des Laufs gespeichert haben. Für einen Wiederholungsversuch ein neues
  Topic oder eine isolierte Umgebung verwenden. Live-, historische und
  Testläufe erhalten eigene Topics oder Umgebungen.

Der Broker-Test legt zwei eindeutige Topics auf einem dafür vorgesehenen
Testbroker an. Er liest bei Geschwindigkeit 0 und 50 jeweils drei Messungen
und vier Ticks zurück und prüft Reihenfolge, Schlüssel und Payloads. Mit
`SOLY_REPLAY_TEST_BROKER=localhost:9092 ./dev.sh check` wird er zusammen mit
den Offline-Prüfungen ausgeführt. In PowerShell zuerst
`$env:SOLY_REPLAY_TEST_BROKER = 'localhost:9092'` setzen, dann
`.\dev.ps1 check` aufrufen. Die Topics verbleiben auf dem Testbroker.

## Entwicklungsbefehle

Voraussetzung für lokale Entwicklung: **Python 3.12.x**. `dev.sh` (POSIX-Shell unter Linux) und `dev.ps1`
(Windows PowerShell 5.1 oder PowerShell 7) delegieren an `scripts/dev.py` mit
Python-Standardbibliothek. Lokal sind alle 3.12-Patchversionen zugelassen.
**CI und Docker bleiben auf Python 3.12.15 festgelegt**; Locks und Image-Pins
werden nicht verändert. Jeder Checkout besitzt eine eigene `.venv`; Aktivierung
ist unnötig. Die Befehle bestimmen den Repository-Pfad selbst. Auch ein Aufruf aus
einem anderen Verzeichnis oder ein Checkout-Pfad mit Leerzeichen funktioniert:

```bash
"/pfad mit Leerzeichen/Soly-Ingestion/dev.sh" setup
"/pfad mit Leerzeichen/Soly-Ingestion/dev.sh" check
```

Im Repository unter Unix:

```bash
./dev.sh setup
./dev.sh check
./dev.sh format
```

Unter Windows PowerShell (mit Python 3.12.x):

```powershell
.\dev.ps1 setup
.\dev.ps1 check
.\dev.ps1 format
# Aus einem anderen Verzeichnis:
& 'C:\Projekte mit Leerzeichen\Soly-Ingestion\dev.ps1' check
```

| Befehl | Wirkung |
|---|---|
| `setup` | Erstellt oder verwendet `.venv`, installiert vorhandene Hash-Locks und prüft Abhängigkeiten. Erneut ausführbar; keine Lock-Neuauflösung. |
| `check` | `pip check`, pytest, Ruff-Linting, Ruff-Formatprüfung und mypy einschließlich `scripts/`; stoppt beim ersten Fehler. |
| `format` | Schreibt ausdrücklich Ruff-Formatänderungen in Projektdateien. |
| `docker-smoke` | Baut `linux/amd64` als `soly-ingestion:dev-smoke` und führt den vorhandenen isolierten Container-Smoke-Test aus. |

`check` formatiert keine Dateien und legt Tool-Caches/Bytecode nicht im Checkout
an. Externe Fehlercodes werden weitergegeben. Kein Befehl aktualisiert Submodule,
löscht lokale Daten oder verändert globale Systemeinstellungen.

`docker-smoke` überspringt die lokale `.venv` und verwendet einen Host-Interpreter;
`SOLY_PYTHON` bleibt als ausdrückliche Vorgabe vorrangig.

Interpreterwahl: `SOLY_PYTHON` (ein vollständiger Dateipfad, keine zusätzlichen
Argumente), vorhandene `.venv`, dann `python3.12`/`python3`/`python` unter Unix;
PowerShell versucht vor den Python-Befehlen zusätzlich `py -3.12`. Eine ungeeignete
Python-Version oder unvollständige `.venv` führt zu einem Hinweis, nicht zum
Löschen/Ersetzen. Bei Bedarf die vorhandene Umgebung zuerst selbst prüfen und
beiseitelegen. Einen bestimmten Interpreter auswählen:

```bash
SOLY_PYTHON='/pfad zu Python/bin/python3.12' ./dev.sh setup
```

```powershell
$env:SOLY_PYTHON = 'C:\Pfad zu Python\python.exe'
.\dev.ps1 setup
```


**Unter Linux und Windows getestet:** Die Entwicklungsbefehle verwenden lokal
Python 3.12.x und dieselben Hash-Locks. Unter Linux laufen sie über `dev.sh`,
unter Windows über `dev.ps1` mit Windows PowerShell 5.1 oder PowerShell 7.
`dev.ps1` findet Python über `py -3.12`, sofern weder `SOLY_PYTHON` noch eine
vorhandene `.venv` Vorrang haben. Ergebnisse und Plattformen stehen im Abschnitt
[Validierung von SOLY-18](#validierung-von-soly-18).

Falls die lokale PowerShell-Richtlinie Skripte sperrt, die geltende Richtlinie
prüfen oder den Python-Einstieg direkt aufrufen; die Skripte ändern keine
Sicherheitseinstellungen und verwenden keinen Execution-Policy-Bypass:

```powershell
py -3.12 scripts/dev.py setup
& .\.venv\Scripts\python.exe scripts/dev.py check
```

Die CI nutzt `setup --use-current-python` und `check --use-current-python` mit dem
bereits durch Actions eingerichteten Python. Lokal erlaubt `setup` diese Option
nur in einer virtuellen Umgebung; außerhalb davon ist sie ausschließlich mit
`CI=true` vorgesehen. Normalerweise ohne diese Option arbeiten. Die Skripte und
Textdateien verwenden festgelegte Zeilenenden; Vertragsartefakte behalten über
`.gitattributes` ihre exakten Bytes.

`setup` installiert `requirements/dev.txt` mit
`--require-hashes --only-binary=:all:`, danach das eigene Paket editierbar mit
`--no-deps --no-build-isolation -e ".[dev]"`. Das Paket löst keine weiteren
Abhängigkeiten auf. `.venv/`, Caches und Build-Artefakte bleiben ignoriert.

## Struktur

```text
src/soly_ingestion/  Python-Paket
tests/              Import-Smoke-Test und zukünftige Tests
docker/             Container-Smoke-Test
requirements/       Vollständige Lockdateien mit Hashes
.github/workflows/  GitHub-Actions-CI
Dockerfile          Mehrstufiger Paket-Build und Laufzeit-Image
pyproject.toml      Paketmetadaten, Abhängigkeiten und Werkzeugkonfiguration
```

## Docker

Alle Befehle benötigen nur einen Checkout von **Soly-Ingestion**, kein Hauptrepo,
keine `.venv`. Der Wrapper benötigt einen Python-Interpreter (empfohlen 3.12.15);
Voraussetzung ist eine laufende
Docker Engine. Die geprüfte Zielplattform ist **linux/amd64**; andere Plattformen
sind bisher nicht verifiziert.

```bash
./dev.sh docker-smoke
# PowerShell: .\dev.ps1 docker-smoke
```

Der Standardbefehl ist vorerst ein Smoke-Test, kein fachlicher Ingestion-Start.
Er prüft mit isoliertem Python (`-I`) die exakte Version **3.12.15**, den Import
von `soly_ingestion` aus `site-packages`, die installierten Paketmetadaten
und den Import von `confluent_kafka` samt Version **2.16.0**. Er gibt auch den
nativen librdkafka-Stand aus und verbindet sich mit keinem Kafka-Broker.
Es werden keine Verzeichnisse eingebunden; der Test läuft unter einer unprivilegierten
UID außerhalb des Quellbaums und benötigt weder Netzwerk noch Zugangsdaten.
Bei einem Fehler endet der Container mit einem Fehlercode.

Das Basis-Image ist in allen Build-Stufen über Tag und Digest fixiert:

```text
python:3.12.15-slim-bookworm@sha256:6a0e06f5ba0b373d051aabd3fffb9b873f27f9a2a3a14bcbe37dee6f0e3bbc70
```

Der Digest wurde am **23. Oktober 2026** mit `docker pull` ermittelt und auf
`linux/amd64` geprüft. Der Dockerfile baut zunächst mit den festgeschriebenen
Buildwerkzeugen ein Wheel. Das Laufzeit-Image installiert nur dieses Wheel und
die Laufzeitabhängigkeiten; Buildwerkzeuge und Testwerkzeuge werden nicht aus
der Build-Stufe übernommen. `pip check` kontrolliert die Installation im Build.
Die `.dockerignore` lässt ausschließlich die benötigten Paket-, Lizenz-,
Lock- und Smoke-Test-Dateien zu. Git-Metadaten, virtuelle Umgebungen, Caches,
lokale Secrets und generierte Datensätze gelangen dadurch nicht in den Build-Kontext.

## Abhängigkeiten reproduzieren und aktualisieren

`pyproject.toml` enthält die direkten Paketabhängigkeiten sowie pytest **9.1.1**,
Ruff **0.17.2** und mypy **2.4.0**. Die Lockdateien fixieren zusätzlich die
transitiven Abhängigkeiten und erlaubten Download-Hashes:

- `requirements/build.txt`: pip, setuptools, wheel und deren Abhängigkeiten;
  direkte Vorgaben in `requirements/build.in`.
- `requirements/runtime.txt`: Laufzeitabhängigkeiten aus `pyproject.toml`.
  Enthält insbesondere `confluent-kafka==2.16.0`. Das manylinux-Wheel enthält
  die benötigte librdkafka; zusätzliche native Pakete waren auf der Zielplattform
  nicht erforderlich.
- `requirements/dev.txt`: Build- und Testwerkzeuge einschließlich transitiver
  Abhängigkeiten aus `pyproject.toml` und `requirements/dev.in`.
  Colorama ist auch unter Linux enthalten, damit die pytest-Abhängigkeit für
  Windows im Lockstand erfasst ist.

Bei Installationen werden nur Wheels mit passenden Hashes akzeptiert. Das eigene
Paket wird aus dem jeweiligen Git-Stand gebaut. Ein Lockstand fixiert die externen
Eingaben, garantiert jedoch keine bitweise identischen Docker-Layer oder Wheel-Zeitstempel.

Lockdateien werden bewusst mit **Python 3.12.15** und **pip-tools 7.5.2**
aktualisiert. Dafür eine separate Umgebung anlegen und aktivieren
(`python -m venv .venv-lock`, unter Unix `source .venv-lock/bin/activate`, unter Windows `.\.venv-lock\Scripts\Activate.ps1`), dann:

```bash
python -m pip install "pip-tools==7.5.2"
python -m piptools compile --generate-hashes --allow-unsafe --strip-extras --output-file requirements/build.txt requirements/build.in
python -m piptools compile --generate-hashes --allow-unsafe --strip-extras --output-file requirements/runtime.txt pyproject.toml
python -m piptools compile --generate-hashes --allow-unsafe --strip-extras --extra dev --output-file requirements/dev.txt pyproject.toml requirements/dev.in
```

Bestehende Pins werden dabei beibehalten, soweit sie die Vorgaben erfüllen.
Für gezielte Versionswechsel die Vorgaben ändern und bei Bedarf
`--upgrade-package PAKET` ergänzen. Danach den geänderten Lockstand prüfen,
die Entwicklungsumgebung frisch installieren, alle Prüfungen ausführen und das
Docker-Image erneut bauen. Bei neuen Laufzeitabhängigkeiten beide betreffenden
Lockdateien gemeinsam aktualisieren.

## GitHub Actions

Die CI läuft bei **jedem Push auf jeden Branch** sowie bei **Pull Requests nach
`main`**. Sie installiert Python **3.12.15**, die gehashten Entwicklungsabhängigkeiten
und das eigene Paket über `setup --use-current-python`. Danach führt
`check --use-current-python` dieselben Prüfungen wie lokal aus, einschließlich
der Typprüfung von `src`, `tests` und `scripts`. Die Python-Jobs laufen unter
Ubuntu 24.04 mit `dev.sh` und PowerShell 7 über `dev.ps1`, jeweils in einem
Checkout-Pfad mit Leerzeichen. Die lokalen Prüfungen unter Linux und Windows
sind im Abschnitt [Validierung von SOLY-18](#validierung-von-soly-18) dokumentiert.

**Docker-Build und Container-Smoke-Test laufen ausschließlich bei Pushes auf
`main`**, nachdem alle Python-Prüfungen erfolgreich waren. Auf Arbeitsbranches
und in Pull Requests wird kein Docker-Image gebaut. Ein fehlgeschlagener Build
oder Smoke-Test über `./dev.sh docker-smoke` lässt den Workflow fehlschlagen. Die Actions sind über Commit-IDs
fixiert; der Workflow besitzt nur `contents: read` und benötigt keine Secrets.
Images werden nicht in eine Registry veröffentlicht.


## Konfiguration und Zugangsdaten

Der Replay-Einstieg nutzt den lokalen Kafka-Listener über PLAINTEXT. Der
Container-Import-Smoke-Test läuft weiterhin ohne Netzwerkzugriff.


## Validierung von SOLY-18

**Unter Linux und Windows getestet**, Stand **19. November 2026**:

| Umgebung | Vollständiges `check` |
|---|---|
| Linux x86_64, Ubuntu 22.04.5 unter WSL2, Python 3.12.16; POSIX-Shell und PowerShell 7.5.4 | 33 Tests bestanden, pip check, Ruff und mypy erfolgreich |
| Windows 10 x86_64, Python 3.12.10; Windows PowerShell 5.1 und PowerShell 7.6.9 | 26 Tests bestanden, 7 Unix-Fälle übersprungen; pip check, Ruff und mypy erfolgreich |

Frische eigenständige Checkouts in Pfaden mit Leerzeichen wurden von außerhalb
des Repository-Verzeichnisses geprüft: `setup`, erneutes `setup` mit Erhalt der
`.venv`, `check` und `format` über beide Einstiege sowie `setup/check` mit
`--use-current-python`. Inhalt und Änderungszeit der Projektdateien blieben
unverändert. Die unter Windows übersprungenen Unix-Fälle bestanden unter Linux.

Der Kafka-Client confluent-kafka 2.16.0 und die native librdkafka 2.16.0
wurden unter Windows zusätzlich mit isoliertem Python erfolgreich importiert.

Der aktuelle Container-Build und `docker-smoke` bestanden auf **linux/amd64**
mit Docker Engine 29.1.3 und der festgeschriebenen Laufzeit.

Hash-Locks, CI-Pins, Image-Digests und Vertragsartefakte blieben unverändert.
Die lokalen Paketmetadaten erlauben Python `>=3.12,<3.13`; CI und Container
verwenden weiterhin Python 3.12.15. macOS wurde nicht geprüft.

## Unterstützter Ereignisvertrag

Dieser Service unterstützt **Soly event contract v1**.

Prüft Rohereignisse und Sensorzuordnung, ergänzt die vertrauenswürdige Anlagenkennung, normalisiert die Zeitdarstellung und erzeugt Kafka-Messungen sowie Ticks.
Der JSONL-Replay implementiert diese Schnittstelle für synthetische und
historische Eingaben.

Die [maßgebliche Spezifikation](https://github.com/vegedy/Soly/blob/abd467e82f1bf57279ae3c14a01a765389daad90/docs/data-contract.md)
ist auf einen unveränderlichen, veröffentlichten Hauptrepo-Commit festgeschrieben.
[contracts/v1/](contracts/v1/) enthält eine identische lokale Kopie aller Schemata,
des Sensorkatalogs und der synthetischen Beispiele. Der eigenständige Checkout
benötigt dafür weder das Hauptrepo noch benachbarte Services.
[contracts/provenance.json](contracts/provenance.json) nennt unterstützte Version,
Herkunftsrepository, vollständigen Commit und SHA-256-Prüfsummen aller Dateien.
Es gibt keine Schema-Downloads beim Start und keine Laufzeitimporte aus Submodulen.

Veröffentlichte v1-Artefakte bleiben unverändert. Änderungen am Vertragsverhalten
benötigen eine neue Version; unbekannte Versionen werden künftig ausdrücklich
abgelehnt. Eine Vertragsaktualisierung übernimmt alle Artefakte und das
Herkunftsmanifest gemeinsam und wird mit den zentralen Vertragsprüfungen geprüft.
Der abschließende Hauptrepo-CI-Lauf kontrolliert die Kopie und ihre Herkunft.

## Mitarbeit und Arbeitsregeln

[AGENTS.md](AGENTS.md) enthält die kurzen Arbeitsregeln für diesen eigenständigen
Service. Die zentrale [Beitragsanleitung](https://github.com/vegedy/Soly/blob/main/CONTRIBUTING.md)
und der [Git-Workflow](https://github.com/vegedy/Soly/blob/main/Soly-Issue-und-Git-Workflow.md)
erklären Issues, SOLY-Branches, Service-PRs und die anschließende Submodule-Integration.
Die [Technologieentscheidungen](https://github.com/vegedy/Soly/blob/main/Soly-Technologieentscheidungen.md)
unterscheiden historische Auswahl und implementierten Stand.

Die CI prüft zusätzlich den lokalen Setup-Weg in einem frischen Checkout mit
Leerzeichen: Unix-Setup, erneutes PowerShell-Setup mit Erhalt der bestehenden
`.venv`, danach `check` über beide Einstiege ohne `--use-current-python`.
Alle Aufrufe dieses Jobs erfolgen außerhalb des Checkout-Verzeichnisses.
