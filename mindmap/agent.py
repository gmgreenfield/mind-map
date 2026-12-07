"""Agent branches: plan a task, work each part (reading files), report back.

The model drives a tiny JSON protocol instead of provider-specific tool
calling, so the same agent runs on a local model, Claude or ChatGPT:

    {"tool": "list_dir", "path": "."}
    {"tool": "read_file", "path": "notes/plan.md"}
    {"tool": "search", "query": "roaster"}
    {"answer": "..."}

File access is read-only and confined to one folder the user picked.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

MAX_FILE_CHARS = 12_000
MAX_LIST = 200
MAX_SEARCH_HITS = 30
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".DS_Store", "dist", "build"}

PLAN_MARKER = "AGENT PLAN REQUEST"
STEP_MARKER = "AGENT STEP"
SUMMARY_MARKER = "AGENT SUMMARY REQUEST"


# --- files -------------------------------------------------------------------------
class FileAccessError(Exception):
    pass


class FileAccess:
    """Read-only view of one folder. Paths can't escape it, even through symlinks."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir():
            raise FileAccessError(f"{root} is not a folder")

    def _resolve(self, rel: str) -> Path:
        rel = (rel or ".").strip().lstrip("/")
        path = (self.root / rel).resolve()
        if path != self.root and self.root not in path.parents:
            raise FileAccessError(f"{rel} is outside the agent's folder")
        return path

    def _rel(self, path: Path) -> str:
        return str(path.relative_to(self.root)) or "."

    def list_dir(self, rel: str = ".") -> str:
        path = self._resolve(rel)
        if not path.is_dir():
            raise FileAccessError(f"{rel} is not a folder")
        entries = []
        for child in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name in SKIP_DIRS or child.name.startswith("."):
                continue
            entries.append(self._rel(child) + ("/" if child.is_dir() else ""))
            if len(entries) >= MAX_LIST:
                entries.append(f"… (more than {MAX_LIST} entries)")
                break
        return "\n".join(entries) or "(empty folder)"

    def files(self, limit: int = 500) -> list[str]:
        """Every readable file, relative to the root (skipping hidden and build dirs)."""
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                if not name.startswith("."):
                    out.append(self._rel(Path(dirpath) / name))
                    if len(out) >= limit:
                        return out
        return out

    def tree(self, limit: int = 150) -> str:
        """All file paths, so the model doesn't have to guess where things are."""
        paths = self.files(limit + 1)
        more = len(paths) > limit
        return "\n".join(paths[:limit]) + (f"\n… (more than {limit} files; use search)" if more else "") or "(empty folder)"

    def read_file(self, rel: str) -> str:
        path = self._resolve(rel)
        if not path.is_file():
            close = difflib.get_close_matches(rel.strip().lstrip("/"), self.files(), n=3, cutoff=0.4)
            by_name = [f for f in self.files() if Path(f).name == Path(rel).name and f not in close]
            hint = close + by_name
            raise FileAccessError(
                f"{rel} is not a file"
                + (f". Did you mean: {', '.join(hint)}?" if hint else ". Use list_dir or search to find it.")
            )
        raw = path.read_bytes()[: MAX_FILE_CHARS * 4]
        if b"\x00" in raw[:4096]:
            raise FileAccessError(f"{rel} looks like a binary file")
        text = raw.decode("utf-8", errors="replace")
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + f"\n… (truncated at {MAX_FILE_CHARS} characters)"
        return text

    def search(self, query: str) -> str:
        query = (query or "").strip()
        if not query:
            raise FileAccessError("empty search")
        needle = query.lower()
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(filenames):
                path = Path(dirpath) / name
                try:
                    if path.stat().st_size > 2_000_000:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in data[:4096]:
                    continue
                for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                    if needle in line.lower():
                        hits.append(f"{self._rel(path)}:{n}: {line.strip()[:160]}")
                        if len(hits) >= MAX_SEARCH_HITS:
                            return "\n".join(hits) + f"\n… (stopped at {MAX_SEARCH_HITS} matches)"
        return "\n".join(hits) or f"No matches for “{query}”."


# --- protocol ------------------------------------------------------------------------
@dataclass(frozen=True)
class Subtask:
    title: str
    goal: str


@dataclass(frozen=True)
class Action:
    tool: str | None  # None means this is the answer
    arg: str

    @property
    def is_answer(self) -> bool:
        return self.tool is None


