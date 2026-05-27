"""Utilities for downloading and formatting job descriptions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from pathlib import PurePosixPath
import re
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


USER_AGENT = (
    "Mozilla/5.0 (compatible; JobAssistAgent/0.1; "
    "+https://github.com/user/job-assist)"
)


class JobDescriptionError(RuntimeError):
    """Raised when a job description cannot be downloaded or parsed."""


@dataclass(frozen=True)
class JobDescription:
    """Normalized job description ready to save."""

    title: str
    source_url: Optional[str]
    body: str
    captured_at: datetime

    def to_markdown(self) -> str:
        """Render the job description with useful provenance metadata."""

        source = self.source_url or "Pasted manually"
        captured = self.captured_at.astimezone(timezone.utc).isoformat()
        return (
            f"# {self.title}\n\n"
            f"- Source: {source}\n"
            f"- Captured: {captured}\n\n"
            "## Job description\n\n"
            f"{self.body.strip()}\n"
        )


class _ReadableHtmlParser(HTMLParser):
    """Extracts visible text from common job-posting HTML."""

    _BLOCK_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
    _IGNORED_TAGS = {"script", "style", "noscript", "svg", "canvas"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._ignored_depth = 0
        self._in_title = False
        self._title_chunks: list[str] = []

    @property
    def text(self) -> str:
        raw_text = " ".join(self._chunks)
        raw_text = unescape(raw_text)
        raw_text = re.sub(r"[ \t\r\f\v]+", " ", raw_text)
        raw_text = re.sub(r" *\n *", "\n", raw_text)
        raw_text = re.sub(r"\n{3,}", "\n\n", raw_text)
        return raw_text.strip()

    @property
    def title(self) -> Optional[str]:
        title = " ".join(chunk.strip() for chunk in self._title_chunks)
        title = re.sub(r"\s+", " ", unescape(title)).strip()
        return title or None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in self._IGNORED_TAGS:
            self._ignored_depth += 1
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in self._BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._IGNORED_TAGS and self._ignored_depth:
            self._ignored_depth -= 1
            return
        if tag == "title":
            self._in_title = False
            return
        if tag in self._BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        if self._in_title:
            self._title_chunks.append(data)
            return
        text = data.strip()
        if text:
            self._chunks.append(text)


def download_page(url: str, timeout: float = 20.0) -> str:
    """Download a page that should contain a job description."""

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise JobDescriptionError("Enter a full http:// or https:// job URL.")

    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, errors="replace")
    except HTTPError as exc:
        raise JobDescriptionError(
            f"Could not download the job page: HTTP {exc.code}."
        ) from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise JobDescriptionError(f"Could not download the job page: {reason}.") from exc


def html_to_text(html: str) -> tuple[str, Optional[str]]:
    """Convert HTML to visible text and return ``(text, title)``."""

    parser = _ReadableHtmlParser()
    parser.feed(html)
    parser.close()
    return parser.text, parser.title


def build_job_description(
    *,
    url: Optional[str] = None,
    pasted_text: Optional[str] = None,
    downloaded_html: Optional[str] = None,
) -> JobDescription:
    """Create a normalized job description from a URL, pasted text, or both."""

    url = url.strip() if url else None
    pasted_text = pasted_text.strip() if pasted_text else None

    if not url and not pasted_text:
        raise JobDescriptionError("Provide a job URL or paste the job description.")

    page_text = ""
    page_title: Optional[str] = None
    if url:
        html = downloaded_html if downloaded_html is not None else download_page(url)
        page_text, page_title = html_to_text(html)

    parts = [part for part in (page_text, pasted_text) if part]
    body = "\n\n".join(parts).strip()
    if not body:
        raise JobDescriptionError("No readable job description text was found.")

    title = _title_from_page(page_title) or _title_from_url(url) or "Job description"
    return JobDescription(
        title=title,
        source_url=url,
        body=body,
        captured_at=datetime.now(timezone.utc),
    )


def make_filename(description: JobDescription) -> str:
    """Build a OneDrive-safe markdown filename for a job description."""

    timestamp = description.captured_at.strftime("%Y%m%d-%H%M%S")
    source = _title_from_url(description.source_url)
    base = " - ".join(part for part in (source, description.title) if part)
    base = base or "job-description"
    safe_base = sanitize_filename(base)
    return f"{timestamp} - {safe_base}.md"


def sanitize_filename(value: str, max_length: int = 120) -> str:
    """Return a filename segment that is safe for OneDrive paths."""

    value = unescape(value)
    value = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", " ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if not value:
        return "job-description"
    return value[:max_length].rstrip(" .")


def _title_from_page(title: Optional[str]) -> Optional[str]:
    if not title:
        return None
    title = re.split(r"\s+[|-]\s+", title, maxsplit=1)[0].strip()
    return title or None


def _title_from_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    parsed = urlparse(url)
    host = parsed.netloc.removeprefix("www.")
    slug = PurePosixPath(parsed.path).name
    slug = re.sub(r"[-_]+", " ", slug).strip()
    if slug:
        return f"{host} {slug}".strip()
    return host or None
