# 🧠 moss-brain

**Turn everything you've ever written — or watched, or read — into a connected second brain. No LLM, no cost, no waiting.**

Dump in your notes, PDFs, your entire Claude conversation history, YouTube
links, article URLs. moss-brain embeds all of it locally with
[Moss](https://moss.dev), discovers the connections between your ideas in
seconds, writes them into your Obsidian vault as real `[[wikilinks]]`, and
serves the whole thing to any AI agent over MCP at ~2ms per recall.

This is a real vault — 559 notes, 2,819 connections, built in 27 seconds
with **zero LLM calls**, rendered natively by Obsidian:

![559-note brain in Obsidian, connected entirely by moss-brain](docs/obsidian-graph.png)

*Blue = imported conversation archive · purple = knowledge articles · green =
captures · amber/red = active context. Every edge was discovered from
embedding similarity — no model ever "read" the notes.*

```
your files ──▶ ingest ──▶ searchable brain (local, ~2ms recall)
                 │
                 ├──▶ connect ──▶ knowledge graph + [[wikilinks]] in Obsidian
                 ├──▶ watch ────▶ auto-index as you write
                 └──▶ serve ────▶ memory tools for Claude / Hermes / Cursor
```

## Quick start

```bash
pip install git+https://github.com/Naut1cal5/moss-brain
moss-brain init                    # paste 2 free keys from moss.dev — 30 seconds
moss-brain ingest ~/Documents/notes ~/Downloads/claude-export/ \
    "https://youtube.com/watch?v=..." "https://any-article.com/..."
moss-brain connect --write-links ~/Documents/notes
```

That's it. Open Obsidian's graph view and watch your notes organize
themselves. Then ask it anything:

```bash
$ moss-brain ask "what quant firms am I targeting"
(4.7 ms)
[0.800] [wiki/quant-role-types.md — Key Points] ...
```

## Why this is different

Everyone building a "second brain" today picks one of three architectures.
All three have the same flaw: an LLM sits in the write path.

|  | LLM-maintained wiki ([Karpathy's design](https://x.com/karpathy/status/2039805659525644595)) | Obsidian AI plugins (Smart Connections et al.) | LLM knowledge graphs (Cognee, Graphiti) | **moss-brain** |
|---|---|---|---|---|
| How connections form | LLM reads every note, writes backlinks | local embeddings, one note at a time | LLM extracts entities/relations | **embeddings *are* the connections** |
| Cost to connect 559 notes | ~$5–15 per full pass, every pass | free | $10+ per ingest | **$0** |
| Time to connect 559 notes | tens of minutes | n/a (no batch mode) | minutes–hours | **27 seconds** |
| Writes real `[[wikilinks]]` into your vault | yes (that's the cost) | no — sidebar only | no | **yes — `--write-links`** |
| Works outside Obsidian | no | no | yes | **yes — CLI, MCP, any folder** |
| Agent memory over MCP | no | no | partial | **yes — 4 tools, ~2ms** |
| Ingests PDFs + full Claude export | no | no | varies | **yes** |
| Ingests YouTube transcripts + articles from a link | no | no | no | **yes** |

The insight: an embedding model already placed every idea in a semantic
space when it indexed them. Asking an LLM to *re-discover* the relationships
is paying twice for the same information. moss-brain just asks the index
*"what's nearest to this note?"* — a local ~2ms query per note — and the
nearest neighbors become weighted edges. Related ideas cluster, recurring
themes become hubs, and the entire graph rebuilds in seconds every time you
add material.

## Commands

| Command | What it does |
|---|---|
| `moss-brain init` | 30-second setup — writes your free moss.dev keys to `.env` |
| `moss-brain ingest <paths/links...>` | mass-index markdown, txt, PDFs, Claude exports, YouTube links, article URLs |
| `moss-brain ask "<question>"` | instant semantic recall in your terminal |
| `moss-brain watch <paths...>` | auto-index files the moment you edit them |
| `moss-brain connect` | build the connection graph, open interactive viz |
| `moss-brain connect --write-links VAULT` | also write `[[wikilinks]]` into your Obsidian notes |
| `moss-brain serve` | run the MCP memory server |
| `moss-brain hermes --install` | wire memory into Hermes Agent automatically |

## Your Obsidian vault, self-organizing

`connect --write-links` appends an idempotent `## Related (moss-brain)`
block to each note with its strongest semantic neighbors as `[[wikilinks]]`.
Obsidian's native graph view picks them up instantly — no plugin required.
Re-run any time; blocks are replaced, never duplicated.

Pair it with `watch` and the brain maintains itself:

```bash
moss-brain watch ~/Documents/notes        # terminal 1 — indexes as you write
moss-brain connect --write-links ~/Documents/notes   # re-link whenever you want
```

## Give your AI agent a memory

`moss-brain serve` is an MCP server exposing four tools:

| Tool | What it does |
|---|---|
| `memory_search(query, k)` | semantic search over everything you've written, ~2ms |
| `memory_related(note, k)` | traverse the connection graph around any note |
| `memory_reindex()` | pick up new/edited files |
| `memory_stats()` | index status |

**Hermes Agent** — one command:

```bash
moss-brain hermes --install
```

It backs up and edits `~/.hermes/config.yaml`, prompts for keys if missing,
and enables the MCP toolset. Restart your gateway and your Discord/Telegram
bot recalls anything you've ever written, mid-conversation. This turns
Hermes from a stateless assistant into an agent with your entire history —
the difference between "search the web for that" and "you told me about this
three weeks ago."

**Claude Desktop / Claude Code / Cursor** — standard MCP config:

```json
{
  "mcpServers": {
    "moss-brain": {
      "command": "moss-brain",
      "args": ["serve"],
      "env": {
        "MOSS_PROJECT_ID": "...",
        "MOSS_PROJECT_KEY": "...",
        "BRAIN_VAULT": "/path/to/your/notes"
      }
    }
  }
}
```

## What can it ingest?

| Input | How |
|---|---|
| Markdown / plain text / anything texty | point at the folder |
| PDFs | automatic text extraction |
| **Your entire Claude history** | export from claude.ai settings → point at `conversations.json` |
| **YouTube videos** | paste the link — the full transcript becomes part of your brain |
| **Web articles** | paste any URL — readable text extracted, no dependencies |

```bash
moss-brain ingest "https://www.youtube.com/watch?v=VIDEO_ID"
#   + fetched — full transcript, titled, chunked, connected to related notes

moss-brain ingest "https://en.wikipedia.org/wiki/Zettelkasten"
#   + fetched — article text extracted and indexed
```

Everything you feed it joins the same semantic space: a lecture you watched
links itself to the notes you wrote about it. Chat exports are sanitized at
ingest (role-tag patterns like `Human:` are neutralized) so agent frameworks
can safely read the chunks later.

## Cost & persistence

- **Embedding runs locally** — indexing a lifetime of notes costs nothing.
- **Queries run locally** — unlimited, ~2ms, works offline once loaded.
- The index is pushed to your private Moss project after ingest, so process
  restarts resume in ~1.5s instead of re-embedding (262s → 1.6s on a
  559-file vault).
- The free tier at [moss.dev](https://moss.dev) covers all of this.

## Real numbers (559-file vault, M-series MacBook)

| Operation | Time | Cost |
|---|---|---|
| Ingest 559 files → 3,821 chunks | ~4 min (one-time) | $0 |
| Build 2,819-edge connection graph | 27 s | $0 |
| Semantic query | 1.7–3.4 ms | $0 |
| Restart (resume from cloud) | 1.6 s | $0 |

## License

MIT
