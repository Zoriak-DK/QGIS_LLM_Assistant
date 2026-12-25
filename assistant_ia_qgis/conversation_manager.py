"""
Gestionnaire de conversations pour l'Assistant IA QGIS.

Ce module fournit des fonctionnalités pour :
- Gérer plusieurs conversations simultanément
- Sauvegarder et charger l'historique des conversations
- Construire l'historique transmis au modèle de langage
- Exporter les conversations (JSON ou Markdown) et les importer
"""

import json
import os
import shutil
import uuid
from datetime import datetime

from qgis.PyQt.QtCore import QObject, pyqtSignal, QCoreApplication

from .attachments import attachment_label, attachments_prompt, message_images, \
    valid_attachments
from .i18n import N_, tr
from .prompts import execution_feedback_prompt
from .utils import log

#: Types de messages :
#: - "chat" : échange normal utilisateur/IA, transmis au modèle ;
#: - "execution" : résultat d'exécution de code, transmis au modèle ;
#: - "info" : information locale (analyse du projet, liste d'outils), non transmise ;
#: - "error" : message d'erreur, non transmis.
CONTEXT_KINDS = ("chat", "execution")
MESSAGE_KINDS = ("chat", "execution", "info", "error")
MESSAGE_FORMATS = ("plain", "markdown", "html")

#: Taille maximale d'un fichier de conversation importé
MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_TITLE_LENGTH = 200

#: Permissions des données locales : accessibles au seul utilisateur (sans effet
#: notable sous Windows, où les droits du profil utilisateur s'appliquent)
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


def _make_private_dir(path):
    """Créer le dossier (et ses parents) en accès réservé à l'utilisateur."""
    os.makedirs(path, mode=PRIVATE_DIR_MODE, exist_ok=True)
    _chmod(path, PRIVATE_DIR_MODE)


