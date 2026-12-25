"""
Lecture et écriture des paramètres du plugin.

Les paramètres sont stockés dans ``QSettings("QGIS_AI_Assistant", "Settings")``.
Ce module ne dépend pas directement de Qt : tout objet offrant ``value(key, default)``
et ``setValue(key, value)`` convient (ce qui facilite les tests).

La clé API est stockée chiffrée dans la base d'authentification de QGIS
(``QgsAuthManager``, protégée par le mot de passe principal) ; seul l'identifiant
de la configuration d'authentification est conservé dans QSettings. Si la base
d'authentification est indisponible, la clé est conservée dans QSettings (en clair)
et un avertissement est journalisé.
"""

import contextlib

from .llm_client import PROVIDERS, LLMConfig, detect_provider
from .i18n import tr
from .utils import log, to_bool, to_float, to_int

SETTINGS_ORGANIZATION = "QGIS_AI_Assistant"
SETTINGS_APPLICATION = "Settings"

#: Ancien emplacement (en clair) de la clé API, migré automatiquement
LEGACY_PLAIN_SETTING = "api_key"
#: Identifiant de la configuration d'authentification QGIS contenant la clé API
AUTHCFG_SETTING = "api_key_authcfg"
AUTH_CONFIG_NAME = "Assistant IA QGIS - clé API"
AUTH_METHOD = "Basic"

#: Valeur fictive utilisée pour vérifier la configuration sans déchiffrer la clé
STORED_KEY_MARKER = "<clé enregistrée>"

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
    "zone_include_image": True,
    "enable_code_execution": True,
    "confirm_code_execution": True,
    "execution_timeout": 300,
    "enable_tools": True,
    "confirm_tool_actions": True,
    "max_tool_rounds": 10,
    "display_mode": "dock",
}


class AuthManagerStore:
    """Stockage chiffré de secrets dans la base d'authentification de QGIS."""

    def __init__(self, manager):
        self.manager = manager

    @classmethod
    def create(cls):
        """Retourner un stockage utilisable, ou None si QgsAuthManager est indisponible."""
        try:
            from qgis.core import QgsApplication
            manager = QgsApplication.authManager()
        except Exception:  # noqa: BLE001 - hors QGIS ou module factice
            return None
        if manager is None:
            return None
        # QGIS 3.40+ (et donc QGIS 4) initialise la base d'authentification à la
        # demande : sans cela, configIds() peut renvoyer une liste vide au démarrage
        # et la clé enregistrée semble perdue.
        ensure = getattr(manager, "ensureInitialized", None)
        if callable(ensure):
            try:
                ensure()
            except Exception as exc:  # noqa: BLE001
                log(f"Initialisation de la base d'authentification impossible : {exc}",
                    "Warning")
        with contextlib.suppress(Exception):
            if manager.isDisabled():
                return None
        return cls(manager)

    def exists(self, authcfg):
        if not authcfg:
            return False
        with contextlib.suppress(Exception):
            if authcfg in list(self.manager.configIds()):
                return True
        try:  # Repli : configurations disponibles (sans déchiffrement)
            return authcfg in dict(self.manager.availableAuthMethodConfigs())
        except Exception:  # noqa: BLE001
            return False

    def load(self, authcfg):
        """Retourner le secret (peut demander le mot de passe principal) ou None."""
        from qgis.core import QgsAuthMethodConfig
        config = QgsAuthMethodConfig()
        result = self.manager.loadAuthenticationConfig(authcfg, config, True)
        if isinstance(result, tuple):  # selon la version des liaisons Python
            ok, config = result[0], result[-1]
        else:
            ok = result
        if not ok:
            return None
        return str(config.config("password", "") or "")

    def save(self, authcfg, secret):
        """
        Enregistrer le secret (création ou mise à jour).

        Returns:
            L'identifiant de la configuration, ou None en cas d'échec (par exemple
            si l'utilisateur refuse de saisir le mot de passe principal).
        """
        from qgis.core import QgsAuthMethodConfig
        config = QgsAuthMethodConfig(AUTH_METHOD)
        config.setName(AUTH_CONFIG_NAME)
        config.setConfig("username", "api_key")
        config.setConfig("password", secret)
        if self.exists(authcfg):
            config.setId(authcfg)
            ok = self.manager.updateAuthenticationConfig(config)
        else:
            ok = self.manager.storeAuthenticationConfig(config)
        if isinstance(ok, tuple):
            ok, config = ok[0], ok[-1]
        return config.id() if ok and config.id() else None

    def remove(self, authcfg):
        try:
            if self.exists(authcfg):
                self.manager.removeAuthenticationConfig(authcfg)
        except Exception as exc:  # noqa: BLE001
            log(f"Impossible de supprimer la clé API enregistrée : {exc}", "Warning")


