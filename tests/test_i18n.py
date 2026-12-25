"""Tests de la traduction anglaise de l'interface."""

import os
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
I18N = os.path.join(ROOT, "assistant_ia_qgis", "i18n")
TS = os.path.join(I18N, "qgis_ai_assistant_en.ts")
QM = os.path.join(I18N, "qgis_ai_assistant_en.qm")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import i18n_update  # noqa: E402


def ts_messages():
    for context in ET.parse(TS).getroot().iter("context"):
        for message in context.iter("message"):
            translation = message.find("translation")
            yield context.findtext("name"), message.findtext("source"), translation


def test_every_interface_text_is_translated():
    strings = i18n_update.extract()
    translations = i18n_update.read_ts(TS)
    missing = [key for key in strings if key not in translations]
    assert not missing, f"Textes sans traduction (lancer scripts/i18n_update.py) : {missing[:5]}"
    assert not i18n_update.check_placeholders(strings, translations)


def test_ts_has_no_unfinished_or_stale_entries():
    strings = set(i18n_update.extract())
    for context, source, translation in ts_messages():
        assert (context, source) in strings, f"Texte obsolète : [{context}] {source!r}"
        assert translation is not None and translation.get("type") is None


@pytest.fixture
def english(qapp):
    from qgis.PyQt.QtCore import QCoreApplication, QTranslator
    translator = QTranslator()
    assert translator.load(QM)
    QCoreApplication.installTranslator(translator)
    yield
    QCoreApplication.removeTranslator(translator)


def test_compiled_qm_matches_ts(english):
    from qgis.PyQt.QtCore import QCoreApplication
    for context, source, translation in ts_messages():
        assert QCoreApplication.translate(context, source) == translation.text, \
            "Le fichier .qm n'est pas à jour : recompiler avec scripts/i18n_update.py"


def test_interface_and_messages_in_english(english, qapp, fake_settings):
    from unittest.mock import MagicMock
    from assistant_ia_qgis.llm_client import LLMClient, LLMConfig, LLMError
    from assistant_ia_qgis.main_dialog import AIAssistantWidget

    with pytest.raises(LLMError, match="The API key is not configured"):
        LLMClient(LLMConfig(provider="openai", api_key="", model="m")).check_config()

    iface = MagicMock()
    iface.activeLayer.return_value = None
    widget = AIAssistantWidget(iface, fake_settings)
    try:
        assert widget.send_button.text() == "Send"
        assert widget.context_checkbox.text() == "Project context"
        labels = [a.text() for a in widget.suggestions_button.menu().actions()]
        assert labels[0] == "Summarize the project"
    finally:
        widget.shutdown()
        widget.deleteLater()


@pytest.mark.parametrize("locale,expected", [
    ("fr_FR", None), ("fr", None), ("en_US", "en"), ("en", "en"), ("de_DE", "en"),
    ("es", "en"), ("", "en"),
])
def test_translation_file_follows_qgis_language(locale, expected):
    from assistant_ia_qgis.qgis_ai_assistant import translation_file
    path = translation_file(os.path.join(ROOT, "assistant_ia_qgis"), locale)
    if expected is None:
        assert path is None
    else:
        assert path.endswith(f"qgis_ai_assistant_{expected}.qm") and os.path.exists(path)
