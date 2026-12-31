import threading
import time
from datetime import UTC, datetime

from forecast_bot import research
from forecast_bot.config import Settings
from forecast_bot.research import (
    ENCYCLOPEDIA,
    HEADLINE,
    MARKET,
    NAMED,
    NEWS,
    PAGE,
    RESULT,
    SERIES,
    Researcher,
    Source,
    excerpt,
    gather,
    keywords,
    render,
    web_queries,
)
from forecast_bot.websearch import Hit, PageFetcher, SearchUnavailable

from .fakes import NOW, Response, Session, question

RSS = (
    "<rss><channel>"
    "<item><title>Anthropic ships a model - Reuters</title><pubDate>Tue, 22 Dec 2026 10:00:00 GMT</pubDate></item>"
    "<item><title>Second story - Wired</title><pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate></item>"
    "<item><title>No date</title></item>"
    "</channel></rss>"
)


class FakeAskNews:
    def __init__(self):
        self.calls = []

    def latest(self, query):
        self.calls.append(("latest", query))
        return [Source(NEWS, "Fresh", "https://news.example.com/fresh", "2026-12-05", "fresh news")]

    def archive(self, query, until=None):
        self.calls.append(("archive", query, until))
        return [Source(NEWS, "Old", "https://news.example.com/old", "2026-11-05", "old news")]


class Engine:
    def __init__(self, name, hits=()):
        self.name, self.hits, self.queries = name, hits, []

    def search(self, query, limit=8):
        self.queries.append(query)
        if isinstance(self.hits, Exception):
            raise self.hits
        return list(self.hits)


def web(method, url, kw):
    if "news.google.com" in url:
        return Response(text=RSS)
    if "wikipedia.org" in url:
        pages = {"1": {"title": "Rain", "index": 1, "pageid": 7, "extract": "Rain is water."}}
        return Response(body={"query": {"pages": pages}})
    if "manifold" in url:
        return Response(body=[{"question": "Rain tomorrow?", "probability": 0.42, "url": "https://manifold.markets/r"}])
    if "polymarket" in url:
        markets = [{"question": "Rain?", "outcomePrices": '["0.4", "0.6"]'}, {"question": "Old", "closed": True}]
        return Response(body={"events": [{"slug": "rain", "markets": markets}]})
    if "series/search" in url:
        return Response(body={"seriess": [{"id": "RAIN", "title": "Rainfall", "units": "mm"}]})
    if "observations" in url:
        return Response(body={"observations": [{"date": "2026-11-01", "value": "12"}]})
    if "example.org" in url or "example.com" in url:
        return Response(text=f"<html><script>x()</script><p>Page   {url}</p></html>")
    return Response(500, text="down")


def researcher(answer=web, engines=(), **kw):
    session = Session(answer)
    fetcher = PageFetcher(session, resolve=lambda host: ["10.0.0.1" if "inside" in host else "93.184.216.34"])
    return Researcher(session, engines, fetcher=fetcher, **kw)


def kinds(sources):
    return {source.kind for source in sources}


def test_the_first_search_asks_every_free_source():
    engine = Engine("one", [Hit("Hit", "https://a.example.com/1", "snippet", "2026-12-01")])
    r = researcher(engines=[engine], asknews=FakeAskNews(), fred_api_key="k")
    sources = r.first(question("numeric", resolution_criteria="See https://example.org/rain."), None, NOW)
    assert kinds(sources) == {NEWS, HEADLINE, NAMED, PAGE, ENCYCLOPEDIA, MARKET, SERIES}
    by_title = {source.title: source for source in sources}
    assert by_title["https://example.org/rain"].text == "Page https://example.org/rain"
    assert by_title["Manifold: Rain tomorrow?"].text == "Yes 42%" and by_title["Polymarket: Rain?"].text == "Yes 40%"
    assert by_title["RAIN (Rainfall, mm)"].text == "2026-11-01: 12"
    assert by_title["Anthropic ships a model - Reuters"].date == "2026-12-22"
    assert engine.queries == ["Test question", "Test question latest news December 2026"]


class Archive(Engine):
    def archive(self, query, until, limit=8):
        self.queries.append((query, until))
        return list(self.hits)


