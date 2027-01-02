"""The official US figure that a question asks about, from FRED, the database of the St. Louis Fed.

The rules name the series for figures that rounds ask for again and again. A search would offer a popular series
instead: for the 4-week Treasury bill it puts the 3-month yield first. Where no rule fits there is no figure, because a
wrong one does more harm than none.

A question from the past gets the values that were public before it opened: FRED keeps every state of its series.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from statistics import quantiles

import requests

from forecast_bot.questions import Question

API = "https://api.stlouisfed.org/fred"
PAGE = "https://fred.stlouisfed.org/series"
AT_MOST = 2  # series for a question
SHOWN = 15  # the newest values in full
TIMEOUT = 20
# The values of a day were all public at its end in St. Louis, which is six hours after its end in UTC.
PUBLIC = timedelta(days=1, hours=6)
HISTORY = {"D": 260, "W": 104, "M": 36, "Q": 20}  # values that show what is usual: one, two, three and five years
AHEAD = {"D": (1, 5), "W": (1, 2)}  # how many values ahead the usual moves are worked out for
MADE = {
    "chg": "change from the value before",
    "pch": "percent change from the value before",
    "pc1": "percent change from a year before",
}

_LINK = re.compile(r"fred\.stlouisfed\.org/(?:series/|graph/(?:fredgraph\.\w+)?\?id=|series\?seid=)([A-Z0-9]{3,})")
# A figure of another country or of one state has another series, so the rules marked with US leave it alone.
_ELSEWHERE = re.compile(
    r"\b(?:canad|ontario|quebec|mexic|brazil|argentin|chile|colombia|venezuel|u\.?k\b|united kingdom|brit|england|"
    r"scot|ireland|irish|euro|e\.?u\b|german|france|french|ital|spain|spanish|portug|greece|greek|dutch|netherlands|"
    r"belgi|swiss|switzerland|austria|poland|polish|czech|hungar|romania|ukrain|russia|turk|t\u00fcrk|israel|iran|"
    r"iraq|saudi|egypt|south africa|nigeria|kenya|ghana|ethiopia|india|pakistan|bangladesh|sri lanka|china|chinese|"
    r"hong kong|taiwan|japan|tokyo|korea|vietnam|thai|malaysia|singapore|indonesia|philippin|australia|new zealand|"
    r"sweden|swedish|norw|denmark|danish|finland|finnish|iceland|world|global|oecd|california|texas|florida|illinois|"
    r"ohio|(?<!university of )michigan's|new york's|new york state|new york city|pennsylvania|nevada|arizona|"
    r"massachusetts|washington state|new jersey|georgia)",
    re.IGNORECASE,
)
US = True
_GROUP = r"\b(?:black|african|hispanic|latin|asian|white|youth|teen|women|men|veteran|graduate|prime)"
_RATE = r"\b{0}\b.*\b(?:dollar|exchange)|\b(?:dollars?|exchange)\b.*\b{0}\b"  # the currency, not an amount in it
# What the title says, the series, what FRED makes of its values, and whether it has to be about the United States.
RULES: tuple[tuple[str, str, str, bool], ...] = (
    (r"10[- ]year.*(?:minus|less|spread).*2[- ]year|10y-?2y|2s10s", "T10Y2Y", "lin", False),
    (r"10[- ]year.*breakeven|breakeven.*10[- ]year", "T10YIE", "lin", False),
    (r"\b5[- ]year.*breakeven|breakeven.*\b5[- ]year", "T5YIE", "lin", False),
    (r"\bsofr\b|secured overnight financing", "SOFR", "lin", False),
    (r"effective (?:federal|fed) funds|\beffr\b", "EFFR", "lin", False),
    (r"^(?!.*effective).*\bfed(?:eral)? funds (?:target|rate)|\bfomc\b|\bfed\b.*\brates?\b", "DFEDTARU", "lin", False),
    (r"reverse repo|\brrp\b", "RRPONTSYD", "lin", False),
    (r"treasury general account|\btga\b", "WTREGEN", "lin", False),
    (r"(?:fed|federal reserve)(?:'s)? (?:balance sheet|total assets)|total assets of the fed", "WALCL", "lin", False),
    (r"30[- ]year.*mortgage|mortgage.*30[- ]year", "MORTGAGE30US", "lin", False),
    (r"15[- ]year.*mortgage|mortgage.*15[- ]year", "MORTGAGE15US", "lin", False),
    (r"high[- ]yield.*(?:spread|oas)|option-adjusted spread", "BAMLH0A0HYM2", "lin", False),
    (r"initial.*claims|^(?!.*(?:continu|insured)).*(?:jobless|unemployment) claims", "ICSA", "lin", US),
    (r"continu(?:ed|ing).*claims|insured unemployment", "CCSA", "lin", US),
    (r"^(?!.*\b(?:adp|manufactur|federal|government|private)).*(?:non-?farm|payroll)", "PAYEMS", "chg", US),
    (r"\badp\b.*\b(?:jobs|employment|payroll)|\b(?:jobs|employment|payroll).*\badp\b", "ADPMNUSNERSA", "chg", US),
    (r"manufacturing (?:jobs|employment|payroll)", "MANEMP", "chg", US),
    (r"federal (?:government )?(?:jobs|employment|payroll|workforce)", "CES9091000001", "chg", US),
    (r"\bu-?6\b", "U6RATE", "lin", US),
    (rf"^(?!.*{_GROUP}).*unemployment rate", "UNRATE", "lin", US),
    (rf"^(?!.*{_GROUP}).*labor.*participation rate", "CIVPART", "lin", US),
    (r"job openings|\bjolts\b", "JTSJOL", "lin", US),
    (r"average hourly earnings", "CES0500000003", "lin", US),
    (r"average hourly earnings", "CES0500000003", "pch", US),
    (r"average workweek|average weekly hours", "AWHAETP", "lin", US),
    (r"gdpnow", "GDPNOW", "lin", False),
    (r"\bgdp\b|gross domestic product", "A191RL1Q225SBEA", "lin", US),
    (r"retail (?:and food services? )?sales", "RSAFS", "pch", US),
    (r"industrial production", "INDPRO", "pch", US),
    (r"capacity utili[sz]ation", "TCU", "lin", US),
    (r"durable goods", "DGORDER", "pch", US),
    (r"housing starts", "HOUST", "lin", US),
    (r"building permits", "PERMIT", "lin", US),
    (r"new (?:single-family )?home sales|new home.*sold|sales of new (?:single-family )?homes", "HSN1F", "lin", US),
    (r"existing[- ]home sales|sales of existing homes", "EXHOSLUSM495S", "lin", US),
    (r"case[- ]shiller", "CSUSHPINSA", "pc1", US),
    (r"\b(?:total|light|domestic|u\.?s\.?)[- ](?:light[- ])?vehicle sales", "TOTALSA", "lin", US),
    (r"trade (?:deficit|balance|gap)", "BOPGSTB", "lin", US),
    (r"(?:budget|treasury'?s?|government'?s?) (?:deficit|surplus)", "MTSDS133FMS", "lin", US),
    (r"saving rate", "PSAVERT", "lin", US),
    (r"consumer sentiment", "UMCSENT", "lin", US),
    (r"michigan.*inflation expectation|inflation expectation.*michigan", "MICH", "lin", US),
    (r"philadelphia fed|philly fed", "GACDFSA066MSFRBPHI", "lin", US),
    (r"empire state.*(?:index|survey|manufactur)", "GACDISA066MSFRBNY", "lin", US),
    (r"\bm2\b", "M2SL", "lin", US),
    (r"financial conditions index|\bnfci\b", "NFCI", "lin", False),
    (r"financial stress index", "STLFSI4", "lin", False),
    (r"\bwti\b|west texas", "DCOILWTICO", "lin", False),
    (r"\bbrent\b", "DCOILBRENTEU", "lin", False),
    (r"henry hub|natural gas.*(?:spot|price)", "DHHNGSP", "lin", US),
    (r"\bdiesel\b.*\b(?:price|cost|gallon)|\b(?:price|cost)s?\b.*\bdiesel\b", "GASDESW", "lin", US),
    (r"gasoline|^(?!.*natural gas).*(?:\bgas price|price of (?:regular )?gas\b)", "GASREGW", "lin", US),
    (r"^(?!.*\b(?:join|add|inclu|replac|remov)).*(?:s&(?:amp;)?p ?500|\bspx\b)", "SP500", "lin", False),
    (r"nasdaq[- ]100|\bndx\b", "NASDAQ100", "lin", False),
    (r"nasdaq composite", "NASDAQCOM", "lin", False),
    (r"dow jones industrial|\bdjia\b", "DJIA", "lin", False),
    (r"\bvix\b|volatility index", "VIXCLS", "lin", False),
    (r"nikkei", "NIKKEI225", "lin", False),
    (r"broad.*dollar index", "DTWEXBGS", "lin", False),
    (r"\bbitcoin\b|\bbtc\b", "CBBTCUSD", "lin", False),
    (r"\bethereum\b|\bether\b|\beth\b(?! zurich)", "CBETHUSD", "lin", False),
    (rf"eur/?usd|{_RATE.format('euro')}", "DEXUSEU", "lin", False),
    (rf"usd/?jpy|{_RATE.format('yen')}", "DEXJPUS", "lin", False),
    (r"usd/?cad|canadian dollar", "DEXCAUS", "lin", False),
    (r"gbp/?usd|pound sterling|british pound", "DEXUSUK", "lin", False),
    (rf"usd/?cny|{_RATE.format('(?:yuan|renminbi)')}", "DEXCHUS", "lin", False),
    (r"usd/?mxn|mexican peso", "DEXMXUS", "lin", False),
    (r"usd/?inr|indian rupee", "DEXINUS", "lin", False),
    (r"usd/?brl|brazilian real\b", "DEXBZUS", "lin", False),
    (r"price.*\beggs?\b|\beggs?\b.*price", "APU0000708111", "lin", US),
    (r"price.*\bmilk\b|\bmilk\b.*price", "APU0000709112", "lin", US),
    (r"price.*ground beef|ground beef.*price", "APU0000703112", "lin", US),
    (r"price.*ground coffee|ground coffee.*price", "APU0000717311", "lin", US),
)  # fmt: skip
_BILLS = {
    "DTB4WK": r"(?:4|four)[- ]week|(?:1|one)[- ]month|28[- ]day",
    "DTB3": r"13[- ]week|(?:3|three)[- ]month|91[- ]day",
    "DTB6": r"26[- ]week|(?:6|six)[- ]month",
    "DTB1YR": r"52[- ]week|(?:1|one)[- ]year",
}
_BILL = re.compile(r"\bt-?bills?\b|treasury.*\bbills?\b|\bbill (?:rate|yield)", re.IGNORECASE)
_YEARS = r"\b(1|2|3|5|7|10|20|30)[- ]year\b"
_BOND = r"\b(?:treasury|treasuries|yield|t-?note|t-?bond)"
_YIELD = re.compile(f"{_YEARS}[^?]{{0,40}}{_BOND}|{_BOND}[^?]{{0,40}}{_YEARS}", re.IGNORECASE)
_PRICES = re.compile(
    r"\b(core )?(?:(cpi|consumer price)|(pce|personal consumption expenditures)|(ppi|producer price))", re.IGNORECASE
)
_YEARLY = re.compile(
    r"12[- ]month|twelve[- ]month|year[- ](?:over|on)[- ]year|\byoy\b|annual|y/y|from a year", re.IGNORECASE
)
_MONTHLY = re.compile(
    r"month[- ](?:over|on)[- ]month|\bmom\b|monthly|m/m|from the (?:previous|prior) month|from the month before",
    re.IGNORECASE,
)


def wanted(question: Question) -> list[tuple[str, str]]:
    """The series that the question is about, each with what FRED should make of its values."""
    title = question.title
    at_home = not _ELSEWHERE.search(title)
    found = [(name, made) for words, name, made, us in RULES if (at_home or not us) and re.search(words, title, re.I)]
    if at_home:
        found += _inflation(title) + _rates(title, {name for name, _ in found})
    ruled = {name for name, _ in found}
    texts = " ".join((title, question.resolution_criteria, question.fine_print, question.description))
    linked = [(name, "lin") for name in _LINK.findall(texts) if name not in ruled]
    return list(dict.fromkeys(linked[:1] + found + linked[1:]))[:AT_MOST]


def _rates(title: str, ruled: set[str]) -> list[tuple[str, str]]:
    """Treasury bills by their weeks, notes and bonds by their years, unless a rule knows the title better."""
    if _BILL.search(title):
        return [(name, "lin") for name, words in _BILLS.items() if re.search(words, title, re.IGNORECASE)]
    if ruled & {"T10Y2Y", "T10YIE", "T5YIE", "MORTGAGE30US", "MORTGAGE15US"} or "mortgage" in title.lower():
        return []
    return [(f"DGS{before or after}", "lin") for before, after in _YIELD.findall(title)]


def _inflation(title: str) -> list[tuple[str, str]]:
    """Consumer, producer and PCE prices: over a year from the unadjusted index, over a month from the adjusted one."""
    hit = _PRICES.search(title)
    if not hit:
        return []
    core, consumer, pce, _ = hit.groups()
    core = core or re.search(r"\bcore\b", title, re.IGNORECASE)
    if consumer:
        month, year = ("CPILFESL", "CPILFENS") if core else ("CPIAUCSL", "CPIAUCNS")
    elif pce:
        month = year = "PCEPILFE" if core else "PCEPI"
    else:
        month = year = "PPIFIS"
    yearly, monthly = (year, "pc1"), (month, "pch")
    if _MONTHLY.search(title) and not _YEARLY.search(title):
        return [monthly]
    return [yearly] if _YEARLY.search(title) else [yearly, monthly]


def read(
    session: requests.Session, key: str, question: Question, as_of: datetime | None = None
) -> list[tuple[str, str, str, str]]:
    """Title, address, day of the newest value, and text for each series. One that fails doesn't cost the other."""
    found, failed = [], None
    for name, made in wanted(question):
        try:
            found.append(_figure(session, key, name, made, as_of))
        except (requests.RequestException, KeyError, IndexError, ValueError) as error:
            failed = error
    if failed is not None and not found:
        raise failed
    return found


