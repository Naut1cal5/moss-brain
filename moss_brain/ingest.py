"""Mass ingestion: turn folders of personal files — and links — into a
searchable brain.

Supported: .md, .txt, .pdf, Claude export (conversations.json), any other
text file, YouTube links (full transcript), and web article URLs.
Everything is chunked and embedded locally by Moss — no LLM, no
per-document cost.
"""

import hashlib
import json
import re
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from moss import DocumentInfo

# Role-tag patterns that some LLM providers block as prompt injection.
# Neutralized at ingest so downstream agents can read chunks safely.
_SANITIZE = [
    (re.compile(r"<\|im_(?:start|end)\|>", re.I), " "),
    (re.compile(r"<\|(?:user|assistant|system)\|>", re.I), " "),
    (re.compile(r"\[/?INST\]|<<SYS>>|<</SYS>>", re.I), " "),
    (re.compile(r"<tool\s+name=\"[^\"]*\">|</tool>|</?chat>", re.I), " "),
    (re.compile(r"(?im)^\s*human\s*:"), "Q:"),
    (re.compile(r"(?im)^\s*assistant\s*:"), "A:"),
    (re.compile(r"(?i)\bhuman\s*:"), "q —"),
    (re.compile(r"(?i)\bassistant\s*:"), "a —"),
]


def sanitize(text: str) -> str:
    for pat, repl in _SANITIZE:
        text = pat.sub(repl, text)
    return text


def chunk_markdown(text: str, source: str) -> list[DocumentInfo]:
    """Split text into heading-bounded chunks tagged with their source."""
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        if line.startswith("#"):
            sections.append((line.lstrip("# ").strip(), []))
        else:
            sections[-1][1].append(line)
    docs = []
    for i, (heading, lines) in enumerate(sections):
        body = "\n".join(lines).strip()
        if not body:
            continue
        prefix = f"[{source}" + (f" — {heading}]" if heading else "]")
        doc_id = hashlib.sha256(f"{source}#{i}".encode()).hexdigest()[:16]
        docs.append(DocumentInfo(id=doc_id, text=sanitize(f"{prefix}\n{heading}\n{body}")[:4000]))
    return docs


def _read_pdf(fp: Path) -> str:
    from pypdf import PdfReader  # lazy: only needed for PDFs

    return "\n".join(page.extract_text() or "" for page in PdfReader(fp).pages)


def _chatgpt_export(data: list) -> list[tuple[str, str]]:
    """conversations.json from a ChatGPT data export -> (source, text) pairs.
    ChatGPT stores each conversation as a node tree under 'mapping'."""
    out = []
    for i, conv in enumerate(data):
        name = conv.get("title") or f"conversation-{i}"
        created = ""
        if conv.get("create_time"):
            from datetime import datetime
            created = datetime.fromtimestamp(conv["create_time"]).strftime("%Y-%m-%d")
        msgs = []
        for node in (conv.get("mapping") or {}).values():
            m = (node or {}).get("message") or {}
            role = ((m.get("author") or {}).get("role") or "")
            parts = ((m.get("content") or {}).get("parts") or [])
            text = "\n".join(p for p in parts if isinstance(p, str)).strip()
            if text and role in ("user", "assistant"):
                msgs.append((m.get("create_time") or 0,
                             "Q" if role == "user" else "A", text))
        msgs.sort()
        lines = [f"# {name}", f"({created})", ""] + [f"{r}: {t}" for _, r, t in msgs]
        text = "\n".join(lines)
        if len(text) > 150:
            out.append((f"chatgpt/{created}-{_slug(name)}", text))
    return out


def _gemini_takeout(data: list) -> list[tuple[str, str]]:
    """MyActivity.json from Google Takeout ('My Activity' -> Gemini Apps)."""
    out = []
    for item in data:
        prompt = (item.get("title") or "").removeprefix("Prompted ").strip()
        when = (item.get("time") or "")[:10]
        if len(prompt) > 30:
            out.append((f"gemini/{when}-{_slug(prompt[:50])}",
                        f"# Gemini prompt ({when})\n\nQ: {prompt}"))
    return out


_ROLE_KEYS = ("role", "sender", "author", "from", "speaker")
_TEXT_KEYS = ("content", "text", "message", "parts", "body", "value")
_LIST_KEYS = ("messages", "chat_messages", "conversation", "history", "chats", "mapping")


