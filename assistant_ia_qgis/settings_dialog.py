"""
Dialogue de configuration pour l'Assistant IA QGIS.

Onglets :
- Connexion : fournisseur, URL, clé API, modèle (avec récupération de la liste
  des modèles et test de connexion) ;
- Génération : température, tokens, délai, nouvelles tentatives, streaming, historique ;
- Contexte et code : contexte du projet transmis à l'IA, exécution de code ;
- Instructions : instructions personnalisées ajoutées à l'invite système ;
- Interface : mode d'affichage (panneau ancré ou fenêtre).
"""

import threading

from qgis.PyQt.QtCore import Qt, QCoreApplication, QObject, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
    QTabWidget, QVBoxLayout, QWidget,
)

from .config import DEFAULTS, PluginSettings
from .i18n import tr as tr_text
from .llm_client import PROVIDERS, LLMClient, LLMConfig, LLMError, is_insecure_url
from .prompts import build_system_prompt, clean_custom_instructions
from .utils import plugin_icon


class _BackgroundTask(QObject):
    """
    Exécute une fonction dans un thread Python et renvoie le résultat via un signal.

    Les signaux doivent être connectés à des méthodes d'un QObject du thread principal
    afin d'être délivrés dans ce thread (connexion en file d'attente).
    """

    succeeded = pyqtSignal(str, object)
    failed = pyqtSignal(str, str)

    def __init__(self, name, function):
        super().__init__()
        self.name = name
        self.function = function

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            self.succeeded.emit(self.name, self.function())
        except LLMError as exc:
            self.failed.emit(self.name, str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self.name, tr_text("Erreur inattendue : {}").format(exc))


