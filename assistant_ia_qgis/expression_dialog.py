"""
Fenêtre de l'assistant d'expressions et de symbologie.

L'utilisateur choisit une couche et un objectif (sélection, champ calculé,
étiquettes ou symbologie), puis décrit en langage naturel ce qu'il veut. L'IA
propose une expression ou un style, que le plugin vérifie sur la couche avant
d'afficher un aperçu ; une proposition rejetée est renvoyée automatiquement à
l'IA pour correction. L'utilisateur peut modifier la proposition, la vérifier de
nouveau, l'appliquer et annuler un style appliqué.
"""

import contextlib
import json
from dataclasses import replace

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QFont, QGuiApplication
from qgis.PyQt.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)
from qgis.core import QgsProject, QgsVectorLayer

from .ai_tools import (
    ToolError, check_style_expressions, layer_schema_text, validate_expression,
)
from .expression_assistant import (
    FIELD_TYPES, MAX_AUTO_FIXES, MODES, AssistantReplyError, build_system_prompt,
    correction_prompt, parse_reply, sanitize_field_name,
)
from .i18n import tr as tr_text
from .llm_client import LLMClient, LLMError, ToolCall
from .project_analyzer import clean_text
from .styling import STYLE_HISTORY, StyleSpecError, describe_style_spec, parse_style_spec
from .utils import log