def _msg_role(m: dict) -> str:
    for k in _ROLE_KEYS:
        v = m.get(k)
        if isinstance(v, dict):
            v = v.get("role") or v.get("name")
        if isinstance(v, str) and v:
            return v.lower()
    return ""


def _msg_text(m: dict) -> str:
    for k in _TEXT_KEYS:
        v = m.get(k)
        if isinstance(v, dict):
            v = v.get("text") or v.get("parts") or v.get("content")
        if isinstance(v, list):
            v = "\n".join(
                x.get("text", "") if isinstance(x, dict) else str(x) for x in v)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _generic_chat_export(data, vendor: str) -> list[tuple[str, str]]:
    """Universal AI chat-export parser. Walks any JSON structure looking for
    lists of {role, content}-shaped messages — covers DeepSeek, Kimi, Grok,
    Qwen, Z.ai/GLM, Mistral, and most future exports without a custom parser."""
    convs: list[tuple[str, str, list]] = []

    def as_messages(obj):
        if not (isinstance(obj, list) and obj and all(isinstance(m, dict) for m in obj)):
            return None
        out = [(r, t) for m in obj
               if (r := _msg_role(m)) and (t := _msg_text(m))]
        return out if any(r in ("user", "human") for r, _ in out) else None

    def created_of(obj: dict) -> str:
        for k in ("created_at", "create_time", "inserted_at", "time", "date", "timestamp"):
            v = obj.get(k)
            if isinstance(v, (int, float)) and v > 1e9:
                from datetime import datetime
                return datetime.fromtimestamp(v if v < 1e12 else v / 1000).strftime("%Y-%m-%d")
            if isinstance(v, str) and len(v) >= 10:
                return v[:10]
        return ""

    def walk(obj, title=""):
        if isinstance(obj, dict):
            t = obj.get("title") or obj.get("name") or title
            t = t if isinstance(t, str) else title
            for k, v in obj.items():
                if k in _LIST_KEYS:
                    ms = as_messages(list(v.values()) if isinstance(v, dict) else v)
                    if ms:
                        convs.append((t, created_of(obj), ms))
                        continue
                walk(v, t)
        elif isinstance(obj, list):
            ms = as_messages(obj)
            if ms:
                convs.append((title, "", ms))
            else:
                for v in obj:
                    walk(v, title)

    walk(data)
    out = []
    for i, (name, created, msgs) in enumerate(convs):
        name = name or f"conversation-{i}"
        lines = [f"# {name}", f"({created})", ""] + [
            f"{'Q' if r in ('user', 'human') else 'A'}: {t}" for r, t in msgs]
        text = "\n".join(lines)
        if len(text) > 150:
            out.append((f"{vendor}/{created + '-' if created else ''}{_slug(name)}", text))
    return out


def _docx(fp: Path) -> str:
    """Extract text from .docx — stdlib only (it's a zip of XML)."""
    import zipfile
    xml = zipfile.ZipFile(fp).read("word/document.xml").decode("utf-8", "ignore")
    xml = re.sub(r"</w:p>", "\n", xml)
    return re.sub(r"<[^>]+>", "", xml)


