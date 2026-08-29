"""moss-brain CLI.

  moss-brain init                           30-second setup (free keys from moss.dev)
  moss-brain ingest <files/folders/links>   index files, YouTube links, article URLs
  moss-brain ask "<question>"               instant recall from the terminal
  moss-brain remember "<text>"              save a quick timestamped memory
  moss-brain watch <folders...>             auto-index files as you edit them
  moss-brain connect                        build the connection graph (no LLM)
  moss-brain serve                          run the MCP server (Claude, Hermes, Cursor...)
  moss-brain hermes                         one-command Hermes Agent integration
"""

import argparse
import asyncio
import os
import sys
import time
import webbrowser
from pathlib import Path

from moss import MossClient


def _load_env():
    """Also read ~/.hermes/.env and ./.env so keys live in one place."""
    for env_file in (Path.cwd() / ".env", Path.home() / ".hermes" / ".env"):
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip())


def _client() -> MossClient:
    pid, key = os.environ.get("MOSS_PROJECT_ID"), os.environ.get("MOSS_PROJECT_KEY")
    if not pid or not key:
        sys.exit(
            "Missing MOSS_PROJECT_ID / MOSS_PROJECT_KEY.\n"
            "Get free keys at https://moss.dev and either export them or put "
            "them in a .env file here."
        )
    return MossClient(pid, key)


async def _session():
    from .store import restore

    session = await _client().session(
        index_name=os.environ.get("BRAIN_INDEX", "brain")
    )
    restore(session)  # load local snapshot when BRAIN_STORAGE=local
    return session


def cmd_init(_args):
    env = Path.cwd() / ".env"
    existing = env.read_text(encoding="utf-8") if env.exists() else ""
    print("moss-brain setup — grab free keys at https://moss.dev (takes ~1 min)\n")
    for k in ("MOSS_PROJECT_ID", "MOSS_PROJECT_KEY"):
        if k in existing:
            print(f"  {k} already set — keeping it")
            continue
        v = input(f"  {k}: ").strip()
        if not v:
            sys.exit("aborted — no value entered")
        existing = (existing.rstrip() + f"\n{k}={v}\n").lstrip()
    if "BRAIN_STORAGE" not in existing:
        print("\nWhere should your brain live?\n"
              "  1) local — everything stays on this machine (~/.moss-brain)\n"
              "  2) cloud — pushed to your private Moss project (resume on any device)")
        choice = input("  choose [1/2, default 1]: ").strip()
        storage = "cloud" if choice == "2" else "local"
        existing = existing.rstrip() + f"\nBRAIN_STORAGE={storage}\n"
        print(f"  BRAIN_STORAGE={storage}")
    env.write_text(existing, encoding="utf-8")
    print(f"\nSaved {env}\nNext steps:\n"
          "  moss-brain ingest ~/Documents/notes    # index anything\n"
          "  moss-brain connect                     # see your brain\n"
          "  moss-brain hermes --install            # give your agent memory")


def cmd_remember(args):
    import hashlib
    from datetime import datetime

    from moss import DocumentInfo

    async def run():
        session = await _session()
        text = " ".join(args.text).strip()
        now = datetime.now()
        stamp = now.strftime("%Y-%m-%d %H:%M")
        doc_id = hashlib.sha256(f"remember#{stamp}#{text[:40]}".encode()).hexdigest()[:16]
        await session.add_docs([DocumentInfo(
            id=doc_id, text=f"[remembered/{now:%Y-%m-%d} — {stamp}]\n{text}"[:4000])])
        from .store import persist
        await persist(session)
        print(f"Remembered ({stamp}): {text[:120]}")

    asyncio.run(run())


def cmd_ask(args):
    from moss import QueryOptions

    async def run():
        session = await _session()
        query = " ".join(args.question)
        t0 = time.perf_counter()
        results = await session.query(query, QueryOptions(top_k=args.k))
        ms = (time.perf_counter() - t0) * 1000
        if not results.docs:
            print("No matches — did you run `moss-brain ingest` first?")
            return
        print(f"({ms:.1f} ms)\n")
        for d in results.docs:
            print(f"[{d.score:.3f}] {d.text[:500].strip()}\n")

    asyncio.run(run())


