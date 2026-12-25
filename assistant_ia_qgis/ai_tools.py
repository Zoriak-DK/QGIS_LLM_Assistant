"""
Outils QGIS appelables par l'IA (« function calling »).

Le modèle ne génère pas de code pour ces opérations : il appelle un outil avec
des arguments JSON, que le plugin valide puis exécute avec l'API QGIS. Les outils
sont classés en trois catégories :

- ``read`` : lecture seule (couches, champs, statistiques, algorithmes...) ;
- ``view`` : actions sans effet sur les données (sélection, zoom, annulation
  d'un style) ;
- ``edit`` : modifications du projet (traitement, champ virtuel, style,
  étiquettes), soumises à la confirmation de l'utilisateur.

Les résultats sont renvoyés au modèle en JSON. Ce sont des données issues des
fichiers de l'utilisateur, jamais des instructions.
"""

import contextlib
import json
import re
from collections import Counter
from dataclasses import dataclass

from qgis.core import QgsApplication, QgsFeatureRequest, QgsProject, QgsVectorLayer

from .i18n import N_, tr
from .project_analyzer import (
    clean_text, crs_label, field_type_name, format_extent, geometry_category, layer_kind,
    safe_feature_count, wkb_type_name,
)
from .styling import (
    STYLE_HISTORY, StyleSpecError, apply_labels, apply_style_spec, describe_style_spec,
    parse_style_spec, style_expressions,
)
from .utils import log

#: Taille maximale du résultat d'un outil renvoyé au modèle
MAX_RESULT_CHARS = 12000
#: Nombre maximal d'entités parcourues pour une statistique ou un comptage
MAX_SCAN_FEATURES = 200000
#: Valeurs d'une sortie de traitement qui ne créent pas de fichier
TEMPORARY_OUTPUTS = ("TEMPORARY_OUTPUT", "memory:")

READ, VIEW, EDIT = "read", "view", "edit"


class ToolError(Exception):
    """Erreur d'exécution d'un outil, renvoyée au modèle pour qu'il se corrige."""


@dataclass
class ToolSpec:
    name: str
    label: str
    description: str
    parameters: dict
    category: str = READ

    def definition(self):
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters}


@dataclass
class ToolOutcome:
    """Résultat d'un appel d'outil."""

    content: str
    is_error: bool = False
    summary: str = ""


def _schema(properties=None, required=()):
    schema = {"type": "object", "properties": properties or {}}
    if required:
        schema["required"] = list(required)
    return schema


_LAYER = {"type": "string", "description": "Nom (ou identifiant) de la couche."}
_EXPRESSION = {"type": "string",
               "description": "Expression QGIS, ex. \"population\" > 1000 AND \"type\" = 'ville'."}

