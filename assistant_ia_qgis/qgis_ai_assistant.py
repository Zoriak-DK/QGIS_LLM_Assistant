"""
Classe principale du plugin Assistant IA QGIS.

Cette classe gère le cycle de vie du plugin, l'intégration des menus et
l'ouverture de l'assistant (panneau ancré ou fenêtre séparée).
"""

import contextlib
import os

from qgis.PyQt.QtCore import QCoreApplication, Qt, QTranslator, QSettings
from qgis.PyQt.QtWidgets import QMenu
from qgis.core import Qgis

try:  # Qt6 : QAction est dans QtGui
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt5
    from qgis.PyQt.QtWidgets import QAction

from .config import PluginSettings, create_settings
from .utils import log, plugin_icon

SHORTCUT = "Ctrl+Alt+A"


class QGISAIAssistant:
    """
    Plugin principal Assistant IA QGIS.

    Ce plugin fournit un assistant IA qui peut :
    - Analyser le projet QGIS actuel
    - Exécuter des outils et du code PyQGIS proposés par l'IA
    - Répondre aux questions des utilisateurs sur les SIG et QGIS
    - Être configuré avec différents fournisseurs d'IA
    """

    def __init__(self, iface):
        """
        Initialiser le plugin.

        Args:
            iface: L'instance de l'interface QGIS.
        """
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.settings = create_settings()
        self.prefs = PluginSettings(self.settings)

        self.assistant = None        # AIAssistantWidget partagé
        self.dialog = None           # Fenêtre séparée
        self.dock_widget = None      # Panneau ancré
        self.settings_dialog = None
        self.toolbar = None
        self.menu = None
        self.actions = []
        self.translator = None

        self._check_qgis_version()
        self._init_translation()

    def _check_qgis_version(self):
        """Avertir (dans le journal) si la version de QGIS est trop ancienne."""
        try:
            version = Qgis.QGIS_VERSION_INT
        except AttributeError:
            return
        if version < 40200:
            log(f"Ce plugin est conçu pour QGIS 4.2 ou supérieur (version actuelle : "
                f"{Qgis.QGIS_VERSION}). Certaines fonctions peuvent ne pas fonctionner.",
                "Warning")

    def _init_translation(self):
        """Charger la traduction de l'interface si un fichier .qm est disponible."""
        locale = ""
        with contextlib.suppress(Exception):
            from qgis.core import QgsApplication
            locale = QgsApplication.locale() or ""  # Langue réellement utilisée par QGIS
        if not locale:
            try:
                locale = str(QSettings().value("locale/userLocale", "fr_FR") or "fr_FR")
            except Exception:
                locale = "fr"
        locale_path = translation_file(self.plugin_dir, locale)
        if locale_path:
            self.translator = QTranslator()
            if self.translator.load(locale_path):
                QCoreApplication.installTranslator(self.translator)

    # -- Interface -----------------------------------------------------------------

    def initGui(self):
        """Créer les actions, la barre d'outils et le menu du plugin."""
        main_window = self.iface.mainWindow()

        self.open_assistant_action = QAction(
            plugin_icon('icon.svg'), self.tr("Ouvrir l'Assistant IA"), main_window)
        self.open_assistant_action.setObjectName("QGISAIAssistantOpenAction")
        self.open_assistant_action.setToolTip(
            self.tr("Ouvrir l'Assistant IA ({})").format(SHORTCUT))
        self.open_assistant_action.triggered.connect(self.toggle_assistant)

        self.settings_action = QAction(
            plugin_icon('settings.svg'), self.tr("Paramètres de l'Assistant IA"), main_window)
        self.settings_action.setObjectName("QGISAIAssistantSettingsAction")
        self.settings_action.triggered.connect(self.open_settings)

        self.expression_action = QAction(
            self.tr("Assistant d'expressions et de symbologie…"), main_window)
        self.expression_action.setObjectName("QGISAIAssistantExpressionAction")
        self.expression_action.triggered.connect(self.open_expression_assistant)

        self.actions = [self.open_assistant_action, self.expression_action,
                        self.settings_action]

        # Raccourci clavier personnalisable (Préférences > Raccourcis clavier)
        try:
            self.iface.registerMainWindowAction(self.open_assistant_action, SHORTCUT)
        except Exception:
            self.open_assistant_action.setShortcut(SHORTCUT)

        self.toolbar = self.iface.addToolBar(self.tr("Assistant IA"))
        self.toolbar.setObjectName("QGISAIAssistantToolBar")
        self.toolbar.addAction(self.open_assistant_action)
        self.toolbar.addAction(self.settings_action)

        self.menu = QMenu(self.tr("&Assistant IA"), main_window)
        self.menu.setObjectName("QGISAIAssistantMenu")
        self.menu.setIcon(plugin_icon('icon.svg'))
        self.menu.addAction(self.open_assistant_action)
        self.menu.addAction(self.expression_action)
        self.menu.addSeparator()
        self.menu.addAction(self.settings_action)
        main_window.menuBar().addMenu(self.menu)

    def unload(self):
        """Retirer le plugin de l'interface de QGIS."""
        if self.assistant is not None:
            try:
                self.assistant.shutdown()
            except Exception as exc:  # noqa: BLE001
                log(f"Erreur à l'arrêt de l'assistant : {exc}", "Warning")

        if self.dock_widget is not None:
            self.iface.removeDockWidget(self.dock_widget)
            self.dock_widget.deleteLater()
            self.dock_widget = None

        if self.dialog is not None:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None

        if self.settings_dialog is not None:
            self.settings_dialog.close()
            self.settings_dialog = None

        self.assistant = None

        with contextlib.suppress(Exception):
            self.iface.unregisterMainWindowAction(self.open_assistant_action)

        if self.menu is not None:
            menu_bar = self.iface.mainWindow().menuBar()
            menu_bar.removeAction(self.menu.menuAction())
            self.menu.deleteLater()
            self.menu = None

        if self.toolbar is not None:
            self.toolbar.deleteLater()
            self.toolbar = None

        for action in self.actions:
            action.deleteLater()
        self.actions = []

        if self.translator is not None:
            QCoreApplication.removeTranslator(self.translator)
            self.translator = None

    # -- Ouverture de l'assistant ------------------------------------------------------

    def _wanted_mode(self):
        return "dialog" if self.prefs.get_str("display_mode") == "dialog" else "dock"

    def _create_assistant(self):
        from .main_dialog import AIAssistantWidget
        if self.assistant is None:
            self.assistant = AIAssistantWidget(self.iface, self.settings)
            self.assistant.settings_requested.connect(self.open_settings)
        return self.assistant

    def open_assistant(self):
        """Afficher l'assistant selon le mode choisi dans les paramètres."""
        from .main_dialog import AIAssistantDialog, AIAssistantDockWidget

        assistant = self._create_assistant()
        mode = self._wanted_mode()

        if mode == "dock":
            if self.dialog is not None:
                self.dialog.close()
                assistant.setParent(None)  # Détacher avant destruction de la fenêtre
                self.dialog.deleteLater()
                self.dialog = None
            if self.dock_widget is None:
                self.dock_widget = AIAssistantDockWidget(
                    self.iface, self.settings, self.iface.mainWindow(),
                    assistant_widget=assistant)
                self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea,
                                         self.dock_widget)
            self.dock_widget.show()
            self.dock_widget.raise_()
        else:
            if self.dock_widget is not None:
                assistant.setParent(None)  # Détacher avant destruction du panneau
                self.iface.removeDockWidget(self.dock_widget)
                self.dock_widget.deleteLater()
                self.dock_widget = None
            if self.dialog is None:
                self.dialog = AIAssistantDialog(
                    self.iface, self.settings, self.iface.mainWindow(),
                    assistant_widget=assistant)
            self.dialog.show()
            self.dialog.raise_()
            self.dialog.activateWindow()

        assistant.input_field.setFocus()

    def toggle_assistant(self):
        """Ouvrir l'assistant, ou masquer le panneau ancré s'il est déjà visible."""
        if (self.dock_widget is not None and self.dock_widget.isVisible()
                and self._wanted_mode() == "dock"):
            self.dock_widget.hide()
        else:
            self.open_assistant()

    def open_expression_assistant(self):
        """Ouvrir l'assistant d'expressions et de symbologie."""
        self._create_assistant().open_expression_assistant()

    def open_settings(self):
        """Ouvrir le dialogue des paramètres de l'assistant IA."""
        from .settings_dialog import AISettingsDialog

        if self.settings_dialog is None:
            self.settings_dialog = AISettingsDialog(
                self.iface, self.settings, parent=self.iface.mainWindow())
            self.settings_dialog.settings_saved.connect(self._on_settings_saved)
            self.settings_dialog.finished.connect(self._on_settings_dialog_finished)
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def _on_settings_saved(self):
        if self.assistant is not None:
            self.assistant.reload_settings()
            # « Ouvert » = non fermé par l'utilisateur (un panneau peut être masqué par
            # un autre onglet de panneaux sans être fermé)
            visible = ((self.dock_widget is not None and not self.dock_widget.isHidden())
                       or (self.dialog is not None and not self.dialog.isHidden()))
            current_mode = "dock" if self.dock_widget is not None else "dialog"
            if visible and current_mode != self._wanted_mode():
                self.open_assistant()
        self.iface.messageBar().pushSuccess(
            self.tr("Assistant IA"), self.tr("Paramètres enregistrés."))

    def _on_settings_dialog_finished(self, _result):
        if self.settings_dialog is not None:
            self.settings_dialog.deleteLater()
            self.settings_dialog = None

    def tr(self, message):
        """Obtenir la traduction pour un message."""
        return QCoreApplication.translate('QGISAIAssistant', message)

    def run(self):
        """Compatibilité : initialiser l'interface."""
        self.initGui()


def translation_file(plugin_dir, locale):
    """
    Fichier de traduction à charger pour une langue de QGIS (ex. « en_US »).

    Le français est la langue d'origine (aucun fichier). Les autres langues utilisent
    leur traduction si elle existe, sinon l'anglais, plus largement compris.
    """
    language = str(locale or "")[:2].lower()
    if language == "fr":
        return None
    folder = os.path.join(plugin_dir, "i18n")
    for candidate in (language, "en"):
        path = os.path.join(folder, f"qgis_ai_assistant_{candidate}.qm")
        if candidate and os.path.exists(path):
            return path
    return None


def classFactory(iface):
    """Fonction factory requise par QGIS pour charger le plugin."""
    return QGISAIAssistant(iface)
