"""
Interface de chat de l'Assistant IA QGIS.

Ce module fournit :
- ``AIAssistantWidget`` : le widget de chat complet (onglets de conversations,
  saisie, actions rapides, streaming, exécution de code) ;
- ``AIAssistantDialog`` : une fenêtre flottante contenant ce widget ;
- ``AIAssistantDockWidget`` : un panneau ancrable dans la fenêtre principale de QGIS.
"""

import contextlib
import html as html_lib
import json
import os
import re
import threading
from datetime import datetime

from qgis.PyQt.QtCore import Qt, QObject, QThread, QTimer, QUrl, pyqtSignal, QCoreApplication
from qgis.PyQt.QtGui import QDesktopServices, QFont, QGuiApplication, QTextDocument, QTextOption
from qgis.PyQt.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QDockWidget, QFileDialog, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QTabBar, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import QgsProject

from .attachments import (
    IMAGE_EXTENSIONS, MAX_ATTACHMENTS, TEXT_EXTENSIONS, AttachmentError, attachment_label,
    attachment_preview, image_from_qimage, load_file, strip_image_data, valid_attachments,
)
from .code_runner import check_syntax, execute_code, extract_python_blocks, \
    find_risky_operations
from .config import PluginSettings
from .conversation_manager import ConversationManager
from .ai_tools import (
    EDIT, TOOLS_BY_NAME, QgisToolbox, ToolOutcome, call_risks, describe_call,
    needs_confirmation, tool_definitions,
)
from .llm_client import LLMCancelled, LLMClient, LLMError, has_images
from .project_analyzer import ProjectAnalyzer
from .prompts import QUICK_PROMPTS, build_system_prompt, fix_request_prompt
from .qgis_tools import QGISToolsExecutor
from .i18n import tr as tr_text
from .utils import log, plugin_icon
from .zone_capture import create_zone_tool, zone_attachments

MESSAGE_STYLES = {
    # (fond, bordure, texte)
    "user": ("#e3f2fd", "#90caf9", "#0d2a4a"),
    "assistant": ("#f7f7f7", "#dddddd", "#212121"),
    "execution_ok": ("#eef8ee", "#a5d6a7", "#1b3d1d"),
    "execution_error": ("#fdecea", "#ef9a9a", "#4a1410"),
    "info": ("#fffaf0", "#ffe0a3", "#3d2f00"),
    "error": ("#fdecea", "#ef9a9a", "#4a1410"),
}


#: Schémas de liens que l'on accepte d'ouvrir (après confirmation)
SAFE_LINK_SCHEMES = ("http", "https")

