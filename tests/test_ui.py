"""Tests de l'interface (Qt hors écran, appels au modèle simulés)."""

import time
from unittest.mock import MagicMock

import pytest
import qgis

from qgis_ai_assistant.llm_client import LLMCancelled, LLMClient

pytestmark = pytest.mark.skipif(not getattr(qgis, "IS_STUB", False),
                                reason="utilise les doublures du module qgis factice")


def wait_until(app, condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def iface():
    from qgis.PyQt.QtWidgets import QMainWindow
    fake = MagicMock()
    fake.activeLayer.return_value = None
    window = QMainWindow()
    fake.mainWindow.return_value = window
    fake.registerMainWindowAction.side_effect = AttributeError
    yield fake
    window.deleteLater()


@pytest.fixture
def widget(qapp, iface, fake_settings):
    from qgis_ai_assistant.main_dialog import AIAssistantWidget
    fake_settings.values.update({"provider": "openai", "api_key": "sk-test",
                                 "model_id": "gpt-test", "confirm_code_execution": False})
    w = AIAssistantWidget(iface, fake_settings)
    w.resize(600, 700)
    w.show()
    yield w
    w.shutdown()
    w.deleteLater()


def test_send_message_streams_and_stores_response(qapp, widget, monkeypatch):
    captured = {}

    def fake_chat(self, messages, stream=False, on_delta=None, should_cancel=None):
        captured["messages"] = messages
        captured["system"] = self.config.system_prompt
        for piece in ("Voici ", "le code :\n```python\nprint(6 * 7)\n```"):
            on_delta(piece)
        return "Voici le code :\n```python\nprint(6 * 7)\n```"

    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    widget.input_field.setPlainText("Calcule 6 fois 7")
    widget._on_send_clicked()
    assert widget.is_busy()
    assert widget.send_button.text() == "Arrêter"

    conv = widget.conversation_manager.current_conversation
    assert wait_until(qapp, lambda: len(conv.messages) == 2)
    assert not widget.is_busy()
    assert captured["messages"] == [{"role": "user", "content": "Calcule 6 fois 7"}]
    assert "Contexte actuel du projet" in captured["system"]
    assert conv.title == "Calcule 6 fois 7"

    # Une bulle par message (pas de doublon lors du renommage automatique)
    view = widget.current_view()
    assert list(view.message_ids()) == [m["id"] for m in conv.messages]

    # La bulle de réponse propose d'exécuter le code
    bubble = view._bubbles[conv.messages[1]["id"]]
    labels = [bubble.actions_layout.itemAt(i).widget().text()
              for i in range(bubble.actions_layout.count())
              if bubble.actions_layout.itemAt(i).widget()]
    assert "▶ Exécuter le code" in labels

    bubble.run_code_requested.emit("print(6 * 7)")
    assert wait_until(qapp, lambda: len(conv.messages) == 3)
    execution = conv.messages[2]
    assert execution["kind"] == "execution"
    assert "42" in execution["content"]
    assert execution["meta"]["success"] is True


def test_failed_execution_offers_fix(qapp, widget):
    conv = widget.conversation_manager.current_conversation
    widget.run_code("raise RuntimeError('oups')")
    message = conv.messages[-1]
    assert message["meta"]["success"] is False
    bubble = widget.current_view()._bubbles[message["id"]]
    texts = [bubble.actions_layout.itemAt(i).widget().text()
             for i in range(bubble.actions_layout.count())
             if bubble.actions_layout.itemAt(i).widget()]
    assert any("correction" in text for text in texts)


def test_stop_generation_keeps_partial_answer(qapp, widget, monkeypatch):
    def slow_chat(self, messages, stream=False, on_delta=None, should_cancel=None):
        on_delta("Début de réponse")
        while not should_cancel():
            time.sleep(0.01)
        raise LLMCancelled()

    monkeypatch.setattr(LLMClient, "chat", slow_chat)
    widget.send_text("Question longue")
    conv = widget.conversation_manager.current_conversation
    assert wait_until(qapp, lambda: widget._live_text == "Début de réponse")
    widget.stop_generation()
    assert not widget.is_busy()
    assert "Réponse interrompue" in conv.messages[-1]["content"]
    assert "Début de réponse" in conv.messages[-1]["content"]


def test_missing_key_shows_error_without_request(qapp, widget, monkeypatch):
    widget.prefs.set("api_key", "")
    monkeypatch.setattr(LLMClient, "chat", lambda *a, **k: pytest.fail("ne doit pas appeler"))
    widget.send_text("Bonjour")
    conv = widget.conversation_manager.current_conversation
    assert conv.messages[-1]["kind"] == "error"
    assert "clé API" in conv.messages[-1]["content"]
    assert not widget.is_busy()


def test_regenerate_replaces_last_answer(qapp, widget, monkeypatch):
    answers = iter(["Première", "Seconde"])
    monkeypatch.setattr(LLMClient, "chat", lambda self, *a, **k: next(answers))
    widget.prefs.set("streaming", False)
    widget.send_text("Question")
    conv = widget.conversation_manager.current_conversation
    assert wait_until(qapp, lambda: len(conv.messages) == 2)
    widget.regenerate_last_response()
    assert wait_until(qapp, lambda: not widget.is_busy())
    assert [m["content"] for m in conv.messages] == ["Question", "Seconde"]


def test_tabs_follow_conversations(qapp, widget):
    manager = widget.conversation_manager
    first = manager.current_conversation
    second = manager.create_conversation("Autre")
    assert widget.current_conv_id() == second.id
    assert widget.tabs.count() == 2
    widget.tabs.setCurrentIndex(widget.tabs.indexOf(widget._views[first.id]))
    assert manager.current_conversation is first
    manager.delete_conversation(second.id)
    assert widget.tabs.count() == 1


def test_project_analysis_and_tools(qapp, widget, monkeypatch):
    from qgis.PyQt.QtWidgets import QInputDialog
    widget._analyze_project()
    conv = widget.conversation_manager.current_conversation
    assert conv.messages[-1]["kind"] == "info"
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("tampon", True))
    widget._show_available_tools()
    assert "native:buffer" in conv.messages[-1]["content"]
    assert conv.llm_history() == []


