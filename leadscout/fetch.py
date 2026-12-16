from __future__ import annotations

import threading
import time
import urllib.error
import urllib.parse
import urllib.robotparser
import urllib.request
from dataclasses import dataclass


class FetchBlocked(RuntimeError):
    pass


@dataclass
class Response:
    url: str
    status: int
    headers: dict[str, str]
    text: str


class PoliteFetcher:
    """GET-only fetcher with robots, host pacing, bounded redirects and timeouts."""

    def __init__(self, *, user_agent="Leadscout/0.1 (+https://github.com/leadscout/leadscout; public research)",
                 timeout=15, delay=1.0, max_bytes=2_000_000):
        self.user_agent = user_agent
        self.timeout = timeout
        self.delay = max(0.0, delay)
        self.max_bytes = max_bytes
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _pace(self, host: str, extra: float = 0):
        with self._lock:
            wait = max(0.0, self._last.get(host, 0) + max(self.delay, extra) - time.monotonic())
            if wait:
                time.sleep(wait)
            self._last[host] = time.monotonic()

    def _get(self, url: str, *, robots_request=False, redirects=3) -> Response:
        current = url
        for _ in range(redirects + 1):
            parsed = urllib.parse.urlparse(current)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("Only absolute HTTP(S) URLs are supported")
            self._pace(parsed.hostname)
            request = urllib.request.Request(current, headers={"User-Agent": self.user_agent, "Accept": "text/html,application/json,application/xml,text/plain;q=0.8"}, method="GET")
            try:
                opener = urllib.request.build_opener(_NoRedirect())
                with opener.open(request, timeout=self.timeout) as response:
                    body = response.read(self.max_bytes + 1)
                    if len(body) > self.max_bytes:
                        body = body[: self.max_bytes]
                    charset = response.headers.get_content_charset() or "utf-8"
                    return Response(response.geturl(), response.status, dict(response.headers), body.decode(charset, "replace"))
            except urllib.error.HTTPError as exc:
                if exc.code in {301, 302, 303, 307, 308}:
                    destination = urllib.parse.urljoin(current, exc.headers.get("Location", ""))
                    if not destination or urllib.parse.urlparse(destination).scheme not in {"http", "https"}:
                        raise FetchBlocked("invalid redirect")
                    if not robots_request and not self.robots_allowed(destination):
                        raise FetchBlocked("redirect destination is disallowed by robots.txt")
                    current = destination
                    continue
                if robots_request and exc.code in {401, 403, 404, 410}:
                    raise
                raise
        raise FetchBlocked("redirect limit exceeded")

    def robots_allowed(self, url: str) -> bool:
        p = urllib.parse.urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        with self._lock:
            exists = origin in self._robots
        if not exists:
            parser = urllib.robotparser.RobotFileParser()
            parser.set_url(origin + "/robots.txt")
            try:
                response = self._get(parser.url, robots_request=True)
                parser.parse(response.text.splitlines())
            except urllib.error.HTTPError as exc:
                if exc.code in {401, 403}:
                    return False
                if exc.code in {404, 410}:
                    parser.parse([])
                else:
                    return False
            except (OSError, TimeoutError, urllib.error.URLError):
                return False
            with self._lock:
                self._robots[origin] = parser
        parser = self._robots[origin]
        if parser is None:
            return False
        return parser.can_fetch(self.user_agent, url)

    def get(self, url: str) -> Response:
        if not self.robots_allowed(url):
            raise FetchBlocked("robots.txt disallows URL or could not be checked")
        return self._get(url)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
