"""Format detection, URL sanitization, HTML PDF link discovery, and anti-stub validation."""

from __future__ import annotations

import html as html_lib
import json
import re
from typing import Any
from urllib.parse import unquote, urljoin

from academic_core.text import (
    clean_abstract,
    clean_text,
    extract_jel_codes,
    merge_semicolon_values,
)
from lxml import etree
from lxml import html as lxml_html

_STUB_PATTERNS = (
    "redirecting",
    "enable javascript",
    "javascript is disabled",
    "please turn javascript on",
    "verify you are human",
    "checking your browser",
    "just a moment",
    "access denied",
    "403 forbidden",
    "purchase pdf",
    "buy this article",
    "get access",
    "subscribe to read",
    "sign in to access",
    "institutional access",
)

_CAPTCHA_MARKERS = (
    "verify you are human",
    "checking your browser",
    "just a moment...",
    "cf-turnstile",
    "challenges.cloudflare.com",
    "g-recaptcha",
    "h-captcha",
    "hcaptcha.com",
    "recaptcha/api",
    "are you a robot",
    "complete the security check",
    "press & hold",
)

_NOISE_URL_TOKENS = (
    "privacy", "terms", "cookie", "copyright", "guide", "manual",
    "mailto:", "twitter.com", "facebook.com",
)
_PDF_HREF_MARKERS = (
    ".pdf?", "/article/download/", "/bitstreams/", "/bitstream/", "directbitstream",
    "/pdf/", "/pdfdirect/", "format=pdf", "delivery.cfm",
)
_PDF_LABEL_MARKERS = (
    "pdf", "baixar texto completo", "download full", "texto completo",
    "download this paper", "open pdf", "view pdf", "baixar pdf",
)
_HTTP_SCHEME_RE = re.compile(r"^https?://", flags=re.IGNORECASE)
_DOUBLE_SCHEME_RE = re.compile(r"^https?://(https?://)", flags=re.IGNORECASE)
_META_REFRESH_URL_RE = re.compile(r"url\s*=\s*['\"]?([^'\";\s>]+)", flags=re.IGNORECASE)
_KW_DELIM_RE = re.compile(r"[;,]")
_XP_META_REFRESH = etree.XPath(
    "//meta[translate(@http-equiv,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='refresh']/@content"
)
_XP_CITATION_PDF = etree.XPath(
    "//meta[translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='citation_pdf_url']/@content"
)
_XP_LINK_PDF = etree.XPath(
    "//link[contains(translate(@type,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'), 'pdf')]/@href"
)
_XP_EMBED_MEDIA = etree.XPath("//iframe/@src | //embed/@src | //object/@data")
_XP_ANCHOR_HREF = etree.XPath("//a[@href]")
_XP_JSONLD = etree.XPath("//script[@type='application/ld+json']/text()")


def _parse_html_bytes(raw_bytes: bytes) -> lxml_html.HtmlElement | None:
    text = raw_bytes.decode("utf-8", errors="replace")
    if not text.strip():
        return None
    try:
        return lxml_html.fromstring(text)
    except (etree.ParserError, ValueError):
        return None


def detect_format(content_type: str | None, url: str | None, raw_bytes: bytes) -> str:
    ct = (content_type or "").lower()
    clean_url = (url or "").lower().split("?", 1)[0]
    head = raw_bytes[:2048].lstrip()

    if raw_bytes.startswith(b"%PDF") or b"%PDF-" in raw_bytes[:1024] or ("application/pdf" in ct and b"%PDF" in raw_bytes[:2048]):
        return "pdf"
    if "application/json" in ct or clean_url.endswith(".json"):
        return "json"
    if "application/xml" in ct or "text/xml" in ct or clean_url.endswith(".xml") or head.startswith(b"<?xml"):
        return "xml"
    if "text/html" in ct or b"<html" in head.lower() or b"<!doctype html" in head.lower():
        return "html"
    if "text/plain" in ct or clean_url.endswith(".txt"):
        return "txt"
    return "binary"


def sanitize_url(raw_url: str, base_url: str) -> str | None:
    if not raw_url:
        return None
    cleaned = html_lib.unescape(raw_url).strip().strip("'\"<> ")
    if not cleaned or cleaned.startswith("#") or cleaned.lower().startswith(("javascript:", "mailto:", "data:")):
        return None
    if cleaned.lower().startswith(("https%3a", "http%3a")):
        cleaned = unquote(cleaned)

    if _HTTP_SCHEME_RE.match(cleaned):
        full = cleaned
    elif cleaned.startswith("//"):
        full = "https:" + cleaned
    else:
        full = urljoin(base_url, cleaned)

    full = _DOUBLE_SCHEME_RE.sub(r"\1", full)
    return full if full.startswith(("http://", "https://")) else None