_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_ALT_RE = re.compile(r"""\balt\s*=\s*(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)


def strip_images(html):
    """
    Remplacer les balises ``<img>`` par leur texte alternatif.

    Les images des réponses ne sont jamais chargées : une image pointant vers un
    partage réseau (``file://serveur/partage``) déclencherait sous Windows une
    authentification automatique et la fuite de l'empreinte du mot de passe.
    """
    def replace(match):
        alt = _ALT_RE.search(match.group(0))
        label = alt.group(2) if alt and alt.group(2) else "image"
        return f"[{label}]"
    return _IMG_TAG_RE.sub(replace, html or "")


def open_link_safely(url, parent=None):
    """
    Ouvrir un lien d'une réponse de l'IA, uniquement en http(s) et après confirmation.

    Les autres schémas (``file:``, chemins réseau, ``javascript:``...) sont refusés :
    ils pourraient lancer un programme local ou divulguer des identifiants.

    Returns:
        True si le lien a été ouvert.
    """
    qurl = QUrl(url)
    scheme = qurl.scheme().lower()
    if scheme not in SAFE_LINK_SCHEMES or not qurl.host():
        QMessageBox.warning(
            parent, QCoreApplication.translate("AIAssistant", "Lien bloqué"),
            QCoreApplication.translate(
                "AIAssistant",
                "Par sécurité, seuls les liens web (http/https) peuvent être ouverts "
                "depuis l'assistant.\n\nLien refusé : {}").format(url))
        return False
    answer = QMessageBox.question(
        parent, QCoreApplication.translate("AIAssistant", "Ouvrir le lien ?"),
        QCoreApplication.translate(
            "AIAssistant", "Ouvrir ce lien dans votre navigateur ?\n\n{}").format(
                qurl.toString()),
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    if answer != QMessageBox.StandardButton.Yes:
        return False
    return bool(QDesktopServices.openUrl(qurl))


def markdown_to_html(text):
    """
    Convertir du Markdown en HTML affichable par un QLabel.

    Les blocs de code sont repliés à la largeur disponible et légèrement ombrés,
    au lieu de déborder de la bulle.
    """
    document = QTextDocument()
    document.setMarkdown(text or "")
    html = document.toHtml()
    html = re.sub(r'<body style="[^"]*">', "<body>", html, count=1)
    html = strip_images(html)
    return html.replace(
        '<pre style="',
        '<pre style=" white-space:pre-wrap; background-color:rgba(127,127,127,0.12);')


def set_label_content(label, text, fmt):
    """Afficher ``text`` dans ``label`` selon son format (plain, markdown, html)."""
    if fmt == "plain":
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(text or "")
    elif fmt == "html":
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setText(strip_images(text))
    else:
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setText(markdown_to_html(text))


# ---------------------------------------------------------------------------
# Thread de génération
# ---------------------------------------------------------------------------

class ChatWorker(QObject):
    """
    Effectue l'appel au modèle dans un thread séparé.

    Avec des outils, le worker enchaîne les tours : lorsque le modèle demande des
    appels d'outils, il émet ``tool_requested`` et attend que le thread principal
    (seul autorisé à manipuler QGIS) lui fournisse les résultats avec
    ``provide_tool_results``.
    """

    delta = pyqtSignal(int, str)
    finished = pyqtSignal(int, str)
    failed = pyqtSignal(int, str)
    cancelled = pyqtSignal(int)
    tool_requested = pyqtSignal(int, object)
    done = pyqtSignal()

    def __init__(self, request_id, config, history, stream, tools=None, max_tool_rounds=10):
        super().__init__()
        self.request_id = request_id
        self.config = config
        self.history = history
        self.stream = stream
        self.tools = tools or []
        self.max_tool_rounds = max(1, int(max_tool_rounds or 1))
        self._cancel = threading.Event()
        self._tool_event = threading.Event()
        self._tool_results = None
        #: Vrai si l'échec se corrige dans les paramètres (clé, URL, modèle…)
        self.config_error = False

    def cancel(self):
        self._cancel.set()

    def provide_tool_results(self, outcomes):
        """Transmettre les résultats des outils (appelé depuis le thread principal)."""
        self._tool_results = list(outcomes)
        self._tool_event.set()

    def run(self):
        try:
            client = LLMClient(self.config)
            if self.tools:
                text = self._run_with_tools(client)
            else:
                text = client.chat(
                    self.history,
                    stream=self.stream,
                    on_delta=self._emit_delta,
                    should_cancel=self._cancel.is_set,
                )
            if self._cancel.is_set():
                self.cancelled.emit(self.request_id)
            else:
                self.finished.emit(self.request_id, text)
        except LLMCancelled:
            self.cancelled.emit(self.request_id)
        except LLMError as exc:
            self.config_error = exc.config_error
            self.failed.emit(self.request_id, str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self.request_id, tr_text("Erreur inattendue : {}").format(exc))
        finally:
            # Revenir dans le thread principal pour y être détruit proprement
            app = QCoreApplication.instance()
            if app is not None:
                self.moveToThread(app.thread())
            self.done.emit()

    def _emit_delta(self, piece):
        self.delta.emit(self.request_id, piece)

    def _run_with_tools(self, client):
        messages = list(self.history)
        texts = []
        for _round in range(self.max_tool_rounds):
            if texts and self.stream:
                self._emit_delta("\n\n")
            result = client.chat_turn(messages, tools=self.tools, stream=self.stream,
                                      on_delta=self._emit_delta,
                                      should_cancel=self._cancel.is_set)
            if result.text.strip():
                texts.append(result.text.strip())
            if not result.tool_calls:
                break
            outcomes = self._wait_for_tools(result.tool_calls)
            messages.append({"role": "assistant", "content": result.text,
                             "tool_calls": result.tool_calls})
            for call, outcome in zip(result.tool_calls, outcomes):
                messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                 "content": outcome.content, "is_error": outcome.is_error})
        else:
            texts.append("_[" + tr_text("Nombre maximal d'appels d'outils atteint : la "
                                        "demande est peut-être incomplète.") + "]_")
        text = "\n\n".join(texts).strip()
        if not text:
            raise LLMError(tr_text("La réponse du modèle est vide."))
        return text

    def _wait_for_tools(self, calls):
        self._tool_results = None
        self._tool_event.clear()
        self.tool_requested.emit(self.request_id, list(calls))
        while not self._tool_event.wait(0.1):
            if self._cancel.is_set():
                raise LLMCancelled()
        if self._cancel.is_set():
            raise LLMCancelled()
        outcomes = list(self._tool_results or [])
        while len(outcomes) < len(calls):  # Par sécurité : un résultat par appel
            outcomes.append(ToolOutcome("Outil non exécuté.", True, tr_text("non exécuté")))
        return outcomes


class _ThreadRegistry(QObject):
    """
    Garde une référence aux threads en cours jusqu'à leur fin réelle.

    Qt fait planter l'application si un QThread est détruit pendant son exécution :
    les threads ne sont donc libérés qu'après ``wait()``, dans le thread principal.
    """

    def __init__(self):
        super().__init__()
        self._entries = {}

    def start(self, worker):
        thread = QThread()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(thread.quit)
        thread.finished.connect(self._release_finished)
        self._entries[id(thread)] = (thread, worker)
        thread.start()
        return thread

    def _release_finished(self):
        for key, (thread, _worker) in list(self._entries.items()):
            if thread.isFinished():
                thread.wait()
                del self._entries[key]

    def cancel_all(self, wait_ms=2000):
        """Annuler les requêtes en cours et attendre brièvement leur fin."""
        for thread, worker in list(self._entries.values()):
            worker.cancel()
        for thread, _worker in list(self._entries.values()):
            thread.wait(wait_ms)
        self._release_finished()

    def running_count(self):
        return len(self._entries)


_REGISTRY = None


def thread_registry():
    """Registre global des threads de génération (créé dans le thread principal)."""
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _ThreadRegistry()
    return _REGISTRY


def start_worker(worker):
    """Démarrer un worker dans un nouveau QThread géré automatiquement."""
    return thread_registry().start(worker)


# ---------------------------------------------------------------------------
# Widgets de chat
# ---------------------------------------------------------------------------

class ChatInput(QPlainTextEdit):
    """Zone de saisie multiligne : Entrée envoie, Maj+Entrée insère un saut de ligne."""

    submitted = pyqtSignal()
    history_up = pyqtSignal()
    #: Image collée depuis le presse-papiers (QImage)
    image_pasted = pyqtSignal(object)
    #: Fichiers déposés ou collés (liste de chemins)
    files_dropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setTabChangesFocus(True)
        self.setMinimumHeight(48)
        self.setMaximumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                self.submitted.emit()
                return
        if key == Qt.Key.Key_Up and not self.toPlainText():
            self.history_up.emit()
            return
        super().keyPressEvent(event)

    @staticmethod
    def _local_files(source):
        if not source.hasUrls():
            return []
        return [url.toLocalFile() for url in source.urls() if url.isLocalFile()]

    def canInsertFromMimeData(self, source):
        if source.hasImage() or self._local_files(source):
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        files = self._local_files(source)
        if files:
            self.files_dropped.emit(files)
            return
        # Une image seule (capture d'écran) ; un texte accompagné d'une image est collé
        # comme du texte
        if source.hasImage() and not source.hasText():
            self.image_pasted.emit(source.imageData())
            return
        super().insertFromMimeData(source)


class MessageBubble(QFrame):
    """Affichage d'un message (bulle) avec ses actions."""

    run_code_requested = pyqtSignal(str)
    fix_requested = pyqtSignal()

    def __init__(self, message, allow_code=True, parent=None):
        super().__init__(parent)
        self.message = message
        self.allow_code = allow_code
        self.setObjectName("messageBubble")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(4)

        self.header = QLabel()
        self.header.setStyleSheet("color: #757575; font-size: 10px; background: transparent;"
                                  " border: none;")
        layout.addWidget(self.header)

        self.body = QLabel()
        self.body.setWordWrap(True)
        # Les liens sont filtrés (http/https uniquement) et confirmés avant ouverture
        self.body.setOpenExternalLinks(False)
        self.body.linkActivated.connect(lambda url: open_link_safely(url, self))
        self.body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
        )
        self.body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.body.setMinimumWidth(50)
        self.body.setStyleSheet("background: transparent; border: none;")
        layout.addWidget(self.body)

        self.attachments_label = QLabel()
        self.attachments_label.setWordWrap(True)
        self.attachments_label.setStyleSheet("color: #546e7a; font-size: 11px; "
                                             "background: transparent; border: none;")
        self.attachments_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.attachments_label)

        self.actions_layout = QHBoxLayout()
        self.actions_layout.setContentsMargins(0, 0, 0, 0)
        self.actions_layout.setSpacing(4)
        layout.addLayout(self.actions_layout)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.body.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.body.customContextMenuRequested.connect(self._show_context_menu)

        self.update_message(message)

    def _style_key(self):
        kind = self.message.get("kind", "chat")
        if self.message.get("is_user"):
            return "user"
        if kind == "execution":
            success = (self.message.get("meta") or {}).get("success", True)
            return "execution_ok" if success else "execution_error"
        if kind in ("info", "error"):
            return kind
        return "assistant"

    def update_message(self, message):
        """Mettre à jour le contenu (et les actions) de la bulle."""
        self.message = message
        background, border, text = MESSAGE_STYLES[self._style_key()]
        self.setStyleSheet(
            f"QFrame#messageBubble {{ background-color: {background}; "
            f"border: 1px solid {border}; border-radius: 10px; }}"
            f" QLabel {{ color: {text}; }}"
        )

        timestamp = message.get("timestamp") or datetime.now()
        author = {
            "user": self.tr("Vous"),
            "execution_ok": self.tr("Exécution du code"),
            "execution_error": self.tr("Exécution du code"),
            "info": self.tr("Information"),
            "error": self.tr("Erreur"),
        }.get(self._style_key(), self.tr("Assistant IA"))
        self.header.setText(f"{author} · {timestamp.strftime('%H:%M:%S')}")

        set_label_content(self.body, message.get("content"), message.get("format", "markdown"))
        attachments = valid_attachments(message.get("meta")) if message.get("is_user") else []
        self.attachments_label.setText("   ".join(attachment_label(a) for a in attachments))
        self.attachments_label.setVisible(bool(attachments))
        self._rebuild_actions()

    def set_streaming_text(self, text):
        """Afficher un texte partiel pendant le streaming."""
        set_label_content(self.body, text + " ▍", "markdown")

    def _rebuild_actions(self):
        while self.actions_layout.count():
            item = self.actions_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        message = self.message
        kind = message.get("kind", "chat")
        has_actions = False

        imported = bool((message.get("meta") or {}).get("imported"))
        if not message.get("is_user") and kind == "chat" and self.allow_code:
            blocks = extract_python_blocks(message.get("content") or "")
            if imported and blocks:
                notice = QLabel(self.tr("Code importé : exécution désactivée"))
                notice.setToolTip(self.tr(
                    "Ce message provient d'une conversation importée : son code n'a pas été "
                    "généré par votre assistant et ne peut pas être exécuté directement. "
                    "Copiez-le et relisez-le si vous souhaitez l'utiliser."))
                notice.setStyleSheet("color: #757575; font-style: italic;")
                self.actions_layout.addWidget(notice)
            for index, block in enumerate(blocks, start=1):
                if imported:
                    copy_button = self._make_button(self.tr("Copier le code"))
                    copy_button.clicked.connect(
                        lambda _=False, code=block.code: QApplication.clipboard().setText(code))
                    self.actions_layout.addWidget(copy_button)
                    has_actions = True
                    continue
                label = self.tr("▶ Exécuter le code") if len(blocks) == 1 \
                    else self.tr("▶ Exécuter le bloc {}").format(index)
                button = self._make_button(label, self.tr("Exécuter ce code Python dans QGIS"))
                button.clicked.connect(
                    lambda _=False, code=block.code: self.run_code_requested.emit(code))
                self.actions_layout.addWidget(button)
                copy_button = self._make_button(self.tr("Copier le code"))
                copy_button.clicked.connect(
                    lambda _=False, code=block.code: QApplication.clipboard().setText(code))
                self.actions_layout.addWidget(copy_button)
                has_actions = True

        if kind == "execution" and not (message.get("meta") or {}).get("success", True):
            button = self._make_button(self.tr("🛠 Demander une correction à l'IA"))
            button.clicked.connect(self.fix_requested.emit)
            self.actions_layout.addWidget(button)
            has_actions = True

        if has_actions:
            self.actions_layout.addStretch()

    def _make_button(self, text, tooltip=""):
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tooltip or text)
        button.setAutoRaise(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _show_context_menu(self, pos):
        menu = QMenu(self)
        selected = self.body.selectedText()
        if selected:
            menu.addAction(self.tr("Copier la sélection"),
                           lambda: QApplication.clipboard().setText(selected))
        menu.addAction(self.tr("Copier le message"),
                       lambda: QApplication.clipboard().setText(self.message.get("content", "")))
        sender = self.sender()
        menu.exec((sender or self).mapToGlobal(pos))


class ChatView(QScrollArea):
    """Zone défilante affichant les messages d'une conversation."""

    run_code_requested = pyqtSignal(str)
    fix_requested = pyqtSignal()

    def __init__(self, conv_id, parent=None):
        super().__init__(parent)
        self.conv_id = conv_id
        self.loaded = False
        self.allow_code = True
        self._bubbles = {}

        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        self.layout_ = QVBoxLayout(container)
        self.layout_.setContentsMargins(8, 8, 8, 8)
        self.layout_.setSpacing(8)
        self.welcome = QLabel()
        self.welcome.setWordWrap(True)
        self.welcome.setTextFormat(Qt.TextFormat.RichText)
        self.welcome.setStyleSheet("color: palette(text); padding: 12px;")
        self.welcome.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.layout_.addWidget(self.welcome)
        self.layout_.addStretch()
        self.setWidget(container)

        # Bulle dont le début doit rester visible ; la position est recalculée quand
        # la hauteur du contenu change (mise en page différée par Qt)
        self._anchor = None
        self._auto_scroll_value = None
        self.verticalScrollBar().rangeChanged.connect(self._on_range_changed)

    def set_welcome(self, html):
        self.welcome.setText(html)

    def load(self, conversation, allow_code=True):
        """(Re)charger tous les messages de la conversation."""
        self.allow_code = allow_code
        self.clear()
        for message in conversation.messages:
            self.add_message(message, scroll=False)
        self.loaded = True
        self._update_welcome()
        self.scroll_to_bottom()

    def clear(self):
        for bubble in list(self._bubbles.values()):
            self._remove_row(bubble)
        self._bubbles = {}
        self._update_welcome()

    def add_message(self, message, scroll=True):
        bubble = MessageBubble(message, allow_code=self.allow_code)
        bubble.run_code_requested.connect(self.run_code_requested)
        bubble.fix_requested.connect(self.fix_requested)
        self._insert_row(bubble, message.get("is_user", False))
        self._bubbles[message["id"]] = bubble
        self._update_welcome()
        if scroll:
            if message.get("is_user", False):
                self.scroll_to_bottom()
            else:
                # Afficher le début de la réponse, pas sa fin
                self.scroll_to_message(bubble)
        return bubble

    def message_ids(self):
        return self._bubbles.keys()

    def add_streaming_bubble(self):
        """Ajouter une bulle provisoire pour la réponse en cours."""
        message = {"id": "__streaming__", "content": self.tr("_Réflexion en cours…_"),
                   "is_user": False, "kind": "chat", "format": "markdown",
                   "timestamp": datetime.now()}
        bubble = MessageBubble(message, allow_code=False)
        self._insert_row(bubble, False)
        self._update_welcome(force_hide=True)
        self.scroll_to_message(bubble)
        return bubble

    def remove_bubble(self, bubble):
        if bubble is not None:
            self._remove_row(bubble)
        self._update_welcome()

    def _insert_row(self, bubble, is_user):
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        if is_user:
            row_layout.addStretch(1)
            row_layout.addWidget(bubble, 6)
        else:
            row_layout.addWidget(bubble, 12)
            row_layout.addStretch(1)
        bubble.row_widget = row
        self.layout_.insertWidget(self.layout_.count() - 1, row)

    def _remove_row(self, bubble):
        row = getattr(bubble, "row_widget", None)
        if row is not None:
            self.layout_.removeWidget(row)
            row.deleteLater()

    def _update_welcome(self, force_hide=False):
        self.welcome.setVisible(not force_hide and not self._bubbles)

    def is_near_bottom(self):
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum() - 60

    def scroll_to_bottom(self):
        self._anchor = None
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(
            self.verticalScrollBar().maximum()))

    def _message_target(self, bubble):
        """Position de défilement montrant le haut de la bulle (sans dépasser la fin)."""
        row = getattr(bubble, "row_widget", None) or bubble
        bar = self.verticalScrollBar()
        return max(0, min(bar.maximum(), row.y() - 8))

    def _apply_anchor(self):
        bubble = self._anchor
        if bubble is None:
            return
        try:
            target = self._message_target(bubble)
        except RuntimeError:  # Bulle supprimée entre-temps
            self._anchor = None
            return
        self._auto_scroll_value = target
        self.verticalScrollBar().setValue(target)

    def _on_range_changed(self, _minimum, _maximum):
        # Ne suivre la bulle que si l'utilisateur n'a pas fait défiler la vue
        if self._anchor is not None and \
                self.verticalScrollBar().value() == self._auto_scroll_value:
            self._apply_anchor()

    def scroll_to_message(self, bubble):
        """Faire défiler jusqu'à la fin, sauf si la bulle dépasse la hauteur visible :
        son début reste alors en haut de la vue."""
        self._anchor = bubble
        self._apply_anchor()
        QTimer.singleShot(0, self._apply_anchor)

    def follow_message(self, bubble):
        """
        Suivre une réponse qui s'allonge (streaming) tant que son début reste visible,
        et seulement si l'utilisateur n'a pas fait défiler la vue entre-temps.
        """
        if self.verticalScrollBar().value() != self._auto_scroll_value and \
                not self.is_near_bottom():
            return
        self.scroll_to_message(bubble)


