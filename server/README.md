# FLEX3 Light server

Receives recordings from FLEX3 Light piece by piece while the lecture is still running, turns each completed recording into a session folder after the FLEX3 contract (`knowledge-base/architecture/session-folder.md` in `flex3-hsos/flex3`), and runs the pipeline on it: transcription, cut proposal, rendering after approval, summary (since 2026-11-09, see "Pipeline" below).

| File | Content |
|---|---|
| `recording.mp4` | program mix, 1920×1080, H.264 and AAC 48 kHz |
| `screen.mp4`, `camera.mp4` | the separate tracks, listed under `tracks` in `session.json` |
| `session.json` | metadata; `device_id` is set by the server from the token |
| `activity.json` | programs in front and privacy-key spans; instead of a window title only the word of the lecturer's title list it contained |

## API

Every request except registration carries `Authorization: Bearer <token>`. The token decides the `device_id` and the lecturer (one token per person and device), and a session belongs to the device that opened it. On completion the server sets `device_id`, `instructor_id` and `instructor_name` in `session.json` from the token, whatever the device sent.

| Request | Purpose |
|---|---|
| `PUT /sessions/{id}` | open a session; repeating it does no harm |
| `GET /sessions/{id}` | state (`open`, `assembling`, `complete`) and the parts received so far |
| `PUT /sessions/{id}/parts/{track}/{n}` | part `n` of `mix`, `screen` or `camera`; body is the MP4, `X-Content-SHA256` its hash. A part sent twice replaces itself |
| `PUT /sessions/{id}/parts/canvas/{n}` | or minute `n` as OBS wrote it (Matroska, 3840x1200), split on the server; `X-Canvas: {"screen_size": [w, h], "camera": true, "freeze": [[a, b], ...]}` names the screen image in its field, whether there is a camera, and the spans of this minute (seconds) where the screen track stands still |
| `POST /sessions/{id}/complete` | `{"session": {...session.json...}, "parts": {"mix": n, "screen": n, "camera": n}, "activity": {...}}`, or `"parts": {"canvas": n}` for minutes; answers 202, waits until all minutes are split and joins the parts in the background |
| `GET /sessions/{id}/pipeline` | where the pipeline stands for a recording of this lecturer: `steps`, a `status` line, `queued`, `active`, `failed` |
| `POST /sessions/{id}/pipeline` | `{"action": ...}`: `transcribe`, `retranscribe`, `cut` (propose again), `approve` (the edit list, then it is rendered), `render`, `summary`; 409 with the reason when something stands in the way |
| `DELETE /sessions/{id}` | throws away a session that is not complete, for "Verwerfen" in the app |
| `GET /profile` | the lecturer's profile: `user_id`, `user_name`, the modules and the preferences |
| `POST /profile/sync` | `{"modules": [...], "preferences": {...}}`: merges the device's entries and returns all of them |
| `POST /devices/register` | `{"key", "device_name"}`, no token: exchanges an invitation key for the device token |
| `GET /me` | the device and lecturer of the token |
| `GET /status` | no token: the server's name (`"name"` in `config.json`, else the computer's name), the commit that runs (`git describe`), when it started, and whether it is busy (`active`, `queued`, `assembling`, `splitting` as counts); `"parts": ["tracks", "canvas"]` tells an app that this server splits minutes itself; the app shows name and version in its foot |
| `GET /library/` | the page "Meine Aufnahmen": the app's `ui.html` in its server mode, no token needed |
| `POST /library/ticket` | a one-time ticket (two minutes) that opens the page as the lecturer of the token |
| `POST /library/session` | `{"ticket"}`: a page session of twelve hours, no token needed |
| `POST /library/api/{call}` | `[arguments]`: an action of the page, by the names the app uses (`my_recordings.CALLS`), for the page session's lecturer and their recordings only |
| `GET /library/media/{id}/{file}` | a video, its subtitles, the thumbnail or the summary of one's own recording, with range requests; the page session as `?s=` |
| `GET /library/package/{id}` | the zip file of a published recording, a folder for each video |
| `POST /library/whoami` | the page session's lecturer and whether they see "Verwaltung" |
| `GET /library/admin/` | the page "Verwaltung" (`admin.html`), no token needed |
| `POST /library/admin/api/{call}` | `overview`, `add_person` (name), `new_code` (user id), `revoke_device` (device id), `recordings` (user id); for admins only, with the page session |
| `GET /library/admin/media/{user}/{id}/{file}` | a video or subtitle file of anyone's recording, for admins (`?s=` page session) |
| `GET /library/admin/log/{device}/{app\|obs}` | the log a device sent last, for admins |
| `PUT /devices/log/{app\|obs}` | the app's own log or OBS's newest two runs, sent by the app (`app_logs.py`); replaced each time, at most 2 MB |

