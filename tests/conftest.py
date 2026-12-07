"""
Configuration de pytest.

Si QGIS n'est pas disponible (intégration continue, poste de développement), un
module ``qgis`` factice basé sur PyQt6 est installé pour tester le plugin.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import qgis.core  # noqa: F401
    REAL_QGIS = True
except ImportError:
    REAL_QGIS = False
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import qgis_stub
    qgis_stub.install()

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Rediriger le dossier personnel pour ne pas toucher aux vraies conversations."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def auth_manager():
    """Base d'authentification factice, remise à zéro pour chaque test."""
    try:
        from qgis.core import QgsApplication
        manager = QgsApplication.authManager()
    except Exception:  # noqa: BLE001
        yield None
        return
    if hasattr(manager, "reset"):
        manager.reset()
    yield manager


class FakeSettings:
    """Doublure de QSettings stockant les valeurs en mémoire."""

    def __init__(self, values=None):
        self.values = dict(values or {})

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value

    def remove(self, key):
        self.values.pop(key, None)

    def sync(self):
        pass


@pytest.fixture
def fake_settings():
    return FakeSettings()


@pytest.fixture(scope="session")
def qapp():
    """Application Qt partagée (mode hors écran)."""
    from qgis.PyQt.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
