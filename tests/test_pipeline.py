from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import make_deck, write_deck

from powerpoint_note import pipeline
from powerpoint_note.io import file_digest
from powerpoint_note.markdown import BEGIN, read_frontmatter, split_note
from powerpoint_note.pipeline import Options, export, pull, summarize
from powerpoint_note.store import assets_dir, load_state

SLIDES = [(256, "One", "first body"), (257, "Two", "second body"), (258, "Three", "third body")]
BIG = {"generation": {"limits": {"max_slides": 100}}}


def run(source, **options):
    overrides = options.pop("overrides", None)
    file = options.pop("file", None)
    return pull("demo", source["load"](overrides), Options(**options), file)


def one(source, **options):
    rows = run(source, **options)
    assert len(rows) == 1, rows
    return rows[0]


def note_of(source, name="deck.pptx"):
    return source["notes"] / (name + ".md")


def tree(root: Path) -> dict[str, int]:
    return {str(p): p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}


def test_pull_creates_then_leaves_an_unchanged_note_alone(source):
    deck = write_deck(source["decks"] / "deck.pptx")
    original = file_digest(deck)
    row = one(source)
    assert row["status"] == "created" and row["contextStatus"] == "not-generated"
    assert row["sourcePath"] == "deck.pptx" and row["sourceRoot"] == "demo"
    text = note_of(source).read_text("utf-8")
    metadata, _, body, _ = split_note(text)
    assert metadata["type"] == "PowerPoint" and metadata["schemaVersion"] == "5.0.0"
    assert metadata["sourceId"] == "demo:deck.pptx" and metadata["title"] == "Example Deck"
    assert "## Presentation Map" in body and "| 2 | 100 | Hidden |" in body
    assert "Visible body" in body and "Speaker evidence" in body and "Review comment" in body
    assert "Private off-canvas" not in body and "### スライド 2" not in body
    before = tree(source["notes"])
    assert one(source)["status"] == "unchanged"
    assert tree(source["notes"]) == before
    assert file_digest(deck) == original


def test_dry_run_and_status_write_nothing(source):
    write_deck(source["decks"] / "deck.pptx")
    assert one(source, dry_run=True)["status"] == "would-create"
    assert not source["notes"].exists()
    one(source)
    before = tree(source["notes"])
    assert one(source, dry_run=True)["status"] == "unchanged"
    assert tree(source["notes"]) == before


def test_an_older_property_order_alone_never_rewrites_a_note(source):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    note = note_of(source)
    text = note.read_text("utf-8")
    older = text.replace("tags: []\n", "").replace("created:", "tags: []\ncreated:", 1)
    assert older != text
    note.write_text(older, encoding="utf-8", newline="")
    assert one(source, dry_run=True)["status"] == "unchanged"
    assert one(source)["status"] == "unchanged"
    assert note.read_text("utf-8") == older
    make_deck(source["decks"] / "deck.pptx", [*SLIDES, (259, "Four", "new body")])
    assert one(source)["status"] == "updated"
    keys = list(read_frontmatter(note.read_text("utf-8"))[0])
    assert keys[:6] == ["type", "schemaVersion", "title", "description", "tags", "cover"]
    assert keys[-3:] == ["created", "updated", "noteId"]


def test_text_outside_markers_and_unknown_properties_survive(source):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    note = note_of(source)
    text = note.read_text("utf-8").replace("tags: []", "custom: keep\ntags:\n- mine")
    note.write_text(text + "\nMy handwritten note.\n", encoding="utf-8")
    make_deck(source["decks"] / "deck.pptx", [*SLIDES, (259, "Four", "new body")])
    assert one(source)["status"] == "updated"
    updated = note.read_text("utf-8")
    metadata = split_note(updated)[0]
    assert updated.endswith("\nMy handwritten note.\n")
    assert metadata["custom"] == "keep" and metadata["tags"] == ["mine"]
    assert "new body" in updated


def test_hand_edited_generated_part_is_protected_until_forced(source, tmp_path, monkeypatch):
    monkeypatch.setattr("powerpoint_note.store.state_root", lambda: tmp_path / "state")
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    note = note_of(source)
    edited = note.read_text("utf-8").replace("first body", "Hand edited")
    note.write_text(edited, encoding="utf-8")
    row = one(source)
    assert row["status"] == "protected" and note.read_text("utf-8") == edited
    assert summarize("pull", [row], Options())["errors"] == 1
    forced = one(source, force=True)
    assert forced["status"] == "updated"
    assert Path(forced["backupPath"]).read_text("utf-8") == edited
    assert "first body" in note.read_text("utf-8")


