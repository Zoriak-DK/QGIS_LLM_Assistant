"""Tests de l'interface (Qt hors écran, appels au modèle simulés)."""

import time
from unittest.mock import MagicMock

import pytest
import qgis

from assistant_ia_qgis.llm_client import LLMCancelled, LLMClient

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
    from assistant_ia_qgis.main_dialog import AIAssistantWidget
    fake_settings.values.update({"provider": "openai", "api_key": "sk-test",
                                 "model_id": "gpt-test", "confirm_code_execution": False,
                                 "enable_tools": False})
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
    from assistant_ia_qgis.settings_dialog import AISettingsDialog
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
    from assistant_ia_qgis.settings_dialog import AISettingsDialog
    monkeypatch.setattr(LLMClient, "chat", lambda self, *a, **k: "OK")
    dialog = AISettingsDialog(iface, fake_settings)
    dialog.api_key_input.setText("sk-nouvelle")
    dialog._test_connection()
    assert wait_until(qapp, lambda: "réussie" in dialog.status_label.text())
    assert "api_key" not in fake_settings.values


def test_plugin_lifecycle(qapp, iface, fake_settings, monkeypatch):
    import assistant_ia_qgis.qgis_ai_assistant as plugin_module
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
    from assistant_ia_qgis.main_dialog import CodeConfirmDialog
    dialog = CodeConfirmDialog("import os\nos.remove('a.shp')",
                               ["accès ou modification de fichiers"])
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "accès ou modification de fichiers" in texts
    dialog.editor.setPlainText("print('modifié')")
    assert dialog.code() == "print('modifié')"


def test_markdown_rendering_wraps_code_blocks(qapp):
    from assistant_ia_qgis.main_dialog import markdown_to_html
    html = markdown_to_html("Texte\n\n```python\nprint(1)\n```")
    assert "white-space:pre-wrap" in html
    assert "print(1)" in html


# -- Sécurité ------------------------------------------------------------------

def test_markdown_rendering_drops_images(qapp):
    from assistant_ia_qgis.main_dialog import markdown_to_html, strip_images
    html = markdown_to_html("Voir ![carte](file://serveur/partage/a.png) ici")
    assert "<img" not in html
    assert "[carte]" in html
    assert strip_images("<p><IMG SRC='//10.0.0.1/x.png'></p>") == "<p>[image]</p>"


def test_links_are_filtered_and_confirmed(qapp, monkeypatch):
    from qgis.PyQt.QtGui import QDesktopServices
    from qgis.PyQt.QtWidgets import QMessageBox
    from assistant_ia_qgis import main_dialog
    opened, warnings = [], []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a))
    answers = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.pop(0))

    for url in ("file:///C:/Windows/System32/calc.exe", "\\\\serveur\\partage\\x",
                "javascript:alert(1)", "smb://serveur/partage"):
        assert main_dialog.open_link_safely(url) is False
    assert len(warnings) == 4 and opened == []

    answers.append(QMessageBox.StandardButton.No)
    assert main_dialog.open_link_safely("https://qgis.org") is False
    answers.append(QMessageBox.StandardButton.Yes)
    assert main_dialog.open_link_safely("https://qgis.org/doc") is True
    assert [u.toString() for u in opened] == ["https://qgis.org/doc"]


def test_message_links_do_not_open_automatically(qapp, widget):
    conv = widget.conversation_manager.current_conversation
    widget.conversation_manager.add_message(conv.id, "[lien](file:///etc/passwd)",
                                            is_user=False, fmt="markdown")
    bubble = widget.current_view()._bubbles[conv.messages[-1]["id"]]
    assert not bubble.body.openExternalLinks()


def test_confirm_dialog_defaults_to_cancel(qapp):
    from assistant_ia_qgis.main_dialog import CodeConfirmDialog
    dialog = CodeConfirmDialog("print(1)", [])
    assert dialog.cancel_button.isDefault()
    assert not dialog.run_button.isDefault()


def test_risky_code_always_requires_confirmation(qapp, widget, monkeypatch):
    from assistant_ia_qgis import main_dialog
    shown = []

    def fake_exec(self):
        shown.append(self)
        return 0  # L'utilisateur annule

    monkeypatch.setattr(main_dialog.CodeConfirmDialog, "exec", fake_exec)
    conv = widget.conversation_manager.current_conversation
    assert widget.prefs.get_bool("confirm_code_execution") is False
    widget.run_code("import subprocess\nprint('non')")
    assert len(shown) == 1
    assert conv.messages == []  # rien n'a été exécuté
    widget.run_code("print('sans risque')")
    assert len(shown) == 1 and conv.messages[-1]["kind"] == "execution"


