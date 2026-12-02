# Shop-Monitor Super.Natural

Automatisches Kontrollsystem für den Shopware-6-Shop **supernatural-merino.com**.
Läuft kostenlos in GitHub Actions, unabhängig von Laptop und Claude-Account.

## Was wird geprüft?

| Rhythmus | Prüfung | Typische Befunde |
|---|---|---|
| **stündlich** | Erreichbarkeit: Startseiten DE/AT/CH/EU/Root, Warenkorb, Login, Hilfe, Rechtsseiten, SSL, Antwortzeit, Fehlerquote des Laufs | Shop down, 5xx, sehr langsam, Teilausfall |
| stündlich | **User Journey ohne Bestellung:** Startseite → Navigation → Kategorien → Suche → Topseller (Preis, Bilder, Größen, lieferbar) → Warenkorb → Checkout (Gast) → Links/Teaser → Rechtsseiten | Suche 0 Treffer, Warenkorb kaputt, Topseller 404 (KRITISCH) |
| stündlich | **Link-Check** Startseiten + Hauptkategorien mit Fundstelle („Bild-Slider FW 2026, Slide 4“) | kaputter Teaser, Weiterleitung, Nebenvariante einer URL |
| stündlich | **SEO-Wächter:** noindex, Canonical, hreflang auf Startseiten, Kategorien, Topsellern; Diff von robots.txt und Sitemap-Indizes | Shop auf noindex, robots.txt geändert, hreflang falsch |
| stündlich | **Preise & Inhalte:** 0 €, Streichpreis, Rabatt-Badge, CHF/€ je Storefront, „inkl. MwSt.“, abgelaufene Aktionen | falscher Rabatt, Black Friday nach Ende sichtbar |
| alle 3 Stunden | **Alle Menü-Kategorien** (Artikel gezählt) und **jede dort verlinkte Produktseite** | Kategorie leer/Einbruch, Produktseite 404 |
| jeder Lauf | **Einbruch-Erkennung** gegen den Median der letzten 7 Tage | Artikel-URLs −50 % → KRITISCH |
| **täglich** | Crawl aller Sitemap-URLs inkl. interner Links | 404/5xx, kaputte Links, noindex in Sitemap |
| täglich | Echter Chrome (Desktop + iPhone): Cookie-Banner, „In den Warenkorb“, JS-Fehler; Core Web Vitals | Button tot, LCP schlecht |
| täglich | **Technik & Recht von außen:** Soft-404, Debug-Pfade, Security-Header, Sprach-Weiterleitungen, Domain-Ablauf, MX/SPF/DMARC, EU-OS-Link, Änderungen an Rechtstexten | `/.env` offen, Domain läuft ab, SPF fehlt |
| täglich | **Screenshots** jeder kaputten Link-Stelle, rot markiert, fürs Dashboard | – |

**Dashboard:** Jeder Lauf schreibt in das Google Sheet „Super.Natural Shop-Monitor (Daten fürs Dashboard)“.
Das Claude-Dashboard „Super.Natural Shop-Monitor“ liest es und zeigt in der Kopfzeile, wie alt die Daten sind (rot = Monitor läuft nicht).

**Benachrichtigung (öffentliches Repo):** Mail per SMTP, **nur bei neuen Befunden** ab Stufe HOCH, dazu eine tägliche Zusammenfassung.
Zusätzlich optional ein Lebenszeichen an healthchecks.io: Bleibt es aus, mailt der Dienst („Monitor läuft nicht“).
GitHub-Issues sind im öffentlichen Repo abgeschaltet, weil sie für alle sichtbar wären.

**Ohne Nebenwirkungen:** keine Bestellungen, der Testwarenkorb wird geleert, Tracking wird im Browser-Test blockiert,
Cookie-Banner wird abgelehnt.

---

## Einrichtung als öffentliches Repo (ca. 30–45 Minuten)

**Warum öffentlich?** Öffentliche Repos haben unbegrenzte kostenlose Actions-Minuten. Der Monitor braucht ca. 5.000 Minuten
im Monat, privat gibt es nur 2.000 gratis.

**Was ist öffentlich sichtbar, was nicht?**
- sichtbar: der Code und `config.yaml` (welche Seiten geprüft werden), ob ein Lauf grün/rot war, die Lauf-Logs
- **nicht** sichtbar: alle Zugangsdaten (GitHub Secrets), die Sheet-ID (Secret), die Befunde selbst
  (stehen nur im Google Sheet, im Dashboard und in deinen Mails; das Log zeigt nur Zahlen, Report-Dateien werden nicht hochgeladen)

1. **GitHub-Account** anlegen bzw. einloggen.
2. **Neues Repository, Sichtbarkeit „Public“**, z. B. `supernatural-shop-monitor`.
3. **Dateien hochladen:** alle Dateien und Ordner hineinziehen, auch `.github` (Mac: versteckte Ordner mit `Cmd+Shift+.` zeigen) → „Commit changes“.
4. **Secrets anlegen** (Settings → Secrets and variables → Actions → New repository secret), siehe Tabelle unten.
5. **Actions → „Shop-Monitor stündlich“ → „Run workflow“**. Nach ca. 5 Minuten steht „💾 Ergebnisse gespeichert: Google Sheet“ im Log
   und das Dashboard zeigt „Daten von … (vor 2 min)“.
