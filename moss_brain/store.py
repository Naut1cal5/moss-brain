"""Where the brain lives: local disk or Moss cloud.

BRAIN_STORAGE=local  — snapshots to ~/.moss-brain/<index>/ via the moss
                       core's save_to_disk. Nothing leaves the machine
                       after the initial key check.
BRAIN_STORAGE=cloud  — push_index() to your private Moss project
                       (default; enables multi-device resume).

save_to_disk/load_from_disk are moss-core APIs not yet exposed by the
Python wrapper, so local mode probes for them and falls back to cloud
push with a warning if a future moss release changes them.
"""

import os
from pathlib import Path


def mode() -> str:
    return os.environ.get("BRAIN_STORAGE", "cloud").strip().lower()


def local_dir() -> Path:
    return Path(os.environ.get("BRAIN_HOME", "~/.moss-brain")).expanduser()


def _inner(session):
    return getattr(session, "_inner", None)


async def persist(session) -> str:
    """Persist the index after a change. Returns a human-readable summary."""
    if mode() == "local":
        inner = _inner(session)
        if inner is not None and hasattr(inner, "save_to_disk"):
            d = local_dir()
            d.mkdir(parents=True, exist_ok=True)
            inner.save_to_disk(str(d))
            return f"saved locally ({d / session.name})"
        print("  ! this moss version doesn't support local save — "
              "falling back to cloud push")
    await session.push_index()
    return "pushed to cloud"


def restore(session) -> bool:
    """Load a local snapshot if in local mode and one exists.
    Returns True when documents were restored from disk."""
    if mode() != "local":
        return False
    inner = _inner(session)
    if inner is None or not hasattr(inner, "load_from_disk"):
        return False
    if not (local_dir() / session.name).exists():
        return False
    try:
        inner.load_from_disk(str(local_dir()))
    except Exception as exc:
        print(f"  ! local snapshot load failed ({exc}) — using cloud/re-embed")
        return False
    n = session.doc_count
    count = n() if callable(n) else n
    return isinstance(count, int) and count > 0
