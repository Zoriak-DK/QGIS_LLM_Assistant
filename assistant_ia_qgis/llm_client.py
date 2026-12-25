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

from .i18n import N_, tr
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
        "label": N_("Ollama (local)"),
        "api": "openai",
        "url": "http://localhost:11434/v1",
        "needs_key": False,
        "models": ["llama3.1", "qwen2.5", "mistral"],
        "key_url": "",
    },
    "lmstudio": {
        "label": N_("LM Studio (local)"),
        "api": "openai",
        "url": "http://localhost:1234/v1",
        "needs_key": False,
        "models": [],
        "key_url": "",
    },
    "custom": {
        "label": N_("Personnalisé (compatible OpenAI)"),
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

    def __init__(self, message, status=None, details="", config_error=False):
        super().__init__(message)
        self.status = status
        self.details = details
        #: Erreur corrigible dans les paramètres (URL, modèle, clé, serveur injoignable)
        self.config_error = config_error or status in (401, 403, 404)


class LLMCancelled(Exception):
    """La requête a été annulée par l'utilisateur."""


#: Préfixe des identifiants d'appels d'outils générés localement (Gemini peut ne pas
#: en fournir) : ils ne sont jamais renvoyés à l'API.
LOCAL_CALL_PREFIX = "call_local_"


@dataclass
class ToolCall:
    """Appel d'outil demandé par le modèle."""

    id: str
    name: str
    arguments: dict = field(default_factory=dict)
    #: Signature de raisonnement (Gemini 3) à renvoyer telle quelle avec l'appel
    signature: str = ""
    #: Erreur de décodage des arguments (JSON invalide), le cas échéant
    error: str = ""

    @classmethod
    def coerce(cls, value):
        """Accepter un ToolCall ou un dictionnaire équivalent."""
        if isinstance(value, cls):
            return value
        if isinstance(value, dict) and value.get("name"):
            arguments = value.get("arguments")
            return cls(id=str(value.get("id") or ""), name=str(value["name"]),
                       arguments=arguments if isinstance(arguments, dict) else {},
                       signature=str(value.get("signature") or ""))
        return None


@dataclass
class ChatResult:
    """Réponse d'un tour de conversation : texte et appels d'outils éventuels."""

    text: str = ""
    tool_calls: list = field(default_factory=list)


def _parse_arguments(raw):
    """Décoder les arguments d'un appel d'outil (dict ou chaîne JSON)."""
    if isinstance(raw, dict):
        return raw, ""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}, ""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}, "Arguments JSON invalides : " + str(raw)[:200]
    if not isinstance(value, dict):
        return {}, "Les arguments doivent former un objet JSON."
    return value, ""


def tool_definitions_payload(api, tools):
    """
    Convertir des définitions d'outils neutres ({"name", "description",
    "parameters" (schéma JSON)}) au format du fournisseur.
    """
    tools = [t for t in tools or [] if t.get("name")]
    if not tools:
        return None
    if api == "anthropic":
        return [{"name": t["name"], "description": t.get("description", ""),
                 "input_schema": t.get("parameters") or {"type": "object", "properties": {}}}
                for t in tools]
    if api == "google":
        return [{"functionDeclarations": [
            {"name": t["name"], "description": t.get("description", ""),
             "parametersJsonSchema": t.get("parameters")
             or {"type": "object", "properties": {}}}
            for t in tools]}]
    return [{"type": "function", "function": {
        "name": t["name"], "description": t.get("description", ""),
        "parameters": t.get("parameters") or {"type": "object", "properties": {}}}}
        for t in tools]


# ---------------------------------------------------------------------------
# Préparation des messages et des requêtes
# ---------------------------------------------------------------------------

