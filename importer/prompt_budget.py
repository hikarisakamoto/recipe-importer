"""Shared text-token estimate for evidence limits and Ollama prompts (ADR 0006)."""

import math
import re

_LETTER_AFTER_DIGIT = re.compile(r"(?<=[0-9])[A-Za-z]")


def estimated_tokens(text: str) -> int:
    """Count ASCII letters and spaces at 3 per token, other characters at 1 per token.

    Letters directly after digits add another token (e.g. the ``g`` in ``500g``). This
    was conservative on measured inputs (FINDINGS.md §6); Ollama checks the real count.
    """
    letters = sum(char.isascii() and (char.isalpha() or char == " ") for char in text)
    return math.ceil(letters / 3) + len(text) - letters + len(_LETTER_AFTER_DIGIT.findall(text))
