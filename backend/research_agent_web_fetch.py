"""Credential-free public discovery transport. Each resolved address is pinned to its TLS request."""

from dataclasses import dataclass
from ipaddress import ip_address, ip_network
import re
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl, unquote, urlsplit
from urllib.robotparser import RobotFileParser

import urllib3

from .news_content import _public_ip, article_url

AGENT = "Richman/1.0 (public data research)"
MAX_DOCUMENT = 2_500_000
MAX_INDEX = 8_000_000
_NAT = (ip_network("64:ff9b::/96"), ip_network("64:ff9b:1::/48"), ip_network("2002::/16"))


class Blocked(ValueError):
    pass


@dataclass(frozen=True)
class Document:
    mime: str
    body: bytes


def public_url(raw: str) -> str:
    if (not isinstance(raw, str) or len(raw) > 1024 or not raw.startswith("https://")
            or "#" in raw or "\\" in raw or any(ord(c) < 33 for c in raw)):
        raise Blocked("invalid_url")
    url = article_url(raw)
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,24}", host)
            or parts.netloc != host or host.endswith((".onion", ".test", ".invalid", ".example"))
            or host.split(".")[0] in ("localhost", "metadata") or len(url) > 1024):
        raise Blocked("invalid_host")
    path = unquote(parts.path)
    if (path.startswith("//") or "\\" in path or any(ord(c) < 32 for c in path)
            or re.search(r"/(?:logout|delete|unsubscribe|signout|login|oauth|admin)(?:/|$)", path, re.I)):
        raise Blocked("unsafe_path")
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if (re.search(r"token|signature|secret|passw|session|auth|api.?key|redirect|callback|^url$|^key$", key, re.I)
                or "://" in value):
            raise Blocked("unsafe_query")
    return url


def request(url, deadline, *, limit=MAX_DOCUMENT, brave_key=None):
    parts = urlsplit(public_url(url))
    host = parts.hostname
    address = _public_ip(host)
    ip = ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved or any(ip in net for net in _NAT):
        raise Blocked("nonpublic")
    headers = {"Host": host, "User-Agent": AGENT, "Accept-Encoding": "identity"}
    if brave_key:
        if host != "api.search.brave.com" or parts.path != "/res/v1/web/search":
            raise Blocked("wrong_service")
        headers["X-Subscription-Token"] = brave_key
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    with urllib3.HTTPSConnectionPool(address, port=443, server_hostname=host, assert_hostname=host,
                                     timeout=urllib3.Timeout(total=min(7, remaining), connect=3, read=4)) as pool:
        with pool.urlopen("GET", path, headers=headers, redirect=False, retries=False,
                          preload_content=False, decode_content=False) as response:
            if response.status == 404 and path == "/robots.txt":
                return Document("text/plain", b"")
            if response.status in (401, 403, 429):
                raise Blocked("access_denied")
            if response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("unavailable")
            mime = response.headers.get("Content-Type", "").lower().split(";")[0].strip()
            if mime not in {"text/plain", "text/html", "application/xhtml+xml", "text/csv", "application/csv",
                            "application/json", "application/ld+json", "application/xml", "text/xml"}:
                raise ValueError("unsupported_content")
            body = bytearray()
            for chunk in response.stream(32768, decode_content=False):
                if monotonic() >= deadline:
                    raise TimeoutError
                if len(body) + len(chunk) > limit:
                    raise ValueError("oversize")
                body.extend(chunk)
            return Document(mime, bytes(body))


class WebReader:
    def __init__(self, fetch=request):
        self.fetch = fetch
        self._lock = Lock()
        self._policies = {}
        self._blocked = {}
        self._next = {}

    def read(self, url, deadline, *, index=False, brave_key=None):
        url = public_url(url)
        host = urlsplit(url).hostname
        if host in ("sec.gov", "www.sec.gov", "data.sec.gov", "bls.gov") or host.endswith(".bls.gov"):
            # Leave contact requirements and access restrictions to the configured adapters.
            raise Blocked("reserved_provider")
        with self._lock:
            if monotonic() < self._blocked.get(host, 0):
                raise Blocked("cooldown")
            if not brave_key:
                expiry, rules = self._policies.get(host, (0, None))
                if monotonic() >= expiry:
                    policy = self.fetch(f"https://{host}/robots.txt", deadline, limit=256000)
                    rules = RobotFileParser()
                    rules.parse(policy.body.decode("utf-8-sig", "replace").splitlines())
                    if len(self._policies) >= 512:
                        self._policies.clear()
                    self._policies[host] = (monotonic() + 3600, rules)
                if not rules.can_fetch(AGENT, url):
                    raise Blocked("robots")
                if self._next.get(host, 0) > monotonic():
                    raise Blocked("politeness")
                self._next[host] = monotonic() + (rules.crawl_delay(AGENT) or 0)
        try:
            return self.fetch(url, deadline, limit=MAX_INDEX if index else MAX_DOCUMENT, brave_key=brave_key)
        except Blocked:
            with self._lock:
                self._blocked[host] = monotonic() + 3600
            raise