TOOLS = [
    ToolSpec("list_layers", N_("Lister les couches"),
             "Lister les couches du projet QGIS : nom, type, géométrie, SCR, nombre "
             "d'entités et d'entités sélectionnées.", _schema()),
    ToolSpec("describe_layer", N_("Décrire une couche"),
             "Décrire une couche : champs et types, SCR, emprise, fournisseur, filtre, "
             "style, nombre d'entités.", _schema({"layer": _LAYER}, ["layer"])),
    ToolSpec("get_field_statistics", N_("Statistiques d'un champ"),
             "Statistiques d'un champ d'une couche vectorielle : nombre, valeurs nulles, "
             "min, max, moyenne, somme, écart-type (numérique) ou valeurs les plus "
             "fréquentes (texte). Filtre facultatif.",
             _schema({"layer": _LAYER, "field": {"type": "string", "description": "Nom du champ."},
                      "filter": dict(_EXPRESSION, description="Filtre facultatif (expression QGIS).")},
                     ["layer", "field"])),
    ToolSpec("get_features", N_("Lire des entités"),
             "Lire quelques entités (attributs, et géométrie WKT abrégée si demandée), "
             "avec un filtre facultatif.",
             _schema({"layer": _LAYER,
                      "filter": dict(_EXPRESSION, description="Filtre facultatif (expression QGIS)."),
                      "fields": {"type": "array", "items": {"type": "string"},
                                 "description": "Champs à renvoyer (tous par défaut)."},
                      "limit": {"type": "integer", "description": "Nombre d'entités (1 à 50, 10 par défaut)."},
                      "with_geometry": {"type": "boolean", "description": "Inclure la géométrie WKT."}},
                     ["layer"])),
    ToolSpec("validate_expression", N_("Vérifier une expression"),
             "Vérifier une expression QGIS : syntaxe, champs inconnus, erreurs d'évaluation, "
             "exemples de valeurs et nombre d'entités pour lesquelles elle est vraie. À utiliser "
             "avant de proposer une expression à l'utilisateur.",
             _schema({"expression": _EXPRESSION, "layer": _LAYER}, ["expression"])),
    ToolSpec("search_algorithms", N_("Chercher un algorithme"),
             "Chercher des algorithmes de traitement (Processing) par mots-clés en français "
             "ou en anglais ; renvoie leurs identifiants (ex. native:buffer).",
             _schema({"query": {"type": "string", "description": "Mots-clés."},
                      "limit": {"type": "integer", "description": "Nombre maximal de résultats (20 par défaut)."}},
                     ["query"])),
    ToolSpec("get_algorithm_help", N_("Aide d'un algorithme"),
             "Paramètres (nom, type, obligatoire, valeur par défaut, options) et sorties d'un "
             "algorithme de traitement. À consulter avant run_algorithm.",
             _schema({"algorithm_id": {"type": "string", "description": "Ex. native:buffer."}},
                     ["algorithm_id"])),
    ToolSpec("select_features", N_("Sélectionner des entités"),
             "Sélectionner les entités d'une couche qui vérifient une expression QGIS.",
             _schema({"layer": _LAYER, "expression": _EXPRESSION,
                      "mode": {"type": "string", "enum": ["new", "add", "remove", "intersect"],
                               "description": "Nouvelle sélection (par défaut), ajout, retrait "
                                              "ou intersection."}},
                     ["layer", "expression"]), VIEW),
    ToolSpec("zoom_to_layer", N_("Zoomer sur une couche"),
             "Zoomer la carte sur une couche ou sur ses entités sélectionnées.",
             _schema({"layer": _LAYER,
                      "selection_only": {"type": "boolean",
                                         "description": "Zoomer sur la sélection seulement."}},
                     ["layer"]), VIEW),
    ToolSpec("run_algorithm", N_("Exécuter un traitement"),
             "Exécuter un algorithme de traitement. Les couches s'indiquent par leur nom ; "
             "les sorties non précisées sont créées en couches temporaires et ajoutées au "
             "projet. Consultez get_algorithm_help pour connaître les paramètres.",
             _schema({"algorithm_id": {"type": "string", "description": "Ex. native:buffer."},
                      "parameters": {"type": "object",
                                     "description": "Paramètres de l'algorithme, ex. {\"INPUT\": "
                                                    "\"routes\", \"DISTANCE\": 100}."},
                      "load_results": {"type": "boolean",
                                       "description": "Ajouter les couches produites au projet "
                                                      "(vrai par défaut)."}},
                     ["algorithm_id", "parameters"]), EDIT),
    ToolSpec("add_virtual_field", N_("Ajouter un champ virtuel"),
             "Ajouter à une couche un champ virtuel calculé par une expression QGIS (les "
             "données sources ne sont pas modifiées).",
             _schema({"layer": _LAYER, "name": {"type": "string", "description": "Nom du champ."},
                      "expression": _EXPRESSION,
                      "type": {"type": "string",
                               "enum": ["string", "integer", "double", "boolean", "date"],
                               "description": "Type du champ (double par défaut)."}},
                     ["layer", "name", "expression"]), EDIT),
    ToolSpec("apply_style", N_("Appliquer un style"),
             "Appliquer une symbologie à une couche vectorielle à partir d'une spécification. "
             "Types : single {color}, categorized {field|expression, categories?: [{value, "
             "label, color}], color_ramp}, graduated {field|expression, method: quantile|jenks|"
             "equal_interval|pretty|stddev, classes, color_ramp}, rule_based {rules: [{label, "
             "expression, color}], else_color?}. Options communes : opacity (0-1), "
             "stroke_color, size. Couleurs en hexadécimal ; color_ramp = nom d'un dégradé "
             "QGIS (Viridis, Spectral, Blues, RdYlGn...) ou liste de couleurs. Le style "
             "précédent peut être restauré avec undo_style.",
             _schema({"layer": _LAYER,
                      "style": {"type": "object", "description": "Spécification du style."}},
                     ["layer", "style"]), EDIT),
    ToolSpec("set_labels", N_("Étiqueter une couche"),
             "Activer les étiquettes d'une couche à partir d'une expression QGIS (ou les "
             "désactiver).",
             _schema({"layer": _LAYER, "expression": _EXPRESSION,
                      "enabled": {"type": "boolean", "description": "Faux pour désactiver."}},
                     ["layer"]), EDIT),
    ToolSpec("undo_style", N_("Annuler le dernier style"),
             "Restaurer le style (symbologie et étiquettes) d'une couche tel qu'il était avant "
             "la dernière modification faite par l'assistant.",
             _schema({"layer": _LAYER}, ["layer"]), VIEW),
]

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


