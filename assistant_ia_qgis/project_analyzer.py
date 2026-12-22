"""
Analyseur de projet pour l'Assistant IA QGIS.

Ce module extrait les informations du projet QGIS courant :
- pour l'affichage d'un résumé dans le chat ;
- pour construire le contexte textuel transmis automatiquement à l'IA
  (couches, champs, SCR, couche active, sélection, emprise de la carte...).

Les accès à l'API QGIS passent par des fonctions tolérantes compatibles avec
QGIS 3.x et 4.x (les énumérations non qualifiées n'existent plus en QGIS 4).
"""

import os
import re

from qgis.core import (
    QgsProject, QgsVectorLayer, QgsRasterLayer, QgsWkbTypes, QgsRectangle,
)
from qgis.PyQt.QtCore import QCoreApplication

from .utils import log

GEOMETRY_LABELS = {
    "point": "point",
    "line": "ligne",
    "polygon": "polygone",
    "no geometry": "sans géométrie",
    "unknown": "inconnue",
}


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")


def clean_text(value, max_length=80):
    """
    Nettoyer un texte issu des données (nom de couche, de champ...) avant de
    l'insérer dans le contexte envoyé à l'IA : une seule ligne, longueur bornée.

    Cela limite la place disponible pour des instructions cachées dans les données.
    """
    text = _CONTROL_RE.sub(" ", str(value if value is not None else "")).strip()
    if len(text) > max_length:
        text = text[:max_length - 1] + "…"
    return text


# ---------------------------------------------------------------------------
# Fonctions de compatibilité QGIS 3 / QGIS 4
# ---------------------------------------------------------------------------

def layer_kind(layer):
    """Retourner « vector », « raster » ou un autre type de couche."""
    if isinstance(layer, QgsVectorLayer):
        return "vector"
    if isinstance(layer, QgsRasterLayer):
        return "raster"
    try:
        name = getattr(layer.type(), "name", str(layer.type()))
        return str(name).split(".")[-1].lower().replace("layer", "") or "autre"
    except Exception:
        return "autre"


def geometry_category(layer):
    """Catégorie de géométrie en français : point, ligne, polygone..."""
    try:
        label = QgsWkbTypes.geometryDisplayString(layer.geometryType())
        return GEOMETRY_LABELS.get(str(label).lower(), str(label).lower())
    except Exception:
        return "inconnue"


def wkb_type_name(layer):
    """Type WKB détaillé (ex. « MultiPolygonZ »)."""
    try:
        return QgsWkbTypes.displayString(layer.wkbType())
    except Exception:
        return ""


def field_type_name(field):
    """Nom lisible du type d'un champ."""
    for getter in ("friendlyTypeString", "typeName"):
        try:
            value = getattr(field, getter)()
            if value:
                return str(value)
        except Exception:
            continue
    return "inconnu"


def crs_label(crs, with_description=True):
    """Libellé d'un SCR, ex. « EPSG:2154 - RGF93 v1 / Lambert-93 »."""
    try:
        if not crs.isValid():
            return "SCR invalide"
        authid = crs.authid() or "SCR personnalisé"
        if with_description and crs.description():
            return f"{authid} - {crs.description()}"
        return authid
    except Exception:
        return "Inconnu"


def safe_feature_count(layer):
    """Nombre d'entités, ou None s'il est inconnu."""
    try:
        count = layer.featureCount()
        return count if count is not None and count >= 0 else None
    except Exception:
        return None


def format_number(value, decimals=2):
    """Formater un nombre de façon compacte."""
    try:
        if abs(value) >= 1000:
            return f"{value:,.0f}".replace(",", " ")
        return f"{value:.{decimals}f}"
    except Exception:
        return str(value)


def format_extent(extent):
    """Formater une emprise QgsRectangle."""
    try:
        if extent is None or extent.isEmpty():
            return "vide"
        return (f"x [{format_number(extent.xMinimum())} ; {format_number(extent.xMaximum())}], "
                f"y [{format_number(extent.yMinimum())} ; {format_number(extent.yMaximum())}]")
    except Exception:
        return "inconnue"


# ---------------------------------------------------------------------------
# Analyseur
# ---------------------------------------------------------------------------

