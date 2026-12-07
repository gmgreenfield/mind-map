"""Map memory: embed every chat locally, link related chats, answer from all of them.

Embeddings come from a small local model (nomic-embed-text v1.5) served by a
second llama-server with --embedding, so chat text never leaves the Mac for
indexing. Vectors are normalised and stored as float32 blobs.
"""

from __future__ import annotations

import hashlib
import math
import re
from array import array
from collections.abc import Iterable, Sequence

import httpx

from .llm import LLMError
from .store import Message, Session

EMBED_MODEL = "nomic-ai/nomic-embed-text-v1.5-GGUF:Q8_0"
EMBED_PORT = 8081
DOC_PREFIX = "search_document: "  # nomic-embed expects task prefixes
QUERY_PREFIX = "search_query: "
TEXT_LIMIT = 1500  # chars per chat: ~400 tokens, well inside the model's window
MIN_TEXT = 40  # chats with less to say ("New chat") aren't indexed
LINK_THRESHOLD = 0.68
LINKS_PER_NODE = 2
NODE_LINK = "mindmap://node/"


# --- text ---------------------------------------------------------------------------
def node_text(session: Session, messages: Sequence[Message], limit: int = TEXT_LIMIT) -> str:
    """What a chat is about: title, brief, then its conversation (start and end)."""
    head = session.title + "\n" + (session.brief or "")[:300]
    convo = "\n".join(m.content for m in messages if m.kind != "tool")
    room = max(0, limit - len(head) - 1)
    if len(convo) > room:
        half = room // 2
        convo = convo[:half] + "\n…\n" + convo[-half:]
    return (head + "\n" + convo).strip()


def digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


# --- vectors -------------------------------------------------------------------------
def normalise(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def pack(vec: Sequence[float]) -> bytes:
    return array("f", normalise(vec)).tobytes()


def unpack(blob: bytes) -> list[float]:
    a = array("f")
    a.frombytes(blob)
    return list(a)


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def top_k(query: Sequence[float], vectors: dict[int, Sequence[float]], k: int = 5,
          minimum: float = 0.0) -> list[tuple[int, float]]:
    q = normalise(query)
    scored = sorted(((sid, dot(q, v)) for sid, v in vectors.items()), key=lambda t: -t[1])
    return [(sid, score) for sid, score in scored[:k] if score >= minimum]


def related_pairs(
    vectors: dict[int, Sequence[float]],
    connected: Iterable[tuple[int, int]] = (),
    threshold: float = LINK_THRESHOLD,
    per_node: int = LINKS_PER_NODE,
    topic_of: dict[int, int] | None = None,
) -> list[tuple[int, int, float]]:
    """Each chat's closest matches above the threshold, skipping chats already joined.

    With topic_of (chat -> root), only chats in different topics are linked: chats
    in one tree share context, so they all look alike and the tree shows them anyway.
    """
    skip = {frozenset(p) for p in connected}
    ids = sorted(vectors)

    def allowed(a: int, b: int) -> bool:
        if a == b or frozenset((a, b)) in skip:
            return False
        return topic_of is None or topic_of.get(a) != topic_of.get(b)

    best: dict[frozenset, float] = {}
    for a in ids:
        scores = sorted(((dot(vectors[a], vectors[b]), b) for b in ids if allowed(a, b)), reverse=True)
        for score, b in scores[:per_node]:
            if score >= threshold:
                best[frozenset((a, b))] = score
    return sorted(((min(p), max(p), s) for p, s in best.items()), key=lambda t: (t[0], t[1]))


# --- embedding client ---------------------------------------------------------------
class EmbeddingClient:
    def __init__(self, port: int = EMBED_PORT, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=httpx.Timeout(60, connect=3), transport=transport
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            r = self.http.post("/v1/embeddings", json={"input": texts})
        except httpx.HTTPError as e:
            raise LLMError("The memory model isn't running yet.") from e
        if r.status_code != 200:
            raise LLMError(f"Memory model error {r.status_code}: {r.text[:200]}")
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        return [d["embedding"] for d in data]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed([DOC_PREFIX + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self.embed([QUERY_PREFIX + text])[0]

    def close(self) -> None:
        self.http.close()


# --- asking the whole map ----------------------------------------------------------------
def ask_messages(question: str, sources: list[tuple[int, str, str]]) -> list[dict]:
    """sources: (session id, title, text). The model cites them as [1], [2], ..."""
    listed = "\n\n".join(f"[{i}] {title}\n{text}" for i, (_sid, title, text) in enumerate(sources, 1))
    return [
        {"role": "system", "content": (
            "You answer questions using the user's own past chats. Use only the sources "
            "given. Cite them inline as [1], [2]. If they don't answer the question, say so. "
            "Be brief."
        )},
        {"role": "user", "content": f"SOURCES:\n\n{listed}\n\nQUESTION: {question}"},
    ]


def link_citations(answer: str, sources: list[tuple[int, str, str]]) -> str:
    """Turn [n] into links to the source chats and list the sources underneath."""

    def repl(m: re.Match) -> str:
        n = int(m.group(1))
        if 1 <= n <= len(sources):
            return f"[[{n}]]({NODE_LINK}{sources[n - 1][0]})"
        return m.group(0)

    cited = {int(n) for n in re.findall(r"\[(\d+)\](?!\()", answer) if 1 <= int(n) <= len(sources)}
    linked = re.sub(r"\[(\d+)\](?!\()", repl, answer)
    shown = [(i, s) for i, s in enumerate(sources, 1) if not cited or i in cited]
    listing = "\n".join(f"{i}. [{title}]({NODE_LINK}{sid})" for i, (sid, title, _t) in shown)
    return f"{linked.strip()}\n\n**Sources**\n\n{listing}"


def node_id_from_link(url: str) -> int | None:
    if url.startswith(NODE_LINK):
        rest = url[len(NODE_LINK):]
        return int(rest) if rest.isdigit() else None
    return None
