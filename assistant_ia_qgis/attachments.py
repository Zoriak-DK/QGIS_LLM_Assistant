"""
Pièces jointes des messages : fichiers texte, images et zones de la carte.

Une pièce jointe est un dictionnaire sérialisable en JSON, enregistré dans les
métadonnées du message de l'utilisateur (``meta["attachments"]``) :

- ``{"type": "text", "kind": "file" | "zone", "name", "text", "truncated"}`` ;
- ``{"type": "image", "kind": "file" | "zone" | "clipboard", "name", "mime",
  "data" (base64), "width", "height"}``.

Le texte des pièces jointes est transmis au modèle entre balises
``<piece_jointe>``, comme des données et jamais comme des instructions. Les
images ne sont envoyées qu'avec le dernier message qui en contient, pour limiter
la consommation de jetons.
"""

import base64
import os
import re

from .i18n import tr
from .prompts import ATTACHMENT_TAG, neutralize_tags

#: Extensions lues comme du texte
TEXT_EXTENSIONS = {
    ".txt", ".csv", ".tsv", ".json", ".geojson", ".py", ".md", ".xml", ".qml", ".sld",
    ".sql", ".yaml", ".yml", ".log", ".html", ".htm", ".kml", ".gml", ".gpx", ".prj",
    ".ini", ".cfg", ".toml", ".wkt", ".js", ".r", ".qgs", ".vrt",
}
#: Extensions lues comme des images
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}

#: Nombre maximal de pièces jointes par message
MAX_ATTACHMENTS = 8
#: Taille maximale d'un fichier lu sur le disque
MAX_FILE_BYTES = 20 * 1024 * 1024
#: Nombre maximal de caractères conservés par fichier texte
MAX_TEXT_CHARS = 100_000
#: Côté maximal (en pixels) des images envoyées au modèle
MAX_IMAGE_SIDE = 1568
#: Qualité JPEG des images envoyées
JPEG_QUALITY = 85

_UNSAFE_NAME_RE = re.compile(r"[\x00-\x1f\"<>]")


class AttachmentError(Exception):
    """Fichier impossible à joindre (format, taille, contenu)."""


def safe_name(name, default="pièce jointe"):
    """Nom affichable et sans caractères de délimitation, sur une ligne."""
    name = _UNSAFE_NAME_RE.sub("", os.path.basename(str(name or "")).strip())
    if len(name) > 120:
        name = name[:119] + "…"
    return name or default


def human_size(size):
    """Taille lisible (octets, Ko, Mo)."""
    size = int(size or 0)
    if size < 1024:
        return tr("{} o").format(size)
    if size < 1024 * 1024:
        return tr("{} Ko").format(f"{size / 1024:.0f}")
    return tr("{} Mo").format(f"{size / (1024 * 1024):.1f}")


def decode_text(raw):
    """
    Décoder le contenu d'un fichier texte.

    Raises:
        AttachmentError: si le contenu ressemble à un fichier binaire.
    """
    if b"\x00" in raw[:8192]:
        raise AttachmentError(tr("le fichier semble binaire et ne peut pas être lu comme du "
                                 "texte"))
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def make_text_attachment(name, text, kind="file"):
    """Créer une pièce jointe texte (tronquée au-delà de ``MAX_TEXT_CHARS``)."""
    text = str(text or "")
    truncated = len(text) > MAX_TEXT_CHARS
    if truncated:
        text = text[:MAX_TEXT_CHARS]
    return {"type": "text", "kind": kind, "name": safe_name(name), "text": text,
            "truncated": truncated}


def make_image_attachment(name, data, mime, width=0, height=0, kind="file"):
    """Créer une pièce jointe image à partir d'octets déjà encodés (PNG ou JPEG)."""
    return {"type": "image", "kind": kind, "name": safe_name(name, "image"), "mime": mime,
            "data": base64.b64encode(bytes(data)).decode("ascii"),
            "width": int(width or 0), "height": int(height or 0)}


