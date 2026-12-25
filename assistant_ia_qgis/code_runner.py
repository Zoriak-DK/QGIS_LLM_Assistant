"""
Extraction et exécution du code Python proposé par l'IA.

Les fonctions d'extraction et d'analyse sont indépendantes de QGIS. L'exécution
se fait dans le thread principal (obligatoire pour PyQGIS) avec un espace de
noms fourni par l'appelant, et capture la sortie standard et les erreurs.
"""

import ast
import contextlib
import io
import re
import threading
import time
import traceback
from dataclasses import dataclass

from .i18n import N_, tr

CODE_BLOCK_RE = re.compile(r"```[ \t]*([\w+-]*)[^\n]*\n(.*?)```", re.DOTALL)

PYTHON_LANGUAGES = {"python", "py", "python3", "pyqgis"}

# -- Détection des opérations sensibles -----------------------------------------
#
# La détection analyse l'arbre syntaxique du code (imports, noms, attributs, appels).
# Elle est INDICATIVE : du code volontairement obscurci peut lui échapper. Elle sert
# à attirer l'attention de l'utilisateur, pas à garantir l'innocuité du code.

FILES = N_("accès ou modification de fichiers")
COMMANDS = N_("exécution de commandes système")
NETWORK = N_("accès réseau")
DYNAMIC = N_("exécution de code dynamique")
INTROSPECTION = N_("accès dynamique aux attributs ou aux mécanismes internes de Python")
NATIVE = N_("appel de code natif")
SERIALIZATION = N_("désérialisation de données (pickle, marshal...)")
OBFUSCATION = N_("décodage de données (possible dissimulation de code)")
INTERPRETER = N_("accès à l'interpréteur Python (module sys)")
DATA_DELETE = N_("suppression d'entités ou de champs")
DATA_CHANGE = N_("modification de données sources")
LAYERS = N_("retrait de couches ou vidage du projet")
FILE_WRITE = N_("écriture de fichiers")
FILE_READ = N_("lecture de fichiers (le contenu affiché sera transmis à l'IA)")
PROJECT_WRITE = N_("enregistrement du projet")
ENVIRONMENT = N_("modification de l'environnement ou des paramètres")

#: Modules dont l'import est signalé (le premier composant du nom suffit)
RISKY_MODULES = {
    "os": FILES, "shutil": FILES, "pathlib": FILES, "glob": FILES, "tempfile": FILES,
    "io": FILES, "fileinput": FILES, "zipfile": FILES, "tarfile": FILES,
    "subprocess": COMMANDS, "pty": COMMANDS, "multiprocessing": COMMANDS,
    "socket": NETWORK, "ssl": NETWORK, "urllib": NETWORK, "urllib3": NETWORK,
    "http": NETWORK, "requests": NETWORK, "ftplib": NETWORK, "smtplib": NETWORK,
    "poplib": NETWORK, "imaplib": NETWORK, "telnetlib": NETWORK, "xmlrpc": NETWORK,
    "webbrowser": NETWORK, "asyncio": NETWORK,
    "importlib": DYNAMIC, "runpy": DYNAMIC, "code": DYNAMIC, "codeop": DYNAMIC,
    "builtins": DYNAMIC, "types": DYNAMIC,
    "ctypes": NATIVE, "cffi": NATIVE,
    "pickle": SERIALIZATION, "marshal": SERIALIZATION, "shelve": SERIALIZATION,
    "dill": SERIALIZATION,
    "base64": OBFUSCATION, "codecs": OBFUSCATION, "zlib": OBFUSCATION,
    "binascii": OBFUSCATION, "bz2": OBFUSCATION, "lzma": OBFUSCATION,
    "sys": INTERPRETER, "inspect": INTROSPECTION, "gc": INTROSPECTION,
    "winreg": ENVIRONMENT,
}