def cmd_watch(args):
    from .ingest import ingest

    async def run():
        session = await _session()
        roots = [Path(p).expanduser() for p in args.paths]

        def scan() -> dict:
            out = {}
            for r in roots:
                for fp in (r.rglob("*") if r.is_dir() else [r]):
                    if fp.is_file() and not fp.name.startswith("."):
                        out[fp] = fp.stat().st_mtime
            return out

        seen = scan()
        print(f"Watching {len(seen)} file(s) across {len(roots)} path(s) — "
              "new and edited files are indexed automatically. Ctrl-C to stop.")
        while True:
            await asyncio.sleep(args.interval)
            now = scan()
            changed = [fp for fp, m in now.items() if seen.get(fp) != m]
            seen = now
            if changed:
                files, chunks = await ingest(session, changed)
                print(f"  ~ {time.strftime('%H:%M:%S')} indexed {files} file(s), {chunks} chunk(s)")

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\nstopped")


def cmd_ingest(args):
    from .ingest import ingest

    async def run():
        session = await _session()
        files, chunks = await ingest(session, args.paths)
        print(f"\nDone: {files} file(s) -> {chunks} chunk(s), embedded locally, "
              f"index persisted.\nNext: moss-brain connect")

    asyncio.run(run())


def cmd_connect(args):
    from .connect import build_graph, write_outputs

    async def run():
        from .connect import write_links

        session = await _session()
        print("Building connection graph from embeddings (no LLM)...")
        graph = await build_graph(session, neighbors=args.neighbors)
        gj, gh = write_outputs(graph, Path(args.out))
        print(f"{len(graph['nodes'])} notes, {len(graph['edges'])} connections")
        print(f"  {gj}\n  {gh}")
        if args.write_links:
            n = write_links(graph, Path(args.write_links).expanduser())
            print(f"  wrote [[wikilinks]] into {n} notes — open Obsidian's graph view")
        if not args.no_open:
            webbrowser.open(gh.as_uri())

    asyncio.run(run())


def cmd_serve(args):
    from .server import main as serve_main

    serve_main(http=getattr(args, "http", False), port=getattr(args, "port", 8765))


def cmd_hermes(args):
    exe = Path(sys.argv[0]).resolve()
    server_block = {
        "command": str(exe),
        "args": ["serve"],
        "env": {
            "MOSS_PROJECT_ID": "${MOSS_PROJECT_ID}",
            "MOSS_PROJECT_KEY": "${MOSS_PROJECT_KEY}",
            "BRAIN_INDEX": os.environ.get("BRAIN_INDEX", "brain"),
            "BRAIN_STORAGE": os.environ.get("BRAIN_STORAGE", "cloud"),
        },
    }
    if getattr(args, "install", False):
        import shutil

        import yaml

        cfg_path = Path.home() / ".hermes" / "config.yaml"
        if not cfg_path.exists():
            sys.exit("~/.hermes/config.yaml not found — is Hermes installed? "
                     "(https://hermes-agent.nousresearch.com)")
        shutil.copy2(cfg_path, cfg_path.with_suffix(".yaml.bak"))
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        cfg.setdefault("mcp_servers", {})["moss-brain"] = server_block
        # the mcp toolset must be allowed on each platform for tools to fire
        pts = cfg.setdefault("platform_toolsets", {})
        for platform, toolsets in pts.items():
            if isinstance(toolsets, list) and "mcp" not in toolsets:
                toolsets.append("mcp")
        cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

        env_path = Path.home() / ".hermes" / ".env"
        existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        added = []
        for k in ("MOSS_PROJECT_ID", "MOSS_PROJECT_KEY"):
            if k not in existing:
                v = os.environ.get(k) or input(f"{k} (from moss.dev): ").strip()
                existing += f"\n{k}={v}"
                added.append(k)
        if added:
            env_path.write_text(existing, encoding="utf-8")
        print(f"Installed. Backup at {cfg_path}.bak — now restart your gateway:\n"
              "  hermes gateway restart   (or restart your service)\n"
              "Your agent now has memory_search / memory_reindex / memory_stats.")
        return

    print(f"""Add to ~/.hermes/config.yaml under mcp_servers:

  moss-brain:
    command: {exe}
    args: [serve]
    env:
      MOSS_PROJECT_ID: ${{MOSS_PROJECT_ID}}
      MOSS_PROJECT_KEY: ${{MOSS_PROJECT_KEY}}
      BRAIN_INDEX: brain

Add to ~/.hermes/.env:

  MOSS_PROJECT_ID=<your id from moss.dev>
  MOSS_PROJECT_KEY=<your key from moss.dev>

Then restart your gateway. Your agent gets three tools:
  memory_search / memory_reindex / memory_stats

(or run: moss-brain hermes --install  to do all of this automatically)""")