def tool_definitions(allow_edit=True):
    """Définitions neutres des outils pour ``LLMClient.chat_turn``."""
    return [t.definition() for t in TOOLS if allow_edit or t.category != EDIT]


def tool_label(name):
    tool = TOOLS_BY_NAME.get(name)
    return tr(tool.label) if tool else name


def describe_call(call):
    """Libellé court d'un appel d'outil, pour l'interface."""
    args = call.arguments or {}
    label = tool_label(call.name)
    target = args.get("algorithm_id") or args.get("layer") or args.get("query") or ""
    if target:
        label += f" ({clean_text(target, 60)})"
    return label


def call_risks(call):
    """Points d'attention d'un appel (affichés dans la demande de confirmation)."""
    risks = []
    if call.name == "run_algorithm":
        for key, value in _file_outputs(call.arguments or {}):
            risks.append(tr("écriture d'un fichier ({key} = {value})").format(
                key=key, value=clean_text(value, 120)))
    return risks


def needs_confirmation(call, confirm_edits=True):
    """L'appel doit-il être confirmé par l'utilisateur ?"""
    tool = TOOLS_BY_NAME.get(call.name)
    if tool is None or tool.category != EDIT:
        return False
    return confirm_edits or bool(call_risks(call))


def _file_outputs(arguments):
    """Paramètres de traitement qui semblent désigner un fichier de sortie."""
    params = arguments.get("parameters")
    if not isinstance(params, dict):
        return []
    found = []
    for key, value in params.items():
        if not isinstance(value, str) or not re.search(r"OUTPUT", str(key), re.IGNORECASE):
            continue
        if value.strip() and not value.startswith(TEMPORARY_OUTPUTS):
            found.append((key, value))
    return found


# ---------------------------------------------------------------------------
# Aides QGIS (compatibles QGIS 3.x et 4.x)
# ---------------------------------------------------------------------------

def to_python(value, max_length=200):
    """Convertir une valeur QGIS/Qt en valeur JSON (NULL -> None)."""
    if value is None:
        return None
    with contextlib.suppress(Exception):
        if hasattr(value, "isNull") and value.isNull():
            return None
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= max_length else value[:max_length - 1] + "…"
    for method in ("toString",):
        if hasattr(value, method) and type(value).__name__.startswith(("QDate", "QTime")):
            try:
                from qgis.PyQt.QtCore import Qt
                return getattr(value, method)(Qt.DateFormat.ISODate)
            except Exception:
                return str(value)
    text = str(value)
    return text if len(text) <= max_length else text[:max_length - 1] + "…"


def _no_geometry_flag():
    from qgis.core import Qgis
    return Qgis.FeatureRequestFlag.NoGeometry


def _request(limit=None, need_geometry=False, filter_expression=None, attributes=None,
             layer=None):
    request = QgsFeatureRequest()
    if filter_expression:
        request.setFilterExpression(filter_expression)
    if limit:
        request.setLimit(int(limit))
    if not need_geometry:
        request.setFlags(_no_geometry_flag())
    if attributes is not None and layer is not None:
        with contextlib.suppress(Exception):
            request.setSubsetOfAttributes(attributes, layer.fields())
    return request


def find_layer(name_or_id, project=None, vector=False):
    """Trouver une couche par identifiant ou par nom (exact, puis sans casse)."""
    project = project or QgsProject.instance()
    if not isinstance(name_or_id, str) or not name_or_id.strip():
        raise ToolError("Le nom de la couche est obligatoire.")
    wanted = name_or_id.strip()
    layers = project.mapLayers()
    layer = layers.get(wanted)
    if layer is None:
        matches = [lyr for lyr in layers.values() if lyr.name() == wanted] or \
                  [lyr for lyr in layers.values() if lyr.name().lower() == wanted.lower()]
        layer = matches[0] if matches else None
    if layer is None:
        names = ", ".join(sorted(clean_text(lyr.name(), 60) for lyr in layers.values())[:40])
        raise ToolError(f"Couche « {clean_text(wanted, 80)} » introuvable. Couches "
                        f"disponibles : {names or 'aucune'}.")
    if vector and not isinstance(layer, QgsVectorLayer):
        raise ToolError(f"La couche « {clean_text(layer.name())} » n'est pas vectorielle.")
    return layer


