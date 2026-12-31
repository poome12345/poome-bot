import http.server
import subprocess
import threading
import time

import pytest
import requests

from forecast_bot import websearch
from forecast_bot.websearch import (
    BlockedAddress,
    Keenable,
    PageFetcher,
    SearchUnavailable,
    Searxng,
    SearxngService,
    parse_hits,
)

from .fakes import Response, Session

PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731
NO_BROWSER = lambda url, timeout: None  # noqa: E731

ANSWER = {
    "results": [
        {
            "title": "Praxis falls",
            "url": "https://news.example.com/a",
            "content": "Shares fell  11%.",
            "publishedDate": "2026-12-16T10:00:00",
        },
        {"title": "Undated page", "url": "https://other.example.org/b", "content": "x"},
        {"title": "No scheme", "url": "javascript:alert(1)", "content": "x"},
        {"title": "Metaculus", "url": "https://www.metaculus.com/questions/1/", "content": "x"},
    ]
}


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8888/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://[::1]/",
        "file:///etc/passwd",
        "ftp://example.org/x",
        "https://example.org:8443/x",
    ],
)
def test_the_fetcher_refuses_private_and_odd_addresses(url):
    fetcher = PageFetcher(Session(lambda m, u, kw: Response(text="secret")), resolve=lambda h: ["127.0.0.1"])
    with pytest.raises(BlockedAddress):
        fetcher.text(url)
    assert fetcher.session.calls == []


def test_a_public_name_that_resolves_to_a_private_address_is_refused():
    fetcher = PageFetcher(Session(lambda m, u, kw: Response(text="x")), resolve=lambda h: ["93.184.216.34", "10.1.2.3"])
    with pytest.raises(BlockedAddress):
        fetcher.text("https://rebind.example.org/")


def test_a_redirect_to_a_private_address_is_refused_before_it_is_fetched():
    class Redirect(Response):
        headers = {"Location": "http://169.254.169.254/latest/"}

    session = Session(lambda m, u, kw: Redirect(302, text=""))
    fetcher = PageFetcher(
        session, resolve=lambda h: ["169.254.169.254"] if h == "169.254.169.254" else ["93.184.216.34"]
    )
    with pytest.raises(BlockedAddress):
        fetcher.text("https://example.org/start")
    assert [c[1] for c in session.calls] == ["https://example.org/start"]
    assert session.calls[0][2]["allow_redirects"] is False


def test_a_public_redirect_is_followed_and_a_loop_stops():
    class Hop(Response):
        headers = {"Location": "/next"}

    hops = Session(lambda m, u, kw: Hop(301, text=""))
    with pytest.raises(ValueError, match="redirects"):
        PageFetcher(hops, resolve=PUBLIC).text("https://example.org/")
    ok = Session(lambda m, u, kw: Hop(301, text="") if u.endswith("start") else Response(text="<p>done</p>"))
    assert PageFetcher(ok, resolve=PUBLIC).text("https://example.org/start") == "done"


def test_a_bot_check_is_retried_with_a_browser_fingerprint():
    seen = []

    def browser(url, timeout):
        seen.append(url)
        return Response(text="<p>real page</p>")

    fetcher = PageFetcher(Session(lambda m, u, kw: Response(403, text="blocked")), resolve=PUBLIC, impersonate=browser)
    assert fetcher.text("https://wire.example.com/pr") == "real page"
    assert seen == ["https://wire.example.com/pr"]
    plain = PageFetcher(Session(lambda m, u, kw: Response(403, text="blocked")), resolve=PUBLIC, impersonate=NO_BROWSER)
    with pytest.raises(RuntimeError):
        plain.text("https://wire.example.com/pr")


def test_page_furniture_and_entities_are_dropped():
    page = "<nav>Home News</nav><p>Fed &amp; markets: rates held</p><footer>Terms</footer>"
    fetcher = PageFetcher(Session(lambda m, u, kw: Response(text=page)), resolve=PUBLIC)
    assert fetcher.text("https://example.org/") == "Fed & markets: rates held"


def test_a_binary_page_is_skipped():
    class Pdf(Response):
        headers = {"Content-Type": "application/pdf"}

    with pytest.raises(ValueError, match="not a text page"):
        PageFetcher(Session(lambda m, u, kw: Pdf(text="%PDF")), resolve=PUBLIC).text("https://example.org/a.pdf")


def test_a_huge_page_is_cut_and_its_own_character_set_is_used():
    class Latin(Response):
        headers = {"Content-Type": "text/html"}

        def iter_content(self, size):
            yield '<meta charset="iso-8859-1"><p>café '.encode("latin-1")
            while True:
                yield b"x" * 100_000

    page = PageFetcher(Session(lambda m, u, kw: Latin()), resolve=PUBLIC).text("https://example.org/")
    assert page.startswith("café xxx") and len(page) < 2_200_000


