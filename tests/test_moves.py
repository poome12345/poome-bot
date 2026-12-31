from datetime import UTC, datetime

import pytest

from forecast_bot.facts import Fact
from forecast_bot.moves import chance, worked_out

TODAY = datetime(2026, 11, 24, 15, tzinfo=UTC)  # a Tuesday
QUOTED = Fact("It jumped.", "traded as high as $171.50 and last traded at $165.05", "2026-11-23", "https://a.example/x")
MOVE = {"now": 165.05, "needed": 184, "direction": "up", "any_time": True, "last_day": "2026-11-30",
        "usual_daily_percent": 3.5, "weekends": False}  # fmt: skip


def test_the_chance_of_a_move_shrinks_with_its_size_and_grows_with_time():
    near, far = chance(100, 102, 0.02, 4, True, True), chance(100, 110, 0.02, 4, True, True)
    assert near == pytest.approx(0.62, abs=0.01) and far == pytest.approx(0.017, abs=0.002)
    assert chance(100, 110, 0.02, 40, True, True) > far
    assert chance(100, 98, 0.02, 4, False, True) == pytest.approx(chance(98, 100, 0.02, 4, True, True))
    # Ending beyond a level is half as likely as touching it, and a level that is passed already will probably hold.
    assert chance(100, 110, 0.02, 4, True, False) == pytest.approx(far / 2)
    assert chance(110, 100, 0.02, 4, True, False) > 0.98


def test_a_move_is_put_into_words_with_the_days_counted_from_the_price():
    text = worked_out(MOVE, [QUOTED], TODAY)
    assert "From 165.05 (on 2026-11-23) to 184 is a move of +11.5%, with 5 trading days for it." in text
    assert "about 16%" in text
    old = Fact("", QUOTED.quote, "2026-11-13", QUOTED.url)
    assert "with 11 trading days" in worked_out(MOVE, [old], TODAY)
    assert "with 7 trading days" in worked_out(MOVE | {"weekends": True}, [QUOTED], TODAY)
    assert "ends at or above 184 is about 8%" in worked_out(MOVE | {"any_time": False}, [QUOTED], TODAY)


def test_numbers_may_come_as_text_and_prices_may_be_written_with_commas():
    quoted = Fact("", "the index closed at 7,223.40 points", "2026-11-23", "https://a.example/x")
    move = MOVE | {"now": "7,223.4", "needed": "$6,800", "direction": "Down", "usual_daily_percent": "1%"}
    assert "From 7,223.4 (on 2026-11-23) to 6,800 is a move of -5.9%" in worked_out(move, [quoted], TODAY)


@pytest.mark.parametrize(
    "change",
    [
        {"now": 150},  # not in any checked quote
        {"now": None}, {"now": 0}, {"now": "nan"}, {"needed": -5}, {"needed": 1840}, {"needed": 160},
        {"direction": "sideways"}, {"last_day": "soon"}, {"last_day": "2026-11-20"}, {"usual_daily_percent": 0},
        {"usual_daily_percent": 80},
    ],
)  # fmt: skip
def test_numbers_that_make_no_sense_give_nothing(change):
    assert worked_out(MOVE | change, [QUOTED], TODAY) == ""


@pytest.mark.parametrize("raw", [None, "null", [], {}, 5])
def test_no_move_gives_nothing(raw):
    assert worked_out(raw, [QUOTED], TODAY) == ""


def test_an_unverified_price_is_never_used():
    assert worked_out(MOVE, [Fact("It last traded at $165.05.")], TODAY) == ""