6. Dasselbe mit „Shop-Monitor täglich“ (ca. 25 Minuten).

### Secrets

| Secret | Pflicht? | Wofür |
|---|---|---|
| `MONITOR_SHEET_ID` | **ja** | ID des Sheets „Super.Natural Shop-Monitor“ (Teil der Sheet-URL zwischen `/d/` und `/edit`) |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | **ja** | Schreibzugriff aufs Sheet, siehe unten |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `ALERT_EMAIL_TO` | **ja** (im öffentlichen Repo der Alarmweg) | Mail bei neuen Befunden, z. B. über Brevo-SMTP oder ein Google-App-Passwort |
| `PSI_API_KEY` | empfohlen | Core Web Vitals. Google Cloud Console → „PageSpeed Insights API“ aktivieren → API-Key |
| `HEALTHCHECK_URL_HOURLY`, `HEALTHCHECK_URL_DAILY` | empfohlen | Ping-URLs von healthchecks.io (kostenlos): Mail, wenn der Monitor ausfällt |

### Google Sheet verbinden (Service-Account, ca. 10 Minuten)

1. [Google Cloud Console](https://console.cloud.google.com) → neues Projekt „shop-monitor“.
2. „APIs & Dienste“ → **Google Sheets API** aktivieren.
3. „IAM & Verwaltung“ → **Dienstkonten** → Dienstkonto anlegen (keine Rollen nötig) → Reiter „Schlüssel“ → Schlüssel hinzufügen → **JSON**.
4. Im Google Sheet auf **Freigeben** → die E-Mail des Dienstkontos (…@…iam.gserviceaccount.com) als **Bearbeiter** eintragen.
5. Kompletten Inhalt der JSON-Datei als Secret `GOOGLE_SERVICE_ACCOUNT_JSON` speichern. Danach die JSON-Datei löschen.

Hinweis Firmen-Account: Manche Google-Workspace-Richtlinien verbieten Dienstkonto-Schlüssel – dann IT fragen.

### Zeitplan bleibt aktiv

GitHub pausiert geplante Workflows in öffentlichen Repos nach 60 Tagen ohne Commit. Der Workflow „Zeitplan aktiv halten“
(`keepalive.yml`) schaltet die Monitor-Workflows deshalb am 1. jedes Monats automatisch wieder aktiv – ohne Commit.

### Umzug auf Firmen-Account (später)

Repo → *Settings → Transfer ownership* an die Firmen-Organisation. Secrets danach im neuen Repo neu setzen (werden nicht übertragen).

---

## Startdatum

In `config.yaml` steht `start_date: "2027-01-01"`. Vorher werden die geplanten Läufe sofort beendet (ca. 1 Minute pro Lauf, ohne Prüfung und ohne Alarm).
Manuelle Läufe über „Run workflow“ funktionieren immer – ideal zum Testen vorab. Zum Pausieren: Datum in die Zukunft setzen oder unter *Actions* den Workflow deaktivieren.

## Anpassen

Alles in **`config.yaml`** – kein Code nötig:
- `journey.topseller`: **im Januar durch die echten Topseller ersetzen** (die aktuellen sind Platzhalter)
- `key_pages`, `legal_pages`, `journey.categories`: Seiten ergänzen/entfernen
- `thresholds`: ab wann etwas „langsam“ ist usw.
- `metrics.rules`: ab wie viel Prozent Einbruch eine Kennzahl HOCH bzw. KRITISCH wird (z. B. Artikel-URLs, Kategorien)
- `kategorien`: zusätzliche oder ignorierte Kategorien, wie oft gezählt wird
- `alerts.email_min_severity`: ab welcher Stufe eine Mail kommt (nur neue Befunde); `alerts.repo_oeffentlich` nur auf `false` setzen, wenn das Repo privat ist (dann zusätzlich GitHub-Issues)
- `inhalt.kampagnen`: Aktionsbegriffe und ihr letzter gültiger Tag
- `seo.hreflang_erwartet`: welche hreflang-Codes vorhanden sein müssen

Lokal testen (Python 3.11+): `pip install -r requirements.txt && python run.py --suite hourly --no-alert`
Offline-Test gegen Testserver: `python tests/mock_shop.py 8765 &` und `python run.py --suite hourly --base-url http://127.0.0.1:8765 --no-alert`

## Gut zu wissen

- **Bot-Schutz:** Blockt die Firewall des Hostings GitHub-Server, meldet der Monitor „blockiert (403/429)“.
  Dann Hosting bitten, den User-Agent `SuperNatural-ShopMonitor` freizugeben.
- **Kosten:** 0 € im öffentlichen Repo (unbegrenzte Actions-Minuten). Verbrauch zur Info: ca. 5.000 Minuten im Monat
  (stündlich ~5 Min., alle 3 Stunden ~9 Min., täglich ~25 Min.). Wird das Repo privat, reicht das Freikontingent nicht.
- **Zeitplan:** GitHub startet geplante Läufe manchmal einige Minuten verspätet. Für Ausfall-Alarm im Minutentakt
  zusätzlich einen kostenlosen Uptime-Dienst (z. B. UptimeRobot) auf die Startseite setzen.
- **Grenzen:** Der Checkout wird bis zur Gast-Registrierung geprüft, nicht Zahlarten und Bestellabschluss
  (dafür wären Testbestellungen nötig – mit Buchhaltung/Lager abstimmen).
