"""Read a current public chart without a visible browser or credentials."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import re
import socket
import ssl
from zoneinfo import ZoneInfo

HOST = "soundcharts.com"
PATH = "/en/charts/youtube/india"
URL = "https://" + HOST + PATH
CAP = 350 * 1024


@dataclass(frozen=True)
class Track:
    rank: int
    title: str
    artist: str


class ChartHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.script = self.subtitle = False
        self.scripts = []
        self.week = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script" and a.get("type") == "application/ld+json":
            self.script = True
        if tag == "p" and "chart-page__subtitle" in a.get("class", "").split():
            self.subtitle = True

    def handle_data(self, data):
        if self.script:
            self.scripts.append(data)
        if self.subtitle:
            self.week.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = False
        if tag == "p":
            self.subtitle = False


def _label(value):
    if not isinstance(value, str):
        return ""
    return " ".join(re.sub(r"[<>\x00-\x1f]", " ", value[:500]).split())[:120]


def parse_chart(body, today):
    if len(body) > CAP:
        raise ValueError("Chart response exceeded the size limit.")
    html = ChartHTML()
    html.feed(body.decode("utf-8", errors="strict"))
    html.close()
    match = re.search(r"Week of ([A-Za-z]+ \d{1,2}, \d{4})", " ".join(html.week))
    if not match:
        raise ValueError("The chart did not include a week date.")
    week = datetime.strptime(match[1], "%B %d, %Y").date()
    if not 0 <= (today - week).days <= 14:
        raise ValueError("The public chart is not current.")
    for doc in html.scripts:
        try:
            block = json.loads(doc)
        except ValueError:
            continue
        if not isinstance(block, dict) or block.get("@type") != "ItemList" or block.get("url") != URL:
            continue
        entries = block.get("itemListElement")
        if not isinstance(entries, list):
            continue
        tracks = {}
        for row in entries[:25]:
            if not isinstance(row, dict):
                continue
            rank = row.get("position")
            item = row.get("item")
            if type(rank) is not int or not 1<=rank<=25 or not isinstance(item,dict) or item.get("@type")!="MusicRecording":
                continue
            by = item.get("byArtist")
            title, artist = _label(item.get("name")), _label(by.get("name")) if isinstance(by,dict) else ""
            if title and artist:
                tracks.setdefault(rank,Track(rank,title,artist))
        if len(tracks)>=3:
            return week, tuple(tracks[k] for k in sorted(tracks))
    raise ValueError("The page did not expose enough structured chart entries.")


class _PublicConnection(http.client.HTTPSConnection):
    def __init__(self):
        super().__init__(HOST, 443, timeout=8, context=ssl.create_default_context())

    def connect(self):
        answers = socket.getaddrinfo(HOST,443,type=socket.SOCK_STREAM)
        addresses = tuple(dict.fromkeys(a[4][0] for a in answers))
        if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise ValueError("Chart host did not resolve to public addresses.")
        target = min(addresses,key=lambda addr: ":" in addr)
        sock = socket.create_connection((target,443),timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock,server_hostname=HOST)
        except Exception:
            sock.close()
            raise


def fetch_chart():
    conn = _PublicConnection()
    try:
        conn.request("GET",PATH,headers={"User-Agent":"StarlightEngineBrowser/1.0","Accept":"text/html",
                                       "Accept-Encoding":"identity","Connection":"close"})
        response = conn.getresponse()
        if response.status!=200 or response.headers.get_content_type()!="text/html":
            raise ValueError(f"Public chart could not be read (HTTP {response.status}).")
        return parse_chart(response.read(CAP+1),datetime.now(ZoneInfo("Asia/Kolkata")).date())
    except (OSError,http.client.HTTPException,UnicodeError):
        raise ValueError("Could not fetch the current public music chart.") from None
    finally:
        conn.close()


def model_rank(content, tracks):
    match = re.fullmatch(r"\s*(?:RANK\s*=\s*)?([1-9]\d?)\s*",content,re.I)
    if match:
        rank=int(match[1])
    else:
        try:
            answer=json.loads(content)
            rank=answer.get("rank") if isinstance(answer,dict) and set(answer)=={"rank"} else None
        except ValueError:
            rank=None
    if type(rank) is not int:
        return None
    return next((t for t in tracks if t.rank==rank),None)

_NON_HINDI=re.compile(r"(?i)(?:\b(?:magahi|maghi|bhojpuri|maithili|haryanvi|punjabi|tamil|telugu|kannada|malayalam|marathi|bengali|assamese|gujarati|odia)\b|मगही|मगहि|भोजपुरी|मैथिली|हरियाणवी|पंजाबी)")

def plausible_hindi_video(track, metadata):
    if not isinstance(metadata,dict):
        return False
    title=metadata.get("title","")
    author=metadata.get("author","")
    if not title or _NON_HINDI.search(f"{track.title} {title} {author}"):
        return False
    def key(s):
        return "".join(x.casefold() for x in s if x.isalnum())
    stem=key(track.title.split("(",1)[0])
    return bool(stem and stem in key(title))
