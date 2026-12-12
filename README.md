# Pocket Archive

Pocket Archive is a local-first library for recordings from the Pocket AI recorder by HeyPocket. It uses Pocket's official public API to download recordings to your own computer and organize them in ordinary folders. Downloaded speech audio is compressed to mono AAC (`.m4a`) by default—32 kbps, about 14 MB per hour—using ffmpeg when installed or macOS `afconvert` otherwise. Settings can change the bitrate, disable compression, or compress audio already in the library.

It is intentionally similar in spirit to a local Energy Dashboard: Python 3 standard library only, no account with this app, no cloud database, and no build step.

## What it keeps

For each recording, Pocket Archive saves a folder containing as many of these as Pocket makes available:

- `audio.mp3` or Pocket's original audio format
- `summary.md`
- `action-items.md`
- `transcript.md`, `transcript.txt`, and `transcript.json`
- `metadata.json` and `pocket.json` (Pocket's response, with expiring audio URLs removed)
- `notes.md` for your own notes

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

## First sync and historical recordings

The first sync asks Pocket for every recording visible to the API key, page by page. It downloads the detail, summary, transcript, action items, and audio for each one.

Pocket Archive can only retrieve material Pocket still makes available to your account/API key. If Pocket already deleted or expired a recording/summary before the first sync, the app cannot recreate it from Pocket. Once a recording has been downloaded, later Pocket retention expiry does **not** delete the local copy. If a later sync response no longer includes a summary or transcript, the existing local file is preserved.

## Using the library

- Search across titles, tags, summaries, transcripts, action items, and your notes.
- Filter by local folder, tag, favorites, missing files, or local trash.
- Play audio with speed controls and ±15 second jumps.
- Click a transcript segment to jump the audio to that moment.
- Check off action items locally.
- Add private notes saved as `notes.md` in the recording folder.
- Download a recording bundle, summary, transcript, or audio file.
- Reveal the recording's folder in Finder.
- Import exported Pocket audio/summary/transcript files manually if API access is unavailable on your plan.

## Settings and privacy

- Default access is `127.0.0.1` only: this computer, not your home network. To use it from a phone or another computer on your Wi-Fi, choose **Settings → Access → Home network**, save, and restart Pocket Archive. Settings and the startup banner show the LAN URL (for example `http://192.168.1.50:8766`). There is no login in home-network mode, so anyone on that network can open the archive.
- The API key is stored in `config.json` beside `server.py`, with owner-only permissions where the operating system supports them. Do not share that file or commit it to Git.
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

Another copy may already be running. Open <http://127.0.0.1:8766>, or change the port in Settings and restart. Pocket Archive uses port 8766 by default so it does not collide with the Energy Dashboard on 8765.

## Development

No dependencies are required. Run the fixture tests with:

```bash
python3 -m unittest discover -s tests -v
```
