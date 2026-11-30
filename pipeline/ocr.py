"""Text in a picture with its position: RapidOCR, the OCR built into Windows (Windows.Media.Ocr) or Tesseract.

Local and free: no model outside this machine sees the picture for this. Which engine reads is the
backend: FLEX3_LIGHT_OCR=rapidocr, windows, tesseract or off. Without it, RapidOCR wherever its
package is installed (server/requirements.txt brings it, on Windows and Linux alike), else Windows'
own on Windows and Tesseract wherever its program is found. FLEX3_LIGHT_TESSERACT names Tesseract's
program if it is not on the PATH.

RapidOCR runs the multilingual PP-OCR models that come with it through onnxruntime, in this process.
On screens of lectures (a comparison in November 2026) it found every name and mail address, while
Tesseract missed one in seven, mostly at umlauts, and Windows' own one in three, because it leaves
out whole lines of mail addresses. If it is installed but does not start, the choice falls to the others. Its detector overlooks
text a few pixels high on a whole frame
but finds it on half of one, so tall pictures are read in two overlapping halves.

Windows' engine is reached through Windows PowerShell, which can call Windows Runtime APIs
directly, so it needs no Python package. Each call starts PowerShell (about a second), which is
fine for the few pictures the cut agent asks about. Tesseract runs once per picture, several at a
time, each on one core.

recognize() returns the lines with their words and pixel boxes, whichever engine read them;
find() turns a search into regions as fractions of the picture, the form the edit list uses.
"""
from __future__ import annotations

import csv
import functools
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import binaries

MAX_SIDE = 2560                      # Windows' OCR refuses larger pictures (OcrEngine.MaxImageDimension)

SCRIPT = r'''
param([string]$Path, [string]$Lang = "de-DE", [string]$List = "")
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($Lang))
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
function Read-Picture([string]$P) {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($P)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $lines = @()
    foreach ($line in $result.Lines) {
        $words = @()
        foreach ($w in $line.Words) {
            $r = $w.BoundingRect
            $words += @{ text = $w.Text; x = $r.X; y = $r.Y; w = $r.Width; h = $r.Height } }
        $lines += @{ text = $line.Text; words = $words } }
    $stream.Dispose()
    @{ width = $bitmap.PixelWidth; height = $bitmap.PixelHeight; lines = $lines } | ConvertTo-Json -Depth 5 -Compress
}
if ($List) {            # many pictures with one start of PowerShell: one line of JSON per picture
    foreach ($p in (Get-Content -LiteralPath $List -Encoding UTF8)) {
        if (-not $p) { continue }
        try { Read-Picture $p } catch { '{"error": "unreadable"}' } }
} else { Read-Picture $Path }
'''

_script_file: Path | None = None


def _script() -> Path:
    global _script_file
    if _script_file is None or not _script_file.exists():
        _script_file = Path(tempfile.gettempdir()) / "flex3-light-ocr.ps1"
        _script_file.write_text(SCRIPT, encoding="utf-8-sig")       # Windows PowerShell 5.1 wants the BOM
    return _script_file


def backend() -> str:
    """"rapidocr", "windows", "tesseract" or "" when this machine has no text recognition."""
    chosen = os.environ.get("FLEX3_LIGHT_OCR", "").strip().lower()
    if chosen == "off":
        return ""
    if chosen in ("rapidocr", "windows", "tesseract"):
        return chosen
    if _rapid_ready():
        return "rapidocr"
    if os.name == "nt":                                    # without RapidOCR, or when it does not start
        return "windows"
    return "tesseract" if _tesseract() else ""


def _unavailable() -> RuntimeError:
    # the agent gets this as the tool's answer and goes on without reading the picture
    if backend() == "rapidocr":
        return RuntimeError("Texterkennung nicht verfügbar: RapidOCR ist auf diesem Server nicht installiert "
                            "(pip install -r server/requirements.txt)")
    if backend() == "tesseract":
        return RuntimeError("Texterkennung nicht verfügbar: Tesseract ist auf diesem Server nicht installiert")
    return RuntimeError("Texterkennung ist auf diesem Server nicht eingerichtet")


