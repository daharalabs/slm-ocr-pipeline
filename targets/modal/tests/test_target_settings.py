"""The settings the Modal target's functions read from their environment."""

from datetime import UTC, datetime

import pytest

from slm_ocr_modal.target.settings import Settings, SettingsError


def test_without_variables_the_limits_are_the_apis_and_there_is_no_deadline() -> None:
    assert Settings.from_env({}) == Settings(
        page_limit=500, max_unfinished=100, stop_at=None
    )


def test_a_variable_that_is_empty_counts_as_not_set() -> None:
    environment = {
        "SLM_OCR_TARGET_PAGE_LIMIT": "",
        "SLM_OCR_TARGET_MAX_UNFINISHED": "",
        "SLM_OCR_TARGET_STOP_AT": "",
    }

    assert Settings.from_env(environment) == Settings.from_env({})


def test_each_variable_sets_its_limit() -> None:
    environment = {
        "SLM_OCR_TARGET_PAGE_LIMIT": "10",
        "SLM_OCR_TARGET_MAX_UNFINISHED": "1",
        "SLM_OCR_TARGET_STOP_AT": "2026-12-26T14:30:00+02:00",
    }

    assert Settings.from_env(environment) == Settings(
        page_limit=10,
        max_unfinished=1,
        stop_at=datetime(2026, 12, 26, 12, 30, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    "variable", ["SLM_OCR_TARGET_PAGE_LIMIT", "SLM_OCR_TARGET_MAX_UNFINISHED"]
)
@pytest.mark.parametrize("value", ["0", "-1", "1.5", "many"])
def test_a_limit_that_is_no_whole_number_from_1_is_refused(
    variable: str, value: str
) -> None:
    with pytest.raises(SettingsError, match=variable):
        Settings.from_env({variable: value})


@pytest.mark.parametrize(
    "value",
    [
        "tomorrow",
        "1782475200",
        # Without a zone it names no moment.
        "2026-12-26T12:30:00",
    ],
)
def test_a_deadline_that_names_no_moment_is_refused(value: str) -> None:
    with pytest.raises(SettingsError, match="SLM_OCR_TARGET_STOP_AT"):
        Settings.from_env({"SLM_OCR_TARGET_STOP_AT": value})