def _expression_context(layer=None):
    from qgis.core import QgsExpressionContext, QgsExpressionContextUtils
    context = QgsExpressionContext()
    if layer is not None:
        context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    else:
        context.appendScope(QgsExpressionContextUtils.globalScope())
        context.appendScope(QgsExpressionContextUtils.projectScope(QgsProject.instance()))
    return context


def _field_names(layer):
    return [f.name() for f in layer.fields()]


def parse_expression(text, layer=None):
    """
    Analyser une expression QGIS et vérifier les champs qu'elle utilise.

    Returns:
        (QgsExpression, QgsExpressionContext) prêts à évaluer.

    Raises:
        ToolError: erreur de syntaxe ou champ inconnu.
    """
    from qgis.core import QgsExpression
    if not isinstance(text, str) or not text.strip():
        raise ToolError("L'expression est vide.")
    expression = QgsExpression(text)
    if expression.hasParserError():
        raise ToolError("Erreur de syntaxe dans l'expression : "
                        + expression.parserErrorString())
    context = _expression_context(layer)
    if layer is not None:
        known = {name.lower() for name in _field_names(layer)}
        unknown = sorted(c for c in expression.referencedColumns()
                         if c and not c.startswith("#!") and c.lower() not in known)
        if unknown:
            raise ToolError("Champ(s) inconnu(s) : " + ", ".join(unknown)
                            + ". Champs disponibles : "
                            + ", ".join(_field_names(layer)[:80]))
    expression.prepare(context)
    return expression, context


def iter_expression_values(layer, text, max_features=200):
    """Évaluer une expression sur les premières entités d'une couche."""
    expression, context = parse_expression(text, layer)
    request = _request(limit=max_features, need_geometry=expression.needsGeometry())
    for feature in layer.getFeatures(request):
        context.setFeature(feature)
        value = expression.evaluate(context)
        if expression.hasEvalError():
            raise ToolError("Erreur d'évaluation : " + expression.evalErrorString())
        yield to_python(value)


def count_matching(layer, text, max_features=MAX_SCAN_FEATURES):
    """Nombre d'entités pour lesquelles l'expression est vraie (borné)."""
    expression, _context = parse_expression(text, layer)
    request = _request(limit=max_features, need_geometry=expression.needsGeometry(),
                       filter_expression=text)
    return sum(1 for _ in layer.getFeatures(request))


def validate_expression(text, layer=None, sample_size=5, scan=200):
    """
    Vérifier une expression et décrire son résultat.

    Returns:
        Dictionnaire {"valid", "error"?, "sample_values", "evaluated", "null_count",
        "true_count"?, "feature_count"?}.
    """
    result = {"expression": text, "valid": False}
    try:
        if layer is None:
            expression, context = parse_expression(text)
            value = expression.evaluate(context)
            if expression.hasEvalError():
                raise ToolError("Erreur d'évaluation : " + expression.evalErrorString())
            result.update(valid=True, value=to_python(value))
            return result
        values = list(iter_expression_values(layer, text, scan))
    except ToolError as exc:
        result["error"] = str(exc)
        return result
    result.update(
        valid=True,
        evaluated=len(values),
        sample_values=values[:sample_size],
        null_count=sum(1 for v in values if v is None),
    )
    if values and all(v is None or isinstance(v, (bool, int)) for v in values):
        try:
            result["true_count"] = count_matching(layer, text)
            result["feature_count"] = safe_feature_count(layer)
        except Exception as exc:  # noqa: BLE001
            log(f"Comptage impossible pour l'expression : {exc}", "Warning")
    return result


def _field_kind(kind):
    """QgsField d'un type simple, compatible QGIS 3 (QVariant) et 4 (QMetaType)."""
    names = {"string": ("QString", "String"), "integer": ("LongLong", "LongLong"),
             "double": ("Double", "Double"), "boolean": ("Bool", "Bool"),
             "date": ("QDate", "Date")}
    meta_name, variant_name = names.get(kind, names["double"])
    try:
        from qgis.PyQt.QtCore import QMetaType
        return getattr(QMetaType.Type, meta_name)
    except (ImportError, AttributeError):
        from qgis.PyQt.QtCore import QVariant
        return getattr(QVariant, variant_name)


