"""
Lecture et écriture des paramètres du plugin.

Les paramètres sont stockés dans ``QSettings("QGIS_AI_Assistant", "Settings")``.
Ce module ne dépend pas directement de Qt : tout objet offrant ``value(key, default)``
et ``setValue(key, value)`` convient (ce qui facilite les tests).
"""

from .llm_client import PROVIDERS, LLMConfig, detect_provider
from .utils import to_bool, to_float, to_int

SETTINGS_ORGANIZATION = "QGIS_AI_Assistant"
SETTINGS_APPLICATION = "Settings"

#: Valeurs par défaut de tous les paramètres
DEFAULTS = {
    "provider": "openai",
    "api_url": PROVIDERS["openai"]["url"],
    "api_key": "",
    "model_id": "gpt-5-mini",
    "temperature": 0.7,
    "max_tokens": 4096,
    "timeout": 120,
    "max_retries": 2,
    "streaming": True,
    "history_messages": 20,
    "system_prompt": "",
    "include_project_context": True,
    "context_include_fields": True,
    "context_sample_rows": 0,
    "context_max_layers": 50,
    "enable_code_execution": True,
    "confirm_code_execution": True,
    "display_mode": "dock",
}


def create_settings():
    """Créer l'objet QSettings du plugin."""
    from qgis.PyQt.QtCore import QSettings
    return QSettings(SETTINGS_ORGANIZATION, SETTINGS_APPLICATION)


class PluginSettings:
    """Accès typé aux paramètres du plugin."""

    def __init__(self, settings):
        self.settings = settings

    def raw(self, key):
        return self.settings.value(key, DEFAULTS.get(key))

    def get_str(self, key):
        value = self.raw(key)
        return "" if value is None else str(value)

    def get_bool(self, key):
        return to_bool(self.raw(key), DEFAULTS.get(key, False))

    def get_int(self, key, minimum=None, maximum=None):
        return to_int(self.raw(key), DEFAULTS.get(key, 0), minimum, maximum)

    def get_float(self, key, minimum=None, maximum=None):
        return to_float(self.raw(key), DEFAULTS.get(key, 0.0), minimum, maximum)

    def set(self, key, value):
        self.settings.setValue(key, value)

    def sync(self):
        if hasattr(self.settings, "sync"):
            self.settings.sync()

    # ------------------------------------------------------------------
    @property
    def provider(self):
        """Fournisseur configuré (déduit de l'URL pour les anciens paramètres)."""
        stored = self.settings.value("provider", None)
        if stored and str(stored) in PROVIDERS:
            return str(stored)
        return detect_provider(self.get_str("api_url"), self.get_str("model_id"))

    @property
    def api_url(self):
        url = self.get_str("api_url").strip()
        # La version 1.0 utilisait l'API v1 de Gemini, qui ne gère pas systemInstruction
        if url.rstrip("/").endswith("generativelanguage.googleapis.com/v1"):
            url = url.rstrip("/") + "beta"
        return url

    def llm_config(self, system_prompt=""):
        """Construire la configuration du client LLM à partir des paramètres."""
        return LLMConfig(
            provider=self.provider,
            api_url=self.api_url,
            api_key=self.get_str("api_key").strip(),
            model=self.get_str("model_id").strip(),
            temperature=self.get_float("temperature", 0.0, 2.0),
            max_tokens=self.get_int("max_tokens", 16, 200000),
            timeout=self.get_int("timeout", 5, 3600),
            max_retries=self.get_int("max_retries", 0, 10),
            system_prompt=system_prompt,
        )

    def model_label(self):
        """Libellé court « Fournisseur · modèle » pour l'interface."""
        provider = PROVIDERS.get(self.provider, PROVIDERS["custom"])["label"]
        model = self.get_str("model_id") or "?"
        return f"{provider} · {model}"
