"""Zero-dependency YAML frontmatter parser that preserves the Markdown body verbatim."""

from __future__ import annotations

import re
from typing import Any


def _strip_bom(text: str) -> str:
    return text[1:] if text.startswith("\ufeff") else text


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        inner = value[1:-1]
        if value[0] == '"':
            return (
                inner.replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\\t", "\t")
                .replace("\\\\", "\\")
            )
        return inner.replace("''", "'")
    return value


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    lower = val.lower()
    if lower in ("true", "yes"):
        return True
    if lower in ("false", "no"):
        return False
    if lower in ("null", "~"):
        return None
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_inline_list(inner)]
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return _unquote(val)
    if re.fullmatch(r"-?\d+", val):
        try:
            return int(val)
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            pass
    return val


def _split_inline_list(text: str) -> list[str]:
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in text:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
            buf.append(ch)
        elif ch == ",":
            item = "".join(buf).strip()
            if item:
                items.append(item)
            buf.clear()
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _strip_inline_comment(line: str) -> str:
    quote: str | None = None
    for idx, ch in enumerate(line):
        if quote is not None:
            if ch == quote and (idx == 0 or line[idx - 1] != "\\"):
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx].rstrip()
    return line


def _parse_yaml_mapping(yaml_text: str) -> dict[str, Any]:
    """Parse a lightweight subset of YAML used in SKILL.md frontmatter."""
    lines = yaml_text.splitlines()
    root: dict[str, Any] = {}
    stack: list[tuple[int, Any]] = [(-1, root)]
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        i += 1
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        cleaned = _strip_inline_comment(raw_line).rstrip()
        content = cleaned.strip()
        if not content:
            continue

        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        container = stack[-1][1]

        if content.startswith("- "):
            item_raw = content[2:].strip()
            if isinstance(container, list):
                container.append(_parse_scalar(item_raw))
            continue

        if ":" not in content:
            continue
        key_raw, val_raw = content.split(":", 1)
        key = _unquote(key_raw.strip())
        val_part = val_raw.strip()

        if val_part in ("|", "|-", ">", ">-"):
            block_lines: list[str] = []
            block_indent: int | None = None
            while i < len(lines):
                nxt = lines[i]
                if not nxt.strip():
                    block_lines.append("")
                    i += 1
                    continue
                nxt_indent = len(nxt) - len(nxt.lstrip(" "))
                if nxt_indent <= indent:
                    break
                if block_indent is None:
                    block_indent = nxt_indent
                block_lines.append(nxt[block_indent:] if len(nxt) >= block_indent else nxt.lstrip(" "))
                i += 1
            while block_lines and block_lines[-1] == "":
                block_lines.pop()
            text = " ".join(line.strip() for line in block_lines) if val_part.startswith(">") else "\n".join(block_lines)
            if isinstance(container, dict):
                container[key] = text
            continue

        if not val_part:
            # Look ahead to decide whether nested block is a list or mapping.
            nested: Any = {}
            j = i
            while j < len(lines) and (not lines[j].strip() or lines[j].strip().startswith("#")):
                j += 1
            if j < len(lines):
                nxt_indent = len(lines[j]) - len(lines[j].lstrip(" "))
                if nxt_indent > indent and lines[j].lstrip(" ").startswith("- "):
                    nested = []
            if isinstance(container, dict):
                container[key] = nested
            stack.append((indent, nested))
            continue

        if isinstance(container, dict):
            container[key] = _parse_scalar(val_part)
    return root


def parse_frontmatter(content: str) -> tuple[dict[str, Any], str, bool]:
    """Split *content* into ``(frontmatter_dict, verbatim_body, has_frontmatter)``.

    Mirrors Prime Agent's frontmatter extraction rules:
    - Leading UTF-8 BOM is stripped before checking the opening ``---`` line.
    - An empty frontmatter block (``---\\n---``) or non-exact opening fence (``---x``)
      is treated as no frontmatter, preserving the full text as the body.
    - The body slice after the closing delimiter is returned verbatim without stripping
      internal formatting.
    """
    no_bom = _strip_bom(content or "")
    normalized = no_bom.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return {}, no_bom, False
    close_idx = normalized.find("\n---", 3)
    if close_idx == -1:
        return {}, no_bom, False
    yaml_block = normalized[4:close_idx]
    if not yaml_block.strip():
        return {}, no_bom, False
    after_fence = close_idx + 4
    if after_fence < len(normalized):
        # Require end-of-line (or EOF) after closing ---
        next_ch = normalized[after_fence]
        if next_ch not in ("\n", " ", "\t"):
            return {}, no_bom, False
        if next_ch != "\n":
            nl = normalized.find("\n", after_fence)
            if nl == -1:
                after_fence = len(normalized)
            elif normalized[after_fence:nl].strip():
                return {}, no_bom, False
            else:
                after_fence = nl + 1
        else:
            after_fence += 1
    body = normalized[after_fence:]
    parsed = _parse_yaml_mapping(yaml_block)
    return parsed, body, True


def render_frontmatter(frontmatter: dict[str, Any], body: str) -> str:
    """Render clean YAML frontmatter followed by *body* verbatim."""
    lines = ["---"]
    for key, value in frontmatter.items():
        if value is None:
            continue
        if isinstance(value, bool):
            lines.append(f"{key}: {'true' if value else 'false'}")
        elif isinstance(value, (int, float)):
            lines.append(f"{key}: {value}")
        elif isinstance(value, list):
            rendered = ", ".join(str(item) for item in value)
            lines.append(f"{key}: [{rendered}]")
        else:
            text = str(value).replace("\n", " ").strip()
            escaped = text.replace('"', '\\"')
            lines.append(f'{key}: "{escaped}"')
    lines.append("---")
    if body:
        return "\n".join(lines) + "\n" + body.lstrip("\n")
    return "\n".join(lines) + "\n"
