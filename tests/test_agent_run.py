import time

import pytest

from mindmap.agent import PLAN_MARKER, STEP_MARKER, SUMMARY_MARKER
from mindmap.models import ModelSpec
from mindmap.store import Store
from mindmap.ui.agent_dialog import AgentDialog
from mindmap.ui.agent_run import AgentRun
from mindmap.ui.main_window import MainWindow
from tests.fakes import FakeBriefDialog


class AgentClient:
    """Scripted model: plans two parts, reads one file per part, then answers."""

    def __init__(self, delay=0.0, always_tool=False):
        self.delay = delay
        self.always_tool = always_tool
        self.calls = []

    def stream_chat(self, messages, temperature=0.7):
        self.calls.append(messages)
        text = "\n".join(m["content"] for m in messages)
        if self.delay:
            time.sleep(self.delay)
        if PLAN_MARKER in text:
            reply = '{"subtasks": [{"title": "Budget", "goal": "find the budget"}, {"title": "Roaster", "goal": "find the roaster size"}]}'
        elif SUMMARY_MARKER in text:
            reply = "Report: budget £40k, 5 kg roaster."
        elif STEP_MARKER in text:
            done = "RESULT:" in text and not self.always_tool
            reply = '{"answer": "Found it in plan.md"}' if done else '{"tool": "read_file", "path": "plan.md"}'
        else:  # the handoff brief
            reply = "## Goal\nPlan the roastery.\n\n## Context\n- Leeds"
        yield reply


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "plan.md").write_text("Budget £40k. Roaster 5 kg.")
    return tmp_path


def make(qtbot, client, folder=None):
    store = Store()
    w = MainWindow(store, client)
    w.map.animation_ms = 0
    w.brief_dialog_factory = FakeBriefDialog
    w.pick_model = lambda current: current
    w.confirm = lambda *a: True
    w.agent_setup = lambda task, spec: (task, str(folder) if folder else None)
    qtbot.addWidget(w)
    root = store.sessions()[0]
    w.open_session(root.id)
    store.add_message(root.id, "user", "I'm opening a roastery in Leeds")
    return w, store, root


def finish(qtbot, w):
    qtbot.waitUntil(w.idle, timeout=5000)


def test_agent_plans_branches_reads_and_reports(qtbot, folder):
    w, store, root = make(qtbot, AgentClient(), folder)
    w.handle_input("/agent check the plan")
    agent_id = next(s.id for s in store.sessions() if s.kind == "agent")
    assert w.current_id == agent_id and w.in_chat()
    assert w.agent_for(agent_id) is not None
    finish(qtbot, w)

    agent = store.get_session(agent_id)
    assert agent.parent_id == root.id and agent.folder == str(folder)
    assert agent.brief.startswith("## Goal\nPlan the roastery")
    subs = store.children(agent_id)
    assert [s.title for s in subs] == ["Budget", "Roaster"]
    for sub in subs:
        msgs = store.messages(sub.id)
        assert msgs[0].role == "user" and msgs[0].content.startswith("Work on:")
        tool = [m for m in msgs if m.kind == "tool"]
        assert len(tool) == 1 and "Read `plan.md`" in tool[0].content and "£40k" in tool[0].content
        assert msgs[-1].content == "Found it in plan.md"
    report = store.messages(agent_id)[-1]
    assert report.role == "assistant" and report.kind is None and report.content.startswith("Report:")
    assert w.agent_for(agent_id) is None
    assert not any(n.busy for n in w.map.nodes.values())
    assert w.map.nodes[agent_id].kind == "agent"


def test_agent_without_folder_still_finishes(qtbot):
    client = AgentClient()
    w, store, _ = make(qtbot, client)
    w.handle_input("/agent think about it")
    finish(qtbot, w)
    agent_id = next(s.id for s in store.sessions() if s.kind == "agent")
    sub = store.children(agent_id)[0]
    assert "no folder is attached" in [m for m in store.messages(sub.id) if m.kind == "tool"][0].content
    assert store.messages(agent_id)[-1].content.startswith("Report:")


