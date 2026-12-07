"""
Client LLM multi-fournisseurs pour l'Assistant IA QGIS.

Ce module ne dépend que de ``requests`` (pas de QGIS ni de Qt) afin de pouvoir
être testé indépendamment. Il prend en charge :

- les API compatibles OpenAI (OpenAI, Mistral AI, OpenRouter, Ollama, LM Studio,
  points de terminaison personnalisés) ;
- l'API Messages d'Anthropic (Claude) ;
- l'API Gemini de Google.

Fonctionnalités : historique de conversation, invite système, réponses en
streaming (SSE), annulation, nouvelles tentatives sur erreurs transitoires,
listage des modèles disponibles et messages d'erreur explicites en français.
"""

import ipaddress
import json
import re
import time
from urllib.parse import quote, urlsplit
from dataclasses import dataclass, field, replace

import requests

from .security import redact_secrets


# ---------------------------------------------------------------------------
# Fournisseurs
# ---------------------------------------------------------------------------

#: Préréglages de fournisseurs. ``api`` indique le format d'API utilisé.
PROVIDERS = {
    "openai": {
        "label": "OpenAI",
        "api": "openai",
        "url": "https://api.openai.com/v1",
        "needs_key": True,
        "models": ["gpt-5", "gpt-5-mini", "gpt-4.1", "gpt-4o-mini"],
        "key_url": "https://platform.openai.com/api-keys",
    },
    "mistral": {
        "label": "Mistral AI",
        "api": "openai",
        "url": "https://api.mistral.ai/v1",
        "needs_key": True,
        "models": ["mistral-large-latest", "mistral-medium-latest",
                   "mistral-small-latest", "codestral-latest"],
        "key_url": "https://console.mistral.ai/",
    },
    "anthropic": {
        "label": "Anthropic (Claude)",
        "api": "anthropic",
        "url": "https://api.anthropic.com/v1",
        "needs_key": True,
        "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
        "key_url": "https://console.anthropic.com/",
    },
    "google": {
        "label": "Google (Gemini)",
        "api": "google",
        "url": "https://generativelanguage.googleapis.com/v1beta",
        "needs_key": True,
        "models": ["gemini-2.5-pro", "gemini-2.5-flash"],
        "key_url": "https://aistudio.google.com/apikey",
    },
    "openrouter": {
        "label": "OpenRouter",
        "api": "openai",
        "url": "https://openrouter.ai/api/v1",
        "needs_key": True,
        "models": [],
        "key_url": "https://openrouter.ai/keys",
    },
    "ollama": {
        "label": "Ollama (local)",
        "api": "openai",
        "url": "http://localhost:11434/v1",
        "needs_key": False,
        "models": ["llama3.1", "qwen2.5", "mistral"],
        "key_url": "",
    },
    "lmstudio": {
        "label": "LM Studio (local)",
        "api": "openai",
        "url": "http://localhost:1234/v1",
        "needs_key": False,
        "models": [],
        "key_url": "",
    },
    "custom": {
        "label": "Personnalisé (compatible OpenAI)",
        "api": "openai",
        "url": "",
        "needs_key": False,
        "models": [],
        "key_url": "",
    },
}

ANTHROPIC_VERSION = "2023-06-01"

#: Taille maximale d'une réponse (protège la mémoire contre un serveur défaillant)
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
#: Taille maximale lue pour un message d'erreur
MAX_ERROR_BYTES = 256 * 1024

# Codes HTTP pour lesquels une nouvelle tentative a du sens
RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def detect_provider(api_url, model_id=""):
    """
    Deviner le fournisseur à partir de l'URL de l'API et du modèle.

    Utilisé pour les paramètres enregistrés par les anciennes versions du plugin,
    qui ne mémorisaient pas le fournisseur.
    """
    url = (api_url or "").lower()
    model = (model_id or "").lower()
    if "anthropic.com" in url:
        return "anthropic"
    if "generativelanguage.googleapis.com" in url:
        return "google"
    if "mistral.ai" in url:
        return "mistral"
    if "openrouter.ai" in url:
        return "openrouter"
    if "api.openai.com" in url:
        return "openai"
    if ":11434" in url:
        return "ollama"
    if ":1234" in url:
        return "lmstudio"
    if not url:
        if model.startswith("claude"):
            return "anthropic"
        if model.startswith("gemini"):
            return "google"
        if "mistral" in model:
            return "mistral"
        return "openai"
    return "custom"


