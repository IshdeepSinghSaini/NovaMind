"""
answer_format.py - Tidy the AI's answer text before it is shown or saved.

In JSON mode, Gemini often writes a list on ONE line:
    "To claim, follow these steps: - Submit your claim. - Attach receipts."
Here such lists become real lines, so every screen (and the saved chat history) shows a proper
bullet list:
    To claim, follow these steps:
    - Submit your claim.
    - Attach receipts.

Careful rules, so normal text is never damaged:
- a dash only starts a list item when it comes right AFTER ':' '.' ';' '!' or '?' and is followed
  by a capital letter, a digit or '(' -> "INR 22,00,000 - 32,00,000" and "Q4 - Planning" stay as they are
- this only changes whitespace and bullet characters, never words or numbers.
"""

import re

_INLINE_BULLET = re.compile(r"(?<=[:.;!?])[ \t]+[-*•][ \t]+(?=[A-Z0-9(])|[ \t]+•[ \t]+")
_LINE_BULLET = re.compile(r"(?m)^[ \t]*[*•][ \t]+")


def tidy_answer(text):
    text = str(text or "").replace("\r\n", "\n")
    text = _INLINE_BULLET.sub("\n- ", text)
    text = _LINE_BULLET.sub("- ", text)               # "* item" and "• item" at the start of a line
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
