from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from app.models import GroupRule


@dataclass(frozen=True)
class GroupMatchResult:
    group_id: int | None
    group_name: str
    is_free: bool


def match_email_to_group(email: str, rules: Iterable[GroupRule]) -> GroupMatchResult:
    """Match a 3x-ui client email to a GroupRule by priority.

    Supports:
    - prefix: matches `<pattern>` followed by separator (`_`, `-`, `.`, ` `, `:`) or exact match,
      or starts with `<pattern>` case-insensitively.
    - suffix: matches separator + `<pattern>` at the end, or ends with `<pattern>` case-insensitively.
    - regex: Python regular expression search (case-insensitive).
    """
    clean_email = (email or "").strip()
    if not clean_email:
        return GroupMatchResult(group_id=None, group_name="Ungrouped", is_free=False)

    sorted_rules = sorted(rules, key=lambda r: (r.priority, r.id))
    lower_email = clean_email.lower()

    for rule in sorted_rules:
        pattern = (rule.pattern or "").strip()
        if not pattern:
            continue

        if rule.match_type == "prefix":
            pat_lower = pattern.lower()
            if lower_email == pat_lower or lower_email.startswith(pat_lower):
                # Avoid false positives like "AI" matching "Aiden" unless pattern ends with separator
                # or the next char is a separator or digit.
                if len(lower_email) == len(pat_lower):
                    return GroupMatchResult(rule.id, rule.name, rule.is_free)
                next_char = lower_email[len(pat_lower)]
                if pattern[-1] in ("_", "-", ".", ":", " ") or next_char in ("_", "-", ".", ":", " ", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
                    return GroupMatchResult(rule.id, rule.name, rule.is_free)

        elif rule.match_type == "suffix":
            pat_lower = pattern.lower()
            if lower_email == pat_lower or lower_email.endswith(pat_lower):
                if len(lower_email) == len(pat_lower):
                    return GroupMatchResult(rule.id, rule.name, rule.is_free)
                prev_char = lower_email[len(lower_email) - len(pat_lower) - 1]
                if pattern[0] in ("_", "-", ".", ":", " ") or prev_char in ("_", "-", ".", ":", " "):
                    return GroupMatchResult(rule.id, rule.name, rule.is_free)

        elif rule.match_type == "regex":
            try:
                if re.search(pattern, clean_email, re.IGNORECASE):
                    return GroupMatchResult(rule.id, rule.name, rule.is_free)
            except re.error:
                continue

    return GroupMatchResult(group_id=None, group_name="Ungrouped", is_free=False)