def extract_meta_refresh_url(raw_bytes: bytes, base_url: str) -> str | None:
    tree = _parse_html_bytes(raw_bytes)
    if tree is None:
        return None
    for content in _XP_META_REFRESH(tree):
        if match := _META_REFRESH_URL_RE.search(content):
            target = sanitize_url(match.group(1), base_url)
            if target and target != base_url:
                return target
    return None


def _extract_jsonld_pdf_urls(tree: lxml_html.HtmlElement) -> list[str]:
    urls: list[str] = []
    for script_txt in _XP_JSONLD(tree):
        if "pdf" not in script_txt.lower():
            continue
        try:
            stack = [json.loads(script_txt)]
        except json.JSONDecodeError:
            continue
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                enc_is_pdf = "pdf" in str(cur.get("encodingFormat", "")).lower()
                for key in ("contentUrl", "url"):
                    val = cur.get(key)
                    if isinstance(val, str) and (".pdf" in val.lower() or enc_is_pdf):
                        urls.append(val)
                stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
            elif isinstance(cur, list):
                stack.extend(cur)
    return urls


def extract_pdf_links(raw_bytes: bytes, base_url: str) -> list[str]:
    tree = _parse_html_bytes(raw_bytes)
    if tree is None:
        return []

    found: list[str] = []

    def _add(raw_u: str | None) -> None:
        full = sanitize_url(raw_u or "", base_url)
        if full and not any(noise in full.lower() for noise in _NOISE_URL_TOKENS):
            found.append(full)

    for url in _XP_CITATION_PDF(tree):
        _add(url)
    for url in _XP_LINK_PDF(tree):
        _add(url)
    for attr_val in _XP_EMBED_MEDIA(tree):
        if any(tok in (attr_val or "").lower() for tok in (".pdf", "/pdf", "bitstream", "/article/download/")):
            _add(attr_val)
    for url in _extract_jsonld_pdf_urls(tree):
        _add(url)
    for anchor in _XP_ANCHOR_HREF(tree):
        href = (anchor.get("href") or "").strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        h_low = href.lower()
        txt = " ".join(anchor.text_content().split()).lower()
        is_pdf_href = (
            h_low.endswith(".pdf")
            or any(m in h_low for m in _PDF_HREF_MARKERS)
            or ("download" in h_low and "pdf" in h_low)
        )
        if is_pdf_href or any(lbl in txt for lbl in _PDF_LABEL_MARKERS):
            _add(href)

    return list(dict.fromkeys(found))


def validate_xml_or_txt(raw_bytes: bytes, fmt: str) -> tuple[bool, str | None]:
    if len(raw_bytes) < 2500:
        return False, f"{fmt.upper()} too small ({len(raw_bytes)} bytes)"
    decoded = raw_bytes.decode("utf-8", errors="replace")
    plain = re.sub(r"<[^>]+>", " ", decoded) if fmt == "xml" else decoded
    words = plain.split()
    if len(words) < 250:
        return False, f"{fmt.upper()} lacks article body ({len(words)} words)"
    if len(words) < 600:
        low = plain.lower()
        for pattern in _STUB_PATTERNS:
            if pattern in low:
                return False, f"{fmt.upper()} paywall/block detected ({pattern})"
    return True, None


def validate_article_html(raw_bytes: bytes, final_url: str | None) -> tuple[bool, str | None]:
    if len(raw_bytes) < 1500:
        return False, "HTML too small (<1.5KB)"
    tree = _parse_html_bytes(raw_bytes)
    if tree is None:
        return False, "Invalid HTML"
    if tree.xpath("//meta[translate(@http-equiv,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')='refresh']"):
        return False, "Meta-refresh redirect page"

    for node in tree.xpath("//script | //style | //noscript | //svg | //nav | //header | //footer"):
        if (parent := node.getparent()) is not None:
            parent.remove(node)

    main_nodes = tree.xpath("//article | //main")
    target = main_nodes[0] if main_nodes else tree
    text = " ".join(target.text_content().split())
    words = text.split()
    if len(words) < 250:
        return False, f"HTML lacks article body ({len(words)} words)"
    if len(words) < 600:
        low = text.lower()
        for pattern in _STUB_PATTERNS:
            if pattern in low:
                return False, f"Paywall/block page detected ({pattern})"
    if (
        final_url
        and any(dom in final_url.lower() for dom in ("linkinghub.elsevier.com", "data.mendeley.com"))
        and len(words) < 800
    ):
        return False, f"Landing page without full text ({len(words)} words)"
    return True, None


