"""Tests du gestionnaire de conversations."""

import json

from qgis_ai_assistant import conversation_manager as cm
from qgis_ai_assistant.conversation_manager import Conversation, ConversationManager


def make_manager(tmp_path):
    return ConversationManager(storage_dir=str(tmp_path / "conversations"))


def test_creates_default_conversation(tmp_path):
    manager = make_manager(tmp_path)
    assert len(manager.conversations) == 1
    assert manager.current_conversation is manager.conversations[0]


def test_llm_history_filters_kinds_and_limits():
    conv = Conversation()
    conv.add_message("<h2>Bienvenue</h2>", is_user=False, kind="info")
    conv.add_message("Question 1", is_user=True)
    conv.add_message("Réponse 1", is_user=False)
    conv.add_message("⚠️ erreur", is_user=False, kind="error")
    conv.add_message("Sortie", is_user=False, kind="execution",
                     meta={"code": "print(1)", "success": True})
    conv.add_message("Question 2", is_user=True)

    history = conv.llm_history(max_messages=0)
    assert [m["role"] for m in history] == ["user", "assistant", "user", "user"]
    assert "print(1)" in history[2]["content"]
    assert "[Retour d'exécution]" in history[2]["content"]
    assert conv.llm_history(max_messages=2)[-1]["content"] == "Question 2"


def test_auto_title_and_signals(tmp_path):
    manager = make_manager(tmp_path)
    added = []
    manager.message_added.connect(lambda conv, msg: added.append(msg["content"]))
    conv = manager.current_conversation
    manager.add_message(conv.id, "Comment créer un tampon de 100 mètres autour des routes ?",
                        is_user=True)
    assert added == ["Comment créer un tampon de 100 mètres autour des routes ?"]
    assert conv.title.startswith("Comment créer un tampon")
    assert len(conv.title) <= 40


def test_persistence_roundtrip(tmp_path):
    manager = make_manager(tmp_path)
    conv = manager.current_conversation
    manager.add_message(conv.id, "Bonjour", is_user=True)
    manager.add_message(conv.id, "**Salut**", is_user=False)
    second = manager.create_conversation("Deuxième")

    reloaded = make_manager(tmp_path)
    assert [c.title for c in reloaded.conversations] == ["Deuxième", "Bonjour"]
    assert reloaded.current_conversation.id == second.id
    first = reloaded.get_conversation(conv.id)
    assert first.messages[1]["format"] == "markdown"
    assert first.messages[0]["format"] == "plain"


def test_loads_legacy_v1_file(tmp_path):
    storage = tmp_path / "conversations"
    storage.mkdir()
    legacy = {"conversations": [{
        "id": "conv_20261016", "title": "Ancienne", "is_active": True,
        "created_at": "2026-10-16T10:00:00", "updated_at": "2026-10-16T10:00:00",
        "messages": [
            {"id": "m1", "content": "<h2>Bienvenue</h2>", "is_user": False,
             "timestamp": "2026-10-16T10:00:00", "role": "assistant"},
            {"id": "m2", "content": "Salut", "is_user": True,
             "timestamp": "2026-10-16T10:00:01", "role": "user"},
        ]}]}
    (storage / "conversations.json").write_text(json.dumps(legacy), encoding="utf-8")

    manager = ConversationManager(storage_dir=str(storage))
    conv = manager.current_conversation
    assert conv.title == "Ancienne"
    assert conv.messages[0]["kind"] == "info"     # ancien message de bienvenue HTML
    assert conv.llm_history() == [{"role": "user", "content": "Salut"}]


def test_backup_used_when_main_file_is_corrupted(tmp_path):
    manager = make_manager(tmp_path)
    manager.add_message(manager.current_conversation.id, "Premier", is_user=True)
    manager.add_message(manager.current_conversation.id, "Second", is_user=True)
    (tmp_path / "conversations" / "conversations.json").write_text("{corrompu",
                                                                     encoding="utf-8")
    reloaded = make_manager(tmp_path)
    assert reloaded.current_conversation.messages[0]["content"] == "Premier"


