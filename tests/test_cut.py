"""The cut: edit list, rules, the agent's workbench and its loop, without a network."""
from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import cut_agent, cut_rules, cut_tools, edit, llm  # noqa: E402

WORDS = [{"word": w, "start": s, "end": s + 0.4} for w, s in
         [("Hallo,", 5.0), ("hört", 5.5), ("man", 6.0), ("mich?", 6.5), ("Gut.", 8.0), ("Heute", 9.0),
          ("geht", 9.5), ("es", 10.0), ("los.", 10.5), ("Weiter", 50.0), ("geht's.", 50.6)]]


def test_snap_moves_boundaries_out_of_words():
    assert edit.snap(5.2, WORDS) == 4.88                  # nearer the start of "Hallo," -> just before it
    assert edit.snap(6.35, WORDS) == 6.45                 # nearer the end of "man" -> into the short gap after it
    assert edit.snap(20.0, WORDS) == 20.0                 # in a pause: stays


def test_kept_problems_and_chapters():
    e = edit.new(60.0)
    edit.add(e, edit.item("cut", 0, 4.6, "Stille", "rule", 0.9, "accepted"))
    edit.add(e, edit.item("pause", 11.5, 49.5, "Übung", "rule", 0.7, "accepted", mode="card"))
    edit.add(e, edit.item("cut", 49.9, 50.0, "Rest", "agent", 0.3, "proposed"))
    assert edit.kept(e) == [(4.6, 11.5), (49.5, 60.0)]
    assert any("Rest von 0.4" in p for p in edit.problems(e))                 # between 49.5 and 49.9
    edit.add(e, edit.item("chapter", 3.0, None, "Einstieg", "agent", title="Einstieg"))
    assert any("0:00" in p for p in edit.problems(e)) and any("drei Kapiteln" in p for p in edit.problems(e))


def test_rules_edges_pauses_programs():
    activity = [[0, 12, "POWERPNT.EXE", "Folien"], [12, 20, "chrome.exe", "Moodle"],
                [20, 25, "chrome.exe", "Posteingang - Gmail"], [25, 25.5, "OUTLOOK.EXE", "x"],
                [26, 40, "OUTLOOK.EXE", "Posteingang"], [41, 45, "OUTLOOK.EXE", "Posteingang"]]
    items = cut_rules.propose(WORDS, 60.0, activity, {"pause_min": 30, "keep_programs": []})
    kinds = [(x["kind"], x["rule"] if "rule" in x else x["params"]["rule"], x["state"]) for x in items]
    assert ("cut", "edge", "accepted") in kinds                   # 5 s of silence at the start, 9 s at the end
    assert sum(1 for k in kinds if k[1] == "edge") == 2
    pause = next(x for x in items if x["kind"] == "pause")
    assert pause["start"] == 11.4 and pause["end"] == 49.5 and pause["params"]["mode"] == "card"
    programs = [x for x in items if x["params"].get("rule") == "program"]
    assert [(x["start"], x["end"]) for x in programs] == [(20, 25), (26, 45)]   # blip skipped, Outlook merged
    assert all(x["state"] == "proposed" for x in programs)
    always = cut_rules.programs(activity, cut_rules.policy({"cut_programs": ["outlook.exe"]}))
    assert any(x["state"] == "accepted" and x["start"] == 26 for x in always)
    kept = cut_rules.programs(activity, cut_rules.policy({"keep_programs": ["chrome.exe"]}))
    assert all(x["start"] != 20 for x in kept)                     # the browser stays
    assert cut_rules.program_summary(activity)[0] == {"program": "OUTLOOK.EXE", "seconds": 18.5}


def _session(folder: Path) -> Path:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=60",
                    "-f", "lavfi", "-i", "testsrc2=s=640x360:r=10:d=60", "-shortest", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", str(folder / "recording.mp4")],
                   stdin=subprocess.DEVNULL, capture_output=True, check=True)
    (folder / "session.json").write_text(json.dumps({"session_id": "x", "course_name": "M", "duration_sec": 60}),
                                         encoding="utf-8")
    (folder / "transcript.json").write_text(json.dumps({"language": "de", "duration": 60.0, "words": WORDS,
                                                        "segments": [{"start": 5.0, "end": 10.9, "text": "Hallo."}]}),
                                            encoding="utf-8")
    (folder / "activity.json").write_text(json.dumps({"activity": [[0, 60, "POWERPNT.EXE", "Folien"]], "private": []}),
                                          encoding="utf-8")
    return folder


