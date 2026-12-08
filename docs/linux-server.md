# The server on Linux

Since 2026-11-30 the FLEX3 Light server can also run on a Linux machine, for instance a virtual machine of the university's computing centre, next to the setup on a Windows workstation ([workstation.md](workstation.md)). Both use the same code, the same `config.json` and the same `tools/workstation/run_server.py`; only the setup around them differs. This guide covers what differs.

| | Windows workstation | Linux |
|---|---|---|
| Setup | `tools/workstation/setup.ps1` | `tools/linux/setup.sh` |
| Running | scheduled task "FLEX3 Light Server" | `flex3-light.service` (systemd) |
| Updates | task "FLEX3 Light Update", `update.ps1 -Auto` | `flex3-light-update.timer`, `update.sh --auto` |
| Backup | task "FLEX3 Light Backup", `backup.ps1` | `flex3-light-backup.timer`, `backup.sh` |
| Text recognition for the cut agent | RapidOCR (pip) | RapidOCR (pip) |
| Font of the cards | Segoe UI | Noto Sans in its place (`fonts-noto-core`) |
| Rendering | NVENC with an NVIDIA card | NVENC with an NVIDIA card, else x264 on the processor |
| Default folders | `C:\flex3-light` | `/opt/flex3-light`, data in `/srv/flex3-light/data` |

The text recognition is the same on both: RapidOCR, a Python package in `server/requirements.txt` with the multilingual PP-OCR models, run by onnxruntime on the processor (`pipeline/ocr.py`). On screens of lectures it found every name and mail address, where Tesseract missed one in seven and Windows' own OCR one in three; it uses half of the processor cores and leaves the rest to the server's requests; with four threads it needs about two seconds per frame, so on a machine with four cores (two threads) expect about four, some 25 minutes for the roughly 400 frames of a 90-minute lecture. `FLEX3_LIGHT_OCR` chooses another engine (`windows`, `tesseract`) or none (`off`); the cut agent then goes on without reading pictures and says so.

## Software

`setup.sh` installs what Ubuntu offers with `apt`: Git, curl, rsync, Noto Sans and `python3-venv`; the Python packages, RapidOCR among them, come with pip into the server's own environment. Python 3.10 or later is enough. Two programs it fetches into `/opt/flex3-light/tools` when the system lacks them:

| What | Why |
|---|---|
| ffmpeg 7 or later: Ubuntu's package where it is new enough (26.04 has 8.0), otherwise a static build of BtbN with x264, libass and NVENC (`--ffmpeg-version` picks one, by default the oldest BtbN still offers) | the render passes its filter scripts as `-/filter_complex`, which needs ffmpeg 7; Ubuntu 22.04 has 4.4, 24.04 has 6.1 |
| Typst 0.15.1 | the summary as PDF; without it the summary has no PDF |

Without a graphics card a lecture renders on the processor with x264, which takes about as long as the lecture on four cores. That is fine for the night, not for many lecturers at once.

## Setup

As a user with sudo:

```bash
git clone https://github.com/winf-hsos/flex3-light.git /tmp/flex3-light
sudo bash /tmp/flex3-light/tools/linux/setup.sh --url https://flex3.example.org
```

It creates the system user `flex3`, clones the code to `/opt/flex3-light/code` as that user, builds the Python environment, writes `config.json` and an empty `secrets.json` (readable by `flex3` and root only), and enables three units: the server, which starts at boot and again ten seconds after it ends; the update timer every quarter of an hour; and with `--backup-target` the backup at 03:00. Running it again is safe and keeps code, data and keys. Options: `--data` for the data folder, `--host 0.0.0.0` to be reached without a proxy, `--port`, `--name`, `--ref`, `--python` for another interpreter, `--no-apt`.

Then put the keys into `secrets.json`:

```bash
sudo bash /opt/flex3-light/code/tools/linux/keys.sh
```

It asks for the OpenAI, AssemblyAI and ElevenLabs key one after the other without showing them (Enter keeps a key as it is), tries each with a harmless read request to its service, reports `ok` or `failed (401) - key rejected`, and restarts the server. A rejected key is usually one copied incompletely; running it again asks only for what is to change. `keys.sh --check` checks the keys without asking.

The server logs to `/opt/flex3-light/logs/server.log` as on Windows; `journalctl -u flex3-light` shows what happens before the log is open.

