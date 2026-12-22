"""Parse Markdown, HTML and PDF files into titled documents made of blocks."""

import io
import re
from collections import Counter
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

import yaml
from bs4 import BeautifulSoup, Tag
from bs4.element import PreformattedString
from markdown_it import MarkdownIt
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.documents import Block, Document, RawDocument


class UnsupportedFile(Exception):
    """The file type is unknown, or the file can't be read."""


def load(raw: RawDocument) -> Document:
    loader = _LOADERS.get(PurePosixPath(raw.source).suffix.lower())
    if loader is None:
        raise UnsupportedFile(f"{raw.source}: use one of {', '.join(sorted(_LOADERS))}")
    title, blocks, last_updated = loader(raw)
    if not blocks:
        # A scanned PDF ends up here, because it holds pictures of text.
        raise UnsupportedFile(f"{raw.source}: no text found")
    return Document(raw.source, title, blocks, raw.url, raw.last_updated or last_updated)


Loaded = tuple[str, list[Block], str | None]

# --- Markdown ---

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Hugo shortcodes, such as {{% alert %}}. A summary or title in one is real text.
_SHORTCODE = re.compile(r"\{\{[<%](.*?)[%>]\}\}", re.DOTALL)
_SHORTCODE_TITLE = re.compile(r'\b(?:summary|title|header)="([^"]+)"')
_HEADING_ID = re.compile(r"\s*\{#[^}]*\}\s*$")
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^()]|\([^()]*\))*\)")
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")


def _load_markdown(raw: RawDocument) -> Loaded:
    text = _decode(raw).replace("\r\n", "\n")
    meta: dict[str, Any] = {}
    if match := _FRONT_MATTER.match(text):
        try:
            parsed = yaml.safe_load(match[1])
        except yaml.YAMLError:
            parsed = None
        meta = parsed if isinstance(parsed, dict) else {}
        text = text[match.end() :]
    text = _SHORTCODE.sub(_shortcode_text, _COMMENT.sub("", text))
    lines = text.split("\n")

    title = str(meta.get("title") or "")
    headings: list[tuple[int, str]] = []
    blocks: list[Block] = []
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    for position, token in enumerate(tokens):
        if token.level != 0 or token.map is None:
            continue
        if token.type == "heading_open":
            heading = _HEADING_ID.sub("", _plain(tokens[position + 1].content))
            level = int(token.tag[1])
            if level == 1 and not title:
                title = heading
                continue
            headings = [*(h for h in headings if h[0] < level), (level, heading)]
            continue
        source = "\n".join(lines[token.map[0] : token.map[1]])
        is_code = token.type in ("fence", "code_block")
        body = source.strip() if is_code else _plain(source)
        if re.search(r"\w", body):
            header = None
            if token.type == "table_open":
                header = "\n".join(body.split("\n")[:2])
            blocks.append(Block(body, tuple(h[1] for h in headings), table_header=header))
    last_updated = meta.get("last_updated") or meta.get("date")
    return title or _title_from_name(raw), blocks, str(last_updated) if last_updated else None


def _shortcode_text(match: re.Match[str]) -> str:
    title = _SHORTCODE_TITLE.search(match[1])
    return f"\n\n{title[1]}\n\n" if title else ""


def _plain(text: str) -> str:
    """Keep Markdown's lists, tables and emphasis; drop link targets and HTML tags."""
    text = _LINK.sub(r"\1", _IMAGE.sub(r"\1", text))
    text = _TAG.sub(" ", text)
    return "\n".join(
        re.sub(r"(?<=\S)[ \t]+", " ", line).rstrip() for line in text.split("\n")
    ).strip()


# --- HTML ---

_BOILERPLATE = (
    "script, style, noscript, template, svg, nav, header, footer, aside, form, button, iframe, "
    "[class*=page-meta]"  # Hugo's "Last modified ... edit this page" footer
)
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_TEXT_BLOCKS = ("p", "ul", "ol", "table", "pre", "blockquote", "dl", "figcaption", "summary")