def test_settings_dialog_save(qapp, iface, fake_settings):
    from qgis_ai_assistant.settings_dialog import AISettingsDialog
    dialog = AISettingsDialog(iface, fake_settings)
    saved = []
    dialog.settings_saved.connect(lambda: saved.append(True))
    dialog.provider_combo.setCurrentIndex(dialog.provider_combo.findData("anthropic"))
    assert dialog.api_url_input.text() == "https://api.anthropic.com/v1"
    assert dialog.model_combo.currentText() == "claude-opus-5-5"
    dialog.api_key_input.setText("sk-ant")
    dialog.model_combo.setEditText("claude-sonnet-5-5")
    dialog.streaming_checkbox.setChecked(False)
    dialog._save_settings()
    assert saved
    assert fake_settings.values["provider"] == "anthropic"
    assert fake_settings.values["model_id"] == "claude-sonnet-5-5"
    assert fake_settings.values["streaming"] is False


def test_settings_dialog_test_connection_does_not_save(qapp, iface, fake_settings, monkeypatch):
    from qgis_ai_assistant.settings_dialog import AISettingsDialog
    monkeypatch.setattr(LLMClient, "chat", lambda self, *a, **k: "OK")
    dialog = AISettingsDialog(iface, fake_settings)
    dialog.api_key_input.setText("sk-nouvelle")
    dialog._test_connection()
    assert wait_until(qapp, lambda: "réussie" in dialog.status_label.text())
    assert "api_key" not in fake_settings.values


def test_plugin_lifecycle(qapp, iface, fake_settings, monkeypatch):
    import qgis_ai_assistant.qgis_ai_assistant as plugin_module
    monkeypatch.setattr(plugin_module, "create_settings", lambda: fake_settings)
    plugin = plugin_module.QGISAIAssistant(iface)
    plugin.initGui()
    plugin.open_assistant()
    assert plugin.dock_widget is not None
    iface.addDockWidget.assert_called_once()

    fake_settings.setValue("display_mode", "dialog")
    plugin._on_settings_saved()
    assert plugin.dock_widget is None and plugin.dialog is not None
    assert plugin.dialog.assistant is plugin.assistant

    plugin.open_settings()
    assert plugin.settings_dialog is not None
    plugin.unload()
    assert plugin.assistant is None and plugin.menu is None


def test_code_confirm_dialog_shows_risks_and_allows_editing(qapp):
    from qgis.PyQt.QtWidgets import QLabel
    from qgis_ai_assistant.main_dialog import CodeConfirmDialog
    dialog = CodeConfirmDialog("import os\nos.remove('a.shp')", ["suppression de fichiers"])
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "suppression de fichiers" in texts
    dialog.editor.setPlainText("print('modifié')")
    assert dialog.code() == "print('modifié')"


def test_markdown_rendering_wraps_code_blocks(qapp):
    from qgis_ai_assistant.main_dialog import markdown_to_html
    html = markdown_to_html("Texte\n\n```python\nprint(1)\n```")
    assert "white-space:pre-wrap" in html
    assert "print(1)" in html