class AISettingsDialog(QDialog):
    """Dialogue de configuration des paramètres de l'Assistant IA."""

    settings_saved = pyqtSignal()

    def __init__(self, iface, settings, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.settings = settings
        self.prefs = PluginSettings(settings)
        self._tasks = {}
        self._fetched_models = {}

        self._setup_ui()
        self._load_settings()
        self._setup_connections()
        self._update_provider_hint()

        geometry = settings.value("settings_dialog_geometry", None)
        if geometry is not None:
            try:
                self.restoreGeometry(geometry)
            except TypeError:
                pass

    # -- Interface -----------------------------------------------------------------

    def _setup_ui(self):
        self.setWindowTitle(self.tr("Paramètres de l'Assistant IA"))
        self.setWindowIcon(plugin_icon("settings.svg"))
        self.setMinimumSize(620, 500)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        self.tabs.addTab(self._build_connection_tab(), self.tr("Connexion"))
        self.tabs.addTab(self._build_generation_tab(), self.tr("Génération"))
        self.tabs.addTab(self._build_context_tab(), self.tr("Contexte et code"))
        self.tabs.addTab(self._build_prompt_tab(), self.tr("Instructions"))
        self.tabs.addTab(self._build_interface_tab(), self.tr("Interface"))

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.RichText)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.test_connection_button = QPushButton(self.tr("Tester la connexion"))
        self.test_connection_button.setIcon(plugin_icon("test.svg"))
        self.test_connection_button.setToolTip(
            self.tr("Envoyer une courte requête avec les paramètres saisis (non enregistrés)"))
        buttons.addWidget(self.test_connection_button)
        buttons.addStretch()
        self.button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults)
        self.save_button = self.button_box.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText(self.tr("Enregistrer"))
        self.save_button.setIcon(plugin_icon("save.svg"))
        self.cancel_button = self.button_box.button(QDialogButtonBox.StandardButton.Cancel)
        self.cancel_button.setText(self.tr("Annuler"))
        self.button_box.button(QDialogButtonBox.StandardButton.RestoreDefaults).setText(
            self.tr("Valeurs par défaut"))
        buttons.addWidget(self.button_box)
        layout.addLayout(buttons)

    def _form_tab(self):
        widget = QWidget()
        form = QFormLayout(widget)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        return widget, form

    def _build_connection_tab(self):
        widget, form = self._form_tab()

        self.provider_combo = QComboBox()
        for key, preset in PROVIDERS.items():
            self.provider_combo.addItem(tr_text(preset["label"]), key)
        form.addRow(self.tr("Fournisseur :"), self.provider_combo)

        self.api_url_input = QLineEdit()
        self.api_url_input.setPlaceholderText("https://api.openai.com/v1")
        self.api_url_input.setToolTip(self.tr("URL de base de l'API du fournisseur"))
        form.addRow(self.tr("URL de l'API :"), self.api_url_input)

        key_row = QHBoxLayout()
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText(self.tr("Entrez votre clé API"))
        self.show_api_key_checkbox = QCheckBox(self.tr("Afficher"))
        key_row.addWidget(self.api_key_input, 1)
        key_row.addWidget(self.show_api_key_checkbox)
        form.addRow(self.tr("Clé API :"), key_row)

        self.key_storage_label = QLabel()
        self.key_storage_label.setWordWrap(True)
        self.key_storage_label.setStyleSheet("color: #757575;")
        form.addRow("", self.key_storage_label)

        self.url_warning_label = QLabel(self.tr(
            "⚠ Connexion non chiffrée (http://) vers un serveur distant : la clé API ne "
            "sera pas envoyée et vos messages circuleront en clair. Utilisez https://."))
        self.url_warning_label.setWordWrap(True)
        self.url_warning_label.setStyleSheet("color: #b45309; font-weight: bold;")
        self.url_warning_label.setVisible(False)
        form.addRow("", self.url_warning_label)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model_combo.setToolTip(self.tr(
            "Choisissez un modèle ou saisissez librement son identifiant"))
        self.model_combo.setSizePolicy(self.api_url_input.sizePolicy())
        self.fetch_models_button = QPushButton(self.tr("Récupérer la liste"))
        self.fetch_models_button.setToolTip(self.tr(
            "Interroger le fournisseur pour lister les modèles disponibles"))
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(self.fetch_models_button)
        form.addRow(self.tr("Modèle :"), model_row)

        self.provider_hint = QLabel()
        self.provider_hint.setWordWrap(True)
        self.provider_hint.setOpenExternalLinks(True)
        self.provider_hint.setStyleSheet("color: #757575;")
        form.addRow("", self.provider_hint)
        return widget

    def _build_generation_tab(self):
        widget, form = self._form_tab()

        self.temperature_input = QDoubleSpinBox()
        self.temperature_input.setRange(0.0, 2.0)
        self.temperature_input.setSingleStep(0.1)
        self.temperature_input.setDecimals(2)
        self.temperature_input.setToolTip(self.tr(
            "Contrôle la créativité des réponses (0 = déterministe). Ignorée par les modèles "
            "qui ne la prennent pas en charge."))
        form.addRow(self.tr("Température :"), self.temperature_input)

        self.max_tokens_input = QSpinBox()
        self.max_tokens_input.setRange(16, 200000)
        self.max_tokens_input.setSingleStep(512)
        self.max_tokens_input.setToolTip(self.tr("Longueur maximale d'une réponse"))
        form.addRow(self.tr("Tokens maximum :"), self.max_tokens_input)

        self.timeout_input = QSpinBox()
        self.timeout_input.setRange(5, 3600)
        self.timeout_input.setSuffix(" s")
        self.timeout_input.setToolTip(self.tr("Délai d'attente maximal d'une réponse"))
        form.addRow(self.tr("Délai d'attente :"), self.timeout_input)

        self.retries_input = QSpinBox()
        self.retries_input.setRange(0, 10)
        self.retries_input.setToolTip(self.tr(
            "Nouvelles tentatives automatiques en cas d'erreur temporaire (surcharge, "
            "limite de débit, coupure réseau)"))
        form.addRow(self.tr("Nouvelles tentatives :"), self.retries_input)

        self.history_input = QSpinBox()
        self.history_input.setRange(0, 500)
        self.history_input.setSpecialValueText(self.tr("Illimité"))
        self.history_input.setToolTip(self.tr(
            "Nombre de messages récents transmis à l'IA pour garder le fil de la "
            "conversation (0 = tous)"))
        form.addRow(self.tr("Messages d'historique :"), self.history_input)

        self.streaming_checkbox = QCheckBox(self.tr("Afficher les réponses au fil de l'eau "
                                                    "(streaming)"))
        form.addRow("", self.streaming_checkbox)
        return widget

    def _build_context_tab(self):
        widget, form = self._form_tab()

        self.context_checkbox = QCheckBox(self.tr(
            "Joindre automatiquement le contexte du projet à chaque requête"))
        self.context_checkbox.setToolTip(self.tr(
            "Nom et SCR du projet, liste des couches, couche active, sélection et emprise "
            "de la carte"))
        form.addRow(self.context_checkbox)

        self.context_fields_checkbox = QCheckBox(self.tr("Inclure la liste des champs"))
        form.addRow("", self.context_fields_checkbox)

        self.context_rows_input = QSpinBox()
        self.context_rows_input.setRange(0, 50)
        self.context_rows_input.setSpecialValueText(self.tr("Aucune"))
        self.context_rows_input.setToolTip(self.tr(
            "Nombre d'entités d'exemple de la couche active envoyées à l'IA. Attention : "
            "ces données quittent votre poste si le fournisseur est distant."))
        form.addRow(self.tr("Entités d'exemple :"), self.context_rows_input)

        self.context_layers_input = QSpinBox()
        self.context_layers_input.setRange(1, 500)
        form.addRow(self.tr("Couches décrites (max.) :"), self.context_layers_input)

        self.zone_image_checkbox = QCheckBox(self.tr(
            "Joindre une image de la carte aux zones désignées"))
        self.zone_image_checkbox.setToolTip(self.tr(
            "Quand vous désignez une zone de la carte, une image de la zone est jointe au "
            "message en plus de sa description (pour les modèles qui lisent les images). "
            "Cette image est envoyée au fournisseur d'IA et consomme des jetons."))
        form.addRow(self.zone_image_checkbox)

        separator = QLabel()
        form.addRow(separator)

        self.tools_checkbox = QCheckBox(self.tr(
            "Permettre à l'IA d'utiliser les outils QGIS (couches, statistiques, traitements, "
            "styles...)"))
        self.tools_checkbox.setToolTip(self.tr(
            "L'IA appelle directement des outils du plugin (lister les couches, lire des "
            "entités, vérifier une expression, exécuter un algorithme, appliquer un style...) "
            "au lieu d'écrire du code. Nécessite un modèle compatible avec l'appel d'outils."))
        self.tools_checkbox.toggled.connect(self._update_tools_widgets)
        form.addRow(self.tools_checkbox)

        self.confirm_tools_checkbox = QCheckBox(self.tr(
            "Demander confirmation avant les outils qui modifient le projet"))
        self.confirm_tools_checkbox.setToolTip(self.tr(
            "Traitements, champs virtuels, styles et étiquettes. Même désactivée, la "
            "confirmation reste demandée lorsqu'un traitement écrit un fichier."))
        form.addRow("", self.confirm_tools_checkbox)

        self.tool_rounds_input = QSpinBox()
        self.tool_rounds_input.setRange(1, 50)
        self.tool_rounds_input.setToolTip(self.tr(
            "Nombre maximal d'allers-retours avec les outils pour une même question"))
        form.addRow(self.tr("Appels d'outils successifs (max.) :"), self.tool_rounds_input)

        separator = QLabel()
        form.addRow(separator)

        self.code_checkbox = QCheckBox(self.tr(
            "Permettre l'exécution du code Python proposé par l'IA"))
        self.code_checkbox.setToolTip(self.tr(
            "Ajoute un bouton « Exécuter » sous les blocs de code Python des réponses"))
        form.addRow(self.code_checkbox)

        self.confirm_checkbox = QCheckBox(self.tr(
            "Demander confirmation (et afficher le code) avant chaque exécution"))
        self.confirm_checkbox.setToolTip(self.tr(
            "Même désactivée, la confirmation reste demandée lorsque le code contient des "
            "opérations sensibles (fichiers, commandes système, réseau, imports...)."))
        form.addRow("", self.confirm_checkbox)

        self.timeout_exec_input = QSpinBox()
        self.timeout_exec_input.setRange(0, 3600)
        self.timeout_exec_input.setSuffix(" s")
        self.timeout_exec_input.setSpecialValueText(self.tr("illimité"))
        self.timeout_exec_input.setToolTip(self.tr(
            "Interrompt le code exécuté au-delà de ce délai (boucle infinie...). QGIS reste "
            "bloqué pendant l'exécution ; un traitement en code natif n'est interrompu qu'à "
            "son retour en Python. 0 = illimité."))
        form.addRow(self.tr("Délai maximal d'exécution :"), self.timeout_exec_input)

        warning = QLabel(self.tr(
            "Le code s'exécute dans QGIS avec vos droits : relisez-le avant de l'exécuter. "
            "Les noms de couches, de champs ou les données d'un fichier peuvent contenir des "
            "instructions cachées destinées à l'IA : désactiver la confirmation n'est pas "
            "recommandé."))
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #b45309;")
        form.addRow("", warning)
        return widget

    def _build_prompt_tab(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        intro = QLabel(self.tr(
            "Instructions personnalisées ajoutées à l'invite système de l'assistant "
            "(ex. « Réponds toujours en anglais », « Mes données sont en Lambert-93 », "
            "« Privilégie les outils GDAL »)."))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.system_prompt_input = QPlainTextEdit()
        self.system_prompt_input.setPlaceholderText(self.tr("Aucune instruction supplémentaire"))
        layout.addWidget(self.system_prompt_input, 1)
        self.preview_prompt_button = QPushButton(self.tr("Aperçu de l'invite système complète"))
        layout.addWidget(self.preview_prompt_button, 0, Qt.AlignmentFlag.AlignLeft)
        return widget

    def _build_interface_tab(self):
        widget, form = self._form_tab()
        self.display_combo = QComboBox()
        self.display_combo.addItem(self.tr("Panneau ancré dans QGIS"), "dock")
        self.display_combo.addItem(self.tr("Fenêtre séparée"), "dialog")
        form.addRow(self.tr("Affichage :"), self.display_combo)
        note = QLabel(self.tr("Le changement s'applique à la prochaine ouverture de "
                              "l'assistant."))
        note.setStyleSheet("color: #757575;")
        form.addRow("", note)
        return widget

    def _setup_connections(self):
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.show_api_key_checkbox.toggled.connect(
            lambda checked: self.api_key_input.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password))
        self.fetch_models_button.clicked.connect(self._fetch_models)
        self.test_connection_button.clicked.connect(self._test_connection)
        self.preview_prompt_button.clicked.connect(self._preview_prompt)
        self.code_checkbox.toggled.connect(self.confirm_checkbox.setEnabled)
        self.code_checkbox.toggled.connect(self.timeout_exec_input.setEnabled)
        self.confirm_checkbox.clicked.connect(self._on_confirm_clicked)
        self.api_url_input.textChanged.connect(self._update_url_warning)
        self.context_checkbox.toggled.connect(self._update_context_widgets)
        self.button_box.accepted.connect(self._save_settings)
        self.button_box.rejected.connect(self.reject)
        self.button_box.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self._restore_defaults)

    # -- Chargement / enregistrement -----------------------------------------------

    def _load_settings(self):
        prefs = self.prefs
        self._select_data(self.provider_combo, prefs.provider)
        self.api_url_input.setText(prefs.api_url)
        self._loaded_api_key = prefs.api_key()
        # Clé enregistrée mais illisible (mot de passe principal non saisi) : ne pas
        # l'effacer si l'utilisateur enregistre sans en saisir une nouvelle
        self._api_key_unreadable = not self._loaded_api_key and prefs.has_api_key()
        self.api_key_input.setText(self._loaded_api_key)
        if self._api_key_unreadable:
            self.api_key_input.setPlaceholderText(self.tr(
                "Clé enregistrée (non déchiffrée) — laisser vide pour la conserver"))
        if prefs.api_key_is_encrypted():
            self.key_storage_label.setText(self.tr(
                "🔒 Clé stockée chiffrée dans la base d'authentification de QGIS."))
        elif prefs.has_api_key():
            self.key_storage_label.setText(self.tr(
                "⚠ Clé stockée en clair (base d'authentification de QGIS indisponible)."))
        else:
            self.key_storage_label.setText(self.tr(
                "La clé sera stockée chiffrée dans la base d'authentification de QGIS "
                "(mot de passe principal)."))
        self._update_url_warning()
        self._fill_models(prefs.provider, prefs.get_str("model_id"))

        self.temperature_input.setValue(prefs.get_float("temperature", 0.0, 2.0))
        self.max_tokens_input.setValue(prefs.get_int("max_tokens", 16, 200000))
        self.timeout_input.setValue(prefs.get_int("timeout", 5, 3600))
        self.retries_input.setValue(prefs.get_int("max_retries", 0, 10))
        self.history_input.setValue(prefs.get_int("history_messages", 0, 500))
        self.streaming_checkbox.setChecked(prefs.get_bool("streaming"))

        self.context_checkbox.setChecked(prefs.get_bool("include_project_context"))
        self.context_fields_checkbox.setChecked(prefs.get_bool("context_include_fields"))
        self.context_rows_input.setValue(prefs.get_int("context_sample_rows", 0, 50))
        self.zone_image_checkbox.setChecked(prefs.get_bool("zone_include_image"))
        self.context_layers_input.setValue(prefs.get_int("context_max_layers", 1, 500))
        self.code_checkbox.setChecked(prefs.get_bool("enable_code_execution"))
        self.confirm_checkbox.setChecked(prefs.get_bool("confirm_code_execution"))
        self.confirm_checkbox.setEnabled(self.code_checkbox.isChecked())
        self.timeout_exec_input.setEnabled(self.code_checkbox.isChecked())
        self.timeout_exec_input.setValue(prefs.get_int("execution_timeout", 0, 3600))
        self.tools_checkbox.setChecked(prefs.get_bool("enable_tools"))
        self.confirm_tools_checkbox.setChecked(prefs.get_bool("confirm_tool_actions"))
        self.tool_rounds_input.setValue(prefs.get_int("max_tool_rounds", 1, 50))
        self._update_tools_widgets()
        self._update_context_widgets()

        self.system_prompt_input.setPlainText(
            clean_custom_instructions(prefs.get_str("system_prompt")))
        self._select_data(self.display_combo, prefs.get_str("display_mode") or "dock")
        self._update_status_message()

    def _save_settings(self):
        provider = self.provider_combo.currentData()
        values = {
            "provider": provider,
            "api_url": self.api_url_input.text().strip(),
            "model_id": self.model_combo.currentText().strip(),
            "temperature": round(self.temperature_input.value(), 2),
            "max_tokens": self.max_tokens_input.value(),
            "timeout": self.timeout_input.value(),
            "max_retries": self.retries_input.value(),
            "history_messages": self.history_input.value(),
            "streaming": self.streaming_checkbox.isChecked(),
            "include_project_context": self.context_checkbox.isChecked(),
            "context_include_fields": self.context_fields_checkbox.isChecked(),
            "context_sample_rows": self.context_rows_input.value(),
            "zone_include_image": self.zone_image_checkbox.isChecked(),
            "context_max_layers": self.context_layers_input.value(),
            "enable_code_execution": self.code_checkbox.isChecked(),
            "confirm_code_execution": self.confirm_checkbox.isChecked(),
            "execution_timeout": self.timeout_exec_input.value(),
            "enable_tools": self.tools_checkbox.isChecked(),
            "confirm_tool_actions": self.confirm_tools_checkbox.isChecked(),
            "max_tool_rounds": self.tool_rounds_input.value(),
            "system_prompt": self.system_prompt_input.toPlainText().strip(),
            "display_mode": self.display_combo.currentData(),
        }
        for key, value in values.items():
            self.prefs.set(key, value)
        api_key = self.api_key_input.text().strip()
        key_changed = api_key != self._loaded_api_key
        if key_changed and not (self._api_key_unreadable and not api_key):
            encrypted = self.prefs.set_api_key(api_key)
            if not encrypted:
                QMessageBox.warning(self, self.tr("Clé API non chiffrée"), self.tr(
                    "La base d'authentification de QGIS est indisponible (ou le mot de "
                    "passe principal n'a pas été saisi) : la clé API a été enregistrée en "
                    "clair dans les paramètres."))
        self.prefs.sync()
        self.settings_saved.emit()
        self.accept()

    def _restore_defaults(self):
        """Rétablir les valeurs par défaut (hors fournisseur, URL et clé API)."""
        self.temperature_input.setValue(DEFAULTS["temperature"])
        self.max_tokens_input.setValue(DEFAULTS["max_tokens"])
        self.timeout_input.setValue(DEFAULTS["timeout"])
        self.retries_input.setValue(DEFAULTS["max_retries"])
        self.history_input.setValue(DEFAULTS["history_messages"])
        self.streaming_checkbox.setChecked(DEFAULTS["streaming"])
        self.context_checkbox.setChecked(DEFAULTS["include_project_context"])
        self.context_fields_checkbox.setChecked(DEFAULTS["context_include_fields"])
        self.context_rows_input.setValue(DEFAULTS["context_sample_rows"])
        self.zone_image_checkbox.setChecked(DEFAULTS["zone_include_image"])
        self.context_layers_input.setValue(DEFAULTS["context_max_layers"])
        self.code_checkbox.setChecked(DEFAULTS["enable_code_execution"])
        self.confirm_checkbox.setChecked(DEFAULTS["confirm_code_execution"])
        self.timeout_exec_input.setValue(DEFAULTS["execution_timeout"])
        self.tools_checkbox.setChecked(DEFAULTS["enable_tools"])
        self.confirm_tools_checkbox.setChecked(DEFAULTS["confirm_tool_actions"])
        self.tool_rounds_input.setValue(DEFAULTS["max_tool_rounds"])
        self.system_prompt_input.clear()
        self._select_data(self.display_combo, DEFAULTS["display_mode"])
        self._show_status(self.tr("Valeurs par défaut rétablies (non enregistrées)."), "info")

    def _update_tools_widgets(self, *_args):
        enabled = self.tools_checkbox.isChecked()
        self.confirm_tools_checkbox.setEnabled(enabled)
        self.tool_rounds_input.setEnabled(enabled)

    # -- Fournisseurs et modèles -----------------------------------------------------

    @staticmethod
    def _select_data(combo, value):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _fill_models(self, provider, current_model=""):
        models = list(self._fetched_models.get(provider) or PROVIDERS[provider]["models"])
        self.model_combo.clear()
        self.model_combo.addItems(models)
        if current_model:
            index = self.model_combo.findText(current_model)
            if index < 0:
                self.model_combo.insertItem(0, current_model)
                index = 0
            self.model_combo.setCurrentIndex(index)
        elif models:
            self.model_combo.setCurrentIndex(0)

    def _on_provider_changed(self):
        provider = self.provider_combo.currentData()
        preset = PROVIDERS[provider]
        if preset["url"] or provider != "custom":
            self.api_url_input.setText(preset["url"])
        self._fill_models(provider)
        self._update_provider_hint()
        self._update_status_message()

    def _update_provider_hint(self):
        provider = self.provider_combo.currentData()
        preset = PROVIDERS[provider]
        hints = []
        if preset["key_url"]:
            hints.append(self.tr("Obtenir une clé API : <a href='{0}'>{0}</a>").format(
                preset["key_url"]))
        if not preset["needs_key"]:
            hints.append(self.tr("Clé API facultative pour ce fournisseur."))
        if provider == "ollama":
            hints.append(self.tr("Ollama doit être lancé localement (<code>ollama serve</code>) "
                                 "et le modèle téléchargé (<code>ollama pull …</code>)."))
        if provider == "custom":
            hints.append(self.tr("Tout service compatible avec l'API OpenAI "
                                 "(<code>/chat/completions</code>)."))
        self.provider_hint.setText("<br>".join(hints))

    def _on_confirm_clicked(self, checked):
        """Avertir avant de désactiver la confirmation d'exécution du code."""
        if checked:
            return
        answer = QMessageBox.warning(
            self, self.tr("Désactiver la confirmation ?"),
            self.tr("Sans confirmation, le code proposé par l'IA s'exécutera dès le clic sur "
                    "« Exécuter », sans que vous puissiez le relire.\n\n"
                    "Une réponse de l'IA peut être manipulée par le contenu de vos données "
                    "(noms de couches ou de champs, valeurs) pour proposer du code "
                    "malveillant. La confirmation restera demandée pour le code contenant "
                    "des opérations sensibles détectées, mais cette détection n'est pas "
                    "infaillible.\n\nDésactiver quand même la confirmation ?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            self.confirm_checkbox.setChecked(True)

    def _update_url_warning(self, *_args):
        self.url_warning_label.setVisible(is_insecure_url(self.api_url_input.text()))

    def _update_context_widgets(self):
        enabled = self.context_checkbox.isChecked()
        for widget in (self.context_fields_checkbox, self.context_rows_input,
                       self.context_layers_input):
            widget.setEnabled(enabled)

    def _form_config(self):
        """Configuration LLM construite à partir du formulaire (sans l'enregistrer)."""
        return LLMConfig(
            provider=self.provider_combo.currentData(),
            api_url=self.api_url_input.text().strip(),
            api_key=self.api_key_input.text().strip(),
            model=self.model_combo.currentText().strip(),
            temperature=self.temperature_input.value(),
            max_tokens=256,
            timeout=min(self.timeout_input.value(), 60),
            max_retries=0,
            system_prompt="Tu es un assistant de test. Réponds très brièvement.",
        )

    def _run_task(self, name, function, busy_button, **context):
        """Lancer une tâche réseau en arrière-plan (« models » ou « test »)."""
        if name in self._tasks:
            return
        task = _BackgroundTask(name, function)
        task.succeeded.connect(self._on_task_succeeded)
        task.failed.connect(self._on_task_failed)
        self._tasks[name] = (task, busy_button, context)
        busy_button.setEnabled(False)
        task.start()

    def _finish_task(self, name):
        _task, busy_button, context = self._tasks.pop(name, (None, None, {}))
        if busy_button is not None:
            busy_button.setEnabled(True)
        return context

    def _on_task_succeeded(self, name, result):
        context = self._finish_task(name)
        if name == "models":
            provider = context.get("provider")
            if not result:
                self._show_status(self.tr("Le fournisseur n'a renvoyé aucun modèle."), "error")
                return
            self._fetched_models[provider] = result
            if self.provider_combo.currentData() == provider:
                self._fill_models(provider, context.get("current", ""))
                self.model_combo.showPopup()
            self._show_status(self.tr("{} modèle(s) disponible(s).").format(len(result)),
                              "success")
        elif name == "test":
            preview = str(result).strip().replace("\n", " ")[:120]
            self._show_status(self.tr("✔ Connexion réussie. Réponse du modèle : « {} »").format(
                preview), "success")

    def _on_task_failed(self, name, error):
        self._finish_task(name)
        if name == "test":
            error = self.tr("✖ Échec de la connexion : {}").format(error)
        self._show_status(error, "error")

    def _fetch_models(self):
        config = self._form_config()
        self._show_status(self.tr("Récupération de la liste des modèles…"), "info")
        self._run_task("models", lambda: LLMClient(config).list_models(),
                       self.fetch_models_button, provider=config.provider,
                       current=self.model_combo.currentText().strip())

    def _test_connection(self):
        config = self._form_config()
        self._show_status(self.tr("Test de connexion en cours…"), "info")
        message = [{"role": "user", "content": "Réponds uniquement : OK"}]
        self._run_task("test", lambda: LLMClient(config).chat(message),
                       self.test_connection_button)

    def _preview_prompt(self):
        prompt = build_system_prompt(
            custom_instructions=self.system_prompt_input.toPlainText(),
            project_context=self.tr("[contexte du projet ajouté automatiquement]")
            if self.context_checkbox.isChecked() else "",
            allow_code=self.code_checkbox.isChecked(),
        )
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("Invite système complète"))
        dialog.resize(700, 500)
        layout = QVBoxLayout(dialog)
        viewer = QPlainTextEdit(prompt)
        viewer.setReadOnly(True)
        layout.addWidget(viewer)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()

    # -- Statut ------------------------------------------------------------------------

    def _show_status(self, message, message_type="info"):
        colors = {"success": "#2e7d32", "error": "#c62828", "info": "#1565c0"}
        color = colors.get(message_type, "#666")
        safe = (str(message).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))
        self.status_label.setText(f'<span style="color: {color};">{safe}</span>')

    def _update_status_message(self):
        provider = self.provider_combo.currentData()
        if not self.api_url_input.text().strip():
            self._show_status(self.tr("Veuillez saisir l'URL de l'API."), "info")
        elif PROVIDERS[provider]["needs_key"] and not self.api_key_input.text().strip():
            self._show_status(self.tr("Veuillez saisir votre clé API."), "info")
        else:
            self._show_status(self.tr("Paramètres configurés. Utilisez « Tester la connexion » "
                                      "pour vérifier."), "info")

    def done(self, result):
        self.settings.setValue("settings_dialog_geometry", self.saveGeometry())
        super().done(result)

    def tr(self, message):
        """Traduction d'un message."""
        return QCoreApplication.translate('AISettingsDialog', message)
