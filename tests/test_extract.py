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
    result = extract.percentiles(answer(values), question("numeric", upper=10_000))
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


# Questions like those of a real round, with every way in which a model may write the same number.
JOBS = question("numeric", lower=0, upper=250, unit="thousand jobs", open_lower=True, open_upper=True)
CLAIMS = question("numeric", lower=140, upper=260, unit="k claims", open_lower=True, open_upper=True)
CHIPS = question("numeric", lower=400, upper=700, unit="NT$bn", open_lower=False, open_upper=False)
LOCKED = question("numeric", lower=150e6, upper=800e6, unit="$", open_lower=False, open_upper=True)
WAGES = question("numeric", lower=-2, upper=3, unit="%", open_lower=True, open_upper=True)
SNOW = question("numeric", lower=80, upper=250, unit="cm", open_lower=False, open_upper=False)
STEEL = question("numeric", lower=0, upper=20_000, unit="t", open_lower=False, open_upper=True)  # tonnes, no trillions
DEPTH = question("numeric", lower=5, upper=60, unit="m", open_lower=False, open_upper=False)


@pytest.mark.parametrize(
    ("asked", "written", "meant"),
    [
        (JOBS, "72", 72), (JOBS, "72 thousand", 72), (JOBS, "72k", 72), (JOBS, "72,000", 72),
        (JOBS, "0.072 million", 72), (JOBS, "9000", 9),  # written out in full: nine thousand jobs
        (CLAIMS, "188", 188), (CLAIMS, "188k claims", 188), (CLAIMS, "188 k claims", 188), (CLAIMS, "188,000", 188),
        (CHIPS, "572", 572), (CHIPS, "NT$572bn", 572), (CHIPS, "572 billion", 572), (CHIPS, "0.572 trillion", 572),
        (LOCKED, "4.1e+08", 410e6), (LOCKED, "4.1E8", 410e6), (LOCKED, "$410M", 410e6), (LOCKED, "410 million", 410e6),
        (LOCKED, "410,000,000", 410e6),
        (WAGES, "-0.3", -0.3), (WAGES, "\u22120.3%", -0.3), (WAGES, "\u20130.3", -0.3), (WAGES, "+0.3%", 0.3),
        (WAGES, ".3", 0.3),
        (SNOW, "123cm", 123), (SNOW, "~123 cm", 123), (SNOW, "**123**", 123), (SNOW, "123-130", 123),
        (DEPTH, "12m", 12), (DEPTH, "12 m", 12),
        (STEEL, "7.5 thousand", 7500), (STEEL, "7.5k", 7500), (STEEL, "7500 t", 7500),
    ],
)  # fmt: skip
def test_a_number_is_read_however_it_is_written(asked, written, meant):
    assert extract.percentiles(answer([written] * len(PERCENTILES)), asked)[50] == pytest.approx(meant)


def test_one_answer_is_read_in_one_way():
    values = ["0.9 million", "0.95 million", "1 million", "1.1 million", "1.2 million", "1.3 million", "1.4 million",
              "1500 thousand", "1.6 million"]  # fmt: skip
    asked = question("numeric", lower=0, upper=5000, unit="thousand visitors")
    assert extract.percentiles(answer(values), asked) == pytest.approx(
        dict(zip(PERCENTILES, (900, 950, 1000, 1100, 1200, 1300, 1400, 1500, 1600), strict=True))
    )


@pytest.mark.parametrize(
    ("asked", "written"),
    [
        (LOCKED, "4.1"), (JOBS, "9,000,000"),  # thousands of times off
        (WAGES, "425"), (question("numeric", lower=3.75, upper=4.75, unit="%", open_lower=True), "0.0425"),  # 100 times
        (SNOW, "20"), (CHIPS, "900"), (question("date"), "2019-05-01"),  # far past a closed end
    ],
)  # fmt: skip
def test_numbers_that_can_not_be_meant_for_the_range_are_refused(asked, written):
    with pytest.raises(extract.ExtractionError, match="do not fit"):
        extract.percentiles(answer([written] * len(PERCENTILES)), asked)


@pytest.mark.parametrize(
    ("asked", "written", "meant"),
    [
        (question("numeric", lower=-100_000, upper=300_000), "250K", 250_000),  # a small number would lie deeper
        (question("numeric", lower=0, upper=1_000_000, open_upper=False), "1.1 million", 1_100_000),
        (question("numeric", lower=0, upper=3_000, unit="thousand", open_upper=False), "3,050", 3_050),
        (question("numeric", lower=-100, upper=400, unit="thousand jobs"), "5 thousand", 5),
        (question("numeric", lower=1e9, upper=5e9, unit="$"), "3.2 bn", 3.2e9),
        (question("numeric", lower=10, upper=16, unit="mb/d"), "13.5 million", 13.5),
        (question("numeric", lower=1, upper=5, unit="%"), "0", 0),
        (JOBS, "600", 600), (JOBS, "-400", -400), (WAGES, "30", 30), (CHIPS, "720", 720),
    ],
)  # fmt: skip
def test_a_right_number_is_neither_refused_nor_moved(asked, written, meant):
    assert extract.percentiles(answer([written] * len(PERCENTILES)), asked)[50] == pytest.approx(meant)


def test_a_date_long_after_an_open_end_is_a_forecast_like_any_other():
    """Every model may say that it happens later than the range, and then this bot has to say so too."""
    asked = question("date", open_upper=True)
    assert extract.percentiles(answer(["2031-03-01"] * len(PERCENTILES)), asked)[50] > asked.upper


def test_no_spelling_moves_a_number_whatever_the_range():
    ranges = [(0, 250), (-100, 400), (50, 120), (4.05, 4.4), (0, 1200), (10_000, 14_500), (150e6, 800e6), (-3e5, 1e5)]
    for low, high in ranges:
        for unit, one in (("", 1), ("$", 1), ("%", 1), ("thousand jobs", 1e3), ("NT$bn", 1e9), ("t", 1), ("mb/d", 1)):
            for place in (-0.3, 0.02, 0.3, 0.6, 0.98, 1.4):
                asked = question("numeric", lower=low, upper=high, unit=unit)
                meant = low + place * (high - low)
                spelled = [f"{meant:.9g}", f"{meant:,.9g}", f"{meant:.8e}", f"{meant:.9g} {unit}", f"{meant:.9g}{unit}"]
                if one > 1:
                    word, letters = {1e3: ("thousand", "k"), 1e9: ("billion", "bn")}[one]
                    spelled += [f"{meant:.9g} {word}", f"{meant:.9g}{letters}"]
                elif abs(meant) >= 1e4:
                    spelled += [f"{meant / 1e3:.9g} thousand", f"{meant / 1e6:.9g} million", f"{meant / 1e3:.9g}k"]
                for written in spelled:
                    read = extract.percentiles(answer([written] * len(PERCENTILES)), asked)[50]
                    assert read == pytest.approx(meant, rel=1e-6), (low, high, unit, written)
