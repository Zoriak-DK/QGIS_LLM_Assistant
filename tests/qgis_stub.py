"""
Module ``qgis`` factice pour exécuter les tests sans QGIS.

``qgis.PyQt`` est redirigé vers PyQt6 et ``qgis.core`` fournit des doublures
minimales des classes utilisées par le plugin. Ce module n'est installé que si
le vrai module ``qgis`` est absent.
"""

import enum
import sys
import types


def install():
    """Installer le module ``qgis`` factice dans ``sys.modules``."""
    if "qgis" in sys.modules:
        return

    from PyQt6 import QtCore, QtGui, QtWidgets

    qgis = types.ModuleType("qgis")
    qgis.__path__ = []
    qgis.IS_STUB = True
    pyqt = types.ModuleType("qgis.PyQt")
    pyqt.__path__ = []
    pyqt.QtCore = QtCore
    pyqt.QtGui = QtGui
    pyqt.QtWidgets = QtWidgets
    qgis.PyQt = pyqt

    core = types.ModuleType("qgis.core")
    _populate_core(core)
    qgis.core = core

    processing = types.ModuleType("qgis.processing")
    processing.run = lambda alg_id, params, **kwargs: {"OUTPUT": f"{alg_id}-result"}
    qgis.processing = processing

    sys.modules.update({
        "qgis": qgis,
        "qgis.PyQt": pyqt,
        "qgis.PyQt.QtCore": QtCore,
        "qgis.PyQt.QtGui": QtGui,
        "qgis.PyQt.QtWidgets": QtWidgets,
        "qgis.core": core,
        "qgis.processing": processing,
    })


