"""Keeps map memory current: re-embeds chats that changed, redraws related links,
and finds the chats that answer an /ask question.

Embedding calls run on background threads; the database and map are only
touched here on the main thread.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .. import memory
from ..llm import LLMError

BATCH = 8


class IndexWorker(QThread):
    vector = Signal(int, str, bytes)  # session id, digest, packed vector
    failed = Signal(str)

    def __init__(self, embedder, items: list[tuple[int, str, str]]):
        super().__init__()
        self.embedder = embedder
        self.items = items

    def run(self) -> None:
        try:
            for i in range(0, len(self.items), BATCH):
                batch = self.items[i:i + BATCH]
                vectors = self.embedder.embed_documents([text for _s, _d, text in batch])
                for (sid, dig, _t), vec in zip(batch, vectors):
                    self.vector.emit(sid, dig, memory.pack(vec))
        except LLMError as e:
            self.failed.emit(str(e))
        except Exception as e:  # never take the app down over indexing
            self.failed.emit(f"indexing failed: {e}")


class QueryWorker(QThread):
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, embedder, question: str):
        super().__init__()
        self.embedder = embedder
        self.question = question

    def run(self) -> None:
        try:
            self.done.emit(self.embedder.embed_query(self.question))
        except LLMError as e:
            self.failed.emit(str(e))
        except Exception as e:
            self.failed.emit(f"search failed: {e}")


class MapMemory(QObject):
    indexed = Signal()  # an indexing pass finished and links were redrawn

    def __init__(self, window, embedder=None, server=None, delay_ms: int = 1500):
        super().__init__(window)
        self.w = window
        self.store = window.store
        self.embedder = embedder
        self.server = server
        self.worker: IndexWorker | None = None
        self.dirty = False
        self.last_error: str | None = None
        self.timer = QTimer(self, singleShot=True, interval=delay_ms)
        self.timer.timeout.connect(self.reindex)

    @property
    def enabled(self) -> bool:
        return self.embedder is not None

    def schedule(self, delay_ms: int | None = None) -> None:
        if self.enabled:
            self.timer.start(delay_ms if delay_ms is not None else self.timer.interval())

    def stale(self) -> list[tuple[int, str, str]]:
        items = []
        for s in self.store.sessions():
            text = memory.node_text(s, self.store.messages(s.id))
            if len(text) < memory.MIN_TEXT:
                continue
            dig = memory.digest(text)
            saved = self.store.embedding(s.id)
            if saved is None or saved[0] != dig:
                items.append((s.id, dig, text))
        return items

    def reindex(self) -> None:
        if not self.enabled:
            return
        if self.worker is not None:
            self.dirty = True
            return
        if self.server is not None and self.server.health() != "ready":
            self.schedule(3000)  # still starting or downloading
            return
        items = self.stale()
        if not items:
            self.update_links()
            return
        worker = IndexWorker(self.embedder, items)
        worker.vector.connect(self._store_vector)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._done)
        self.w._track(worker)
        self.worker = worker
        worker.start()

    def _store_vector(self, sid: int, dig: str, blob: bytes) -> None:
        if self.w._exists(sid):
            self.store.set_embedding(sid, dig, blob)

    def _failed(self, error: str) -> None:
        self.last_error = error
        self.schedule(10_000)

    def _done(self) -> None:
        self.worker = None
        self.update_links()
        if self.dirty:
            self.dirty = False
            self.schedule(200)

    def vectors(self) -> dict[int, list[float]]:
        return {sid: memory.unpack(b) for sid, b in self.store.embeddings().items()}

    def update_links(self) -> None:
        sessions = self.store.sessions()
        connected = [(s.id, s.parent_id) for s in sessions if s.parent_id is not None]
        parent = {s.id: s.parent_id for s in sessions}

        def root(sid: int) -> int:
            while parent.get(sid) is not None:
                sid = parent[sid]
            return sid

        topic_of = {s.id: root(s.id) for s in sessions}
        # Similarity scales differ between embedding models; an embedder may say its own.
        threshold = getattr(self.embedder, "link_threshold", memory.LINK_THRESHOLD)
        self.w.map.set_related(memory.related_pairs(self.vectors(), connected, threshold, topic_of=topic_of))
        self.indexed.emit()

    # --- /ask ------------------------------------------------------------------------
    def find_sources(self, question: str, exclude: set[int], on_sources, on_error, k: int = 5) -> None:
        """Calls on_sources([(sid, title, text), ...]) with the chats most relevant to the question."""
        worker = QueryWorker(self.embedder, question)

        def got(vec):
            vectors = {sid: v for sid, v in self.vectors().items() if sid not in exclude}
            sources = []
            for sid, _score in memory.top_k(vec, vectors, k=k, minimum=0.3):
                s = self.store.get_session(sid)
                sources.append((sid, s.title, memory.node_text(s, self.store.messages(sid))))
            on_sources(sources)

        worker.done.connect(got)
        worker.failed.connect(on_error)
        self.w._track(worker)
        worker.start()
