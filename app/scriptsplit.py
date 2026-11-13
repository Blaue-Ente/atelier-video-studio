from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

_H1 = re.compile(r"^#\s+(.+)$")
_HEADING = re.compile(r"^(#{2,6})\s+(.+)$")
_HR = re.compile(r"^-{3,}\s*$")
_SCENE_LABEL = re.compile(r"^(scene|сцена)\s*[:.\-]\s*(.+)$", re.I)


@dataclass
class ScriptScene:
    id: str
    title: str
    text: str
    shot_prompt: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def split_script(text: str) -> list[ScriptScene]:
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    chunks = _split_blocks(raw)
    scenes: list[ScriptScene] = []
    for title, body in chunks:
        body = _clean_body(body)
        if not body or _is_preamble(title, body):
            continue
        index = len(scenes) + 1
        scene_id = f"s{index:02d}"
        heading = title.strip() or f"Scene {index}"
        scenes.append(ScriptScene(id=scene_id, title=heading, text=body, shot_prompt=_default_shot(heading, body)))
    if not scenes:
        leftover = _strip_document_title(raw)
        if leftover:
            scenes.append(
                ScriptScene(id="s01", title="Scene 1", text=leftover, shot_prompt=_default_shot("Scene 1", leftover))
            )
    return scenes


def _split_blocks(text: str) -> list[tuple[str, str]]:
    lines = text.split("\n")
    blocks: list[tuple[str, str]] = []
    title = ""
    buf: list[str] = []

    def flush() -> None:
        nonlocal title, buf
        body = "\n".join(buf).strip()
        if body or title:
            blocks.append((title, body))
        title = ""
        buf = []

    for line in lines:
        h1 = _H1.match(line)
        heading = _HEADING.match(line)
        labeled = _SCENE_LABEL.match(line.strip())
        if h1:
            # Document title — never a scene. Preamble under it is flushed untitled.
            flush()
            continue
        if heading:
            flush()
            title = heading.group(2).strip()
            continue
        if labeled:
            flush()
            title = labeled.group(2).strip()
            continue
        if _HR.match(line.strip()):
            flush()
            continue
        buf.append(line)
    flush()
    if len(blocks) == 1 and not blocks[0][0]:
        if _is_preamble("", blocks[0][1]):
            return []
        return _paragraph_blocks(blocks[0][1])
    return blocks


def _paragraph_blocks(text: str) -> list[tuple[str, str]]:
    parts = re.split(r"\n\s*\n+", text.strip())
    merged: list[str] = []
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        if merged and (len(chunk) < 24 or len(chunk.split()) < 4):
            merged[-1] = merged[-1] + "\n\n" + chunk
        else:
            merged.append(chunk)
    return [(f"Scene {i}", body) for i, body in enumerate(merged, start=1)]


def _is_preamble(title: str, body: str) -> bool:
    """Drop untitled front matter such as 'Character: EJ Bailey' under a # title."""
    if title.strip():
        return False
    text = (body or "").strip()
    if not text:
        return True
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(text.split()) <= 16 and lines and all(":" in ln and len(ln.split()) <= 10 for ln in lines):
        return True
    return False


def _strip_document_title(text: str) -> str:
    lines = (text or "").split("\n")
    out: list[str] = []
    skipped_h1 = False
    for line in lines:
        if not skipped_h1 and _H1.match(line):
            skipped_h1 = True
            continue
        out.append(line)
    body = "\n".join(out).strip()
    if _is_preamble("", body):
        return ""
    return body


def _clean_body(body: str) -> str:
    lines = [line.rstrip() for line in body.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).strip()


def _default_shot(title: str, body: str) -> str:
    snippet = " ".join(body.split())[:180]
    return f"{title}: {snippet}".strip()


def chunk_text_for_cpu(text: str, max_words: int | None = None) -> list[str]:
    """Split a scene into CPU-sized pieces so a 10–12 min episode never hits the engine as one blob."""
    from app.tts.defaults import CPU_CHUNK_MAX_WORDS

    body = (text or "").strip()
    limit = max(20, int(max_words or CPU_CHUNK_MAX_WORDS))
    if not body:
        return []
    if len(body.split()) <= limit:
        return [body]
    sentences = re.split(r"(?<=[.!?…])\s+", body)
    chunks: list[str] = []
    buf: list[str] = []
    count = 0
    for sentence in sentences:
        words = sentence.split()
        if not words:
            continue
        if count + len(words) > limit and buf:
            chunks.append(" ".join(buf))
            buf = []
            count = 0
        buf.append(sentence)
        count += len(words)
    if buf:
        chunks.append(" ".join(buf))
    return chunks or [body]


def scenes_from_dicts(items: list[dict]) -> list[ScriptScene]:
    out = []
    for index, item in enumerate(items or [], start=1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        out.append(
            ScriptScene(
                id=str(item.get("id") or f"s{index:02d}"),
                title=str(item.get("title") or f"Scene {index}"),
                text=text,
                shot_prompt=str(item.get("shot_prompt") or _default_shot(str(item.get("title") or ""), text)),
            )
        )
    return out
