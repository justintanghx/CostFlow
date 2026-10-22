"""One-time English default for new and upgraded device preferences."""

from costflow.db import SettingsDAO
from costflow.services.i18n import LANG_EN, LANG_ZH, set_language

_POLICY_KEY = "ui.language.default_policy"
_POLICY = "english-v1"


def apply_saved_language(db=None):
    language = LANG_EN
    if db is not None:
        settings = SettingsDAO(db)
        if settings.get(_POLICY_KEY) != _POLICY:
            # Old Chinese defaults migrate once. Later explicit choices survive
            # login, restart and future version increments.
            settings.set("ui_language", LANG_EN)
            settings.set(_POLICY_KEY, _POLICY)
        saved = settings.get("ui_language", LANG_EN)
        language = saved if saved in (LANG_EN, LANG_ZH) else LANG_EN
    set_language(language)
    return language


def save_language(db, language):
    if language not in (LANG_EN, LANG_ZH):
        raise ValueError("unsupported UI language")
    if db is not None:
        settings = SettingsDAO(db)
        settings.set("ui_language", language)
        settings.set(_POLICY_KEY, _POLICY)
    set_language(language)