def normalize_messages(messages):
    """
    Nettoyer un historique de messages pour les API strictes.

    - ne garde que les rôles « user », « assistant » et « tool » avec un contenu
      non vide (un message « assistant » peut ne contenir que des appels d'outils) ;
    - fusionne les messages texte consécutifs du même rôle ;
    - ne garde les résultats d'outils que s'ils répondent à un appel du message
      « assistant » qui les précède (et retire les appels restés sans réponse) ;
    - supprime les messages en tête jusqu'au premier message « user » (la
      conversation doit commencer par l'utilisateur pour Anthropic et Gemini) ;
    - conserve les images (clé ``images`` : liste de {"mime", "data" en base64})
      des messages « user ».
    """
    result = []
    pending = None  # (message assistant, identifiants des appels sans réponse)

    def close_pending():
        nonlocal pending
        if pending is None:
            return
        message, waiting = pending
        if waiting:
            message["tool_calls"] = [c for c in message["tool_calls"] if c.id not in waiting]
            if not message["tool_calls"]:
                del message["tool_calls"]
                if not message["content"]:
                    result.remove(message)
        pending = None

    for message in messages or []:
        role = message.get("role")
        content = message.get("content") or ""
        content = content.strip() if isinstance(content, str) else str(content).strip()

        if role == "tool":
            call_id = str(message.get("tool_call_id") or "")
            if pending is None or call_id not in pending[1]:
                continue  # Résultat orphelin
            pending[1].discard(call_id)
            result.append({"role": "tool", "tool_call_id": call_id,
                           "name": str(message.get("name") or ""),
                           "content": content or "(aucun résultat)",
                           "is_error": bool(message.get("is_error"))})
            continue

        close_pending()
        if role not in ("user", "assistant"):
            continue
        images = _clean_images(message.get("images")) if role == "user" else []
        calls = []
        if role == "assistant":
            calls = [c for c in (ToolCall.coerce(v) for v in message.get("tool_calls") or [])
                     if c is not None and c.id]
        if calls:
            entry = {"role": "assistant", "content": content, "tool_calls": calls}
            result.append(entry)
            pending = (entry, {c.id for c in calls})
            continue
        if not content and not images:
            continue
        previous = result[-1] if result else None
        if previous is not None and previous["role"] == role and "tool_calls" not in previous:
            previous["content"] = "\n\n".join(p for p in (previous["content"], content) if p)
            if images:
                previous.setdefault("images", []).extend(images)
        else:
            entry = {"role": role, "content": content}
            if images:
                entry["images"] = images
            result.append(entry)
    close_pending()

    while result and result[0]["role"] != "user":
        result.pop(0)
    return result


def _clean_images(images):
    """Images valides d'un message : {"mime": "image/...", "data": base64}."""
    result = []
    for image in images or []:
        if not isinstance(image, dict):
            continue
        mime = str(image.get("mime") or "")
        data = image.get("data")
        if mime.startswith("image/") and isinstance(data, str) and data:
            result.append({"mime": mime, "data": data})
    return result


def has_images(messages):
    """Vrai si un message de l'historique contient des images."""
    return any(_clean_images(m.get("images")) for m in messages or [] if isinstance(m, dict))


def _openai_user_content(m):
    if not m.get("images"):
        return m["content"]
    parts = [{"type": "text", "text": m["content"]}] if m["content"] else []
    parts += [{"type": "image_url",
               "image_url": {"url": f"data:{img['mime']};base64,{img['data']}"}}
              for img in m["images"]]
    return parts


def _anthropic_user_blocks(m):
    blocks = [{"type": "image",
               "source": {"type": "base64", "media_type": img["mime"], "data": img["data"]}}
              for img in m.get("images") or []]
    if m["content"]:
        blocks.append({"type": "text", "text": m["content"]})
    return blocks


def _google_user_parts(m):
    parts = [{"inlineData": {"mimeType": img["mime"], "data": img["data"]}}
             for img in m.get("images") or []]
    if m["content"]:
        parts.append({"text": m["content"]})
    return parts