def test_workbench_pictures_sound_and_proposals(tmp_path):
    b = cut_tools.Workbench(_session(tmp_path))
    try:
        assert Image.open(io.BytesIO(b.frame(12.0, "program", 320))).size == (320, 180)
        sheet = Image.open(io.BytesIO(b.contact_sheet(0, 60, 6, "program")))
        assert sheet.size[0] > 1000
        loud = b.loudness(0, 10)
        assert len(loud["db"]) == 10 and loud["lecturer_level"] is not None
        x = b.propose("cut", 5.2, 6.35, "Mikrofontest", 0.6)      # bounds snapped out of words
        assert (x["start"], x["end"]) == (4.88, 6.45) and x["source"] == "agent"
        assert x["state"] == "accepted" and x["category"] == "other"            # the agent decides
        b.change(x["id"], reason="Mikrofontest am Anfang", category="technical")
        saved = json.loads((tmp_path / "edit.json").read_text(encoding="utf-8"))["items"][0]
        assert saved["reason"] == "Mikrofontest am Anfang" and saved["category"] == "technical"
        rule = b.add_rules()[0]                                    # the silence before the first word
        b.assess(rule["id"], "disagree", "Der Mikrofontest gehört mit dazu.")
        better = b.propose("cut", 0, 8.3, "Stille und Mikrofontest", 0.8, replaces=[rule["id"], "unknown"],
                           category="technical")
        assert better["replaces"] == [rule["id"]] and rule["state"] == "rejected" and rule["reason"].startswith("Stille")
        assert rule["assessment"] == {"verdict": "disagree", "reason": "Der Mikrofontest gehört mit dazu."}
        try:
            b.change(rule["id"], reason="überschrieben")
            raise AssertionError("a rule's proposal must not be changed by the agent")
        except ValueError:
            pass
        assert b.overview()["programs"][0]["program"] == "POWERPNT.EXE"
    finally:
        b.close()


class FakeModel:
    """Answers like the Responses API: first a contact sheet and a proposal, then finish."""
    model = "fake"

    def __init__(self):
        self.bodies = []

    def create(self, body):
        self.bodies.append(body)
        n = len(self.bodies)
        if n == 1:
            calls = [("get_contact_sheet", {"start": 0, "end": 12, "count": 4, "track": "program"}),
                     ("propose", {"kind": "cut", "start": 5.2, "end": 8.3, "reason": "Mikrofontest", "confidence": 0.7,
                                  "params": {}}),
                     ("propose", {"kind": "chapter", "start": 0, "end": None, "reason": "Beginn", "confidence": 0.8,
                                  "params": {"title": "Einstieg"}})]
        else:
            calls = [("check_edit", {}), ("finish", {"summary": "Mikrofontest am Anfang vorgeschlagen."})]
        return {"id": f"r{n}", "usage": {"input_tokens": 100, "output_tokens": 20},
                "output": [{"type": "function_call", "call_id": f"c{n}{i}", "name": name, "arguments": json.dumps(a)}
                           for i, (name, a) in enumerate(calls)]}


def responses(fake) -> llm.OpenAIResponses:
    """The real Responses adapter, with a fake in place of the network."""
    return llm.OpenAIResponses("k", "fake", post=lambda url, body, headers, timeout: fake.create(body))


