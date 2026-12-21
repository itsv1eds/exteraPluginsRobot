import json
from pathlib import Path

from bot.languages import SUPPORTED_LANGUAGES, language_fallbacks

DEFAULT_LANGUAGE = "ru"
TEXTS: dict[str, dict[str, str]] = {}

_LOCALES_DIR = Path(__file__).parent / "locales"

for _language in SUPPORTED_LANGUAGES:
    for _folder in (_LOCALES_DIR, _LOCALES_DIR / "rules", _LOCALES_DIR / "info"):
        _locale_path = _folder / f"{_language}.json"
        if not _locale_path.exists():
            continue
        _translations = json.loads(_locale_path.read_text(encoding="utf-8"))
        for _key, _value in _translations.items():
            if not isinstance(_value, str):
                raise ValueError(f"Invalid translation: {_language}:{_key}")
            if _language in TEXTS.setdefault(_key, {}):
                raise ValueError(f"Duplicate translation: {_language}:{_key}")
            TEXTS[_key][_language] = _value


def t(key: str, lang: str = DEFAULT_LANGUAGE, /, **kwargs) -> str:
    texts = TEXTS.get(key, {})
    text = next((texts[language] for language in language_fallbacks(lang) if texts.get(language)), key)
    if kwargs:
        try:
            return text.format(**kwargs)
        except KeyError:
            return text
    return text
