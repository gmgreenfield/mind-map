"""Runs one agent branch: brief → plan → one sub-branch per part → report.

Everything that touches the database or the map happens here on the main
thread; each model call runs in a StreamWorker. The map shows progress as it
happens: sub-branches appear, busy nodes pulse, tool steps show in the chats.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from .. import agent, branching
from ..agent import FileAccess, Subtask
from .worker import StreamWorker

MAX_STEPS = 6
SHOWN_RESULT_CHARS = 1500  # how much of a tool result to show in the chat


class AgentRun(QObject):
    changed = Signal()
    finished = Signal(int)  # agent session id

    def __init__(self, window, agent_id: int, task: str, files: FileAccess | None,
                 parent_id: int | None, max_steps: int = MAX_STEPS):
        super().__init__(window)
        self.w = window
        self.store = window.store
        self.agent_id = agent_id
        self.task = task
        self.files = files
        self.parent_id = parent_id
        self.max_steps = max_steps
        self.ids: set[int] = {agent_id}
        self.done = False
        self.cancelled = False
        self.worker: StreamWorker | None = None
        self.subtasks: list[tuple[int, Subtask]] = []
        self.results: list[tuple[Subtask, str]] = []
        self.brief: str | None = None
        local = window.spec_for(agent_id).is_local
        self.result_chars = 6_000 if local else agent.MAX_FILE_CHARS  # keep local context small

    # --- plumbing ----------------------------------------------------------------
    def _ask(self, busy_id: int, messages: list[dict], on_done, temperature: float = 0.3) -> None:
        if self.cancelled:
            return
        self.w.map.set_busy(busy_id, True)
        worker = StreamWorker(self.w.client_for(self.agent_id), messages, temperature)

        def done(text, busy_id=busy_id):
            self.worker = None
            if self.cancelled or not self._alive(busy_id):
                return
            self.w.map.set_busy(busy_id, False)
            on_done(text)

        worker.done.connect(done)
        worker.failed.connect(self._fail)
        self.w._track(worker)
        self.worker = worker
        worker.start()

    def _alive(self, sid: int) -> bool:
        return self.w._exists(sid) and self.w._exists(self.agent_id)

    def _log(self, sid: int, text: str) -> None:
        if self._alive(sid):
            self.store.add_message(sid, "assistant", text, kind="tool")
            self._refresh(sid)

    def _say(self, sid: int, role: str, text: str) -> None:
        if self._alive(sid):
            self.store.add_message(sid, role, text)
            self._refresh(sid)

    def _refresh(self, sid: int) -> None:
        if sid == self.w.current_id and self.w.in_chat():
            self.w.refresh_chat()
        self.changed.emit()

    def _finish(self) -> None:
        self.done = True
        self.worker = None
        for sid in self.ids:
            if self.w._exists(sid):
                self.w.map.set_busy(sid, False)
        self.changed.emit()
        self.finished.emit(self.agent_id)

    def _fail(self, error: str) -> None:
        if self.cancelled or self.done:
            return
        self._log(self.agent_id, f"Stopped: {error}")
        self._finish()

    def cancel(self) -> None:
        if self.done:
            return
        self.cancelled = True
        if self.worker is not None:
            self.worker.stop()
        self._log(self.agent_id, "Stopped by you.")
        self._finish()

    # --- phases ------------------------------------------------------------------
    def start(self) -> None:
        if self.parent_id is not None and self.w._exists(self.parent_id):
            parent = self.store.get_session(self.parent_id)
            request = branching.brief_request(
                parent.brief, self.store.messages(parent.id), self.task
            )
            self._log(self.agent_id, "Reading the parent chat…")
            self._ask(self.agent_id, request, self._got_brief)
        else:
            self._plan()

    def _got_brief(self, text: str) -> None:
        self.brief = text.strip() or None
        if self.brief:
            self.store.set_brief(self.agent_id, self.brief)
        self._plan()

    def _plan(self) -> None:
        self._log(self.agent_id, "Planning…")
        self._ask(self.agent_id, agent.plan_messages(self.brief, self.task), self._got_plan)

    def _got_plan(self, text: str) -> None:
        plan = agent.parse_plan(text, self.task)
        self._log(self.agent_id, "Plan:\n" + "\n".join(f"{i}. **{s.title}**: {s.goal}" for i, s in enumerate(plan, 1)))
        for sub in plan:
            brief = (
                f"## Goal\n{sub.goal}\n\n## Context\nOne part of an agent task: {self.task}"
                + (f"\n\n{self.brief}" if self.brief else "")
            )
            child = self.w.add_branch_node(self.agent_id, sub.title, brief, pivot=False)
            self.ids.add(child.id)
            self.subtasks.append((child.id, sub))
            self._say(child.id, "user", f"Work on: {sub.goal}")
        self._next_subtask()

    def _next_subtask(self) -> None:
        index = len(self.results)
        if index >= len(self.subtasks):
            self._summarise()
            return
        sid, sub = self.subtasks[index]
        top = self.files.list_dir(".") if self.files else ""
        self._transcript = [
            {"role": "system", "content": agent.step_system(self.brief, self.task, sub, self.files is not None, top)},
            {"role": "user", "content": "Begin."},
        ]
        self._steps = 0
        self._step(sid, sub)

    def _step(self, sid: int, sub: Subtask) -> None:
        self._ask(sid, self._compact(self._transcript), lambda text: self._got_step(sid, sub, text))

    def _got_step(self, sid: int, sub: Subtask, text: str) -> None:
        action = agent.parse_action(text)
        if action.is_answer or self._steps >= self.max_steps:
            answer = action.arg if action.is_answer else text.strip()
            self._say(sid, "assistant", answer or "(no answer)")
            self.results.append((sub, answer))
            self._next_subtask()
            return
        result = agent.run_tool(self.files, action)
        if len(result) > self.result_chars:
            result = result[: self.result_chars] + "\n… (truncated)"
        shown = result if len(result) <= SHOWN_RESULT_CHARS else result[:SHOWN_RESULT_CHARS] + "\n…"
        self._log(sid, f"{agent.describe_action(action)}\n\n```\n{shown}\n```")
        self._steps += 1
        self._transcript += [
            {"role": "assistant", "content": text.strip()},
            {"role": "user", "content": f"RESULT:\n{result}"
             + ("\n\nYou have used all your steps. Reply with your answer now." if self._steps >= self.max_steps else "")},
        ]
        self._step(sid, sub)

    @staticmethod
    def _compact(transcript: list[dict]) -> list[dict]:
        """Keep the two newest tool results in full; older ones shrink to a stub."""
        results = [i for i, m in enumerate(transcript) if m["role"] == "user" and m["content"].startswith("RESULT:")]
        old = set(results[:-2])
        return [
            {**m, "content": "RESULT: (older result omitted to save space)"} if i in old else m
            for i, m in enumerate(transcript)
        ]

    def _summarise(self) -> None:
        self._log(self.agent_id, "Writing the report…")
        self._ask(self.agent_id, agent.summary_messages(self.task, self.results), self._got_summary)

    def _got_summary(self, text: str) -> None:
        self._say(self.agent_id, "assistant", text.strip() or "(empty report)")
        self._finish()

