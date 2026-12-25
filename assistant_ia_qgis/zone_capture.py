"""
Désignation d'une zone de la carte à l'Assistant IA.

L'utilisateur trace un rectangle sur le canevas ; la zone est transmise à l'IA
sous forme de pièces jointes :

- une description texte : SCR, emprise, polygone WKT, expression QGIS prête à
  l'emploi pour sélectionner les entités de la zone, et pour chaque couche
  visible le nombre d'entités et quelques exemples d'attributs ;
- en option, une image de la carte sur cette emprise (pour les modèles qui lisent
  les images).
"""

import contextlib

from .attachments import image_from_qimage, make_text_attachment
from .i18n import N_
from .project_analyzer import clean_text, crs_label, format_extent, layer_kind
from .utils import log

#: Nombre maximal d'entités comptées par couche
MAX_COUNTED_FEATURES = 5000
#: Nombre d'entités d'exemple par couche vectorielle
SAMPLE_FEATURES = 5
#: Nombre de champs montrés dans les exemples
SAMPLE_FIELDS = 8
#: Nombre maximal de couches décrites
MAX_LAYERS = 30
#: Côté maximal de l'image de la zone (pixels)
ZONE_IMAGE_SIDE = 1024

#: Noms enregistrés en français, traduits à l'affichage (``attachment_label``)
ZONE_NAME = N_("Zone de la carte")
ZONE_IMAGE_NAME = N_("Image de la zone")


def create_zone_tool(canvas, on_zone, on_cancel=None):
    """
    Créer l'outil de carte qui trace un rectangle.

    Args:
        canvas: QgsMapCanvas.
        on_zone: Fonction appelée avec le QgsRectangle tracé (SCR de la carte).
        on_cancel: Fonction appelée si l'utilisateur appuie sur Échap.
    """
    from qgis.PyQt.QtCore import Qt
    from qgis.gui import QgsMapToolExtent

    class ZoneMapTool(QgsMapToolExtent):
        def keyPressEvent(self, event):
            if event.key() == Qt.Key.Key_Escape:
                if on_cancel is not None:
                    on_cancel()
                return
            super().keyPressEvent(event)

    tool = ZoneMapTool(canvas)
    tool.extentChanged.connect(on_zone)
    return tool


def zone_expression(rect, crs):
    """Expression QGIS sélectionnant les entités qui intersectent la zone."""
    wkt = rect.asWktPolygon()
    authid = crs.authid() if crs is not None and crs.isValid() else ""
    if authid:
        return (f"intersects($geometry, transform(geom_from_wkt('{wkt}'), "
                f"'{authid}', @layer_crs))")
    return f"intersects($geometry, geom_from_wkt('{wkt}'))"


def _layer_rect(rect, map_crs, layer, project):
    """Emprise de la zone dans le SCR de la couche."""
    layer_crs = layer.crs()
    if map_crs is None or not map_crs.isValid() or not layer_crs.isValid() \
            or layer_crs == map_crs:
        return rect
    from qgis.core import QgsCoordinateTransform
    transform = QgsCoordinateTransform(map_crs, layer_crs, project)
    return transform.transformBoundingBox(rect)


def _format_value(value):
    if value is None or str(value) == "NULL":
        return ""
    return clean_text(value, 40).replace("|", "/")


def describe_vector_layer(layer, rect):
    """
    Décrire les entités d'une couche vectorielle dans une emprise (SCR de la couche).

    Returns:
        Texte (une ou plusieurs lignes).
    """
    from qgis.core import QgsFeatureRequest
    name = clean_text(layer.name(), 80)
    request = QgsFeatureRequest()
    request.setFilterRect(rect)
    with contextlib.suppress(Exception):
        from qgis.core import Qgis
        request.setFlags(Qgis.FeatureRequestFlag.ExactIntersect)
    request.setLimit(MAX_COUNTED_FEATURES + 1)
    field_names = [f.name() for f in layer.fields()][:SAMPLE_FIELDS]
    request.setSubsetOfAttributes(field_names, layer.fields())

    count = 0
    samples = []
    for feature in layer.getFeatures(request):
        count += 1
        if len(samples) < SAMPLE_FEATURES:
            samples.append([_format_value(feature[n]) for n in field_names])
        if count > MAX_COUNTED_FEATURES:
            break
    count_text = f"plus de {MAX_COUNTED_FEATURES}" if count > MAX_COUNTED_FEATURES \
        else str(count)
    lines = [f"- « {name} » (vecteur) : {count_text} entité(s) dans la zone"]
    if samples and field_names:
        headers = [clean_text(n, 40).replace("|", "/") for n in field_names]
        lines.append("  | " + " | ".join(headers) + " |")
        lines.append("  |" + "---|" * len(headers))
        lines.extend("  | " + " | ".join(row) + " |" for row in samples)
    return "\n".join(lines)


