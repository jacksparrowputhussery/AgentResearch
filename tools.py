"""Retrieval: web search, page fetching and passage selection. No LLM calls here."""
import ipaddress
import re
import socket
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tavily import TavilyClient
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

import config

MAX_PAGE_BYTES = 2_000_000
MAX_REDIRECTS = 3


@dataclass
class Source:
    id: int
    title: str
    url: str
    snippet: str
    evidence: str = ""  # the text the writer actually sees
    fetch_error: str | None = None


@lru_cache(maxsize=1)
def _tavily() -> TavilyClient:
    return TavilyClient(api_key=config.require("TAVILY_API_KEY"))


@retry(
    retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
    stop=stop_after_attempt(3),
    wait=wait_exponential(max=8),
    reraise=True,
)
def web_search(query: str) -> list[Source]:
    results = _tavily().search(query=query, max_results=config.MAX_SOURCES, timeout=20)
    return [
        Source(id=i, title=r["title"], url=r["url"], snippet=r["content"])
        for i, r in enumerate(results["results"], start=1)
    ]


def _check_public(url: str) -> None:
    """Block SSRF: only http(s) URLs whose every resolved address is public."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("unsupported URL")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    for info in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("URL resolves to a non-public address")


def fetch_page(url: str) -> str:
    """Return the page's readable text, or raise. Failures are never returned as content."""
    for _ in range(MAX_REDIRECTS + 1):
        _check_public(url)  # re-checked on every redirect hop
        with requests.get(
            url,
            timeout=8,
            headers={"User-Agent": "Mozilla/5.0"},
            stream=True,
            allow_redirects=False,
        ) as resp:
            if resp.is_redirect:
                url = urljoin(url, resp.headers["Location"])
                continue
            resp.raise_for_status()
            content_type = resp.headers.get("Content-Type", "")
            if "html" not in content_type and "text/plain" not in content_type:
                raise ValueError(f"unsupported content type: {content_type or 'missing'}")
            body = bytearray()
            for chunk in resp.iter_content(65536):
                body += chunk
                if len(body) >= MAX_PAGE_BYTES:
                    break
        soup = BeautifulSoup(bytes(body), "lxml")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form"]):
            tag.decompose()
        text = soup.get_text(separator=" ", strip=True)
        if len(text) < 200:
            raise ValueError("page has almost no readable text")
        return text
    raise ValueError("too many redirects")


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower()) if len(w) > 2}


def select_passages(text: str, query: str) -> str:
    """Keep the passages sharing most words with the query, instead of the first N characters."""
    words, passages, current = text.split(), [], ""
    for word in words:
        if current and len(current) + len(word) + 1 > config.PASSAGE_CHARS:
            passages.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        passages.append(current)
    query_terms = _terms(query)
    ranked = sorted(
        range(len(passages)), key=lambda i: (-len(query_terms & _terms(passages[i])), i)
    )
    keep = sorted(ranked[: config.PASSAGES_PER_SOURCE])  # restore reading order
    return " […] ".join(passages[i] for i in keep)


def add_evidence(source: Source, query: str) -> Source:
    """Fill in source.evidence; falls back to the search snippet if the page can't be read."""
    source.evidence = source.snippet
    try:
        source.evidence += "\n" + select_passages(fetch_page(source.url), query)
    except (requests.RequestException, ValueError, OSError) as exc:
        source.fetch_error = f"{type(exc).__name__}: {exc}"[:200]
    return source
