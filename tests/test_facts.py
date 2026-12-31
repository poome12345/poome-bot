from datetime import UTC, datetime

import pytest

from forecast_bot.facts import Fact, added, check_facts, read_json, strings
from forecast_bot.research import HEADLINE, PAGE, Source

STORY = Source(
    PAGE,
    "Rates",
    "https://news.example.com/a",
    "2026-12-16",
    "The Fed said it’s “on hold” – at 3.50–3.75%\u00a0for now.",
)
OTHER = Source(PAGE, "Other", "https://other.example.org/b", "", "Unrelated words about container ships.")


def fact(claim="Rates were held.", quote="", url=STORY.url, date="2026-12-16"):
    return {"claim": claim, "quote": quote, "url": url, "date": date}


@pytest.mark.parametrize(
    "quote",
    [
        "The Fed said it’s “on hold” – at 3.50–3.75% for now.",
        'the fed said it\'s "on hold" - at 3.50-3.75% for now',
        "“on  hold”\n— at 3.50−3.75%",
        '"at 3.50–3.75% for now."',
    ],
)
def test_a_quote_counts_whatever_its_spaces_quote_marks_dashes_and_capitals(quote):
    (checked,) = check_facts([fact(quote=quote)], [OTHER, STORY])
    assert checked.quote and checked.url == STORY.url


@pytest.mark.parametrize(
    "quote",
    [
        "The Fed said it is on hold",
        "on hold ... for now",
        "3.75%",
        "",
        None,
        5,
        "for now. Unrelated words about container",
    ],
)
def test_a_quote_that_is_not_on_a_page_goes_and_its_claim_is_marked(quote):
    (checked,) = check_facts([fact(quote=quote)], [STORY, OTHER])
    assert checked == Fact("Rates were held.")
    assert checked.line() == "- (not verified) Rates were held."


def test_a_true_quote_with_the_wrong_address_gets_the_right_one():
    (checked,) = check_facts(
        [fact(quote="words about container ships", url="https://made.up/x", date="soon")], [STORY, OTHER]
    )
    assert checked.url == OTHER.url and checked.date == ""
    assert checked.line() == '- undated: Rates were held. "words about container ships" (other.example.org)'


def test_a_headline_can_be_quoted_and_lends_its_date():
    headline = Source(HEADLINE, "Fed holds rates steady - Reuters", "", "2026-12-17")
    (checked,) = check_facts([fact(quote="Fed holds rates steady", date="")], [headline])
    assert (checked.date, checked.url) == ("2026-12-17", "")


def test_verified_facts_come_first_and_repeats_and_nonsense_are_dropped():
    raw = [fact("Unproven."), fact(quote="for now. "), "text", 7, {}, fact("Proven.", "at 3.50-3.75% for now"),
           fact("Proven again.", "At 3.50–3.75% for now")]  # fmt: skip
    assert [f.claim for f in check_facts(raw, [STORY])] == ["Proven.", "Unproven.", "Rates were held."]
    assert check_facts("not a list", [STORY]) == [] and check_facts(None, []) == []


@pytest.mark.parametrize(
    "text",
    ['{"a": [1, 2]}', '```json\n{"a": [1, 2]}\n```', 'Here it is: {"a": [1, 2],}\nDone.', '{"a": [1, 2,], }'],
)
def test_json_is_found_inside_other_text_and_small_slips_are_forgiven(text):
    assert read_json(text) == {"a": [1, 2]}


def test_a_line_break_inside_a_json_text_is_kept():
    assert read_json('{"forecast": "Red: 50%\nBlue: 50%"}') == {"forecast": "Red: 50%\nBlue: 50%"}


@pytest.mark.parametrize("text", ["", "no json", "[1, 2]", "{broken", '{"a": }', "}{"])
def test_text_without_a_json_object_is_an_error_that_does_not_quote_it(text):
    with pytest.raises(ValueError) as error:
        read_json(text)
    assert str(error.value) in ("no JSON object", "unreadable JSON")


def test_strings_takes_only_short_unique_texts():
    assert strings(["a  b", "a b", "", 5, None, "c", "d"], 2) == ["a b", "c"]
    assert strings("one", 3) == ["one"] and strings(None, 3) == [] and strings({"x": 1}, 3) == []
    assert len(strings(["x" * 5000], 1)[0]) == 300


TODAY = datetime(2026, 12, 20, 9, tzinfo=UTC)
COPY = Source(
    PAGE, "Fed", "https://second.example.net/c", "2026-12-17", 'It said it\'s "on hold" - at 3.50-3.75% for now.'
)
RETOLD = Source(PAGE, "Rates stay", "https://third.example.net/d", "2026-12-17", "Interest rates were held by the Fed.")
EARLIER = Source(
    PAGE, "Rates stay", "https://fourth.example.net/e", "2026-11-02", "Interest rates were held by the Fed."
)
HEAD = Source(HEADLINE, "Fed: rates were held after a long debate - Reuters", "", "2026-12-16")


