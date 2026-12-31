import json
import logging
import threading

import pytest
import requests

from forecast_bot import logs, numeric
from forecast_bot.logs import SafeError, describe, scrub


def test_a_failed_page_shows_its_status_but_not_its_address():
    response = requests.Response()
    response.status_code, response.url = 503, "https://example.org/?api_key=PRIVATE"
    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        assert describe(error) == "HTTPError 503"


def test_an_error_is_named_and_placed_but_its_message_stays_out():
    try:
        numeric.check([0.31, 0.32], type("Q", (), {"cdf_size": 3})())
    except numeric.CdfError as error:
        assert describe(error).startswith("CdfError at numeric.py:")
    assert describe(ValueError("probability 31%")) == "ValueError"
    assert describe(SafeError("HTTP 503")) == "HTTP 503"


@pytest.mark.parametrize(
    "key",
    [
        "sk-ant-" "oat01-AbCdEf123456_7890-abcdefgh",
        "AIza" "SyA1234567890abcdefghijklmnopqrstu",
        "ghp_" "abcdefghijklmnopqrstuvwxyz0123456789",
        "0123456789abcdef0123456789abcdef01234567",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl",
        "Bearer abcdefghijklmnopqrstuvwxyz123456",
        "api_key=hunter2hunter2",
        "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF",
    ],
)
def test_anything_shaped_like_a_key_is_cut_out(key):
    cleaned = scrub(f"See {key} for more. The rest stays.")
    assert key not in cleaned and logs.REMOVED in cleaned and "The rest stays." in cleaned


def test_the_bots_own_secrets_are_cut_out_whatever_their_shape():
    assert scrub("it is plainwords indeed", ["plainwords"]) == "it is [removed] indeed"


def test_ordinary_text_and_links_survive():
    text = "Rates held (42%): https://www.reuters.com/markets/2026-12-16-Fed-Holds-Rates-Steady-For-A-Third-Meeting/."
    assert scrub(text) == text


def test_only_our_own_log_lines_are_printed(fresh_logging, capfd):
    logs.setup()
    logging.getLogger("urllib3.connectionpool").warning("retrying /series?api_key=PRIVATE")
    logging.getLogger("forecast_bot.x").info("two questions due")
    thread = threading.Thread(target=lambda: json.loads("PRIVATE"))
    thread.start()
    thread.join()
    out, err = capfd.readouterr()
    assert "two questions due" in err and "JSONDecodeError" in err
    assert "PRIVATE" not in out + err