@pytest.fixture
def local_page():
    """A real web server on this machine with one page."""

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<p>Caf\u00e9 prices rose</p>".encode() * 5000)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def test_both_ways_of_fetching_read_a_real_page_piece_by_piece(local_page):
    pytest.importorskip("curl_cffi")
    for response in (
        requests.Session().get(local_page, stream=True, timeout=5),
        websearch._impersonated_get(local_page, 5),
    ):
        text = websearch._body(response, response.headers["Content-Type"], time.monotonic() + 5)
        assert text.count("Caf\u00e9 prices rose") == 5000


def test_an_endless_slow_page_ends_at_the_time_limit(monkeypatch):
    class Drip(Response):
        def iter_content(self, size):
            while True:
                yield b"drip "

    ticks = iter(range(0, 10_000, 5))
    monkeypatch.setattr("forecast_bot.websearch.time.monotonic", lambda: next(ticks))
    page = PageFetcher(Session(lambda m, u, kw: Drip()), resolve=PUBLIC).text("https://example.org/")
    assert page.startswith("drip") and len(page) < 100


def test_hits_keep_their_date_and_bad_addresses_and_metaculus_are_dropped():
    hits = parse_hits(ANSWER, 10)
    assert [(h.published, h.url) for h in hits] == [
        ("2026-12-16", "https://news.example.com/a"),
        ("", "https://other.example.org/b"),
    ]
    assert hits[0].snippet == "Shares fell 11%."
    for nonsense in ("not json", {"results": "x"}, {"results": [1, {"url": 5}, None]}, None):
        assert parse_hits(nonsense, 5) == []


def test_searxng_is_asked_for_json_and_its_redirects_are_not_followed():
    session = Session(lambda m, u, kw: Response(body=ANSWER))
    service = type("Service", (), {"base_url": lambda self: "http://127.0.0.1:9"})()
    assert len(Searxng(service, session).search("a b")) == 2
    (_, url, options) = session.calls[0]
    assert url == "http://127.0.0.1:9/search" and options["allow_redirects"] is False
    assert options["params"]["format"] == "json"


def test_keenable_works_with_and_without_a_key_and_never_follows_a_redirect_with_it():
    answer = {"results": [{"title": "T", "url": "https://a.org/", "description": "words"}]}
    session = Session(lambda m, u, kw: Response(body=answer))
    assert Keenable(session).search("rain")[0].snippet == "words"
    assert Keenable(session, "the-key").search("rain", 3)[0].url == "https://a.org/"
    (_, open_url, first), (_, keyed_url, second) = session.calls
    assert open_url.endswith("/v1/search/public") and "X-API-Key" not in first["headers"]
    assert keyed_url.endswith("/v1/search") and second["headers"]["X-API-Key"] == "the-key"
    assert second["json"] == {"query": "rain", "max_results": 3} and second["allow_redirects"] is False


class Docker:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if self.fail and command[1] == "run":
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, "", "")


def service(docker, health=200, **kw):
    clock = iter(range(0, 1000))
    return SearxngService(
        session=Session(lambda m, u, k: Response(health)),
        run=docker,
        clock=lambda: next(clock),
        sleep=lambda s: None,
        startup_seconds=5,
        **kw,
    )


def test_the_container_starts_on_first_use_on_loopback_only():
    docker = Docker()
    svc = service(docker)
    assert docker.calls == []  # nothing starts until a question needs research
    url = svc.base_url()
    run = docker.calls[0]
    assert run[:3] == ["docker", "run", "-d"] and url.startswith("http://127.0.0.1:")
    assert any(a.startswith("127.0.0.1:") and a.endswith(":8080") for a in run)
    assert any(a.startswith("SEARXNG_SECRET=") and len(a) > 40 for a in run)
    assert "@sha256:" in run[-1]
    assert svc.base_url() == url and len(docker.calls) == 1
    svc.close()
    assert docker.calls[-1][:2] == ["docker", "stop"]


def test_a_failed_start_is_remembered_and_never_retried():
    docker = Docker(fail=True)
    svc = service(docker)
    for _ in range(2):
        with pytest.raises(SearchUnavailable):
            svc.base_url()
    assert [c[1] for c in docker.calls].count("run") == 1


def test_a_container_that_never_answers_is_stopped():
    docker = Docker()
    svc = service(docker, health=503)
    with pytest.raises(SearchUnavailable):
        svc.base_url()
    assert docker.calls[-1][:2] == ["docker", "stop"]


def test_a_given_url_is_used_without_docker():
    docker = Docker()
    assert service(docker, url="http://127.0.0.1:8888/").base_url() == "http://127.0.0.1:8888"
    assert docker.calls == []
