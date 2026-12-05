# Setup-Anleitung

**Zwei Modi:**
- **Manueller Upload (Start):** Nur Schritt 3, 4 und 6 nötig. Du bekommst pro Video
  eine Mail mit Download-Link (Video, Thumbnail, Titel, Beschreibung, Tags) und
  lädst selbst hoch.
- **Automatischer Upload (später):** Zusätzlich Schritt 1 und 2. Sobald die drei
  `YT_...`-Secrets gesetzt sind, lädt die Pipeline selbst privat hoch.

Einmalig ca. 1-2 Stunden. Danach entsteht jeden Morgen automatisch ein Video; du
bekommst pro Video eine GitHub-Mail und schaltest es in YouTube Studio auf
öffentlich.

## 0. Überblick: was du anlegst

| Was | Wofür | Kosten |
|---|---|---|
| GitHub-Konto + **öffentliches** Repo | Code, Zeitplan, Rechenzeit | 0 (öffentliche Repos: Actions-Minuten unbegrenzt) |
| Google AI Studio API-Key | Skripte schreiben (Gemini) | 0 (Free Tier) |
| Groq API-Key (optional, empfohlen) | Ersatz-LLM, wenn Gemini limitiert | 0 |
| Pexels API-Key | Stockvideos | 0 |
| Pixabay API-Key (optional) | weitere Stockvideos | 0 |
| YouTube-Kanal + Google-Cloud-Projekt | Upload | 0 |

Kein Schritt verlangt eine Kreditkarte. Falls doch eine Seite danach fragt,
abbrechen und melden.

## 1. YouTube-Kanal (nur für automatischen Upload; den Kanal brauchst du natürlich trotzdem)

1. Kanal mit einem Google-Konto anlegen (am besten ein separates Konto nur für das Projekt).
2. Kanal per Telefon verifizieren: https://www.youtube.com/verify
   (nötig für eigene Thumbnails und Videos über 15 Min.)

## 2. Google Cloud: YouTube-Upload freischalten (nur für automatischen Upload)

1. https://console.cloud.google.com → neues Projekt anlegen.
2. "APIs & Services" → "Library" → **YouTube Data API v3** → aktivieren.
3. "OAuth consent screen" (heisst evtl. "Google Auth Platform"):
   - User type: **External**
   - App-Name beliebig, deine E-Mail eintragen
   - Scopes: nichts hinzufügen nötig
   - **Publishing status auf "In production" setzen.** Wichtig: Im Modus
     "Testing" läuft der Token nach 7 Tagen ab und die Automation bricht jede
     Woche. Eine Google-Prüfung ist für den Eigengebrauch nicht nötig; du
     klickst beim Login einmal "Advanced → Go to (unsafe)" weg.
4. "Credentials" (bzw. "Clients") → "Create credentials" → "OAuth client ID":
   - Application type: **Web application**
   - Authorized redirect URIs → "Add URI": `https://developers.google.com/oauthplayground`
   - Erstellen. Client ID und Client Secret notieren (das sind `YT_CLIENT_ID` und `YT_CLIENT_SECRET`).
5. Refresh-Token holen, ganz im Browser:
   - https://developers.google.com/oauthplayground öffnen
   - Zahnrad oben rechts → "Use your own OAuth credentials" anhaken → Client ID + Secret einfügen
   - Links unten ins Feld "Input your own scopes" eintragen:
     `https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube`
   - "Authorize APIs" → mit dem Kanal-Konto anmelden → Kanal wählen → Warnung "unverified app":
     "Advanced" → "Go to ... (unsafe)" → erlauben
   - "Exchange authorization code for tokens" klicken
   - Den **Refresh token** kopieren: das ist `YT_REFRESH_TOKEN`
   - Alternative mit Python: `scripts/auth_setup.py` (braucht einen Client vom Typ "Desktop app")

Hinweis: Uploads aus ungeprüften API-Projekten sind immer privat (deshalb Plan C).
Willst du das später ändern, gibt es das "YouTube API Services Audit"-Formular.

## 3. API-Keys holen

