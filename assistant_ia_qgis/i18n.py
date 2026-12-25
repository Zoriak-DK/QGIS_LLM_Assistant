"""
Traduction de l'interface.

Les textes de l'interface sont écrits en français et traduits par Qt à partir
des fichiers ``i18n/qgis_ai_assistant_<langue>.qm`` (chargés au démarrage selon la
langue de QGIS).

- ``self.tr("…")`` dans les classes Qt (contexte : nom de la classe) ;
- ``tr("…")`` ailleurs (contexte commun ``AssistantIA``), par exemple pour les
  messages d'erreur ou les libellés définis hors des classes ;
- ``N_("…")`` marque un texte défini dans une constante, traduit plus tard à
  l'affichage avec ``tr(valeur)``.

Les textes destinés uniquement à l'IA (invites, descriptions des outils, résultats
des outils) restent en français : le modèle répond dans la langue de l'utilisateur.
"""

CONTEXT = "AssistantIA"


def tr(text):
    """Traduire un texte de l'interface (contexte commun)."""
    try:
        from qgis.PyQt.QtCore import QCoreApplication
        return QCoreApplication.translate(CONTEXT, text)
    except Exception:  # noqa: BLE001 - jamais bloquant : texte d'origine
        return text


def N_(text):  # noqa: N802 - convention gettext
    """Marquer un texte à traduire à l'affichage (avec ``tr``)."""
    return text
