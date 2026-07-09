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
import os
import time
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from moss import DocumentInfo, MossClient, QueryOptions

VAULT = Path(os.environ.get("BRAIN_VAULT", "~/Documents/vault")).expanduser()
INDEX_NAME = os.environ.get("BRAIN_INDEX", "brain")

mcp = FastMCP("moss-brain")

_client: MossClient | None = None
_session = None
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
        doc_id = hashlib.md5(f"{relpath}#{i}".encode()).hexdigest()[:16]
        docs.append(DocumentInfo(id=doc_id, text=f"{prefix}\n{heading}\n{body}"[:4000]))
    return docs


async def _get_session():
    global _client, _session
    if _session is None:
        _client = MossClient(
            os.environ["MOSS_PROJECT_ID"], os.environ["MOSS_PROJECT_KEY"]
        )
        _session = await _client.session(index_name=INDEX_NAME)
        if _doc_count(_session) > 0:
            # Resumed a pushed cloud index — trust it, skip re-embedding.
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
    """Index new/changed markdown files. Returns (files_synced, chunks_added)."""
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
        await _session.push_index()
    return files_synced, chunks_added


@mcp.tool()
async def memory_search(query: str, k: int = 5) -> str:
    """Semantically search the knowledge vault. Returns the k most relevant
    note chunks with their source file paths and relevance scores."""
    session = await _get_session()
    t0 = time.perf_counter()
    results = await session.query(query, QueryOptions(top_k=k))
    ms = (time.perf_counter() - t0) * 1000
    if not results.docs:
        return "No matches in vault."
    out = [f"({ms:.1f} ms)"]
    for d in results.docs:
        out.append(f"[score {d.score:.3f}] {d.text[:800]}")
    return "\n\n".join(out)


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


def main():
    mcp.run()


if __name__ == "__main__":
    main()
