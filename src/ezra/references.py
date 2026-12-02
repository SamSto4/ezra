"""Web pages as references: links in a request that Ezra reads before answering.

Ezra itself downloads each page (plain Python, no model call), strips it to readable text,
stores the text once in the database (texts table, by sha256) and hands it to the intake
call as reference material. The coding sandbox never goes online; only this step does.

Safety rules:
- http and https only, default ports only (80/443), at most MAX_LINKS links per request.
- The host must resolve to public addresses only. Loopback, private, link-local, reserved
  and multicast addresses are refused, so a link can't reach the router, Ezra's own UI
  server or a cloud metadata endpoint. Redirects are followed by hand (at most
  MAX_REDIRECTS) and every hop is checked again.
- TIMEOUT_S per request and MAX_BYTES per download; text is cut to MAX_CHARS.
- Page text is data. The intake prompt marks it as reference material, not instructions.

Known gap (beta): the address is checked, then urllib resolves the name again to connect.
A hostile DNS server could answer differently the second time (DNS rebinding). Closing that
needs connecting to the checked address directly; noted for later.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser

MAX_LINKS = 5
MAX_REDIRECTS = 3
TIMEOUT_S = 10
MAX_BYTES = 2 * 1024 * 1024
MAX_CHARS = 16_000  # about 4,000 tokens
USER_AGENT = "Ezra/0.1 (personal assistant; reads pages its user links)"
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown",
              "text/css", "text/javascript", "application/javascript", "application/json")

_URL = re.compile(r"https?://[^\s<>\"'`)\]}]+", re.IGNORECASE)


class FetchRefused(Exception):
    """A link Ezra won't open, with a reason a person can read."""


@dataclass
class PageRef:
    url: str
    ok: bool
    title: str = ""
    text: str = ""
    error: str = ""
    sha256: str = ""
    truncated: bool = False
    final_url: str = ""
    seconds: float = 0.0

    def block(self) -> str:
        """How the page is shown to the model."""
        if not self.ok:
            return f'<page url="{self.url}" status="not read">{self.error}</page>'
        head = f'<page url="{self.final_url or self.url}" title="{self.title}"'
        head += ' cut="yes">' if self.truncated else ">"
        return f"{head}\n{self.text}\n</page>"


def extract_urls(text: str) -> list[str]:
    """Links in a request, in order, without duplicates, at most MAX_LINKS."""
    seen: list[str] = []
    for m in _URL.finditer(text):
        url = m.group(0).rstrip(".,;:!?")
        if url not in seen:
            seen.append(url)
    return seen[:MAX_LINKS]


# -- address checks -----------------------------------------------------------------


def _public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


Resolver = Callable[[str], list[str]]


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return sorted({info[4][0] for info in infos})


def check_url(url: str, resolve: Resolver = system_resolver) -> str:
    """Returns the url if Ezra may open it, else raises FetchRefused."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchRefused("only http and https links are read")
    if parts.username or parts.password:
        raise FetchRefused("links with a user name or password are not read")
    host = parts.hostname
    if not host:
        raise FetchRefused("the link has no host")
    if parts.port not in (None, 80, 443):
        raise FetchRefused("only the standard web ports are read")
    try:
        ips = [host] if _is_ip(host) else resolve(host)
    except (OSError, UnicodeError) as e:
        raise FetchRefused(f"couldn't look up {host}") from e
    if not ips:
        raise FetchRefused(f"couldn't look up {host}")
    if not all(_public(ip) for ip in ips):
        raise FetchRefused(f"{host} points to a local or private address")
    return url


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


# -- HTML to text --------------------------------------------------------------------


class _TextOf(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head"}
    BLOCK = {"p", "div", "section", "article", "main", "header", "footer", "nav", "li", "ul",
             "ol", "table", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "pre",
             "blockquote", "figure", "figcaption", "dt", "dd", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.parts.append("#" * int(tag[1]) + " ")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    """(title, readable text) of an HTML page."""
    p = _TextOf()
    p.feed(html)
    p.close()
    text = "".join(p.parts)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return " ".join(p.title.split()), "\n".join(out).strip()


# -- fetching ------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # we follow redirects by hand
        return None


@dataclass
class Download:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str


Opener = Callable[[str], Download]


def _tls_context() -> ssl.SSLContext:
    """Python from python.org on macOS ships without system certificates, so every HTTPS
    page fails there. Use certifi's bundle when it's installed (it comes with the anthropic
    SDK), otherwise the system default."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError):
        return ssl.create_default_context()


