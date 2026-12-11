"""Last line of defense: block any prompt that still contains raw sensitive data.

Ingest already redacts everything, so this should never fire. It exists in
case a future bug, a new log format or user input lets something slip through.
"""
import re

from logsleuth.redactor import find_spans

TOKEN = re.compile(r"<[a-z_]+:[0-9a-f]+>")


class PromptBlocked(Exception):
    """Raised when a prompt would send sensitive data to the model."""


def check_prompt(text: str) -> None:
    """Raise PromptBlocked if text contains anything the redactor would catch."""
    # Our own tokens are safe; remove them so their hex can't cause false alarms.
    found = find_spans(TOKEN.sub("", text))
    if found:
        kinds = ", ".join(sorted({kind for _, _, kind in found}))
        raise PromptBlocked(f"Blocked: the prompt contains unredacted {kinds}")