def test_delete_switch_and_clear(tmp_path):
    manager = make_manager(tmp_path)
    first = manager.current_conversation
    second = manager.create_conversation("B")
    deleted = []
    manager.conversation_deleted.connect(deleted.append)
    assert manager.delete_conversation(second.id)
    assert deleted == [second.id]
    assert manager.current_conversation is first
    # La dernière conversation est seulement vidée
    manager.add_message(first.id, "x", is_user=True)
    manager.delete_conversation(first.id)
    assert len(manager.conversations) == 1 and not first.messages


def test_export_import_markdown_and_json(tmp_path):
    manager = make_manager(tmp_path)
    conv = manager.current_conversation
    manager.add_message(conv.id, "Bonjour", is_user=True)
    manager.add_message(conv.id, "Réponse", is_user=False)

    md_path = manager.export_conversation(conv.id, str(tmp_path / "conv.md"))
    content = open(md_path, encoding="utf-8").read()
    assert "### Vous" in content and "Réponse" in content

    json_path = manager.export_conversation(conv.id, str(tmp_path / "conv.json"))
    imported = manager.import_conversation(json_path)
    assert imported is not None
    assert imported.id != conv.id            # identifiant déjà utilisé : renouvelé
    assert manager.current_conversation is imported
    assert len(imported.messages) == 2


def test_import_treats_file_as_untrusted(tmp_path):
    manager = make_manager(tmp_path)
    existing = manager.current_conversation
    malicious = {
        "conversation": {
            "id": existing.id,
            "title": "x" * 1000,
            "is_active": True,
            "messages": [
                "pas un dictionnaire",
                {"id": "fixe", "content": "<a href='file:///C:/calc.exe'>clic</a>",
                 "is_user": False, "format": "html", "kind": "info",
                 "meta": {"autre": "valeur"}},
                {"content": "```python\nimport os\n```", "is_user": False,
                 "format": "inconnu", "kind": "bizarre", "meta": "pas un dict"},
                {"content": {"objet": 1}, "is_user": True},
                {"content": "Sortie", "kind": "execution",
                 "meta": {"code": "print(1)", "success": False, "piege": True}},
            ],
        }
    }
    path = tmp_path / "piege.json"
    path.write_text(json.dumps(malicious), encoding="utf-8")
    conv = manager.import_conversation(str(path))
    assert conv is not None and conv.id != existing.id
    assert len(conv.title) <= 200
    assert len(conv.messages) == 4
    html_msg, code_msg, object_msg, execution = conv.messages
    assert html_msg["format"] == "plain"
    assert html_msg["id"] != "fixe"
    assert all(m["meta"].get("imported") for m in conv.messages)
    assert html_msg["meta"] == {"imported": True}
    assert code_msg["kind"] == "chat" and code_msg["format"] == "markdown"
    assert isinstance(object_msg["content"], str)
    assert execution["meta"] == {"imported": True, "code": "print(1)", "success": False}


def test_import_rejects_oversized_or_invalid_files(tmp_path, monkeypatch):
    manager = make_manager(tmp_path)
    path = tmp_path / "gros.json"
    path.write_text(json.dumps({"messages": []}), encoding="utf-8")
    monkeypatch.setattr(cm, "MAX_IMPORT_BYTES", 5)
    assert manager.import_conversation(str(path)) is None
    monkeypatch.setattr(cm, "MAX_IMPORT_BYTES", 1024)
    path.write_text(json.dumps(["liste"]), encoding="utf-8")
    assert manager.import_conversation(str(path)) is None
    path.write_text(json.dumps({"messages": "texte"}), encoding="utf-8")
    assert manager.import_conversation(str(path)) is None


def test_storage_is_private(tmp_path):
    import os
    import stat
    import sys
    import pytest
    if sys.platform.startswith("win"):
        pytest.skip("droits POSIX")
    storage = tmp_path / "conversations"
    storage.mkdir(mode=0o755)
    old = storage / "conversations_backup.json"
    old.write_text("{}", encoding="utf-8")
    os.chmod(old, 0o644)
    manager = ConversationManager(storage_dir=str(storage))
    manager.add_message_to_current("Bonjour", is_user=True)
    manager.add_message_to_current("Salut", is_user=False)
    export = manager.export_conversation(manager.current_conversation.id)

    def mode(path):
        return stat.S_IMODE(os.stat(path).st_mode)

    assert mode(storage) == 0o700
    assert mode(manager.storage_file) == 0o600
    assert mode(old) == 0o600
    assert mode(os.path.dirname(export)) == 0o700
    assert mode(export) == 0o600
