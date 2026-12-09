"""Pure local document text and bibliographic metadata extraction for PDF, HTML, XML, and TXT files."""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from academic_core.text import clean_abstract, clean_text, extract_jel_codes, merge_semicolon_values
from lxml import etree
from lxml import html as lxml_html

logger = logging.getLogger(__name__)

_ABSTRACT_SECTION_RE = re.compile(
    r"(?:^|\n)\s*(?:abstract|resumo)\s*[:\-–]?\s*\n?(.+?)(?=\n\s*(?:keywords?|palavras-chave|jel\b|classifica[çc][ãa]o\s+jel|1\.?\s+introduction|introdu[çc][ãa]o|1\s+introdu|$))",
    flags=re.IGNORECASE | re.DOTALL,
)
_KEYWORDS_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:keywords?|palavras-chave|key\s*words)\s*[:\-–]\s*([^\n]+)",
    flags=re.IGNORECASE,
)
_PAGES_LINE_RE = re.compile(r"^Pages:\s*(\d+)\b", flags=re.IGNORECASE | re.MULTILINE)
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_KW_SPLIT_RE = re.compile(r"[;,.](?=\s|$)|[;,]")
_XP_STRIP_TAGS = etree.XPath("//script | //style | //noscript")


@dataclass(slots=True)
class ExtractedDocumentMetadata:
    """Structured metadata recovered from a locally archived publication body."""

    abstract: str | None = None
    keywords: str | None = None
    jel_codes: str | None = None
    page_count: int | None = None
    word_count: int = 0


def _extract_pdf_via_python(path: Path) -> tuple[str, int | None] | None:
    try:
        import fitz

        with fitz.open(path) as doc:
            pages = len(doc)
            text = "\n".join(page.get_text("text") for page in doc[:10])
        return text, pages
    except ImportError:
        pass

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        pages = len(reader.pages)
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:10])
        return text, pages
    except ImportError:
        return None


def _extract_pdf_via_pdftotext(path: Path) -> tuple[str, int | None]:
    page_count: int | None = None
    try:
        info = subprocess.run(
            ["pdfinfo", str(path)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if info.returncode == 0 and (m := _PAGES_LINE_RE.search(info.stdout)):
            page_count = int(m.group(1))
    except OSError:
        pass

    try:
        res = subprocess.run(
            ["pdftotext", "-f", "1", "-l", "10", str(path), "-"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        return (res.stdout if res.returncode == 0 else ""), page_count
    except OSError as exc:
        logger.debug("pdftotext unavailable for %s: %s", path, exc)
        return "", page_count


def _extract_markup_text(raw_bytes: bytes, *, is_xml: bool) -> str:
    decoded = raw_bytes.decode("utf-8", errors="replace")
    if not decoded.strip():
        return ""
    if is_xml:
        try:
            root = etree.fromstring(raw_bytes)
            return "\n".join(line.strip() for line in "".join(root.itertext()).splitlines() if line.strip())
        except etree.XMLSyntaxError:
            pass
    try:
        tree = lxml_html.fromstring(decoded)
    except (etree.ParserError, ValueError):
        return clean_text(_HTML_TAG_STRIP_RE.sub(" ", decoded))
    for node in _XP_STRIP_TAGS(tree):
        if (parent := node.getparent()) is not None:
            parent.remove(node)
    return "\n".join(line.strip() for line in tree.text_content().splitlines() if line.strip())


def extract_text_from_file(path: Path, detected_format: str | None = None) -> tuple[str, int | None]:
    """Extract readable plain text and optional page count from PDF, HTML, XML, or TXT files."""
    if not path.exists() or not path.is_file():
        return "", None
    fmt = (detected_format or path.suffix.lstrip(".")).strip().lower()
    if fmt == "pdf":
        if py_res := _extract_pdf_via_python(path):
            return py_res
        return _extract_pdf_via_pdftotext(path)

    raw_bytes = path.read_bytes()
    if fmt in ("html", "htm"):
        return _extract_markup_text(raw_bytes, is_xml=False), None
    if fmt == "xml":
        return _extract_markup_text(raw_bytes, is_xml=True), None
    return raw_bytes.decode("utf-8", errors="replace"), None


def extract_document_metadata(text: str, page_count: int | None = None) -> ExtractedDocumentMetadata:
    """Extract abstract/resumo, keywords, JEL codes, and word count from extracted document text."""
    if not text or not text.strip():
        return ExtractedDocumentMetadata(page_count=page_count, word_count=0)

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    word_count = len(normalized.split())
    head = normalized[:20000]

    abstract_val: str | None = None
    if m_abs := _ABSTRACT_SECTION_RE.search(head):
        cand = clean_abstract(m_abs.group(1))
        if cand and 40 <= len(cand) <= 3000:
            abstract_val = cand

    keywords_val: str | None = None
    if m_kw := _KEYWORDS_LINE_RE.search(head):
        parts = _KW_SPLIT_RE.split(m_kw.group(1))
        keywords_val = merge_semicolon_values(None, [p for p in parts if len(clean_text(p)) >= 2])

    jel_val = merge_semicolon_values(None, extract_jel_codes(head))
    return ExtractedDocumentMetadata(
        abstract=abstract_val,
        keywords=keywords_val,
        jel_codes=jel_val,
        page_count=page_count,
        word_count=word_count,
    )
