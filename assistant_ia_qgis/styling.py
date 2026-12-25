"""
Symbologie et étiquettes décrites par l'IA.

L'IA ne produit pas de code pour styler une couche : elle décrit le style voulu
dans une « spécification » JSON, validée ici avant d'être appliquée avec l'API
QGIS. Chaque application mémorise le style précédent de la couche pour pouvoir
l'annuler.

Format de la spécification :

.. code-block:: json

    {"type": "single", "color": "#3388ff", "opacity": 0.8}
    {"type": "categorized", "field": "nature", "color_ramp": "Spectral",
     "categories": [{"value": "route", "label": "Route", "color": "#e31a1c"}]}
    {"type": "graduated", "expression": "\"pop\" / $area", "method": "quantile",
     "classes": 5, "color_ramp": ["#ffffcc", "#800026"]}
    {"type": "rule_based", "rules": [{"label": "Grandes", "expression": "\"surf\" > 1000",
     "color": "#d7301f"}], "else_color": "#cccccc"}

La validation (``parse_style_spec``) ne dépend ni de QGIS ni de Qt.
"""

import contextlib
import re

from .i18n import tr

STYLE_TYPES = ("single", "categorized", "graduated", "rule_based")
CLASSIFICATION_METHODS = ("quantile", "jenks", "equal_interval", "pretty", "stddev")
MAX_CATEGORIES = 60
MAX_RULES = 30
DEFAULT_RAMPS = {"categorized": "Spectral", "graduated": "Viridis"}

_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RAMP_NAME_RE = re.compile(r"^[\w .+-]{1,40}$")

_TYPE_ALIASES = {
    "simple": "single", "unique": "single", "symbole unique": "single",
    "categorise": "categorized", "catégorisé": "categorized", "categories": "categorized",
    "gradue": "graduated", "gradué": "graduated", "classes": "graduated",
    "rules": "rule_based", "rule-based": "rule_based", "rulebased": "rule_based",
    "regles": "rule_based", "règles": "rule_based", "ensemble de règles": "rule_based",
}
_METHOD_ALIASES = {
    "quantiles": "quantile", "effectifs égaux": "quantile",
    "natural_breaks": "jenks", "natural breaks": "jenks", "seuils naturels": "jenks",
    "equal": "equal_interval", "equal interval": "equal_interval",
    "intervalles égaux": "equal_interval", "pretty_breaks": "pretty",
    "standard_deviation": "stddev", "écart-type": "stddev",
}


class StyleSpecError(ValueError):
    """Spécification de style invalide (message en français, renvoyé à l'IA)."""


def _color(value, what):
    if value is None:
        return None
    if not isinstance(value, str) or not _COLOR_RE.match(value.strip()):
        raise StyleSpecError(f"{what} : couleur invalide « {value} » "
                             "(attendu : code hexadécimal comme #1f78b4).")
    return value.strip()


def _ramp(value):
    if value is None:
        return None
    if isinstance(value, str):
        name = value.strip()
        if not _RAMP_NAME_RE.match(name):
            raise StyleSpecError(f"Nom de dégradé invalide : « {value} ».")
        return name
    if isinstance(value, (list, tuple)) and 2 <= len(value) <= 12:
        return [_color(c, "Dégradé") for c in value]
    raise StyleSpecError("« color_ramp » doit être le nom d'un dégradé QGIS (ex. « Viridis ») "
                         "ou une liste de 2 à 12 couleurs.")


def _text(value, what, max_length=500, required=False):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise StyleSpecError(f"« {what} » est obligatoire.")
        return ""
    if not isinstance(value, str):
        raise StyleSpecError(f"« {what} » doit être une chaîne de caractères.")
    value = value.strip()
    if len(value) > max_length:
        raise StyleSpecError(f"« {what} » est trop long ({max_length} caractères au maximum).")
    return value