def test_step_limit_forces_an_answer(qtbot, folder):
    w, store, _ = make(qtbot, AgentClient(always_tool=True), folder)
    w.handle_input("/agent loop forever")
    finish(qtbot, w)
    agent_id = next(s.id for s in store.sessions() if s.kind == "agent")
    sub = store.children(agent_id)[0]
    tools = [m for m in store.messages(sub.id) if m.kind == "tool"]
    assert len(tools) == AgentRun(w, agent_id, "t", None, None).max_steps
    assert store.messages(agent_id)[-1].content.startswith("Report:")


def test_stop_agent(qtbot, folder):
    w, store, _ = make(qtbot, AgentClient(delay=0.2), folder)
    w.handle_input("/agent slow task")
    agent_id = w.current_id
    assert w.chat.stop_btn.isVisibleTo(w.chat)
    w.chat.stopAgentRequested.emit()
    finish(qtbot, w)
    assert store.messages(agent_id)[-1].content == "Stopped by you."
    assert store.children(agent_id) == []  # stopped before planning finished
    assert not w.chat.stop_btn.isVisibleTo(w.chat)


def test_chatting_in_a_working_branch_is_blocked(qtbot, folder):
    w, store, _ = make(qtbot, AgentClient(delay=0.2), folder)
    w.handle_input("/agent slow task")
    agent_id = w.current_id
    w.handle_input("hello?")
    assert "agent is working" in w.chat.status.text()
    assert "hello?" not in [m.content for m in store.messages(agent_id)]
    w.stop_agent(agent_id)
    finish(qtbot, w)


def test_deleting_agent_mid_run_cancels_it(qtbot, folder):
    w, store, root = make(qtbot, AgentClient(delay=0.1), folder)
    w.handle_input("/agent slow task")
    agent_id = w.current_id
    qtbot.waitUntil(lambda: bool(store.children(agent_id)), timeout=5000)
    assert w.delete_session(agent_id)
    finish(qtbot, w)
    assert [s.id for s in store.sessions()] == [root.id]


def test_cancelled_setup_starts_nothing(qtbot):
    w, store, _ = make(qtbot, AgentClient())
    w.agent_setup = lambda task, spec: None
    assert w.start_agent("x") is None
    assert len(store.sessions()) == 1


def test_bad_folder_is_reported(qtbot, tmp_path):
    w, store, _ = make(qtbot, AgentClient(), tmp_path / "missing")
    assert w.start_agent("x") is None
    assert "not a folder" in w.chat.status.text()


def test_compact_keeps_two_newest_results():
    t = [{"role": "system", "content": "s"}]
    for i in range(4):
        t += [{"role": "assistant", "content": f"a{i}"}, {"role": "user", "content": f"RESULT:\nr{i}"}]
    out = [m["content"] for m in AgentRun._compact(t)]
    assert out.count("RESULT: (older result omitted to save space)") == 2
    assert "RESULT:\nr3" in out and "RESULT:\nr2" in out


# --- setup dialog ----------------------------------------------------------------------
def test_dialog_folder_and_cloud_warning(qtbot, tmp_path):
    d = AgentDialog("task", ModelSpec("anthropic", "claude-opus-5-5"), choose_folder=lambda: str(tmp_path))
    qtbot.addWidget(d)
    assert d.values() == ("task", None) and d.warning.text() == ""
    d.pick_folder()
    assert d.values() == ("task", str(tmp_path))
    assert "sent to Anthropic" in d.warning.text()
    d.clear_btn.click()
    assert d.values()[1] is None and d.warning.text() == ""


def test_dialog_local_model_no_warning(qtbot, tmp_path):
    d = AgentDialog("t", ModelSpec("local", "a/b:Q4"), choose_folder=lambda: str(tmp_path))
    qtbot.addWidget(d)
    d.pick_folder()
    assert d.warning.text() == ""
    d.task.setPlainText("  ")
    assert not d.start_btn.isEnabled()