### Lecturers, keys and devices

Since 2026-11-06 a device connects itself (`accounts.py`). Whoever runs the server creates an invitation for a lecturer; it prints a **connection code**, the key and the server's address in one line (`FLX3-7K3M-Q9PD-2WRT-H4NA@https://…`), valid once and for 14 days. The lecturer pastes it in FLEX3 Light under Einstellungen, Server; the app exchanges it for a device token, which it keeps in the Windows Credential Manager. One token per person and device: registering the same computer again keeps its `device_id` and invalidates the old token, and a lost laptop is revoked on the server. Keys and tokens are stored only as SHA-256 hashes in `accounts.sqlite` in the data folder.

```bash
python -m flex3_light_server.admin --data /srv/flex3-light --url https://flex3.example.org invite "Jane Doe"
```

`users` and `devices` list what exists, `revoke <device_id>` blocks a device.

The same can be done in the browser on the page **Verwaltung** (since 2026-12-08), for lecturers with the admin right. It is given once on the command line, `make-admin "Jane Doe"` (`--remove` takes it back). An admin opens "Meine Aufnahmen" from the app as usual and finds "Verwaltung" in its menu; the page uses the same page session, so it needs no password of its own, and the server looks the right up on every request. It lists the lecturers with their recordings, devices (last contact, revoked) and open codes, creates a person with a connection code, makes a new code for someone, and blocks a device. Under "Ansehen" an admin watches anyone's recordings (all videos with their subtitles, read only: cut, publishing and deleting stay with the lecturer), and next to each device are the logs its app sent after its last start and recording, FLEX3 Light's own and OBS's, kept in `logs/<device>/` of the data folder. Opening someone's recordings or a device's log is logged with the ids. A code is shown once. Its address is `url` from `config.json` (`FLEX3_LIGHT_SERVER_URL`), otherwise the address the page was reached at. The lecturer's id is also the key of their profile, so the profile is the user register of the FLEX3 IT concept (decision of 2026-11-06).

### Profiles

A profile holds the modules a lecturer records, so that every device of that person offers the same list. Each module is an entry with `id`, `name` (also the folder in the local archive), `code` (used in the session id), `language`, optionally `ilias_course_id` and `opencast_series_id`, plus `updated_at` and `deleted`. Devices work offline on a local copy and send all their entries when they reach the server; the merge goes entry by entry, the newer change wins, and a deleted entry stays as a tombstone so that an old copy on another device cannot bring it back. The app (`lecturer_profile.py`) merges with the same rule (`profiles.py`), checked by a test. A module with both ILIAS course and Opencast series makes its sessions arrive as `assigned`.

Since 2026-11-09 the profile also holds the lecturer's **preferences**, everything that belongs to the person and not to a computer: the cut settings (`cut.pause_min`, `cut.cut_programs` and so on), `after_recording` and the default `language`. Each is a key with `{"value", "updated_at"}` and is merged on its own with the same rule, so two devices that changed different settings offline both keep their change. Keys are lower case with at most one dot, a value is any JSON up to 8 KB, at most 200 keys; the server stores them without checking their meaning, and its pipeline reads the cut settings, `after_recording` and `pipeline` from here. An app from before that date sends no preferences and keeps working.

### Pipeline

Since 2026-11-09 the server runs the same pipeline as the app (`worker.py` drives `pipeline_runner.py` and the steps in `pipeline/` at the repository root, which is why the server needs the whole repository, not only `server/`). It works on one recording after the other and keeps the state of each step in `pipeline.json` in the session folder, as the app does. What a recording gets comes from the profile of whoever recorded it: the technical terms of its module, the cut settings, and whether anything starts by itself. That happens when "Nach der Aufnahme" is not "nur speichern"; since phase 5 the app has no pipeline of its own, so a lecture is never worked on, and paid for, twice (the preference `pipeline` of the time before is ignored). Everything else is started with `POST /sessions/{id}/pipeline`, which only the lecturer who recorded it may call.