def _number(value, what, minimum, maximum, default=None, integer=False):
    if value is None:
        return default
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise StyleSpecError(f"« {what} » doit être un nombre.")
    if not minimum <= number <= maximum:
        raise StyleSpecError(f"« {what} » doit être compris entre {minimum} et {maximum}.")
    return number


def parse_style_spec(spec):
    """
    Valider et normaliser une spécification de style.

    Returns:
        Dictionnaire normalisé (clés : type, color, opacity, field, expression,
        categories, method, classes, color_ramp, rules, else_color, else_label,
        stroke_color, size).

    Raises:
        StyleSpecError: si la spécification est invalide.
    """
    if not isinstance(spec, dict):
        raise StyleSpecError("La spécification de style doit être un objet JSON.")
    style_type = str(spec.get("type") or "").strip().lower()
    style_type = _TYPE_ALIASES.get(style_type, style_type)
    if style_type not in STYLE_TYPES:
        raise StyleSpecError(f"Type de style inconnu « {spec.get('type')} » (attendu : "
                             + ", ".join(STYLE_TYPES) + ").")

    result = {
        "type": style_type,
        "color": _color(spec.get("color"), "Couleur"),
        "opacity": _number(spec.get("opacity"), "opacity", 0, 1, default=None),
        "stroke_color": _color(spec.get("stroke_color"), "Couleur du contour"),
        "size": _number(spec.get("size"), "size", 0, 100, default=None),
    }

    if style_type in ("categorized", "graduated"):
        field_name = _text(spec.get("field"), "field", 200)
        expression = _text(spec.get("expression"), "expression", 2000)
        if not field_name and not expression:
            raise StyleSpecError("Indiquez « field » (nom du champ) ou « expression » "
                                 "pour un style catégorisé ou gradué.")
        result["field"] = field_name
        result["expression"] = "" if field_name else expression
        result["color_ramp"] = _ramp(spec.get("color_ramp")) or DEFAULT_RAMPS[style_type]

    if style_type == "categorized":
        categories = spec.get("categories")
        if categories is not None:
            if not isinstance(categories, list) or not categories:
                raise StyleSpecError("« categories » doit être une liste non vide.")
            if len(categories) > MAX_CATEGORIES:
                raise StyleSpecError(f"Trop de catégories ({len(categories)}, "
                                     f"{MAX_CATEGORIES} au maximum).")
            parsed = []
            for index, item in enumerate(categories, 1):
                if not isinstance(item, dict) or "value" not in item:
                    raise StyleSpecError(f"Catégorie {index} : « value » est obligatoire.")
                value = item["value"]
                if isinstance(value, (dict, list)):
                    raise StyleSpecError(f"Catégorie {index} : valeur invalide.")
                parsed.append({
                    "value": value,
                    "label": _text(item.get("label"), "label", 200) or str(value),
                    "color": _color(item.get("color"), f"Catégorie {index}"),
                })
            result["categories"] = parsed
        else:
            result["categories"] = None

    if style_type == "graduated":
        method = str(spec.get("method") or "quantile").strip().lower()
        method = _METHOD_ALIASES.get(method, method)
        if method not in CLASSIFICATION_METHODS:
            raise StyleSpecError(f"Méthode de classification inconnue « {spec.get('method')} » "
                                 "(attendu : " + ", ".join(CLASSIFICATION_METHODS) + ").")
        result["method"] = method
        result["classes"] = _number(spec.get("classes"), "classes", 2, 20, default=5,
                                    integer=True)

    if style_type == "rule_based":
        rules = spec.get("rules")
        if not isinstance(rules, list) or not rules:
            raise StyleSpecError("« rules » doit être une liste non vide de règles.")
        if len(rules) > MAX_RULES:
            raise StyleSpecError(f"Trop de règles ({len(rules)}, {MAX_RULES} au maximum).")
        parsed = []
        for index, item in enumerate(rules, 1):
            if not isinstance(item, dict):
                raise StyleSpecError(f"Règle {index} : objet attendu.")
            expression = _text(item.get("expression"), f"rules[{index}].expression", 2000,
                               required=True)
            parsed.append({
                "expression": expression,
                "label": _text(item.get("label"), "label", 200) or expression[:60],
                "color": _color(item.get("color"), f"Règle {index}"),
            })
        result["rules"] = parsed
        result["else_color"] = _color(spec.get("else_color"), "Couleur « autres »")
        result["else_label"] = _text(spec.get("else_label"), "else_label", 200) or "Autres"

    return result