def test_imported_code_cannot_be_run(qapp, widget, tmp_path):
    import json
    path = tmp_path / "conv.json"
    path.write_text(json.dumps({"conversation": {"title": "Importée", "messages": [
        {"content": "Voici :\n```python\nprint(1)\n```", "is_user": False,
         "format": "markdown", "kind": "chat"}]}}), encoding="utf-8")
    conv = widget.conversation_manager.import_conversation(str(path))
    view = widget._views[conv.id]
    widget.tabs.setCurrentWidget(view)
    qapp.processEvents()
    bubble = view._bubbles[conv.messages[0]["id"]]
    texts = [bubble.actions_layout.itemAt(i).widget().text()
             for i in range(bubble.actions_layout.count())
             if bubble.actions_layout.itemAt(i).widget()]
    assert "▶ Exécuter le code" not in texts
    assert "Copier le code" in texts


def test_settings_dialog_encrypts_key_and_warns_on_http(qapp, iface, fake_settings,
                                                         auth_manager):
    from assistant_ia_qgis.config import AUTHCFG_SETTING
    from assistant_ia_qgis.settings_dialog import AISettingsDialog
    dialog = AISettingsDialog(iface, fake_settings)
    dialog.show()
    dialog.api_url_input.setText("http://api.example.com/v1")
    assert dialog.url_warning_label.isVisibleTo(dialog)
    dialog.api_url_input.setText("http://localhost:11434/v1")
    assert not dialog.url_warning_label.isVisibleTo(dialog)
    dialog.api_key_input.setText("sk-chiffree")
    dialog._save_settings()
    assert "api_key" not in fake_settings.values
    assert auth_manager.configs[fake_settings.values[AUTHCFG_SETTING]]["password"] \
        == "sk-chiffree"

    reopened = AISettingsDialog(iface, fake_settings)
    assert reopened.api_key_input.text() == "sk-chiffree"
    assert "chiffrée" in reopened.key_storage_label.text()


def test_disabling_confirmation_asks_for_acknowledgement(qapp, iface, fake_settings,
                                                         monkeypatch):
    from qgis.PyQt.QtWidgets import QMessageBox
    from assistant_ia_qgis.settings_dialog import AISettingsDialog
    dialog = AISettingsDialog(iface, fake_settings)
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: QMessageBox.StandardButton.No)
    dialog.confirm_checkbox.click()
    assert dialog.confirm_checkbox.isChecked()
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    dialog.confirm_checkbox.click()
    assert not dialog.confirm_checkbox.isChecked()


def test_unreadable_key_is_kept_when_saving(qapp, iface, fake_settings, auth_manager):
    from assistant_ia_qgis.config import PluginSettings
    from assistant_ia_qgis.settings_dialog import AISettingsDialog
    PluginSettings(fake_settings).set_api_key("sk-gardee")
    auth_manager.refuse = True  # mot de passe principal non saisi
    dialog = AISettingsDialog(iface, fake_settings)
    assert dialog.api_key_input.text() == ""
    dialog._save_settings()
    auth_manager.refuse = False
    assert PluginSettings(fake_settings).api_key() == "sk-gardee"


def test_log_masks_secrets(qapp):
    from qgis.core import QgsMessageLog
    from assistant_ia_qgis.utils import log
    log("Erreur : clé sk-proj-ABCDEFGH12345678 refusée", "Warning")
    assert "ABCDEFGH" not in QgsMessageLog.messages[-1][1]


def test_settings_dialog_saves_execution_timeout(qapp, iface, fake_settings):
    from assistant_ia_qgis.settings_dialog import AISettingsDialog
    dialog = AISettingsDialog(iface, fake_settings)
    assert dialog.timeout_exec_input.value() == 300
    dialog.timeout_exec_input.setValue(0)
    dialog._save_settings()
    assert fake_settings.values["execution_timeout"] == 0


