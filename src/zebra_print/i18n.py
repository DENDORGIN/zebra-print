"""Shared localization catalog loading and language negotiation."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Mapping

SUPPORTED_LANGUAGES = ("en", "pl", "de", "fr", "es", "uk")
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*\Z")
_QUALITY = re.compile(r"(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)\Z")
_CATALOG_DIRECTORY = Path(__file__).parent / "static" / "i18n"


class LocalizedValueError(ValueError):
    def __init__(self, key: str, params: Mapping[str, object] | None = None) -> None:
        self.key = key
        self.params = dict(params or {})
        super().__init__(translate("en", key, self.params))


class LocalizedOverflowError(OverflowError):
    def __init__(self, key: str, params: Mapping[str, object] | None = None) -> None:
        self.key = key
        self.params = dict(params or {})
        super().__init__(translate("en", key, self.params))


@lru_cache(maxsize=len(SUPPORTED_LANGUAGES))
def _read_catalog(language: str) -> dict[str, str]:
    if language not in SUPPORTED_LANGUAGES:
        language = "en"
    try:
        value = json.loads((_CATALOG_DIRECTORY / f"{language}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        if language != "en":
            return _read_catalog("en")
        return {}
    if not isinstance(value, dict):
        return _read_catalog("en") if language != "en" else {}
    return {key: text for key, text in value.items() if isinstance(key, str) and isinstance(text, str)}


def catalog(language: str) -> dict[str, str]:
    """Return a catalog with missing translations supplied by English."""
    english = _read_catalog("en")
    selected = _read_catalog(language)
    return {**english, **selected}


def translate(language: str, key: str, params: Mapping[str, object] | None = None) -> str:
    """Translate a key and safely leave unknown formatting placeholders intact."""
    message = catalog(language).get(key, _read_catalog("en").get(key, key))
    if not params:
        return message

    class SafeParams(dict[str, object]):
        def __missing__(self, name: str) -> str:
            return "{" + name + "}"

    try:
        return message.format_map(SafeParams(params))
    except (ValueError, TypeError):
        return message


def _manual_language(cookie_header: str) -> str | None:
    for part in cookie_header.split(";"):
        name, separator, value = part.strip().partition("=")
        if separator and name == "zp_language":
            value = value.strip()
            return value if value in SUPPORTED_LANGUAGES else None
    return None


def manual_language(cookie_header: str) -> str | None:
    return _manual_language(cookie_header)


def negotiate_language(accept_language: str, cookie_header: str = "") -> str:
    """Choose manual preference, then the best supported Accept-Language, then English."""
    manual = _manual_language(cookie_header)
    if manual:
        return manual

    preferences: list[tuple[float, int, str]] = []
    for order, entry in enumerate(accept_language[:8192].split(",")):
        parts = entry.strip().split(";")
        tag = parts[0].strip()
        if not tag or not _LANGUAGE_TAG.fullmatch(tag) or len(parts) > 2:
            continue
        quality = 1.0
        if len(parts) == 2:
            parameter = parts[1].strip()
            if not parameter.startswith("q="):
                continue
            raw_quality = parameter[2:].strip()
            if not _QUALITY.fullmatch(raw_quality):
                continue
            quality = float(raw_quality)
        if quality <= 0:
            continue
        language = tag.split("-", 1)[0].lower()
        if language in SUPPORTED_LANGUAGES:
            preferences.append((quality, order, language))

    if preferences:
        preferences.sort(key=lambda preference: (-preference[0], preference[1]))
        return preferences[0][2]
    return "en"