def test_a_replay_reads_only_what_is_dated_before_the_day_replayed():
    live = Engine("live only", [Hit("Hit", "https://a.example.com/1", "", "")])
    old = Archive("old", [Hit(f"O{i}", f"https://o.example.com/{i}", "words " * 400, "2026-12-20") for i in range(8)])
    old.hits.insert(0, Hit("Price", "https://www.polymarket.com/event/x", "Yes 80%", "2026-12-20"))
    old.hits.insert(1, Hit("Copy", "https://polyinsider.io/x", "Yes 80%", "2026-12-20"))
    old.hits.insert(2, Hit("News", "https://news.example.com/x", "Kalshi traders say 80%.", "2026-12-20"))
    news = FakeAskNews()
    r = researcher(engines=[live, old], asknews=news, fred_api_key="k", reader=Reader({}))
    past = datetime(2026, 12, 22, 15, tzinfo=UTC)
    q = question("numeric", resolution_criteria="See https://example.org/rain.")
    first = r.first(q, past, past)
    later = r.follow(["rain"], ["https://example.org/now"], past, past)
    assert kinds(first) == kinds(later) | {NEWS} == {NEWS, HEADLINE, PAGE, RESULT}
    assert [s.title for s in later if s.kind == HEADLINE] == ["Second story - Wired"]  # not the same day, not undated
    assert [s.title for s in first if s.kind == PAGE] == ["O0", "O1", "O2"]
    assert all(len(s.text) == 300 for s in first if s.kind == RESULT)
    assert news.calls == [("archive", "Test question", past)] and live.queries == []
    assert old.queries[-1] == ("rain", past) and r.reader.asked == []
    assert all("news.google.com" in call[1] for call in r.session.calls)
    assert all("before:2026-12-22" in call[2]["params"]["q"] for call in r.session.calls)


class Reader:
    """Keenable's page reader, with the pages it knows."""

    name = "reader"

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def texts(self, urls):
        self.asked.append(list(urls))
        if isinstance(self.pages, Exception):
            raise self.pages
        return {url: self.pages[url] for url in urls if url in self.pages}


def test_a_refused_page_is_read_through_keenable_and_every_page_is_counted():
    def refuse(method, url, kw):
        return Response(403, text="no") if "refuses" in url else web(method, url, kw)

    urls = ["https://ok.example.org/", "https://refuses.example.org/1", "https://refuses.example.org/2"]
    r = researcher(refuse, reader=Reader({urls[1]: "The text"}))
    sources = r.follow([], [*urls, "https://inside.example.org/secret"], None, NOW)
    assert {s.url: s.text for s in sources} == {urls[0]: f"Page {urls[0]}", urls[1]: "The text"}
    assert r.reader.asked == [urls[1:]]  # one request, and never an address inside a private network
    assert r.report()[1] == "Web pages: 1 read directly, 1 read through Keenable, 2 not readable."
    broken = researcher(refuse, reader=Reader(RuntimeError("down")))
    assert [s.url for s in broken.follow([], urls, None, NOW)] == urls[:1]


def test_the_report_says_which_sources_found_something():
    r = researcher(engines=[Engine("dead", SearchUnavailable("no docker")), Engine("empty")])
    r.first(question(), None, NOW)
    (line,) = r.report()
    assert "Google News 1 of 1" in line and "dead 0 of 2" in line and "empty 0 of 2" in line
    assert researcher().report() == []


def test_one_failing_source_costs_nothing_else():
    def polymarket_down(method, url, kw):
        return Response(503, text="refused") if "polymarket" in url else web(method, url, kw)

    sources = researcher(polymarket_down, [Engine("dead", SearchUnavailable("no docker"))]).first(question(), None, NOW)
    markets = [source.title for source in sources if source.kind == MARKET]
    assert markets == ["Manifold: Rain tomorrow?"] and HEADLINE in kinds(sources) and RESULT not in kinds(sources)


def test_follow_up_searches_merge_both_engines_and_read_the_best_and_the_planned_pages():
    one = Engine("one", [Hit(f"A{i}", f"https://a.example.com/{i}", "snippet a", "") for i in range(8)])
    two = Engine(
        "two", [Hit("B", "https://b.example.com/", "snippet b", ""), Hit("again", f"{one.hits[0].url}#x", "", "")]
    )
    r = researcher(engines=[one, two])
    sources = r.follow(["rain"], ["https://planned.example.org/x"], None, NOW)
    pages = [source.url for source in sources if source.kind == PAGE]
    assert len(pages) == research.FOLLOW_PAGES + 1 and "https://b.example.com/" in pages
    assert "https://planned.example.org/x" in pages
    assert len({source.url.split("#")[0] for source in sources}) == len(sources) == 10
    assert r.follow([], [], None, NOW) == []


def test_a_model_can_not_have_a_page_of_metaculus_opened():
    """Such a page shows what the others forecast, and nobody may copy that."""
    pages = ["https://www.metaculus.com/questions/47395/", "https://metaculus.com/x", "https://planned.example.org/x"]
    r = researcher(lambda method, url, kw: Response(text=f"<p>Page {url}</p>"))  # every site would answer
    assert [source.url for source in r.follow([], pages, None, NOW)] == ["https://planned.example.org/x"]
    assert r.follow([], pages[:2], None, NOW) == []


