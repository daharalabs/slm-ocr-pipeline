"""The headers of a run, and what of them is hidden in what it prints."""

import pytest

from slm_ocr.pipeline.settings import SettingsError
from slm_ocr_contract.suite import headers

VARIABLE = "SLM_OCR_CONTRACT_HEADERS"


def test_the_options_come_first_and_win_over_the_variable_in_any_case() -> None:
    given = headers.given(
        ["Key: one", "key:two"],
        {VARIABLE: "KEY: from-the-variable\n\nOther:  kept \n"},
    )

    assert given == [("Key", "one"), ("key", "two"), ("Other", "kept")]


@pytest.mark.parametrize("environ", [{}, {VARIABLE: ""}, {VARIABLE: "\n \n"}])
def test_without_the_variable_only_the_options_are_given(
    environ: dict[str, str],
) -> None:
    assert headers.given([], environ) == []


def test_a_variable_that_cannot_be_read_is_refused_without_its_value() -> None:
    with pytest.raises(SettingsError) as refusal:
        headers.given([], {VARIABLE: "planted-token-9f8e7d6c5b4a"})

    assert VARIABLE in str(refusal.value)
    assert "planted" not in str(refusal.value)


@pytest.mark.parametrize(
    ("value", "text", "shown"),
    [
        ("planted-token", "got 'planted-token' back", "got '<hidden>' back"),
        ("Bearer planted-token", "Bearer planted-token", "<hidden>"),
        # The token alone, as a message may quote it.
        ("Bearer planted-token", "no planted-token here", "no <hidden> here"),
        # Too short to be a token, and hidden it would blank ordinary words.
        ("500", "answered 500", "answered 500"),
        ("   ", "as    it is", "as    it is"),
    ],
)
def test_a_header_s_value_is_hidden(value: str, text: str, shown: str) -> None:
    assert headers.hidden(text, [("Name", value)]) == shown


@pytest.mark.parametrize(
    ("value", "text", "shown"),
    [
        ("planted-token", "{'d': 'planted-tok...'}", "{'d': '<hidden>...'}"),
        ("planted-token", "{'d': '...ted-token'}", "{'d': '...<hidden>'}"),
        ("planted-token", "plan...oken", "<hidden>...<hidden>"),
        # The token alone, cut.
        ("Bearer planted-token", "got planted-t... back", "got <hidden>... back"),
        # Fewer characters than a value that is hidden at all.
        ("planted-token", "pla...ken", "pla...ken"),
    ],
)
def test_what_a_shortened_text_keeps_of_a_value_is_hidden(
    value: str, text: str, shown: str
) -> None:
    assert headers.hidden(text, [("Name", value)]) == shown