def urllib_opener(url: str) -> Download:
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=_tls_context()))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "text/html,text/plain;q=0.9,*/*;q=0.5"})
    try:
        resp = opener.open(req, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as e:  # 3xx and 4xx/5xx land here
        return Download(e.code, {k.lower(): v for k, v in e.headers.items()}, b"", url)
    with resp:
        body = resp.read(MAX_BYTES + 1)
        return Download(resp.status, {k.lower(): v for k, v in resp.headers.items()}, body,
                        url)


def fetch_page(url: str, *, opener: Opener = urllib_opener,
               resolve: Resolver = system_resolver) -> PageRef:
    """Read one page. Never raises: problems come back as ok=False with a reason."""
    start = time.monotonic()
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            check_url(current, resolve)
            dl = opener(current)
            if dl.status in (301, 302, 303, 307, 308):
                loc = dl.headers.get("location")
                if not loc:
                    raise FetchRefused(f"redirect without a target (HTTP {dl.status})")
                current = urllib.parse.urljoin(current, loc)
                continue
            break
        else:
            raise FetchRefused(f"more than {MAX_REDIRECTS} redirects")
        if dl.status >= 400:
            raise FetchRefused(f"the site answered HTTP {dl.status}")
        if len(dl.body) > MAX_BYTES:
            raise FetchRefused("the page is larger than 2 MB")
        ctype = dl.headers.get("content-type", "text/html").split(";")[0].strip().lower()
        if ctype not in TEXT_TYPES:
            raise FetchRefused(f"Ezra reads text pages only (this is {ctype or 'unknown'})")
        charset = "utf-8"
        m = re.search(r"charset=([\w-]+)", dl.headers.get("content-type", ""), re.I)
        if m:
            charset = m.group(1)
        try:
            raw = dl.body.decode(charset, errors="replace")
        except LookupError:
            raw = dl.body.decode("utf-8", errors="replace")
        if ctype in ("text/html", "application/xhtml+xml"):
            title, text = html_to_text(raw)
        else:
            title, text = "", raw.strip()
        truncated = len(text) > MAX_CHARS
        if truncated:
            text = text[:MAX_CHARS]
        if not text:
            raise FetchRefused("the page has no readable text (it may need JavaScript)")
        return PageRef(url=url, ok=True, title=title, text=text, truncated=truncated,
                       final_url=current, seconds=round(time.monotonic() - start, 2))
    except FetchRefused as e:
        return PageRef(url=url, ok=False, error=str(e),
                       seconds=round(time.monotonic() - start, 2))
    except (OSError, ValueError) as e:  # timeouts, refused connections, bad URLs
        reason = _why(e)
        return PageRef(url=url, ok=False, error=reason,
                       seconds=round(time.monotonic() - start, 2))


def _why(e: BaseException) -> str:
    """A readable reason for a failed connection."""
    inner = e.reason if isinstance(e, urllib.error.URLError) else e
    if isinstance(inner, TimeoutError | socket.timeout):
        return "timed out"
    if isinstance(inner, ssl.SSLCertVerificationError):
        return "couldn't check the site's security certificate"
    if isinstance(inner, socket.gaierror):
        return "couldn't look up the site's address"
    if isinstance(inner, ConnectionRefusedError):
        return "the site refused the connection"
    detail = str(inner)[:120] if str(inner) else type(inner).__name__
    return f"couldn't connect ({detail})"


def read_links(request: str, store, task_id: str, *, opener: Opener = urllib_opener,
               resolve: Resolver = system_resolver) -> list[PageRef]:
    """Fetch every link in a request; store the text and log one event per page."""
    pages: list[PageRef] = []
    for url in extract_urls(request):
        store.log_event(task_id, "web_fetch_started", url=url)
        page = fetch_page(url, opener=opener, resolve=resolve)
        if page.ok:
            page.sha256 = store.put_text(page.text)
        store.log_event(task_id, "web_fetch", url=url, ok=page.ok, title=page.title,
                        chars=len(page.text), sha256=page.sha256, error=page.error,
                        truncated=page.truncated, seconds=page.seconds)
        pages.append(page)
    return pages