def describe_zone(canvas, rect, project=None):
    """
    Décrire une zone de la carte (texte destiné à l'IA).

    Args:
        canvas: QgsMapCanvas.
        rect: QgsRectangle dans le SCR de la carte.
        project: QgsProject (projet courant par défaut).
    """
    from qgis.core import QgsProject, QgsVectorLayer
    project = project or QgsProject.instance()
    map_crs = canvas.mapSettings().destinationCrs()
    lines = [
        "Zone désignée par l'utilisateur sur la carte.",
        f"SCR de la carte : {crs_label(map_crs)}",
        f"Emprise : {format_extent(rect)}",
        f"Largeur × hauteur : {rect.width():.6g} × {rect.height():.6g} (unités du SCR)",
        f"Polygone WKT : {rect.asWktPolygon()}",
        "Expression QGIS pour sélectionner les entités de la zone (quelle que soit la "
        f"couche) : {zone_expression(rect, map_crs)}",
        "",
        "Couches visibles dans la zone :",
    ]
    layers = list(canvas.layers())
    described = 0
    for layer in layers[:MAX_LAYERS]:
        try:
            layer_rect = _layer_rect(rect, map_crs, layer, project)
            if isinstance(layer, QgsVectorLayer):
                lines.append(describe_vector_layer(layer, layer_rect))
            else:
                kind = layer_kind(layer)
                overlaps = layer.extent().intersects(layer_rect)
                state = "couvre la zone" if overlaps else "hors de la zone"
                lines.append(f"- « {clean_text(layer.name(), 80)} » ({kind}) : {state}")
            described += 1
        except Exception as exc:  # noqa: BLE001
            log(f"Zone : couche ignorée ({exc})", "Warning")
    if len(layers) > MAX_LAYERS:
        lines.append(f"- … et {len(layers) - MAX_LAYERS} autre(s) couche(s)")
    if not described:
        lines.append("- aucune couche visible")
    return "\n".join(lines)


def render_zone_image(canvas, rect, max_side=ZONE_IMAGE_SIDE):
    """
    Dessiner la carte sur l'emprise de la zone.

    Returns:
        QImage (vide en cas d'échec).
    """
    from qgis.PyQt.QtCore import QSize
    from qgis.core import QgsMapRendererParallelJob, QgsMapSettings

    width, height = rect.width(), rect.height()
    if width <= 0 or height <= 0:
        from qgis.PyQt.QtGui import QImage
        return QImage()
    if width >= height:
        size = QSize(max_side, max(1, round(max_side * height / width)))
    else:
        size = QSize(max(1, round(max_side * width / height)), max_side)
    settings = QgsMapSettings(canvas.mapSettings())
    settings.setOutputSize(size)
    settings.setExtent(rect)
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    rendered = job.renderedImage()

    # Image opaque sur fond blanc : encodée en JPEG, bien plus légère
    from qgis.PyQt.QtGui import QColor, QImage, QPainter
    image = QImage(rendered.size(), QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.drawImage(0, 0, rendered)
    painter.end()
    return image


def zone_attachments(canvas, rect, include_image=True, project=None):
    """
    Pièces jointes décrivant une zone : texte et, si demandé, image.

    Returns:
        Liste de pièces jointes (au moins la description texte).
    """
    attachments = [make_text_attachment(ZONE_NAME, describe_zone(canvas, rect, project),
                                        kind="zone")]
    if include_image:
        try:
            image = render_zone_image(canvas, rect)
            attachments.append(image_from_qimage(image, ZONE_IMAGE_NAME, kind="zone"))
        except Exception as exc:  # noqa: BLE001
            log(f"Impossible de dessiner l'image de la zone : {exc}", "Warning")
    return attachments