class ProjectAnalyzer:
    """
    Analyseur pour les projets QGIS.

    Fournit des méthodes pour extraire et analyser des informations à partir du
    projet QGIS actuel, y compris les couches, les entités, les étendues et les métadonnées.
    """

    def __init__(self, iface):
        """
        Initialiser l'analyseur de projet.

        Args:
            iface: L'instance de l'interface QGIS.
        """
        self.iface = iface
        self.project = QgsProject.instance()

    # -- Analyse structurée --------------------------------------------------

    def analyze_project(self):
        """
        Analyser le projet QGIS actuel.

        Returns:
            Dictionnaire avec les informations d'analyse du projet.
        """
        layers = self._analyze_layers()
        return {
            'project_name': self._get_project_name(),
            'project_path': self._get_project_path(),
            'crs': self._get_project_crs(),
            'layers': layers,
            'extent': self._get_project_extent(),
            'layer_count': len(layers),
            'vector_layer_count': sum(1 for l in layers if l['type'].startswith('vector')),
            'raster_layer_count': sum(1 for l in layers if l['type'] == 'raster'),
            'summary': self._generate_summary(),
        }

    def _get_project_name(self):
        """Obtenir le nom du projet."""
        try:
            return self.project.baseName() or "Sans titre"
        except Exception:
            return "Inconnu"

    def _get_project_path(self):
        """Obtenir le chemin du fichier du projet."""
        try:
            path = self.project.fileName()
            return path if path else "Non enregistré"
        except Exception:
            return "Non enregistré"

    def _get_project_file_name(self):
        """Obtenir le nom du fichier du projet, sans son dossier."""
        try:
            path = self.project.fileName()
            return os.path.basename(path) if path else "Non enregistré"
        except Exception:
            return "Non enregistré"

    def _get_project_crs(self):
        """Obtenir le système de coordonnées de référence du projet."""
        try:
            return crs_label(self.project.crs())
        except Exception:
            return "Inconnu"

    def _ordered_layers(self):
        """Couches dans l'ordre de l'arbre des couches (puis les autres)."""
        layers = []
        try:
            root = self.project.layerTreeRoot()
            for node in root.findLayers():
                layer = node.layer()
                if layer is not None:
                    layers.append(layer)
        except Exception:
            pass
        known = {layer.id() for layer in layers}
        try:
            for layer in self.project.mapLayers().values():
                if layer.id() not in known:
                    layers.append(layer)
        except Exception:
            pass
        return layers

    def _analyze_layers(self):
        """Analyser toutes les couches du projet."""
        return [self._analyze_layer(layer) for layer in self._ordered_layers()]

    def _analyze_layer(self, layer):
        """
        Analyser une seule couche.

        Returns:
            Dictionnaire avec les informations de la couche.
        """
        layer_info = {
            'id': layer.id(),
            'name': layer.name(),
            'type': self._get_layer_type(layer),
            'crs': self._get_layer_crs(layer),
            'visible': self._is_visible(layer),
            'feature_count': 0,
            'fields': [],
            'extent': self._get_layer_extent(layer),
            'source': self._get_layer_source(layer),
            'provider': self._get_provider_name(layer),
            'info': '',
        }

        if isinstance(layer, QgsVectorLayer):
            self._analyze_vector_layer(layer, layer_info)
        elif isinstance(layer, QgsRasterLayer):
            self._analyze_raster_layer(layer, layer_info)

        return layer_info

    def _get_layer_type(self, layer):
        """Obtenir le type de couche, ex. « vector (polygone) »."""
        kind = layer_kind(layer)
        if kind == "vector":
            return f"vector ({geometry_category(layer)})"
        return kind

    def _get_layer_crs(self, layer):
        """Obtenir le SCR de la couche."""
        try:
            return crs_label(layer.crs(), with_description=False)
        except Exception:
            return "Inconnu"

    def _is_visible(self, layer):
        """Visibilité de la couche dans l'arbre des couches."""
        try:
            node = self.project.layerTreeRoot().findLayer(layer.id())
            return bool(node.isVisible()) if node else False
        except Exception:
            return True

    def _get_layer_extent(self, layer):
        """Obtenir l'étendue de la couche."""
        try:
            extent = layer.extent()
            if extent.isEmpty():
                return {}
            return {
                'x_min': extent.xMinimum(),
                'x_max': extent.xMaximum(),
                'y_min': extent.yMinimum(),
                'y_max': extent.yMaximum()
            }
        except Exception:
            return {}

    def _get_layer_source(self, layer):
        """Obtenir la source de la couche (sans identifiants de connexion)."""
        try:
            source = layer.publicSource() if hasattr(layer, "publicSource") else layer.source()
            return source
        except Exception:
            return "Inconnu"

    def _get_provider_name(self, layer):
        try:
            return layer.providerType()
        except Exception:
            return ""

    def _analyze_vector_layer(self, layer, layer_info):
        """Compléter les informations d'une couche vectorielle."""
        try:
            count = safe_feature_count(layer)
            layer_info['feature_count'] = count if count is not None else 0
            layer_info['geometry'] = wkb_type_name(layer)
            layer_info['fields'] = [
                {
                    'name': field.name(),
                    'type': self._get_field_type(field),
                    'length': field.length(),
                    'precision': field.precision(),
                }
                for field in layer.fields()
            ]
            layer_info['selected_count'] = layer.selectedFeatureCount()
            layer_info['info'] = (f"{layer_info['feature_count']} entités"
                                  if count is not None else "nombre d'entités inconnu")
        except Exception as e:
            log(f"Erreur lors de l'analyse de la couche vectorielle {layer.name()}: {e}",
                "Warning")

    def _analyze_raster_layer(self, layer, layer_info):
        """Compléter les informations d'une couche raster."""
        try:
            band_count = layer.bandCount()
            width, height = layer.width(), layer.height()
            layer_info['bands'] = band_count
            layer_info['dimensions'] = {'width': width, 'height': height}
            try:
                layer_info['pixel_size'] = (layer.rasterUnitsPerPixelX(),
                                            layer.rasterUnitsPerPixelY())
            except Exception:
                pass
            layer_info['info'] = f"{width}x{height} px, {band_count} bande(s)"
        except Exception as e:
            log(f"Erreur lors de l'analyse de la couche raster {layer.name()}: {e}", "Warning")

    def _get_field_type(self, field):
        """Obtenir le type de champ sous forme de chaîne."""
        return field_type_name(field)

    def _get_project_extent(self):
        """Obtenir l'étendue combinée des couches du projet."""
        try:
            extent = None
            if hasattr(self.project, 'viewSettings'):
                view_settings = self.project.viewSettings()
                if hasattr(view_settings, 'fullExtent'):
                    extent = view_settings.fullExtent()

            if extent is None or extent.isEmpty():
                combined = None
                for layer in self.project.mapLayers().values():
                    if layer.isValid() and not layer.extent().isEmpty():
                        if combined is None:
                            combined = QgsRectangle(layer.extent())
                        else:
                            combined.combineExtentWith(layer.extent())
                extent = combined

            if extent is None or extent.isEmpty():
                return {}

            return {
                'x_min': extent.xMinimum(),
                'x_max': extent.xMaximum(),
                'y_min': extent.yMinimum(),
                'y_max': extent.yMaximum()
            }
        except Exception:
            return {}

    def _generate_summary(self):
        """Générer un résumé du projet."""
        try:
            vector_count = raster_count = total_features = 0
            for layer in self.project.mapLayers().values():
                if isinstance(layer, QgsVectorLayer):
                    vector_count += 1
                    total_features += safe_feature_count(layer) or 0
                elif isinstance(layer, QgsRasterLayer):
                    raster_count += 1
            return {
                'total_layers': len(self.project.mapLayers()),
                'vector_layers': vector_count,
                'raster_layers': raster_count,
                'total_features': total_features,
                'crs': crs_label(self.project.crs(), with_description=False),
                'project_name': self._get_project_name(),
            }
        except Exception as e:
            log(f"Erreur lors de la génération du résumé: {e}", "Warning")
            return {}

    # -- Contexte pour l'IA --------------------------------------------------

    def build_llm_context(self, include_fields=True, sample_rows=0, max_layers=50,
                          max_fields=40, max_chars=15000):
        """
        Construire une description textuelle compacte du projet pour l'IA.

        Args:
            include_fields: Lister les champs des couches vectorielles.
            sample_rows: Nombre d'entités d'exemple de la couche active (0 = aucune).
            max_layers: Nombre maximal de couches décrites.
            max_fields: Nombre maximal de champs listés par couche.
            max_chars: Taille maximale du texte produit.

        Returns:
            Texte en Markdown.
        """
        lines = [
            # Nom du fichier uniquement : le chemin complet révélerait l'arborescence
            # (et souvent le nom d'utilisateur) au fournisseur d'IA
            f"- Projet : {clean_text(self._get_project_name())} "
            f"({clean_text(self._get_project_file_name())})",
            f"- SCR du projet : {self._get_project_crs()}",
        ]

        canvas = self._canvas()
        if canvas is not None:
            try:
                lines.append(f"- Emprise affichée : {format_extent(canvas.extent())} "
                             f"(échelle 1:{format_number(canvas.scale(), 0)})")
            except Exception:
                pass

        active = self._active_layer()
        if active is not None:
            active_desc = f"- Couche active : « {clean_text(active.name())} »"
            if isinstance(active, QgsVectorLayer):
                try:
                    active_desc += f", {active.selectedFeatureCount()} entité(s) sélectionnée(s)"
                except Exception:
                    pass
            lines.append(active_desc)
        else:
            lines.append("- Couche active : aucune")

        layers = self._ordered_layers()
        lines.append(f"\nCouches ({len(layers)}) :")
        if not layers:
            lines.append("- (le projet ne contient aucune couche)")

        for layer in layers[:max_layers]:
            lines.append(self._describe_layer(layer, include_fields, max_fields))
        if len(layers) > max_layers:
            lines.append(f"- ... et {len(layers) - max_layers} autre(s) couche(s)")

        if sample_rows and isinstance(active, QgsVectorLayer):
            sample = self._sample_features(active, sample_rows)
            if sample:
                lines.append(f"\nExemple d'entités de « {clean_text(active.name())} » :"
                             f"\n{sample}")

        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n[... contexte tronqué ...]"
        return text

    def _describe_layer(self, layer, include_fields, max_fields):
        """Décrire une couche en une ou deux lignes."""
        kind = layer_kind(layer)
        parts = [f"- « {clean_text(layer.name())} »"]
        if kind == "vector":
            count = safe_feature_count(layer)
            geometry = wkb_type_name(layer) or geometry_category(layer)
            parts.append(f"vecteur {geometry}")
            parts.append(f"{count if count is not None else '?'} entités")
        elif kind == "raster":
            try:
                parts.append(f"raster {layer.width()}x{layer.height()} px, "
                             f"{layer.bandCount()} bande(s)")
            except Exception:
                parts.append("raster")
        else:
            parts.append(kind)
        parts.append(self._get_layer_crs(layer))
        provider = self._get_provider_name(layer)
        if provider:
            parts.append(f"source {provider}")
        if not self._is_visible(layer):
            parts.append("masquée")
        line = ", ".join(parts)

        if include_fields and kind == "vector":
            try:
                fields = list(layer.fields())
                described = [f"{clean_text(f.name(), 60)} ({field_type_name(f)})"
                             for f in fields[:max_fields]]
                if len(fields) > max_fields:
                    described.append(f"... +{len(fields) - max_fields}")
                if described:
                    line += "\n  champs : " + ", ".join(described)
            except Exception:
                pass
        return line

    def _sample_features(self, layer, count):
        """Retourner quelques entités sous forme de tableau Markdown."""
        try:
            from qgis.core import QgsFeatureRequest
            names = [f.name() for f in layer.fields()][:15]
            headers = [clean_text(name, 40).replace("|", "/") for name in names]
            if not names:
                return ""
            request = QgsFeatureRequest()
            request.setLimit(int(count))
            if hasattr(request, "setFlags"):
                try:
                    no_geometry = getattr(QgsFeatureRequest, "NoGeometry", None)
                    if no_geometry is None:
                        no_geometry = QgsFeatureRequest.Flag.NoGeometry
                    request.setFlags(no_geometry)
                except Exception:
                    pass
            rows = ["| " + " | ".join(headers) + " |",
                    "|" + "---|" * len(names)]
            for feature in layer.getFeatures(request):
                values = []
                for name in names:
                    value = feature[name]
                    text = "" if value is None or str(value) == "NULL" else str(value)
                    values.append(clean_text(text, 40).replace("|", "/"))
                rows.append("| " + " | ".join(values) + " |")
            return "\n".join(rows)
        except Exception as e:
            log(f"Impossible d'extraire des entités d'exemple : {e}", "Warning")
            return ""

    def _canvas(self):
        try:
            return self.iface.mapCanvas() if self.iface else None
        except Exception:
            return None

    def _active_layer(self):
        try:
            return self.iface.activeLayer() if self.iface else None
        except Exception:
            return None

    # -- Accès simples ---------------------------------------------------------

    def get_layer_names(self):
        """Obtenir la liste des noms de couches du projet."""
        return [layer.name() for layer in self._ordered_layers()]

    def get_layer_by_name(self, layer_name):
        """Obtenir une couche par son nom (ou None)."""
        layers = self.project.mapLayersByName(layer_name)
        return layers[0] if layers else None

    def get_field_names(self, layer_name):
        """Obtenir les noms de champs d'une couche vectorielle."""
        layer = self.get_layer_by_name(layer_name)
        if layer and isinstance(layer, QgsVectorLayer):
            return [field.name() for field in layer.fields()]
        return []

    def get_feature_count(self, layer_name):
        """Obtenir le nombre d'entités d'une couche vectorielle."""
        layer = self.get_layer_by_name(layer_name)
        if layer and isinstance(layer, QgsVectorLayer):
            return safe_feature_count(layer) or 0
        return 0

    def tr(self, message):
        """Traduction d'un message."""
        return QCoreApplication.translate('ProjectAnalyzer', message)


class LayerInfoProvider:
    """Fournisseur d'informations détaillées sur une couche."""

    def __init__(self, layer):
        self.layer = layer

    def get_statistics(self):
        """Obtenir des statistiques de base pour une couche vectorielle."""
        if not isinstance(self.layer, QgsVectorLayer):
            return {}
        extent = self.layer.extent()
        return {
            'feature_count': safe_feature_count(self.layer),
            'geometry_type': geometry_category(self.layer),
            'field_count': self.layer.fields().count(),
            'crs': crs_label(self.layer.crs(), with_description=False),
            'extent': {} if extent.isEmpty() else {
                'area': extent.area(),
                'width': extent.width(),
                'height': extent.height(),
            },
        }
