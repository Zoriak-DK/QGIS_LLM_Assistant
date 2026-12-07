"""
Moteur IA pour l'Assistant IA QGIS (interface de compatibilité).

L'implémentation se trouve dans ``llm_client`` ; cette classe conserve l'API de la
version 1.0 (``AIEngine(settings).get_response(prompt)``) pour les scripts existants.
"""

from qgis.PyQt.QtCore import QCoreApplication

from .config import PluginSettings
from .llm_client import LLMClient, LLMError
from .prompts import build_system_prompt


class AIEngine:
    """
    Moteur IA simple : envoie une question (et un historique facultatif) au modèle
    configuré dans les paramètres du plugin.
    """

    def __init__(self, settings):
        self.settings = settings
        self._load_settings()

    def _load_settings(self):
        self.prefs = PluginSettings(self.settings)
        self.provider = self.prefs.provider
        self.api_url = self.prefs.api_url
        self.model_id = self.prefs.get_str("model_id")

    def get_response(self, prompt, history=None, project_context=""):
        """
        Obtenir une réponse de l'IA.

        Args:
            prompt: La question de l'utilisateur.
            history: Messages précédents [{"role", "content"}] (facultatif).
            project_context: Description du projet à joindre (facultatif).

        Returns:
            Le texte de la réponse.

        Raises:
            Exception: Si la requête échoue ou si les paramètres sont invalides.
        """
        system_prompt = build_system_prompt(
            custom_instructions=self.prefs.get_str("system_prompt"),
            project_context=project_context,
            allow_code=self.prefs.get_bool("enable_code_execution"),
        )
        messages = list(history or []) + [{"role": "user", "content": prompt}]
        try:
            return LLMClient(self.prefs.llm_config(system_prompt)).chat(messages)
        except LLMError as exc:
            raise Exception(str(exc)) from exc

    def tr(self, message):
        """Traduction d'un message."""
        return QCoreApplication.translate('AIEngine', message)