def _has_tool_turns(msgs):
    return any(m["role"] == "tool" or m.get("tool_calls") for m in msgs)


def _openai_messages(msgs):
    out = []
    for m in msgs:
        if m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"],
                        "content": m["content"]})
        elif m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m["content"] or None,
                "tool_calls": [{
                    "id": c.id, "type": "function",
                    "function": {"name": c.name,
                                 "arguments": json.dumps(c.arguments or {}, ensure_ascii=False)},
                } for c in m["tool_calls"]],
            })
        elif m["role"] == "user":
            out.append({"role": "user", "content": _openai_user_content(m)})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def _anthropic_messages(msgs):
    if not _has_tool_turns(msgs):
        return [{"role": m["role"],
                 "content": _anthropic_user_blocks(m) if m.get("images") else m["content"]}
                for m in msgs]
    out = []

    def add(role, blocks):
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in msgs:
        if m["role"] == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"],
                     "content": m["content"]}
            if m.get("is_error"):
                block["is_error"] = True
            add("user", [block])
        elif m.get("tool_calls"):
            blocks = [{"type": "text", "text": m["content"]}] if m["content"] else []
            blocks += [{"type": "tool_use", "id": c.id, "name": c.name,
                        "input": c.arguments or {}} for c in m["tool_calls"]]
            add("assistant", blocks)
        elif m["role"] == "user":
            add("user", _anthropic_user_blocks(m))
        else:
            add(m["role"], [{"type": "text", "text": m["content"]}])
    return out


def _google_contents(msgs):
    contents = []
    names = {}

    def add(role, parts):
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": list(parts)})

    for m in msgs:
        if m["role"] == "tool":
            key = "error" if m.get("is_error") else "result"
            response = {"name": m.get("name") or names.get(m["tool_call_id"], ""),
                        "response": {key: m["content"]}}
            if not m["tool_call_id"].startswith(LOCAL_CALL_PREFIX):
                response["id"] = m["tool_call_id"]
            add("user", [{"functionResponse": response}])
        elif m.get("tool_calls"):
            parts = [{"text": m["content"]}] if m["content"] else []
            for c in m["tool_calls"]:
                names[c.id] = c.name
                call = {"name": c.name, "args": c.arguments or {}}
                if not c.id.startswith(LOCAL_CALL_PREFIX):
                    call["id"] = c.id
                part = {"functionCall": call}
                if c.signature:
                    part["thoughtSignature"] = c.signature
                parts.append(part)
            add("model", parts)
        else:
            role = "model" if m["role"] == "assistant" else "user"
            parts = _google_user_parts(m) if role == "user" else [{"text": m["content"]}]
            if _has_tool_turns(msgs):
                add(role, parts)
            else:
                contents.append({"role": role, "parts": parts})
    return contents


def _is_reasoning_openai_model(model):
    """Les modèles de raisonnement OpenAI (o1, o3, o4, gpt-5...) refusent la température."""
    return bool(re.match(r"^(o\d|gpt-5)", (model or "").lower()))


def build_request(config, messages, stream=False, tools=None):
    """
    Construire la requête HTTP pour le fournisseur configuré.

    Args:
        config: LLMConfig.
        messages: Liste de dictionnaires {"role", "content"} ; un message
            « assistant » peut porter des ``tool_calls`` et un message « tool »
            le résultat d'un appel (``tool_call_id``, ``name``, ``is_error``).
        stream: Demander une réponse en streaming.
        tools: Définitions d'outils neutres (voir ``tool_definitions_payload``).

    Returns:
        Dictionnaire {"url", "headers", "json", "params"}.
    """
    msgs = normalize_messages(messages)
    if not msgs:
        raise LLMError(tr("Aucun message à envoyer."))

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
            "messages": _anthropic_messages(msgs),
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
            "contents": _google_contents(msgs),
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
        chat_messages.extend(_openai_messages(msgs))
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

    tools_payload = tool_definitions_payload(config.api, tools)
    if tools_payload:
        payload["tools"] = tools_payload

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
    result = extract_result(api, data)
    if not result.text.strip():
        raise LLMError(tr("La réponse du modèle est vide."))
    return result.text


