<p align="center">
  <img src="docs/icon.png" width="96" alt="Mind Map icon">
</p>

<h1 align="center">Mind Map</h1>

<p align="center">
  <b>An LLM chat where every conversation is a node on a 2D mind map.</b><br>
  Branch side topics into new chats, carry the context with an editable handoff brief,
  and find your way back by where things are on the map. Run models locally on your Mac,
  or use Claude or ChatGPT.
</p>

<p align="center">
  <a href="https://github.com/gmgreenfield/mind-map/actions/workflows/tests.yml"><img src="https://github.com/gmgreenfield/mind-map/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/gmgreenfield/mind-map/releases/latest"><img src="https://img.shields.io/github/v/release/gmgreenfield/mind-map" alt="latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

<p align="center">
  <img src="docs/demo.gif" alt="Demo: chatting, branching a side topic with a handoff brief, and the map growing" width="860">
</p>

## Why

Long chats drift. A side question about food derails the trip plan, and later you
can't find either thread. Mind Map treats each topic as its own chat and lays them out
spatially:

- **Branch anything.** Type `/branch food to try` and the model writes a short
  **handoff brief** (goal, relevant context, open questions) from the current chat.
  You edit it, confirm, and the camera pivots to the new child chat.
- **Children see only the brief**, not the parent's whole history. Each chat stays
  focused and its context stays small, which keeps replies fast and cheap and suits
  small local models.
- **Agents that branch.** `/agent compare the roaster listings` hands a task to an agent.
  It plans the work, opens a sub-branch for each part, reads files from a folder you
  choose (read-only, never outside it), and writes a report. You watch the branches
  appear on the map and can open any of them, or stop the agent.
- **A map that remembers.** Every chat is indexed by a small embedding model running on
  your Mac. Chats in different topics that cover the same ground get a dotted line
  between them, and `/ask` (or ⌘K on the map) answers a question from all your chats,
  with links back to the ones it used.
- **The map is the interface.** No sidebars, no chat list. Click a node to zoom into
  it, press Esc to zoom out, drag branches around, and move between connected chats
  with ⌘ + arrow keys.
- **Any model, chosen per topic.** Pick one when a topic starts; its branches inherit
  it, and you can switch any chat later. Mix them on one map, for example a private
  local model for the main plan and Claude for one branch.
  - **Local:** any GGUF model from Hugging Face, run on your Mac by
    [llama.cpp](https://github.com/ggml-org/llama.cpp). Nothing leaves your machine.
    The picker suggests a couple of Qwen3 sizes to start with.
  - **Claude** or **ChatGPT** with your own API key, stored in the macOS Keychain.

<p align="center">
  <img src="docs/map.png" width="49%" alt="The map with several branched chats">
  <img src="docs/chat.png" width="49%" alt="A branched chat showing the handoff brief">
</p>

<p align="center">
  <img src="docs/picker.png" width="60%" alt="Choosing a model: local, Claude or ChatGPT">
</p>

## Install

**Requirements:** a Mac. For local models you also need disk space and RAM to match the
model you pick: the smallest suggested one is a ~2.5 GB download and runs in 8 GB of RAM.
Map memory adds a ~145 MB embedding model, also local.
Local models run on the CPU, so Intel Macs work (tested on an Intel i7 with macOS 26);
Apple Silicon is faster. Cloud models only need an API key.

### Download the app

From the [latest release](https://github.com/gmgreenfield/mind-map/releases/latest), download
`Mind-Map-macOS-arm64.zip` (Apple Silicon) or `Mind-Map-macOS-x64.zip` (Intel), unzip it
and move **Mind Map.app** to Applications.

The app isn't signed by Apple, so the first time, **right-click it → Open → Open**.
The first time you chat with a local model, the app downloads it; after that it loads
in seconds.

### Run from source

```bash
git clone https://github.com/gmgreenfield/mind-map.git
cd mind-map
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

For local models you also need `llama-server` from llama.cpp (skip this if you only use
Claude or ChatGPT). Download the macOS build for your chip from the
[llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases)
(`llama-<build>-bin-macos-arm64.tar.gz` or `-x64`), then:

```bash
mkdir -p ~/.local/llama.cpp && tar -xzf llama-*-bin-macos-*.tar.gz -C ~/.local/llama.cpp
ln -sfn ~/.local/llama.cpp/llama-<build> ~/.local/llama.cpp/current

.venv/bin/python -m mindmap            # starts llama-server for you
.venv/bin/python -m mindmap --mock --demo   # try it with no model at all
```

## Using it

| Action | How |
|---|---|
| Open a chat | Click its node |
| Back to the map | **Esc** or **‹ Map** |
| New topic | Double-click empty space on the map, then pick a model |
| Branch the current chat | `/branch <topic>` or **Branch** |
| Hand a task to an agent | `/agent <task>`, then optionally pick a folder it may read |
| Ask all your chats | `/ask <question>`, or **⌘K** on the map |
| Hide related-chat lines | **Related links** button on the map |
| Go to the parent | `/parent`, or click it in the breadcrumb |
| Move to a connected chat | **⌘ + arrow** (when the message box is empty) |
| Move a branch | Drag a node (its children follow). **⌥-drag** moves just that node |
| Rename or delete | Right-click a node, or **⋯** in a chat |
| Change a chat's model | Click the model name at the top of the chat, or right-click its node |
| Pan / zoom | Scroll / pinch or ⌘-scroll |

## How branching works

```
Parent chat ──/branch food──▶ model writes a brief ──▶ you edit it ──▶ child chat
                                 (from the transcript)                   (sees only the brief)
```

The brief is written by the parent chat's model from a quoted transcript of the chat.
Small local models summarise much more reliably this way than when asked to summarise
their own chat turns, which sometimes made them reverse conclusions. Local replies are
capped and told to be brief, so a CPU-only Mac stays responsive.

## Development

```bash
.venv/bin/pytest                         # ~250 tests, including UI tests (offscreen)
.venv/bin/python -m mindmap --mock --demo  # mock model + an example map
scripts/build_app.sh                     # build dist/Mind Map.app
.venv/bin/python scripts/make_demo.py docs # re-record the demo GIF
```

The tests include end-to-end runs of the real window with a mock model: deep branch
chains, concurrent replies, full agent runs, map memory and /ask, drag and reload from
disk, and random sequences of user actions.

```
mindmap/
  store.py        SQLite: sessions (nodes) and messages
  branching.py    chat context, handoff brief prompt
  layout.py       where new branches go, ⌘-arrow navigation
  models.py       which model a chat uses (local / Claude / ChatGPT)
  providers.py    Claude and ChatGPT clients, local model switching
  keys.py         API keys in the macOS Keychain
  llm.py          streaming client for llama-server
  server.py       starts and stops llama-server
  agent.py        agent protocol and read-only folder access
  memory.py       embeddings, related chats, /ask with citations
  mock_llm.py     scripted model and embedder for tests and demos
  ui/             map, chat, brief dialog, main window
```

## Credits

Built with [PySide6](https://doc.qt.io/qtforpython-6/), [llama.cpp](https://github.com/ggml-org/llama.cpp)
(MIT), the [Anthropic](https://github.com/anthropics/anthropic-sdk-python) and
[OpenAI](https://github.com/openai/openai-python) Python SDKs, and
[keyring](https://github.com/jaraco/keyring). The suggested local models are
[Qwen3](https://github.com/QwenLM/Qwen3) (Apache 2.0); map memory uses
[nomic-embed-text v1.5](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5) (Apache 2.0).

## License

[MIT](LICENSE)