def _make_field(name, kind):
    from qgis.core import QgsField
    try:
        return QgsField(name, _field_kind(kind))
    except TypeError:  # QGIS < 3.38 : types QVariant
        from qgis.PyQt.QtCore import QVariant
        legacy = {"string": QVariant.String, "integer": QVariant.LongLong,
                  "double": QVariant.Double, "boolean": QVariant.Bool,
                  "date": QVariant.Date}
        return QgsField(name, legacy.get(kind, QVariant.Double))


def _processing():
    try:
        from qgis import processing
    except ImportError:
        import processing  # noqa: F401
    return processing


def _strip_html(text, max_length=800):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= max_length else text[:max_length - 1] + "…"


# ---------------------------------------------------------------------------
# Boîte à outils
# ---------------------------------------------------------------------------

class QgisToolbox:
    """Exécute les appels d'outils du modèle (dans le thread principal)."""

    def __init__(self, iface, project=None, style_history=None):
        self.iface = iface
        self._project = project
        self.style_history = STYLE_HISTORY if style_history is None else style_history

    @property
    def project(self):
        return self._project or QgsProject.instance()

    def execute(self, call):
        """Exécuter un appel d'outil et retourner un ToolOutcome."""
        tool = TOOLS_BY_NAME.get(call.name)
        if tool is None:
            return ToolOutcome(f"Outil inconnu : {call.name}. Outils disponibles : "
                               + ", ".join(TOOLS_BY_NAME), True, "outil inconnu")
        if getattr(call, "error", ""):
            return ToolOutcome(call.error, True, "arguments invalides")
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        missing = [key for key in tool.parameters.get("required", [])
                   if arguments.get(key) in (None, "")]
        if missing:
            return ToolOutcome("Argument(s) obligatoire(s) manquant(s) : " + ", ".join(missing),
                               True, "arguments manquants")
        try:
            data = getattr(self, "_tool_" + call.name)(**{
                key: value for key, value in arguments.items()
                if key in tool.parameters.get("properties", {})})
        except (ToolError, StyleSpecError) as exc:
            return ToolOutcome(str(exc), True, str(exc)[:120])
        except Exception as exc:  # noqa: BLE001
            log(f"Erreur de l'outil {call.name} : {exc}", "Warning")
            return ToolOutcome(f"Erreur inattendue : {exc.__class__.__name__}: {exc}", True,
                               "erreur")
        summary = data.pop("_summary", "") if isinstance(data, dict) else ""
        return ToolOutcome(_to_json(data), False, summary)

    # -- Lecture ---------------------------------------------------------------

    def _tool_list_layers(self):
        layers = []
        for layer in self.project.mapLayers().values():
            entry = {"name": clean_text(layer.name(), 120), "id": layer.id(),
                     "type": layer_kind(layer), "crs": crs_label(layer.crs(), False)}
            if isinstance(layer, QgsVectorLayer):
                entry["geometry"] = geometry_category(layer)
                entry["feature_count"] = safe_feature_count(layer)
                with contextlib.suppress(Exception):
                    entry["selected"] = layer.selectedFeatureCount()
            layers.append(entry)
        return {"project_crs": crs_label(self.project.crs()), "layers": layers,
                "_summary": f"{len(layers)} couche(s)"}

    def _tool_describe_layer(self, layer):
        layer = find_layer(layer, self.project)
        info = {"name": clean_text(layer.name(), 120), "id": layer.id(),
                "type": layer_kind(layer), "crs": crs_label(layer.crs()),
                "extent": format_extent(layer.extent())}
        with contextlib.suppress(Exception):
            info["provider"] = layer.providerType()
        if isinstance(layer, QgsVectorLayer):
            info.update(geometry=geometry_category(layer), wkb_type=wkb_type_name(layer),
                        feature_count=safe_feature_count(layer))
            with contextlib.suppress(Exception):
                info["selected"] = layer.selectedFeatureCount()
                info["filter"] = layer.subsetString()
                info["renderer"] = layer.renderer().type() if layer.renderer() else None
            info["fields"] = [{"name": clean_text(f.name(), 120), "type": field_type_name(f)}
                              for f in list(layer.fields())[:300]]
        else:
            for key, getter in (("bands", "bandCount"), ("width", "width"),
                                ("height", "height"), ("pixel_size_x", "rasterUnitsPerPixelX"),
                                ("pixel_size_y", "rasterUnitsPerPixelY")):
                with contextlib.suppress(Exception):
                    info[key] = getattr(layer, getter)()
        info["_summary"] = info["name"]
        return info

    def _tool_get_field_statistics(self, layer, field, filter=None):
        layer = find_layer(layer, self.project, vector=True)
        index = layer.fields().lookupField(field)
        if index < 0:
            raise ToolError(f"Champ « {clean_text(field)} » introuvable. Champs : "
                            + ", ".join(_field_names(layer)[:80]))
        if filter:
            parse_expression(filter, layer)
        request = _request(limit=MAX_SCAN_FEATURES, filter_expression=filter or None)
        values = []
        for feature in layer.getFeatures(request):
            values.append(to_python(feature.attributes()[index]))
        non_null = [v for v in values if v is not None]
        stats = {"layer": clean_text(layer.name()), "field": field, "count": len(values),
                 "null_count": len(values) - len(non_null),
                 "scanned_limit_reached": len(values) >= MAX_SCAN_FEATURES}
        numeric = non_null and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                   for v in non_null)
        if numeric:
            total = float(sum(non_null))
            mean = total / len(non_null)
            variance = sum((v - mean) ** 2 for v in non_null) / len(non_null)
            ordered = sorted(non_null)
            middle = len(ordered) // 2
            median = ordered[middle] if len(ordered) % 2 else \
                (ordered[middle - 1] + ordered[middle]) / 2
            stats.update(type="numérique", min=ordered[0], max=ordered[-1], sum=total,
                         mean=round(mean, 6), median=median,
                         stddev=round(variance ** 0.5, 6),
                         distinct=len(set(non_null)))
        else:
            counter = Counter(str(v) for v in non_null)
            stats.update(type="texte/autre", distinct=len(counter),
                         most_common=[{"value": clean_text(v, 120), "count": c}
                                      for v, c in counter.most_common(15)])
        stats["_summary"] = f"{field} : {len(values)} valeur(s)"
        return stats

    def _tool_get_features(self, layer, filter=None, fields=None, limit=10,
                           with_geometry=False):
        layer = find_layer(layer, self.project, vector=True)
        if filter:
            parse_expression(filter, layer)
        try:
            limit = max(1, min(50, int(limit or 10)))
        except (TypeError, ValueError):
            limit = 10
        names = _field_names(layer)
        if fields:
            unknown = [f for f in fields if f not in names]
            if unknown:
                raise ToolError("Champ(s) inconnu(s) : " + ", ".join(map(str, unknown)))
            wanted = [names.index(f) for f in fields]
        else:
            wanted = list(range(min(len(names), 40)))
        request = _request(limit=limit, need_geometry=bool(with_geometry),
                           filter_expression=filter or None)
        rows = []
        for feature in layer.getFeatures(request):
            attributes = feature.attributes()
            row = {"$id": feature.id()}
            for i in wanted:
                row[clean_text(names[i], 80)] = to_python(attributes[i] if i < len(attributes)
                                                          else None)
            if with_geometry:
                try:
                    wkt = feature.geometry().asWkt(2)
                    row["$geometry"] = wkt if len(wkt) <= 400 else wkt[:399] + "…"
                except Exception:
                    row["$geometry"] = None
            rows.append(row)
        return {"layer": clean_text(layer.name()), "count": len(rows), "features": rows,
                "_summary": f"{len(rows)} entité(s)"}

    def _tool_validate_expression(self, expression, layer=None):
        target = find_layer(layer, self.project, vector=True) if layer else None
        result = validate_expression(expression, target)
        result["_summary"] = "valide" if result["valid"] else "invalide"
        return result

    def _tool_search_algorithms(self, query, limit=20):
        try:
            limit = max(1, min(50, int(limit or 20)))
        except (TypeError, ValueError):
            limit = 20
        words = [w for w in re.split(r"\s+", str(query).lower()) if w]
        found = []
        for alg in QgsApplication.processingRegistry().algorithms():
            entry = _algorithm_entry(alg)
            if entry is None:
                continue
            haystack = " ".join((entry["id"], entry["name"], entry["group"])).lower()
            if all(w in haystack for w in words):
                found.append(entry)
        found.sort(key=lambda a: (not a["id"].startswith("native:"), a["id"]))
        return {"query": query, "results": found[:limit], "total": len(found),
                "_summary": f"{len(found)} algorithme(s)"}

    def _tool_get_algorithm_help(self, algorithm_id):
        alg = QgsApplication.processingRegistry().algorithmById(str(algorithm_id))
        if alg is None:
            raise ToolError(f"Algorithme « {clean_text(algorithm_id)} » introuvable. Utilisez "
                            "search_algorithms pour trouver son identifiant.")
        params = []
        for definition in alg.parameterDefinitions():
            entry = {"name": definition.name(), "description": definition.description(),
                     "type": definition.type(), "optional": _is_optional(definition)}
            default = to_python(definition.defaultValue())
            if default not in (None, ""):
                entry["default"] = default
            if hasattr(definition, "options"):
                with contextlib.suppress(Exception):
                    entry["options"] = {str(i): o for i, o in enumerate(definition.options())}
            params.append(entry)
        outputs = [{"name": o.name(), "type": o.type(), "description": o.description()}
                   for o in alg.outputDefinitions()]
        help_text = ""
        with contextlib.suppress(Exception):
            help_text = _strip_html(alg.shortHelpString())
        return {"id": alg.id(), "name": alg.displayName(), "help": help_text,
                "parameters": params, "outputs": outputs, "_summary": alg.id()}

    # -- Actions sans effet sur les données -----------------------------------------

    def _tool_select_features(self, layer, expression, mode="new"):
        layer = find_layer(layer, self.project, vector=True)
        parse_expression(expression, layer)
        layer.selectByExpression(expression, _select_behavior(mode))
        count = layer.selectedFeatureCount()
        return {"layer": clean_text(layer.name()), "selected": count,
                "_summary": f"{count} entité(s) sélectionnée(s)"}

    def _tool_zoom_to_layer(self, layer, selection_only=False):
        layer = find_layer(layer, self.project)
        canvas = self.iface.mapCanvas()
        if selection_only:
            if not isinstance(layer, QgsVectorLayer) or not layer.selectedFeatureCount():
                raise ToolError("Aucune entité sélectionnée dans cette couche.")
            canvas.zoomToSelected(layer)
        else:
            from qgis.core import QgsCoordinateTransform
            transform = QgsCoordinateTransform(layer.crs(),
                                               canvas.mapSettings().destinationCrs(),
                                               self.project)
            extent = transform.transformBoundingBox(layer.extent())
            extent.scale(1.05)
            canvas.setExtent(extent)
        canvas.refresh()
        return {"layer": clean_text(layer.name()), "zoomed": True, "_summary": "zoom"}

    def _tool_undo_style(self, layer):
        layer = find_layer(layer, self.project, vector=True)
        if not self.style_history.undo(layer):
            raise ToolError("Aucun style à annuler pour cette couche.")
        self._refresh_legend(layer)
        return {"layer": clean_text(layer.name()), "restored": True,
                "_summary": "style restauré"}

    # -- Modifications -------------------------------------------------------------

    def _tool_run_algorithm(self, algorithm_id, parameters, load_results=True):
        registry = QgsApplication.processingRegistry()
        alg = registry.algorithmById(str(algorithm_id))
        if alg is None:
            raise ToolError(f"Algorithme « {clean_text(algorithm_id)} » introuvable. Utilisez "
                            "search_algorithms pour trouver son identifiant.")
        if not isinstance(parameters, dict):
            raise ToolError("« parameters » doit être un objet JSON.")
        params = dict(parameters)
        for output in alg.destinationParameterDefinitions() \
                if hasattr(alg, "destinationParameterDefinitions") else []:
            if params.get(output.name()) in (None, ""):
                params[output.name()] = "TEMPORARY_OUTPUT"
        known = {d.name() for d in alg.parameterDefinitions()}
        unknown = sorted(set(params) - known) if known else []
        if unknown:
            raise ToolError("Paramètre(s) inconnu(s) : " + ", ".join(unknown)
                            + ". Paramètres attendus : " + ", ".join(sorted(known)))
        processing = _processing()
        log(f"Traitement demandé par l'IA : {alg.id()}")
        try:
            if load_results is False:
                results = processing.run(alg.id(), params)
            else:
                results = processing.runAndLoadResults(alg.id(), params)
        except Exception as exc:  # QgsProcessingException...
            raise ToolError(f"Le traitement a échoué : {exc}")
        layers = self.project.mapLayers()
        outputs = {}
        for key, value in (results or {}).items():
            if isinstance(value, str) and value in layers:
                outputs[key] = {"layer": clean_text(layers[value].name(), 120)}
            else:
                outputs[key] = to_python(value, 300)
        with contextlib.suppress(Exception):
            self.iface.mapCanvas().refresh()
        return {"algorithm": alg.id(), "outputs": outputs,
                "_summary": f"{alg.id()} exécuté"}

    def _tool_add_virtual_field(self, layer, name, expression, type="double"):
        layer = find_layer(layer, self.project, vector=True)
        name = str(name).strip()
        if not re.match(r"^[\w ]{1,63}$", name):
            raise ToolError("Nom de champ invalide (lettres, chiffres, espaces et « _ », "
                            "63 caractères au maximum).")
        if layer.fields().lookupField(name) >= 0:
            raise ToolError(f"Un champ « {name} » existe déjà dans la couche.")
        check = validate_expression(expression, layer)
        if not check["valid"]:
            raise ToolError(check["error"])
        index = layer.addExpressionField(expression, _make_field(name, str(type or "double")))
        if index is None or index < 0:
            raise ToolError("QGIS a refusé la création du champ virtuel.")
        return {"layer": clean_text(layer.name()), "field": name,
                "sample_values": check.get("sample_values", []),
                "_summary": f"champ « {name} » ajouté"}

    def _tool_apply_style(self, layer, style):
        layer = find_layer(layer, self.project, vector=True)
        spec = parse_style_spec(style)
        check_style_expressions(spec, layer)
        details = apply_style_spec(layer, spec, self.iface, self.style_history)
        self._refresh_legend(layer)
        return {"layer": clean_text(layer.name()), "applied": details,
                "undo": "undo_style permet de restaurer le style précédent.",
                "_summary": describe_style_spec(spec)}

    def _tool_set_labels(self, layer, expression=None, enabled=True):
        layer = find_layer(layer, self.project, vector=True)
        enabled = enabled is not False
        if enabled:
            check = validate_expression(expression or "", layer)
            if not check["valid"]:
                raise ToolError(check["error"])
        details = apply_labels(layer, expression or "", enabled, self.iface,
                               self.style_history)
        self._refresh_legend(layer)
        return {"layer": clean_text(layer.name()), "result": details, "_summary": details}

    def _refresh_legend(self, layer):
        with contextlib.suppress(Exception):
            self.iface.layerTreeView().refreshLayerSymbology(layer.id())