def is_local_url(api_url):
    """
    Indiquer si l'URL désigne la machine locale ou un réseau privé.

    Sont considérés comme locaux : ``localhost``, les adresses de bouclage, les
    adresses privées ou de lien local (IPv4/IPv6) et les noms en ``.local``.
    """
    try:
        host = (urlsplit((api_url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


def is_insecure_url(api_url):
    """Indiquer si l'URL utilise HTTP non chiffré vers un serveur non local."""
    scheme = urlsplit((api_url or "").strip()).scheme.lower()
    return scheme == "http" and not is_local_url(api_url)


def api_style(provider):
    """Retourner le format d'API (openai, anthropic, google) d'un fournisseur."""
    return PROVIDERS.get(provider, PROVIDERS["custom"])["api"]


# ---------------------------------------------------------------------------
# Configuration et erreurs
# ---------------------------------------------------------------------------

@dataclass
class LLMConfig:
    """Paramètres d'appel d'un modèle de langage."""

    provider: str = "openai"
    api_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-5-mini"
    temperature: float = 0.7
    max_tokens: int = 4096
    timeout: int = 120
    max_retries: int = 2
    system_prompt: str = ""
    # Paramètres d'appel ajustés automatiquement lorsque l'API les refuse
    omit_temperature: bool = False
    use_max_completion_tokens: bool = False
    extra_headers: dict = field(default_factory=dict)

    @property
    def api(self):
        return api_style(self.provider)

    @property
    def base_url(self):
        return (self.api_url or "").strip().rstrip("/")


class LLMError(Exception):
    """Erreur lors d'un appel au modèle, avec un message lisible par l'utilisateur."""

    def __init__(self, message, status=None, details=""):
        super().__init__(message)
        self.status = status
        self.details = details


class LLMCancelled(Exception):
    """La requête a été annulée par l'utilisateur."""


# ---------------------------------------------------------------------------
# Préparation des messages et des requêtes
# ---------------------------------------------------------------------------

def normalize_messages(messages):
    """
    Nettoyer un historique de messages pour les API strictes.

    - ne garde que les rôles « user » et « assistant » avec un contenu non vide ;
    - fusionne les messages consécutifs du même rôle ;
    - supprime les messages « assistant » en tête (la conversation doit
      commencer par l'utilisateur pour Anthropic et Gemini).
    """
    result = []
    for message in messages or []:
        role = message.get("role")
        content = (message.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if result and result[-1]["role"] == role:
            result[-1]["content"] += "\n\n" + content
        else:
            result.append({"role": role, "content": content})
    while result and result[0]["role"] != "user":
        result.pop(0)
    return result


def _is_reasoning_openai_model(model):
    """Les modèles de raisonnement OpenAI (o1, o3, o4, gpt-5...) refusent la température."""
    return bool(re.match(r"^(o\d|gpt-5)", (model or "").lower()))


def build_request(config, messages, stream=False):
    """
    Construire la requête HTTP pour le fournisseur configuré.

    Args:
        config: LLMConfig.
        messages: Liste de dictionnaires {"role", "content"}.
        stream: Demander une réponse en streaming.

    Returns:
        Dictionnaire {"url", "headers", "json", "params"}.
    """
    msgs = normalize_messages(messages)
    if not msgs:
        raise LLMError("Aucun message à envoyer.")

    base = config.base_url
    headers = {"Content-Type": "application/json"}
    headers.update(config.extra_headers or {})
    params = {}

    if config.api == "anthropic":
        url = f"{base}/messages"
        headers["anthropic-version"] = ANTHROPIC_VERSION
        if config.api_key:
            headers["x-api-key"] = config.api_key
        payload = {
            "model": config.model,
            "max_tokens": int(config.max_tokens),
            "messages": msgs,
        }
        if config.system_prompt:
            payload["system"] = config.system_prompt
        # Les modèles Claude récents refusent les paramètres d'échantillonnage :
        # la température n'est donc envoyée que si elle n'a pas été désactivée.
        if not config.omit_temperature and config.temperature is not None \
                and _anthropic_accepts_temperature(config.model):
            payload["temperature"] = float(config.temperature)
        if stream:
            payload["stream"] = True

    elif config.api == "google":
        action = "streamGenerateContent" if stream else "generateContent"
        model = config.model
        if model.startswith("models/"):
            model = model[len("models/"):]
        url = f"{base}/models/{quote(model, safe='-._~')}:{action}"
        if stream:
            params["alt"] = "sse"
        if config.api_key:
            headers["x-goog-api-key"] = config.api_key
        generation = {"maxOutputTokens": int(config.max_tokens)}
        if not config.omit_temperature and config.temperature is not None:
            generation["temperature"] = float(config.temperature)
        payload = {
            "contents": [
                {
                    "role": "model" if m["role"] == "assistant" else "user",
                    "parts": [{"text": m["content"]}],
                }
                for m in msgs
            ],
            "generationConfig": generation,
        }
        if config.system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": config.system_prompt}]}

    else:  # Format compatible OpenAI
        url = f"{base}/chat/completions"
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        chat_messages = []
        if config.system_prompt:
            chat_messages.append({"role": "system", "content": config.system_prompt})
        chat_messages.extend(msgs)
        payload = {"model": config.model, "messages": chat_messages}

        use_completion_tokens = config.use_max_completion_tokens or config.provider == "openai"
        payload["max_completion_tokens" if use_completion_tokens else "max_tokens"] = \
            int(config.max_tokens)

        omit_temp = config.omit_temperature or (
            config.provider == "openai" and _is_reasoning_openai_model(config.model)
        )
        if not omit_temp and config.temperature is not None:
            payload["temperature"] = float(config.temperature)
        if stream:
            payload["stream"] = True

    return {"url": url, "headers": headers, "json": payload, "params": params}


def _anthropic_accepts_temperature(model):
    """Seuls les anciens modèles Claude (3.x et 4.x avant 4.6) acceptent la température."""
    model = (model or "").lower()
    if model.startswith(("claude-2", "claude-3", "claude-instant")):
        return True
    match = re.match(r"^claude-(?:opus|sonnet|haiku)-(\d+)(?:-(\d+))?", model)
    if not match:
        return False
    major = int(match.group(1))
    minor = match.group(2)
    if major < 4:
        return True
    if major == 4:
        # « claude-sonnet-4-20250514 » : le second nombre est une date (Claude 4.0)
        return minor is None or len(minor) >= 8 or int(minor) < 6
    return False


# ---------------------------------------------------------------------------
# Analyse des réponses
# ---------------------------------------------------------------------------

def extract_text(api, data):
    """
    Extraire le texte d'une réponse complète (non streamée).

    Raises:
        LLMError: si la réponse ne contient pas de texte exploitable.
    """
    if not isinstance(data, dict):
        raise LLMError("Réponse inattendue de l'API.", details=str(data)[:500])

    if api == "anthropic":
        texts = [
            block.get("text", "")
            for block in data.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        text = "".join(texts).strip()
        stop_reason = data.get("stop_reason")
        if stop_reason == "refusal" and not text:
            details = data.get("stop_details") or {}
            explanation = details.get("explanation") if isinstance(details, dict) else ""
            raise LLMError("Le modèle a refusé de répondre à cette demande."
                           + (f" ({explanation})" if explanation else ""))
        if stop_reason == "max_tokens":
            text += "\n\n_[Réponse tronquée : limite de tokens atteinte.]_"
        if not text.strip():
            raise LLMError("La réponse du modèle est vide.", details=json.dumps(data)[:500])
        return text

    if api == "google":
        feedback = data.get("promptFeedback") or {}
        candidates = data.get("candidates") or []
        if not candidates:
            reason = feedback.get("blockReason")
            if reason:
                raise LLMError(f"La demande a été bloquée par Gemini ({reason}).")
            raise LLMError("La réponse du modèle est vide.", details=json.dumps(data)[:500])
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        if candidate.get("finishReason") == "MAX_TOKENS":
            text += "\n\n_[Réponse tronquée : limite de tokens atteinte.]_"
        if not text.strip():
            reason = candidate.get("finishReason", "")
            raise LLMError(f"La réponse du modèle est vide ({reason}).".replace(" ()", ""))
        return text

    # Format OpenAI
    choices = data.get("choices") or []
    if not choices:
        raise LLMError("La réponse du modèle est vide.", details=json.dumps(data)[:500])
    choice = choices[0]
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, list):  # Certains fournisseurs renvoient des blocs
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    text = (content or "").strip()
    if not text and message.get("refusal"):
        raise LLMError(f"Le modèle a refusé de répondre : {message['refusal']}")
    if choice.get("finish_reason") == "length":
        text += "\n\n_[Réponse tronquée : limite de tokens atteinte.]_"
    if not text.strip():
        raise LLMError("La réponse du modèle est vide.")
    return text


def iter_sse_data(lines):
    """
    Itérer sur les charges utiles ``data:`` d'un flux Server-Sent Events.

    Args:
        lines: itérable de lignes (str ou bytes).

    Yields:
        Chaîne JSON (ou "[DONE]") de chaque événement.
    """
    buffer = []
    for raw in lines:
        if raw is None:
            continue
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        line = line.rstrip("\r\n")
        if not line:
            if buffer:
                yield "\n".join(buffer)
                buffer = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            buffer.append(line[5:].lstrip(" "))
        elif line.lstrip().startswith("{") and not buffer:
            # Flux NDJSON (une charge JSON par ligne, sans préfixe « data: »)
            yield line.strip()
    if buffer:
        yield "\n".join(buffer)


def iter_stream_text(api, lines):
    """
    Extraire les fragments de texte d'une réponse streamée.

    Yields:
        Fragments de texte dans l'ordre de réception.

    Raises:
        LLMError: si le flux signale une erreur ou un refus.
    """
    for data in iter_sse_data(lines):
        if data.strip() == "[DONE]":
            return
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue

        if "error" in event and event.get("type") in (None, "error"):
            raise LLMError(_error_text(event) or "Erreur pendant le streaming.")

        if api == "anthropic":
            event_type = event.get("type")
            if event_type == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta":
                    yield delta.get("text", "")
            elif event_type == "message_delta":
                stop = (event.get("delta") or {}).get("stop_reason")
                if stop == "max_tokens":
                    yield "\n\n_[Réponse tronquée : limite de tokens atteinte.]_"
                elif stop == "refusal":
                    yield "\n\n_[Le modèle a refusé de poursuivre cette réponse.]_"
            elif event_type == "message_stop":
                return

        elif api == "google":
            for candidate in event.get("candidates") or []:
                parts = (candidate.get("content") or {}).get("parts") or []
                for part in parts:
                    if part.get("text") and not part.get("thought"):
                        yield part["text"]
                if candidate.get("finishReason") == "MAX_TOKENS":
                    yield "\n\n_[Réponse tronquée : limite de tokens atteinte.]_"

        else:
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content:
                    yield content
                if choice.get("finish_reason") == "length":
                    yield "\n\n_[Réponse tronquée : limite de tokens atteinte.]_"


def _error_text(data):
    """Extraire le message d'erreur d'un corps JSON d'erreur."""
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        return ""
    error = data.get("error", data)
    if isinstance(error, dict):
        return str(error.get("message") or error.get("detail") or "")
    if isinstance(error, str):
        return error
    detail = data.get("detail") or data.get("message")
    return str(detail) if detail else ""


class _ResponseTooLarge(Exception):
    """La réponse dépasse la taille maximale autorisée."""


def _iter_limited(response, max_bytes):
    """Itérer sur le corps de la réponse en refusant de dépasser ``max_bytes``."""
    total = 0
    for chunk in response.iter_content(chunk_size=8192):
        if not chunk:
            continue
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        total += len(chunk)
        if total > max_bytes:
            raise _ResponseTooLarge()
        yield chunk


def _read_limited(response, max_bytes):
    return b"".join(_iter_limited(response, max_bytes))


def _iter_lines_limited(response, max_bytes):
    """Découper le corps en lignes, avec la même limite de taille totale."""
    pending = b""
    for chunk in _iter_limited(response, max_bytes):
        pending += chunk
        *lines, pending = pending.split(b"\n")
        yield from lines
    if pending:
        yield pending


def describe_http_error(response, secrets=()):
    """
    Construire une LLMError lisible à partir d'une réponse HTTP en erreur.

    Les secrets éventuellement renvoyés par le serveur sont masqués.
    """
    status = response.status_code
    try:
        text = _read_limited(response, MAX_ERROR_BYTES).decode("utf-8", errors="replace")
    except _ResponseTooLarge:
        text = ""
    try:
        detail = _error_text(json.loads(text))
    except ValueError:
        detail = text.strip()[:300]
    detail = redact_secrets(detail, secrets)

    hints = {
        400: "Requête refusée par l'API",
        401: "Clé API invalide ou manquante",
        403: "Accès refusé (vérifiez les droits de votre clé API)",
        404: "Point de terminaison ou modèle introuvable (vérifiez l'URL et le nom du modèle)",
        408: "Délai dépassé côté serveur",
        413: "Requête trop volumineuse (réduisez l'historique ou le contexte)",
        429: "Limite de débit ou quota atteint, réessayez plus tard",
        500: "Erreur interne du fournisseur",
        502: "Passerelle du fournisseur indisponible",
        503: "Service du fournisseur temporairement indisponible",
        529: "Fournisseur surchargé, réessayez plus tard",
    }
    message = hints.get(status, f"Erreur HTTP {status}")
    if detail:
        message = f"{message} : {detail}"
    return LLMError(f"{message} (HTTP {status})", status=status, details=detail)


def _adjust_for_rejected_parameter(config, error):
    """
    Adapter la configuration lorsqu'une API refuse un paramètre (erreur 400).

    Returns:
        Une nouvelle LLMConfig à réessayer, ou None si rien n'est adaptable.
    """
    if error.status != 400:
        return None
    text = (error.details or str(error)).lower()
    if "temperature" in text and not config.omit_temperature:
        return replace(config, omit_temperature=True)
    if "max_tokens" in text and "max_completion_tokens" in text \
            and not config.use_max_completion_tokens and config.api == "openai":
        return replace(config, use_max_completion_tokens=True)
    return None


def check_transport(config):
    """Refuser d'envoyer une clé API en clair (HTTP) vers un serveur non local."""
    if config.api_key and is_insecure_url(config.base_url):
        raise LLMError(
            "Par sécurité, la clé API n'est pas envoyée en clair (http://) à un serveur "
            "distant. Utilisez une URL en https://.")


def _redirect_error(response):
    """Erreur pour une redirection HTTP (jamais suivie, pour ne pas divulguer la clé)."""
    location = (getattr(response, "headers", None) or {}).get("Location", "")
    return LLMError(
        f"L'API a répondu par une redirection (HTTP {response.status_code}) vers "
        f"« {location or '?'} ». Par sécurité, les redirections ne sont pas suivies : "
        "corrigez l'URL de l'API dans les paramètres.",
        status=response.status_code)


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class LLMClient:
    """Client HTTP pour converser avec un modèle de langage."""

    def __init__(self, config, session=None):
        self.config = config
        self.session = session or requests.Session()

    def check_config(self):
        """Vérifier que la configuration est utilisable."""
        cfg = self.config
        if not cfg.base_url:
            raise LLMError("L'URL de l'API n'est pas configurée. "
                           "Ouvrez les paramètres de l'Assistant IA.")
        if not cfg.model:
            raise LLMError("Aucun modèle n'est sélectionné. "
                           "Ouvrez les paramètres de l'Assistant IA.")
        needs_key = PROVIDERS.get(cfg.provider, PROVIDERS["custom"])["needs_key"]
        if needs_key and not cfg.api_key:
            raise LLMError("La clé API n'est pas configurée. "
                           "Ouvrez les paramètres de l'Assistant IA.")
        check_transport(cfg)

    def chat(self, messages, stream=False, on_delta=None, should_cancel=None):
        """
        Envoyer la conversation et retourner la réponse complète.

        Args:
            messages: Historique [{"role": "user"|"assistant", "content": str}].
            stream: Utiliser le streaming si True.
            on_delta: Fonction appelée avec chaque fragment de texte (streaming).
            should_cancel: Fonction sans argument retournant True pour annuler.

        Returns:
            Le texte de la réponse.

        Raises:
            LLMError, LLMCancelled
        """
        self.check_config()
        should_cancel = should_cancel or (lambda: False)
        config = self.config
        attempt = 0
        while True:
            if should_cancel():
                raise LLMCancelled()
            try:
                return self._chat_once(config, messages, stream, on_delta, should_cancel)
            except LLMError as error:
                # Chaque ajustement active un indicateur : pas de boucle infinie possible
                adjusted = _adjust_for_rejected_parameter(config, error)
                if adjusted is not None:
                    config = adjusted
                    self.config = adjusted
                    continue
                retryable = error.status in RETRYABLE_STATUS or error.status == -1
                if not retryable or attempt >= config.max_retries:
                    raise
                attempt += 1
                delay = min(2 ** (attempt - 1), 8)
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    if should_cancel():
                        raise LLMCancelled()
                    time.sleep(0.1)

    def _chat_once(self, config, messages, stream, on_delta, should_cancel):
        request = build_request(config, messages, stream=stream)
        try:
            response = self.session.post(
                request["url"],
                headers=request["headers"],
                json=request["json"],
                params=request["params"] or None,
                timeout=(min(15, config.timeout), config.timeout),
                stream=stream,
                # Les en-têtes x-api-key / x-goog-api-key seraient renvoyés à
                # l'hôte cible d'une redirection : on ne suit jamais.
                allow_redirects=False,
            )
        except requests.exceptions.Timeout:
            raise LLMError(
                f"Délai d'attente dépassé ({config.timeout} s). Augmentez le délai "
                "dans les paramètres ou réessayez.", status=-1)
        except requests.exceptions.SSLError as exc:
            raise LLMError("Erreur SSL lors de la connexion à l'API : "
                           + redact_secrets(exc, (config.api_key,)))
        except requests.exceptions.ConnectionError as exc:
            raise LLMError(
                f"Impossible de joindre {config.base_url}. Vérifiez l'URL, votre "
                f"connexion Internet ou le serveur local. ({exc.__class__.__name__})",
                status=-1)
        except requests.exceptions.RequestException as exc:
            raise LLMError("La requête a échoué : " + redact_secrets(exc, (config.api_key,)))

        secrets = (config.api_key,)
        with response:
            if 300 <= response.status_code < 400:
                raise _redirect_error(response)
            if response.status_code >= 400:
                raise describe_http_error(response, secrets)

            if not stream:
                try:
                    raw = _read_limited(response, MAX_RESPONSE_BYTES)
                except _ResponseTooLarge:
                    raise LLMError("La réponse de l'API dépasse la taille maximale autorisée "
                                   f"({MAX_RESPONSE_BYTES // (1024 * 1024)} Mo).")
                except requests.exceptions.RequestException as exc:
                    raise LLMError("La lecture de la réponse a échoué : "
                                   + redact_secrets(exc, secrets), status=-1)
                text = raw.decode("utf-8", errors="replace")
                try:
                    data = json.loads(text)
                except ValueError:
                    raise LLMError("Réponse JSON invalide de l'API.",
                                   details=redact_secrets(text[:500], secrets))
                return extract_text(config.api, data)

            chunks = []
            try:
                for piece in iter_stream_text(
                        config.api, _iter_lines_limited(response, MAX_RESPONSE_BYTES)):
                    if should_cancel():
                        raise LLMCancelled()
                    if piece:
                        chunks.append(piece)
                        if on_delta:
                            on_delta(piece)
            except _ResponseTooLarge:
                if not chunks:
                    raise LLMError("La réponse de l'API dépasse la taille maximale autorisée.")
                chunks.append("\n\n_[Réponse tronquée : taille maximale atteinte.]_")
            except requests.exceptions.RequestException as exc:
                if not chunks:
                    raise LLMError("Le flux de réponse a été interrompu : "
                                   + redact_secrets(exc, secrets), status=-1)
                chunks.append("\n\n_[Flux interrompu : réponse incomplète.]_")
            text = "".join(chunks).strip()
            if not text:
                raise LLMError("La réponse du modèle est vide.")
            return text

    def list_models(self):
        """
        Lister les modèles proposés par le fournisseur.

        Returns:
            Liste triée d'identifiants de modèles.
        """
        cfg = self.config
        if not cfg.base_url:
            raise LLMError("L'URL de l'API n'est pas configurée.")
        check_transport(cfg)
        headers = dict(cfg.extra_headers or {})
        params = {}
        if cfg.api == "anthropic":
            headers["anthropic-version"] = ANTHROPIC_VERSION
            if cfg.api_key:
                headers["x-api-key"] = cfg.api_key
            params["limit"] = 1000
        elif cfg.api == "google":
            if cfg.api_key:
                headers["x-goog-api-key"] = cfg.api_key
            params["pageSize"] = 1000
        elif cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"

        try:
            response = self.session.get(f"{cfg.base_url}/models", headers=headers,
                                        params=params, timeout=min(30, cfg.timeout),
                                        allow_redirects=False)
        except requests.exceptions.RequestException as exc:
            raise LLMError("Impossible de récupérer la liste des modèles : "
                           + redact_secrets(exc, (cfg.api_key,)))
        with response:
            if 300 <= response.status_code < 400:
                raise _redirect_error(response)
            if response.status_code >= 400:
                raise describe_http_error(response, (cfg.api_key,))
            try:
                data = json.loads(_read_limited(response, MAX_RESPONSE_BYTES)
                                  .decode("utf-8", errors="replace"))
            except _ResponseTooLarge:
                raise LLMError("La liste des modèles dépasse la taille maximale autorisée.")
            except ValueError:
                raise LLMError("Réponse JSON invalide lors du listage des modèles.")
        return parse_model_list(cfg.api, data)


def parse_model_list(api, data):
    """Extraire les identifiants de modèles d'une réponse « /models »."""
    models = []
    if api == "google":
        for item in (data or {}).get("models") or []:
            methods = item.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            name = item.get("name", "")
            if name.startswith("models/"):
                name = name[len("models/"):]
            if name:
                models.append(name)
    else:
        items = data.get("data") if isinstance(data, dict) else data
        if isinstance(data, dict) and items is None:
            items = data.get("models")  # Format natif d'Ollama
        for item in items or []:
            if isinstance(item, dict):
                name = item.get("id") or item.get("name") or item.get("model")
            else:
                name = str(item)
            if name:
                models.append(name)
    return sorted(set(models))
