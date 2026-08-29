"""moss-brain — semantic memory MCP server for any markdown vault.

Indexes a folder of markdown notes into Moss (https://moss.dev) and exposes
sub-10ms semantic search to any MCP-compatible agent (Claude Desktop,
Claude Code, Cursor, Hermes, ...).

Env vars:
  MOSS_PROJECT_ID   — from https://moss.dev dashboard
  MOSS_PROJECT_KEY  — from https://moss.dev dashboard
  BRAIN_VAULT       — path to your markdown folder (default: ~/Documents/vault)
  BRAIN_INDEX       — Moss index name (default: "brain")
"""

import hashlib
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# mcp 2.x renamed FastMCP -> MCPServer (mcp.server.fastmcp is gone) and moved
# streamable-http host/port from mcp.settings to run() kwargs. This import
# adapts to both generations so moss-brain works with either installed.
try:
    from mcp.server.fastmcp import FastMCP

    _MCP_LEGACY = True
except ImportError:  # mcp>=2.0
    from mcp.server.mcpserver import MCPServer as FastMCP

    _MCP_LEGACY = False

from moss import DocumentInfo, MossClient, QueryOptions

VAULT = Path(os.environ.get("BRAIN_VAULT", "~/Documents/vault")).expanduser()
INDEX_NAME = os.environ.get("BRAIN_INDEX", "brain")

mcp = FastMCP("moss-brain")

_client: MossClient | None = None
# `moss`'s Session type isn't visible to pyright (unresolved import above),
# so this is typed Any rather than Optional[Any] -- the None-vs-populated
# invariant is enforced by the `assert _session is not None` in `_sync()`
# and by `_get_session()` always assigning before returning, not by the type.
_session: Any = None
_indexed: dict[str, float] = {}  # relpath -> mtime at index time


def _chunk(text: str, relpath: str) -> list[DocumentInfo]:
    """Split a markdown file into heading-bounded chunks."""
    chunks: list[tuple[str, list[str]]] = [("", [])]  # (heading, lines)
    for line in text.splitlines():
        if line.startswith("#"):
            chunks.append((line.lstrip("# ").strip(), []))
        else:
            chunks[-1][1].append(line)
    docs = []
    for i, (heading, lines) in enumerate(chunks):
        body = "\n".join(lines).strip()
        if not body:
            continue
        prefix = f"[{relpath}" + (f" — {heading}]" if heading else "]")
        doc_id = hashlib.sha256(f"{relpath}#{i}".encode()).hexdigest()[:16]
        docs.append(DocumentInfo(id=doc_id, text=f"{prefix}\n{heading}\n{body}"[:4000]))
    return docs


async def _get_session():
    global _client, _session
    if _session is None:
        from .store import restore

        _client = MossClient(
            os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
        )
        assert _client is not None  # just assigned above
        _session = await _client.session(index_name=INDEX_NAME)
        restore(_session)  # local snapshot first (BRAIN_STORAGE=local)
        if _doc_count(_session) > 0:
            # Resumed from local snapshot or pushed cloud index — trust it.
            # memory_reindex() force-syncs files edited while offline.
            for fp in VAULT.rglob("*.md"):
                _indexed[str(fp.relative_to(VAULT))] = fp.stat().st_mtime
        else:
            await _sync()
    return _session


def _doc_count(session) -> int:
    n = session.doc_count
    if callable(n):
        n = n()
    return n if isinstance(n, int) else 0


async def _sync() -> tuple[int, int]:
    """Index new/changed markdown files. Returns (files_synced, chunks_added).

    Only ever called after `_get_session()` has populated `_session` (from
    `_get_session` itself, or from `memory_reindex` which awaits it first).
    """
    assert _session is not None, "_sync() called before _get_session()"
    files_synced = chunks_added = 0
    for fp in VAULT.rglob("*.md"):
        rel = str(fp.relative_to(VAULT))
        mtime = fp.stat().st_mtime
        if _indexed.get(rel) == mtime:
            continue
        docs = _chunk(fp.read_text(encoding="utf-8", errors="ignore"), rel)
        if docs:
            await _session.add_docs(docs)
            chunks_added += len(docs)
        _indexed[rel] = mtime
        files_synced += 1
    if chunks_added:
        # persist so the next process start resumes instead of re-embedding
        from .store import persist
        await persist(_session)
    return files_synced, chunks_added