def recognize(image: Path, language: str = "de") -> dict:
    """{"width", "height", "lines": [{"text", "words": [{"text", "x", "y", "w", "h"}]}]} in pixels."""
    engine = backend()
    if engine == "rapidocr":
        return _rapid_read(Path(image))
    if engine == "tesseract":
        return _tesseract_read(Path(image), language)
    if engine != "windows" or os.name != "nt":
        raise _unavailable()
    tag = {"de": "de-DE", "en": "en-US"}.get(language, language)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(_script()), "-Path", str(Path(image).resolve()), "-Lang", tag],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=60, creationflags=binaries.flags())
    out = r.stdout.decode("utf-8", "replace").strip()
    if r.returncode != 0 or not out.startswith("{"):
        raise RuntimeError("Texterkennung fehlgeschlagen: " + (r.stderr.decode("utf-8", "replace") or out)[-300:])
    return _tidy(json.loads(out))


def recognize_many(images: list[Path], language: str = "de", timeout: float = 3600) -> list[dict | None]:
    """recognize() for many pictures, with one start of PowerShell on Windows; None for a picture
    it could not read."""
    engine = backend()
    if engine == "rapidocr":
        return _rapid_many([Path(p) for p in images], timeout)
    if engine == "tesseract":
        return _tesseract_many([Path(p) for p in images], language, timeout)
    if engine != "windows" or os.name != "nt":
        raise _unavailable()
    if not images:
        return []
    tag = {"de": "de-DE", "en": "en-US"}.get(language, language)
    handle, name = tempfile.mkstemp(prefix="flex3-ocr-", suffix=".txt")
    os.close(handle)
    listing = Path(name)
    try:
        listing.write_text("\n".join(str(Path(p).resolve()) for p in images), encoding="utf-8-sig")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(_script()), "-List", str(listing), "-Lang", tag],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                           creationflags=binaries.flags(low=True))
    finally:
        listing.unlink(missing_ok=True)
    rows = [x for x in r.stdout.decode("utf-8", "replace").splitlines() if x.strip().startswith("{")]
    if r.returncode != 0 or len(rows) != len(images):
        raise RuntimeError("Texterkennung fehlgeschlagen: " + r.stderr.decode("utf-8", "replace")[-300:])
    out = []
    for row in rows:
        data = json.loads(row)
        out.append(None if "error" in data else _tidy(data))
    return out


# ----------------------------------------------------------------------------------------- RapidOCR

HALVES_FROM = 900                    # pictures at least this tall are read in two overlapping halves
_rapid_lock = threading.Lock()       # one picture at a time; the engine spreads it over its threads


def _rapid_installed() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("rapidocr", "onnxruntime"))