def extract_result(api, data):
    """
    Extraire le texte et les appels d'outils d'une réponse complète.

    Returns:
        ChatResult (le texte peut être vide si le modèle appelle des outils).

    Raises:
        LLMError: si la réponse ne contient ni texte ni appel d'outil.
    """
    if not isinstance(data, dict):
        raise LLMError(tr("Réponse inattendue de l'API."), details=str(data)[:500])

    if api == "anthropic":
        texts = []
        calls = []
        for block in data.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif block.get("type") == "tool_use" and block.get("name"):
                arguments, error = _parse_arguments(block.get("input"))
                calls.append(ToolCall(id=str(block.get("id") or _local_id(len(calls))),
                                      name=block["name"], arguments=arguments, error=error))
        text = "".join(texts).strip()
        stop_reason = data.get("stop_reason")
        if stop_reason == "refusal" and not text:
            details = data.get("stop_details") or {}
            explanation = details.get("explanation") if isinstance(details, dict) else ""
            raise LLMError(tr("Le modèle a refusé de répondre à cette demande.")
                           + (f" ({explanation})" if explanation else ""))
        if stop_reason == "max_tokens":
            text += "\n\n_[" + tr("Réponse tronquée : limite de tokens atteinte.") + "]_"
        if not text.strip() and not calls:
            raise LLMError(tr("La réponse du modèle est vide."), details=json.dumps(data)[:500])
        return ChatResult(text, calls)

    if api == "google":
        feedback = data.get("promptFeedback") or {}
        candidates = data.get("candidates") or []
        if not candidates:
            reason = feedback.get("blockReason")
            if reason:
                raise LLMError(tr("La demande a été bloquée par Gemini ({}).").format(reason))
            raise LLMError(tr("La réponse du modèle est vide."), details=json.dumps(data)[:500])
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        calls = []
        for part in parts:
            call = _google_call(part, len(calls))
            if call is not None:
                calls.append(call)
        if candidate.get("finishReason") == "MAX_TOKENS":
            text += "\n\n_[" + tr("Réponse tronquée : limite de tokens atteinte.") + "]_"
        if not text.strip() and not calls:
            reason = candidate.get("finishReason", "")
            raise LLMError(tr("La réponse du modèle est vide ({}).").format(reason)
                           .replace(" ()", ""))
        return ChatResult(text, calls)

    # Format OpenAI
    choices = data.get("choices") or []
    if not choices:
        raise LLMError(tr("La réponse du modèle est vide."), details=json.dumps(data)[:500])
    choice = choices[0]
    message = choice.get("message") or {}
    content = message.get("content")
    if isinstance(content, list):  # Certains fournisseurs renvoient des blocs
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    text = (content or "").strip()
    calls = []
    for item in message.get("tool_calls") or []:
        function = (item or {}).get("function") or {}
        if not function.get("name"):
            continue
        arguments, error = _parse_arguments(function.get("arguments"))
        calls.append(ToolCall(id=str(item.get("id") or _local_id(len(calls))),
                              name=function["name"], arguments=arguments, error=error))
    if not text and not calls and message.get("refusal"):
        raise LLMError(tr("Le modèle a refusé de répondre : {}").format(message['refusal']))
    if choice.get("finish_reason") == "length":
        text += "\n\n_[" + tr("Réponse tronquée : limite de tokens atteinte.") + "]_"
    if not text.strip() and not calls:
        raise LLMError(tr("La réponse du modèle est vide."))
    return ChatResult(text, calls)


def _local_id(index):
    return f"{LOCAL_CALL_PREFIX}{index + 1}"