def _chmod(path, mode):
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _open_private(path):
    """Ouvrir un fichier en écriture, créé avec des droits réservés à l'utilisateur."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
    _chmod(path, PRIVATE_FILE_MODE)  # fichier préexistant
    return os.fdopen(descriptor, 'w', encoding='utf-8')


def _new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _parse_datetime(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.now()


def _guess_format(content, is_user):
    if is_user:
        return "plain"
    return "html" if (content or "").lstrip().startswith("<") else "markdown"


class Conversation:
    """
    Représente une seule conversation avec l'IA.

    Attributs:
        id: Identifiant unique pour la conversation
        title: Titre d'affichage pour la conversation
        messages: Liste de dictionnaires de messages
        created_at: Horodatage de la création de la conversation
        updated_at: Horodatage de la dernière mise à jour
        is_active: Si cette conversation est la conversation active actuelle
    """

    def __init__(self, conv_id=None, title="Nouvelle conversation"):
        self.id = conv_id or _new_id("conv")
        self.title = title
        self.messages = []
        self.created_at = datetime.now()
        self.updated_at = datetime.now()
        self.is_active = False

    def add_message(self, content, is_user=False, kind="chat", fmt=None, meta=None):
        """
        Ajouter un message à la conversation.

        Args:
            content: Le contenu du message.
            is_user: Si le message vient de l'utilisateur.
            kind: "chat", "execution", "info" ou "error".
            fmt: "plain", "markdown" ou "html" (deviné si absent).
            meta: Métadonnées facultatives (dict sérialisable en JSON).
        """
        message = {
            'id': _new_id("msg"),
            'content': content,
            'is_user': is_user,
            'timestamp': datetime.now(),
            'role': 'user' if is_user else 'assistant',
            'kind': kind,
            'format': fmt or _guess_format(content, is_user),
            'meta': meta or {},
        }
        self.messages.append(message)
        self.updated_at = datetime.now()
        return message

    def remove_message(self, message_id):
        """Supprimer un message par son identifiant."""
        before = len(self.messages)
        self.messages = [m for m in self.messages if m['id'] != message_id]
        if len(self.messages) != before:
            self.updated_at = datetime.now()
            return True
        return False

    def clear(self):
        """Effacer tous les messages."""
        self.messages = []
        self.updated_at = datetime.now()

    def has_chat_messages(self):
        return any(m.get('kind') in CONTEXT_KINDS for m in self.messages)

    def llm_history(self, max_messages=20):
        """
        Construire l'historique à envoyer au modèle.

        Args:
            max_messages: Nombre maximal de messages récents (0 = illimité).

        Les pièces jointes texte sont ajoutées au contenu des messages ; les images
        ne sont envoyées (clé ``images``) qu'avec le dernier message qui en contient.

        Returns:
            Liste de {"role", "content"} (et éventuellement "images").
        """
        history = []
        last_with_images = None
        for message in self.messages:
            if message.get('kind', 'chat') == 'chat' and message.get('is_user') and \
                    message_images(valid_attachments(message.get('meta'))):
                last_with_images = message
        for message in self.messages:
            kind = message.get('kind', 'chat')
            if kind not in CONTEXT_KINDS:
                continue
            content = message.get('content') or ''
            if kind == 'execution':
                meta = message.get('meta') or {}
                content = execution_feedback_prompt(meta.get('code', ''), content,
                                                    meta.get('success', True))
                history.append({'role': 'user', 'content': content})
            else:
                entry = {'role': message.get('role', 'assistant'), 'content': content}
                attachments = valid_attachments(message.get('meta')) \
                    if message.get('is_user') else []
                if attachments:
                    send_images = message is last_with_images
                    extra = attachments_prompt(attachments, include_images=send_images)
                    entry['content'] = (content.strip() + "\n\n" + extra).strip()
                    if send_images:
                        entry['images'] = message_images(attachments)
                history.append(entry)
        if max_messages and len(history) > max_messages:
            history = history[-max_messages:]
        return history

    def last_message(self, role=None, kinds=None):
        """Dernier message correspondant aux critères."""
        for message in reversed(self.messages):
            if role and message.get('role') != role:
                continue
            if kinds and message.get('kind') not in kinds:
                continue
            return message
        return None

    def suggested_title(self, max_length=40):
        """Titre déduit du premier message de l'utilisateur."""
        for message in self.messages:
            if message.get('is_user') and message.get('kind') == 'chat':
                text = " ".join((message.get('content') or '').split())
                if len(text) > max_length:
                    text = text[:max_length - 1].rstrip() + "…"
                return text or None
        return None

    def to_dict(self):
        """Convertir la conversation en dictionnaire pour la sérialisation."""
        return {
            'id': self.id,
            'title': self.title,
            'messages': [
                {
                    'id': msg['id'],
                    'content': msg['content'],
                    'is_user': msg['is_user'],
                    'timestamp': msg['timestamp'].isoformat(),
                    'role': msg['role'],
                    'kind': msg.get('kind', 'chat'),
                    'format': msg.get('format', 'markdown'),
                    'meta': msg.get('meta') or {},
                }
                for msg in self.messages
            ],
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
            'is_active': self.is_active
        }

    def to_markdown(self):
        """Exporter la conversation en Markdown lisible."""
        lines = [f"# {self.title}", "",
                 "_" + tr("Créée le {}").format(self.created_at.strftime('%d/%m/%Y %H:%M'))
                 + "_", ""]
        for msg in self.messages:
            if msg.get('format') == 'html':
                continue  # Messages d'interface (bienvenue, tableaux HTML)
            author = tr("Vous") if msg['is_user'] else tr("Assistant IA")
            if msg.get('kind') == 'execution':
                author = tr("Exécution du code")
            elif msg.get('kind') in ('info', 'error'):
                author = tr("Information") if msg.get('kind') == 'info' else tr("Erreur")
            stamp = msg['timestamp'].strftime('%H:%M:%S')
            lines.append(f"### {author} — {stamp}")
            lines.append("")
            lines.append(msg.get('content') or '')
            attachments = valid_attachments(msg.get('meta'))
            if attachments:
                lines.append("")
                lines.append("_" + tr("Pièces jointes :") + " " +
                             " ; ".join(attachment_label(a) for a in attachments) + "_")
            lines.append("")
        return "\n".join(lines)

    @classmethod
    def from_dict(cls, data, imported=False):
        """
        Créer une conversation à partir d'un dictionnaire.

        Args:
            data: Dictionnaire (fichier de sauvegarde ou d'export).
            imported: True pour un fichier importé, considéré comme non fiable :
                le HTML est affiché en texte brut, les métadonnées sont réduites au
                strict nécessaire et le code ne pourra pas être exécuté directement.

        Raises:
            ValueError: si la structure n'est pas celle d'une conversation.
        """
        if not isinstance(data, dict):
            raise ValueError("format de conversation invalide")
        raw_messages = data.get('messages', [])
        if not isinstance(raw_messages, list):
            raise ValueError("liste de messages invalide")

        title = data.get('title')
        title = str(title)[:MAX_TITLE_LENGTH] if title else "Conversation"
        conv_id = data.get('id')
        conv_id = conv_id if isinstance(conv_id, str) and conv_id and not imported else None
        conv = cls(conv_id, title)
        conv.created_at = _parse_datetime(data.get('created_at'))
        conv.updated_at = _parse_datetime(data.get('updated_at'))
        conv.is_active = bool(data.get('is_active', False)) and not imported

        for msg_data in raw_messages:
            if not isinstance(msg_data, dict):
                continue
            message = cls._message_from_dict(msg_data, imported)
            if message is not None:
                conv.messages.append(message)
        return conv

    @staticmethod
    def _message_from_dict(msg_data, imported):
        is_user = bool(msg_data.get('is_user', False))
        content = msg_data.get('content')
        if content is None:
            content = ''
        elif not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False) if imported else str(content)

        fmt = msg_data.get('format')
        if fmt not in MESSAGE_FORMATS:
            fmt = _guess_format(content, is_user)
        kind = msg_data.get('kind')
        if kind not in MESSAGE_KINDS:
            # Anciennes versions : les messages HTML étaient des messages d'interface
            kind = 'info' if fmt == 'html' else 'chat'

        meta = msg_data.get('meta')
        meta = meta if isinstance(meta, dict) else {}
        msg_id = msg_data.get('id')
        if imported:
            if fmt == 'html':
                fmt = 'plain'  # Jamais de HTML arbitraire venant d'un fichier externe
            safe_meta = {'imported': True}
            if kind == 'execution':
                if isinstance(meta.get('code'), str):
                    safe_meta['code'] = meta['code']
                safe_meta['success'] = bool(meta.get('success', True))
            meta = safe_meta
            msg_id = None
        if not isinstance(msg_id, str) or not msg_id:
            msg_id = _new_id("msg")

        return {
            'id': msg_id,
            'content': content,
            'is_user': is_user,
            'timestamp': _parse_datetime(msg_data.get('timestamp')),
            'role': 'user' if is_user else 'assistant',
            'kind': kind,
            'format': fmt,
            'meta': meta,
        }


