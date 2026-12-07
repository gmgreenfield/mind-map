import json

import httpx
import pytest

from mindmap.llm import LLMError
from mindmap.memory import (
    DOC_PREFIX,
    QUERY_PREFIX,
    EmbeddingClient,
    ask_messages,
    digest,
    link_citations,
    node_id_from_link,
    node_text,
    normalise,
    pack,
    related_pairs,
    top_k,
    unpack,
)
from mindmap.store import Message, Session


def test_node_text_skips_tool_steps_and_fits_limit():
    s = Session(1, None, "Roasters", "## Goal\nPick one", 0, 0)
    msgs = [Message(1, 1, "user", "start " + "a" * 2000), Message(2, 1, "assistant", "read x", "tool"),
            Message(3, 1, "assistant", "b" * 2000 + " end")]
    text = node_text(s, msgs, limit=500)
    assert text.startswith("Roasters\n## Goal") and "read x" not in text
    assert "start" in text and text.endswith("end") and "…" in text
    assert len(text) <= 520


def test_pack_round_trip_normalises():
    v = unpack(pack([3.0, 4.0]))
    assert v == pytest.approx([0.6, 0.8])
    assert digest("a") != digest("b")


def test_top_k_orders_and_filters():
    vecs = {1: normalise([1, 0]), 2: normalise([0.9, 0.1]), 3: normalise([0, 1])}
    assert [sid for sid, _ in top_k([1, 0], vecs, k=2)] == [1, 2]
    assert [sid for sid, _ in top_k([1, 0], vecs, minimum=0.5)] == [1, 2]


def test_related_pairs_threshold_dedupe_and_skip_connected():
    vecs = {1: normalise([1, 0, 0]), 2: normalise([0.95, 0.05, 0]), 3: normalise([0.9, 0.1, 0.1]),
            4: normalise([0, 0, 1])}
    pairs = related_pairs(vecs, threshold=0.9, per_node=2)
    assert {(a, b) for a, b, _ in pairs} == {(1, 2), (1, 3), (2, 3)}
    assert all(a < b for a, b, _ in pairs)
    skipped = related_pairs(vecs, connected=[(2, 1)], threshold=0.9)
    assert (1, 2) not in {(a, b) for a, b, _ in skipped}
    assert related_pairs(vecs, threshold=0.999) == []


def test_per_node_limit():
    vecs = {i: normalise([1, i * 0.01]) for i in range(6)}
    pairs = related_pairs(vecs, threshold=0.5, per_node=1)
    assert len(pairs) <= 6


# --- client -----------------------------------------------------------------------------
def test_embed_prefixes_and_order():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        n = len(seen["body"]["input"])
        data = [{"index": i, "embedding": [float(i)]} for i in reversed(range(n))]
        return httpx.Response(200, json={"data": data})

    c = EmbeddingClient(transport=httpx.MockTransport(handler))
    assert c.embed_documents(["a", "b"]) == [[0.0], [1.0]]
    assert seen["body"]["input"] == [DOC_PREFIX + "a", DOC_PREFIX + "b"]
    c.embed_query("q")
    assert seen["body"]["input"] == [QUERY_PREFIX + "q"]


def test_embed_errors():
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LLMError, match="isn't running"):
        EmbeddingClient(transport=httpx.MockTransport(down)).embed(["x"])
    with pytest.raises(LLMError, match="500"):
        EmbeddingClient(transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom"))).embed(["x"])


# --- ask ----------------------------------------------------------------------------------
SOURCES = [(7, "Roasters", "Toper 5 kg £11k"), (9, "Budget", "£40k total")]


def test_ask_messages_number_sources():
    msgs = ask_messages("what fits?", SOURCES)
    assert "[1] Roasters\nToper" in msgs[-1]["content"] and "[2] Budget" in msgs[-1]["content"]
    assert "QUESTION: what fits?" in msgs[-1]["content"]


def test_link_citations():
    out = link_citations("The Toper fits [1], given the budget [2]. Not [5].", SOURCES)
    assert "[[1]](mindmap://node/7)" in out and "[[2]](mindmap://node/9)" in out
    assert "Not [5]" in out
    assert out.endswith("1. [Roasters](mindmap://node/7)\n2. [Budget](mindmap://node/9)")


def test_node_id_from_link():
    assert node_id_from_link("mindmap://node/12") == 12
    assert node_id_from_link("mindmap://node/x") is None
    assert node_id_from_link("https://example.com") is None


def test_topic_of_limits_links_to_different_topics():
    vecs = {1: normalise([1, 0]), 2: normalise([1, 0.05]), 3: normalise([1, 0.1])}
    pairs = related_pairs(vecs, threshold=0.5, topic_of={1: 1, 2: 1, 3: 3})
    assert {(a, b) for a, b, _ in pairs} == {(1, 3), (2, 3)}


def test_sources_list_only_cited_ones():
    three = SOURCES + [(11, "Other", "x")]
    out = link_citations("Fits [2].", three)
    assert out.endswith("**Sources**\n\n2. [Budget](mindmap://node/9)")
    uncited = link_citations("No citations here.", three)
    assert "3. [Other](mindmap://node/11)" in uncited