TOOLS = ("list_dir", "read_file", "search")


def extract_json(text: str) -> object | None:
    """First JSON object in the text, ignoring code fences and chatter around it."""
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def parse_plan(text: str, task: str, limit: int = 3) -> list[Subtask]:
    data = extract_json(text)
    items = data.get("subtasks") if isinstance(data, dict) else None
    subtasks = []
    for item in items or []:
        if isinstance(item, dict):
            title = str(item.get("title", "")).strip()
            goal = str(item.get("goal", "") or title).strip()
            if title:
                subtasks.append(Subtask(title[:60], goal))
    return subtasks[:limit] or [Subtask(task[:60], task)]


def parse_action(text: str) -> Action:
    data = extract_json(text)
    if isinstance(data, dict):
        tool = data.get("tool")
        if tool in TOOLS:
            arg = data.get("query") if tool == "search" else data.get("path", ".")
            return Action(tool, str(arg or ("." if tool == "list_dir" else "")))
        if "answer" in data:
            return Action(None, str(data["answer"]).strip())
    # Not valid JSON: treat the whole reply as the answer rather than failing.
    return Action(None, text.strip())


def run_tool(files: FileAccess | None, action: Action) -> str:
    if files is None:
        return "ERROR: no folder is attached to this agent, so there are no files to read."
    try:
        if action.tool == "list_dir":
            return files.list_dir(action.arg)
        if action.tool == "read_file":
            return files.read_file(action.arg)
        return files.search(action.arg)
    except (FileAccessError, OSError) as e:
        return f"ERROR: {e}"


# --- prompts -----------------------------------------------------------------------
def plan_messages(brief: str | None, task: str) -> list[dict]:
    context = f"Background from the parent chat:\n{brief}\n\n" if brief else ""
    return [
        {"role": "system", "content": "You plan work for a research agent. Reply with JSON only."},
        {"role": "user", "content": (
            f"{PLAN_MARKER}\n\n{context}TASK: {task}\n\n"
            "Split the task into 1 to 3 parts that together complete it, without overlap. "
            "Use 1 part for a simple task. "
            'Reply with JSON only: {"subtasks": [{"title": "short title", '
            '"goal": "one sentence on what this part must find out or produce"}]}'
        )},
    ]


def step_system(brief: str | None, task: str, subtask: Subtask, has_files: bool, top_level: str) -> str:
    tools = (
        "You can read files in the user's folder (read-only). Reply with exactly ONE JSON "
        "object per turn:\n"
        '{"tool": "list_dir", "path": "."}\n'
        '{"tool": "read_file", "path": "relative/path.txt"}\n'
        '{"tool": "search", "query": "text to find"}\n'
        '{"answer": "your finished answer in Markdown"}\n'
        "Read every file that could be relevant before answering. If a read fails, use "
        "the suggested path, list_dir or search; don't give up after one failure. Base "
        "the answer on what you read and quote specific facts (names, numbers).\n\n"
        f"All files in the folder:\n{top_level}"
        if has_files
        else 'No files are available. Reply with JSON only: {"answer": "your finished answer in Markdown"}'
    )
    context = f"Background from the parent chat:\n{brief}\n\n" if brief else ""
    return (
        f"{STEP_MARKER}\nYou are an agent working on one part of a larger task.\n\n"
        f"{context}OVERALL TASK: {task}\nYOUR PART: {subtask.title}: {subtask.goal}\n\n{tools}\n\n"
        "Keep the answer brief and specific (under 200 words)."
    )


def summary_messages(task: str, results: list[tuple[Subtask, str]]) -> list[dict]:
    parts = "\n\n".join(f"### {s.title}\n{answer}" for s, answer in results)
    return [
        {"role": "system", "content": "You write short, clear reports. No preamble."},
        {"role": "user", "content": (
            f"{SUMMARY_MARKER}\n\nTASK: {task}\n\nFindings from each part:\n\n{parts}\n\n"
            "Write the final report for the user in Markdown: a 1-2 sentence answer, then "
            "the key points. Under 250 words. Don't invent anything not in the findings."
        )},
    ]


def describe_action(action: Action) -> str:
    return {"list_dir": "Listed", "read_file": "Read", "search": "Searched for"}[action.tool] + (
        f" “{action.arg}”" if action.tool == "search" else f" `{action.arg}`"
    )
