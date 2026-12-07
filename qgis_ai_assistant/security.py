"""
Fonctions de sécurité partagées (sans dépendance à QGIS ni à Qt).

- ``redact_secrets`` masque les clés API, jetons et mots de passe dans un texte
  avant de le journaliser ou de l'afficher.
"""

import re

MASK = "***"

#: Motifs de secrets reconnus : (expression régulière, remplacement)
_SECRET_PATTERNS = [
    # Clés OpenAI (sk-...), Anthropic (sk-ant-...), OpenRouter (sk-or-...)
    (re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9_\-]{7,}"), "sk-" + MASK),
    # Clés Google (AIza...)
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), "AIza" + MASK),
    # Jetons GitHub, Hugging Face, Slack...
    (re.compile(r"\b(?:gh[pousr]_|github_pat_|hf_|xox[abposr]-)[A-Za-z0-9_\-]{10,}"), MASK),
    # En-tête Authorization: Bearer <jeton>
    (re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/\-]{8,}=*"), r"\1" + MASK),
    # Clé dans une URL (?key=... ou &key=...)
    (re.compile(r"([?&](?:key|api_key|apikey|token|access_token)=)[^&#\s]+", re.IGNORECASE),
     r"\1" + MASK),
    # paramètre=valeur ou "paramètre": "valeur" pour les noms sensibles
    (re.compile(r"(?i)(\b(?:api[_-]?key|x-api-key|x-goog-api-key|access[_-]?token|token|"
                r"password|passwd|pwd|secret|authorization)\b[\"']?\s*[:=]\s*[\"']?)"
                r"[^\s\"',;&]{4,}"), r"\1" + MASK),
]


def redact_secrets(text, secrets=()):
    """
    Masquer les secrets présents dans ``text``.

    Args:
        text: Texte à nettoyer (toute valeur est convertie en chaîne).
        secrets: Valeurs exactes à masquer en plus des motifs connus (par exemple
            la clé API configurée).

    Returns:
        Le texte avec les secrets remplacés par « *** ».
    """
    result = "" if text is None else str(text)
    for secret in secrets or ():
        secret = (secret or "").strip()
        if len(secret) >= 4:
            result = result.replace(secret, MASK)
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result
