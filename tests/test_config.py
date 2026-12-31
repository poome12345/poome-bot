from forecast_bot.config import PRACTICE, Settings


def test_a_new_bot_stays_in_the_practice_area_until_told_otherwise():
    assert Settings.from_env({}).tournaments == (PRACTICE,)
    assert Settings.from_env({"TOURNAMENTS": "  "}).tournaments == (PRACTICE,)
    assert Settings.from_env({"TOURNAMENTS": "live"}).tournaments == ("live",)
    assert Settings.from_env({"TOURNAMENTS": "a, b"}).tournaments == ("a", "b")


def test_an_unset_variable_arrives_empty_and_means_the_default():
    base = Settings()
    empty = {
        key: "" for key in ("GEMINI_MODEL", "GEMINI_RPM", "BINARY_SHRINK", "WEB_SEARCH", "CLAUDE_MODEL", "WORKERS")
    }
    assert Settings.from_env(empty) == base
    assert base.binary_shrink == 1.0


def test_a_typo_falls_back_to_the_default_instead_of_stopping_the_bot():
    typos = {
        "GEMINI_RPM": "ten",
        "BINARY_SHRINK": "7",
        "WEB_SEARCH": "bing",
        "WORKERS": "-1",
        "RUN_BUDGET_MINUTES": "nan",
    }
    assert Settings.from_env(typos) == Settings()


def test_claude_model_and_effort_only_take_values_that_are_safe_to_pass_on():
    settings = Settings.from_env({"CLAUDE_MODEL": "--bare", "CLAUDE_EFFORT": "max"})
    assert (settings.claude_model, settings.claude_effort) == ("claude-opus-5-6", "medium")
    settings = Settings.from_env({"CLAUDE_MODEL": "claude-sonnet-5-6", "CLAUDE_EFFORT": "Low"})
    assert (settings.claude_model, settings.claude_effort) == ("claude-sonnet-5-6", "low")


def test_the_model_list_has_no_repeats_and_the_fallbacks_can_be_turned_off():
    assert Settings.from_env({"GEMINI_FALLBACK_MODELS": "none"}).models == ("gemini-3.8-flash",)
    assert Settings.from_env({"GEMINI_MODEL": "a", "GEMINI_FALLBACK_MODELS": "b, a, c"}).models == ("a", "b", "c")


def test_secrets_lose_stray_line_breaks_and_never_show_when_settings_are_printed():
    settings = Settings.from_env({"METACULUS_TOKEN": " secret-one\n", "CLAUDE_CODE_OAUTH_TOKEN": "secret-two"})
    assert settings.metaculus_token == "secret-one"
    assert "secret" not in repr(settings)
    assert set(settings.secrets) == {"secret-one", "secret-two"}
