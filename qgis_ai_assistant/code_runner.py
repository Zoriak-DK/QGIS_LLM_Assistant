"""
Extraction et exécution du code Python proposé par l'IA.

Les fonctions d'extraction et d'analyse sont indépendantes de QGIS. L'exécution
se fait dans le thread principal (obligatoire pour PyQGIS) avec un espace de
noms fourni par l'appelant, et capture la sortie standard et les erreurs.
"""

import contextlib
import io
import re
import time
import traceback
from dataclasses import dataclass

CODE_BLOCK_RE = re.compile(r"```[ \t]*([\w+-]*)[^\n]*\n(.*?)```", re.DOTALL)

PYTHON_LANGUAGES = {"python", "py", "python3", "pyqgis"}

#: Motifs signalés à l'utilisateur avant exécution : (expression régulière, explication)
RISKY_PATTERNS = [
    (r"\bos\.(remove|unlink|rmdir|removedirs)\b|\bshutil\.rmtree\b|\.unlink\(",
     "suppression de fichiers"),
    (r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b", "exécution de commandes système"),
    (r"\bdeleteFeatures?\b|\btruncate\(|\bdeleteAttributes?\b",
     "suppression d'entités ou de champs"),
    (r"\bremoveMapLayers?\b|\bproject\.clear\(|QgsProject\.instance\(\)\.clear\(",
     "retrait de couches du projet"),
    (r"\bcommitChanges\b|\bchangeAttributeValues?\b|\bchangeGeometry\b",
     "modification de données sources"),
    (r"open\([^)]*['\"][wa]b?\+?['\"]", "écriture de fichiers"),
    (r"\bexec\(|\beval\(|__import__", "exécution de code dynamique"),
    (r"\brequests\.|\burllib\b|\bsocket\b", "accès réseau"),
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
            lines.append(f"✅ **Code exécuté avec succès** ({self.duration:.2f} s)")
        else:
            lines.append(f"❌ **L'exécution a échoué** ({self.duration:.2f} s)")
        output = _truncate(self.output.strip(), max_chars)
        if output:
            lines.append("**Sortie :**\n```text\n" + output + "\n```")
        elif self.success:
            lines.append("_Aucune sortie (utilisez `print()` pour afficher des résultats)._")
        if self.error:
            lines.append("**Erreur :**\n```text\n" + _truncate(self.error.strip(), max_chars)
                         + "\n```")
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
    """Retourner la liste des opérations potentiellement dangereuses détectées."""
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
        return f"Erreur de syntaxe ligne {exc.lineno} : {exc.msg}"


def execute_code(code, namespace=None):
    """
    Exécuter du code Python en capturant sa sortie.

    Args:
        code: Code source.
        namespace: Dictionnaire des variables globales mises à disposition.

    Returns:
        ExecutionResult.
    """
    globals_ns = {"__name__": "__assistant_ia__", "__builtins__": __builtins__}
    globals_ns.update(namespace or {})
    stdout = io.StringIO()
    start = time.perf_counter()
    try:
        compiled = compile(code, "<assistant-ia>", "exec")
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stdout):
            exec(compiled, globals_ns)  # noqa: S102 - exécution confirmée par l'utilisateur
        return ExecutionResult(True, stdout.getvalue(), "", time.perf_counter() - start)
    except SyntaxError as exc:
        error = f"SyntaxError ligne {exc.lineno} : {exc.msg}\n{(exc.text or '').rstrip()}"
        return ExecutionResult(False, stdout.getvalue(), error, time.perf_counter() - start)
    except BaseException as exc:  # noqa: BLE001 - y compris SystemExit
        return ExecutionResult(False, stdout.getvalue(), _format_traceback(exc, code),
                               time.perf_counter() - start)


def _format_traceback(exc, code=""):
    """Formater la trace en ne gardant que les lignes du code exécuté."""
    frames = traceback.extract_tb(exc.__traceback__)
    user_frames = [f for f in frames if f.filename == "<assistant-ia>"]
    source_lines = (code or "").splitlines()
    lines = ["Traceback (lignes du code exécuté) :"]
    for frame in user_frames or frames[-3:]:
        lines.append(f"  ligne {frame.lineno}, dans {frame.name}")
        if frame.filename == "<assistant-ia>" and 0 < (frame.lineno or 0) <= len(source_lines):
            lines.append("    " + source_lines[frame.lineno - 1].strip())
    lines.append(f"{type(exc).__name__}: {exc}")
    return "\n".join(lines)