def test_a_page_that_refuses_is_replaced_by_the_next_one():
    def refuse_first(method, url, kw):
        return Response(403, text="no") if url.endswith("/0") else web(method, url, kw)

    engine = Engine("one", [Hit(f"A{i}", f"https://a.example.com/{i}", "snippet", "") for i in range(6)])
    sources = researcher(refuse_first, [engine]).follow(["rain"], [], None, NOW)
    pages = [source.url[-1] for source in sources if source.kind == PAGE]
    assert pages == ["1", "2", "3", "4", "5"]
    assert [source.url[-1] for source in sources if source.kind == RESULT] == ["0"]


def test_a_source_that_never_answers_is_left_behind():
    release = threading.Event()
    started = time.monotonic()
    results = gather([("slow", lambda: release.wait(30)), ("fast", lambda: 5), ("bad", lambda: 1 / 0)], 0.2)
    assert results == [None, 5, None] and time.monotonic() - started < 5
    release.set()


def test_a_rate_limited_news_feed_is_tried_once_more(monkeypatch):
    monkeypatch.setattr("forecast_bot.research.time.sleep", lambda s: None)
    answers = [Response(429, text="slow down"), Response(text=RSS)]
    r = Researcher(Session(lambda m, u, kw: answers.pop(0)))
    assert r._headlines("rain", None, NOW)[0].date == "2026-12-22"


def test_the_prompt_shows_the_most_useful_kinds_first_and_stays_within_its_limit():
    sources = [Source(RESULT, "SNIPPET", "https://a.org/"), Source(NAMED, "NAMED", "https://b.org/", "", "x" * 9000)]
    text = render(sources, question())
    assert text.index("NAMED") < text.index("SNIPPET") and len(text) < 4400
    many = [Source(PAGE, f"P{i}", f"https://a.org/{i}", "", "word " * 2000) for i in range(100)]
    assert 60_000 < len(render(many, question())) <= research.PROMPT_CHARS + 2000
    assert render([], question()) == "(no research available)"


def test_an_excerpt_has_the_start_and_the_part_that_fits_the_question():
    text = (
        "Intro here. " + "filler words " * 500 + "The rainfall total for Vancouver was 12 mm. " + "more filler " * 500
    )
    short = excerpt(text, "rainfall total Vancouver", 900)
    assert short.startswith("Intro here.") and "rainfall total for Vancouver was 12 mm" in short and len(short) <= 900
    assert excerpt("short", "x", 900) == "short"


def test_keywords_and_queries():
    assert keywords("Will the price of Bitcoin be above $100,000 on 2027-01-01?") == "price Bitcoin above 2027-01-01"
    queries = web_queries("Will the Praxis share price close above $80 on 2027-01-15?", NOW)
    assert len(queries) == 3 and "December 2026" in queries[1] and queries[2].startswith("Will the Praxis")


def test_a_broken_or_half_configured_asknews_does_not_stop_the_bot(monkeypatch):
    from forecast_bot import cli

    monkeypatch.setattr(research, "AskNews", lambda client_id, secret: 1 / 0)
    both = Settings.from_env({"GEMINI_API_KEY": "k", "ASKNEWS_CLIENT_ID": "a", "ASKNEWS_SECRET": "b"})
    half = Settings.from_env({"GEMINI_API_KEY": "k", "ASKNEWS_CLIENT_ID": "a"})
    assert cli.build_forecaster(both).loop.research.asknews is None
    assert cli.build_forecaster(half).loop.research.asknews is None


def test_the_command_line_wires_both_engines_and_starts_no_container(monkeypatch):
    from forecast_bot import cli
    from forecast_bot.websearch import SearxngService

    monkeypatch.setattr(SearxngService, "base_url", lambda self: 1 / 0)
    built = cli.build_forecaster(Settings.from_env({"GEMINI_API_KEY": "k"}))
    assert [engine.name for engine in built.loop.research.engines] == ["Keenable", "SearXNG"]
    assert [model.name for model in built.second.models][0] == "gemini-3.1-flash-lite"
    assert {id(m) for m in built.second.models} == {id(m) for m in built.loop.pool.models}  # shared quotas
    assert built.claude is None
    without = cli.build_forecaster(Settings.from_env({"GEMINI_API_KEY": "k", "WEB_SEARCH": "off"}))
    assert [engine.name for engine in without.loop.research.engines] == ["Keenable"]