def test_a_note_without_state_is_adopted_when_it_matches(source):
    """Notes copied to another PC lose `img/`; an untouched note must not look edited."""
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    (assets_dir(note_of(source)) / "state.json").unlink()
    assert one(source)["status"] == "unchanged"
    assert load_state(assets_dir(note_of(source)))["generatedSha256"]


def test_context_is_generated_once_per_slide_and_reused(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    planned = one(source, context=True, dry_run=True)
    assert planned["status"] == "would-create" and planned["plannedAiCalls"] == 4
    assert not source["notes"].exists() and not ai.slide_calls
    row = one(source, context=True)
    assert (row["aiCalls"], row["generatedSlides"], row["contextStatus"]) == (4, 3, "current")
    assert sorted(ai.rendered) == [1, 2, 3]
    text = note_of(source).read_text("utf-8")
    assert text.count("Explained") == 3 and "Deck summary" in text
    assert "Point（スライド 1）" in text and "img/deck.pptx/slides/" in text
    metadata = split_note(text)[0]
    assert metadata["contextAnalyzedSlides"] == "1-3" and metadata["contextProfiles"] == [
        "default-ja"
    ]
    again = one(source, context=True)
    assert (again["status"], again["aiCalls"], again["reusedSlides"]) == ("unchanged", 0, 3)
    assert len(ai.slide_calls) == 3 and ai.deck_calls == 1


def test_evidence_sent_to_ai_is_compact_and_has_no_position(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES, numbered=True)
    one(source, context=True)
    payload = ai.slide_calls[0].split("SOURCE EVIDENCE (JSON):\n", 1)[1]
    assert payload == json.dumps(
        json.loads(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    data = json.loads(payload)
    assert "number" not in data and "page_number" not in data
    assert data["shapes"][0] == {
        "box": [10, 13, 210, 80],
        "id": "1",
        "kind": "sp",
        "role": "title",
        "text": ["One"],
    }


def test_inserting_a_slide_only_explains_the_new_slide(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES, numbered=True)
    one(source, context=True)
    make_deck(
        source["decks"] / "deck.pptx",
        [SLIDES[0], (300, "New", "inserted"), *SLIDES[1:]],
        numbered=True,
    )
    row = one(source, context=True)
    assert (row["generatedSlides"], row["reusedSlides"], row["aiCalls"]) == (1, 3, 2)
    assert ai.rendered[3:] == [2]
    assert split_note(note_of(source).read_text("utf-8"))[0]["contextAnalyzedSlides"] == "1-4"


def test_identical_slides_share_one_ai_call(source, ai):
    slides = [(256, "Divider", "same"), (257, "One", "body"), (258, "Divider", "same")]
    make_deck(source["decks"] / "deck.pptx", slides)
    assert one(source, context=True, dry_run=True)["plannedAiCalls"] == 3
    row = one(source, context=True)
    assert (row["aiCalls"], row["generatedSlides"], row["reusedSlides"]) == (3, 2, 1)
    assert (row["contextStatus"], len(ai.slide_calls), sorted(ai.rendered)) == (
        "current",
        2,
        [1, 2],
    )
    assert note_of(source).read_text("utf-8").count("Explained") == 3


def test_plain_pull_keeps_explanations_and_marks_changed_slides_stale(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    make_deck(source["decks"] / "deck.pptx", [SLIDES[0], (257, "Two", "rewritten"), SLIDES[2]])
    row = one(source)
    assert (row["status"], row["contextStatus"], row["staleSlides"]) == ("updated", "stale", "2")
    text = note_of(source).read_text("utf-8")
    assert text.count("Explained") == 3 and "rewritten" in text and "[!WARNING]" in text
    assert split_note(text)[0]["contextStaleSlides"] == "2"
    refreshed = one(source, context=True)
    assert (refreshed["generatedSlides"], refreshed["contextStatus"]) == (1, "current")
    assert "[!WARNING]" not in note_of(source).read_text("utf-8")


def test_a_failed_run_keeps_the_note_and_resumes_from_finished_slides(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    before = note_of(source).read_text("utf-8")
    ai.fail_on = "third body"
    with pytest.raises(RuntimeError):
        run(source, context=True)
    assert note_of(source).read_text("utf-8") == before and len(ai.slide_calls) == 2
    assert not list(source["notes"].glob(".*.lock"))
    ai.fail_on = None
    row = one(source, context=True)
    assert (row["generatedSlides"], row["reusedSlides"], row["aiCalls"]) == (1, 2, 2)


def test_rejected_ai_output_is_reported_and_saved(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES[:1])
    ai.invalid = True
    row = one(source, context=True)
    assert row["status"] == "error" and "does not match the schema" in row["message"]
    rejected = list(source["notes"].rglob("rejected.json"))
    assert len(rejected) == 1 and json.loads(rejected[0].read_text("utf-8")) == {"summary": ""}
    usage = json.loads((rejected[0].parent / "usage.json").read_text("utf-8"))
    assert usage["status"] == "rejected" and usage["error_message"]
    assert not note_of(source).exists()


def test_a_slide_over_the_input_limit_is_skipped_and_the_rest_continue(source, ai):
    slides = [SLIDES[0], (257, "Two", "x" * 3000), SLIDES[2]]
    make_deck(source["decks"] / "deck.pptx", slides)
    row = one(source, context=True, overrides={"generation": {"limits": {"max_input_chars": 2000}}})
    assert (row["status"], row["generatedSlides"], row["contextStatus"]) == (
        "created",
        2,
        "partial",
    )
    assert row["skippedSlides"][0].startswith("2: evidence needs")
    text = note_of(source).read_text("utf-8")
    assert "このスライドの説明は生成していません" in text and text.count("Explained") == 2


def test_more_new_slides_than_max_slides_stops_before_any_call(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    row = one(source, context=True, overrides={"generation": {"limits": {"max_slides": 2}}})
    assert row["status"] == "error" and "max_slides=2" in row["message"]
    assert not ai.slide_calls and not ai.rendered
    assert (
        one(
            source,
            context=True,
            slides="1-2",
            overrides={"generation": {"limits": {"max_slides": 2}}},
        )["generatedSlides"]
        == 2
    )
    # Slides already explained do not count against the limit.
    assert (
        one(source, context=True, overrides={"generation": {"limits": {"max_slides": 2}}})[
            "generatedSlides"
        ]
        == 1
    )


def test_unreferenced_results_are_removed_after_a_successful_run(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    folder = assets_dir(note_of(source)) / "slides"
    assert len(list(folder.iterdir())) == 3
    make_deck(source["decks"] / "deck.pptx", SLIDES[:2])
    one(source, context=True)
    assert len(list(folder.iterdir())) == 2
    assert len(list((folder.parent / "deck").iterdir())) == 1


def test_one_file_many_files_and_missing_presentations(source):
    make_deck(source["decks"] / "a.pptx", SLIDES)
    (source["decks"] / "sub").mkdir()
    make_deck(source["decks"] / "sub" / "b.pptx", SLIDES)
    (source["decks"] / "~$a.pptx").write_text("lock")
    (source["decks"] / "broken.pptx").write_text("not a zip")
    rows = run(source)
    assert {r["sourcePath"]: r["status"] for r in rows} == {
        "a.pptx": "created",
        "broken.pptx": "error",
        "sub/b.pptx": "created",
    }
    assert (source["notes"] / "sub" / "b.pptx.md").is_file()
    summary = summarize("pull", rows, Options())
    assert (summary["status"], summary["errors"], summary["changed"]) == ("error", 1, 2)
    (source["decks"] / "a.pptx").unlink()
    (source["decks"] / "broken.pptx").unlink()
    rows = run(source)
    assert {r["sourcePath"]: r["status"] for r in rows} == {
        "sub/b.pptx": "unchanged",
        "a.pptx": "missing-source",
    }
    assert (source["notes"] / "a.pptx.md").is_file()
    assert [r["status"] for r in run(source, file=Path("sub/b.pptx"))] == ["unchanged"]


def test_export_writes_beside_the_presentation_and_never_overwrites_silently(source, ai, tmp_path):
    deck = make_deck(tmp_path / "talk.pptx", SLIDES)
    config = source["load"]()
    result = export(deck, None, config, Options())
    output = tmp_path / "talk.pptx.md"
    assert (result["status"], result["exported"]) == ("success", 1)
    assert result["results"][0]["outputPath"] == str(output)
    metadata, rest = read_frontmatter(output.read_text("utf-8"))
    assert metadata["type"] == "PowerPointExport" and metadata["generationMethod"] == "text"
    assert metadata["sourceSnapshotSha256"] == file_digest(deck)
    assert BEGIN not in rest and rest.startswith("\n# Example Deck\n")
    assert not (tmp_path / "img").exists()
    again = export(deck, None, config, Options())
    assert again["status"] == "error" and again["results"][0]["status"] == "export-error"
    assert export(deck, None, config, Options(dry_run=True, force=True))["planned"] == 1
    forced = export(deck, None, config, Options(force=True, context=True))
    assert forced["aiCalls"] == 4 and (tmp_path / "img" / "talk.pptx" / "state.json").is_file()
    assert export(deck, None, config, Options(force=True, context=True))["aiCalls"] == 0


def test_export_a_folder_and_an_explicit_output(source, tmp_path):
    folder = tmp_path / "many"
    (folder / "sub").mkdir(parents=True)
    make_deck(folder / "a.pptx", SLIDES)
    make_deck(folder / "sub" / "b.pptx", SLIDES)
    config = source["load"]()
    assert export(folder, None, config, Options())["exported"] == 2
    assert (folder / "sub" / "b.pptx.md").is_file()
    with pytest.raises(pipeline.ConfigError):
        export(folder, tmp_path / "x.md", config, Options())
    target = tmp_path / "out" / "named.md"
    assert export(folder / "a.pptx", target, config, Options())["exported"] == 1
    assert target.is_file()
    with pytest.raises(pipeline.ConfigError):
        export(tmp_path / "absent.pptx", None, config, Options())


def test_summary_never_sends_explanations_outside_the_selection(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    first = one(source, context=True, slides="1")
    assert (first["aiCalls"], first["contextStatus"], ai.deck_calls) == (2, "partial", 1)
    planned = one(source, context=True, slides="3", dry_run=True)
    assert planned["plannedAiCalls"] == 1
    second = one(source, context=True, slides="3")
    assert (second["aiCalls"], second["generatedSlides"], ai.deck_calls) == (1, 1, 1)
    assert second["contextStatus"] == "stale" and "outside --slides" in second["warnings"][0]
    text = note_of(source).read_text("utf-8")
    assert "Deck summary" in text and "この要約の生成後に" in text
    whole = one(source, context=True)
    assert (whole["aiCalls"], whole["generatedSlides"], ai.deck_calls) == (2, 1, 2)
    assert whole["contextStatus"] == "current" and not whole["warnings"]
    assert "この要約の生成後に" not in note_of(source).read_text("utf-8")


def test_moving_slides_marks_the_kept_summary_as_out_of_date(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    make_deck(source["decks"] / "deck.pptx", [SLIDES[2], SLIDES[0], SLIDES[1]])
    row = one(source)
    assert (row["contextStatus"], row["staleSlides"]) == ("stale", "")
    text = note_of(source).read_text("utf-8")
    assert "この要約の生成後に" in text and text.count("Explained") == 3
    refreshed = one(source, context=True)
    assert (refreshed["aiCalls"], refreshed["generatedSlides"]) == (1, 0)
    assert refreshed["contextStatus"] == "current"


def test_only_result_folders_this_tool_wrote_are_removed(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    slides = assets_dir(note_of(source)) / "slides"
    foreign = slides / "my-own-folder"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("mine")
    mixed = slides / "0123456789abcdef"
    mixed.mkdir()
    (mixed / "usage.json").write_text("{}")
    (mixed / "original.pptx").write_text("not ours")
    stale = slides / "fedcba9876543210"
    stale.mkdir()
    (stale / "usage.json").write_text("{}")
    make_deck(source["decks"] / "deck.pptx", SLIDES[:2])
    one(source, context=True)
    assert (foreign / "keep.txt").is_file() and (mixed / "original.pptx").is_file()
    assert not stale.exists()
    assert len([p for p in slides.iterdir() if p.is_dir()]) == 4


def test_export_never_replaces_a_proxy_note_or_a_foreign_file(source, tmp_path):
    deck = make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    note = note_of(source)
    before = note.read_text("utf-8")
    config = source["load"]()
    result = export(deck, note, config, Options(force=True))
    assert result["results"][0]["status"] == "export-error"
    assert "not written by export" in result["results"][0]["message"]
    assert note.read_text("utf-8") == before
    plain = tmp_path / "mine.md"
    plain.write_text("# my own notes\n", encoding="utf-8")
    assert export(deck, plain, config, Options(force=True))["errors"] == 1
    assert plain.read_text("utf-8") == "# my own notes\n"


def test_results_saved_for_another_presentation_are_not_inherited(source, ai, tmp_path):
    config = source["load"]()
    shared = tmp_path / "shared.md"
    first = make_deck(tmp_path / "a.pptx", SLIDES)
    assert export(first, shared, config, Options(context=True))["aiCalls"] == 4
    other = [(256, "Other", "unrelated"), (257, "Deck", "content")]
    second = make_deck(tmp_path / "b.pptx", other)
    result = export(second, shared, config, Options(force=True))
    row = result["results"][0]
    assert (row["status"], row["contextStatus"]) == ("exported", "not-generated")
    text = shared.read_text("utf-8")
    assert "Explained" not in text and "Deck summary" not in text and "unrelated" in text


def test_a_presentation_with_broken_xml_fails_alone(source):
    make_deck(source["decks"] / "a.pptx", SLIDES)
    write_deck(source["decks"] / "b.pptx", {"ppt/presentation.xml": "<p:presentation"})
    make_deck(source["decks"] / "c.pptx", SLIDES)
    rows = run(source)
    assert [r["status"] for r in rows] == ["created", "error", "created"]
    assert "Cannot parse" in rows[1]["message"]


def test_a_case_only_rename_keeps_the_same_note(source):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source)
    (source["decks"] / "deck.pptx").rename(source["decks"] / "Deck.pptx")
    row = one(source)
    assert row["status"] in {"updated", "unchanged"}, row
    notes = [p.name.lower() for p in source["notes"].glob("*.md")]
    assert notes == ["deck.pptx.md"]


def test_excluded_presentations_are_not_reported_as_missing(source):
    make_deck(source["decks"] / "a.pptx", SLIDES)
    (source["decks"] / "img").mkdir()
    make_deck(source["decks"] / "img" / "b.pptx", SLIDES)
    assert sorted(r["status"] for r in run(source)) == ["created", "created"]
    config = source["load"]()
    config["sources"]["demo"]["presentations"]["ignore"] = ["a.pptx"]
    rows = pull("demo", config, Options())
    assert {r["sourcePath"]: r["status"] for r in rows} == {"img/b.pptx": "unchanged"}
    (source["decks"] / "img" / "b.pptx").unlink()
    rows = pull("demo", config, Options())
    assert {r["sourcePath"]: r["status"] for r in rows} == {"img/b.pptx": "missing-source"}


def test_unusable_document_dates_stop_before_any_ai_call(source, ai):
    core = (
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/'
        'core-properties" xmlns:dcterms="http://purl.org/dc/terms/">'
        "<dcterms:created>2026-01-01T00:00:00</dcterms:created></cp:coreProperties>"
    )
    write_deck(source["decks"] / "deck.pptx", {"docProps/core.xml": core})
    row = one(source, context=True, dry_run=True)
    assert row["status"] == "error" and "no timezone" in row["message"]
    assert one(source, context=True)["status"] == "error"
    assert not ai.slide_calls and not ai.rendered


def test_calls_made_before_a_failure_are_counted(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    ai.invalid_on = "third body"
    row = one(source, context=True)
    assert (row["status"], row["aiCalls"]) == ("error", 3)
    assert summarize("pull", [row], Options())["aiCalls"] == 3


def test_a_summary_known_to_be_too_long_is_not_planned(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(
        source,
        context=True,
        slides="1-3",
        overrides={"generation": {"limits": {"max_input_chars": 100000}}},
    )
    make_deck(source["decks"] / "deck.pptx", [SLIDES[1], SLIDES[0], SLIDES[2]])
    tiny = {"generation": {"limits": {"max_input_chars": 150}}}
    planned = one(source, context=True, dry_run=True, overrides=tiny)
    assert planned["plannedAiCalls"] == 0 and "summary skipped" in planned["warnings"][0]
    row = one(source, context=True, overrides=tiny)
    assert row["aiCalls"] == 0 and row["contextStatus"] == "stale"


def test_export_rejects_other_formats_and_outputs_before_processing(source, tmp_path):
    config = source["load"]()
    pdf = tmp_path / "paper.pdf"
    pdf.write_text("x")
    with pytest.raises(pipeline.ConfigError, match="pptx or .pptm"):
        export(pdf, None, config, Options())
    deck = make_deck(tmp_path / "talk.pptx", SLIDES)
    with pytest.raises(pipeline.ConfigError, match="must be a .md file"):
        export(deck, tmp_path / "talk.txt", config, Options())


def junction(link: Path, target: Path) -> None:
    _winapi = pytest.importorskip("_winapi")
    _winapi.CreateJunction(str(target), str(link))


def test_cleanup_never_reaches_through_a_junction(source, ai, tmp_path):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "response.json").write_text("{}")
    junction(assets_dir(note_of(source)) / "slides" / "0123456789abcdef", elsewhere)
    make_deck(source["decks"] / "deck.pptx", SLIDES[:2])
    assert one(source, context=True)["status"] == "updated"
    assert (elsewhere / "response.json").is_file()


def test_a_presentation_named_through_another_path_to_the_folder_is_found(source, tmp_path):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    alias = tmp_path / "alias"
    junction(alias, source["decks"])
    assert [r["status"] for r in run(source, file=alias / "deck.pptx")] == ["created"]
    config = source["load"]()
    config["sources"]["demo"]["presentations"]["dir"] = str(alias)
    rows = pull("demo", config, Options(), source["decks"] / "deck.pptx")
    assert [r["status"] for r in rows] == ["updated"]
    assert rows[0]["presentationPath"] == str(alias / "deck.pptx")


def test_source_ids_that_differ_only_in_case_do_not_share_a_note(source):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    config = source["load"]()
    config["sources"]["Demo"] = config["sources"]["demo"]
    assert pull("demo", config, Options())[0]["status"] == "created"
    row = pull("Demo", config, Options())[0]
    assert row["status"] == "error" and "another presentation" in row["message"]


def test_a_missing_saved_result_does_not_break_the_summary(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    folder = assets_dir(note_of(source)) / "slides"
    next(folder.iterdir()).joinpath("response.json").unlink()
    make_deck(source["decks"] / "deck.pptx", [SLIDES[2], SLIDES[1], SLIDES[0]])
    row = one(source, context=True, overrides={"generation": {"limits": {"max_input_chars": 100}}})
    assert row["status"] == "updated" and len(row["skippedSlides"]) == 1
    assert row["aiCalls"] == 0 and "summary skipped" in row["warnings"][0]


def test_the_same_presentation_named_through_a_junction_keeps_its_explanations(
    source, ai, tmp_path
):
    folder = tmp_path / "real"
    folder.mkdir()
    deck = make_deck(folder / "talk.pptx", SLIDES)
    alias = tmp_path / "alias"
    junction(alias, folder)
    config = source["load"]()
    assert export(deck, None, config, Options(context=True))["aiCalls"] == 4
    again = export(alias / "talk.pptx", None, config, Options(force=True, context=True, slides="1"))
    row = again["results"][0]
    assert (row["status"], row["aiCalls"], row["reusedSlides"]) == ("exported", 0, 1)
    text = (folder / "talk.pptx.md").read_text("utf-8")
    assert text.count("Explained") == 3 and "Deck summary" in text
    assert len(list((folder / "img" / "talk.pptx" / "slides").iterdir())) == 3


def test_a_note_that_is_a_link_is_not_replaced(source, tmp_path):
    deck = make_deck(tmp_path / "talk.pptx", SLIDES)
    real = tmp_path / "real.md"
    config = source["load"]()
    export(deck, real, config, Options())
    link = tmp_path / "link.md"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("creating symbolic links needs a privilege on this machine")
    before = real.read_text("utf-8")
    row = export(deck, link, config, Options(force=True))["results"][0]
    assert row["status"] == "export-error" and "is a link" in row["message"]
    assert link.is_symlink() and real.read_text("utf-8") == before


def test_the_summary_stays_when_every_slide_result_went_missing(source, ai):
    make_deck(source["decks"] / "deck.pptx", SLIDES)
    one(source, context=True)
    assets = assets_dir(note_of(source))
    for response in (assets / "slides").glob("*/response.json"):
        response.unlink()
    row = one(source, context=True, overrides={"generation": {"limits": {"max_input_chars": 100}}})
    assert row["status"] == "updated" and len(row["skippedSlides"]) == 3 and row["aiCalls"] == 0
    assert "Deck summary" in note_of(source).read_text("utf-8")
    assert len(list((assets / "deck").iterdir())) == 1
