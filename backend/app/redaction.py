"""Per-task redaction for observations, event payloads, URLs and evidence."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SENSITIVE_QUERY_KEY = re.compile(
    r"(pass(word|wd)?|pwd|secret|token|api[_-]?key|auth|session|cookie|email|e-mail|full[_-]?name|"
    r"first[_-]?name|last[_-]?name|student[_-]?id|phone|address|ssn|social[_-]?security|card|cvv|cvc|iban|account)",
    re.I,
)
URL_RE = re.compile(r"^https?://", re.I)


class Redactor:
    def __init__(self) -> None:
        self._secrets: set[str] = set()

    def add_secret(self, value: str | None) -> None:
        if value is None:
            return
        text = str(value)
        if text and text.strip():
            self._secrets.add(text)
            stripped = text.strip()
            if stripped:
                self._secrets.add(stripped)

    def redact_text(self, value: str) -> str:
        if not value or not self._secrets:
            return value
        result = value
        for secret in sorted(self._secrets, key=len, reverse=True):
            if secret in result:
                result = result.replace(secret, "[REDACTED]")
        return result

    def redact_url(self, value: str) -> str:
        text = self.redact_text(value)
        try:
            parts = urlsplit(text)
            if not parts.query:
                return text
            pairs = parse_qsl(parts.query, keep_blank_values=True)
            changed = False
            clean: list[tuple[str, str]] = []
            for key, item in pairs:
                if SENSITIVE_QUERY_KEY.search(key) and item != "[REDACTED]":
                    changed = True
                    clean.append((key, "[REDACTED]"))
                else:
                    clean.append((key, item))
            if not changed:
                return text
            return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(clean), parts.fragment))
        except ValueError:
            return text

    def redact_obj(self, value: Any) -> Any:
        if isinstance(value, str):
            if URL_RE.match(value):
                return self.redact_url(value)
            return self.redact_text(value)
        if isinstance(value, list):
            return [self.redact_obj(item) for item in value]
        if isinstance(value, tuple):
            return [self.redact_obj(item) for item in value]
        if isinstance(value, dict):
            return {key: self.redact_obj(item) for key, item in value.items()}
        return value