def style_expressions(spec):
    """Expressions QGIS d'une spécification normalisée, à valider sur la couche."""
    expressions = []
    if spec.get("expression"):
        expressions.append(("expression", spec["expression"]))
    for index, rule in enumerate(spec.get("rules") or [], 1):
        expressions.append((f"règle {index}", rule["expression"]))
    return expressions


def describe_style_spec(spec):
    """Résumé lisible d'une spécification normalisée."""
    source = tr("le champ « {} »").format(spec["field"]) if spec.get("field") else \
        tr("l'expression {}").format(spec.get("expression", ""))
    if spec["type"] == "single":
        return tr("Symbole unique ({})").format(spec.get("color") or tr("couleur par défaut"))
    if spec["type"] == "categorized":
        count = len(spec["categories"]) if spec.get("categories") else "auto"
        return tr("Catégorisé selon {source} ({count} catégories)").format(source=source,
                                                                           count=count)
    if spec["type"] == "graduated":
        return tr("Gradué selon {source} : {classes} classes, méthode {method}").format(
            source=source, classes=spec["classes"], method=spec["method"])
    return tr("Ensemble de règles ({} règles)").format(len(spec["rules"]))


# ---------------------------------------------------------------------------
# Application avec l'API QGIS
# ---------------------------------------------------------------------------

class StyleHistory:
    """Styles précédents des couches, pour pouvoir annuler une modification."""

    MAX_DEPTH = 10

    def __init__(self):
        self._stack = {}

    def push(self, layer):
        entry = {"renderer": None, "labeling": None, "labels_enabled": False}
        with contextlib.suppress(Exception):
            renderer = layer.renderer()
            entry["renderer"] = renderer.clone() if renderer is not None else None
        with contextlib.suppress(Exception):
            labeling = layer.labeling()
            entry["labeling"] = labeling.clone() if labeling is not None else None
            entry["labels_enabled"] = bool(layer.labelsEnabled())
        stack = self._stack.setdefault(layer.id(), [])
        stack.append(entry)
        del stack[:-self.MAX_DEPTH]

    def can_undo(self, layer):
        return bool(layer is not None and self._stack.get(layer.id()))

    def undo(self, layer):
        """Restaurer le style précédent. Retourne False s'il n'y en a pas."""
        stack = self._stack.get(layer.id())
        if not stack:
            return False
        entry = stack.pop()
        if entry["renderer"] is not None:
            layer.setRenderer(entry["renderer"])
        with contextlib.suppress(Exception):
            layer.setLabeling(entry["labeling"])
            layer.setLabelsEnabled(entry["labels_enabled"])
        refresh_layer(layer)
        return True


#: Historique partagé par le chat et l'assistant d'expressions
STYLE_HISTORY = StyleHistory()


def refresh_layer(layer, iface=None):
    """Redessiner la couche et mettre à jour sa légende."""
    with contextlib.suppress(Exception):
        layer.triggerRepaint()
    with contextlib.suppress(Exception):
        layer.emitStyleChanged()
    if iface is not None:
        with contextlib.suppress(Exception):
            iface.layerTreeView().refreshLayerSymbology(layer.id())


def _qcolor(value):
    from qgis.PyQt.QtGui import QColor
    return QColor(value)


