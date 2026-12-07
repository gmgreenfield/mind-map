import os

import pytest

from mindmap.agent import (
    MAX_FILE_CHARS,
    Action,
    FileAccess,
    FileAccessError,
    Subtask,
    extract_json,
    parse_action,
    parse_plan,
    plan_messages,
    run_tool,
    step_system,
    summary_messages,
)


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "plan.md").write_text("Buy a used 5 kg roaster.\nBudget £40k.\n")
    (tmp_path / "readme.txt").write_text("Coffee roastery project\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("roaster secret")
    (tmp_path / "image.bin").write_bytes(b"\x00\x01roaster\x02")
    return tmp_path


# --- file access -------------------------------------------------------------------
def test_list_dir_hides_dot_dirs(folder):
    out = FileAccess(folder).list_dir(".")
    assert out.splitlines() == ["notes/", "image.bin", "readme.txt"]
    assert FileAccess(folder).list_dir("notes") == "notes/plan.md"


def test_read_file(folder):
    assert "Budget £40k" in FileAccess(folder).read_file("notes/plan.md")
    assert "Coffee" in FileAccess(folder).read_file("/readme.txt")  # leading slash is relative


def test_read_truncates_big_files(folder):
    (folder / "big.txt").write_text("x" * (MAX_FILE_CHARS + 50))
    out = FileAccess(folder).read_file("big.txt")
    assert out.endswith("characters)") and len(out) < MAX_FILE_CHARS + 100


@pytest.mark.parametrize("bad", ["../outside.txt", "notes/../../outside.txt", "/../../etc/passwd"])
def test_cannot_escape_folder(folder, bad):
    (folder.parent / "outside.txt").write_text("nope")
    with pytest.raises(FileAccessError, match="outside"):
        FileAccess(folder).read_file(bad)


def test_cannot_escape_through_symlink(folder):
    (folder.parent / "secret.txt").write_text("nope")
    os.symlink(folder.parent / "secret.txt", folder / "link.txt")
    with pytest.raises(FileAccessError, match="outside"):
        FileAccess(folder).read_file("link.txt")


def test_binary_refused(folder):
    with pytest.raises(FileAccessError, match="binary"):
        FileAccess(folder).read_file("image.bin")


def test_search_skips_binary_and_hidden(folder):
    out = FileAccess(folder).search("ROASTER")
    assert sorted(out.splitlines()) == ["notes/plan.md:1: Buy a used 5 kg roaster.", "readme.txt:1: Coffee roastery project"]
    assert "No matches" in FileAccess(folder).search("zebra")


def test_not_a_folder(tmp_path):
    with pytest.raises(FileAccessError):
        FileAccess(tmp_path / "missing")


# --- parsing -------------------------------------------------------------------------
def test_extract_json_from_chatter_and_fences():
    assert extract_json('Sure!\n```json\n{"a": "x}y", "b": {"c": 1}}\n```\nDone') == {"a": "x}y", "b": {"c": 1}}
    assert extract_json("no json here") is None
    assert extract_json('{broken} then {"ok": true}') == {"ok": True}


def test_parse_plan_and_fallback():
    plan = parse_plan('{"subtasks": [{"title": "Prices", "goal": "find prices"}, {"title": "Risks"}, "junk"]}', "task")
    assert plan == [Subtask("Prices", "find prices"), Subtask("Risks", "Risks")]
    assert parse_plan("I can't do JSON", "do the thing") == [Subtask("do the thing", "do the thing")]
    many = '{"subtasks": [' + ",".join('{"title": "t%d"}' % i for i in range(9)) + "]}"
    assert len(parse_plan(many, "t")) == 3


def test_parse_action():
    assert parse_action('{"tool": "read_file", "path": "a.md"}') == Action("read_file", "a.md")
    assert parse_action('{"tool": "list_dir"}') == Action("list_dir", ".")
    assert parse_action('{"tool": "search", "query": "x"}') == Action("search", "x")
    assert parse_action('{"answer": " done "}') == Action(None, "done")
    assert parse_action("plain text reply").is_answer
    assert parse_action('{"tool": "rm", "path": "/"}').is_answer  # unknown tools never run


def test_run_tool(folder):
    files = FileAccess(folder)
    assert "plan.md" in run_tool(files, Action("list_dir", "notes"))
    assert run_tool(files, Action("read_file", "../x")).startswith("ERROR")
    assert run_tool(None, Action("read_file", "a")).startswith("ERROR: no folder")


def test_prompts_mention_task_and_tools():
    plan = plan_messages("## Goal\nX", "compare roasters")
    assert "compare roasters" in plan[-1]["content"] and "## Goal" in plan[-1]["content"]
    with_files = step_system(None, "t", Subtask("A", "do a"), True, "notes/")
    assert "read_file" in with_files and "notes/" in with_files
    assert "read_file" not in step_system(None, "t", Subtask("A", "do a"), False, "")
    summary = summary_messages("t", [(Subtask("A", "a"), "found X")])
    assert "### A\nfound X" in summary[-1]["content"]


def test_tree_lists_all_files(folder):
    assert FileAccess(folder).tree().splitlines() == ["image.bin", "readme.txt", "notes/plan.md"]


def test_missing_file_suggests_real_paths(folder):
    with pytest.raises(FileAccessError, match="Did you mean: notes/plan.md"):
        FileAccess(folder).read_file("plan.md")
    with pytest.raises(FileAccessError, match="list_dir or search"):
        FileAccess(folder).read_file("zzzz.qqq")