def image_from_qimage(image, name, kind="file"):
    """
    Créer une pièce jointe image à partir d'une ``QImage``.

    L'image est réduite à ``MAX_IMAGE_SIDE`` pixels de côté au plus, puis encodée
    en PNG si elle a de la transparence ou peu de pixels, sinon en JPEG.

    Raises:
        AttachmentError: si l'image est vide ou ne peut pas être encodée.
    """
    from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, Qt

    if image is None or image.isNull():
        raise AttachmentError(tr("image vide ou illisible"))
    if max(image.width(), image.height()) > MAX_IMAGE_SIDE:
        image = image.scaled(MAX_IMAGE_SIDE, MAX_IMAGE_SIDE,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    use_png = image.hasAlphaChannel() or image.width() * image.height() <= 256 * 256
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if use_png:
        ok = image.save(buffer, "PNG")
        mime = "image/png"
    else:
        ok = image.save(buffer, "JPEG", JPEG_QUALITY)
        mime = "image/jpeg"
    buffer.close()
    if not ok or data.isEmpty():
        raise AttachmentError(tr("impossible d'encoder l'image"))
    return make_image_attachment(name, data.data(), mime, image.width(), image.height(), kind)


def _read_image(path):
    """
    Lire une image en la réduisant dès le décodage : une image très grande (ou
    piégée) n'est jamais décodée en pleine résolution.
    """
    from qgis.PyQt.QtCore import QSize, Qt
    from qgis.PyQt.QtGui import QImageReader

    reader = QImageReader(path)
    reader.setAutoTransform(True)  # Orientation EXIF des photos
    size = reader.size()
    if not size.isValid() or size.isEmpty():
        raise AttachmentError(tr("image illisible"))
    if max(size.width(), size.height()) > MAX_IMAGE_SIDE:
        reader.setScaledSize(size.scaled(QSize(MAX_IMAGE_SIDE, MAX_IMAGE_SIDE),
                                         Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise AttachmentError(tr("image illisible ({})").format(reader.errorString()))
    return image


def attachment_preview(attachment, max_chars=1500):
    """Aperçu du contenu transmis à l'IA (infobulle des pièces jointes)."""
    if attachment.get("type") != "text":
        return tr("Image envoyée à l'IA : {} × {} px").format(attachment.get("width"),
                                                               attachment.get("height"))
    text = attachment.get("text") or ""
    if len(text) > max_chars:
        text = text[:max_chars] + "\n…"
    return text


def load_file(path):
    """
    Lire un fichier à joindre à un message.

    Returns:
        Pièce jointe (dictionnaire).

    Raises:
        AttachmentError: format non pris en charge, fichier trop gros ou illisible.
    """
    name = safe_name(path)
    extension = os.path.splitext(name)[1].lower()
    if extension not in TEXT_EXTENSIONS and extension not in IMAGE_EXTENSIONS:
        raise AttachmentError(tr(
            "format non pris en charge (fichiers texte, CSV, GeoJSON, Python… ou images)"))
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise AttachmentError(tr("fichier introuvable ({})").format(exc.strerror or exc)) \
            from exc
    if size > MAX_FILE_BYTES:
        raise AttachmentError(tr("fichier trop volumineux ({size}, {maximum} au plus)").format(
            size=human_size(size), maximum=human_size(MAX_FILE_BYTES)))

    if extension in IMAGE_EXTENSIONS:
        return image_from_qimage(_read_image(path), name)

    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise AttachmentError(tr("lecture impossible ({})").format(exc.strerror or exc)) \
            from exc
    return make_text_attachment(name, decode_text(raw))


def attachment_label(attachment):
    """Libellé court d'une pièce jointe (pastille, bulle du message)."""
    name = attachment.get("name") or tr("pièce jointe")
    if attachment.get("kind") == "zone":
        name = tr(name)  # « Zone de la carte », « Image de la zone »
        icon = "🖼" if attachment.get("type") == "image" else "📍"
        return f"{icon} {name}"
    if attachment.get("type") == "image":
        size = ""
        if attachment.get("width") and attachment.get("height"):
            size = f" ({attachment['width']}×{attachment['height']})"
        return f"🖼 {name}{size}"
    size = human_size(len((attachment.get("text") or "").encode("utf-8")))
    return f"📎 {name} ({size})"


def valid_attachments(meta):
    """Pièces jointes bien formées d'un message."""
    items = (meta or {}).get("attachments") if isinstance(meta, dict) else None
    if not isinstance(items, list):
        return []
    return [a for a in items if isinstance(a, dict) and a.get("type") in ("text", "image")]


def attachments_prompt(attachments, include_images=True):
    """
    Texte ajouté au message de l'utilisateur pour décrire ses pièces jointes.

    Args:
        attachments: Pièces jointes du message.
        include_images: True si les images accompagnent ce message ; sinon elles
            sont seulement mentionnées.
    """
    parts = []
    for attachment in attachments:
        name = safe_name(attachment.get("name"))
        if attachment.get("type") == "text":
            note = "\n[… contenu tronqué]" if attachment.get("truncated") else ""
            parts.append(f'<{ATTACHMENT_TAG} nom="{name}">\n'
                         f"{neutralize_tags(attachment.get('text') or '')}{note}\n"
                         f"</{ATTACHMENT_TAG}>")
        elif include_images and attachment.get("data"):
            parts.append(f"[Image jointe : {name}]")
        else:
            parts.append(f"[Image jointe précédemment : {name} (non renvoyée)]")
    if not parts:
        return ""
    return "Pièces jointes de l'utilisateur :\n\n" + "\n\n".join(parts)


def message_images(attachments):
    """Images d'un message, au format neutre attendu par ``llm_client``."""
    return [{"mime": a.get("mime") or "image/png", "data": a["data"]}
            for a in attachments
            if a.get("type") == "image" and isinstance(a.get("data"), str) and a.get("data")]


def strip_image_data(meta):
    """
    Retirer les données des images d'un message (seules les plus récentes sont
    conservées). Retourne True si quelque chose a été retiré.
    """
    changed = False
    for attachment in valid_attachments(meta):
        if attachment.get("type") == "image" and attachment.get("data"):
            attachment.pop("data", None)
            attachment["data_removed"] = True
            changed = True
    return changed