def color_ramp(value):
    """Créer un dégradé QGIS à partir d'un nom ou d'une liste de couleurs."""
    from qgis.core import QgsGradientColorRamp, QgsGradientStop, QgsStyle
    if isinstance(value, list):
        colors = [_qcolor(c) for c in value]
        stops = [QgsGradientStop(i / (len(colors) - 1), c)
                 for i, c in enumerate(colors[1:-1], 1)]
        return QgsGradientColorRamp(colors[0], colors[-1], False, stops)
    style = QgsStyle.defaultStyle()
    names = {name.lower(): name for name in style.colorRampNames()}
    name = names.get(str(value).lower())
    if name is None:
        raise StyleSpecError(f"Dégradé « {value} » introuvable. Dégradés disponibles : "
                             + ", ".join(sorted(style.colorRampNames())[:40]) + "…")
    return style.colorRamp(name)


def _ramp_color(ramp, index, count):
    return ramp.color(index / (count - 1) if count > 1 else 0.5)


def _base_symbol(layer, spec, color=None):
    from qgis.core import QgsSymbol
    symbol = QgsSymbol.defaultSymbol(layer.geometryType())
    if symbol is None:
        raise StyleSpecError(tr("Impossible de créer un symbole pour cette couche."))
    if color is not None:
        symbol.setColor(color if not isinstance(color, str) else _qcolor(color))
    if spec.get("opacity") is not None:
        symbol.setOpacity(float(spec["opacity"]))
    if spec.get("size") is not None:
        for setter in ("setSize", "setWidth"):  # Points : taille ; lignes : épaisseur
            if hasattr(symbol, setter):
                getattr(symbol, setter)(float(spec["size"]))
                break
    if spec.get("stroke_color"):
        with contextlib.suppress(Exception):
            for index in range(symbol.symbolLayerCount()):
                layer_symbol = symbol.symbolLayer(index)
                if hasattr(layer_symbol, "setStrokeColor"):
                    layer_symbol.setStrokeColor(_qcolor(spec["stroke_color"]))
    return symbol


def _classification_method(name):
    import qgis.core as core
    classes = {
        "quantile": "QgsClassificationQuantile",
        "jenks": "QgsClassificationJenks",
        "equal_interval": "QgsClassificationEqualInterval",
        "pretty": "QgsClassificationPrettyBreaks",
        "stddev": "QgsClassificationStandardDeviation",
    }
    return getattr(core, classes[name])()


def _unique_values(layer, spec, limit):
    """Valeurs distinctes du champ ou de l'expression de la spécification."""
    if spec.get("field"):
        index = layer.fields().lookupField(spec["field"])
        if index < 0:
            raise StyleSpecError(tr("Champ « {} » introuvable dans la couche.").format(
                spec["field"]))
        values = layer.uniqueValues(index, limit + 1)
    else:
        from .ai_tools import iter_expression_values
        values = set()
        for value in iter_expression_values(layer, spec["expression"], max_features=20000):
            values.add(value)
            if len(values) > limit:
                break
    values = [v for v in values if v is not None and str(v) not in ("", "NULL")]
    if len(values) > limit:
        raise StyleSpecError(f"Plus de {limit} valeurs distinctes : utilisez plutôt un style "
                             "gradué ou listez les catégories voulues.")
    try:
        return sorted(values)
    except TypeError:
        return sorted(values, key=str)