The keys for the AI services are the project's, in a JSON file named by `FLEX3_LIGHT_SERVER_SECRETS` (`{"openai": "...", "assemblyai": "...", "elevenlabs": "..."}`), never logged and never in the repository; without them the steps wait, as in the app. Which language model a step uses is set in `models.json` in the data folder, one entry per stage, e.g. `{"cut": {"adapter": "openai-responses", "model": "gpt-6.2-sol", "effort": "high"}}` or a local server that speaks the chat completions API (`"adapter": "openai-chat", "base_url": "http://127.0.0.1:8000/v1"`); it is read anew for every step, and without it the defaults of `pipeline/llm.py` apply. Rendering uses NVENC when ffmpeg can open it (an NVIDIA card) and x264 otherwise, which works everywhere but takes a multiple of the time. Typst sets the summary when it is on the `PATH`. The text recognition the cut agent and the screening use is RapidOCR on Windows and Linux alike (`pipeline/ocr.py`, a package of `requirements.txt`); `FLEX3_LIGHT_OCR` chooses Windows' own or Tesseract instead, and without any the agent is told it is missing and does without.

The activity log arrives without window titles (decision of 2026-11-06): the app matches each title against the lecturer's title list (`cut.cut_titles`, by default Posteingang, Inbox, Gmail, WhatsApp Web, Outlook) and sends only the word it found, so the rule "propose to cut such windows" and the agent work as before, and the titles stay on the lecturer's computer. The server refuses entries that look like titles.

Recordings filed before the server existed are taken over with `python -m flex3_light_server.admin import <folder> --user <id>`: the files of the recording and the activity log without titles, not the results of a local pipeline.

### Style