def _google_call(part, index):
    """Appel de fonction d'une « part » Gemini (avec sa signature éventuelle)."""
    if not isinstance(part, dict):
        return None
    function = part.get("functionCall")
    if not isinstance(function, dict) or not function.get("name"):
        return None
    arguments, error = _parse_arguments(function.get("args"))
    return ToolCall(id=str(function.get("id") or _local_id(index)), name=function["name"],
                    arguments=arguments, error=error,
                    signature=str(part.get("thoughtSignature") or ""))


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
    for kind, value in iter_stream_events(api, lines):
        if kind == "text":
            yield value


def iter_stream_events(api, lines):
    """
    Analyser une réponse streamée.

    Yields:
        Couples ("text", fragment) dans l'ordre de réception, puis ("tool_call",
        ToolCall) pour chaque appel d'outil complet.

    Raises:
        LLMError: si le flux signale une erreur ou un refus.
    """
    openai_calls = {}      # index -> {"id", "name", "arguments"}
    anthropic_blocks = {}  # index -> {"id", "name", "json"}
    emitted = 0

    def flush_openai():
        nonlocal emitted
        for index in sorted(openai_calls):
            entry = openai_calls[index]
            if not entry["name"]:
                continue
            arguments, error = _parse_arguments(entry["arguments"])
            yield ToolCall(id=entry["id"] or _local_id(emitted), name=entry["name"],
                           arguments=arguments, error=error)
            emitted += 1
        openai_calls.clear()

    def anthropic_call(entry):
        nonlocal emitted
        arguments, error = _parse_arguments(entry["json"] or "{}")
        call = ToolCall(id=entry["id"] or _local_id(emitted), name=entry["name"],
                        arguments=arguments, error=error)
        emitted += 1
        return call

    for data in iter_sse_data(lines):
        if data.strip() == "[DONE]":
            break
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue

        if "error" in event and event.get("type") in (None, "error"):
            raise LLMError(_error_text(event) or tr("Erreur pendant le streaming."))

        if api == "anthropic":
            event_type = event.get("type")
            if event_type == "content_block_start":
                block = event.get("content_block") or {}
                if block.get("type") == "tool_use":
                    initial = block.get("input")
                    anthropic_blocks[event.get("index", 0)] = {
                        "id": str(block.get("id") or ""), "name": block.get("name", ""),
                        "json": json.dumps(initial) if initial else ""}
            elif event_type == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta":
                    yield "text", delta.get("text", "")
                elif delta.get("type") == "input_json_delta":
                    entry = anthropic_blocks.get(event.get("index", 0))
                    if entry is not None:
                        if entry["json"] == "{}":
                            entry["json"] = ""
                        entry["json"] += delta.get("partial_json", "")
            elif event_type == "content_block_stop":
                entry = anthropic_blocks.pop(event.get("index", 0), None)
                if entry is not None and entry["name"]:
                    yield "tool_call", anthropic_call(entry)
            elif event_type == "message_delta":
                stop = (event.get("delta") or {}).get("stop_reason")
                if stop == "max_tokens":
                    yield "text", "\n\n_[" + tr("Réponse tronquée : limite de tokens atteinte.") + "]_"
                elif stop == "refusal":
                    yield "text", "\n\n_[Le modèle a refusé de poursuivre cette réponse.]_"
            elif event_type == "message_stop":
                break

        elif api == "google":
            for candidate in event.get("candidates") or []:
                parts = (candidate.get("content") or {}).get("parts") or []
                for part in parts:
                    if part.get("text") and not part.get("thought"):
                        yield "text", part["text"]
                    call = _google_call(part, emitted)
                    if call is not None:
                        emitted += 1
                        yield "tool_call", call
                if candidate.get("finishReason") == "MAX_TOKENS":
                    yield "text", "\n\n_[" + tr("Réponse tronquée : limite de tokens atteinte.") + "]_"

        else:
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content:
                    yield "text", content
                for item in delta.get("tool_calls") or []:
                    if not isinstance(item, dict):
                        continue
                    index = item.get("index", len(openai_calls))
                    entry = openai_calls.setdefault(
                        index, {"id": "", "name": "", "arguments": ""})
                    if item.get("id"):
                        entry["id"] = str(item["id"])
                    function = item.get("function") or {}
                    if function.get("name") and not entry["name"]:
                        entry["name"] = function["name"]
                    arguments = function.get("arguments")
                    if isinstance(arguments, dict):
                        entry["arguments"] = json.dumps(arguments)
                    elif arguments:
                        entry["arguments"] += arguments
                if choice.get("finish_reason") == "length":
                    yield "text", "\n\n_[" + tr("Réponse tronquée : limite de tokens atteinte.") + "]_"

    for call in flush_openai():
        yield "tool_call", call
    for entry in anthropic_blocks.values():  # Flux interrompu avant la fin d'un bloc
        if entry["name"]:
            yield "tool_call", anthropic_call(entry)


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
        400: N_("Requête refusée par l'API"),
        401: N_("Clé API invalide ou manquante"),
        403: N_("Accès refusé (vérifiez les droits de votre clé API)"),
        404: N_("Point de terminaison ou modèle introuvable (vérifiez l'URL et le nom du "
                "modèle)"),
        408: N_("Délai dépassé côté serveur"),
        413: N_("Requête trop volumineuse (réduisez l'historique ou le contexte)"),
        429: N_("Limite de débit ou quota atteint, réessayez plus tard"),
        500: N_("Erreur interne du fournisseur"),
        502: N_("Passerelle du fournisseur indisponible"),
        503: N_("Service du fournisseur temporairement indisponible"),
        529: N_("Fournisseur surchargé, réessayez plus tard"),
    }
    message = tr(hints[status]) if status in hints else tr("Erreur HTTP {}").format(status)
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
        raise LLMError(tr(
            "Par sécurité, la clé API n'est pas envoyée en clair (http://) à un serveur "
            "distant. Utilisez une URL en https://."))


