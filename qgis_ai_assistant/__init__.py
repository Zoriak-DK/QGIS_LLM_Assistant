"""
Package du plugin Assistant IA QGIS.

QGIS appelle ``classFactory(iface)`` pour instancier le plugin. Les modules
d'interface ne sont importés qu'à ce moment-là, ce qui garde le chargement léger.
"""

__version__ = "1.1.0"
__author__ = "Équipe Assistant IA QGIS"
__description__ = ("Un assistant IA pour QGIS qui peut analyser des projets, exécuter des "
                   "outils et répondre aux questions des utilisateurs")

PLUGIN_NAME = "Assistant IA QGIS"
PLUGIN_VERSION = __version__
PLUGIN_DESCRIPTION = __description__


def classFactory(iface):  # noqa: N802 - nom imposé par QGIS
    """Créer l'instance du plugin."""
    from .qgis_ai_assistant import QGISAIAssistant
    return QGISAIAssistant(iface)