class ConversationManager(QObject):
    """
    Gestionnaire pour les conversations IA multiples.

    Signaux :
        conversation_created(Conversation)
        conversation_switched(Conversation)
        conversation_deleted(str)
        conversation_updated(Conversation)  : titre ou contenu modifié en bloc
        message_added(Conversation, dict)    : un message a été ajouté
    """

    conversation_created = pyqtSignal(object)
    conversation_switched = pyqtSignal(object)
    conversation_deleted = pyqtSignal(str)
    conversation_updated = pyqtSignal(object)
    message_added = pyqtSignal(object, dict)
    conversations_loaded = pyqtSignal(list)

    DEFAULT_TITLE = N_("Nouvelle conversation")

    def __init__(self, settings=None, storage_dir=None):
        """
        Initialiser le gestionnaire de conversations.

        Args:
            settings: Objet QSettings (conservé pour compatibilité).
            storage_dir: Répertoire de stockage (par défaut ~/.qgis_ai_assistant/conversations).
        """
        super().__init__()
        self.settings = settings
        self.storage_dir = storage_dir or self._get_default_storage_dir()
        self.conversations = []
        self.current_conversation = None

        self._secure_storage()
        self._load_conversations()

        if not self.conversations:
            self.create_conversation()
        elif not self.current_conversation:
            self.current_conversation = self.conversations[0]
            self.current_conversation.is_active = True

    @staticmethod
    def _get_default_storage_dir():
        """Obtenir le répertoire de stockage par défaut."""
        return os.path.join(os.path.expanduser("~"), ".qgis_ai_assistant", "conversations")

    @property
    def storage_file(self):
        return os.path.join(self.storage_dir, 'conversations.json')

    # -- Gestion des conversations --------------------------------------------

    def create_conversation(self, title=None):
        """Créer une nouvelle conversation et la rendre active."""
        if self.current_conversation:
            self.current_conversation.is_active = False

        new_conv = Conversation(title=title or tr(self.DEFAULT_TITLE))
        new_conv.is_active = True
        self.conversations.insert(0, new_conv)
        self.current_conversation = new_conv

        self.conversation_created.emit(new_conv)
        self.conversation_switched.emit(new_conv)
        self._save_conversations()
        return new_conv

    def switch_conversation(self, conv_id):
        """Changer de conversation active. Retourne True si trouvée."""
        conv = self.get_conversation(conv_id)
        if conv is None:
            return False
        if conv is self.current_conversation:
            return True
        if self.current_conversation:
            self.current_conversation.is_active = False
        conv.is_active = True
        self.current_conversation = conv
        self.conversation_switched.emit(conv)
        self._save_conversations()
        return True

    def delete_conversation(self, conv_id):
        """Supprimer une conversation (la dernière est seulement vidée)."""
        conv = self.get_conversation(conv_id)
        if conv is None:
            return False

        if len(self.conversations) <= 1:
            conv.clear()
            conv.title = tr(self.DEFAULT_TITLE)
            self.conversation_updated.emit(conv)
            self._save_conversations()
            return True

        was_current = conv is self.current_conversation
        self.conversations.remove(conv)
        self.conversation_deleted.emit(conv_id)

        if was_current:
            self.current_conversation = None
            self.switch_conversation(self.conversations[0].id)
        self._save_conversations()
        return True

    def get_conversation(self, conv_id):
        """Obtenir une conversation par son ID (ou None)."""
        for conv in self.conversations:
            if conv.id == conv_id:
                return conv
        return None

    def get_all_conversations(self):
        """Obtenir toutes les conversations."""
        return self.conversations

    def get_current_conversation(self):
        """Obtenir la conversation active actuelle."""
        return self.current_conversation

    def add_message(self, conv_id, content, is_user=False, kind="chat", fmt=None, meta=None):
        """Ajouter un message à une conversation donnée."""
        conv = self.get_conversation(conv_id)
        if conv is None:
            return None
        message = conv.add_message(content, is_user, kind, fmt, meta)
        self.message_added.emit(conv, message)

        # Titre automatique à partir du premier message de l'utilisateur
        if is_user and kind == "chat" and conv.title == tr(self.DEFAULT_TITLE):
            title = conv.suggested_title()
            if title:
                conv.title = title
                self.conversation_updated.emit(conv)

        self._save_conversations()
        return message

    def add_message_to_current(self, content, is_user=False, kind="chat", fmt=None, meta=None):
        """Ajouter un message à la conversation actuelle."""
        if not self.current_conversation:
            self.create_conversation()
        return self.add_message(self.current_conversation.id, content, is_user, kind, fmt, meta)

    def remove_message(self, conv_id, message_id):
        """Supprimer un message d'une conversation."""
        conv = self.get_conversation(conv_id)
        if conv and conv.remove_message(message_id):
            self.conversation_updated.emit(conv)
            self._save_conversations()
            return True
        return False

    def clear_conversation(self, conv_id):
        """Vider une conversation."""
        conv = self.get_conversation(conv_id)
        if conv is None:
            return False
        conv.clear()
        self.conversation_updated.emit(conv)
        self._save_conversations()
        return True

    def rename_conversation(self, conv_id, new_title):
        """Renommer une conversation."""
        conv = self.get_conversation(conv_id)
        if conv is None or not new_title:
            return False
        conv.title = new_title
        conv.updated_at = datetime.now()
        self.conversation_updated.emit(conv)
        self._save_conversations()
        return True

    def clear_all_conversations(self):
        """Supprimer toutes les conversations et en créer une nouvelle."""
        for conv in list(self.conversations):
            self.conversations.remove(conv)
            self.conversation_deleted.emit(conv.id)
        self.current_conversation = None
        self.create_conversation()
        return True

    # -- Persistance ----------------------------------------------------------

    def save(self):
        """Sauvegarder toutes les conversations."""
        self._save_conversations()

    def _save_conversations(self):
        """Sauvegarder toutes les conversations (écriture atomique + copie de secours)."""
        try:
            data = {
                'version': 2,
                'conversations': [conv.to_dict() for conv in self.conversations],
                'saved_at': datetime.now().isoformat()
            }
            _make_private_dir(self.storage_dir)
            filepath = self.storage_file
            tmp_path = filepath + ".tmp"
            with _open_private(tmp_path) as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            if os.path.exists(filepath):
                backup = os.path.join(self.storage_dir, 'conversations_backup.json')
                shutil.copyfile(filepath, backup)
                _chmod(backup, PRIVATE_FILE_MODE)
            os.replace(tmp_path, filepath)
        except Exception as e:
            log(f"Erreur lors de la sauvegarde des conversations : {e}", "Critical")

    def _secure_storage(self):
        """Créer le dossier de stockage et restreindre les droits des fichiers existants."""
        _make_private_dir(self.storage_dir)
        default_root = os.path.dirname(self._get_default_storage_dir())
        if os.path.dirname(os.path.abspath(self.storage_dir)) == os.path.abspath(default_root):
            _chmod(default_root, PRIVATE_DIR_MODE)
        for root, dirs, files in os.walk(self.storage_dir):
            for name in dirs:
                _chmod(os.path.join(root, name), PRIVATE_DIR_MODE)
            for name in files:
                _chmod(os.path.join(root, name), PRIVATE_FILE_MODE)

    def _load_conversations(self):
        """Charger les conversations (avec repli sur la copie de secours)."""
        candidates = [self.storage_file,
                      os.path.join(self.storage_dir, 'conversations_backup.json')]
        for filepath in candidates:
            if not os.path.exists(filepath):
                continue
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                conversations = [Conversation.from_dict(c)
                                 for c in data.get('conversations', [])]
            except Exception as e:
                log(f"Erreur lors du chargement de {filepath} : {e}", "Warning")
                continue

            self.conversations = conversations
            self.current_conversation = next((c for c in conversations if c.is_active), None)
            for conv in conversations:
                conv.is_active = conv is self.current_conversation
            if conversations:
                self.conversations_loaded.emit(self.conversations)
            return

    def export_conversation(self, conv_id, filepath=None):
        """
        Exporter une conversation vers un fichier.

        Le format dépend de l'extension : ``.md`` (Markdown) ou JSON sinon.

        Returns:
            Chemin du fichier exporté ou None en cas d'échec.
        """
        conv = self.get_conversation(conv_id)
        if not conv:
            return None

        if not filepath:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            safe_title = "".join(c if c.isalnum() or c in "-_ " else "_" for c in conv.title)
            filepath = os.path.join(self.storage_dir, 'exports',
                                    f"{safe_title.strip() or 'conversation'}_{timestamp}.json")
            _make_private_dir(os.path.dirname(filepath))

        try:
            with _open_private(filepath) as f:
                if filepath.lower().endswith(('.md', '.markdown')):
                    f.write(conv.to_markdown())
                else:
                    json.dump({'conversation': conv.to_dict(),
                               'exported_at': datetime.now().isoformat()},
                              f, indent=2, ensure_ascii=False)
            return filepath
        except Exception as e:
            log(f"Erreur lors de l'export de la conversation : {e}", "Critical")
            return None

    def import_conversation(self, filepath):
        """
        Importer une conversation depuis un fichier JSON exporté.

        Returns:
            La conversation importée (devenue active) ou None en cas d'échec.
        """
        try:
            if os.path.getsize(filepath) > MAX_IMPORT_BYTES:
                raise ValueError("fichier trop volumineux (plus de {} Mo)".format(
                    MAX_IMPORT_BYTES // (1024 * 1024)))
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get('conversation'), dict):
                data = data['conversation']
            conv = Conversation.from_dict(data, imported=True)
        except Exception as e:
            log(f"Erreur lors de l'import de la conversation : {e}", "Critical")
            return None

        if self.current_conversation:
            self.current_conversation.is_active = False
        conv.is_active = True
        self.conversations.insert(0, conv)
        self.current_conversation = conv
        self.conversation_created.emit(conv)
        self.conversation_switched.emit(conv)
        self._save_conversations()
        return conv

    def tr(self, message):
        """Traduction d'un message."""
        return QCoreApplication.translate('ConversationManager', message)