def _redirect_error(response):
    """Erreur pour une redirection HTTP (jamais suivie, pour ne pas divulguer la clé)."""
    location = (getattr(response, "headers", None) or {}).get("Location", "")
    return LLMError(
        tr("L'API a répondu par une redirection (HTTP {status}) vers « {location} ». Par "
           "sécurité, les redirections ne sont pas suivies : corrigez l'URL de l'API dans "
           "les paramètres.").format(status=response.status_code, location=location or "?"),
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
            raise LLMError(tr("L'URL de l'API n'est pas configurée. "
                              "Ouvrez les paramètres de l'Assistant IA."), config_error=True)
        if not cfg.model:
            raise LLMError(tr("Aucun modèle n'est sélectionné. "
                              "Ouvrez les paramètres de l'Assistant IA."), config_error=True)
        needs_key = PROVIDERS.get(cfg.provider, PROVIDERS["custom"])["needs_key"]
        if needs_key and not cfg.api_key:
            raise LLMError(tr("La clé API n'est pas configurée. "
                              "Ouvrez les paramètres de l'Assistant IA."), config_error=True)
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
        result = self.chat_turn(messages, stream=stream, on_delta=on_delta,
                                should_cancel=should_cancel)
        if not result.text.strip():
            raise LLMError(tr("La réponse du modèle est vide."))
        return result.text

    def chat_turn(self, messages, tools=None, stream=False, on_delta=None,
                  should_cancel=None):
        """
        Effectuer un tour de conversation, avec outils éventuels.

        Args:
            messages: Historique (voir ``build_request``), y compris les appels
                d'outils et leurs résultats des tours précédents.
            tools: Définitions d'outils proposées au modèle.

        Returns:
            ChatResult : texte (éventuellement vide) et appels d'outils demandés.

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
                return self._chat_once(config, messages, stream, on_delta, should_cancel,
                                       tools)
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

    def _chat_once(self, config, messages, stream, on_delta, should_cancel, tools=None):
        request = build_request(config, messages, stream=stream, tools=tools)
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
                tr("Délai d'attente dépassé ({} s). Augmentez le délai dans les paramètres "
                   "ou réessayez.").format(config.timeout), status=-1)
        except requests.exceptions.SSLError as exc:
            raise LLMError(tr("Erreur SSL lors de la connexion à l'API : {}").format(
                redact_secrets(exc, (config.api_key,))))
        except requests.exceptions.ConnectionError as exc:
            raise LLMError(
                tr("Impossible de joindre {url}. Vérifiez l'URL, votre connexion Internet ou "
                   "le serveur local. ({error})").format(url=config.base_url,
                                                        error=exc.__class__.__name__),
                status=-1, config_error=True)
        except requests.exceptions.RequestException as exc:
            raise LLMError(tr("La requête a échoué : {}").format(
                redact_secrets(exc, (config.api_key,))))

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
                    raise LLMError(tr("La réponse de l'API dépasse la taille maximale "
                                      "autorisée ({} Mo).").format(
                                          MAX_RESPONSE_BYTES // (1024 * 1024)))
                except requests.exceptions.RequestException as exc:
                    raise LLMError(tr("La lecture de la réponse a échoué : {}").format(
                        redact_secrets(exc, secrets)), status=-1)
                text = raw.decode("utf-8", errors="replace")
                try:
                    data = json.loads(text)
                except ValueError:
                    raise LLMError(tr("Réponse JSON invalide de l'API."),
                                   details=redact_secrets(text[:500], secrets))
                return extract_result(config.api, data)

            chunks = []
            calls = []
            try:
                for kind, piece in iter_stream_events(
                        config.api, _iter_lines_limited(response, MAX_RESPONSE_BYTES)):
                    if should_cancel():
                        raise LLMCancelled()
                    if kind == "tool_call":
                        calls.append(piece)
                    elif piece:
                        chunks.append(piece)
                        if on_delta:
                            on_delta(piece)
            except _ResponseTooLarge:
                if not chunks:
                    raise LLMError(tr("La réponse de l'API dépasse la taille maximale "
                                      "autorisée."))
                chunks.append("\n\n_[" + tr("Réponse tronquée : taille maximale atteinte.") + "]_")
            except requests.exceptions.RequestException as exc:
                if not chunks:
                    raise LLMError(tr("Le flux de réponse a été interrompu : {}").format(
                        redact_secrets(exc, secrets)), status=-1)
                chunks.append("\n\n_[" + tr("Flux interrompu : réponse incomplète.") + "]_")
            text = "".join(chunks).strip()
            if not text and not calls:
                raise LLMError(tr("La réponse du modèle est vide."))
            return ChatResult(text, calls)

    def list_models(self):
        """
        Lister les modèles proposés par le fournisseur.

        Returns:
            Liste triée d'identifiants de modèles.
        """
        cfg = self.config
        if not cfg.base_url:
            raise LLMError(tr("L'URL de l'API n'est pas configurée."), config_error=True)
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
            raise LLMError(tr("Impossible de récupérer la liste des modèles : {}").format(
                redact_secrets(exc, (cfg.api_key,))))
        with response:
            if 300 <= response.status_code < 400:
                raise _redirect_error(response)
            if response.status_code >= 400:
                raise describe_http_error(response, (cfg.api_key,))
            try:
                data = json.loads(_read_limited(response, MAX_RESPONSE_BYTES)
                                  .decode("utf-8", errors="replace"))
            except _ResponseTooLarge:
                raise LLMError(tr("La liste des modèles dépasse la taille maximale "
                                  "autorisée."))
            except ValueError:
                raise LLMError(tr("Réponse JSON invalide lors du listage des modèles."))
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
