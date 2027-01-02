"""The official figure that a question asks about: the right series or none."""

import pytest
import requests

from forecast_bot import figures, official, series

from .fakes import question

ASKED = {
    "What will the 4-week US Treasury bill rate be on January 9, 2027?": ["DTB4WK"],
    "What will the Daily Treasury Bill Rate for the 13-week bill be on January 8?": ["DTB3"],
    "What will the 10-year US Treasury yield be at close on January 15, 2027?": ["DGS10"],
    "What will the 10-year minus 2-year Treasury yield spread be?": ["T10Y2Y"],
    "What will the Secured Overnight Financing Rate (SOFR) be on January 7, 2027?": ["SOFR"],
    "How many initial jobless claims will the Department of Labor report for the week ending January 2?": ["ICSA"],
    "How many jobless claims will be reported on January 7?": ["ICSA"],
    "What will continuing jobless claims be for the week ending December 26, 2026?": ["CCSA"],
    "How many jobs were added to nonfarm payrolls in December 2026?": ["PAYEMS"],
    "How many private jobs will ADP report in its payroll survey?": ["ADPMNUSNERSA"],
    "What will the US unemployment rate be for December 2026?": ["UNRATE"],
    "What will Canada's unemployment rate be for December 2026?": [],
    "Will California's unemployment rate fall below 5%?": [],
    "What will the 12-month change in the US CPI be for December 2026?": ["CPIAUCNS"],
    "What will month-over-month core CPI inflation be in December 2026?": ["CPILFESL"],
    "What will Turkey's month-on-month CPI inflation rate be for September 2026?": [],
    "What will core PCE inflation be for November, year over year?": ["PCEPILFE"],
    "What will be the average gas price in the U.S. on August 17, 2026?": ["GASREGW"],
    "What will the WTI crude oil spot price be on January 12, 2027?": ["DCOILWTICO"],
    "What will the Henry Hub natural gas spot price be?": ["DHHNGSP"],
    "Will the S&P 500 close above 7,000 on January 15, 2027?": ["SP500"],
    "Will the VIX close above 25 before January 20, 2027?": ["VIXCLS"],
    "What will NVIDIA's closing price be on January 8, 2027?": [],
    "How many avalanches will be reported in Colorado?": [],
    "What will Freddie Mac's 30-year fixed mortgage rate be on January 14?": ["MORTGAGE30US"],
    "What will the EUR/USD exchange rate be on January 8?": ["DEXUSEU"],
    "What will the Federal Reserve's total assets be on January 6?": ["WALCL"],
    "What will the U.S. seasonally adjusted annual rate of privately-owned housing starts be for July 2026?": ["HOUST"],
    "How many job openings will JOLTS report for November?": ["JTSJOL"],
    "What will U.S. consumer sentiment from the University of Michigan be in January?": ["UMCSENT"],
    "What will the University of Michigan's 1-year inflation expectations be in January?": ["MICH"],
    "What will Michigan's unemployment rate be for December 2026?": [],
    "What will the Atlanta Fed's GDPNow estimate be on January 9?": ["GDPNOW"],
    "How many people will be impacted by tech layoffs according to TrueUp?": [],
    "What will Japan's 10-year government bond yield be?": [],
    "Will the Fed cut rates at its January meeting?": ["DFEDTARU"],
    "What will the effective federal funds rate be on January 5?": ["EFFR"],
    "Will FedEx raise its rates?": [],
    "Will Harvard get its federal funds back?": [],
    "What will the Henry Hub natural gas price be?": ["DHHNGSP"],
    "Will average gas prices go below $3.50 by January 31?": ["GASREGW"],
    "Will the next mayor of Taoyuan be from the KMT?": [],
    "Will Toyota report a profit above 4 trillion yen?": [],
    "How many yen will a dollar buy on January 8?": ["DEXJPUS"],
    "Will Vin Diesel star in a new film?": [],
    "Will Nvidia's rival be added to the S&P 500 in January?": [],
    "What will the Black unemployment rate be for December 2026?": [],
}


@pytest.mark.parametrize("title", ASKED)
def test_the_official_series_that_a_question_asks_for_is_found(title):
    assert [name for name, _ in official.wanted(question("numeric", title=title))] == ASKED[title]


@pytest.mark.parametrize("one", [*series.SERIES, *figures.FIGURES], ids=lambda one: one.id)
def test_every_figure_that_the_rounds_ask_about_gets_its_own_series(one):
    """Their titles were written before these rules, and each of them has one right series."""
    told = official.wanted(question("numeric", title=f"What will {one.name} be for November 2026?"))
    assert (one.id, getattr(one, "change", "") or "lin") in told


def test_a_series_that_the_question_links_to_comes_first():
    rules = "Resolves by https://fred.stlouisfed.org/series/BAMLC0A0CM on that day."
    asked = question("numeric", title="What will the corporate bond spread be?", resolution_criteria=rules)
    assert official.wanted(asked) == [("BAMLC0A0CM", "lin")]


def test_what_fred_makes_of_the_values():
    made = {name: made for title in ASKED for name, made in official.wanted(question("numeric", title=title))}
    assert made["PAYEMS"] == "chg" and made["CPIAUCNS"] == "pc1" and made["CPILFESL"] == "pch" and made["SOFR"] == "lin"


class Fred:
    """FRED with a pretend series: 300 daily values that go up by 0.1 a day, with a holiday."""

    def __init__(self, fail=()):
        self.asked, self.fail = [], fail

    def get(self, url, params, timeout):
        self.asked.append((url.rsplit("fred/", 1)[1], params))
        answer = requests.Response()
        answer.status_code = 500 if params["series_id"] in self.fail else 200
        about = {"title": "A rate", "units": "Percent", "frequency": "Daily", "frequency_short": "D"}
        rows = [{"date": f"day {n}", "value": "." if n == 3 else f"{50 - n / 10}"} for n in range(300)]
        answer.json = lambda: {"seriess": [about]} if url.endswith("/series") else {"observations": rows}
        return answer


def test_the_newest_values_and_the_usual_moves_are_told():
    fred = Fred()
    (found,) = official.read(fred, "k", question("numeric", title="What will SOFR be on January 7?"))
    title, url, newest, text = found
    assert title == "FRED series SOFR: A rate (Percent, daily)" and url.endswith("/series/SOFR") and newest == "day 0"
    assert text.startswith("Newest first: day 0 50; day 1 49.9; day 2 49.8; day 4 49.6;") and "day 16" not in text
    assert "from one value to the next, half the moves were under 0.1" in text
    assert "from one value to the 5th after it, half the moves were under 0.5" in text and len(text) < 900
    assert all(params["api_key"] == "k" for _, params in fred.asked)


def test_one_series_that_fails_does_not_cost_the_other():
    asked = question("numeric", title="What will the US CPI be for December 2026?")
    assert [name for name, _ in official.wanted(asked)] == ["CPIAUCNS", "CPIAUCSL"]
    assert len(official.read(Fred(fail=("CPIAUCNS",)), "k", asked)) == 1
    with pytest.raises(requests.HTTPError):
        official.read(Fred(fail=("CPIAUCNS", "CPIAUCSL")), "k", asked)


def test_no_figure_means_no_request():
    fred = Fred()
    assert official.read(fred, "k", question(title="Will it snow in Denver?")) == [] and fred.asked == []
