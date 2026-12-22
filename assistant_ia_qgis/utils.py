"""
Fonctions utilitaires partagées par les modules du plugin.

Ce module regroupe :
- la journalisation dans le panneau « Journal des messages » de QGIS ;
- la lecture typée des valeurs QSettings (qui peuvent revenir sous forme de chaînes) ;
- des aides de compatibilité entre QGIS 3.x (PyQt5) et QGIS 4.x (PyQt6).
"""

import contextlib

LOG_TAG = "Assistant IA"


def _message_level(name):
    """Retourner le niveau de message QGIS correspondant à ``name`` (Info, Warning...)."""
    try:
        from qgis.core import Qgis
    except ImportError:  # pragma: no cover - hors QGIS
        return None
    levels = getattr(Qgis, "MessageLevel", Qgis)
    return getattr(levels, name, getattr(Qgis, name, None))


def log(message, level="Info"):
    """
    Écrire un message dans le journal QGIS (onglet « Assistant IA »).

    Args:
        message: Texte à journaliser.
        level: "Info", "Warning", "Critical" ou "Success".
    """
    # La journalisation ne doit jamais interrompre le plugin
    with contextlib.suppress(Exception):
        from qgis.core import QgsMessageLog
        from .security import redact_secrets
        text = redact_secrets(message)  # Jamais de clé API dans le journal
        qgis_level = _message_level(level)
        if qgis_level is None:
            QgsMessageLog.logMessage(text, LOG_TAG)
        else:
            QgsMessageLog.logMessage(text, LOG_TAG, qgis_level)


def to_bool(value, default=False):
    """Convertir une valeur QSettings en booléen."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "oui", "on"):
        return True
    if text in ("false", "0", "no", "non", "off", ""):
        return False
    return default


def to_int(value, default=0, minimum=None, maximum=None):
    """Convertir une valeur QSettings en entier borné."""
    try:
        result = int(float(value))
    except (TypeError, ValueError):
        result = default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def to_float(value, default=0.0, minimum=None, maximum=None):
    """Convertir une valeur QSettings en nombre décimal borné."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = default
    if minimum is not None:
        result = max(minimum, result)
    if maximum is not None:
        result = min(maximum, result)
    return result


def enum_value(value):
    """Retourner la valeur entière d'une énumération Qt/QGIS (PyQt5 ou PyQt6)."""
    return getattr(value, "value", value)


def plugin_icon(name):
    """Retourner une QIcon pour un fichier du dossier ``icons``."""
    import os
    from qgis.PyQt.QtGui import QIcon
    return QIcon(os.path.join(os.path.dirname(__file__), "icons", name))