def _populate_core(core):
    class MessageLevel(enum.Enum):
        Info = 0
        Warning = 1
        Critical = 2
        Success = 3

    class Qgis:
        QGIS_VERSION = "4.2.0-Stub"
        QGIS_VERSION_INT = 40200
    Qgis.MessageLevel = MessageLevel

    class QgsMessageLog:
        messages = []

        @staticmethod
        def logMessage(message, tag="", level=None):
            QgsMessageLog.messages.append((tag, message, level))

    class QgsRectangle:
        def __init__(self, xmin=0.0, ymin=0.0, xmax=0.0, ymax=0.0):
            if isinstance(xmin, QgsRectangle):
                xmin, ymin, xmax, ymax = xmin._coords
            self._coords = (xmin, ymin, xmax, ymax)

        def xMinimum(self):
            return self._coords[0]

        def yMinimum(self):
            return self._coords[1]

        def xMaximum(self):
            return self._coords[2]

        def yMaximum(self):
            return self._coords[3]

        def width(self):
            return self._coords[2] - self._coords[0]

        def height(self):
            return self._coords[3] - self._coords[1]

        def area(self):
            return self.width() * self.height()

        def isEmpty(self):
            return self.width() <= 0 or self.height() <= 0

        def intersects(self, other):
            a, b = self._coords, other._coords
            return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]

        def contains_xy(self, x, y):
            a = self._coords
            return a[0] <= x <= a[2] and a[1] <= y <= a[3]

        def asWktPolygon(self):
            x0, y0, x1, y1 = self._coords
            return (f"POLYGON(({x0} {y0}, {x1} {y0}, {x1} {y1}, {x0} {y1}, {x0} {y0}))")

        def combineExtentWith(self, other):
            a, b = self._coords, other._coords
            self._coords = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))

    class QgsCoordinateReferenceSystem:
        def __init__(self, authid="EPSG:2154", description="RGF93 v1 / Lambert-93"):
            self._authid = authid
            self._description = description

        def isValid(self):
            return bool(self._authid)

        def authid(self):
            return self._authid

        def description(self):
            return self._description

        def __eq__(self, other):
            return isinstance(other, QgsCoordinateReferenceSystem) and \
                self._authid == other._authid

        def __hash__(self):
            return hash(self._authid)

    class QgsWkbTypes:
        @staticmethod
        def displayString(wkb_type):
            return str(wkb_type)

        @staticmethod
        def geometryDisplayString(geometry_type):
            return str(geometry_type)

    class QgsField:
        def __init__(self, name, type_name="String"):
            self._name = name
            self._type_name = type_name

        def name(self):
            return self._name

        def friendlyTypeString(self):
            return self._type_name

        def typeName(self):
            return self._type_name

        def length(self):
            return 0

        def precision(self):
            return 0

    class QgsFields(list):
        def count(self):
            return len(self)

    class QgsMapLayer:
        _counter = 0

        def __init__(self, name="layer", crs=None, extent=None):
            QgsMapLayer._counter += 1
            self._id = f"{name}_{QgsMapLayer._counter}"
            self._name = name
            self._crs = crs or QgsCoordinateReferenceSystem()
            self._extent = extent or QgsRectangle(0, 0, 10, 10)

        def id(self):
            return self._id

        def name(self):
            return self._name

        def crs(self):
            return self._crs

        def extent(self):
            return self._extent

        def isValid(self):
            return True

        def source(self):
            return f"/data/{self._name}"

        def publicSource(self):
            return self.source()

        def providerType(self):
            return "ogr"

    class QgsVectorLayer(QgsMapLayer):
        def __init__(self, name="vector", geometry="Polygon", wkb="MultiPolygon",
                     fields=None, features=None, crs=None, extent=None):
            if "?" in name:  # Couche mémoire « Point?crs=... »
                name = "memory"
            super().__init__(name, crs, extent)
            self._geometry = geometry
            self._wkb = wkb
            self._fields = QgsFields(QgsField(f, t) for f, t in (fields or []))
            self._features = features or []
            self._selected = 0

        def geometryType(self):
            return self._geometry

        def wkbType(self):
            return self._wkb

        def fields(self):
            return self._fields

        def featureCount(self):
            return len(self._features)

        def selectedFeatureCount(self):
            return self._selected

        def getFeatures(self, request=None):
            features = self._features
            rect = getattr(request, "rect", None)
            if rect is not None:  # Entités ponctuelles : clé « _xy »
                features = [f for f in features
                            if "_xy" not in f or rect.contains_xy(*f["_xy"])]
            limit = getattr(request, "limit", None)
            return iter(features[:limit] if limit else features)

    class QgsRasterLayer(QgsMapLayer):
        def bandCount(self):
            return 3

        def width(self):
            return 100

        def height(self):
            return 50

        def rasterUnitsPerPixelX(self):
            return 1.0

        def rasterUnitsPerPixelY(self):
            return 1.0

    class QgsFeatureRequest:
        NoGeometry = 1

        def __init__(self):
            self.limit = None
            self.rect = None
            self.attributes = None

        def setLimit(self, limit):
            self.limit = limit

        def setFilterRect(self, rect):
            self.rect = rect

        def setSubsetOfAttributes(self, names, fields=None):
            self.attributes = list(names)

        def setFlags(self, flags):
            pass

    class _LayerNode:
        def __init__(self, layer):
            self._layer = layer

        def layer(self):
            return self._layer

        def isVisible(self):
            return True

    class _LayerTreeRoot:
        def __init__(self, project):
            self._project = project

        def findLayers(self):
            return [_LayerNode(layer) for layer in self._project._layers]

        def findLayer(self, layer_id):
            for layer in self._project._layers:
                if layer.id() == layer_id:
                    return _LayerNode(layer)
            return None

    class QgsProject:
        _instance = None

        def __init__(self):
            self._layers = []
            self._crs = QgsCoordinateReferenceSystem()
            self._file = ""

        @classmethod
        def instance(cls):
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

        def mapLayers(self):
            return {layer.id(): layer for layer in self._layers}

        def mapLayersByName(self, name):
            return [layer for layer in self._layers if layer.name() == name]

        def addMapLayer(self, layer):
            self._layers.append(layer)
            return layer

        def removeAllMapLayers(self):
            self._layers = []

        def crs(self):
            return self._crs

        def fileName(self):
            return self._file

        def baseName(self):
            return self._file.rsplit("/", 1)[-1].split(".")[0] if self._file else ""

        def layerTreeRoot(self):
            return _LayerTreeRoot(self)

    class _Algorithm:
        def __init__(self, alg_id, name, provider):
            self._id, self._name, self._provider = alg_id, name, provider

        def id(self):
            return self._id

        def displayName(self):
            return self._name

        def provider(self):
            return self._provider

        def group(self):
            return ""

    class _Provider:
        def __init__(self, name):
            self._name = name

        def name(self):
            return self._name

        def isActive(self):
            return True

    class _Registry:
        def __init__(self):
            native = _Provider("QGIS (natif c++)")
            self._algorithms = [
                _Algorithm("native:buffer", "Tampon", native),
                _Algorithm("native:clip", "Découper", native),
            ]

        def algorithms(self):
            return list(self._algorithms)

        def providers(self):
            return [self._algorithms[0].provider()]

        def algorithmById(self, alg_id):
            return next((a for a in self._algorithms if a.id() == alg_id), None)

    class QgsAuthMethodConfig:
        def __init__(self, method="", version=0):
            self._method = method
            self._id = ""
            self._name = ""
            self._config = {}

        def id(self):
            return self._id

        def setId(self, value):
            self._id = value

        def method(self):
            return self._method

        def setName(self, name):
            self._name = name

        def setConfig(self, key, value):
            self._config[key] = value

        def config(self, key, default=""):
            return self._config.get(key, default)

    class FakeAuthManager:
        """Base d'authentification en mémoire (``refuse`` simule un mot de passe refusé)."""

        def __init__(self):
            self.reset()

        def reset(self):
            self.configs = {}
            self.refuse = False
            self.disabled = False
            self.lazy = False          # Simule l'initialisation à la demande (QGIS 3.40+)
            self.initialized = False
            self._counter = 0

        def ensureInitialized(self):
            self.initialized = True
            return True

        def isDisabled(self):
            return self.disabled

        def configIds(self):
            if self.lazy and not self.initialized:
                return []
            return list(self.configs)

        def storeAuthenticationConfig(self, config, overwrite=False):
            if self.refuse:
                return False
            self._counter += 1
            config.setId(f"auth{self._counter:03d}")
            self.configs[config.id()] = dict(config._config)
            return True

        def updateAuthenticationConfig(self, config):
            if self.refuse or config.id() not in self.configs:
                return False
            self.configs[config.id()] = dict(config._config)
            return True

        def loadAuthenticationConfig(self, authcfg, config, full=False):
            if self.refuse or authcfg not in self.configs:
                return False
            config.setId(authcfg)
            for key, value in self.configs[authcfg].items():
                config.setConfig(key, value)
            return True

        def removeAuthenticationConfig(self, authcfg):
            return self.configs.pop(authcfg, None) is not None

    class QgsApplication:
        _registry = None
        _auth_manager = FakeAuthManager()

        @classmethod
        def authManager(cls):
            return cls._auth_manager

        @classmethod
        def processingRegistry(cls):
            if cls._registry is None:
                cls._registry = _Registry()
            return cls._registry

    class QgsProcessingContext:
        def setProject(self, project):
            self.project = project

    class QgsProcessingFeedback:
        pass

    for obj in (Qgis, QgsMessageLog, QgsRectangle, QgsCoordinateReferenceSystem, QgsWkbTypes,
                QgsField, QgsFields, QgsMapLayer, QgsVectorLayer, QgsRasterLayer,
                QgsFeatureRequest, QgsProject, QgsApplication, QgsProcessingContext,
                QgsProcessingFeedback, QgsAuthMethodConfig):
        setattr(core, obj.__name__, obj)
