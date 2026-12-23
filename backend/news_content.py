"""Plain text extraction and bounded downloads for the private article archive."""
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from ipaddress import IPv4Address, ip_address, ip_network
import json
import os
from pathlib import Path
import re
import socket
import stat
import sys
from time import monotonic
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx
import urllib3


@dataclass(frozen=True)
class Content:
    body: str = ""
    summary: str = ""
    author: str = ""


@dataclass(frozen=True)
class Story:
    url: str
    title: str
    publisher: str
    source: str
    published: datetime
    instruments: tuple[str, ...] = ()
    content: Content = Content()
    nature: str = "report"


def normalized(text: str) -> str:
    clean = re.sub(r"[\x00-\x09\x0b-\x1f\u202a-\u202e\u2066-\u2069]", " ", text)
    return "\n".join(line for part in clean.split("\n") if (line := " ".join(part.split())))


class ArticleHTML(HTMLParser):
    """Prefer structured article bodies, then semantic containers, then paragraphs."""
    hidden = {"nav", "aside", "footer", "form", "script", "style", "template", "noscript", "svg", "iframe"}
    blocks = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section", "article", "main"}

    def __init__(self, html):
        super().__init__()
        self.skip = None
        self.active = set()
        self.text = {key: [] for key in ("article", "main", "p", "all")}
        self.structured = []
        self.author = self.summary = ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        tag = tag.split(":")[-1]
        if self.skip:
            return
        meta = dict(attrs)
        if tag in self.hidden:
            self.skip = "json" if tag == "script" and meta.get("type") == "application/ld+json" else tag
        elif tag == "meta":
            name = (meta.get("name") or meta.get("property") or "").lower()
            if name in ("author", "article:author"):
                self.author = meta.get("content") or ""
            if name in ("description", "og:description"):
                self.summary = meta.get("content") or ""
        elif tag in ("th", "td"):
            self.handle_data(" ")
        elif tag in self.blocks:
            if tag in self.text:
                self.active.add(tag)
            self.handle_data("\n")

    def handle_endtag(self, tag):
        tag = tag.split(":")[-1]
        if self.skip:
            if tag == self.skip or (tag == "script" and self.skip == "json"):
                self.skip = None
        elif tag in self.blocks:
            self.handle_data("\n")
            self.active.discard(tag)

    def handle_data(self, data):
        if self.skip == "json":
            try:
                raw = json.loads(data)
            except (ValueError, RecursionError):
                return
            nodes = raw if isinstance(raw, list) else [raw]
            for node in nodes:
                if isinstance(node, dict):
                    if isinstance(node.get("@graph"), list):
                        nodes.extend(node["@graph"])
                    if isinstance(node.get("articleBody"), str):
                        self.structured.append(normalized(node["articleBody"]))
        elif not self.skip:
            self.text["all"].append(data)
            for key in self.active:
                self.text[key].append(data)

    def content(self) -> Content:
        options = [normalized("".join(self.text[key])) for key in ("article", "main", "p")]
        body = next((body for body in options if len(body) >= 40), "")
        body = max([body, *self.structured], key=len)
        if len(body) < 40:
            raise ValueError("no_body")
        return Content(body, normalized(self.summary)[:2000], normalized(self.author)[:200])


def inline_markup(text: str) -> str:
    # Some feeds escape the entire CDATA wrapper a second time.
    text = text.strip()
    return text[9:-3] if text.startswith("<![CDATA[") and text.endswith("]]>") else text


def feed_content(entry, atom: bool) -> Content:
    def field(node):
        if node is None or node.get("src") or node.get("url") or node.get("href"):
            return ""
        kind = node.get("type", "text").split(";", 1)[0].strip().lower()
        if kind not in ("text", "html", "xhtml", "text/plain", "text/html", "application/xhtml+xml"):
            return ""
        if atom and not len(node) and kind in ("text", "text/plain"):
            return normalized(node.text or "")
        try:
            markup = ET.tostring(node, encoding="unicode", method="html") if len(node) else inline_markup(node.text or "")
            return normalized("".join(ArticleHTML(markup).text["all"]))
        except (AssertionError, ValueError, RecursionError):
            return ""

    author = entry.findtext("{*}author/{*}name") or entry.findtext("{*}creator") or entry.findtext("{*}author")
    # A media:content attachment can precede an embedded RSS article, notably
    # in NVIDIA's press feed. Only use text carried by the entry itself.
    body = field(entry.find("{*}encoded")) if not atom else ""
    if not body:
        body = field(entry.find("{http://www.w3.org/2005/Atom}content")) or field(entry.find("content"))
    summary = field(entry.find("{*}summary" if atom else "{*}description"))
    return Content(body, summary, normalized(author or "")[:200])


def article_url(value: str) -> str:
    from .research_sources import _source_url
    url = _source_url(value, original=True)
    if url.port not in (None, 443 if url.scheme == "https" else 80):
        raise ValueError("invalid_url")
    return str(url).split("#")[0]


