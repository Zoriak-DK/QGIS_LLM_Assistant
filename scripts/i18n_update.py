#!/usr/bin/env python3
"""
Mettre à jour les traductions de l'interface.

1. Extrait les textes à traduire du code du plugin :
   - ``self.tr("…")`` dans les classes (contexte : nom de la classe, ou celui
     de leur méthode ``tr`` lorsqu'elle le fixe) ;
   - ``tr("…")``, ``tr_text("…")`` et ``N_("…")`` (contexte commun ``AssistantIA``) ;
   - ``QCoreApplication.translate("Contexte", "…")``.
2. Met à jour ``assistant_ia_qgis/i18n/qgis_ai_assistant_<langue>.ts`` en gardant
   les traductions existantes (les nouveaux textes sont marqués « unfinished »).
3. Compile le fichier ``.qm`` avec ``lrelease`` s'il est disponible.

Utilisation : python scripts/i18n_update.py [--lang en] [--check]
``--check`` échoue si un texte n'est pas traduit ou si les espaces réservés
(``{}``, ``{nom}``) diffèrent entre le texte et sa traduction.
"""

import argparse
import ast
import os
import re
import shutil
import subprocess  # nosec B404 - lrelease, arguments fixes
import sys
import xml.etree.ElementTree as ET  # nosec B405 - fichiers .ts du dépôt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "assistant_ia_qgis")
I18N = os.path.join(SRC, "i18n")
COMMON = "AssistantIA"
PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left), _literal(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _class_contexts(tree):
    contexts = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            context = node.name
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "tr":
                    for sub in ast.walk(item):
                        if isinstance(sub, ast.Call) and \
                                getattr(sub.func, "attr", "") == "translate":
                            context = _literal(sub.args[0]) or context
            contexts[node.name] = context
    return contexts


def extract():
    """Retourner {(contexte, texte): [(fichier, ligne), ...]} dans l'ordre du code."""
    found = {}
    for name in sorted(os.listdir(SRC)):
        if not name.endswith(".py") or name == "i18n.py":
            continue
        path = os.path.join(SRC, name)
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        contexts = _class_contexts(tree)

        def visit(node, cls, in_tr, name=name, contexts=contexts):
            for child in ast.iter_child_nodes(node):
                child_cls, child_in_tr = cls, in_tr
                if isinstance(child, ast.ClassDef):
                    child_cls = child.name
                if isinstance(child, ast.FunctionDef) and child.name == "tr":
                    child_in_tr = True
                if isinstance(child, ast.Call) and child.args and not in_tr:
                    func, context, arg = child.func, None, child.args[0]
                    if isinstance(func, ast.Attribute) and func.attr == "tr" and \
                            isinstance(func.value, ast.Name) and func.value.id == "self":
                        context = contexts.get(cls)
                    elif isinstance(func, ast.Name) and func.id in ("tr", "tr_text", "N_"):
                        context = COMMON
                    elif isinstance(func, ast.Attribute) and func.attr == "translate" \
                            and len(child.args) > 1:
                        context, arg = _literal(child.args[0]), child.args[1]
                    text = _literal(arg) if context else None
                    if text is not None:
                        found.setdefault((context, text), []).append((name, child.lineno))
                visit(child, child_cls, child_in_tr)

        visit(tree, None, False)
    return found


def read_ts(path):
    """Traductions existantes : {(contexte, texte): traduction}."""
    if not os.path.exists(path):
        return {}
    translations = {}
    # Fichier du dépôt, pas une donnée externe
    for context in ET.parse(path).getroot().iter("context"):  # noqa: S314  # nosec B314
        context_name = context.findtext("name")
        for message in context.iter("message"):
            translation = message.find("translation")
            if translation is not None and translation.text and \
                    translation.get("type") not in ("unfinished", "obsolete", "vanished"):
                translations[(context_name, message.findtext("source"))] = translation.text
    return translations


def write_ts(path, lang, strings, translations):
    root = ET.Element("TS", version="2.1", language=lang, sourcelanguage="fr_FR")
    by_context = {}
    for (context, text), locations in strings.items():
        by_context.setdefault(context, []).append((text, locations))
    missing = []
    for context in sorted(by_context):
        node = ET.SubElement(root, "context")
        ET.SubElement(node, "name").text = context
        for text, locations in by_context[context]:
            message = ET.SubElement(node, "message")
            for filename, line in locations:
                ET.SubElement(message, "location", filename=f"../{filename}", line=str(line))
            ET.SubElement(message, "source").text = text
            translation = translations.get((context, text))
            if translation is None:  # Même texte traduit dans un autre contexte
                translation = next((v for (c, t), v in translations.items() if t == text), None)
            element = ET.SubElement(message, "translation")
            if translation is None:
                element.set("type", "unfinished")
                missing.append((context, text))
            else:
                element.text = translation
    ET.indent(root)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n')
        handle.write(ET.tostring(root, encoding="unicode"))
        handle.write("\n")
    return missing


def check_placeholders(strings, translations):
    errors = []
    for key in strings:
        translation = translations.get(key)
        if translation is not None and \
                sorted(PLACEHOLDER_RE.findall(key[1])) != sorted(PLACEHOLDER_RE.findall(translation)):
            errors.append(key)
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--lang", default="en")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    os.makedirs(I18N, exist_ok=True)
    ts_path = os.path.join(I18N, f"qgis_ai_assistant_{args.lang}.ts")
    strings = extract()
    translations = read_ts(ts_path)
    missing = write_ts(ts_path, args.lang, strings, translations)
    translations = read_ts(ts_path)
    bad = check_placeholders(strings, translations)
    print(f"{len(strings)} textes, {len(missing)} non traduits, "
          f"{len(bad)} espaces réservés incohérents -> {os.path.relpath(ts_path, ROOT)}")
    for context, text in missing:
        print(f"  non traduit [{context}] {text[:80]!r}")
    for context, text in bad:
        print(f"  espaces réservés [{context}] {text[:80]!r}")

    lrelease = shutil.which("lrelease") or shutil.which("lrelease-qt6") or \
        shutil.which("pyside6-lrelease")
    if lrelease:
        subprocess.run([lrelease, "-silent", ts_path], check=True)  # noqa: S603  # nosec B603
    else:
        print("lrelease introuvable : le fichier .qm n'a pas été recompilé.")
    if args.check and (missing or bad):
        sys.exit(1)


if __name__ == "__main__":
    main()