#: Noms (fonctions intégrées, classes Qt/QGIS) signalés lorsqu'ils sont utilisés
RISKY_NAMES = {
    "exec": DYNAMIC, "eval": DYNAMIC, "compile": DYNAMIC, "__import__": DYNAMIC,
    "breakpoint": DYNAMIC,
    "getattr": INTROSPECTION, "setattr": INTROSPECTION, "delattr": INTROSPECTION,
    "globals": INTROSPECTION, "locals": INTROSPECTION, "vars": INTROSPECTION,
    "QProcess": COMMANDS, "QLibrary": NATIVE, "QPluginLoader": NATIVE,
    "QDesktopServices": COMMANDS,
    "QNetworkAccessManager": NETWORK, "QNetworkRequest": NETWORK,
    "QgsNetworkAccessManager": NETWORK, "QgsBlockingNetworkRequest": NETWORK,
    "QgsFileDownloader": NETWORK, "QtNetwork": NETWORK,
    "QFile": FILES, "QDir": FILES, "QSaveFile": FILES, "QTemporaryFile": FILES,
    "QSettings": ENVIRONMENT, "QgsSettings": ENVIRONMENT,
    "QgsVectorFileWriter": FILE_WRITE, "QgsRasterFileWriter": FILE_WRITE,
}

#: Attributs (méthodes) signalés quel que soit l'objet
RISKY_ATTRIBUTES = {
    "system": COMMANDS, "popen": COMMANDS, "startDetached": COMMANDS,
    "spawnl": COMMANDS, "spawnv": COMMANDS, "execv": COMMANDS, "execve": COMMANDS,
    "unlink": FILES, "rmtree": FILES, "rmdir": FILES, "removedirs": FILES,
    "write_text": FILE_WRITE, "write_bytes": FILE_WRITE,
    "writeAsVectorFormat": FILE_WRITE, "writeAsVectorFormatV2": FILE_WRITE,
    "writeAsVectorFormatV3": FILE_WRITE,
    "deleteFeature": DATA_DELETE, "deleteFeatures": DATA_DELETE,
    "deleteAttribute": DATA_DELETE, "deleteAttributes": DATA_DELETE,
    "truncate": DATA_DELETE, "deleteSelectedFeatures": DATA_DELETE,
    "commitChanges": DATA_CHANGE, "changeAttributeValue": DATA_CHANGE,
    "changeAttributeValues": DATA_CHANGE, "changeGeometry": DATA_CHANGE,
    "changeGeometryValues": DATA_CHANGE, "changeFeatures": DATA_CHANGE,
    "addAttributes": DATA_CHANGE, "renameAttributes": DATA_CHANGE,
    "removeMapLayer": LAYERS, "removeMapLayers": LAYERS, "removeAllMapLayers": LAYERS,
    "environ": ENVIRONMENT, "putenv": ENVIRONMENT,
}

#: Attributs « magiques » permettant de contourner les restrictions habituelles
DUNDER_ATTRIBUTES = {
    "__subclasses__", "__globals__", "__builtins__", "__code__", "__closure__",
    "__mro__", "__bases__", "__base__", "__class__", "__dict__", "__loader__",
    "__spec__", "__import__", "__getattribute__", "__reduce__", "__reduce_ex__",
}