def main():
    _load_env()
    p = argparse.ArgumentParser(prog="moss-brain", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-i", "--index", metavar="NAME",
                   help="brain to use (default: 'brain') — keep separate brains "
                        "for work, personal, research...")
    grp = p.add_mutually_exclusive_group()
    grp.add_argument("--local", action="store_true",
                     help="persist the index to ~/.moss-brain instead of the cloud")
    grp.add_argument("--cloud", action="store_true",
                     help="persist the index to your private Moss project")
    sub = p.add_subparsers(dest="cmd", required=True)

    pn = sub.add_parser("init", help="30-second setup — writes your keys to .env")
    pn.set_defaults(fn=cmd_init)

    pa = sub.add_parser("ask", help="ask your brain a question from the terminal")
    pa.add_argument("question", nargs="+", help="what to recall")
    pa.add_argument("-k", type=int, default=5, help="number of results")
    pa.set_defaults(fn=cmd_ask)

    pr = sub.add_parser("remember", help="save a quick timestamped memory")
    pr.add_argument("text", nargs="+", help="what to remember")
    pr.set_defaults(fn=cmd_remember)

    pw = sub.add_parser("watch", help="auto-index files as they change")
    pw.add_argument("paths", nargs="+", help="files or folders to watch")
    pw.add_argument("--interval", type=float, default=5.0, help="poll seconds")
    pw.set_defaults(fn=cmd_watch)

    pi = sub.add_parser("ingest", help="index files, folders, or links into the brain")
    pi.add_argument("paths", nargs="+",
                    help="files, folders, YouTube links, or article URLs "
                         "(.md .txt .pdf, Claude conversations.json)")
    pi.set_defaults(fn=cmd_ingest)

    pc = sub.add_parser("connect", help="build the connection graph (no LLM)")
    pc.add_argument("--out", default="brain-graph", help="output directory")
    pc.add_argument("--neighbors", type=int, default=6, help="max links per note")
    pc.add_argument("--no-open", action="store_true", help="don't open the graph in a browser")
    pc.add_argument("--write-links", metavar="VAULT",
                    help="write connections into this Obsidian vault as [[wikilinks]]")
    pc.set_defaults(fn=cmd_connect)

    ps = sub.add_parser("serve", help="run the MCP server")
    ps.add_argument("--http", action="store_true",
                    help="serve over streamable HTTP (for ChatGPT connectors "
                         "and remote clients) instead of stdio")
    ps.add_argument("--port", type=int, default=8765, help="HTTP port")
    ps.set_defaults(fn=cmd_serve)

    ph = sub.add_parser("hermes", help="Hermes Agent setup (--install to wire it in automatically)")
    ph.add_argument("--install", action="store_true",
                    help="write config.yaml + .env automatically (backs up first)")
    ph.set_defaults(fn=cmd_hermes)

    args = p.parse_args()
    if args.index:
        os.environ["BRAIN_INDEX"] = args.index
    if args.local:
        os.environ["BRAIN_STORAGE"] = "local"
    elif args.cloud:
        os.environ["BRAIN_STORAGE"] = "cloud"
    args.fn(args)


if __name__ == "__main__":
    main()