class CodeConfirmDialog(QDialog):
    """Demande de confirmation (avec possibilité d'édition) avant d'exécuter du code."""

    def __init__(self, code, risks, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Exécuter le code proposé par l'IA ?"))
        self.resize(720, 480)
        layout = QVBoxLayout(self)

        intro = QLabel(self.tr(
            "Vérifiez le code avant de l'exécuter. Il s'exécutera dans QGIS avec vos droits "
            "et peut modifier votre projet ou vos données. Vous pouvez le modifier ci-dessous."))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        if risks:
            warning = QLabel(self.tr("⚠️ Opérations sensibles détectées : {}").format(
                ", ".join(tr_text(r) for r in risks)))
            warning.setWordWrap(True)
            warning.setStyleSheet("color: #b45309; font-weight: bold;")
            layout.addWidget(warning)
        disclaimer = QLabel(self.tr(
            "La détection automatique est indicative et ne garantit pas que le code est "
            "sans danger : relisez-le entièrement. Le contenu de vos données (noms de "
            "couches, de champs, valeurs) peut avoir influencé la réponse de l'IA."))
        disclaimer.setWordWrap(True)
        disclaimer.setStyleSheet("color: #757575;")
        layout.addWidget(disclaimer)

        self.editor = QPlainTextEdit(code)
        font = QFont("monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.editor.setFont(font)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.editor, 1)

        buttons = QDialogButtonBox()
        self.run_button = buttons.addButton(self.tr("Exécuter"),
                                            QDialogButtonBox.ButtonRole.AcceptRole)
        self.run_button.setAutoDefault(False)
        self.cancel_button = buttons.addButton(self.tr("Annuler"),
                                               QDialogButtonBox.ButtonRole.RejectRole)
        # « Entrée » annule : l'exécution demande un clic explicite
        self.cancel_button.setDefault(True)
        self.cancel_button.setFocus()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def code(self):
        return self.editor.toPlainText()


# ---------------------------------------------------------------------------
# Widget principal
# ---------------------------------------------------------------------------

class ToolConfirmDialog(QDialog):
    """Demande de confirmation avant un outil qui modifie le projet."""

    def __init__(self, call, risks, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Action demandée par l'IA"))
        self.resize(560, 380)
        layout = QVBoxLayout(self)

        tool = TOOLS_BY_NAME.get(call.name)
        intro = QLabel(self.tr("L'IA souhaite exécuter l'action suivante sur votre projet :")
                       + f"<br><b>{html_lib.escape(describe_call(call))}</b>")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        if tool is not None:
            description = QLabel(html_lib.escape(tool.description))
            description.setWordWrap(True)
            description.setStyleSheet("color: #616161;")
            layout.addWidget(description)

        if risks:
            warning = QLabel("⚠ " + self.tr("Attention :") + "<ul>" + "".join(
                f"<li>{html_lib.escape(r)}</li>" for r in risks) + "</ul>")
            warning.setWordWrap(True)
            warning.setStyleSheet("color: #b45309;")
            layout.addWidget(warning)

        layout.addWidget(QLabel(self.tr("Arguments :")))
        arguments = QPlainTextEdit()
        arguments.setReadOnly(True)
        arguments.setFont(QFont("Monospace"))
        arguments.setPlainText(json.dumps(call.arguments or {}, ensure_ascii=False, indent=2))
        layout.addWidget(arguments, 1)

        buttons = QDialogButtonBox()
        run_button = buttons.addButton(self.tr("Exécuter"),
                                       QDialogButtonBox.ButtonRole.AcceptRole)
        cancel_button = buttons.addButton(self.tr("Refuser"),
                                          QDialogButtonBox.ButtonRole.RejectRole)
        run_button.setAutoDefault(False)
        cancel_button.setDefault(True)
        cancel_button.setFocus()
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class AIAssistantWidget(QWidget):
    """
    Widget de chat de l'Assistant IA QGIS.

    Il permet de :
    - converser avec un modèle de langage (avec historique et contexte du projet) ;
    - suivre la réponse en direct (streaming) et l'interrompre ;
    - exécuter le code PyQGIS proposé par l'IA, après confirmation ;
    - gérer plusieurs conversations (onglets), les exporter et les importer.
    """

    settings_requested = pyqtSignal()

    def __init__(self, iface, settings, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.settings = settings
        self.prefs = PluginSettings(settings)

        self.project_analyzer = ProjectAnalyzer(iface)
        self.tools_executor = QGISToolsExecutor(iface)
        self.toolbox = QgisToolbox(iface)
        self.conversation_manager = ConversationManager(settings)

        self._views = {}
        self._request_counter = 0
        self._active_request = None   # (request_id, conv_id)
        self._active_worker = None
        self._live_bubble = None
        self._live_text = ""
        self._sent_history = []
        self._tool_log = []
        self._expression_dialog = None
        self._pending_attachments = []
        self._zone_tool = None
        self._previous_map_tool = None
        self._request_has_images = False

        self._setup_ui()
        self._setup_connections()
        self._build_tabs()
        self.reload_settings()

    # -- Construction de l'interface -------------------------------------------

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # Barre d'actions
        toolbar = QHBoxLayout()
        toolbar.setSpacing(2)
        self.new_conv_button = self._tool_button("new.svg", self.tr("Nouvelle conversation"))
        self.analyze_button = self._tool_button("analyze.svg", self.tr("Analyser le projet"))
        self.tools_button = self._tool_button("tools.svg", self.tr("Outils disponibles"))
        self.expression_button = self._tool_button(None, self.tr(
            "Assistant d'expressions et de symbologie : sélection, champ calculé, "
            "étiquettes ou style d'une couche, décrits en langage naturel"))
        self.expression_button.setText("ε")
        self.suggestions_button = self._tool_button(None, self.tr("Suggestions"))
        self.suggestions_button.setText(self.tr("Suggestions"))
        self.suggestions_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.suggestions_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.suggestions_button.setMenu(self._build_suggestions_menu())
        self.regenerate_button = self._tool_button(None, self.tr("Régénérer la dernière réponse"))
        self.regenerate_button.setText("↻")
        self.more_button = self._tool_button(None, self.tr("Plus d'actions"))
        self.more_button.setText("⋯")
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_button.setMenu(self._build_more_menu())
        self.settings_button = self._tool_button("settings.svg", self.tr("Paramètres"))

        for button in (self.new_conv_button, self.analyze_button, self.tools_button,
                       self.expression_button, self.suggestions_button,
                       self.regenerate_button):
            toolbar.addWidget(button)
        toolbar.addStretch()
        toolbar.addWidget(self.more_button)
        toolbar.addWidget(self.settings_button)
        layout.addLayout(toolbar)

        # Onglets de conversations
        self.tabs = QTabWidget()
        self.tabs.setTabBar(ConversationTabBar(self))
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        layout.addWidget(self.tabs, 1)

        # Ligne d'options
        options = QHBoxLayout()
        self.context_checkbox = QCheckBox(self.tr("Contexte du projet"))
        self.context_checkbox.setToolTip(self.tr(
            "Joindre à chaque requête une description du projet envoyée au fournisseur "
            "d'IA : nom du fichier du projet, SCR, emprise affichée, noms des couches et "
            "de leurs champs, couche active et sélection (et quelques entités d'exemple si "
            "activé dans les paramètres). Les résultats des codes exécutés sont aussi "
            "transmis avec les messages suivants."))
        self.model_label = QLabel()
        self.model_label.setStyleSheet("color: #757575;")
        self.model_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        options.addWidget(self.context_checkbox)
        options.addStretch()
        options.addWidget(self.model_label)
        layout.addLayout(options)

        # Pièces jointes en attente
        self.attachments_bar = QWidget()
        self.attachments_layout = QHBoxLayout(self.attachments_bar)
        self.attachments_layout.setContentsMargins(0, 0, 0, 0)
        self.attachments_layout.setSpacing(4)
        self.attachments_bar.setVisible(False)
        layout.addWidget(self.attachments_bar)

        # Saisie
        input_row = QHBoxLayout()
        attach_column = QVBoxLayout()
        attach_column.setSpacing(2)
        self.attach_button = self._tool_button(None, self.tr(
            "Joindre des fichiers (texte, CSV, GeoJSON, Python… ou images). Vous pouvez aussi "
            "les déposer dans la zone de saisie, ou coller une image (Ctrl+V)."))
        self.attach_button.setText("📎")
        self.zone_button = self._tool_button(None, self.tr(
            "Désigner une zone de la carte : tracez un rectangle, l'IA reçoit son emprise, "
            "les entités qu'elle contient et une image de la zone (réglable dans les "
            "paramètres)."))
        self.zone_button.setText("⌖")
        self.zone_button.setCheckable(True)
        attach_column.addWidget(self.attach_button)
        attach_column.addWidget(self.zone_button)
        input_row.addLayout(attach_column)
        self.input_field = ChatInput()
        self.input_field.setPlaceholderText(self.tr(
            "Posez une question ou demandez une action… (Entrée pour envoyer, "
            "Maj+Entrée pour un saut de ligne)"))
        self.send_button = QPushButton(self.tr("Envoyer"))
        self.send_button.setIcon(plugin_icon("send.svg"))
        self.send_button.setMinimumHeight(48)
        input_row.addWidget(self.input_field, 1)
        input_row.addWidget(self.send_button)
        layout.addLayout(input_row)

        self.status_label = QLabel()
        self.status_label.setStyleSheet("color: #757575; font-size: 11px;")
        layout.addWidget(self.status_label)

    def _tool_button(self, icon, tooltip):
        button = QToolButton()
        if icon:
            button.setIcon(plugin_icon(icon))
        button.setToolTip(tooltip)
        button.setAutoRaise(True)
        return button

    def _build_suggestions_menu(self):
        menu = QMenu(self)
        for label, prompt, send_now in QUICK_PROMPTS:
            action = menu.addAction(tr_text(label))
            action.triggered.connect(
                lambda _=False, p=prompt, s=send_now: self._use_quick_prompt(p, s))
        return menu

    def _build_more_menu(self):
        menu = QMenu(self)
        menu.addAction(self.tr("Exporter en Markdown…"), lambda: self.export_current("md"))
        menu.addAction(self.tr("Exporter en JSON…"), lambda: self.export_current("json"))
        menu.addAction(self.tr("Importer une conversation…"), self.import_conversation)
        menu.addSeparator()
        menu.addAction(self.tr("Renommer la conversation…"),
                       lambda: self.rename_conversation(self.current_conv_id()))
        menu.addAction(self.tr("Effacer la conversation"), self._clear_current_conversation)
        menu.addAction(self.tr("Supprimer toutes les conversations…"),
                       self._delete_all_conversations)
        return menu

    def _setup_connections(self):
        self.send_button.clicked.connect(self._on_send_clicked)
        self.input_field.submitted.connect(self._on_send_clicked)
        self.input_field.history_up.connect(self._recall_last_message)
        self.input_field.image_pasted.connect(self._on_image_pasted)
        self.input_field.files_dropped.connect(self.attach_files)
        self.attach_button.clicked.connect(self._choose_files)
        self.zone_button.clicked.connect(self._on_zone_button)
        self.analyze_button.clicked.connect(self._analyze_project)
        self.tools_button.clicked.connect(self._show_available_tools)
        self.expression_button.clicked.connect(self.open_expression_assistant)
        self.new_conv_button.clicked.connect(self._create_new_conversation)
        self.regenerate_button.clicked.connect(self.regenerate_last_response)
        self.settings_button.clicked.connect(self.settings_requested)
        self.context_checkbox.toggled.connect(
            lambda checked: self.prefs.set("include_project_context", checked))

        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.tabCloseRequested.connect(self._on_tab_close_requested)

        manager = self.conversation_manager
        manager.conversation_created.connect(self._on_conversation_created)
        manager.conversation_switched.connect(self._on_conversation_switched)
        manager.conversation_deleted.connect(self._on_conversation_deleted)
        manager.conversation_updated.connect(self._on_conversation_updated)
        manager.message_added.connect(self._on_message_added)

    # -- Paramètres --------------------------------------------------------------

    def reload_settings(self):
        """Relire les paramètres (après modification dans le dialogue des paramètres)."""
        self.context_checkbox.blockSignals(True)
        self.context_checkbox.setChecked(self.prefs.get_bool("include_project_context"))
        self.context_checkbox.blockSignals(False)
        self.model_label.setText(self.prefs.model_label())
        self.model_label.setToolTip(self.tr("Modèle utilisé — modifiable dans les paramètres"))

        allow_code = self.prefs.get_bool("enable_code_execution")
        for conv_id, view in self._views.items():
            view.set_welcome(self._welcome_html())
            if view.loaded and view.allow_code != allow_code:
                conv = self.conversation_manager.get_conversation(conv_id)
                if conv:
                    view.load(conv, allow_code)
        self._update_status_idle()

    def _welcome_html(self):
        html = self.tr(
            "<h3>Bienvenue dans l'Assistant IA QGIS</h3>"
            "<p>Je peux vous aider à :</p><ul>"
            "<li>comprendre et analyser votre projet (couches, champs, SCR) ;</li>"
            "<li>écrire des expressions QGIS et du code PyQGIS ;</li>"
            "<li>lancer des géotraitements, sélectionner des entités ou styler une "
            "couche : l'IA utilise directement les outils QGIS (les modifications sont "
            "confirmées) ou propose du code exécutable en un clic ;</li>"
            "<li>répondre à vos questions sur les SIG et QGIS.</li></ul>"
            "<p><i>Astuce : le menu <b>Suggestions</b> propose des demandes prêtes à "
            "l'emploi, et le bouton <b>ε</b> ouvre l'assistant d'expressions et de "
            "symbologie. Le bouton <b>⌖</b> désigne une zone de la carte et <b>📎</b> "
            "joint des fichiers ou des images (glisser-déposer et Ctrl+V acceptés).</i></p>")
        try:
            # Sans déchiffrer la clé (évite de demander le mot de passe principal)
            LLMClient(self.prefs.llm_config(with_secret=False)).check_config()
        except LLMError as exc:
            html += "<p style='color:#b45309'><b>⚠ {}</b></p>".format(
                html_lib.escape(str(exc)))
        return html

    def _update_status_idle(self):
        if self._active_request is None:
            self.status_label.setText("")

    # -- Onglets ---------------------------------------------------------------

    def _build_tabs(self):
        self.tabs.blockSignals(True)
        for conv in self.conversation_manager.get_all_conversations():
            self._add_tab(conv)
        self.tabs.blockSignals(False)
        current = self.conversation_manager.current_conversation
        if current:
            self._select_tab(current.id)
            self._ensure_loaded(current.id)

    def _add_tab(self, conv, index=None):
        view = ChatView(conv.id)
        view.set_welcome(self._welcome_html())
        view.run_code_requested.connect(self.run_code)
        view.fix_requested.connect(self.request_fix)
        self._views[conv.id] = view
        if index is None:
            self.tabs.addTab(view, conv.title)
            index = self.tabs.count() - 1
        else:
            self.tabs.insertTab(index, view, conv.title)
        self._update_tab_tooltip(conv)
        return view

    def _update_tab_tooltip(self, conv):
        view = self._views.get(conv.id)
        if view is None:
            return
        index = self.tabs.indexOf(view)
        if index >= 0:
            self.tabs.setTabText(index, conv.title)
            self.tabs.setTabToolTip(index, self.tr("{}\nCréée le {}").format(
                conv.title, conv.created_at.strftime('%d/%m/%Y %H:%M')))

    def _select_tab(self, conv_id):
        view = self._views.get(conv_id)
        if view is not None:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentWidget(view)
            self.tabs.blockSignals(False)

    def _ensure_loaded(self, conv_id):
        view = self._views.get(conv_id)
        conv = self.conversation_manager.get_conversation(conv_id)
        if view is not None and conv is not None and not view.loaded:
            view.load(conv, self.prefs.get_bool("enable_code_execution"))

    def conv_id_at(self, index):
        widget = self.tabs.widget(index)
        return getattr(widget, "conv_id", None)

    def current_conv_id(self):
        return self.conv_id_at(self.tabs.currentIndex())

    def current_view(self):
        return self._views.get(self.current_conv_id())

    def _on_tab_changed(self, index):
        conv_id = self.conv_id_at(index)
        if conv_id:
            self._ensure_loaded(conv_id)
            self.conversation_manager.switch_conversation(conv_id)

    def _on_tab_close_requested(self, index):
        conv_id = self.conv_id_at(index)
        if not conv_id:
            return
        conv = self.conversation_manager.get_conversation(conv_id)
        if conv and conv.messages:
            reply = QMessageBox.question(
                self, self.tr("Supprimer la conversation"),
                self.tr("Voulez-vous vraiment supprimer la conversation « {} » ?").format(
                    conv.title),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        if self._active_request and self._active_request[1] == conv_id:
            self.stop_generation()
        self.conversation_manager.delete_conversation(conv_id)

    def _on_conversation_created(self, conv):
        if conv.id not in self._views:
            self.tabs.blockSignals(True)
            self._add_tab(conv, 0)
            self.tabs.blockSignals(False)

    def _on_conversation_switched(self, conv):
        self._select_tab(conv.id)
        self._ensure_loaded(conv.id)

    def _on_conversation_deleted(self, conv_id):
        view = self._views.pop(conv_id, None)
        if view is not None:
            self.tabs.blockSignals(True)
            self.tabs.removeTab(self.tabs.indexOf(view))
            self.tabs.blockSignals(False)
            view.deleteLater()

    def _on_conversation_updated(self, conv):
        self._update_tab_tooltip(conv)
        view = self._views.get(conv.id)
        # Ne recharger que si la liste des messages a changé (effacement, suppression)
        if view is not None and view.loaded and \
                list(view.message_ids()) != [m["id"] for m in conv.messages]:
            view.load(conv, self.prefs.get_bool("enable_code_execution"))

    def _on_message_added(self, conv, message):
        view = self._views.get(conv.id)
        if view is not None and view.loaded:
            view.add_message(message)

    # -- Envoi des messages ----------------------------------------------------

    def is_busy(self):
        return self._active_request is not None

    def _on_send_clicked(self):
        if self.is_busy():
            self.stop_generation()
            return
        text = self.input_field.toPlainText().strip()
        attachments = list(self._pending_attachments)
        if not text and not attachments:
            return
        if not text:
            text = self.tr("(voir les pièces jointes)")
        self.input_field.clear()
        self.send_text(text, attachments)

    def send_text(self, text, attachments=None):
        """Envoyer un message de l'utilisateur (et ses pièces jointes)."""
        if self.is_busy() or not text.strip():
            return
        conv = self.conversation_manager.current_conversation
        if conv is None:
            conv = self.conversation_manager.create_conversation()
        self._sent_history.append(text)
        meta = None
        if attachments:
            meta = {"attachments": list(attachments)}
            if any(a.get("type") == "image" for a in attachments):
                # Seules les images du dernier message sont conservées
                for message in conv.messages:
                    strip_image_data(message.get("meta"))
            self.clear_attachments()
        self.conversation_manager.add_message(conv.id, text, is_user=True, fmt="plain",
                                              meta=meta)
        self._request_response(conv.id)

    # -- Pièces jointes -------------------------------------------------------------

    def add_attachments(self, attachments):
        """Ajouter des pièces jointes au prochain message."""
        for attachment in attachments:
            if len(self._pending_attachments) >= MAX_ATTACHMENTS:
                self.status_label.setText(self.tr(
                    "{} pièces jointes au plus par message.").format(MAX_ATTACHMENTS))
                break
            self._pending_attachments.append(attachment)
        self._refresh_attachments_bar()

    def remove_attachment(self, index):
        if 0 <= index < len(self._pending_attachments):
            del self._pending_attachments[index]
        self._refresh_attachments_bar()

    def clear_attachments(self):
        self._pending_attachments = []
        self._refresh_attachments_bar()

    def pending_attachments(self):
        return list(self._pending_attachments)

    def _refresh_attachments_bar(self):
        while self.attachments_layout.count():
            item = self.attachments_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        for index, attachment in enumerate(self._pending_attachments):
            chip = QToolButton()
            chip.setText(attachment_label(attachment) + "  ✕")
            chip.setToolTip(self.tr("Contenu envoyé à l'IA (cliquer pour retirer) :") +
                            "\n\n" + attachment_preview(attachment))
            chip.setStyleSheet("QToolButton { background: #eceff1; border: 1px solid #cfd8dc;"
                               " border-radius: 8px; padding: 1px 6px; }")
            chip.clicked.connect(lambda _=False, i=index: self.remove_attachment(i))
            self.attachments_layout.addWidget(chip)
        self.attachments_layout.addStretch()
        self.attachments_bar.setVisible(bool(self._pending_attachments))

    def _choose_files(self):
        patterns = " ".join(f"*{ext}" for ext in sorted(TEXT_EXTENSIONS | IMAGE_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("Joindre des fichiers"), "",
            self.tr("Fichiers pris en charge ({});;Tous les fichiers (*)").format(patterns))
        if paths:
            self.attach_files(paths)

    def attach_files(self, paths):
        """Joindre des fichiers au prochain message (les erreurs sont signalées)."""
        errors = []
        loaded = []
        for path in paths:
            try:
                loaded.append(load_file(path))
            except AttachmentError as exc:
                errors.append(f"{os.path.basename(path)} : {exc}")
        self.add_attachments(loaded)
        if errors:
            QMessageBox.warning(self, self.tr("Pièces jointes"),
                                self.tr("Certains fichiers n'ont pas été joints :") + "\n\n" +
                                "\n".join(errors))
        self.input_field.setFocus()

    def _on_image_pasted(self, image):
        from qgis.PyQt.QtGui import QImage
        if not isinstance(image, QImage):
            with contextlib.suppress(Exception):
                image = QImage(image)
        try:
            name = self.tr("Image collée {}").format(datetime.now().strftime("%H:%M:%S"))
            self.add_attachments([image_from_qimage(image, name, kind="clipboard")])
        except (AttachmentError, TypeError) as exc:
            self.status_label.setText(self.tr("Image non jointe : {}").format(exc))

    # -- Zone de la carte -------------------------------------------------------------

    def _map_canvas(self):
        with contextlib.suppress(Exception):
            return self.iface.mapCanvas()
        return None

    def _on_zone_button(self, checked):
        if checked:
            self.start_zone_capture()
        else:
            self._stop_zone_capture()

    def start_zone_capture(self):
        """Activer l'outil de carte qui permet de tracer la zone à désigner."""
        canvas = self._map_canvas()
        if canvas is None:
            self.zone_button.setChecked(False)
            return
        try:
            self._zone_tool = create_zone_tool(canvas, self._on_zone_drawn,
                                               self._stop_zone_capture)
            self._previous_map_tool = canvas.mapTool()
            canvas.setMapTool(self._zone_tool)
            self._zone_tool.deactivated.connect(self._on_zone_tool_deactivated)
        except Exception as exc:  # noqa: BLE001
            self.zone_button.setChecked(False)
            self._zone_tool = None
            self.status_label.setText(self.tr("Outil de zone indisponible : {}").format(exc))
            return
        self.zone_button.setChecked(True)
        self.status_label.setText(self.tr(
            "Tracez un rectangle sur la carte pour désigner la zone (Échap pour annuler)."))

    def _stop_zone_capture(self):
        canvas = self._map_canvas()
        tool = self._zone_tool
        self._zone_tool = None
        if canvas is not None and tool is not None and canvas.mapTool() is tool:
            previous = self._previous_map_tool
            if previous is not None:
                with contextlib.suppress(Exception):
                    canvas.setMapTool(previous)
            else:
                canvas.unsetMapTool(tool)
        self._previous_map_tool = None
        self.zone_button.setChecked(False)
        if self._active_request is None:
            self.status_label.setText("")

    def _on_zone_tool_deactivated(self):
        # L'utilisateur a choisi un autre outil de carte
        if self._zone_tool is not None:
            self._zone_tool = None
            self._previous_map_tool = None
            self.zone_button.setChecked(False)
            if self._active_request is None:
                self.status_label.setText("")

    def _on_zone_drawn(self, rect):
        canvas = self._map_canvas()
        self._stop_zone_capture()
        if canvas is None or rect is None or rect.isEmpty() or rect.width() <= 0 \
                or rect.height() <= 0:
            self.status_label.setText(self.tr("Zone vide : tracez un rectangle."))
            return
        self.attach_zone(rect, canvas)

    def attach_zone(self, rect, canvas=None):
        """Joindre la zone ``rect`` (SCR de la carte) au prochain message."""
        canvas = canvas or self._map_canvas()
        try:
            attachments = zone_attachments(canvas, rect,
                                           include_image=self.prefs.get_bool(
                                               "zone_include_image"))
        except Exception as exc:  # noqa: BLE001
            log(f"Impossible de décrire la zone : {exc}", "Warning")
            self.status_label.setText(self.tr("Impossible de décrire la zone : {}").format(exc))
            return
        # Une seule zone à la fois : la nouvelle remplace la précédente
        self._pending_attachments = [a for a in self._pending_attachments
                                     if a.get("kind") != "zone"]
        self.add_attachments(attachments)
        if not self.input_field.toPlainText().strip():
            self.input_field.setPlainText(self.tr("Dans la zone désignée, "))
            cursor = self.input_field.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.input_field.setTextCursor(cursor)
        self.input_field.setFocus()
        self.status_label.setText(self.tr("Zone jointe au prochain message."))

    def _recall_last_message(self):
        if self._sent_history:
            self.input_field.setPlainText(self._sent_history[-1])
            cursor = self.input_field.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.input_field.setTextCursor(cursor)

    def _use_quick_prompt(self, prompt, send_now):
        if send_now and not self.is_busy():
            self.send_text(tr_text(prompt))
        else:
            self.input_field.setPlainText(tr_text(prompt))
            self.input_field.setFocus()
            cursor = self.input_field.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.input_field.setTextCursor(cursor)

    def _build_system_prompt(self):
        context = ""
        if self.context_checkbox.isChecked():
            try:
                context = self.project_analyzer.build_llm_context(
                    include_fields=self.prefs.get_bool("context_include_fields"),
                    sample_rows=self.prefs.get_int("context_sample_rows", 0, 50),
                    max_layers=self.prefs.get_int("context_max_layers", 1, 500),
                )
            except Exception as exc:  # noqa: BLE001
                log(f"Impossible de construire le contexte du projet : {exc}", "Warning")
        return build_system_prompt(
            custom_instructions=self.prefs.get_str("system_prompt"),
            project_context=context,
            allow_code=self.prefs.get_bool("enable_code_execution"),
            allow_tools=self.prefs.get_bool("enable_tools"),
        )

    def _request_response(self, conv_id):
        """Demander une réponse au modèle pour la conversation donnée."""
        conv = self.conversation_manager.get_conversation(conv_id)
        if conv is None:
            return
        history = conv.llm_history(self.prefs.get_int("history_messages", 0, 500))
        if not history or history[-1]["role"] != "user":
            return

        config = self.prefs.llm_config(self._build_system_prompt())
        try:
            if not config.api_key and self.prefs.has_api_key():
                raise LLMError(self.tr(
                    "Impossible de déchiffrer la clé API : le mot de passe principal de "
                    "QGIS est nécessaire pour accéder à la base d'authentification."))
            LLMClient(config).check_config()
        except LLMError as exc:
            self._add_error(conv_id, str(exc), offer_settings=True)
            return

        self._request_counter += 1
        request_id = self._request_counter
        self._active_request = (request_id, conv_id)
        self._live_text = ""
        view = self._views.get(conv_id)
        self._live_bubble = view.add_streaming_bubble() if view else None

        self._request_has_images = has_images(history)
        stream = self.prefs.get_bool("streaming")
        tools = tool_definitions() if self.prefs.get_bool("enable_tools") else None
        self._tool_log = []
        worker = ChatWorker(request_id, config, history, stream, tools=tools,
                            max_tool_rounds=self.prefs.get_int("max_tool_rounds", 1, 50))
        worker.delta.connect(self._on_delta)
        worker.tool_requested.connect(self._on_tool_requested)
        worker.finished.connect(self._on_response_received)
        worker.failed.connect(self._on_response_error)
        worker.cancelled.connect(self._on_response_cancelled)
        self._active_worker = worker
        start_worker(worker)

        self._set_processing_state(True)
        self.status_label.setText(self.tr("Réponse en cours ({})…").format(config.model))

    def _is_current_request(self, request_id):
        return self._active_request is not None and self._active_request[0] == request_id

    def _on_delta(self, request_id, piece):
        if not self._is_current_request(request_id) or self._live_bubble is None:
            return
        self._live_text += piece
        view = self._views.get(self._active_request[1])
        self._live_bubble.set_streaming_text(self._live_text)
        if view is not None:
            view.follow_message(self._live_bubble)

    def _finish_request(self):
        conv_id = self._active_request[1] if self._active_request else None
        view = self._views.get(conv_id)
        if view is not None and self._live_bubble is not None:
            view.remove_bubble(self._live_bubble)
        self._live_bubble = None
        self._active_request = None
        self._active_worker = None
        self._set_processing_state(False)
        self.status_label.setText("")
        return conv_id

    def _on_response_received(self, request_id, text):
        if not self._is_current_request(request_id):
            return
        conv_id = self._finish_request()
        meta = None
        if self._tool_log:
            text += "\n\n" + self._tool_footer()
            meta = {"tools": [{"name": call.name, "label": describe_call(call),
                               "ok": not outcome.is_error}
                              for call, outcome in self._tool_log]}
        self.conversation_manager.add_message(conv_id, text, is_user=False, fmt="markdown",
                                              meta=meta)

    # -- Outils appelés par l'IA ------------------------------------------------------

    def _tool_footer(self):
        items = [f"{describe_call(call)} {'✗' if outcome.is_error else '✓'}"
                 for call, outcome in self._tool_log]
        return "---\n🔧 _" + self.tr("Outils utilisés :") + " " + " ; ".join(items) + "_"

    def _on_tool_requested(self, request_id, calls):
        """Exécuter dans le thread principal les outils demandés par le modèle."""
        worker = self._active_worker
        if not self._is_current_request(request_id) or worker is None:
            return
        outcomes = []
        for call in calls:
            outcome = self._run_tool_call(call)
            if not self._is_current_request(request_id):
                return  # Réponse interrompue pendant l'exécution
            outcomes.append(outcome)
            self._tool_log.append((call, outcome))
        worker.provide_tool_results(outcomes)
        if self._active_request is not None:
            self.status_label.setText(self.tr("Réponse en cours…"))

    def _run_tool_call(self, call):
        label = describe_call(call)
        self.status_label.setText("🔧 " + label + "…")
        confirm = self.prefs.get_bool("confirm_tool_actions")
        if needs_confirmation(call, confirm):
            dialog = ToolConfirmDialog(call, call_risks(call), self)
            if not dialog.exec():
                outcome = ToolOutcome(
                    "L'utilisateur a refusé cette action. Ne la relancez pas ; proposez une "
                    "alternative ou demandez-lui ce qu'il souhaite.", True, tr_text("refusé"))
                self._show_tool_activity(label, outcome)
                return outcome
        tool = TOOLS_BY_NAME.get(call.name)
        busy = tool is not None and tool.category == EDIT
        if busy:
            QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            outcome = self.toolbox.execute(call)
        finally:
            if busy:
                QGuiApplication.restoreOverrideCursor()
        log(f"Outil {call.name} : {'erreur' if outcome.is_error else 'succès'}"
            + (f" ({outcome.summary})" if outcome.summary else ""),
            "Warning" if outcome.is_error else "Info")
        self._show_tool_activity(label, outcome)
        return outcome

    def _show_tool_activity(self, label, outcome):
        """Afficher l'appel d'outil dans la bulle de réponse en cours."""
        if self._live_bubble is None:
            return
        mark = "✗" if outcome.is_error else "✓"
        detail = f" — {outcome.summary}" if outcome.summary else ""
        self._live_text += f"\n\n> 🔧 {label} {mark}{detail}\n\n"
        self._live_bubble.set_streaming_text(self._live_text)
        view = self._views.get(self._active_request[1]) if self._active_request else None
        if view is not None:
            view.follow_message(self._live_bubble)

    # -- Assistant d'expressions ------------------------------------------------------

    def open_expression_assistant(self):
        """Ouvrir l'assistant d'expressions et de symbologie."""
        from .expression_dialog import ExpressionAssistantDialog
        if self._expression_dialog is None:
            self._expression_dialog = ExpressionAssistantDialog(
                self.iface, self.prefs, self.toolbox, self)
        self._expression_dialog.refresh_layers()
        self._expression_dialog.show()
        self._expression_dialog.raise_()
        self._expression_dialog.activateWindow()

    def _on_response_error(self, request_id, error):
        if not self._is_current_request(request_id):
            return
        partial = self._live_text.strip()
        worker_config_error = bool(getattr(self._active_worker, "config_error", False))
        conv_id = self._finish_request()
        if partial:
            self.conversation_manager.add_message(
                conv_id, partial + "\n\n_[" + self.tr("Réponse incomplète") + "]_", is_user=False, fmt="markdown")
        if self._request_has_images:
            error = f"{error}\n\n" + self.tr(
                "Ce message contient des images : le modèle choisi ne les accepte peut-être "
                "pas. Retirez-les ou choisissez un modèle qui lit les images (GPT-4o, Claude, "
                "Gemini, Pixtral, llava…).")
        self._add_error(conv_id, error,
                        offer_settings=worker_config_error or _is_config_error(error))
        log(f"Erreur de réponse IA : {error}", "Warning")

    def _on_response_cancelled(self, request_id):
        if self._is_current_request(request_id):
            self._save_partial_and_finish()

    def stop_generation(self):
        """Interrompre la réponse en cours."""
        if not self.is_busy():
            return
        if self._active_worker is not None:
            self._active_worker.cancel()
        self._save_partial_and_finish()

    def _save_partial_and_finish(self):
        partial = self._live_text.strip()
        conv_id = self._finish_request()
        if partial and conv_id:
            self.conversation_manager.add_message(
                conv_id, partial + "\n\n_[" + self.tr("Réponse interrompue") + "]_", is_user=False, fmt="markdown")
        self.status_label.setText(self.tr("Réponse interrompue."))

    def _add_error(self, conv_id, error, offer_settings=False):
        text = f"⚠️ {error}"
        if offer_settings:
            text += "\n\n" + self.tr("Ouvrez les **paramètres** (icône ⚙) pour corriger "
                                     "la configuration.")
        self.conversation_manager.add_message(conv_id, text, is_user=False, kind="error",
                                              fmt="markdown")

    def _set_processing_state(self, processing):
        self.send_button.setText(self.tr("Arrêter") if processing else self.tr("Envoyer"))
        self.send_button.setToolTip(self.tr("Interrompre la réponse en cours") if processing
                                    else self.tr("Envoyer le message (Entrée)"))
        for widget in (self.regenerate_button, self.suggestions_button):
            widget.setEnabled(not processing)

    def regenerate_last_response(self):
        """Supprimer la dernière réponse de l'IA et en demander une nouvelle."""
        if self.is_busy():
            return
        conv = self.conversation_manager.current_conversation
        if conv is None:
            return
        last = conv.last_message(kinds=("chat", "execution"))
        if last is None:
            return
        if last["role"] == "assistant":
            self.conversation_manager.remove_message(conv.id, last["id"])
        # Supprimer aussi un éventuel message d'erreur final
        trailing = conv.messages[-1] if conv.messages else None
        if trailing is not None and trailing.get("kind") == "error":
            self.conversation_manager.remove_message(conv.id, trailing["id"])
        self._request_response(conv.id)

    def request_fix(self):
        """Demander à l'IA de corriger le code qui vient d'échouer."""
        if not self.is_busy():
            self.send_text(tr_text(fix_request_prompt()))

    # -- Exécution de code ---------------------------------------------------------

    def run_code(self, code):
        """Exécuter un code Python proposé par l'IA (après confirmation)."""
        if not self.prefs.get_bool("enable_code_execution"):
            QMessageBox.information(self, self.tr("Exécution désactivée"),
                                    self.tr("L'exécution de code est désactivée dans les "
                                            "paramètres."))
            return
        conv = self.conversation_manager.current_conversation
        if conv is None:
            return

        risks = find_risky_operations(code)
        # La confirmation reste obligatoire si des opérations sensibles sont détectées
        if self.prefs.get_bool("confirm_code_execution") or risks:
            dialog = CodeConfirmDialog(code, risks, self)
            if not dialog.exec():
                return
            code = dialog.code()

        syntax_error = check_syntax(code)
        if syntax_error:
            QMessageBox.warning(self, self.tr("Code invalide"), syntax_error)
            return

        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            timeout = self.prefs.get_int("execution_timeout", 0, 3600)
            result = execute_code(code, self._execution_namespace(), timeout=timeout or None)
        finally:
            QGuiApplication.restoreOverrideCursor()
        with contextlib.suppress(Exception):
            self.iface.mapCanvas().refresh()

        log(f"Code exécuté ({'succès' if result.success else 'échec'})",
            "Info" if result.success else "Warning")
        self.conversation_manager.add_message(
            conv.id, result.to_markdown(), is_user=False, kind="execution", fmt="markdown",
            meta={"code": code, "success": result.success})

    def _execution_namespace(self):
        """Variables mises à disposition du code exécuté."""
        import qgis.core as qgis_core
        namespace = {name: getattr(qgis_core, name) for name in dir(qgis_core)
                     if name.startswith(("Qgs", "Qgis"))}
        namespace.update({
            "iface": self.iface,
            "project": QgsProject.instance(),
            "QgsProject": QgsProject,
        })
        with contextlib.suppress(Exception):
            namespace["canvas"] = self.iface.mapCanvas()
        try:
            from qgis import processing
            namespace["processing"] = processing
        except ImportError:
            try:
                import processing  # noqa: F401
                namespace["processing"] = processing
            except ImportError:
                pass
        return namespace

    # -- Actions rapides ---------------------------------------------------------

    def _analyze_project(self):
        """Afficher un résumé local du projet (sans appel à l'IA)."""
        try:
            analysis = self.project_analyzer.analyze_project()
            message = self._format_project_analysis(analysis)
            self.conversation_manager.add_message_to_current(
                message, is_user=False, kind="info", fmt="markdown")
        except Exception as exc:  # noqa: BLE001
            self.conversation_manager.add_message_to_current(
                self.tr("Erreur lors de l'analyse du projet : {}").format(exc),
                is_user=False, kind="error", fmt="plain")

    def _format_project_analysis(self, analysis):
        """Formater l'analyse du projet en Markdown."""
        def cell(value):
            return str(value).replace("|", "/").replace("\n", " ")

        lines = [
            "### " + self.tr("Analyse du projet"),
            "",
            f"- **{self.tr('Nom')} :** {cell(analysis.get('project_name', ''))}",
            f"- **{self.tr('Fichier')} :** {cell(analysis.get('project_path', ''))}",
            f"- **{self.tr('SCR')} :** {cell(analysis.get('crs', ''))}",
            f"- **{self.tr('Couches')} :** {analysis.get('layer_count', 0)} "
            f"({analysis.get('vector_layer_count', 0)} {self.tr('vecteur(s)')}, "
            f"{analysis.get('raster_layer_count', 0)} {self.tr('raster(s)')})",
            "",
        ]
        layers = analysis.get("layers", [])
        if layers:
            lines.append(f"| {self.tr('Couche')} | {self.tr('Type')} | SCR | "
                         f"{self.tr('Détails')} |")
            lines.append("|---|---|---|---|")
            for layer in layers:
                lines.append(f"| {cell(layer.get('name'))} | {cell(layer.get('type'))} | "
                             f"{cell(layer.get('crs'))} | {cell(layer.get('info', ''))} |")
        extent = analysis.get("extent") or {}
        if extent:
            lines.append("")
            lines.append(f"**{self.tr('Étendue')} :** X {extent['x_min']:.2f} → "
                         f"{extent['x_max']:.2f}, Y {extent['y_min']:.2f} → "
                         f"{extent['y_max']:.2f}")
        lines.append("")
        lines.append("_" + self.tr("Astuce : demandez « Résume mon projet » pour obtenir "
                                   "l'avis de l'IA.") + "_")
        return "\n".join(lines)

    def _show_available_tools(self):
        """Rechercher et afficher des algorithmes de traitement."""
        query, ok = QInputDialog.getText(
            self, self.tr("Outils disponibles"),
            self.tr("Rechercher un algorithme (laisser vide pour un résumé par fournisseur) :"))
        if not ok:
            return
        try:
            catalog = self.tools_executor.get_algorithm_catalog()
        except Exception as exc:  # noqa: BLE001
            self.conversation_manager.add_message_to_current(
                self.tr("Erreur lors de la récupération des outils : {}").format(exc),
                is_user=False, kind="error", fmt="plain")
            return

        query = query.strip().lower()
        if query:
            matches = [a for a in catalog
                       if query in a["id"].lower() or query in a["name"].lower()]
            lines = ["### " + self.tr("Algorithmes correspondant à « {} » ({})").format(
                query, len(matches)), ""]
            for alg in matches[:60]:
                lines.append(f"- **{alg['name']}** — `{alg['id']}` ({alg['provider']})")
            if len(matches) > 60:
                lines.append(self.tr("- … et {} autres").format(len(matches) - 60))
            if not matches:
                lines.append(self.tr("Aucun algorithme trouvé."))
        else:
            providers = {}
            for alg in catalog:
                providers.setdefault(alg["provider"], []).append(alg)
            lines = ["### " + self.tr("Outils de traitement disponibles ({})").format(
                len(catalog)), ""]
            for provider in sorted(providers):
                algs = sorted(providers[provider], key=lambda a: a["name"].lower())
                examples = ", ".join(f"`{a['id']}`" for a in algs[:5])
                more = self.tr(", …") if len(algs) > 5 else ""
                lines.append(f"- **{provider}** ({len(algs)}) : {examples}{more}")
        lines.append("")
        lines.append("_" + self.tr("Demandez par exemple : « Crée un tampon de 100 m autour "
                                   "de la couche active ».") + "_")
        self.conversation_manager.add_message_to_current(
            "\n".join(lines), is_user=False, kind="info", fmt="markdown")

    # -- Gestion des conversations ---------------------------------------------

    def _create_new_conversation(self):
        self.conversation_manager.create_conversation()
        self.input_field.setFocus()

    def rename_conversation(self, conv_id):
        conv = self.conversation_manager.get_conversation(conv_id)
        if conv is None:
            return
        title, ok = QInputDialog.getText(self, self.tr("Renommer la conversation"),
                                         self.tr("Nouveau titre :"), text=conv.title)
        if ok and title.strip():
            self.conversation_manager.rename_conversation(conv_id, title.strip())

    def _clear_current_conversation(self):
        conv_id = self.current_conv_id()
        if not conv_id:
            return
        reply = QMessageBox.question(
            self, self.tr("Effacer la conversation"),
            self.tr("Êtes-vous sûr de vouloir effacer l'historique de cette conversation ?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            if self._active_request and self._active_request[1] == conv_id:
                self.stop_generation()
            self.conversation_manager.clear_conversation(conv_id)

    def _delete_all_conversations(self):
        reply = QMessageBox.question(
            self, self.tr("Supprimer toutes les conversations"),
            self.tr("Toutes les conversations seront définitivement supprimées. Continuer ?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self.stop_generation()
            self.conversation_manager.clear_all_conversations()

    def export_current(self, fmt="md", conv_id=None):
        conv_id = conv_id or self.current_conv_id()
        conv = self.conversation_manager.get_conversation(conv_id)
        if conv is None:
            return
        safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in conv.title).strip()
        if fmt == "md":
            file_filter = self.tr("Fichiers Markdown (*.md)")
            default = f"{safe or 'conversation'}.md"
        else:
            file_filter = self.tr("Fichiers JSON (*.json)")
            default = f"{safe or 'conversation'}.json"
        filepath, _ = QFileDialog.getSaveFileName(
            self, self.tr("Exporter la conversation"), default, file_filter)
        if not filepath:
            return
        extension = ".md" if fmt == "md" else ".json"
        if not filepath.lower().endswith(extension):
            filepath += extension
        if self.conversation_manager.export_conversation(conv_id, filepath):
            self.status_label.setText(self.tr("Conversation exportée : {}").format(filepath))
        else:
            QMessageBox.warning(self, self.tr("Export impossible"),
                                self.tr("La conversation n'a pas pu être exportée."))

    def import_conversation(self):
        filepath, _ = QFileDialog.getOpenFileName(
            self, self.tr("Importer une conversation"), "",
            self.tr("Fichiers JSON (*.json)"))
        if filepath and not self.conversation_manager.import_conversation(filepath):
            QMessageBox.warning(self, self.tr("Import impossible"),
                                self.tr("Le fichier n'est pas une conversation valide."))

    # -- Cycle de vie ----------------------------------------------------------------

    def shutdown(self):
        """Arrêter les traitements en cours et sauvegarder (fermeture / déchargement)."""
        with contextlib.suppress(Exception):
            self._stop_zone_capture()
        if self._active_worker is not None:
            self._active_worker.cancel()
        self._active_request = None
        self._active_worker = None
        thread_registry().cancel_all()
        self.conversation_manager.save()

    def tr(self, message):
        """Traduction d'un message."""
        return QCoreApplication.translate('AIAssistantDialog', message)


def _is_config_error(error):
    """Repli quand l'erreur ne vient pas d'une LLMError (codes HTTP, indépendants de la langue)."""
    text = str(error)
    return any(marker in text for marker in ("HTTP 401", "HTTP 403", "HTTP 404"))


class ConversationTabBar(QTabBar):
    """Barre d'onglets avec menu contextuel (renommer, exporter, fermer)."""

    def __init__(self, assistant_widget):
        super().__init__()
        self.assistant = assistant_widget
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.tabBarDoubleClicked.connect(
            lambda index: self.assistant.rename_conversation(self.assistant.conv_id_at(index)))

    def _show_context_menu(self, pos):
        index = self.tabAt(pos)
        if index < 0:
            return
        conv_id = self.assistant.conv_id_at(index)
        menu = QMenu(self)
        menu.addAction(self.tr("Renommer la conversation"),
                       lambda: self.assistant.rename_conversation(conv_id))
        menu.addAction(self.tr("Exporter en Markdown"),
                       lambda: self.assistant.export_current("md", conv_id))
        menu.addAction(self.tr("Exporter en JSON"),
                       lambda: self.assistant.export_current("json", conv_id))
        menu.addSeparator()
        menu.addAction(self.tr("Fermer la conversation"),
                       lambda: self.assistant._on_tab_close_requested(index))
        menu.exec(self.mapToGlobal(pos))

    def tr(self, message):
        return QCoreApplication.translate('ConversationTabBar', message)


# ---------------------------------------------------------------------------
# Conteneurs : fenêtre et panneau ancrable
# ---------------------------------------------------------------------------

class AIAssistantDialog(QDialog):
    """Fenêtre flottante contenant l'Assistant IA."""

    def __init__(self, iface, settings, parent=None, assistant_widget=None):
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle(self.tr("Assistant IA QGIS"))
        self.setWindowIcon(plugin_icon("icon.svg"))
        self.setMinimumSize(520, 480)
        self.resize(900, 700)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.assistant = assistant_widget or AIAssistantWidget(iface, settings, self)
        layout.addWidget(self.assistant)

        geometry = settings.value("assistant_dialog_geometry", None)
        if geometry is not None:
            try:
                self.restoreGeometry(geometry)
            except TypeError:
                pass

    def closeEvent(self, event):
        self.settings.setValue("assistant_dialog_geometry", self.saveGeometry())
        self.assistant.conversation_manager.save()
        super().closeEvent(event)

    def tr(self, message):
        return QCoreApplication.translate('AIAssistantDialog', message)


class AIAssistantDockWidget(QDockWidget):
    """Panneau ancrable contenant l'Assistant IA."""

    def __init__(self, iface, settings, parent=None, assistant_widget=None):
        super().__init__(QCoreApplication.translate('AIAssistantDialog', "Assistant IA"), parent)
        self.setObjectName("QGISAIAssistantDock")
        self.assistant = assistant_widget or AIAssistantWidget(iface, settings, self)
        self.setWidget(self.assistant)
        self.setMinimumWidth(320)
