from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from zebra_print.i18n import SUPPORTED_LANGUAGES, negotiate_language, translate

CATALOG_DIRECTORY = Path(__file__).parents[1] / "src" / "zebra_print" / "static" / "i18n"
PARAMETER = re.compile(r"\{([A-Za-z0-9_]+)\}")


def test_catalog_keys_and_parameters_match_english():
    catalogs = {
        language: json.loads((CATALOG_DIRECTORY / f"{language}.json").read_text(encoding="utf-8"))
        for language in SUPPORTED_LANGUAGES
    }
    english = catalogs["en"]
    for language, messages in catalogs.items():
        assert set(messages) == set(english), language
        for key, message in messages.items():
            assert set(PARAMETER.findall(message)) == set(PARAMETER.findall(english[key])), (language, key)


def test_language_names_include_their_flags():
    english = json.loads((CATALOG_DIRECTORY / "en.json").read_text(encoding="utf-8"))
    expected = {
        "language.en": "🇬🇧 English",
        "language.pl": "🇵🇱 Polski",
        "language.de": "🇩🇪 Deutsch",
        "language.fr": "🇫🇷 Français",
        "language.es": "🇪🇸 Español",
        "language.uk": "🇺🇦 Українська",
    }
    assert {key: english[key] for key in expected} == expected
    for language in SUPPORTED_LANGUAGES:
        catalog = json.loads((CATALOG_DIRECTORY / f"{language}.json").read_text(encoding="utf-8"))
        assert {key: catalog[key] for key in expected} == expected


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("de-AT", "de"),
        ("ja, pl;q=0.8", "pl"),
        ("en;q=0.4, fr;q=0.9", "fr"),
        ("de;q=0.7, pl;q=0.7", "de"),
        ("fr;q=0, uk;q=0.7", "uk"),
        ("fr;q=1.1, pl;q=0.5", "pl"),
        ("xx, ??;q=1", "en"),
        ("", "en"),
    ],
)
def test_accept_language_negotiation(header, expected):
    assert negotiate_language(header) == expected


def test_manual_language_cookie_overrides_browser_and_invalid_value_falls_back():
    assert negotiate_language("de", "other=x; zp_language=pl") == "pl"
    assert negotiate_language("uk", "zp_language=unknown") == "uk"


def test_missing_translation_uses_english_catalog(monkeypatch):
    def catalog_for_test(language):
        return {"known.key": "English fallback"} if language == "en" else {}

    monkeypatch.setattr("zebra_print.i18n._read_catalog", catalog_for_test)
    assert translate("uk", "known.key") == "English fallback"