def apply_style_spec(layer, spec, iface=None, history=None):
    """
    Appliquer une spécification de style (déjà validée par ``parse_style_spec``).

    Returns:
        Texte décrivant le style appliqué.

    Raises:
        StyleSpecError: si le style ne peut pas être construit.
    """
    from qgis.core import (
        QgsCategorizedSymbolRenderer, QgsGraduatedSymbolRenderer, QgsRendererCategory,
        QgsRuleBasedRenderer, QgsSingleSymbolRenderer,
    )
    history = STYLE_HISTORY if history is None else history
    style_type = spec["type"]
    attribute = spec.get("field") or spec.get("expression") or ""
    if spec.get("field") and layer.fields().lookupField(spec["field"]) < 0:
        raise StyleSpecError(tr("Champ « {} » introuvable dans la couche.").format(
            spec["field"]))

    if style_type == "single":
        renderer = QgsSingleSymbolRenderer(_base_symbol(layer, spec, spec.get("color")))
        details = describe_style_spec(spec)

    elif style_type == "categorized":
        ramp = color_ramp(spec["color_ramp"])
        if spec.get("categories"):
            items = spec["categories"]
        else:
            items = [{"value": v, "label": str(v), "color": None}
                     for v in _unique_values(layer, spec, MAX_CATEGORIES)]
            if not items:
                raise StyleSpecError(tr("Aucune valeur à catégoriser (champ vide ?)."))
        categories = []
        for index, item in enumerate(items):
            color = item.get("color") or _ramp_color(ramp, index, len(items))
            categories.append(QgsRendererCategory(
                item["value"], _base_symbol(layer, spec, color), item["label"]))
        renderer = QgsCategorizedSymbolRenderer(attribute, categories)
        details = tr("Catégorisé selon {attribute} : {count} catégories").format(
            attribute=attribute, count=len(categories))

    elif style_type == "graduated":
        renderer = QgsGraduatedSymbolRenderer(attribute)
        renderer.setSourceSymbol(_base_symbol(layer, spec))
        ramp = color_ramp(spec["color_ramp"])
        renderer.setSourceColorRamp(ramp)
        renderer.setClassificationMethod(_classification_method(spec["method"]))
        renderer.updateClasses(layer, spec["classes"])
        renderer.updateColorRamp(ramp.clone())
        ranges = renderer.ranges()
        if not ranges:
            raise StyleSpecError(tr("Aucune classe n'a pu être calculée (valeurs non "
                                    "numériques ou couche vide ?)."))
        details = (tr("Gradué selon {attribute} : {count} classes").format(
            attribute=attribute, count=len(ranges)) + " ("
                   + ", ".join(r.label() for r in ranges[:8])
                   + (", …" if len(ranges) > 8 else "") + ")")

    else:  # rule_based
        root = QgsRuleBasedRenderer.Rule(None)
        rules = spec["rules"]
        ramp = color_ramp("Spectral") if any(not r["color"] for r in rules) else None
        for index, item in enumerate(rules):
            color = item["color"] or _ramp_color(ramp, index, len(rules))
            rule = QgsRuleBasedRenderer.Rule(_base_symbol(layer, spec, color), 0, 0,
                                             item["expression"], item["label"])
            root.appendChild(rule)
        if spec.get("else_color"):
            else_rule = QgsRuleBasedRenderer.Rule(
                _base_symbol(layer, spec, spec["else_color"]), 0, 0, "", spec["else_label"])
            else_rule.setIsElse(True)
            root.appendChild(else_rule)
        renderer = QgsRuleBasedRenderer(root)
        details = tr("Ensemble de règles : {} règles").format(len(rules)) + \
            (" + " + tr("« autres »") if spec.get("else_color") else "")

    history.push(layer)
    layer.setRenderer(renderer)
    refresh_layer(layer, iface)
    return details


def apply_labels(layer, expression, enabled=True, iface=None, history=None):
    """Activer (ou désactiver) des étiquettes définies par une expression."""
    from qgis.core import QgsPalLayerSettings, QgsVectorLayerSimpleLabeling
    history = STYLE_HISTORY if history is None else history
    history.push(layer)
    if enabled:
        settings = QgsPalLayerSettings()
        settings.fieldName = expression
        settings.isExpression = True
        with contextlib.suppress(Exception):
            settings.enabled = True
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(bool(enabled))
    refresh_layer(layer, iface)
    return tr("Étiquettes activées") if enabled else tr("Étiquettes désactivées")