def _load_html(raw: RawDocument) -> Loaded:
    soup = BeautifulSoup(raw.content, "html.parser")
    last_updated = None
    for name in ("article:modified_time", "last-modified", "date"):
        found = soup.find("meta", attrs={"property": name}) or soup.find("meta", {"name": name})
        if isinstance(found, Tag) and found.get("content"):
            last_updated = str(found["content"])[:10]
            break
    page_title = _inline(soup.title) if soup.title else ""
    for junk in soup.select(_BOILERPLATE):
        junk.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    title = ""
    headings: list[tuple[int, str]] = []
    blocks: list[Block] = []

    def add(text: str, table_header: str | None = None) -> None:
        if re.search(r"\w", text):
            blocks.append(Block(text, tuple(h[1] for h in headings), table_header=table_header))

    def walk(node: Tag) -> None:
        nonlocal title, headings
        loose: list[str] = []  # text that sits directly in a <div>
        for child in node.children:
            if not isinstance(child, Tag):
                if not isinstance(child, PreformattedString):  # comments and the like
                    loose.append(str(child))
                continue
            has_blocks = child.find([*_HEADINGS, *_TEXT_BLOCKS, "div", "section"]) is not None
            if child.name not in (*_HEADINGS, *_TEXT_BLOCKS) and not has_blocks:
                loose.append(f" {child.get_text(' ')} ")
                continue
            add(_squash("".join(loose)))
            loose = []
            if child.name in _HEADINGS:
                level, heading = int(child.name[1]), _inline(child).rstrip("#¶ ")
                if level == 1 and not title:
                    title = heading
                else:
                    headings = [*(h for h in headings if h[0] < level), (level, heading)]
            elif child.name == "table":
                rows = _table_rows(child)
                add("\n".join(rows), rows[0] if len(rows) > 1 else None)
            elif child.name in ("ul", "ol"):
                add("\n".join(_list_lines(child)))
            elif child.name == "pre":
                add(child.get_text().strip())
            elif child.name in _TEXT_BLOCKS:
                add(_inline(child))
            else:
                walk(child)
        add(_squash("".join(loose)))

    if isinstance(root, Tag):
        walk(root)
    return title or page_title or _title_from_name(raw), blocks, last_updated


def _squash(text: str) -> str:
    return re.sub(r"\s+([.,;:!?)])", r"\1", re.sub(r"\s+", " ", text)).strip()


def _inline(tag: Tag) -> str:
    return _squash(tag.get_text(" "))


def _table_rows(table: Tag) -> list[str]:
    rows = ([_inline(cell) for cell in row.find_all(["th", "td"])] for row in table.find_all("tr"))
    return [f"| {' | '.join(row)} |" for row in rows if any(row)]


def _list_lines(items: Tag, depth: int = 0) -> list[str]:
    lines = []
    for item in items.find_all("li", recursive=False):
        nested = [child.extract() for child in item.find_all(["ul", "ol"], recursive=False)]
        lines.append(f"{'  ' * depth}- {_inline(item)}")
        for child in nested:
            lines += _list_lines(child, depth + 1)
    return lines


# --- PDF ---


def _load_pdf(raw: RawDocument) -> Loaded:
    try:
        reader = PdfReader(io.BytesIO(raw.content))
        pages = [(page.extract_text() or "").split("\n") for page in reader.pages]
        meta = reader.metadata
        title = str((meta and meta.title) or "").strip()
        modified = meta.modification_date if meta else None
    # pypdf raises plain Python errors for some damaged files.
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise UnsupportedFile(f"{raw.source}: not a readable PDF") from exc

    repeated = _repeated_lines(pages)
    blocks = []
    for number, lines in enumerate(pages, start=1):
        kept = [line.strip() for line in lines if _line_key(line) not in repeated]
        # A blank line, or a line that ends a sentence, ends a paragraph.
        paragraph: list[str] = []
        for line in [*kept, ""]:
            if line:
                paragraph.append(line)
            if paragraph and (not line or line.endswith((".", ":", ";", "?"))):
                text = re.sub(r"(?<=[a-z])- (?=[a-z])", "", " ".join(paragraph))
                blocks.append(Block(_squash(text), page=number))
                paragraph = []
    blocks = [block for block in blocks if re.search(r"\w", block.text)]
    return title or _title_from_name(raw), blocks, modified.date().isoformat() if modified else None


def _line_key(line: str) -> str:
    return re.sub(r"\d+", "#", line.strip())  # so "Page 1" and "Page 2" match


def _repeated_lines(pages: list[list[str]]) -> set[str]:
    """Running headers and footers: lines at the edge of most pages."""
    if len(pages) < 3:
        return set()
    edges: Counter[str] = Counter()
    for lines in pages:
        filled = [line for line in lines if line.strip()]
        edges.update({_line_key(line) for line in (*filled[:2], *filled[-2:])})
    return {key for key, count in edges.items() if count > len(pages) / 2}


# --- shared ---


def _decode(raw: RawDocument) -> str:
    return raw.content.decode("utf-8-sig", errors="replace")


def _title_from_name(raw: RawDocument) -> str:
    path = PurePosixPath(raw.source)
    name = path.parent.name if path.stem in ("_index", "index") else path.stem
    return re.sub(r"[-_]+", " ", name or path.stem).strip().capitalize()


_LOADERS: dict[str, Callable[[RawDocument], Loaded]] = {
    ".md": _load_markdown,
    ".html": _load_html,
    ".htm": _load_html,
    ".pdf": _load_pdf,
}