_VIRTUAL_DNS = ip_network("198.18.0.0/15")


def _verge_socket() -> str | None:
    """Use only the current macOS user's private Clash Verge service socket."""
    if sys.platform != "darwin":
        return None
    uid = os.getuid()
    path = Path(f"/var/run/clash-verge-service/users/{uid}/verge-mihomo.sock")
    info = path.lstat()
    if stat.S_ISSOCK(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077:
        return str(path)
    return None


def _verge_ipv4(host: str) -> list[IPv4Address]:
    """Ask the local DNS resolver for A records, never proxy the article itself."""
    try:
        path = _verge_socket()
        if not path:
            return []
        with httpx.Client(transport=httpx.HTTPTransport(uds=path), trust_env=False, timeout=2) as client:
            reply = client.get("http://localhost/dns/query", params={"name": host, "type": "A"})
            data = reply.raise_for_status().json()
        if not isinstance(data, dict) or data.get("Status") != 0 or data.get("TC"):
            return []
        records = []
        for answer in data["Answer"]:
            if answer["type"] == 5:  # CNAME
                continue
            if answer["type"] != 1 or not isinstance(answer["data"], str):
                return []
            records.append(IPv4Address(answer["data"]))
        return records
    except (OSError, httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
        return []


def _public_ip(host: str) -> str:
    addresses = [ip_address(result[4][0]) for result in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
    if addresses and all(ip in _VIRTUAL_DNS for ip in addresses):
        # Never dial a fake IP. Apply the same checks to every replacement address.
        addresses = _verge_ipv4(host)
        if not addresses or all(ip in _VIRTUAL_DNS for ip in addresses):
            raise ValueError("virtual_dns")
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                            or ip.is_link_local or ip.is_unspecified for ip in addresses):
        raise ValueError("blocked_host")
    # Prefer IPv4 when dual-stack DNS is available on an IPv4-only installation.
    return str(min(addresses, key=lambda ip: ip.version))


def check_news_host(host: str):
    """DNS only. Never reuse the answer for a download or reveal an IP to the UI."""
    try:
        _public_ip(host)
    except ValueError as error:
        return str(error) if str(error) in {"virtual_dns", "blocked_host"} else "unavailable"
    except OSError:
        return "unavailable"
    return "public"


def download(url: str, reserve, sec_agent: str = "") -> Content:
    deadline = monotonic() + 18
    for _ in range(4):
        parts = urlsplit(article_url(url))
        host = parts.hostname
        agent = "Richman/1.0 (news archive)"
        if host in ("sec.gov", "www.sec.gov"):
            if not sec_agent:
                raise ValueError("sec_contact")
            agent = sec_agent
        # Pin a validated address while verifying TLS and sending Host for the original name.
        address = _public_ip(host)
        if monotonic() >= deadline:
            raise TimeoutError
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        if path.startswith("//"):
            raise ValueError("invalid_url")
        with urllib3.HTTPSConnectionPool(address, port=443, server_hostname=host, assert_hostname=host,
                                         timeout=urllib3.Timeout(connect=3, read=4)) as pool:
            reserve()
            with pool.urlopen("GET", path, headers={"Host": host, "User-Agent": agent,
                              "Accept-Encoding": "identity", "Accept": "text/html,application/xhtml+xml,text/plain"},
                              redirect=False, retries=False, preload_content=False, decode_content=False) as response:
                if response.status in (301, 302, 303, 307, 308) and (location := response.headers.get("Location")):
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    raise ValueError(f"http_{response.status}")
                mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if (mime not in ("text/html", "application/xhtml+xml", "text/plain")
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise ValueError("format")
                data = bytearray()
                for chunk in response.stream(65536, decode_content=False):
                    data.extend(chunk)
                    if len(data) > 4_000_000:
                        raise ValueError("too_large")
                    if monotonic() >= deadline:
                        raise TimeoutError
                charset = response.headers.get("Content-Type", "").lower()
                encoding = "gb18030" if re.search("gbk|gb2312|gb18030", charset) else "utf-8"
                text = data.decode(encoding, errors="replace")
                if mime == "text/plain":
                    body = normalized(text)
                    if len(body) < 40:
                        raise ValueError("no_body")
                    return Content(body)
                return ArticleHTML(text).content()
    raise ValueError("redirect_limit")


# Bound only around a live provider call. A worker thread or another request cannot
# accidentally write an article to a different research database.
pending_stories: ContextVar[list[Story] | None] = ContextVar("pending_stories", default=None)


def capture_market(news, source, instrument, summary="", author=""):
    pending = pending_stories.get()
    if pending is None or source == "demo":
        return
    if isinstance(author, list):
        author = ", ".join(a for a in author if isinstance(a, str))
    pending.append(Story(str(news.url), news.title, news.publisher, source, news.publishedAt, (instrument,),
                         Content(summary=summary if isinstance(summary, str) else "",
                                 author=author if isinstance(author, str) else "")))