def _claude_export(fp: Path) -> list[tuple[str, str]]:
    """conversations.json from a Claude data export -> (source, text) pairs."""
    data = json.loads(fp.read_text(encoding="utf-8"))
    out = []
    for i, conv in enumerate(data):
        name = conv.get("name") or f"conversation-{i}"
        created = (conv.get("created_at") or "")[:10]
        lines = [f"# {name}", f"({created})", ""]
        for msg in conv.get("chat_messages", []):
            content = msg.get("content") or msg.get("text", "")
            if isinstance(content, list):
                content = "\n".join(
                    b.get("text", "") for b in content
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            content = str(content).strip()
            if content:
                role = "Q" if msg.get("sender") == "human" else "A"
                lines.append(f"{role}: {content}")
        text = "\n".join(lines)
        if len(text) > 150:
            slug = re.sub(r"[^\w-]+", "-", name.lower())[:50].strip("-") or "untitled"
            out.append((f"claude/{created}-{slug}", text))
    return out


_YT_RE = re.compile(r"(?:youtube\.com/(?:watch\?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})")


def _slug(text: str) -> str:
    return re.sub(r"[^\w-]+", "-", text.lower())[:60].strip("-") or "untitled"


def _http_get(url: str) -> bytes:
    import ssl
    try:
        import certifi  # bundled with youtube-transcript-api's requests dep
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (moss-brain)"})
    return urllib.request.urlopen(req, timeout=30, context=ctx).read()


def _youtube(video_id: str) -> tuple[str, str]:
    """Full transcript of a YouTube video, titled via oembed."""
    from youtube_transcript_api import YouTubeTranscriptApi  # lazy

    try:  # 1.x API
        snippets = YouTubeTranscriptApi().fetch(video_id)
        text = " ".join(s.text for s in snippets)
    except AttributeError:  # pre-1.0 API
        text = " ".join(s["text"] for s in YouTubeTranscriptApi.get_transcript(video_id))
    try:
        meta = json.loads(_http_get(
            f"https://www.youtube.com/oembed?url=https://youtu.be/{video_id}&format=json"))
        title = meta.get("title", video_id)
    except Exception:
        title = video_id
    return f"youtube/{_slug(title)}", f"# {title}\n(youtube video transcript)\n\n{text}"


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "nav", "footer", "header", "aside", "form", "svg"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip += 1
        self._in_title = tag == "title"

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip and data.strip():
            self.parts.append(data.strip())


def _webpage(url: str) -> tuple[str, str]:
    """Readable text of any web page — stdlib only."""
    parser = _TextExtractor()
    parser.feed(_http_get(url).decode("utf-8", "ignore"))
    title = parser.title.strip() or url
    return f"web/{_slug(title)}", f"# {title}\n({url})\n\n" + "\n".join(parser.parts)


def _fetch_url(url: str) -> tuple[str, str]:
    m = _YT_RE.search(url)
    return _youtube(m.group(1)) if m else _webpage(url)


def collect(items: list) -> list[tuple[str, str]]:
    """Expand files/folders/URLs into (source_name, text) pairs."""
    pairs = []
    files: list[Path] = []
    for p in items:
        s = str(p)
        if s.startswith(("http://", "https://")):
            try:
                pairs.append(_fetch_url(s))
                print(f"  + fetched {s}")
            except Exception as exc:
                print(f"  skip {s}: {exc}")
            continue
        p = Path(s).expanduser()
        files.extend(sorted(p.rglob("*")) if p.is_dir() else [p])
    for fp in files:
        if not fp.is_file() or fp.name.startswith("."):
            continue
        suffix = fp.suffix.lower()
        try:
            if fp.name == "conversations.json":
                data = json.loads(fp.read_text(encoding="utf-8"))
                if data and isinstance(data, list) and "mapping" in data[0]:
                    pairs.extend(_chatgpt_export(data))   # ChatGPT export
                else:
                    pairs.extend(_claude_export(fp))      # Claude export
            elif fp.name == "MyActivity.json":
                pairs.extend(_gemini_takeout(json.loads(fp.read_text(encoding="utf-8"))))
            elif suffix == ".json":
                # any other AI's chat export: DeepSeek, Kimi, Grok, Qwen, GLM...
                found = _generic_chat_export(
                    json.loads(fp.read_text(encoding="utf-8")), vendor=fp.stem)
                if found:
                    pairs.extend(found)
                else:
                    print(f"  skip {fp.name}: no chat messages recognized")
            elif suffix == ".pdf":
                pairs.append((fp.stem, _read_pdf(fp)))
            elif suffix == ".docx":
                pairs.append((fp.stem, _docx(fp)))
            elif suffix in (".html", ".htm"):
                parser = _TextExtractor()
                parser.feed(fp.read_text(encoding="utf-8", errors="ignore"))
                pairs.append((fp.stem, "\n".join(parser.parts)))
            elif suffix in (".md", ".txt", ".rst", ".org", ".csv", ".log", ""):
                pairs.append((fp.stem, fp.read_text(encoding="utf-8", errors="ignore")))
        except Exception as exc:  # skip unreadable files, keep going
            print(f"  skip {fp.name}: {exc}")
    return [(s, t) for s, t in pairs if len(t.strip()) > 80]


async def ingest(session, paths: list) -> tuple[int, int]:
    """Chunk + embed everything locally, then persist. Returns (files, chunks)."""
    from .store import persist

    pairs = collect(paths)
    total_chunks = 0
    for source, text in pairs:
        docs = chunk_markdown(text, source)
        if docs:
            await session.add_docs(docs)
            total_chunks += len(docs)
            print(f"  + {source} ({len(docs)} chunks)")
    if total_chunks:
        print(f"  {await persist(session)}")
    return len(pairs), total_chunks
