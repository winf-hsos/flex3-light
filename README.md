# FLEX3 Light

FLEX3 Light records a lecture on the lecturer's own Windows laptop: screen, webcam and microphone in one go, filed as synchronized videos in a folder per term and module and, if a FLEX3 server is connected, sent to it piece by piece while the lecture is still running. The server then does everything after the recording (transcript, subtitles, cut, translations, publishing), and the lecturer follows and approves it on the server's page in the browser. FLEX3 Light is part of the FLEX³ project at Osnabrück University of Applied Sciences and covers on a laptop much of what the FLEX3 device does in a lecture room.

This repository holds both parts: the desktop app in the root folder and the server under [`server/`](server/README.md). The app's interface is in German, while code and documentation are in English.

**Contents:** [Install](#install) · [Connect a server](#connect-a-server) · [Record a lecture](#record-a-lecture) · [Where recordings go](#where-recordings-go) · [After the recording](#after-the-recording) · [Settings](#settings) · [New versions](#new-versions) · [Troubleshooting](#troubleshooting) · [For developers](#for-developers)

## Install

You need Windows 10 or 11 and [OBS Studio](https://obsproject.com/) 28 or later, which does the capturing in the background. No administrator rights are needed for FLEX3 Light itself.

1. Install OBS Studio, open it once and close its auto-configuration wizard.
2. Download `FLEX3-Light-<version>.zip` from the [releases](https://github.com/winf-hsos/flex3-light/releases) and extract the folder `FLEX3 Light` to a fixed place **outside OneDrive**, your user folder for instance.
3. Start `FLEX3 Light.exe` in that folder. The app is not code-signed, so on the first start Windows may say "Windows protected your PC" ("Der Computer wurde durch Windows geschützt"); click **More info** ("Weitere Informationen") and then **Run anyway** ("Trotzdem ausführen").
4. To keep it at hand, right-click its button in the taskbar while the window is open and choose **Pin to taskbar** ("An Taskleiste anheften").

On its first start FLEX3 Light sets up OBS on its own: it starts OBS minimized to the tray, switches on OBS's remote control with a random password if it is off, and creates its own OBS profile and scene collection named `FLEX3Light`. Your existing OBS profiles are not touched. If OBS is already running with the remote control switched off, the app asks you to close OBS once.

`Bitte zuerst lesen.txt` in the folder says all this in German.

## Connect a server

FLEX3 Light works without a server: it then records and files locally, and nothing leaves your computer. To have your recordings processed, you connect it once to a FLEX3 server:

1. Ask whoever runs the server for a **connection code**. It looks like `FLX3-7K3M-Q9PD-2WRT-H4NA@https://…`, can be used once and is valid for 14 days.
2. Click **Mit einem Server verbinden** in the window's foot (or go to **Einstellungen**, **Server**), paste the code and click **Verbinden**.

The app exchanges the code for a key of this computer, which it keeps in the Windows Credential Manager, and from then on the window's foot shows the server's name and whether it is online. **Trennen** under **Einstellungen**, **Server** goes back to recording locally only.

## Record a lecture

1. Under **Neue Aufnahme**, pick the module (or type a new one) and, optionally, the topic of the session; both go into the name of the recording.
2. Check **Bildschirm**, **Kamera** and **Mikrofon**. The level bar shows whether sound arrives, the camera picture is shown on the right, and **Zeigen** frames the screen that will be recorded for a few seconds.
3. When the three checks next to the record button are green (module chosen, sound arrives, camera runs), click **Aufnahme starten** or press **Ctrl+Alt+R**. The window shrinks to a slim bar at the top of the screen, which can be minimized; the hotkeys keep working.

While recording:

| Action | Button in the bar | Hotkey |
|---|---|---|
| Pause and resume (the bar turns yellow) | pause | **Ctrl+Alt+P** |
| Freeze the screen picture, for instance before opening your mail; sound and camera go on | crossed-out eye | **Ctrl+Alt+H** |
| Stop | stop | **Ctrl+Alt+R** twice within three seconds |

Stopping first pauses the recording and asks **Aufnahme speichern?**: **Speichern** files it, **Weiter** goes on recording, and **Verwerfen** (click twice) moves it to the recycle bin. An accidental stop therefore costs nothing.

A few things happen without your doing: the FLEX3 Light window is never part of the recording, the taskbar is left out, and the Alt+Tab overview and the taskbar's window previews are frozen out of the picture, because Windows cannot hide them from capture. If the app ends during a recording, the next start takes the recording over.

## Where recordings go

Every recording is first filed on your computer, so nothing depends on the network during a lecture. Without a server it gets its own folder:

```
<archive>\<term>\<module>\<date> - <topic>\
    screen.mp4      the screen
    camera.mp4      the webcam
    recording.mp4   both together, the webcam small in a corner
    session.json    module, language, date, duration
    activity.json   which program was in front when, and the frozen spans; stays on your computer
```

`screen.mp4` and `camera.mp4` have the same sound and start at the same instant, so they can be placed side by side in an editor without syncing. The term is derived from the date (`2026-27 - WS`, `2026 - SS`). The archive and the folder for raw files are set under **Einstellungen**, **Ablage**; after a recording, **Ordner** opens its folder.

With a server connected (one from 2026-12-08 on), your computer does not split anything: each finished minute goes to the server just as OBS recorded it, and the server makes the three videos and freezes the Alt+Tab and privacy spans there. The folder on your computer then holds the recording as OBS made it, screen and webcam side by side and not frozen, as a backup:

```
<archive>\<term>\<module>\<date> - <topic>\
    canvas.mkv      screen at the left, webcam at the right, as OBS recorded them
    session.json    module, language, date, duration, and the spans the server freezes
    activity.json   as above
```

The recording is filed within seconds of stopping, even after three hours, because each finished minute is handled in the background while the lecture goes on. With a server connected, each minute is also uploaded right away; when the network is gone, uploading continues once it is back, also after a restart. Seven days after the server has confirmed a recording completely, the app moves the local folder to the recycle bin. With **Einstellungen**, **Ablage**, **Nach der Übertragung löschen** it does so as soon as the server has confirmed it. A recording the server never confirmed stays, and without a server nothing is removed.

## After the recording

**Meine Aufnahmen verwalten** in the window's foot opens the server's page in the browser, already signed in. It lists your recordings and shows each one's way through eight steps that you start or approve: recording, transcript, cut, long version, topic videos, languages, content and publishing. There you also keep your **Module** (with ILIAS course, Opencast series and technical terms for the transcription) and set under **Einstellungen** what starts by itself after a recording. The modules are synced with the app, so every computer you record on offers the same list.

What the page offers in detail is described in [docs/after-the-recording.md](docs/after-the-recording.md).

### Downloading the finished videos

In the step **Veröffentlichen** you tick what to download: the long version, its subtitles (VTT), the version with captions in the picture, the summary, the topic videos. The browser remembers the choice; it starts with the long version, its subtitles and the version with captions in the picture. **Herunterladen** hands the download to FLEX3 Light on your computer through a `flex3light:` link: the app fetches the files with its own connection into its download folder (**Einstellungen**, **Ablage**, **Downloads**), under term and module, and shows them in Explorer. The first time, the browser asks whether it may open FLEX3 Light. The app registers the link for the current user each time it starts (`downloads.py`); a copy run from source does not, so it never takes the links from the installed app. Without the app, **Im Browser speichern** (Edge, Chrome) writes the files into a folder you pick, and Firefox downloads them as one zip file.

## Settings

**Einstellungen** in the app holds what belongs to this computer:

- **Aufnahme**: leave out the taskbar, hide window switching, record the computer's own sound (a video you play, for instance) along with the microphone.
- **Ablage**: the folders for recordings, raw files and downloads from the server.
- **Server**: connect with a code, disconnect.
- **Programm**: the version, the check for new versions and **Jetzt prüfen**.

Everything about cut, videos and subtitles is set on the server's page (**Im Browser einstellen**).

## New versions

When a new version is out, the window's foot shows **Neue Fassung …**. A click shows what is new, and **Jetzt aktualisieren** downloads, checks and installs it and restarts the app, which takes about a minute. It waits while a recording runs or is still being filed, uploads that are under way continue after the restart, and your settings, modules and recordings are not touched. If the update cannot be installed automatically, the dialog offers **Von Hand aktualisieren**, which saves the ZIP and a description of the steps in your Downloads folder.

The check asks GitHub at most every six hours and sends nothing about you or your recordings; it can be switched off under **Einstellungen**, **Programm**.

<details>
<summary>How the update works</summary>

1. The app downloads `FLEX3-Light-<version>.zip` into the temporary folder and checks its size and the SHA-256 GitHub gives for it.
2. It unpacks the ZIP next to the program folder, as `FLEX3 Light.neu`, without touching the running program. Unpacked by the app rather than by a browser, the files carry no mark of the web, so Windows asks nothing when they start.
3. It runs the new `FLEX3 Light.exe --selftest`, which splits an invented two-second recording into screen, camera and program mix with the bundled ffmpeg and loads what the window needs. A version that fails it never replaces one that works.
4. It starts the new exe and ends. The new program waits until the old one has ended, moves the contents of the program folder to `FLEX3 Light.alt` (the folder itself stays, since Windows refuses to rename a folder that a console or Explorer has open), copies itself into the program folder, deletes `FLEX3 Light.alt` and starts again from the program folder, which removes `FLEX3 Light.neu` and says which version now runs. If any of this fails, the old contents are put back and started, and the app says that the update did not work.

The app starts no script for this, neither PowerShell nor a batch file: a helper script writing into a program folder is what endpoint protection quarantines. The folder keeps its name and place, so a pinned FLEX3 Light starts the new version. What is still being sent to the server continues at the next start, from the recording's manifest. Where nothing can be created next to the program folder, the update stops before it changes anything and the dialog offers **Von Hand aktualisieren**: it saves the ZIP into the Downloads folder with a text file of the steps next to it and shows both in Explorer. Settings, profile, log and recordings are not in the program folder and are not touched. Run from source, the app shows a new version too but offers no update; update with `git pull` there.

</details>

## Troubleshooting

- **OBS does not start or cannot be reached.** Check that OBS Studio 28 or later is installed. If OBS was open with its remote control switched off, close OBS and start FLEX3 Light again.
- **FLEX3 Light refuses to start because the [lecture recorder](https://github.com/winf-hsos/lecture-recorder) is open.** Both drive the same OBS and register the same hotkeys, so only one can run at a time; close the lecture recorder first.
- **Recording is slow or the laptop gets hot.** Without an NVIDIA graphics card, the app encodes on the processor (x264), which a weak laptop may struggle with. With an NVIDIA card, keep its driver current.
- **Something went wrong.** Errors are written to `%APPDATA%\flex3-light\flex3-light.log`; please send that file along with a description.
- **Is the installation intact?** In a command prompt in the program folder, `"FLEX3 Light.exe" --selftest %TEMP%lex3-light-test` processes a short invented recording and writes the result to `selftest.txt` in that folder.

## For developers

### Running from source

Requirements: Windows 10 or 11, OBS Studio 28 or later, Python 3.10 or later and [ffmpeg](https://ffmpeg.org/) on the `PATH` with `libx264` (and `h264_nvenc` for NVIDIA cards). The dev server's summary PDF also needs [Typst](https://typst.app/) (`winget install Typst.Typst`).

```bash
pip install -r requirements.txt
python recorder.py
```

`flex3-light.cmd` starts it without a console window, and `python tools/start_menu.py` adds a Start menu entry with the app's icon. `python tools/setup_obs.py` checks the OBS connection and lists the devices OBS sees. The app reads the remote-control password from OBS's own configuration, with the environment variable `OBS_WEBSOCKET_PASSWORD` as a fallback; it is never printed. Tests: `python -m pytest tests` (needs `requirements-dev.txt`).

**A server on this computer, for developers.** `python tools/dev_server.py` runs the server here by hand, and `python tools/dev_server.py --invite` prints a connection code; the app connects to it like to any server (see [server/README.md](server/README.md)). The app itself knows nothing of a server on this computer and starts none (since 2026-12-09). The dev server reads keys for its AI services from the Windows Credential Manager, or runs without them (`--no-keys`).

**Lecture recorder and FLEX3 Light side by side.** FLEX3 Light is a fork of the [lecture recorder](https://github.com/winf-hsos/lecture-recorder), with its Git history. Both can be installed on the same machine. They keep separate settings (`%APPDATA%\flex3-light`), raw folders, OBS profiles and scene collections (`FLEX3Light` instead of `Lecture`) and taskbar identities. They cannot run at the same time, because both drive the one OBS instance and register the same hotkeys; FLEX3 Light refuses to start while the lecture recorder is open. On its first start FLEX3 Light takes over the lecture recorder's settings, except for the raw folder.

### Building and releasing

```bash
python tools/build_exe.py --zip
```

It bundles ffmpeg from your `PATH` (or `--ffmpeg <ffmpeg.exe>`) and writes the folder `dist/FLEX3 Light` and `dist/FLEX3-Light-<version>.zip`. Releases are not built by hand but by `.github/workflows/release.yml` on a Windows machine of GitHub: bump `__version__` in `version.py`, push the tag `v<version>`, and the workflow runs the tests, builds the ZIP, runs the self-test of the built app as a browser download leaves it, updates a copy of the app with the new ZIP end to end (`FLEX3 Light.exe --install-zip <zip>`) and attaches the ZIP to the release of the tag, which it creates as a draft pre-release if there is none. The apps see the release once it is published. Releases are published by hand after the ZIP has been tried, with notes in German, since lecturers read them in the update dialog.

### Files

| File | Role |
|---|---|
| `recorder.py` | Window and JavaScript bridge (pywebview with Edge WebView2), single instance, capture exclusion |
| `ui.html` | The user interface |
| `core.py` | Settings, device selection, recording state, hotkey handling |
| `delivery.py` | Sessions with their manifest; background threads that process each one-minute segment, file the archive and upload to the server |
| `server_client.py` | Client for the server's API, standard library only, with an optional bandwidth cap |
| `downloads.py` | Downloads the server's page hands over through `flex3light:` links: the link scheme, a second start passing its link to the window, the chosen files into the download folder |
| `pipeline/` | The steps after a recording, independent of the window, for the server to reuse: `audio.py` (pieces at pauses), `transcribe.py` (transcription with word timestamps), `subtitles.py` (WebVTT), `review.py` (unsure words and their correction), `edit.py` (the edit list `edit.json`), `cut_rules.py` (first cut proposals from rules), `screening.py` (the screening and the safety net for privacy before the agent: `overview.json`, `privacy.json`), `locks.py` (the hard privacy locks and whether the edit list hides them), `outline.py` (the outline of a recording from its overview: phases, topics, topic pieces in `outline.json`), `cut_tools.py` and `cut_agent.py` (the cut agent with its tools), `cut_stages.py` (version 2 of the cut agent: the fine cut section by section along the outline, with a fresh context each, and a closing round), `cut_review.py` (the check of a proposal on its rendered result: clipped words, the junctions heard again, the locks in sound and picture, the transitions read by a model, `review.json`, and one more round for the sections with findings), `llm.py` (our own message format with adapters for the language models, by default OpenAI `gpt-6.2-sol`), `ocr.py` (text with its position from RapidOCR, Windows' own OCR or Tesseract, for exact blurs and zooms), `timeline.py` and `render.py` (the approved list becomes videos), `cards.py` (title, chapter and closing cards, lower thirds), `style.py` (the look of all videos in one place: colors, fonts, logo, card lengths and fades, sounds, intro and outro, a setting of the server), `products.py` (the topic videos of the topic blocks and pieces: proposal in `products.json`, second approval, rendered from the long version), `languages.py` (subtitles in further languages, translated cue by cue, and versions with captions burned into the picture), `sounds.py` (the sounds, made once with ElevenLabs), `summary.py` (the one-page summary in German and English as PDF, with `prompts/summary.md` and `templates/summary.typ`), `publish.py` (moves the finished files to the upload folder under Opencast names and records them in `publish.json`) |
| `pipeline_runner.py` | Queue that runs the pipeline on filed recordings, only while nothing is recorded |
| `credentials.py`, `services.py` | API keys in the Windows Credential Manager, and the check whether a key works |
| `activity.py` | Which program is in front during a recording, merged into spans for the cut agent |
| `identify.py` | Frames the recorded screen area for a moment (Tk, in a thread of its own) |
| `preview.py` | Camera preview: OBS source screenshots as an MJPEG stream on 127.0.0.1 with a random token in the address; also serves the videos and subtitles of listed recordings, with range requests |
| `library.py` | The session folders of the archive for **Meine Aufnahmen**: summary, transcript, media and the steps of the way |
| `recordings.py` | What a lecturer can do with a recording (review, cut, approval, deletion), shared by the app and the server |
| `lecturer_profile.py` | The lecturer's modules and preferences: local copy, seeding on the first start, merge with the server entry by entry |
| `tools/dev_server.py` | Runs the server on this computer by hand, for developers |
| `server/` | The receiving server (FastAPI), see [server/README.md](server/README.md) |
| `obs_remote.py` | Minimal obs-websocket v5 client, OBS startup, switching the remote control on |
| `obs_scene.py` | OBS profile, scene, sources, encoder settings, screen crop |
| `monitors.py` | Monitor geometry and taskbar margins from Windows |
| `hotkeys.py` | Global hotkeys, a low-level keyboard hook that detects Alt+Tab, and an event hook that notices the shell's previews over the taskbar |
| `hardware.py` | Finds ffmpeg and picks NVENC or x264 |
| `split.py` | ffmpeg split into screen and camera track and the program mix, freezing the Alt+Tab spans, and joining parts without re-encoding; also usable on the command line |
| `tests/` | Tests for the server and for the whole delivery without OBS (`python -m pytest tests`, needs `requirements-dev.txt`) |
| `tools/benchmark.py` | Test recording that measures CPU, GPU and encoder load |
| `updates.py` | Whether a newer release is on GitHub, and the one-click update without a helper script |
| `version.py` | The app's version; a release tag must match it |
| `packaging/` | Entry point of the built app with `--selftest` (`launcher.py`), `FLEX3 Light.exe.config` for ZIPs with the mark of the web, the read-me of the ZIP |
| `tools/build_exe.py` | Builds the app folder and the release ZIP with PyInstaller |
| `tools/make_icon.py` | Draws the app icon (`assets/icon.ico`, `assets/icon.png`): the blue square with the white dot from the window's head; the window sets it at start, so the taskbar shows it also when run from source |

Hiding Alt+Tab needs a small correction: the time OBS reports runs about 0.55 seconds ahead of the picture that ends up in the file, so the detected spans are shifted by that delay and padded a little on both sides before they are frozen.

## Limitations

- Windows only.
- The camera field is 1920×1080, and the screen field holds up to 1920×1200.
- Streaming and the virtual camera for Teams and Zoom are planned ([docs/](docs/)) but not built in yet.
- The layout of the program mix (webcam small in the bottom right corner) is a proposal; the FLEX3 contract leaves it open.

## Third-party software

The app folder contains [FFmpeg](https://ffmpeg.org/) 8.1 in the GPL build of [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) (licensed under the GPLv3, source at https://github.com/FFmpeg/FFmpeg) and the Python runtime with pywebview, pythonnet, websockets and further libraries, each under its own license.

## License

The source code is licensed under the MIT License, see [LICENSE](LICENSE). The bundled FFmpeg keeps its own license (GPLv3).