## Network

By default the server listens on `127.0.0.1:8765` only, and Caddy in front of it terminates TLS on 443 (`tools/linux/Caddyfile.example`, with the university's certificate or Let's Encrypt). Caddy is installed from its own package source (see caddyserver.com, "Install", Debian and Ubuntu). Caddy sets no limit on request bodies, so the uploads pass.

`tools/linux/caddy.sh` sets Caddy up: it installs it from that package source, writes `/etc/caddy/Caddyfile` for the server's name and takes the certificate by ACME from the CA the computing centre gives access to (HARICA at Hochschule Osnabrück, an EAB key per name, no open port needed for it):

```bash
sudo bash /opt/flex3-light/code/tools/linux/caddy.sh --name flex3.example.org
sudo nano /etc/caddy/acme.env          # the ACME address, key ID and HMAC key from the computing centre's mail
sudo bash /opt/flex3-light/code/tools/linux/caddy.sh --name flex3.example.org
```

The first run leaves `/etc/caddy/acme.env` (root only) with empty values and Caddy stopped; the access is typed into the file by hand, so it never stands in a command line, a log or the repository. The second run checks the configuration and starts Caddy, which fetches the certificate at once (`journalctl -u caddy -f`) and renews it by itself. `--letsencrypt` takes Let's Encrypt instead, which Caddy proves on 443 itself if port 80 is closed.

Two firewalls stand between the users and Caddy. The script opens 443 in the server's own one if ufw is active (an Ubuntu installed by the computing centre usually comes with ufw letting in SSH only); port 80 stays closed, since FLEX3 Light only uses https. The network's firewall in front of the server is opened by its operator, at the university with a port release ticket. Which of the two still blocks shows in the server's log: a connection attempt that reaches the server and is dropped there stands in `/var/log/ufw.log` as `[UFW BLOCK] … DPT=443`, readable for members of the `adm` group without sudo; an attempt that never appears there was stopped in front of the server.

When the server is reached under its name with https, the address in `config.json` and in the connection codes is `https://<name>`: `setup.sh --url https://<name>` once more.

### Lecturers and the page Verwaltung

The first lecturer, usually whoever runs the server, is created on the command line and given the admin right:

```bash
cd /opt/flex3-light/code/server
sudo -u flex3 /opt/flex3-light/venv/bin/python -m flex3_light_server.admin --data /data/flex3-light --url https://<name> invite "Jane Doe"
sudo -u flex3 /opt/flex3-light/venv/bin/python -m flex3_light_server.admin --data /data/flex3-light make-admin "Jane Doe"
```

After connecting the app with the printed code, everyone else is created in the browser: "Meine Aufnahmen verwalten" in the app, then "Verwaltung" in the menu of the page ([server/README.md](../server/README.md), "Lecturers, keys and devices").

### Testing over the VPN before any port is open

Until 443 is open in both firewalls, only SSH may get through, even from the VPN. The server can be tested anyway through an SSH tunnel from the laptop:

```bash
ssh -N -L 127.0.0.2:8765:127.0.0.1:8765 <user>@<server>
```

`http://127.0.0.2:8765` on the laptop is then the server: in the browser, and in the app as its "Server" connection, because the app counts only `127.0.0.1` and `localhost` as the local test server. A connection code for it is made with `--url http://127.0.0.2:8765`. The tunnel carries everything encrypted, so this is safe for tests; it lasts as long as the SSH session.

## Updates and backups

They work as on the workstation ([workstation.md](workstation.md), "Updates" and "Backups"). By hand:

```bash
sudo bash /opt/flex3-light/code/tools/linux/update.sh                 # newest main, once the server is idle
sudo bash /opt/flex3-light/code/tools/linux/update.sh --ref <commit>  # back to an older one; stop the timer first
sudo systemctl stop flex3-light-update.timer
```

`backup.sh --target` accepts a folder or, through rsync, `user@host:/path`.

## Moving data between servers

The data folder is the same on both systems. Stop the service (`sudo systemctl stop flex3-light`), copy the folder of the other server (without `server.log` and `tokens.json`, see [workstation.md](workstation.md)) to `/srv/flex3-light/data`, give it to `flex3` (`sudo chown -R flex3:flex3 /srv/flex3-light/data`) and start the service again. User ids, recordings and profiles come along; devices then connect with a new code for the new address.