def _algorithm_entry(alg):
    """Description d'un algorithme, ou None s'il est inutilisable."""
    with contextlib.suppress(Exception):
        provider = alg.provider()
        return {"id": alg.id(), "name": alg.displayName(),
                "provider": provider.name() if provider else "",
                "group": (alg.group() if hasattr(alg, "group") else "") or ""}
    return None


def check_style_expressions(spec, layer):
    """Valider les expressions d'une spécification de style sur la couche."""
    for where, expression in style_expressions(spec):
        check = validate_expression(expression, layer, scan=50)
        if not check["valid"]:
            raise ToolError(f"Expression invalide ({where}) : {check['error']}")


def _is_optional(definition):
    try:
        from qgis.core import Qgis
        return bool(definition.flags() & Qgis.ProcessingParameterFlag.Optional)
    except AttributeError:
        try:
            return bool(definition.flags() & definition.FlagOptional)
        except Exception:
            return False
    except Exception:
        return False


def _select_behavior(mode):
    names = {"new": "SetSelection", "add": "AddToSelection",
             "remove": "RemoveFromSelection", "intersect": "IntersectSelection"}
    name = names.get(str(mode or "new").lower(), "SetSelection")
    try:
        from qgis.core import Qgis
        return getattr(Qgis.SelectBehavior, name)
    except AttributeError:
        return getattr(QgsVectorLayer, name)