def _figure(
    session: requests.Session, key: str, name: str, made: str, as_of: datetime | None = None
) -> tuple[str, str, str, str]:
    about = _get(session, key, "series", series_id=name)["seriess"][0]
    beat = about.get("frequency_short", "M")
    count = HISTORY.get(beat, 36)
    asked = {"series_id": name, "units": made, "sort_order": "desc", "limit": count + 40}  # holidays have no value
    if as_of is not None:
        asked["realtime_start"] = asked["realtime_end"] = f"{as_of - PUBLIC:%Y-%m-%d}"
    rows = _get(session, key, "series/observations", **asked)["observations"]
    values = [(row["date"], float(row["value"])) for row in rows if row["value"] not in ("", ".")][:count]
    shown = "; ".join(f"{day} {value:,.10g}" for day, value in values[:SHOWN])
    made_of = f", {MADE[made]}" if made in MADE else ""
    unit = about.get("units", "") if made in ("lin", "chg") else "Percent"
    title = f"FRED series {name}: {about['title']}{made_of} ({unit}, {about.get('frequency', '').lower()})"
    usual = _usual([value for _, value in values], beat, made, unit)
    return title, f"{PAGE}/{name}", values[0][0], f"Newest first: {shown}.{usual}"


def _usual(values: list[float], beat: str, made: str, unit: str) -> str:
    """How much it usually moves, because a model that only sees the last values guesses that badly."""
    ratio = made == "lin" and min(values) > 0 and "percent" not in unit.lower()
    told = []
    for steps in AHEAD.get(beat, (1,)):
        pairs = zip(values, values[steps:], strict=False)  # the newest value comes first
        moves = [abs(new / old - 1) * 100 if ratio else abs(new - old) for new, old in pairs]
        if len(moves) < 10:
            continue
        tenths = quantiles(moves, n=10)
        ahead = "one value to the next" if steps == 1 else f"one value to the {steps}th after it"
        half, most = _size(tenths[4], ratio), _size(tenths[8], ratio)
        told.append(f"from {ahead}, half the moves were under {half} and nine in ten under {most}")
    return f" Usual moves over the last {len(values)} values: {'; '.join(told)}." if told else ""


def _size(move: float, ratio: bool) -> str:
    return f"{move:.2g}%" if ratio else f"{move:,.3g}"


def _get(session: requests.Session, key: str, path: str, **asked) -> dict:
    response = session.get(f"{API}/{path}", params={"api_key": key, "file_type": "json", **asked}, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()