- Gemini: https://aistudio.google.com/apikey → "Create API key"
- Groq: https://console.groq.com/keys
- Pexels: https://www.pexels.com/api/ → Konto → Key
- Pixabay: https://pixabay.com/api/docs/ (Key steht nach Login auf der Seite)
- Cloudflare (KI-Gemälde, gratis Tageskontingent): https://dash.cloudflare.com → Account anlegen.
  Account ID steht auf der Übersicht (oder in der URL). Token: My Profile → API Tokens →
  Create Token → Vorlage "Workers AI". Ohne diese zwei Secrets nimmt die Pipeline echte
  Gemälde von Wikimedia Commons statt KI-Bildern.

## 4. GitHub-Repo

1. Neues **öffentliches** Repo anlegen und diesen Code hineinpushen.
   (Öffentlich ist ok: Keys liegen nie im Code, nur in den Secrets.)
2. Settings → Secrets and variables → Actions → "New repository secret", für jeden:
   `GEMINI_API_KEY`, `GROQ_API_KEY`, `PEXELS_API_KEY`, `PIXABAY_API_KEY`, `CF_ACCOUNT_ID`, `CF_API_TOKEN`,
   `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`
3. Settings → Actions → General → "Workflow permissions" → **Read and write permissions**.
4. Repo → "Watch" → mindestens "Issues" aktivieren, damit die Mails ankommen.

## 5. Musik (optional, einmalig)

YouTube Studio → Audio-Mediathek → 5-10 ruhige, dunkle Ambient-Tracks
(Lizenz "Keine Quellenangabe erforderlich") herunterladen und nach
`assets/music/` committen.

## 6. Erster Lauf

Actions → "Produce video" → "Run workflow" → Häkchen **Upload aus** → Run.
Nach ca. 20-40 Min. liegt das Video als Artefakt im Lauf zum Download.
Anschauen, Feedback geben, Prompts anpassen. Wenn es passt: nochmal mit
Upload an. Ab dann läuft der Zeitplan (täglich 09:17 Schweizer Winterzeit, 10:17 Sommerzeit) selbst.

## Dein Wochenablauf danach

Pro Tag entsteht 1 Video, hochgeladen werden nur die besten 3 pro Woche.
Die anderen verwirfst du (Issue schliessen). Downloads bleiben 14 Tage, du
kannst also am Ende der Woche in Ruhe auswählen.

Manueller Upload:
1. Mail "Ready: ..." kommt. Darin: Download-Link und Titel/Beschreibung/Tags zum Kopieren.
2. Zip laden, Video anschauen. Gefällt es nicht: Issue schliessen, nichts hochladen.
3. YouTube Studio → Erstellen → Video hochladen → Titel, Beschreibung, Tags,
   Thumbnail einfügen. Bei "Veränderte oder synthetische Inhalte" ist für diese
   Videos "Nein" in der Regel korrekt (keine realistisch wirkenden gefälschten
   Personen oder Ereignisse); im Zweifel "Ja".
4. Issue schliessen.

Automatischer Upload:
1. Mail kommt mit Link zu YouTube Studio.
2. Video anschauen, auf "Öffentlich" stellen, Issue schliessen.

Downloads werden nach 14 Tagen gelöscht.

## Wenn etwas kaputtgeht

- GitHub mailt dir bei jedem fehlgeschlagenen Lauf.
- Im Lauf unter "Artifacts" liegen `run.log` und `state.json`: Damit sieht
  man genau, welche Stufe gescheitert ist.
- Typische Ursachen: abgelaufener/gesperrter API-Key, geänderter Modellname
  (→ `config.yaml`, Abschnitt `llm.models`), YouTube-Token widerrufen
  (→ Schritt 2.5 wiederholen).

## Was du anpassen kannst, ohne Code zu verstehen

- `config.yaml`: Stimme, Länge, Zeitplan-Parameter, Kritiker-Strenge
- `pipeline/prompts/*.md`: der Stil und das Verhalten jedes Agenten
- `pronunciations.yaml`: falsch ausgesprochene Sanskrit-Wörter
- `.github/workflows/produce.yml`, Zeile `cron`: Wochentage/Uhrzeit (UTC)