def _to_json(data):
    text = json.dumps(data, ensure_ascii=False, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "… [résultat tronqué]"
    return text


def layer_schema_text(layer, sample_values=0, max_fields=150):
    """
    Description textuelle d'une couche vectorielle pour l'assistant d'expressions :
    nom, géométrie, SCR, nombre d'entités, champs et types, et (si ``sample_values``
    > 0) quelques valeurs distinctes des champs.
    """
    lines = [f"Couche : {clean_text(layer.name(), 120)}",
             f"Géométrie : {geometry_category(layer)} ({wkb_type_name(layer)})",
             f"SCR : {crs_label(layer.crs())}",
             f"Entités : {safe_feature_count(layer)}",
             "Champs :"]
    fields = list(layer.fields())[:max_fields]
    for index, field in enumerate(fields):
        line = f"- {clean_text(field.name(), 80)} ({field_type_name(field)})"
        if sample_values > 0:
            with contextlib.suppress(Exception):
                values = [to_python(v, 40) for v in layer.uniqueValues(index, sample_values)]
                values = [clean_text(v, 40) for v in values if v is not None][:sample_values]
                if values:
                    line += " ex. : " + " | ".join(values)
        lines.append(line)
    if len(layer.fields()) > max_fields:
        lines.append(f"- … et {len(layer.fields()) - max_fields} autres champs")
    return "\n".join(lines)
