![Pocket Archive](docs/pocket-archive-logo.svg)

# Pocket Archive

Pocket Archive is a local-first library for recordings from the Pocket AI recorder by HeyPocket. It uses Pocket's official public API to download recordings to your own computer and organize them in ordinary folders. Downloaded speech audio is compressed to mono AAC (`.m4a`) by default—32 kbps, about 14 MB per hour—using ffmpeg when installed or macOS `afconvert` otherwise (ffmpeg is required for compression on Windows/Linux; without it, audio is kept in Pocket's original format). Settings can change the bitrate, disable compression, or compress audio already in the library.

It is intentionally simple and local-first: Python 3 standard library only, no account with this app, no cloud database, and no build step.

![Pocket Archive library view with sample data](docs/pocket-archive-screenshot.png)

## What it keeps

For each recording, Pocket Archive saves a folder containing as many of these as Pocket makes available:

- `audio.mp3` or Pocket's original audio format
- `summary.md`
- `action-items.md`
- `transcript.md`, `transcript.txt`, and `transcript.json`
- `metadata.json` and `pocket.json` (Pocket's response, with expiring audio URLs removed)
- `notes.md` for your own notes
- `mind-map.json` when Pocket provides a mind map

Recordings are organized as:

```text
~/PocketArchive/
  Inbox/
    2026/
      2026-12/
        2026-12-11_1830_meeting-title__abcd1234/
          audio.mp3
          summary.md
          transcript.md
          transcript.txt
          action-items.md
          notes.md
          metadata.json
```

You can create local folders such as `Work`, `Clients`, `Family`, or `Ideas` and move recordings into them. Pocket folders—including empty ones—are created locally during sync, and recordings moved between Pocket folders follow that move unless you have deliberately placed them in a different local folder. Local folders, tags, favorites, notes, title edits, and action-item completion are preserved across syncs.

## Run it on a Mac

1. Unzip `pocket-archive.zip`.
2. Move the `pocket-archive` folder somewhere permanent, such as your home folder.
3. Double-click `start.command`.
4. Open <http://127.0.0.1:8766> if your browser does not open automatically.
5. In Pocket, go to **Settings → Developer → API Keys** and create a personal API key. Choose read-only access if Pocket offers that choice.
6. In Pocket Archive, open **Settings**, paste the key, test the connection, save, and choose **Sync now**.

If macOS says Apple could not verify `start.command` is free of malware, that is Gatekeeper blocking an unsigned downloaded script; it does not mean malware was found. After trying to open it once, go to **System Settings → Privacy & Security**, scroll to **Security**, choose **Open Anyway** beside `start.command`, authenticate, and confirm **Open**. You should only need to do this once.

Alternatively, open Terminal, type `cd `, drag the `pocket-archive` folder into Terminal, press Return, and run:

```bash
xattr -d com.apple.quarantine start.command
chmod +x start.command
./start.command
```

If macOS says `start.command` is not executable, open Terminal in the app folder and run:

```bash
chmod +x start.command
./start.command
```

You can also run it directly:

```bash
python3 server.py
```

## Run it on Windows

Pocket Archive runs on Windows with Python 3. It has no third-party Python dependencies.

1. Install Python 3 from <https://www.python.org/downloads/windows/>. During setup, select **Add python.exe to PATH**. The `py` launcher included with the official installer also works.
2. Download and unzip the Pocket Archive release, or clone this repository.
3. Move the `pocket-archive` folder somewhere permanent, such as `C:\Users\YourName\pocket-archive`. Avoid leaving it in Downloads if you plan to keep using it.
4. Double-click **`start.bat`**. A Command Prompt window opens, Pocket Archive starts, and your browser should open <http://127.0.0.1:8766>. Keep the Command Prompt window open while you use the app; press **Ctrl+C** there to stop it.
5. If Windows SmartScreen warns about an unrecognized app/script, choose **More info → Run anyway** only if you downloaded Pocket Archive from a source you trust.
6. In Pocket, go to **Settings → Developer → API Keys** and create a personal API key. Choose read-only access if Pocket offers that choice.
7. In Pocket Archive, open **Settings**, paste the key, test the connection, save, and choose **Sync now**.

By default, recordings are saved under `%USERPROFILE%\PocketArchive` (for example `C:\Users\YourName\PocketArchive`). You can change that in **Settings → Archive folder**; changing it points Pocket Archive at a different folder and does not move existing recordings.

### Windows audio compression

Audio compression on Windows requires **ffmpeg** on your `PATH`. Without ffmpeg, Pocket Archive still downloads and plays recordings, but keeps Pocket's original audio format instead of converting speech to smaller mono AAC `.m4a` files.

Install ffmpeg with Windows Package Manager, then restart Pocket Archive:

```powershell
winget install --id Gyan.FFmpeg -e
```

Verify it in a new Command Prompt or PowerShell window:

```powershell
ffmpeg -version
```

### Windows home-network access and firewall

Default access is this computer only. If you choose **Settings → Access → Home network**, save, and restart, Windows Defender Firewall may ask whether Python can communicate on private networks. Allow **Private networks** if you want to open Pocket Archive from your phone or another computer on your home Wi-Fi. Do not allow public networks unless you understand the risk: home-network mode has no login, so anyone who can reach the address can open the archive.

### Run it manually on Windows

From Command Prompt or PowerShell in the app folder:

```powershell
py -3 server.py
```

If the `py` launcher is unavailable:

```powershell
python server.py
```

Then open <http://127.0.0.1:8766>.

## First sync and historical recordings

The first sync asks Pocket for every recording visible to the API key, page by page. It downloads the detail, summary, transcript, action items, and audio for each one.

Pocket Archive can only retrieve material Pocket still makes available to your account/API key. If Pocket already deleted or expired a recording/summary before the first sync, the app cannot recreate it from Pocket. Once a recording has been downloaded, later Pocket retention expiry does **not** delete the local copy. If a later sync response no longer includes a summary or transcript, the existing local file is preserved.

## Using the library

- Search across titles, tags, summaries, transcripts, action items, and your notes.
- Filter by local folder, tag, favorites, missing files, or local trash.
- Play audio with speed controls and ±15 second jumps.
- Click a transcript segment to jump the audio to that moment.
- Check off action items locally.
- View Pocket mind maps in the **Mind map** tab; when Pocket does not provide one, Pocket Archive builds a collapsible outline from the summary and action items.
- Add private notes saved as `notes.md` in the recording folder.
- Download a recording bundle, summary, transcript, or audio file.
- Reveal the recording's folder in Finder (macOS), Explorer (Windows), or your file manager (Linux).
- Import exported Pocket audio/summary/transcript files manually if API access is unavailable on your plan.

## Google Docs integration

Pocket Archive can mirror each summary into Google Drive as a native Google Doc, organized as:

```text
Pocket Archive/
  <local folder>/
    <year>/
      <year-month>/
        YYYY-MM-DD — Recording title
```

Each Doc contains the summary, action items, mind-map outline, and your local notes. Including the full transcript is optional in Settings. Re-syncing updates the same Google Doc instead of creating duplicates, and moving a recording to another local folder moves its Doc on the next Google sync. You can sync one recording from its detail view, sync the selected folder, sync everything, or enable automatic Google sync after each Pocket sync.

Google requires each local app to use its own OAuth client, so setup is one-time:

1. In Pocket Archive **Settings → Google Docs**, choose **Create Google OAuth client**.
2. In Google Cloud, create/select a **Personal mode** project and choose application type **Desktop app**.
3. Download the client JSON, return to Pocket Archive, and choose **Import client_secret JSON**. You can also paste the client ID and secret manually.
4. Enable the **Google Drive API** in that project if Google did not enable it automatically.
5. Open **Google Auth Platform → Data Access**, choose **Add or remove scopes**, add `https://www.googleapis.com/auth/drive.file`, and save. Without this scope, Google sign-in can succeed while Drive sync fails with “insufficient authentication scopes.”
6. Choose **Connect Google** and approve access. If you already connected without the scope, add it, then Disconnect and Connect Google again so Google mints a new token.

Google requires the OAuth client to exist before an app can launch OAuth sign-in; signing in with a Google username/password authorizes that client but does not create or return a client ID/secret.

Pocket Archive requests only the narrow `https://www.googleapis.com/auth/drive.file` scope. That lets it create and update the folders and Docs it creates; it does not grant access to the rest of your Drive. OAuth tokens and the client secret stay in the local `config.json` beside `server.py`; never commit or share that file. Disconnecting removes the saved Google tokens locally but does not delete Docs already created.

## Settings and privacy

- Default access is `127.0.0.1` only: this computer, not your home network. To use it from a phone or another computer on your Wi-Fi, choose **Settings → Access → Home network**, save, and restart Pocket Archive. Settings and the startup banner show the LAN URL (for example `http://192.168.1.50:8766`). There is no login in home-network mode, so anyone on that network can open the archive.
- The Pocket API key and any Google OAuth client secret/tokens are stored in `config.json` beside `server.py`, with owner-only permissions where the operating system supports them. Do not share that file or commit it to Git.
- The default archive is `~/PocketArchive`. Back it up with Time Machine or your normal backup.
- Home-network access can be enabled in Settings, but there is no login. Anyone on the LAN could then read the archive, so leave it off unless you specifically want phone/tablet access at home.
- Moving a recording to Pocket Archive trash only affects the local copy. It does not change Pocket, and sync will not recreate it until you restore it.

## API used

Pocket Archive uses Pocket's official public API:

- `GET https://public.heypocketai.com/api/v1/public/recordings`
- `GET https://public.heypocketai.com/api/v1/public/recordings/{id}`
- `GET https://public.heypocketai.com/api/v1/public/recordings/{id}/audio-url`
- Folder/tag listing when Pocket exposes it to the key

Authentication is `Authorization: Bearer pk_...`.

Pocket's API documentation is at <https://docs.heypocketai.com/docs/api>.

## Troubleshooting

### `CERTIFICATE_VERIFY_FAILED` or “unable to get local issuer certificate”

Some macOS Python installations do not expose a CA certificate bundle to `urllib`. Pocket Archive 1.0.1 and later automatically uses `certifi` when installed, or the macOS/Homebrew system CA bundle when available. The startup Terminal line beginning `HTTPS certificates:` shows which bundle it selected.

If it still fails, install certifi for the same Python that launches the app, then restart Pocket Archive:

```bash
python3 -m pip install --user certifi
```

Pocket Archive intentionally does not fall back to an unverified connection, because Pocket requests carry your API key.

### I cannot find Developer or API Keys in Pocket

Check both the Pocket mobile app and web/desktop app under Settings. Availability may depend on your Pocket plan or account type. If API keys are not available, export a recording's audio, summary, and transcript from Pocket and use **Import a recording** in Pocket Archive.

### Test connection succeeds but some summaries are missing

Pocket may still be processing the recording, the summary may not be included for that recording/plan, or it may have expired before the first sync. Use **Needs attention** to find incomplete local copies and sync again later.

### Audio is missing

If you trim a recording in Pocket after it was downloaded, open it in Pocket Archive and use **Refresh from Pocket (replace audio)**; sync also re-downloads audio automatically when Pocket's duration changes by more than a minute. Confirm **Download the audio file for every recording** is enabled, then use **Re-download missing/changed audio** in Settings for a library-wide check. The sync message reports per-recording errors. If Pocket says “recording audio not available,” Pocket Archive keeps the summary and transcript, records that audio is unavailable from Pocket, and reports it as a warning rather than a sync error; **Re-download missing/changed audio** can check again later.

### The app says the port is already in use

Another copy may already be running. Open <http://127.0.0.1:8766>, or change the port in Settings and restart. Pocket Archive uses port 8766 by default.

## Development

No dependencies are required. Run the fixture tests with:

```bash
python3 -m unittest discover -s tests -v
```