def test_long_answer_keeps_its_beginning_visible(qapp, widget, monkeypatch):
    long_answer = "Début de la réponse\n\n" + "\n\n".join(f"Ligne {i}" for i in range(200))
    monkeypatch.setattr(LLMClient, "chat", lambda self, *a, **k: long_answer)
    widget.prefs.set("streaming", False)
    widget.send_text("Question")
    conv = widget.conversation_manager.current_conversation
    assert wait_until(qapp, lambda: len(conv.messages) == 2)
    view = widget.current_view()
    bubble = view._bubbles[conv.messages[1]["id"]]
    bar = view.verticalScrollBar()
    assert wait_until(qapp, lambda: bar.maximum() > 0 and
                      bar.value() == view._message_target(bubble))
    # Le début de la réponse est en haut de la vue, pas sa fin
    assert bar.value() < bar.maximum()


# -- Pièces jointes et zone de la carte ----------------------------------------------

def test_send_message_with_attachments(qapp, widget, monkeypatch, tmp_path):
    from qgis.PyQt.QtGui import QColor, QImage
    captured = {}

    def fake_chat(self, messages, stream=False, on_delta=None, should_cancel=None):
        captured["messages"] = messages
        return "Bien reçu"

    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    path = tmp_path / "zones.geojson"
    path.write_text('{"type": "FeatureCollection", "features": []}', encoding="utf-8")
    widget.attach_files([str(path)])
    img = QImage(40, 30, QImage.Format.Format_RGB32)
    img.fill(QColor("red"))
    widget._on_image_pasted(img)
    assert len(widget.pending_attachments()) == 2
    assert widget.attachments_bar.isVisibleTo(widget)

    widget._on_send_clicked()  # Texte vide : les pièces jointes suffisent
    conv = widget.conversation_manager.current_conversation
    assert wait_until(qapp, lambda: len(conv.messages) == 2)
    sent = captured["messages"][-1]
    assert '<piece_jointe nom="zones.geojson">' in sent["content"]
    assert sent["images"][0]["mime"] == "image/png"
    assert widget.pending_attachments() == []
    assert not widget.attachments_bar.isVisibleTo(widget)
    bubble = widget.current_view()._bubbles[conv.messages[0]["id"]]
    assert "zones.geojson" in bubble.attachments_label.text()

    # Une nouvelle image : les données de la précédente ne sont plus conservées
    widget._on_image_pasted(img)
    widget.input_field.setPlainText("Et celle-ci ?")
    widget._on_send_clicked()
    assert wait_until(qapp, lambda: len(conv.messages) == 4)
    first_images = [a for a in conv.messages[0]["meta"]["attachments"] if a["type"] == "image"]
    assert "data" not in first_images[0]
    assert len(captured["messages"][-1]["images"]) == 1


def test_image_error_mentions_vision(qapp, widget, monkeypatch):
    from qgis.PyQt.QtGui import QColor, QImage
    from assistant_ia_qgis.llm_client import LLMError

    def failing_chat(self, messages, stream=False, on_delta=None, should_cancel=None):
        raise LLMError("HTTP 400 : image_url non pris en charge")

    monkeypatch.setattr(LLMClient, "chat", failing_chat)
    img = QImage(20, 20, QImage.Format.Format_RGB32)
    img.fill(QColor("blue"))
    widget._on_image_pasted(img)
    widget.input_field.setPlainText("Décris l'image")
    widget._on_send_clicked()
    conv = widget.conversation_manager.current_conversation
    assert wait_until(qapp, lambda: conv.messages[-1]["kind"] == "error")
    assert "lit les images" in conv.messages[-1]["content"]


def test_attach_zone_replaces_previous_zone(qapp, widget, monkeypatch):
    from assistant_ia_qgis import main_dialog
    from assistant_ia_qgis.attachments import make_text_attachment

    calls = []

    def fake_zone(canvas, rect, include_image=True, project=None):
        calls.append(include_image)
        return [make_text_attachment("Zone de la carte", f"zone {len(calls)}", kind="zone")]

    monkeypatch.setattr(main_dialog, "zone_attachments", fake_zone)
    widget.attach_zone(object(), canvas=object())
    widget.attach_zone(object(), canvas=object())
    zones = [a for a in widget.pending_attachments() if a["kind"] == "zone"]
    assert [z["text"] for z in zones] == ["zone 2"]
    assert calls == [True, True]
    assert widget.input_field.toPlainText().startswith("Dans la zone désignée")