@functools.cache
def _rapid():
    """The engine, made once: loading the models takes a second or two."""
    from rapidocr import RapidOCR
    threads = max(1, (os.cpu_count() or 2) // 2)          # the other half stays free for the server's requests
    return RapidOCR(params={"Global.log_level": "error",
                            "Global.max_side_len": 4000,  # its default would shrink a 2560-pixel frame first
                            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
                            "EngineConfig.onnxruntime.inter_op_num_threads": 1})


@functools.cache
def _rapid_ready() -> bool:
    """Installed and able to start. An install cut short (an update whose pip broke off) must not
    leave the server without text recognition: the choice then falls to Windows' own or Tesseract."""
    if not _rapid_installed():
        return False
    try:
        _rapid()
        return True
    except Exception:
        return False


def _rapid_engine():
    if not _rapid_installed():
        raise _unavailable()
    try:
        return _rapid()
    except Exception as e:                                 # models missing or onnxruntime broken
        raise RuntimeError(f"Texterkennung nicht verfügbar: RapidOCR startet nicht ({e})"[:300]) from e


def _rect(points, dy: int = 0) -> dict:
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return {"x": round(min(xs)), "y": round(min(ys)) + dy, "w": round(max(xs) - min(xs)), "h": round(max(ys) - min(ys))}


def rapid_lines(result, dy: int = 0, band: tuple[float, float] = (float("-inf"), float("inf"))) -> list[dict]:
    """RapidOCR's output as recognize()'s lines, moved down by dy; of a half only the lines whose
    middle lies in band, so that the overlap is not read twice."""
    texts = result.txts or ()
    boxes = result.boxes if result.boxes is not None else ()
    per_line = result.word_results or ()
    lines = []
    for i, (text, box) in enumerate(zip(texts, boxes)):
        middle = sum(float(p[1]) for p in box) / len(box) + dy
        if not band[0] <= middle < band[1] or not text.strip():
            continue
        words = [{"text": w[0].strip(), **_rect(w[2], dy)}
                 for w in (per_line[i] if i < len(per_line) else None) or () if w and w[0].strip()]
        lines.append({"text": text.strip(), "words": words or [{"text": text.strip(), **_rect(box, dy)}]})
    return lines


def _rapid_read(image: Path) -> dict:
    engine = _rapid_engine()
    try:
        from PIL import Image
        with Image.open(image) as img:
            picture = img.convert("RGB")
        width, height = picture.size
        if height < HALVES_FROM:
            parts = [(0, height, (float("-inf"), float("inf")))]
        else:
            cut, overlap = height // 2, height // 16
            parts = [(0, cut + overlap, (float("-inf"), cut)), (cut - overlap, height, (cut, float("inf")))]
        lines: list[dict] = []
        with _rapid_lock:
            for top, bottom, band in parts:
                result = engine(picture.crop((0, top, width, bottom)), return_word_box=True)
                lines += rapid_lines(result, top, band)
    except Exception as e:
        raise RuntimeError(f"Texterkennung fehlgeschlagen: {e}"[:300]) from e
    return {"width": width, "height": height, "lines": lines}


def _rapid_many(images: list[Path], timeout: float) -> list[dict | None]:
    _rapid_engine()                                        # missing altogether: say so once, not None for each
    deadline = time.monotonic() + timeout
    out: list[dict | None] = []
    for image in images:
        if time.monotonic() > deadline:
            raise subprocess.TimeoutExpired("rapidocr", timeout)
        try:
            out.append(_rapid_read(image.resolve()))
        except RuntimeError:
            out.append(None)
    return out


# ---------------------------------------------------------------------------------------- Tesseract

TESSERACT_LANGS = {"de": "deu", "en": "eng", "fr": "fra", "es": "spa", "it": "ita", "nl": "nld", "pl": "pol",
                   "pt": "por", "tr": "tur", "uk": "ukr", "ru": "rus", "ar": "ara", "zh": "chi_sim"}


@functools.cache
def _tesseract() -> str | None:
    named = os.environ.get("FLEX3_LIGHT_TESSERACT", "").strip()
    if named:
        return named if Path(named).is_file() else shutil.which(named)
    return shutil.which("tesseract")


@functools.cache
def _installed_languages() -> frozenset[str]:
    exe = _tesseract()
    if not exe:
        return frozenset()
    r = subprocess.run([exe, "--list-langs"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                       creationflags=binaries.flags())
    rows = [x.strip() for x in (r.stdout + r.stderr).decode("utf-8", "replace").splitlines()]
    return frozenset(x for x in rows if x and " " not in x and not x.endswith(":"))


def tesseract_languages(language: str) -> str:
    """The -l argument for a recording's language: its own model and English beside it, because
    slides and code mix both; only installed models, at least one."""
    have = _installed_languages()
    own = TESSERACT_LANGS.get(language.split("-")[0].lower(), language)
    wanted = [x for x in dict.fromkeys([own, "eng"]) if x in have]
    return "+".join(wanted) or ("eng" if not have or "eng" in have else sorted(have)[0])


def _tesseract_command(image: Path, language: str) -> list[str]:
    cmd = [_tesseract() or "tesseract", str(image), "stdout", "-l", tesseract_languages(language), "tsv"]
    if os.name != "nt" and shutil.which("nice"):            # the pipeline yields to the server's requests
        cmd = ["nice", "-n", "10", *cmd]
    return cmd


def parse_tsv(text: str) -> dict:
    """Tesseract's TSV as recognize() returns it: the page's size, then one line per (block,
    paragraph, line) with its words; words it could not read (conf -1, empty) are left out."""
    width = height = 0
    lines: dict[tuple, list[dict]] = {}
    for row in csv.DictReader(io.StringIO(text), delimiter="\t", quoting=csv.QUOTE_NONE):
        try:
            level = int(row["level"])
        except (KeyError, TypeError, ValueError):
            continue
        if level == 1:
            width, height = int(row["width"]), int(row["height"])
            continue
        word = (row.get("text") or "").strip()
        if level != 5 or not word or float(row.get("conf") or -1) < 0:
            continue
        key = (row["page_num"], row["block_num"], row["par_num"], row["line_num"])
        lines.setdefault(key, []).append({"text": word, "x": int(row["left"]), "y": int(row["top"]),
                                          "w": int(row["width"]), "h": int(row["height"])})
    return {"width": width, "height": height,
            "lines": [{"text": " ".join(w["text"] for w in words), "words": words} for words in lines.values()]}


def _tesseract_run(image: Path, language: str, timeout: float) -> dict:
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}          # one core each; several pictures run side by side
    r = subprocess.run(_tesseract_command(image, language), stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=timeout, env=env, creationflags=binaries.flags(low=True))
    out = r.stdout.decode("utf-8", "replace")
    if r.returncode != 0 or not out.startswith("level"):
        raise RuntimeError("Texterkennung fehlgeschlagen: " + (r.stderr.decode("utf-8", "replace") or out)[-300:])
    data = parse_tsv(out)
    if not data["width"]:
        raise RuntimeError("Texterkennung fehlgeschlagen: Tesseract nannte keine Bildgröße")
    return data


def _tesseract_read(image: Path, language: str) -> dict:
    if not _tesseract():
        raise _unavailable()
    return _tesseract_run(image.resolve(), language, 60)


def _tesseract_many(images: list[Path], language: str, timeout: float) -> list[dict | None]:
    if not _tesseract():
        raise _unavailable()
    if not images:
        return []
    deadline = time.monotonic() + timeout

    def one(image: Path) -> dict | None:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            return _tesseract_run(image.resolve(), language, min(60.0, left))
        except (RuntimeError, subprocess.TimeoutExpired, OSError):
            return None

    workers = max(1, min(len(images), (os.cpu_count() or 2) // 2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        out = list(pool.map(one, images))
    if time.monotonic() > deadline:
        raise subprocess.TimeoutExpired("tesseract", timeout)
    return out


def _tidy(data: dict) -> dict:
    lines = data.get("lines") or []
    if isinstance(lines, dict):                                     # PowerShell drops the list around a single line
        lines = [lines]
    for line in lines:
        if isinstance(line.get("words"), dict):
            line["words"] = [line["words"]]
    data["lines"] = lines
    return data


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def find(result: dict, query: str, pad: float = 0.006) -> list[dict]:
    """Regions of the words that make up the query, as fractions [x, y, w, h] of the picture, padded a little.

    An empty query returns every line, for scanning a picture for anything personal."""
    width, height = float(result["width"]), float(result["height"])
    found = []
    q = _norm(query)
    for line in result["lines"]:
        words = line.get("words") or []
        if not words:
            continue
        if not q:
            hits = [words]
        else:
            hits = []
            tokens = [_norm(w["text"]) for w in words]
            for i in range(len(words)):                            # the shortest run of words containing the query
                text = ""
                for j in range(i, len(words)):
                    text = (text + " " + tokens[j]).strip()
                    if q in text or q.replace(" ", "") in text.replace(" ", ""):
                        hits.append(words[i:j + 1])
                        break
                    if len(text) > len(q) + 40:
                        break
            hits = [h for h in hits if not any(h is not o and set(map(id, o)) < set(map(id, h)) for o in hits)]
        for run in hits:
            x0 = min(w["x"] for w in run); y0 = min(w["y"] for w in run)
            x1 = max(w["x"] + w["w"] for w in run); y1 = max(w["y"] + w["h"] for w in run)
            px, py = pad, pad * width / height
            region = [max(0.0, x0 / width - px), max(0.0, y0 / height - py),
                      min(1.0, (x1 - x0) / width + 2 * px), min(1.0, (y1 - y0) / height + 2 * py)]
            found.append({"text": " ".join(w["text"] for w in run), "line": line["text"],
                          "region": [round(v, 4) for v in region]})
    return found[:60]