How every video looks and sounds is one setting of the server (phase 6 of the cut agent's plan, 2026-11-12): the folder `style/` in the data folder with a `style.json` and the files it names. It sets the colors of the cards and lower thirds (background, accent, text), the fonts, a logo in place of the FLEX3 mark, how long the title, chapter and closing cards last and how they fade, which sound each of them carries (a file of the style folder, else the sounds made once with ElevenLabs), an intro and an outro video before the title card and after the closing card, and a fade of a few milliseconds at every cut so that the sound does not click. Every field is optional; without the folder the videos look as they always did. The same style applies to the long version, the clips and the topic videos, and the lecturer's choices stay theirs: whether there is a title card at all, chapter cards or lower thirds, the texts of the cards.

```json
{"name": "Hochschule Osnabrück",
 "colors": {"background": "#009ee3", "accent": "#006e9f", "text": "#ffffff"},
 "font": {"regular": "segoeui.ttf", "semibold": "seguisb.ttf"},
 "logo": "logo.png", "intro": "intro.mp4", "outro": "",
 "cards": {"title": 4.0, "chapter": 2.0, "closing": 4.0, "fade": 0.25},
 "lower_third": {"seconds": 5.0},
 "sounds": {"title": "intro", "chapter": "swoosh", "closing": "outro", "volume": 0.7},
 "cut_fade_ms": 10}
```

`python -m flex3_light_server.admin --data DIR style --preview <folder>` says what of the style holds and what fell back to its default (a color that is no `#rrggbb`, a file outside the folder, an unknown field), and draws a title, chapter, pause and closing card and a lower third into the folder, to look at before anything is rendered with it. On a Linux server the fonts belong into the style folder, as Segoe UI is a Windows font.

A change of style needs no restart and no change to any edit list: every render reads the style anew and writes its fingerprint into `render.json`, and within a minute the worker renders again every approved recording that was rendered in another style and is not published. Published recordings keep their style; the window says "gerendert im vorigen Stil" and offers "Neu rendern". The first look of a server only notes the style, so that taking it into use renders nothing again.

The section `"captions": {"highlight": "#009ee3", "size": 4.5, "box": 0.6}` sets the captions burned into the picture (step "Sprachen"): the color of the word being spoken, the height of the text in percent of the picture and how opaque the box behind it is. It is not part of the fingerprint, so changing it renders no long version again, only the captioned versions not yet published.

Name, colors, caption look and logo can also be changed in the app (Einstellungen, Aussehen der Videos, through `/library/api/video_style`, `set_video_style` and `set_video_logo`, a PNG or JPEG of at most 2 MB). Who may do that: the user ids listed in `admins.txt` in the data folder, one per line; without that file, whoever is signed in as long as the server has at most one lecturer, so that a server of one's own needs no setup. Everyone else sees the previews only.

### Meine Aufnahmen

Since phase 4 (2026-11-09) the review runs on the server: the server serves the app's own `ui.html` at `/library/`, which recognises that it runs there (`window.FLEX3_SERVER`) and shows "Meine Aufnahmen", "Module" (since 2026-11-25; the modules are no longer changed in the app) and "Einstellungen", with every action sent to `/library/api/<call>` instead of the app. One file, so the page in the app and the page on the server never drift apart. The actions themselves are shared too: `recordings.py` at the repository root holds them, and `my_recordings.py` applies them to the server's session folders of whoever is signed in (since phase 5 the app has no library of its own), with the server's pipeline and the settings of their profile; a module, a program rule or a term added on the page lands in the profile and reaches the app with its next sync, which the app makes whenever its window comes to the front.

Nobody types a password: the app asks for a one-time ticket with its device token and opens the page with it, in a frame of its window or in the default browser ("Im Browser öffnen"). The page trades the ticket for a page session of twelve hours, kept in memory (a restarted server only means a new ticket); a `<video>` sends no header, so media addresses carry the page session, never the device token. Deleting moves the session folder into `trash/` below the data folder, where it stays thirty days before it is deleted for good. Every recording is deleted twelve months after it was made, with everything made from it (`retention.py`, decision of 2026-12-02 for the data-protection procedure description); an upload that never became complete goes twelve months after its last part.

Publishing moves nothing on the server. It packs the long version, the clips, the approved topic videos (with their subtitles, preview picture and a text file with title, description and chapters), all subtitles and the summary into a zip file (`packages/`) each video in a folder named with date and title and its files with short names (since 2026-12-08, see docs/pipeline.md); in the app's frame FLEX3 Light fetches it and unpacks it into its folder for uploads under `<term>\<module>`, as publishing on the computer did, while a browser downloads the zip file. Until FLEX3 talks to Opencast, the upload stays by hand. A package is open again when something belongs to the recording that it does not hold, or the other way round: a summary finished later, a topic video approved or dropped since.

### Languages

Once the long version is rendered, the step "Sprachen" (`pipeline/languages.py`) makes the subtitles in further languages and the versions with captions in the picture that the lecturer chose for the long version and each topic video, with their profile's defaults (`cut.subtitle_languages`, `cut.burned_captions`) fixed in `languages.json` at the first render. The translation is a stage of its own in `models.json` (`"translate"`, by default `gpt-6.2-sol` with low effort); it gets the sentences said, cut into cues, and the module's terms, nothing else, and is made once per language and recording (`translation.<language>.json`). What was chosen and not made yet is due: the worker makes it after the topic videos, and a changed choice in the window removes the files no longer wanted.

### Topic videos

Stage G of the cut agent's plan (phase 7, 2026-11-12, `pipeline/products.py`): once the long version is rendered, every topic piece of the outline (a talk, a demo of software or a worked example that stands on its own, at least 90 seconds, `outline.json`), every topic block above them (a whole slide deck with everything done on it, whose parts' videos name it as their `parent`), and every clip of an older edit list that no piece covers, is proposed as a video of its own in `products.json`, with the title and summary the outline gave it, unless less than a minute of it remains after the cut. No model is asked. The lecturer approves them in a second, short step below the finished videos: a tree of the decks and their parts in which each video is kept or dropped on its own, title and description to change, a chapter to add as a topic video, then one click. Feedback in words ("merge 2 and 3", "start 4 after the greeting") goes to a language model (stage `topics` in `models.json`), which changes the proposals with tools and answers what it did; it gets titles, times and the sentences said, nothing else. "Gliederung neu erstellen" makes the outline anew for a recording cut before it existed, leaving the cut and `privacy.json` as they are. The profile switch `cut.topic_videos` (Einstellungen, Schnitt) says whether that happens at all (`off`), waits for that click (`propose`, the default) or approves by itself (`auto`); with `off` the window still offers to propose them by hand. A topic video is cut from the rendered long version, so everything cut, muted or blurred there holds in it too, chapter and pause cards inside its span included; it gets its own title card (the topic as title, the long version's switches and texts otherwise), the closing card, intro and outro of the style. `topic-01.mp4` with `.vtt`, `.jpg` and `.txt` lie in the session folder, `topics.json` says what was rendered for which long version, and a new render of the long version (a changed cut, a new style) renders them again.

Joining copies the streams without re-encoding (ffmpeg concat demuxer, `-c copy`) and checks that every track is as long as its parts. The session folder appears under `sessions/` only when it is complete; until then everything stays under `incoming/`. If joining fails, the session goes back to `open` with an `error`, and the client can complete it again.

Since 2026-12-08 an app may upload each minute as OBS wrote it instead of three tracks, so that a laptop without NVIDIA no longer splits while it records (`canvas.py`). A thread splits every minute as it arrives, with x264 below normal priority (NVENC where there is an NVIDIA card), into the same `parts/screen`, `parts/camera` and `parts/mix` older apps upload, so joining is the same for both kinds. On flex3 a minute takes 15 to 18 seconds, so one thread keeps up with three to four lectures at once. A minute counts as split once `NNNN.done` next to it holds its hash; a minute sent again with other content is split anew. A session that was being assembled when the server stopped is picked up again at the next start. A minute ffmpeg cannot read fails its session with the number of the minute; sent again intact, it is split, and the session can be completed.

## Running it

Requirements: Python 3.10 or later, ffmpeg 7 or later on the `PATH`, Typst for the summary, and the whole repository (the pipeline lives at its root).

```bash
pip install -r server/requirements.txt
```

Tests and setups from before 2026-11-06 can still name a JSON file of fixed tokens in `FLEX3_LIGHT_SERVER_TOKENS` (`{"<token>": {"device_id", "user_id", "user_name"}}`, a plain string being a device without a lecturer); it is never logged and does not belong in the repository.

To try it on your own computer, `python tools/dev_server.py` runs the server on `127.0.0.1:8765` with its data in `%LOCALAPPDATA%\flex3-light-devserver`, and `python tools/dev_server.py --invite` prints a connection code for you to paste into the app. Its pipeline uses the keys FLEX3 Light keeps in this computer's Credential Manager (`--no-keys` leaves them out). Stop the server to see the app work offline; "Trennen" in the app goes back to recording locally only. Since phase 5 the app starts this server by itself when it is connected to `127.0.0.1` and nothing answers there; `--idle-exit 30` then ends it after thirty idle minutes once its pipeline has nothing left to do.

```bash
FLEX3_LIGHT_SERVER_DATA=/srv/flex3-light FLEX3_LIGHT_SERVER_SECRETS=/etc/flex3-light/secrets.json uvicorn --app-dir server flex3_light_server.app:app_from_env --factory --host 0.0.0.0 --port 8000
```

On the workstation it runs as a scheduled task with `tools/workstation/run_server.py`, set up, updated and backed up by the scripts next to it; [docs/workstation.md](../docs/workstation.md) is the guide. On Linux the same runner is a systemd service, set up by `tools/linux/setup.sh`; [docs/linux-server.md](../docs/linux-server.md) is the guide. `GET /status` says which commit runs and whether the server is busy (counts only, no token needed), so that an update waits for a quiet moment. In production it runs behind a reverse proxy with TLS. The proxy has to allow request bodies of at least 100 MB: in a test on 2026-10-26 one minute came to about 57 MB for the camera track (webcam noise at the inherited quality setting), 9 MB for the program mix and 5 MB for the screen.

## Tests

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest tests
```

`tests/test_server.py` covers the API, `tests/test_accounts.py` keys, registration and revoked devices, `tests/test_server_pipeline.py` the activity without titles, the pipeline on the server for its lecturer and the import, `tests/test_server_library.py` the page: ticket and session, one's own recordings only, ranges, approval, the package and how the app unpacks it, `tests/test_delivery.py` the whole way from synthetic OBS segments through the app's background processing to a running server, and `tests/test_profile.py` the profile: seeding, offline changes, two devices of one lecturer, preferences key by key, the move of old settings into the profile, and the same merge rule in app and server.