def test_agent_loop_uses_tools_and_writes_the_list(tmp_path):
    b = cut_tools.Workbench(_session(tmp_path))
    model = FakeModel()
    try:
        summary = cut_agent.CutAgent(b, responses(model)).run()
    finally:
        b.close()
    assert summary == "Mikrofontest am Anfang vorgeschlagen."
    first = model.bodies[0]["input"][0]["content"][0]["text"]
    assert "Rule proposals" in first and "Stille vor dem ersten Wort" in first and "[0:05 5.0-10.9] Hallo." in first
    second = model.bodies[1]
    assert second["previous_response_id"] == "r1"
    assert [x["type"] for x in second["input"][:3]] == ["function_call_output"] * 3
    assert second["input"][3]["content"][1]["type"] == "input_image"          # the contact sheet follows as a picture
    saved = json.loads((tmp_path / "edit.json").read_text(encoding="utf-8"))
    assert {x["kind"] for x in saved["items"]} >= {"cut", "chapter"} and saved["agent"]["images"] == 1
    agent = saved["agent"]
    assert agent["rounds"] == 2 and agent["usage"]["input_tokens"] == 200 and agent["seconds"] >= 0
    assert agent["adapter"] == "OpenAIResponses" and agent["model"] == "fake"
    copy = json.loads((tmp_path / cut_agent.AGENT_COPY).read_text(encoding="utf-8"))
    assert copy["items"] == saved["items"]                                    # the agent's own list, kept
    log = [json.loads(x) for x in (tmp_path / "edit.log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[0]["event"] == "start" and log[-1]["event"] == "finish"
    assert [x["round"] for x in log if x["event"] == "round"] == [1, 2]


class Stuck:
    """A model that asks for the same thing again and again."""
    model = "stuck"

    def __init__(self):
        self.rounds = 0

    def complete(self, instructions, messages, tools):
        self.rounds += 1
        return llm.Reply("", [llm.ToolCall(f"c{self.rounds}", "list_items", {})], llm.Usage(10, 5, 1, 0))


def test_only_an_emergency_stop_ends_a_loop_that_goes_nowhere(tmp_path):
    b = cut_tools.Workbench(_session(tmp_path))
    model = Stuck()
    try:
        summary = cut_agent.CutAgent(b, model).run()
    finally:
        b.close()
    assert model.rounds == cut_agent.SAME_ROUNDS and summary.startswith("Notstopp")
    saved = json.loads((tmp_path / "edit.json").read_text(encoding="utf-8"))
    assert saved["agent"]["usage"] == {"input_tokens": 40, "cached_tokens": 20, "output_tokens": 4,
                                       "reasoning_tokens": 0}
    assert not [x for x in saved["items"] if x["state"] == "proposed"]       # nothing left open all the same
    log = [json.loads(x) for x in (tmp_path / "edit.log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert any(x["event"] == "stopped" for x in log)


def test_runner_proposes_the_cut_after_the_subtitles(tmp_path, monkeypatch):
    import pipeline_runner
    folder = tmp_path / "2026-10-28 - Test"
    folder.mkdir()
    (folder / "session.json").write_text(json.dumps({"session_id": "x"}), encoding="utf-8")
    (folder / "pipeline.json").write_text(json.dumps({"steps": {"transcribe": {"state": "done"},
                                                                "subtitles": {"state": "done"}}}), encoding="utf-8")
    calls = []

    def fake_run(f, key, listener, settings, progress, config=None):
        calls.append((key("openai"), settings["pause_mode"]))
        assert config["model"] == "gpt-6.2-sol"                        # the default of the stage
        progress("Schnitt-Agent: propose (Runde 1)")
        e = edit.new(60)
        e["agent"] = {"model": "fake"}
        edit.save(f, e)
        return e
    screened = []

    def fake_screening(f, listener, settings, progress):
        screened.append(f)
        n = json.loads((f / "session.json").read_text(encoding="utf-8")).get("lecturers", 1)
        (f / "privacy.json").write_text(json.dumps({"checked": {"lecturers": n}, "locks": [], "candidates": []}),
                                        encoding="utf-8")
    monkeypatch.setattr(pipeline_runner.cut_agent, "run", fake_run)
    monkeypatch.setattr(pipeline_runner.screening, "run", fake_screening)
    outlined = []

    def fake_outline(f, key, settings, progress, config):
        outlined.append(config["model"])
        (f / "outline.json").write_text('{"phases": [], "topics": [], "inputs": []}', encoding="utf-8")
    monkeypatch.setattr(pipeline_runner.outline, "run", fake_outline)
    reviewed = []
    monkeypatch.setattr(pipeline_runner.cut_review, "check_and_fix",
                        lambda f, key, listener, settings, progress, models: reviewed.append(f))
    monkeypatch.setattr(pipeline_runner.cut_review, "run",
                        lambda f, key, listener, settings, progress, models: reviewed.append(("again", f)))
    monkeypatch.setattr(pipeline_runner.services, "key", lambda s: "sk" if s == "openai" else None)
    settings = {"auto": False, **cut_rules.policy(None)}
    r = pipeline_runner.PipelineRunner(tmp_path / "q.json", lambda: True, lambda m: [], lambda f: settings)
    r.enqueue(folder)
    assert r._process(folder) and calls == []                    # switched off: nothing proposed
    settings["auto"] = True
    r.enqueue(folder)
    assert r._process(folder) and calls == [("sk", "card")] and screened == [folder] and outlined == ["gpt-6.2-sol"]   # screening first, once
    assert pipeline_runner.read_state(folder)["steps"]["cut"]["state"] == "done" and reviewed == [folder]
    assert r.describe(folder) == "Schnitt vorgeschlagen, wartet auf deine Freigabe"
    assert r.redo_check(folder) and r._process(folder) and reviewed[-1] == ("again", folder)   # after the lecturer's changes
    assert "check_requested" not in pipeline_runner.read_state(folder)
    assert r.redo_cut(folder) and (folder / "edit.previous.json").exists() and not (folder / "edit.json").exists()
    staged = []

    def fake_stages(f, key, listener, settings, progress, models):
        staged.append(f)
        e = edit.new(60)
        e["agent"] = {"model": "fake", "version": 2}
        edit.save(f, e)
        return e
    monkeypatch.setattr(pipeline_runner.cut_stages, "run", fake_stages)
    assert r.redo_cut(folder, 2) and pipeline_runner.read_state(folder)["cut_version"] == 2   # the lecturer's wish
    assert r._process(folder) and staged == [folder] and len(calls) == 1                     # version 2, not 1
    assert r.redo_cut(folder) and "cut_version" not in pipeline_runner.read_state(folder)    # back to the default
    assert r._process(folder) and len(screened) == 1 and len(outlined) == 1                 # screening and outline reused
    (folder / "session.json").write_text(json.dumps({"session_id": "x", "lecturers": 2}), encoding="utf-8")
    assert r.redo_cut(folder) and r._process(folder)
    assert len(screened) == 2 and len(outlined) == 2                # two lecturers now: screened and outlined anew


def test_the_lecturer_approves_moves_and_remembers_programs(tmp_path):
    import library
    from shelf import shelf
    folder = _session(tmp_path)
    (folder / "pipeline.json").write_text(json.dumps({"steps": {"transcribe": {"state": "done"},
                                                                "subtitles": {"state": "done"}}}), encoding="utf-8")
    (folder / "activity.json").write_text(json.dumps({"activity": [[0, 30, "POWERPNT.EXE", "Folien"],
                                                                   [30, 40, "OUTLOOK.EXE", "Posteingang"]]}),
                                          encoding="utf-8")
    b = cut_tools.Workbench(folder)
    b.add_rules()
    b.close()
    c = shelf(tmp_path, {"x": folder})                    # on the server since phase 5
    assert library.stations(folder)["cut"] == "review"
    e = edit.load(folder)
    outlook = next(x for x in e["items"] if x["params"].get("rule") == "program")
    assert outlook["state"] == "proposed"
    assert "offen" in c.approve_cut("x")                  # open proposals block the approval
    assert c.set_program_rule("x", "OUTLOOK.EXE", "cut") == ""
    e = edit.load(folder)
    assert c.cut_settings()["cut_programs"] == ["outlook.exe"]
    outlook = next(x for x in e["items"] if x["params"].get("rule") == "program")
    assert outlook["state"] == "accepted"                 # remembered: now cut by itself
    pause = next(x for x in e["items"] if x["kind"] == "pause")
    assert c.change_cut_item("x", pause["id"], {"state": "rejected", "start": 12.0}) == ""
    assert c.add_cut_item("x", "cut", 5.2, 6.35) == ""    # snapped out of the words
    own = next(x for x in edit.load(folder)["items"] if x["source"] == "lecturer")
    assert (own["start"], own["end"], own["state"]) == (4.88, 6.45, "accepted")
    c.pipeline.enqueue = lambda f: None                   # rendering is tested in test_render.py
    assert c.approve_cut("x") == "" and library.stations(folder)["cut"] == "queued"   # approved, video follows
    assert c.change_cut_item("x", own["id"], {"end": 7.0}) == "" and library.stations(folder)["cut"] == "review"
    assert c.remove_cut_item("x", pause["id"]).startswith("Nur selbst")


def test_find_turns_words_into_regions():
    from pipeline import ocr
    result = {"width": 1000, "height": 500, "lines": [
        {"text": "Mail an max.muster@example.org senden", "words": [
            {"text": "Mail", "x": 100, "y": 50, "w": 40, "h": 20}, {"text": "an", "x": 150, "y": 50, "w": 20, "h": 20},
            {"text": "max.muster@example.org", "x": 180, "y": 50, "w": 220, "h": 20},
            {"text": "senden", "x": 410, "y": 50, "w": 60, "h": 20}]},
        {"text": "expose. qmd", "words": [{"text": "expose.", "x": 600, "y": 300, "w": 60, "h": 18},
                                          {"text": "qmd", "x": 665, "y": 300, "w": 30, "h": 18}]}]}
    hit = ocr.find(result, "MAX.MUSTER@example.org")
    assert len(hit) == 1 and hit[0]["text"] == "max.muster@example.org"
    x, y, w, h = hit[0]["region"]
    assert x < 0.18 < x + w and 0.4 < x + w < 0.41 and y < 0.1 < y + h       # covers the word, padded a little
    assert ocr.find(result, "expose.qmd")[0]["text"] == "expose. qmd"             # OCR's stray space is forgiven
    assert len(ocr.find(result, "")) == 2 and ocr.find(result, "nicht da") == []


def _ocr_picture(path):
    from PIL import ImageDraw, ImageFont
    from pipeline import style
    img = Image.new("RGB", (900, 200), "white")
    font = ImageFont.truetype(style.system_font("regular", "arial.ttf"), 44)
    ImageDraw.Draw(img).text((40, 70), "Matrikelnummer 4711 Exposé", fill="black", font=font)
    img.save(path)
    return path


def _ocr_reads(result):
    from pipeline import ocr
    hit = ocr.find(result, "4711")
    assert hit and 0.3 < hit[0]["region"][0] < 0.7 and "Exposé" in " ".join(l["text"] for l in result["lines"])


def test_ocr_reads_a_picture(tmp_path):
    """With whatever engine this machine has: RapidOCR with the server's requirements, else Windows' own
    or Tesseract."""
    import pytest
    from pipeline import ocr
    try:
        result = ocr.recognize(_ocr_picture(tmp_path / "a.png"), "de")
    except RuntimeError as e:                                                    # no OCR on this machine
        pytest.skip(str(e))
    _ocr_reads(result)


def test_tesseract_reads_a_picture(tmp_path, monkeypatch):
    import pytest
    from pipeline import ocr
    monkeypatch.setenv("FLEX3_LIGHT_OCR", "tesseract")
    if not ocr._tesseract():
        pytest.skip("Tesseract is not installed")
    picture = _ocr_picture(tmp_path / "a.png")
    _ocr_reads(ocr.recognize(picture, "de"))
    many = ocr.recognize_many([picture, tmp_path / "missing.png", picture], "de")
    assert many[1] is None and many[0] and many[2]
    _ocr_reads(many[2])


def test_rapidocr_reads_a_picture_and_its_halves(tmp_path, monkeypatch):
    import pytest
    from PIL import ImageDraw, ImageFont
    from pipeline import ocr, style
    monkeypatch.setenv("FLEX3_LIGHT_OCR", "rapidocr")
    if not ocr._rapid_installed():
        pytest.skip("RapidOCR is not installed")
    picture = _ocr_picture(tmp_path / "a.png")
    _ocr_reads(ocr.recognize(picture, "de"))
    many = ocr.recognize_many([picture, tmp_path / "missing.png", picture], "de")
    assert many[1] is None and many[0] and many[2]
    # a tall frame is read in two halves: a line in the overlap is found once, at its true place
    tall = Image.new("RGB", (1600, 1200), "white")
    draw = ImageDraw.Draw(tall)
    font = ImageFont.truetype(style.system_font("regular", "arial.ttf"), 40)
    draw.text((100, 100), "Oben steht Matrikelnummer 4711", fill="black", font=font)
    draw.text((100, 580), "In der Mitte julia.schroeder@example.org", fill="black", font=font)
    draw.text((100, 1050), "Unten steht Raum SI 0109", fill="black", font=font)
    tall.save(tmp_path / "tall.png")
    result = ocr.recognize(tmp_path / "tall.png", "de")
    assert (result["width"], result["height"]) == (1600, 1200)
    middle = ocr.find(result, "julia.schroeder@example.org")
    assert len(middle) == 1 and 0.47 < middle[0]["region"][1] < 0.5
    assert 0.85 < ocr.find(result, "0109")[0]["region"][1] < 0.9


def test_rapidocr_output_becomes_lines_with_words():
    from types import SimpleNamespace
    from pipeline import ocr
    result = SimpleNamespace(
        txts=("Mail an max.muster@example.org", "expose. qmd", "ganz unten"),
        boxes=[[[100, 50], [400, 50], [400, 70], [100, 70]], [[600, 300], [695, 300], [695, 318], [600, 318]],
               [[10, 480], [90, 480], [90, 495], [10, 495]]],
        word_results=((("Mail", 0.99, [[100, 50], [140, 50], [140, 70], [100, 70]]),
                       ("an", 0.98, [[150, 50], [170, 50], [170, 70], [150, 70]]),
                       ("max.muster@example.org", 0.97, [[180, 50], [400, 50], [400, 70], [180, 70]])),
                      (), (("ganz", 0.9, [[10, 480], [40, 480], [40, 495], [10, 495]]),)))
    lines = ocr.rapid_lines(result, dy=100, band=(0, 500))
    assert [l["text"] for l in lines] == ["Mail an max.muster@example.org", "expose. qmd"]   # the third lies below
    assert lines[0]["words"][2] == {"text": "max.muster@example.org", "x": 180, "y": 150, "w": 220, "h": 20}
    assert lines[1]["words"] == [{"text": "expose. qmd", "x": 600, "y": 400, "w": 95, "h": 18}]  # no words: the line
    empty = SimpleNamespace(txts=None, boxes=None, word_results=())
    assert ocr.rapid_lines(empty) == []


def test_tesseract_tsv_becomes_lines_with_words():
    from pipeline import ocr
    tsv = "\n".join("\t".join(map(str, r)) for r in [
        ("level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width", "height", "conf", "text"),
        (1, 1, 0, 0, 0, 0, 0, 0, 1000, 500, -1, ""),
        (2, 1, 1, 0, 0, 0, 100, 50, 370, 20, -1, ""),
        (4, 1, 1, 1, 1, 0, 100, 50, 370, 20, -1, ""),
        (5, 1, 1, 1, 1, 1, 100, 50, 40, 20, 96.1, "Mail"),
        (5, 1, 1, 1, 1, 2, 150, 50, 20, 20, 95.0, "an"),
        (5, 1, 1, 1, 1, 3, 180, 50, 220, 20, 88.5, "max.muster@example.org"),
        (5, 1, 1, 1, 1, 4, 410, 50, 1, 20, 12.0, " "),
        (4, 1, 2, 1, 1, 0, 600, 300, 95, 18, -1, ""),
        (5, 1, 2, 1, 1, 1, 600, 300, 60, 18, 70.0, "expose."),
        (5, 1, 2, 1, 1, 2, 665, 300, 30, 18, 71.0, "qmd"),
    ]) + "\n"
    result = ocr.parse_tsv(tsv)
    assert (result["width"], result["height"]) == (1000, 500)
    assert [l["text"] for l in result["lines"]] == ["Mail an max.muster@example.org", "expose. qmd"]
    assert result["lines"][0]["words"][2] == {"text": "max.muster@example.org", "x": 180, "y": 50, "w": 220, "h": 20}
    assert ocr.find(result, "expose.qmd")[0]["text"] == "expose. qmd"


def test_ocr_engine_follows_the_setting(monkeypatch, tmp_path):
    import pytest
    from pipeline import ocr
    monkeypatch.setenv("FLEX3_LIGHT_OCR", "off")
    assert ocr.backend() == ""
    with pytest.raises(RuntimeError, match="nicht eingerichtet"):
        ocr.recognize_many([tmp_path / "a.png"])
    monkeypatch.setenv("FLEX3_LIGHT_OCR", "tesseract")
    monkeypatch.setenv("FLEX3_LIGHT_TESSERACT", str(tmp_path / "no-tesseract"))
    ocr._tesseract.cache_clear()
    try:
        assert ocr.backend() == "tesseract"
        with pytest.raises(RuntimeError, match="Tesseract ist auf diesem Server nicht installiert"):
            ocr.recognize(tmp_path / "a.png")
    finally:
        ocr._tesseract.cache_clear()
    monkeypatch.setattr(ocr, "_rapid_installed", lambda: False)
    monkeypatch.setenv("FLEX3_LIGHT_OCR", "rapidocr")
    with pytest.raises(RuntimeError, match="RapidOCR ist auf diesem Server nicht installiert"):
        ocr.recognize_many([tmp_path / "a.png"])
    monkeypatch.delenv("FLEX3_LIGHT_OCR")
    ocr._rapid_ready.cache_clear()
    try:
        assert ocr.backend() in ("windows", "tesseract", "")                    # without the package: the others
        ocr._rapid_ready.cache_clear()
        monkeypatch.setattr(ocr, "_rapid_installed", lambda: True)
        monkeypatch.setattr(ocr, "_rapid", lambda: (_ for _ in ()).throw(ImportError("onnxruntime half installed")))
        assert ocr.backend() in ("windows", "tesseract", "")                    # installed but broken: the others too
        ocr._rapid_ready.cache_clear()
        monkeypatch.setattr(ocr, "_rapid", lambda: object())
        assert ocr.backend() == "rapidocr"                                      # working: RapidOCR everywhere
    finally:
        ocr._rapid_ready.cache_clear()


def test_tesseract_gets_the_recording_language_and_english(monkeypatch):
    from pipeline import ocr
    monkeypatch.setattr(ocr, "_installed_languages", lambda: frozenset({"deu", "eng", "osd"}))
    assert ocr.tesseract_languages("de") == "deu+eng"
    assert ocr.tesseract_languages("en") == "eng"
    assert ocr.tesseract_languages("fr") == "eng"                                # French not installed: English alone
    monkeypatch.setattr(ocr, "_installed_languages", lambda: frozenset({"deu"}))
    assert ocr.tesseract_languages("de") == "deu"


def test_agent_leaves_nothing_open_and_the_summary_has_one_shape(tmp_path):
    b = cut_tools.Workbench(_session(tmp_path))
    try:
        rules = b.add_rules()                                     # edges accepted, the pause waits
        pause = next(x for x in rules if x["kind"] == "pause")
        assert pause["state"] == "proposed" and any("Noch nicht entschieden" in p for p in b.check())
        b.propose("cut", 5.2, 8.3, "Mikrofontest", 0.9, category="technical")
        b.propose("blur", 20, 30, "Mailadresse im Browser", 0.8, category="privacy", region=[0.1, 0.1, 0.2, 0.05])
        with pytest.raises(ValueError, match="topic pieces"):     # since 2026-11-12 short videos are topic videos
            b.propose("clip", 9, 50, "Steht für sich", 0.7, title="Wie man anfängt")
        edit.add(b.edit, edit.item("clip", 9, 50, "Steht für sich", "agent", 0.7, "accepted", title="Wie man anfängt"))
        b.propose("chapter", 0, None, "Beginn", 0.9, title="Einstieg")
        b.set_summary([{"category": "technical", "text": "Ein Mikrofontest am Anfang."},
                       {"category": "nonsense", "text": "x"}], [{"id": pause["id"], "why": "knapp"}],
                      ["Mikrofon war anfangs leise.", " "])
        assert b.decide_rest() == 1 and pause["state"] == "accepted" and pause["decided_by"] == "fallback"
        s = edit.summary(b.edit)
    finally:
        b.close()
    labels = [c["label"] for c in s["cuts"]]
    assert labels[0] == "Lange Pausen" and set(labels) == {"Lange Pausen", "Leerlauf", "Technik", "Datenschutz"}
    tech = next(c for c in s["cuts"] if c["category"] == "technical")
    assert tech["count"] == 1 and tech["text"] == "Ein Mikrofontest am Anfang."
    assert next(c for c in s["cuts"] if c["category"] == "privacy")["hidden"] == 1
    assert s["clips"] == ["Wie man anfängt"] and s["chapters"] == ["Einstieg"]
    assert s["check"] == [{"id": pause["id"], "why": "knapp"}] and s["notes"] == ["Mikrofon war anfangs leise."]
    assert s["kept"] < s["duration"]


def test_switched_off_kinds_are_not_proposed(tmp_path):
    off = {"kinds_off": ["blur", "zoom", "pause"]}
    rules = cut_rules.propose(WORDS, 60.0, [], off)
    assert rules and all(x["kind"] != "pause" for x in rules)                 # the edges stay, the pause does not
    tools = cut_agent.tools_for(set(off["kinds_off"]))
    kinds = next(t for t in tools if t["name"] == "propose")["parameters"]["properties"]["kind"]["enum"]
    assert "blur" not in kinds and "zoom" not in kinds and "cut" in kinds
    assert "blur" in next(t for t in cut_agent.TOOLS if t["name"] == "propose")["parameters"]["properties"]["kind"]["enum"]
    assert "switched off: blur, pause, zoom" in cut_agent.instructions_for(set(off["kinds_off"]))
    b = cut_tools.Workbench(_session(tmp_path), off)
    try:
        try:
            b.propose("blur", 5, 9, "Mail", 0.8, category="privacy", region=[0.1, 0.1, 0.2, 0.05])
            raise AssertionError("a switched-off kind must be refused")
        except ValueError as e:
            assert "switched blur off" in str(e)
        assert b.propose("cut", 5.2, 8.3, "Mikrofontest", 0.8, category="technical")["kind"] == "cut"
    finally:
        b.close()


def _profile_of(c, tmp_path):
    """A core without OBS gets a local profile, where the cut settings live since 2026-11-09."""
    import threading
    from types import SimpleNamespace

    import lecturer_profile
    c.profile = lecturer_profile.Profile(tmp_path / "profile.json")
    c.delivery = SimpleNamespace(wake=threading.Event())


def test_nothing_starts_after_a_recording_unless_set(tmp_path):
    import core
    from shelf import shelf
    c = core.Core.__new__(core.Core)
    c.settings, c.save = {}, lambda: None
    _profile_of(c, tmp_path)
    folder = tmp_path / "rec"
    folder.mkdir()
    assert c.after_recording() == "nothing" and c.cut_settings()["auto"] is False
    mine = shelf(tmp_path, {"x": folder})                 # started by hand on the server's page
    assert mine.start_transcription("x") == "" and mine.pipeline.queued(folder)
    c.set_after_recording("cut")
    assert c.after_recording() == "cut" and c.cut_settings()["auto"] is True
    c.profile.set_preferences({"cut.auto": True})        # an older stored switch does not count any more
    c.set_after_recording("transcribe")
    assert c.cut_settings()["auto"] is False
    c.set_after_recording("everything")                   # unknown values are ignored
    assert c.after_recording() == "transcribe"


def test_changing_one_cut_setting_keeps_the_default_title_rule(tmp_path, monkeypatch):
    import core
    import pipeline.cut_rules as rules
    c = core.Core.__new__(core.Core)
    _profile_of(c, tmp_path)
    c.set_cut_settings({"pause_min": 40})
    assert c.cut_settings()["cut_titles"] == sorted(rules.DEFAULT_POLICY["cut_titles"])
    monkeypatch.setattr(core, "save_settings", lambda s: None)
    settings = {"cut": {"cut_titles": [], "pause_min": 20}}     # written by the bug before 2026-11-09
    fresh = core.Core.__new__(core.Core)
    _profile_of(fresh, tmp_path / "other")
    core._move_preferences_to_profile(settings, fresh.profile)
    assert fresh.cut_settings()["cut_titles"] == rules.DEFAULT_POLICY["cut_titles"]


def test_the_activity_goes_to_the_server_without_titles(tmp_path):
    from types import SimpleNamespace

    import delivery
    import lecturer_profile
    p = lecturer_profile.Profile(tmp_path / "profile.json")
    p.set_preferences({"cut.cut_titles": ["moodle"]})
    d = delivery.Delivery(tmp_path / "raw", None, profile=p)
    s = SimpleNamespace(data={"activity": [[0, 5, "chrome.exe", "Kurs - Moodle - Google Chrome"],
                                           [5, 9, "chrome.exe", "Gmail - Posteingang"]], "private": [[1, 2]]})
    assert d._activity_for_server(s) == {"activity": [[0, 5, "chrome.exe", "moodle"], [5, 9, "chrome.exe", ""]],
                                         "private": [[1, 2]]}
    assert d._activity_for_server(SimpleNamespace(data={})) is None


def test_spans_stay_inside_the_recording_without_slivers(tmp_path):
    b = cut_tools.Workbench(_session(tmp_path))
    try:
        b.edit["duration"] = 59.97                 # the edit list measures the recording a little shorter
        x = b.propose("cut", 52.0, 60.0, "Schluss", 0.8, category="organisation")
        assert x["end"] == 59.97 and not any("außerhalb" in p for p in edit.problems(b.edit))
        assert b.change(x["id"], end=59.6)["end"] == 59.97               # no remnant of 0.4 s at the end
        y = b.propose("pause", 0.5, 4.0, "Ankommen", 0.8)
        assert y["start"] == 0.0                                          # nor at the beginning
        assert b.propose("mute", 59.5, 61.0, "Stimme", 0.8, category="privacy")["end"] == 59.97
    finally:
        b.close()


def test_every_item_of_one_kind_is_rejected_at_once(tmp_path):
    from shelf import shelf
    folder = tmp_path / "2026-11-25 - Test"
    folder.mkdir()
    (folder / "session.json").write_text(json.dumps({"session_id": "x"}), encoding="utf-8")
    e = edit.new(60)
    for k, (kind, state) in enumerate([("blur", "accepted"), ("blur", "proposed"), ("cut", "accepted")]):
        edit.add(e, edit.item(kind, 10 * k, 10 * k + 5, "", "agent", 0.9, state, **({"region": [0, 0, .1, .1]} if kind == "blur" else {})))
    e["approved"] = "2026-11-25T10:00:00+01:00"
    edit.save(folder, e)
    r = shelf(tmp_path, {"x": folder})
    blurs = [x["id"] for x in e["items"] if x["kind"] == "blur"]
    assert r.decide_cut_items("x", blurs, "rejected") == ""
    after = edit.load(folder)
    assert [(x["kind"], x["state"]) for x in after["items"]] == [("blur", "rejected"), ("blur", "rejected"), ("cut", "accepted")]
    assert not after.get("approved") and all(x.get("by_lecturer") for x in after["items"] if x["kind"] == "blur")
    assert r.decide_cut_items("x", blurs, "maybe") == "Unbekannter Zustand."
    assert r.decide_cut_items("x", ["nope"], "rejected") == "Diese Vorschläge gibt es nicht mehr."
    from flex3_light_server import my_recordings
    assert "decide_cut_items" in my_recordings.CALLS
