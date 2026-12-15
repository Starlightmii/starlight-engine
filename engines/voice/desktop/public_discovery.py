"""Narrow keyless Wikipedia discovery. No arbitrary endpoint or credentials."""
from __future__ import annotations

import http.client
from html.parser import HTMLParser
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import quote, urlencode

HOST = "en.wikipedia.org"
SEARCH_PATH = "/w/rest.php/v1/search/page"
MAX_QUERY = 300
MAX_RESULTS = 5
MAX_BODY = 128 * 1024
TIMEOUT_S = 7
USER_AGENT = "StarlightEngineBrowser/1.0 (interactive, read-only MediaWiki discovery)"


@dataclass(frozen=True)
class Result:
    title: str
    url: str
    excerpt: str


class _Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain(value, limit):
    if not isinstance(value, str):
        return ""
    parser = _Plain()
    parser.feed(value[:4000])
    parser.close()
    return " ".join("".join(parser.parts).split())[:limit]


def is_wikipedia_query(query: str) -> bool:
    prefix = query.casefold().partition(":")[0].strip()
    return ":" in query and prefix in ("wiki", "wikipedia")


def parse_results(data: bytes) -> tuple[Result, ...]:
    if len(data) > MAX_BODY:
        raise ValueError("Wikipedia result exceeded the size limit")
    try:
        document = json.loads(data)
        rows = document.get("pages") if isinstance(document, dict) else None
    except (UnicodeError, ValueError):
        raise ValueError("Wikipedia returned invalid search data") from None
    if not isinstance(rows, list):
        raise ValueError("Wikipedia returned invalid search data")
    found, seen = [], set()
    for row in rows[:MAX_RESULTS]:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if (not isinstance(key, str) or not key.strip() or key in (".", "..")
                or len(key) > 255 or ":" in key or any(ord(c) < 32 for c in key)):
            continue
        if key in seen:
            continue
        label = _plain(row.get("title"), 105)
        if not label:
            continue
        url = "https://" + HOST + "/wiki/" + quote(key, safe="")
        excerpt = _plain(row.get("description"), 120) or _plain(row.get("excerpt"), 140)
        seen.add(key)
        found.append(Result(label, url, excerpt))
    return tuple(found)


def _public_ips() -> tuple[str, ...]:
    answers = socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)
    ips = tuple(dict.fromkeys(entry[4][0] for entry in answers))
    if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError("Wikipedia did not resolve to a public address")
    return ips


class _WikipediaConnection(http.client.HTTPSConnection):
    """Use only the DNS-validated public IP and keep real host TLS verification."""
    def __init__(self):
        super().__init__(HOST, 443, timeout=TIMEOUT_S, context=ssl.create_default_context())

    def connect(self):
        # Favor IPv4 on mixed networks where IPv6 may be advertised but not routed.
        ip = min(_public_ips(), key=lambda address: ":" in address)
        raw = socket.create_connection((ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=HOST)
        except Exception:
            raw.close()
            raise


def search_wikipedia(query: str) -> tuple[Result, ...]:
    query = query.strip()
    if not query or len(query) > MAX_QUERY or any(ord(c) < 32 for c in query):
        raise ValueError("Give a public Wikipedia query of 1 to 300 characters")
    conn = _WikipediaConnection()
    try:
        params = urlencode({"q": query, "limit": MAX_RESULTS})
        conn.request("GET", f"{SEARCH_PATH}?{params}", headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": USER_AGENT,
            "Connection": "close",
        })
        response = conn.getresponse()
        if response.status == 429:
            raise ValueError("Wikipedia rate-limited this search. Wait before trying again.")
        if 300 <= response.status < 400:
            raise ValueError("Wikipedia returned a redirect; it was not followed")
        if response.status != 200:
            raise ValueError(f"Wikipedia search returned HTTP {response.status}")
        if response.headers.get_content_type() != "application/json":
            raise ValueError("Wikipedia did not return the search result format")
        return parse_results(response.read(MAX_BODY + 1))
    except (OSError, http.client.HTTPException):
        raise ValueError("Could not reach Wikipedia within the request limits") from None
    finally:
        conn.close()

