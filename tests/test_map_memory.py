import pytest

from mindmap.demo import seed
from mindmap.llm import LLMError
from mindmap.mock_llm import MockEmbedder
from mindmap.store import Store
from mindmap.ui.main_window import MainWindow
from tests.fakes import FakeBriefDialog


class AnswerClient:
    """Answers /ask with a citation to the first source; echoes otherwise."""

    def __init__(self):
        self.calls = []

    def stream_chat(self, messages, temperature=0.7):
        self.calls.append(messages)
        if "SOURCES:" in messages[-1]["content"]:
            yield "Use the Toper or the Giesen [1]."
        else:
            yield "ok"


class FailingEmbedder(MockEmbedder):
    def embed_documents(self, texts):
        raise LLMError("The memory model isn't running yet.")

    embed_query = embed_documents


def make(qtbot, embedder=None, seeded=True):
    store = Store()
    ids = seed(store) if seeded else {}
    client = AnswerClient()
    w = MainWindow(store, client, embedder=embedder)
    w.map.animation_ms = 0
    w.memory.timer.setInterval(0)
    w.brief_dialog_factory = FakeBriefDialog
    w.pick_model = lambda current: current
    w.confirm = lambda *a: True
    qtbot.addWidget(w)
    return w, store, ids, client


def indexed(qtbot, w):
    with qtbot.waitSignal(w.memory.indexed, timeout=5000):
        w.memory.reindex()
    qtbot.waitUntil(w.idle, timeout=5000)


def test_indexes_chats_and_draws_related_links(qtbot):
    w, store, ids, _ = make(qtbot, MockEmbedder())
    indexed(qtbot, w)
    assert set(store.embeddings()) == {s.id for s in store.sessions()}
    pairs = w.map.related_pairs()
    assert pairs, "expected related chats in the demo map"
    parents = {(s.id, s.parent_id) for s in store.sessions()} | {(s.parent_id, s.id) for s in store.sessions()}
    assert not (pairs & parents), "tree edges are never doubled by related links"
    assert w.map.related_btn.isVisibleTo(w.map)


def test_only_changed_chats_are_reembedded(qtbot):
    emb = MockEmbedder()
    w, store, ids, _ = make(qtbot, emb)
    indexed(qtbot, w)
    assert w.memory.stale() == []
    sid = ids["Food to try"]
    store.add_message(sid, "user", "what about custard tarts?")
    assert [sid] == [i for i, _d, _t in w.memory.stale()]
    indexed(qtbot, w)
    assert w.memory.stale() == []


def test_new_chat_with_no_text_is_not_indexed(qtbot):
    w, store, _, _ = make(qtbot, MockEmbedder(), seeded=False)
    indexed(qtbot, w)
    assert store.embeddings() == {}


def test_toggle_and_delete_remove_lines(qtbot):
    w, store, ids, _ = make(qtbot, MockEmbedder())
    indexed(qtbot, w)
    w.map.related_btn.setChecked(False)
    assert all(not r.isVisible() for r in w.map.related)
    w.map.related_btn.setChecked(True)
    a, b = next(iter(w.map.related_pairs()))
    w.delete_session(a)
    assert all(a not in pair for pair in w.map.related_pairs())


def test_ask_answers_with_linked_sources(qtbot):
    w, store, ids, client = make(qtbot, MockEmbedder())
    indexed(qtbot, w)
    w.open_session(ids["Opening a small coffee roastery"])
    node = w.ask_map("which used roaster should I buy")
    assert w.current_id == node.id and store.get_session(node.id).parent_id is None
    qtbot.waitUntil(w.idle, timeout=5000)
    answer = store.messages(node.id)[-1].content
    assert "[[1]](mindmap://node/" in answer and "**Sources**" in answer
    prompt = client.calls[-1][-1]["content"]
    assert "Used vs new roasters" in prompt or "Choosing a roaster" in prompt
    # Clicking a source link flies to that chat.
    first = int(answer.split("mindmap://node/")[1].split(")")[0])
    w.chat._on_link(f"mindmap://node/{first}")
    assert w.current_id == first and w.in_chat()


def test_ask_with_nothing_related(qtbot):
    w, store, _, _ = make(qtbot, MockEmbedder(), seeded=False)
    node = w.ask_map("anything at all")
    qtbot.waitUntil(w.idle, timeout=5000)
    assert store.messages(node.id)[-1].content.startswith("None of your chats")


def test_ask_needs_memory(qtbot):
    w, store, _, _ = make(qtbot, None)
    w.open_session(store.sessions()[0].id)
    assert w.ask_map("x") is None
    assert "isn't available" in w.chat.status.text()
    assert not w.map.related_btn.isVisibleTo(w.map)


def test_embedding_failures_are_survivable(qtbot):
    w, store, _, _ = make(qtbot, FailingEmbedder())
    w.memory.reindex()
    qtbot.waitUntil(w.idle, timeout=5000)
    assert "isn't running" in w.memory.last_error
    node = w.ask_map("x")
    qtbot.waitUntil(w.idle, timeout=5000)
    assert "Couldn't search your chats" in store.messages(node.id)[-1].content


def test_chatting_reindexes(qtbot):
    w, store, ids, _ = make(qtbot, MockEmbedder())
    indexed(qtbot, w)
    sid = ids["Where to stay"]
    w.open_session(sid)
    w.handle_input("is Gion too touristy?")
    assert [i for i, _d, _t in w.memory.stale()] == [sid]
    qtbot.waitUntil(lambda: w.idle() and w.memory.stale() == [], timeout=5000)


def test_web_links_open_externally(qtbot, monkeypatch):
    from mindmap.ui import chat_view

    opened = []
    monkeypatch.setattr(chat_view.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    w, store, _, _ = make(qtbot, None, seeded=False)
    w.chat._on_link("https://example.com")
    assert opened == ["https://example.com"]