def has_captcha_challenge(html_text: str, title: str = "") -> str | None:
    low_title = (title or "").lower()
    if "just a moment" in low_title or "attention required" in low_title:
        return "Anti-bot/CAPTCHA challenge detected in page title"
    low = (html_text or "").lower()
    for marker in _CAPTCHA_MARKERS:
        if marker in low:
            return f"Anti-bot/CAPTCHA challenge detected ({marker})"
    return None


def _meta_contents(tree: lxml_html.HtmlElement, names: tuple[str, ...]) -> list[str]:
    lowered = {n.lower() for n in names}
    values: list[str] = []
    for meta in tree.xpath("//meta[@content]"):
        key = (meta.get("name") or meta.get("property") or "").strip().lower()
        if key in lowered and (val := clean_text(meta.get("content"))):
            values.append(val)
    return values


def _extract_jsonld_metadata(tree: lxml_html.HtmlElement) -> dict[str, Any]:
    out: dict[str, Any] = {"keywords": []}
    for script_txt in _XP_JSONLD(tree):
        try:
            stack: list[Any] = [json.loads(script_txt)]
        except json.JSONDecodeError:
            continue
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if not out.get("description") and isinstance(node.get("description"), str):
                    out["description"] = node["description"]
                if not out.get("isbn") and node.get("isbn"):
                    val = node["isbn"]
                    out["isbn"] = val[0] if isinstance(val, list) and val else str(val)
                if not out.get("issn") and node.get("issn"):
                    val = node["issn"]
                    out["issn"] = val[0] if isinstance(val, list) and val else str(val)
                if not out.get("publisher") and (pub := node.get("publisher")):
                    if isinstance(pub, dict):
                        out["publisher"] = clean_text(pub.get("name"))
                    elif isinstance(pub, str):
                        out["publisher"] = clean_text(pub)
                if kw := node.get("keywords"):
                    if isinstance(kw, list):
                        out["keywords"].extend(str(k) for k in kw)
                    elif isinstance(kw, str):
                        out["keywords"].extend(_KW_DELIM_RE.split(kw))
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                stack.extend(node)
    return out


def extract_html_metadata(raw_bytes: bytes) -> dict[str, str]:
    """Extract bibliographic metadata (abstract, keywords, ISBN/ISSN, publisher, JEL codes) from HTML."""
    tree = _parse_html_bytes(raw_bytes)
    if tree is None:
        return {}

    jsonld = _extract_jsonld_metadata(tree)
    extracted: dict[str, str] = {}

    abstract_candidates = _meta_contents(
        tree,
        ("citation_abstract", "dcterms.abstract", "dc.description", "og:description", "description"),
    )
    if isinstance(jsonld.get("description"), str):
        abstract_candidates.append(jsonld["description"])
    for cand in abstract_candidates:
        if cleaned := clean_abstract(cand):
            extracted["abstract"] = cleaned
            break

    kw_parts: list[str] = []
    for raw_kw in _meta_contents(tree, ("citation_keywords", "dc.subject", "keywords")):
        kw_parts.extend(_KW_DELIM_RE.split(raw_kw))
    kw_parts.extend(jsonld.get("keywords") or [])
    if merged_kw := merge_semicolon_values(None, kw_parts):
        extracted["keywords"] = merged_kw

    if isbns := _meta_contents(tree, ("citation_isbn", "dc.identifier.isbn", "book:isbn")):
        extracted["isbn"] = isbns[0]
    elif jsonld.get("isbn"):
        extracted["isbn"] = clean_text(str(jsonld["isbn"]))

    if issns := _meta_contents(tree, ("citation_issn", "dc.identifier.issn")):
        extracted["issn"] = issns[0]
    elif jsonld.get("issn"):
        extracted["issn"] = clean_text(str(jsonld["issn"]))

    if publishers := _meta_contents(tree, ("citation_publisher", "dc.publisher")):
        extracted["publisher"] = publishers[0]
    elif jsonld.get("publisher"):
        extracted["publisher"] = clean_text(str(jsonld["publisher"]))

    jel_source = " ".join([extracted.get("abstract", ""), *abstract_candidates, extracted.get("keywords", "")])
    if (jel := extract_jel_codes(jel_source)) and (merged_jel := merge_semicolon_values(None, jel)):
        extracted["jel_codes"] = merged_jel

    return {k: v for k, v in extracted.items() if v}