_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _recency_factor(text: str, half_life_days: float = 45.0) -> float:
    """0.45–1.0 multiplier: dated chunks decay, undated chunks are neutral."""
    m = _DATE_RE.search(text[:120])
    if not m:
        return 1.0
    try:
        age = (datetime.now() - datetime.strptime(m.group(1), "%Y-%m-%d")).days
    except ValueError:
        return 1.0
    return 0.45 + 0.55 * math.exp(-max(age, 0) / half_life_days)


@mcp.tool()
async def memory_search(query: str, k: int = 5, recent: bool = False) -> str:
    """Semantically search the knowledge vault. Returns the k most relevant
    note chunks with their source file paths and relevance scores.
    Set recent=True to re-rank so newer dated material beats months-old
    matches of similar relevance (use for "what am I working on" queries)."""
    session = await _get_session()
    t0 = time.perf_counter()
    results = await session.query(query, QueryOptions(top_k=k * 3 if recent else k))
    ms = (time.perf_counter() - t0) * 1000
    if not results.docs:
        return "No matches in vault."
    docs = list(results.docs)
    if recent:
        docs.sort(key=lambda d: d.score * _recency_factor(d.text), reverse=True)
        docs = docs[:k]
    out = [f"({ms:.1f} ms)"]
    for d in docs:
        out.append(f"[score {d.score:.3f}] {d.text[:800]}")
    return "\n\n".join(out)


@mcp.tool()
async def memory_remember(text: str) -> str:
    """Save a new memory — a fact, decision, preference, or event worth
    recalling later. It is timestamped, written to the vault as markdown,
    and indexed immediately so future memory_search calls find it."""
    session = await _get_session()
    now = datetime.now()
    day, hhmm = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
    fp = VAULT / "remembered" / f"{day}.md"
    fp.parent.mkdir(parents=True, exist_ok=True)
    header = f"# Remembered — {day}\n" if not fp.exists() else ""
    with fp.open("a", encoding="utf-8") as f:
        f.write(f"{header}- {hhmm} — {text.strip()}\n")
    rel = str(fp.relative_to(VAULT))
    doc_id = hashlib.sha256(f"{rel}#{hhmm}#{text[:40]}".encode()).hexdigest()[:16]
    await session.add_docs([DocumentInfo(
        id=doc_id, text=f"[{rel} — {day} {hhmm}]\n{text.strip()}"[:4000])])
    from .store import persist
    await persist(session)
    _indexed[rel] = fp.stat().st_mtime
    return f"Remembered ({day} {hhmm}): {text.strip()[:120]}"


@mcp.tool()
async def memory_related(note: str, k: int = 6) -> str:
    """Find the notes most related to a given note (by file name or path) —
    traverses the brain's semantic connection graph, like following 'Related'
    links in the vault. Use after memory_search to explore around a hit."""
    session = await _get_session()
    docs = await session.get_docs()
    needle = note.lower()
    probe = next((d.text for d in docs if d.text.lower().startswith(f"[{needle}")), None)
    if probe is None:
        probe = next((d.text for d in docs if needle in d.text[:120].lower()), None)
    if probe is None:
        return f"No note matching '{note}' in the index."
    results = await session.query(probe[:1500], QueryOptions(top_k=k + 4))
    seen, out = set(), []
    for d in results.docs:
        src = d.text.split("]", 1)[0].lstrip("[").split(" — ")[0]
        if needle in src.lower() or src in seen:
            continue
        seen.add(src)
        out.append(f"[score {d.score:.3f}] {src}")
        if len(out) >= k:
            break
    return "\n".join(out) if out else f"No related notes found for '{note}'."


@mcp.tool()
async def memory_reindex() -> str:
    """Re-scan the vault and index any new or modified markdown files."""
    await _get_session()
    files, chunks = await _sync()
    return f"Synced {files} file(s), {chunks} chunk(s). Vault: {VAULT}"


@mcp.tool()
async def memory_stats() -> str:
    """Show vault indexing status: file count, chunk count, vault path."""
    await _get_session()
    return (
        f"Vault: {VAULT}\nIndex: {INDEX_NAME}\n"
        f"Files indexed: {len(_indexed)}\n"
        f"Markdown files on disk: {sum(1 for _ in VAULT.rglob('*.md'))}"
    )


def main(http: bool = False, port: int = 8765):
    if http:
        # streamable-http: for ChatGPT connectors, Gemini remote MCP, or any
        # client that can't spawn a local process. Endpoint: http://host:port/mcp
        if _MCP_LEGACY:
            mcp.settings.host = "127.0.0.1"
            mcp.settings.port = port
            mcp.run(transport="streamable-http")
        else:
            # mcp 2.x moved host/port from `mcp.settings` to run() kwargs.
            mcp.run(transport="streamable-http", host="127.0.0.1", port=port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
