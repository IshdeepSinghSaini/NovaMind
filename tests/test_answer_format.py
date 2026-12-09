"""
test_answer_format.py - Tidying the AI's answer text (one-line "- a - b" lists become real lines),
without ever damaging normal text.
"""

import re

import pytest

from rag.answer_format import tidy_answer


def test_a_list_written_on_one_line_becomes_real_lines():
    text = "To claim, follow these steps: - Ensure the trip is approved. - Submit your claim within 30 days."
    assert tidy_answer(text) == ("To claim, follow these steps:\n- Ensure the trip is approved.\n"
                                 "- Submit your claim within 30 days.")


@pytest.mark.parametrize("text, expected", [
    ("You get: • 24 days of leave • 10 days of sick leave", "You get:\n- 24 days of leave\n- 10 days of sick leave"),
    ("Steps: * Open the portal. * Click Submit.", "Steps:\n- Open the portal.\n- Click Submit."),
    ("Rules: - 12 characters minimum. - 90 day expiry.", "Rules:\n- 12 characters minimum.\n- 90 day expiry."),
    ("Note: - (optional) add a receipt.", "Note:\n- (optional) add a receipt."),
])
def test_other_bullet_styles_work_too(text, expected):
    assert tidy_answer(text) == expected


@pytest.mark.parametrize("text", [
    "The range is INR 22,00,000 - 32,00,000 per year.",       # a dash between numbers
    "Q4 - Planning starts in October.",                       # a dash in a title
    "Use the NovaSecure VPN - it is required at home.",       # a dash inside a sentence
    "Open 8:00 AM - 8:00 PM on working days.",
    "Employees get 24 days of paid annual leave.",
    "Costs INR 5,00,000. Approval needed.",
])
def test_normal_text_is_never_damaged(text):
    assert tidy_answer(text) == text


def test_lines_that_already_look_right_stay_that_way():
    text = "Steps:\n- Open the portal.\n- Submit the claim."
    assert tidy_answer(text) == text and tidy_answer(tidy_answer(text)) == text


def test_stars_and_bullets_at_the_start_of_a_line_become_dashes():
    assert tidy_answer("Steps:\n* One\n• Two\n- Three") == "Steps:\n- One\n- Two\n- Three"


def test_whitespace_is_tidied_but_words_and_numbers_are_not_changed():
    assert tidy_answer("  Line one.   \n\n\n\n  Line two.  \r\n") == "Line one.\n\n  Line two."


@pytest.mark.parametrize("empty", [None, "", "   \n\t "])
def test_nothing_in_nothing_out(empty):
    assert tidy_answer(empty) == ""


def test_numbers_and_words_survive_unchanged():
    text = "Limits: - INR 7,000 per night in metro cities. - USD 180 per night abroad. - 30 days to claim."
    words = lambda s: re.findall(r"[A-Za-z0-9,.:]+", s)   # noqa: E731  (the dashes are not words)
    assert words(tidy_answer(text)) == words(text)        # same words and numbers, in the same order