def test_a_fact_says_how_old_it_is_and_that_only_one_site_has_it():
    (checked,) = check_facts([fact(quote="at 3.50-3.75% for now")], [STORY, OTHER])
    assert checked.outlets == ("news.example.com",)
    assert checked.line(TODAY) == (
        '- 2026-12-16 (4 days ago): Rates were held. "at 3.50-3.75% for now" (found only on news.example.com)'
    )
    assert "days ago" not in checked.line() and checked.line().endswith("(news.example.com)")


def test_other_sites_count_if_they_have_the_quote_or_are_named_and_fit():
    named = fact(quote="at 3.50-3.75% for now") | {
        "others": [RETOLD.url, EARLIER.url, OTHER.url, "https://made.up/x", "Fed: rates were held after a long debate"]
    }
    (checked,) = check_facts([named], [STORY, OTHER, COPY, RETOLD, EARLIER, HEAD])
    # One has the same words, one tells the same story, one is a headline. The page from before that day, the page about
    # something else and the invented address don't count.
    assert checked.outlets == ("news.example.com", "second.example.net", "third.example.net", "Reuters")
    assert checked.line(TODAY).endswith("(found on news.example.com, second.example.net, third.example.net, Reuters)")


@pytest.mark.parametrize("others", [None, "x", 5, [None, ""], ["Fed"], {"a": 1}])
def test_odd_lists_of_other_sites_add_nothing(others):
    (checked,) = check_facts([fact(quote="at 3.50-3.75% for now") | {"others": others}], [STORY, RETOLD, HEAD])
    assert checked.outlets == ("news.example.com",)


STRIKE = "Officials said that a strike hit the town at dawn."


def struck(text=STRIKE, published="", typed="2026-12-19"):
    """What the bot notes about a strike when the model says that it was yesterday."""
    page = Source(PAGE, "The town", "https://town.example.org/a", published, text)
    (checked,) = check_facts([fact("The town was hit.", "a strike hit the town at dawn", page.url, typed)], [page])
    return checked


OLD_PAGE = "- 2026-12-19 (1 day ago, not confirmed: the page is from 2025-01-11): The town was hit."
NO_DATE = "- 2026-12-19 (1 day ago, not confirmed: the page has no date): The town was hit."


def test_a_fact_that_is_newer_than_its_page_says_so():
    assert struck(published="2025-01-11").line(TODAY).startswith(OLD_PAGE)
    assert struck(published="2026-12-19").line(TODAY).startswith("- 2026-12-19 (1 day ago): The town was hit.")
    today_about_long_ago = struck(published="2026-12-20", typed="2026-11-02")
    assert today_about_long_ago.line(TODAY).startswith("- 2026-11-02 (48 days ago): ")


@pytest.mark.parametrize(
    "day",
    ["December 19, 2026", "Dec. 19, 2026", "19 December 2026", "the 19th of Dec 2026", "2026-12-19", "12/19/2026",
     "19.12.2026"],
)  # fmt: skip
def test_a_day_that_the_page_names_itself_is_believed(day):
    """A page that is kept up to date often shows the day on which it was first put up."""
    for published in ("", "2021-05-01"):
        assert struck(f"{STRIKE} Last change: {day}.", published).line(TODAY).startswith("- 2026-12-19 (1 day ago): ")


def test_the_date_at_the_top_of_a_site_makes_no_old_story_new():
    """Many sites show today's date above every article, however old it is."""
    page = f"Saturday, December 19, 2026. Home. News. Weather. {'More about the town and its people. ' * 20}{STRIKE}"
    assert struck(page, published="2025-01-11").line(TODAY).startswith(OLD_PAGE)


@pytest.mark.parametrize("text", [STRIKE, f"{STRIKE} It was December 19.", f"{STRIKE} It was December 19, 2025."])
def test_a_day_that_nothing_confirms_says_so(text):
    assert struck(text).line(TODAY).startswith(NO_DATE)


@pytest.mark.parametrize("typed", ["2026-13-45", "yesterday", "", None])
def test_a_day_that_is_no_day_leaves_the_day_of_the_page(typed):
    assert struck(published="2026-12-18", typed=typed).date == "2026-12-18"
    assert struck(typed=typed).line(TODAY).startswith("- undated: The town was hit.")


def test_a_second_look_never_pushes_out_what_the_first_one_found():
    first, second = ([Fact(f"{look} {n}", f"quote of {look} look {n}") for n in range(12)] for look in ("old", "new"))
    kept = added(second, first, [2])
    assert len(kept) == 24 and [fact.claim for fact in kept[:4]] == ["new 0", "old 0", "new 1", "new 2"]
    assert kept[-1].claim == "old 1" and kept[-1].doubtful
    again = added([Fact("told again", "Quote of old look 3")], first, [])
    assert len(again) == 12 and again[0].claim == "told again" and "old 3" not in [fact.claim for fact in again]