_AUTO = object()


def create_settings():
    """Créer l'objet QSettings du plugin."""
    from qgis.PyQt.QtCore import QSettings
    return QSettings(SETTINGS_ORGANIZATION, SETTINGS_APPLICATION)


class PluginSettings:
    """Accès typé aux paramètres du plugin."""

    def __init__(self, settings, secret_store=_AUTO):
        self.settings = settings
        self._secret_store = secret_store
        self._migration_attempted = False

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

    def remove(self, key):
        if hasattr(self.settings, "remove"):
            self.settings.remove(key)
        else:
            self.settings.setValue(key, "")

    def sync(self):
        if hasattr(self.settings, "sync"):
            self.settings.sync()

    # -- Clé API (stockage chiffré) ---------------------------------------------
    @property
    def secret_store(self):
        if self._secret_store is _AUTO:
            self._secret_store = AuthManagerStore.create()
        return self._secret_store

    def _plain_api_key(self):
        return self.get_str(LEGACY_PLAIN_SETTING).strip()

    def api_key_is_encrypted(self):
        """Indiquer si la clé API est stockée dans la base d'authentification."""
        store = self.secret_store
        authcfg = self.get_str(AUTHCFG_SETTING)
        return bool(store is not None and authcfg and store.exists(authcfg))

    def has_api_key(self):
        """Indiquer si une clé API est enregistrée, sans la déchiffrer."""
        return bool(self._plain_api_key()) or self.api_key_is_encrypted()

    def api_key(self):
        """
        Retourner la clé API (déchiffrée si besoin).

        Une clé encore stockée en clair par une version précédente est migrée vers la
        base d'authentification de QGIS.
        """
        plain = self._plain_api_key()
        if plain:
            if self.secret_store is not None and not self._migration_attempted:
                self._migration_attempted = True
                if self.set_api_key(plain):
                    log("Clé API déplacée vers la base d'authentification chiffrée de QGIS.")
            return plain
        store = self.secret_store
        authcfg = self.get_str(AUTHCFG_SETTING)
        if store is None or not authcfg:
            return ""
        try:
            return (store.load(authcfg) or "").strip()
        except Exception as exc:  # noqa: BLE001
            log(f"Impossible de lire la clé API chiffrée : {exc}", "Warning")
            return ""

    def set_api_key(self, key):
        """
        Enregistrer la clé API.

        Returns:
            True si la clé est stockée chiffrée (ou vide), False si elle a dû être
            conservée en clair faute de base d'authentification utilisable.
        """
        key = (key or "").strip()
        store = self.secret_store
        authcfg = self.get_str(AUTHCFG_SETTING)
        if not key:
            if store is not None and authcfg:
                store.remove(authcfg)
            self.remove(AUTHCFG_SETTING)
            self.remove(LEGACY_PLAIN_SETTING)
            return True
        if store is not None:
            try:
                new_id = store.save(authcfg, key)
            except Exception as exc:  # noqa: BLE001
                log(f"Impossible de chiffrer la clé API : {exc}", "Warning")
                new_id = None
            if new_id:
                self.set(AUTHCFG_SETTING, new_id)
                self.remove(LEGACY_PLAIN_SETTING)
                return True
        self.set(LEGACY_PLAIN_SETTING, key)
        log("La clé API est enregistrée en clair : la base d'authentification de QGIS "
            "est indisponible ou le mot de passe principal n'a pas été saisi.", "Warning")
        return False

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

    def llm_config(self, system_prompt="", with_secret=True):
        """
        Construire la configuration du client LLM à partir des paramètres.

        Args:
            system_prompt: Invite système.
            with_secret: Si False, la clé n'est pas déchiffrée (une valeur fictive la
                remplace lorsqu'elle existe) : utile pour vérifier la configuration.
        """
        if with_secret:
            api_key = self.api_key()
        else:
            api_key = STORED_KEY_MARKER if self.has_api_key() else ""
        return LLMConfig(
            provider=self.provider,
            api_url=self.api_url,
            api_key=api_key,
            model=self.get_str("model_id").strip(),
            temperature=self.get_float("temperature", 0.0, 2.0),
            max_tokens=self.get_int("max_tokens", 16, 200000),
            timeout=self.get_int("timeout", 5, 3600),
            max_retries=self.get_int("max_retries", 0, 10),
            system_prompt=system_prompt,
        )

    def model_label(self):
        """Libellé court « Fournisseur · modèle » pour l'interface."""
        provider = tr(PROVIDERS.get(self.provider, PROVIDERS["custom"])["label"])
        model = self.get_str("model_id") or "?"
        return f"{provider} · {model}"