class ExpressionAssistantDialog(QDialog):
    """Assistant d'expressions et de symbologie (fenêtre non modale)."""

    def __init__(self, iface, prefs, toolbox, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.prefs = prefs
        self.toolbox = toolbox
        self._worker = None
        self._messages = []
        self._fixes = 0
        self._mode = "select"
        self._layer_id = None
        self._proposal = None

        self.setWindowTitle(self.tr("Assistant d'expressions et de symbologie"))
        self.resize(620, 640)
        self._setup_ui()
        self._update_mode_widgets()

    # -- Interface -------------------------------------------------------------------

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.layer_combo = QComboBox()
        self.layer_combo.currentIndexChanged.connect(self._update_undo_button)
        form.addRow(self.tr("Couche :"), self.layer_combo)
        self.mode_combo = QComboBox()
        for key, label in MODES:
            self.mode_combo.addItem(tr_text(label), key)
        self.mode_combo.currentIndexChanged.connect(self._update_mode_widgets)
        form.addRow(self.tr("Objectif :"), self.mode_combo)
        layout.addLayout(form)

        self.request_input = QPlainTextEdit()
        self.request_input.setMaximumHeight(90)
        layout.addWidget(QLabel(self.tr("Décrivez ce que vous voulez obtenir :")))
        layout.addWidget(self.request_input)

        generate_row = QHBoxLayout()
        self.generate_button = QPushButton(self.tr("Générer"))
        self.generate_button.setDefault(True)
        self.generate_button.clicked.connect(self.generate)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #616161;")
        generate_row.addWidget(self.generate_button)
        generate_row.addWidget(self.status_label, 1)
        layout.addLayout(generate_row)

        self.proposal_label = QLabel(self.tr("Proposition (modifiable) :"))
        layout.addWidget(self.proposal_label)
        self.proposal_edit = QPlainTextEdit()
        self.proposal_edit.setFont(QFont("Monospace"))
        layout.addWidget(self.proposal_edit, 1)

        field_row = QHBoxLayout()
        self.field_name_input = QLineEdit()
        self.field_name_input.setPlaceholderText(self.tr("Nom du champ"))
        self.field_type_combo = QComboBox()
        for field_type in FIELD_TYPES:
            self.field_type_combo.addItem(field_type, field_type)
        self.field_name_label = QLabel(self.tr("Champ :"))
        field_row.addWidget(self.field_name_label)
        field_row.addWidget(self.field_name_input, 1)
        field_row.addWidget(self.field_type_combo)
        layout.addLayout(field_row)

        self.explanation_label = QLabel()
        self.explanation_label.setWordWrap(True)
        self.explanation_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.explanation_label)
        self.preview_label = QLabel()
        self.preview_label.setWordWrap(True)
        self.preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.preview_label)

        buttons = QHBoxLayout()
        self.check_button = QPushButton(self.tr("Vérifier"))
        self.check_button.clicked.connect(self.check_proposal)
        self.apply_button = QPushButton(self.tr("Appliquer"))
        self.apply_button.clicked.connect(self.apply_proposal)
        self.undo_button = QPushButton(self.tr("Annuler le dernier style"))
        self.undo_button.clicked.connect(self.undo_style)
        self.copy_button = QPushButton(self.tr("Copier"))
        self.copy_button.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.proposal_edit.toPlainText()))
        close_button = QPushButton(self.tr("Fermer"))
        close_button.clicked.connect(self.close)
        for button in (self.check_button, self.apply_button, self.undo_button,
                       self.copy_button):
            buttons.addWidget(button)
        buttons.addStretch()
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

    def refresh_layers(self):
        """Remplir la liste des couches vectorielles (couche active par défaut)."""
        current = self.layer_combo.currentData()
        try:
            active = self.iface.activeLayer()
            active_id = active.id() if isinstance(active, QgsVectorLayer) else None
        except Exception:
            active_id = None
        self.layer_combo.blockSignals(True)
        self.layer_combo.clear()
        layers = [lyr for lyr in QgsProject.instance().mapLayers().values()
                  if isinstance(lyr, QgsVectorLayer)]
        for layer in sorted(layers, key=lambda lyr: lyr.name().lower()):
            self.layer_combo.addItem(clean_text(layer.name(), 80), layer.id())
        wanted = current or active_id
        index = self.layer_combo.findData(wanted) if wanted else -1
        if index < 0 and active_id:
            index = self.layer_combo.findData(active_id)
        if index >= 0:
            self.layer_combo.setCurrentIndex(index)
        self.layer_combo.blockSignals(False)
        self._update_undo_button()
        if not layers:
            self.status_label.setText(self.tr("Aucune couche vectorielle dans le projet."))

    def current_layer(self):
        layer_id = self.layer_combo.currentData()
        return QgsProject.instance().mapLayers().get(layer_id) if layer_id else None

    def current_mode(self):
        return self.mode_combo.currentData()

    def _update_mode_widgets(self, *_args):
        mode = self.current_mode()
        is_field = mode == "field"
        for widget in (self.field_name_label, self.field_name_input, self.field_type_combo):
            widget.setVisible(is_field)
        self.proposal_label.setText(self.tr("Style JSON (modifiable) :") if mode == "style"
                                    else self.tr("Expression (modifiable) :"))
        placeholders = {
            "select": self.tr("Ex. : les communes de plus de 10 000 habitants dont le nom "
                              "commence par « Saint »"),
            "field": self.tr("Ex. : la densité de population en habitants par km²"),
            "label": self.tr("Ex. : le nom en majuscules suivi de la population entre "
                             "parenthèses"),
            "style": self.tr("Ex. : colorer selon la densité de population en 5 classes, "
                             "du jaune au rouge"),
        }
        self.request_input.setPlaceholderText(placeholders.get(mode, ""))
        self.apply_button.setText({
            "select": self.tr("Sélectionner"), "field": self.tr("Ajouter le champ"),
            "label": self.tr("Étiqueter"), "style": self.tr("Appliquer le style"),
        }.get(mode, self.tr("Appliquer")))
        self._update_undo_button()

    def _update_undo_button(self, *_args):
        mode = self.current_mode()
        self.undo_button.setVisible(mode in ("style", "label"))
        self.undo_button.setEnabled(STYLE_HISTORY.can_undo(self.current_layer()))

    def _set_busy(self, busy):
        for widget in (self.generate_button, self.check_button, self.apply_button,
                       self.layer_combo, self.mode_combo):
            widget.setEnabled(not busy)
        self.generate_button.setText(self.tr("Génération…") if busy else self.tr("Générer"))

    # -- Génération ----------------------------------------------------------------

    def generate(self):
        """Demander une proposition à l'IA."""
        if self._worker is not None:
            return
        layer = self.current_layer()
        request = self.request_input.toPlainText().strip()
        if layer is None:
            self.status_label.setText(self.tr("Choisissez une couche vectorielle."))
            return
        if not request:
            self.status_label.setText(self.tr("Décrivez d'abord ce que vous voulez obtenir."))
            return
        self._mode = self.current_mode()
        self._layer_id = layer.id()
        samples = min(5, self.prefs.get_int("context_sample_rows", 0, 50))
        description = layer_schema_text(layer, sample_values=samples)
        config = self.prefs.llm_config(build_system_prompt(self._mode, description))
        config = replace(config, temperature=min(config.temperature, 0.3))
        try:
            if not config.api_key and self.prefs.has_api_key():
                raise LLMError(self.tr("Impossible de déchiffrer la clé API : le mot de passe "
                                       "principal de QGIS est nécessaire."))
            LLMClient(config).check_config()
        except LLMError as exc:
            self.status_label.setText("⚠ " + str(exc))
            return
        self._config = config
        self._messages = [{"role": "user", "content": request}]
        self._fixes = 0
        self._proposal = None
        self.explanation_label.clear()
        self.preview_label.clear()
        self._start_request()

    def _start_request(self):
        from .main_dialog import ChatWorker, start_worker
        worker = ChatWorker(0, self._config, list(self._messages), stream=False)
        worker.finished.connect(self._on_reply)
        worker.failed.connect(self._on_failed)
        worker.cancelled.connect(lambda _id: self._on_failed(_id, self.tr("Annulé.")))
        self._worker = worker
        self._set_busy(True)
        self.status_label.setText(self.tr("Génération en cours…") if not self._fixes else
                                  self.tr("Correction en cours ({}/{})…").format(
                                      self._fixes, MAX_AUTO_FIXES))
        start_worker(worker)

    def _on_failed(self, _request_id, error):
        self._worker = None
        self._set_busy(False)
        self.status_label.setText("⚠ " + error)

    def _on_reply(self, _request_id, text):
        self._worker = None
        self._set_busy(False)
        layer = QgsProject.instance().mapLayers().get(self._layer_id)
        if layer is None:
            self.status_label.setText(self.tr("La couche a été supprimée du projet."))
            return
        error = None
        try:
            proposal = parse_reply(text, self._mode)
            self._show_proposal(proposal)
            error = self._validate(layer, proposal)
        except AssistantReplyError as exc:
            error = str(exc)
        if error and self._fixes < MAX_AUTO_FIXES:
            self._fixes += 1
            self._messages += [{"role": "assistant", "content": text},
                               {"role": "user", "content": correction_prompt(error)}]
            self._start_request()
            return
        if error:
            self.status_label.setText("⚠ " + self.tr("Proposition invalide : ") + error)
        else:
            self.status_label.setText("✓ " + self.tr("Proposition vérifiée sur la couche."))
        self._update_undo_button()

    def _show_proposal(self, proposal):
        self._proposal = proposal
        if self._mode == "style":
            self.proposal_edit.setPlainText(
                json.dumps(proposal["raw_style"], ensure_ascii=False, indent=2))
        else:
            self.proposal_edit.setPlainText(proposal["expression"])
        if self._mode == "field":
            self.field_name_input.setText(proposal["field_name"])
            index = self.field_type_combo.findData(proposal["field_type"])
            if index >= 0:
                self.field_type_combo.setCurrentIndex(index)
        self.explanation_label.setText(proposal.get("explanation", ""))

    # -- Vérification et application -----------------------------------------------

    def _validate(self, layer, proposal):
        """Vérifier une proposition ; retourne un message d'erreur ou None."""
        if self._mode == "style":
            try:
                check_style_expressions(proposal["style"], layer)
            except ToolError as exc:
                self.preview_label.setText("")
                return str(exc)
            if proposal["style"].get("field") and \
                    layer.fields().lookupField(proposal["style"]["field"]) < 0:
                return self.tr("Champ « {} » introuvable dans la couche.").format(
                    proposal["style"]["field"])
            self.preview_label.setText("🎨 " + describe_style_spec(proposal["style"]))
            return None

        result = validate_expression(proposal["expression"], layer)
        if not result["valid"]:
            self.preview_label.setText("")
            return result["error"]
        if self._mode == "select":
            if "true_count" not in result:
                self.preview_label.setText("")
                return self.tr("L'expression doit être booléenne (vraie ou fausse) ; valeurs "
                               "obtenues : {}").format(
                    ", ".join(map(str, result.get("sample_values", [])[:5])))
            total = result.get("feature_count")
            self.preview_label.setText("🔎 " + self.tr("{} entité(s) sur {} correspondent.")
                                       .format(result["true_count"],
                                               total if total is not None else "?"))
        else:
            samples = ["NULL" if v is None else str(v) for v in result.get("sample_values", [])]
            self.preview_label.setText(
                "🔎 " + self.tr("Exemples de valeurs : ") + (" | ".join(samples) or "—")
                + (self.tr(" ({} valeur(s) nulle(s) sur {})").format(
                    result["null_count"], result["evaluated"]) if result["null_count"] else ""))
        return None

    def _edited_proposal(self):
        """Proposition telle que modifiée par l'utilisateur."""
        text = self.proposal_edit.toPlainText().strip()
        mode = self.current_mode()
        if mode == "style":
            try:
                raw = json.loads(text)
            except ValueError as exc:
                raise AssistantReplyError(self.tr("JSON invalide : {}").format(exc))
            try:
                return {"style": parse_style_spec(raw), "raw_style": raw}
            except StyleSpecError as exc:
                raise AssistantReplyError(str(exc))
        if not text:
            raise AssistantReplyError(self.tr("L'expression est vide."))
        return {"expression": text,
                "field_name": sanitize_field_name(self.field_name_input.text()),
                "field_type": self.field_type_combo.currentData()}

    def check_proposal(self):
        """Vérifier la proposition (éventuellement modifiée) sur la couche."""
        layer = self.current_layer()
        if layer is None:
            return False
        self._mode = self.current_mode()
        try:
            error = self._validate(layer, self._edited_proposal())
        except AssistantReplyError as exc:
            error = str(exc)
        self.status_label.setText(("⚠ " + error) if error else
                                  ("✓ " + self.tr("Proposition vérifiée sur la couche.")))
        return error is None

    def apply_proposal(self):
        """Appliquer la proposition à la couche."""
        layer = self.current_layer()
        if layer is None or not self.check_proposal():
            return
        proposal = self._edited_proposal()
        mode = self.current_mode()
        if mode == "select":
            call = ToolCall("ui", "select_features",
                            {"layer": layer.id(), "expression": proposal["expression"]})
        elif mode == "field":
            call = ToolCall("ui", "add_virtual_field",
                            {"layer": layer.id(), "name": proposal["field_name"],
                             "expression": proposal["expression"],
                             "type": proposal["field_type"]})
        elif mode == "label":
            call = ToolCall("ui", "set_labels",
                            {"layer": layer.id(), "expression": proposal["expression"]})
        else:
            call = ToolCall("ui", "apply_style",
                            {"layer": layer.id(), "style": proposal["raw_style"]})
        outcome = self.toolbox.execute(call)
        if outcome.is_error:
            self.status_label.setText("⚠ " + outcome.content)
        else:
            self.status_label.setText("✓ " + (outcome.summary or self.tr("Appliqué.")))
            log(f"Assistant d'expressions : {call.name} sur {layer.name()}")
        self._update_undo_button()

    def undo_style(self):
        layer = self.current_layer()
        if layer is not None and STYLE_HISTORY.undo(layer):
            with contextlib.suppress(Exception):
                self.iface.layerTreeView().refreshLayerSymbology(layer.id())
            self.status_label.setText(self.tr("Style précédent restauré."))
        self._update_undo_button()

    def closeEvent(self, event):  # noqa: N802
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None
            self._set_busy(False)
        super().closeEvent(event)