#: Motifs de secours (code syntaxiquement invalide) : (expression régulière, explication)
RISKY_PATTERNS = [
    (r"\bos\.(remove|unlink|rmdir|removedirs)\b|\bshutil\.rmtree\b|\.unlink\(",
     FILES),
    (r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b|\bQProcess\b", COMMANDS),
    (r"\bdeleteFeatures?\b|\btruncate\(|\bdeleteAttributes?\b", DATA_DELETE),
    (r"\bremoveMapLayers?\b|\bproject\.clear\(|QgsProject\.instance\(\)\.clear\(",
     LAYERS),
    (r"\bcommitChanges\b|\bchangeAttributeValues?\b|\bchangeGeometry\b", DATA_CHANGE),
    (r"open\([^)]*['\"][wax]b?\+?['\"]", FILE_WRITE),
    (r"\bexec\(|\beval\(|__import__|\bimportlib\b|\bgetattr\(", DYNAMIC),
    (r"\brequests\.|\burllib\b|\bsocket\b|NetworkAccessManager", NETWORK),
]


@dataclass
class CodeBlock:
    """Bloc de code extrait d'une réponse Markdown."""

    language: str
    code: str

    @property
    def is_python(self):
        return self.language.lower() in PYTHON_LANGUAGES


@dataclass
class ExecutionResult:
    """Résultat de l'exécution d'un code."""

    success: bool
    output: str
    error: str
    duration: float

    def to_markdown(self, max_chars=4000):
        """Présenter le résultat en Markdown pour l'historique de conversation."""
        lines = []
        if self.success:
            lines.append("✅ **" + tr("Code exécuté avec succès") + f"** ({self.duration:.2f} s)")
        else:
            lines.append("❌ **" + tr("L'exécution a échoué") + f"** ({self.duration:.2f} s)")
        output = _truncate(self.output.strip(), max_chars)
        if output:
            lines.append("**" + tr("Sortie :") + "**\n```text\n" + output + "\n```")
        elif self.success:
            lines.append("_" + tr("Aucune sortie (utilisez `print()` pour afficher des "
                                  "résultats).") + "_")
        if self.error:
            lines.append("**" + tr("Erreur :") + "**\n```text\n"
                         + _truncate(self.error.strip(), max_chars) + "\n```")
        return "\n\n".join(lines)


def _truncate(text, max_chars):
    if len(text) <= max_chars:
        return text
    half = max_chars // 2
    return text[:half] + "\n[...] (sortie tronquée) [...]\n" + text[-half:]


def extract_code_blocks(markdown):
    """Extraire tous les blocs de code délimités par ``` d'un texte Markdown."""
    blocks = []
    for match in CODE_BLOCK_RE.finditer(markdown or ""):
        language = (match.group(1) or "").strip().lower()
        code = match.group(2).rstrip()
        if code.strip():
            blocks.append(CodeBlock(language, code))
    return blocks


def extract_python_blocks(markdown):
    """Extraire uniquement les blocs de code Python."""
    return [block for block in extract_code_blocks(markdown) if block.is_python]


def find_risky_operations(code):
    """
    Retourner la liste (sans doublons) des opérations potentiellement dangereuses.

    L'analyse porte sur l'arbre syntaxique du code ; elle est indicative et ne
    remplace pas une relecture.
    """
    try:
        tree = ast.parse(code or "")
    except (SyntaxError, ValueError):
        return _find_risky_operations_regex(code)

    found = []

    def add(description):
        if description not in found:
            found.append(description)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check_module(alias.name, add)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            _check_module(module, add)
            for alias in node.names:
                if alias.name in RISKY_NAMES:
                    add(RISKY_NAMES[alias.name])
                if module.endswith("QtNetwork"):
                    add(NETWORK)
        elif isinstance(node, ast.Name):
            if node.id in RISKY_NAMES:
                add(RISKY_NAMES[node.id])
        elif isinstance(node, ast.Attribute):
            if node.attr in RISKY_ATTRIBUTES:
                add(RISKY_ATTRIBUTES[node.attr])
            elif node.attr in RISKY_NAMES:
                add(RISKY_NAMES[node.attr])
            elif node.attr in DUNDER_ATTRIBUTES:
                add(INTROSPECTION)
            elif node.attr == "clear" and _is_project_expression(node.value):
                add(LAYERS)
            elif node.attr in ("write", "writeToFile") and _is_project_expression(node.value):
                add(PROJECT_WRITE)
        elif isinstance(node, ast.Call):
            mode = _open_call_mode(node)
            if mode == "write":
                add(FILE_WRITE)
            elif mode == "read":
                add(FILE_READ)
    return found


def _check_module(name, add):
    parts = (name or "").split(".")
    if parts and parts[0] in RISKY_MODULES:
        add(RISKY_MODULES[parts[0]])
    if any(part == "QtNetwork" for part in parts):
        add(NETWORK)


def _is_project_expression(node):
    """``project`` ou ``QgsProject.instance()``."""
    if isinstance(node, ast.Name):
        return node.id == "project"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return (node.func.attr == "instance" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "QgsProject")
    return False


def _open_call_mode(call):
    """
    Pour un appel à ``open(...)``, retourner "write" ou "read" ; sinon None.

    Un mode calculé (non constant) est considéré comme une écriture.
    """
    func = call.func
    if isinstance(func, ast.Name):
        is_open = func.id == "open"
    else:
        is_open = (isinstance(func, ast.Attribute) and func.attr == "open"
                   and isinstance(func.value, ast.Name)
                   and func.value.id in ("io", "codecs", "os"))
    if not is_open:
        return None
    mode = call.args[1] if len(call.args) > 1 else None
    for keyword in call.keywords:
        if keyword.arg in ("mode", "flags"):
            mode = keyword.value
    if mode is None:
        return "read"
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return "write" if any(flag in mode.value for flag in "wax+") else "read"
    return "write"


def _find_risky_operations_regex(code):
    found = []
    for pattern, description in RISKY_PATTERNS:
        if re.search(pattern, code or "") and description not in found:
            found.append(description)
    return found


def check_syntax(code):
    """Retourner None si le code est syntaxiquement valide, sinon un message d'erreur."""
    try:
        compile(code, "<assistant-ia>", "exec")
        return None
    except SyntaxError as exc:
        return tr("Erreur de syntaxe ligne {line} : {message}").format(line=exc.lineno,
                                                                       message=exc.msg)


class ExecutionTimeout(BaseException):
    """Levée dans le code exécuté lorsque le délai maximal est dépassé."""


class _Watchdog:
    """
    Interrompt le thread courant après ``timeout`` secondes.

    L'exception ``ExecutionTimeout`` est injectée dans le thread qui exécute le code
    (``PyThreadState_SetAsyncExc``) : elle interrompt les boucles Python infinies, mais
    pas un appel bloquant en code natif, interrompu seulement au retour en Python.
    """

    def __init__(self, timeout):
        self.timeout = timeout
        self.thread_id = threading.get_ident()
        self.lock = threading.Lock()
        self.done = False
        self.fired = False
        self.timer = threading.Timer(timeout, self._fire)
        self.timer.daemon = True

    @staticmethod
    def available():
        try:
            import ctypes
            return hasattr(ctypes, "pythonapi")
        except ImportError:  # pragma: no cover
            return False

    def _set_async_exc(self, exception):
        import ctypes
        return ctypes.pythonapi.PyThreadState_SetAsyncExc(
            ctypes.c_ulong(self.thread_id),
            ctypes.py_object(exception) if exception is not None else ctypes.c_void_p(0))

    def _fire(self):
        with self.lock:
            if not self.done:
                self.fired = True
                self._set_async_exc(ExecutionTimeout)

    def start(self):
        self.timer.start()

    def stop(self):
        self.timer.cancel()
        with self.lock:
            self.done = True
            if self.fired:
                self._set_async_exc(None)  # Retirer une exception pas encore levée


def execute_code(code, namespace=None, timeout=None):
    """
    Exécuter du code Python en capturant sa sortie.

    Args:
        code: Code source.
        namespace: Dictionnaire des variables globales mises à disposition.
        timeout: Délai maximal en secondes (None ou 0 : illimité).

    Returns:
        ExecutionResult.
    """
    globals_ns = {"__name__": "__assistant_ia__", "__builtins__": __builtins__}
    globals_ns.update(namespace or {})
    stdout = io.StringIO()
    start = time.perf_counter()
    watchdog = _Watchdog(timeout) if timeout and _Watchdog.available() else None
    try:
        compiled = compile(code, "<assistant-ia>", "exec")
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stdout):
            if watchdog is not None:
                watchdog.start()
            try:
                # Exécution volontaire du code proposé par l'IA, uniquement après
                # confirmation explicite de l'utilisateur (opérations sensibles signalées)
                exec(compiled, globals_ns)  # noqa: S102  # nosec B102
            finally:
                if watchdog is not None:
                    watchdog.stop()
        return ExecutionResult(True, stdout.getvalue(), "", time.perf_counter() - start)
    except SyntaxError as exc:
        error = f"SyntaxError ligne {exc.lineno} : {exc.msg}\n{(exc.text or '').rstrip()}"
        return ExecutionResult(False, stdout.getvalue(), error, time.perf_counter() - start)
    except ExecutionTimeout:
        return ExecutionResult(
            False, stdout.getvalue(),
            tr("Exécution interrompue : délai maximal de {} s dépassé (modifiable dans les "
               "paramètres, onglet « Contexte et code »).").format(timeout),
            time.perf_counter() - start)
    except BaseException as exc:  # noqa: BLE001 - y compris SystemExit
        return ExecutionResult(False, stdout.getvalue(), _format_traceback(exc, code),
                               time.perf_counter() - start)


def _format_traceback(exc, code=""):
    """Formater la trace en ne gardant que les lignes du code exécuté."""
    frames = traceback.extract_tb(exc.__traceback__)
    user_frames = [f for f in frames if f.filename == "<assistant-ia>"]
    source_lines = (code or "").splitlines()
    lines = [tr("Traceback (lignes du code exécuté) :")]
    for frame in user_frames or frames[-3:]:
        lines.append("  " + tr("ligne {line}, dans {name}").format(line=frame.lineno,
                                                                   name=frame.name))
        if frame.filename == "<assistant-ia>" and 0 < (frame.lineno or 0) <= len(source_lines):
            lines.append("    " + source_lines[frame.lineno - 1].strip())
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines)
