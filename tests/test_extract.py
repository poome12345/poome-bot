import pytest

from forecast_bot import extract
from forecast_bot.prompts import PERCENTILES

from .fakes import question


def test_probability_takes_the_last_line():
    assert extract.probability("Earlier I said Probability: 80%.\nProbability: 35%") == 0.35


def test_probability_missing_raises():
    with pytest.raises(extract.ExtractionError):
        extract.probability("I think it is likely.")


def test_options_are_normalised_and_accept_markdown():
    text = "Reasoning...\n- **Red**: 50%\nGreen: 30%\n* Blue: 30%"
    result = extract.option_probabilities(text, ("Red", "Green", "Blue"))
    assert result == pytest.approx({"Red": 50 / 110, "Green": 30 / 110, "Blue": 30 / 110})


def test_options_missing_one_raises():
    with pytest.raises(extract.ExtractionError):
        extract.option_probabilities("Red: 50%\nGreen: 50%", ("Red", "Green", "Blue"))


def answer(values):
    return "\n".join(f"Percentile {p:g}: {v}" for p, v in zip(PERCENTILES, values, strict=True))


def test_percentiles_read_scales_and_separators():
    values = ["1,200", "1.5k", "2k", "$2,500", "3 thousand", "4k", "5k", "6.5k", "7k"]
    result = extract.percentiles(answer(values), question("numeric"))
    assert result[2.5] == 1200 and result[5] == 1500 and result[50] == 3000 and result[97.5] == 7000


def test_a_spaced_letter_is_a_unit_not_a_scale():
    values = ["12 m"] * len(PERCENTILES)
    assert extract.percentiles(answer(values), question("numeric"))[50] == 12


def test_date_percentiles():
    values = [f"2027-0{i}-15" for i in range(1, 10)]
    result = extract.percentiles(answer(values), question("date"))
    assert result[2.5] < result[97.5]


def test_missing_percentile_raises():
    with pytest.raises(extract.ExtractionError):
        extract.percentiles("Percentile 50: 3", question("numeric"))


def test_the_last_base_rate_line_wins_and_decimals_work():
    assert extract.base_rate("Base rate: 40%. After thought:\nBase rate: 12.5%") == 0.125
    assert extract.base_rate("no estimate here") is None


def test_an_unreadable_answer_is_never_quoted_in_the_error():
    for text, kind in (("Percentile 2.5: about PRIVATE", "numeric"), ("Percentile 2.5: PRIVATE", "date")):
        with pytest.raises(extract.ExtractionError) as error:
            extract.percentiles(text, question(kind))
        assert "PRIVATE" not in str(error.value)
