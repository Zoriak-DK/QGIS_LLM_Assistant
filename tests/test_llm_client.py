"""Tests du client LLM multi-fournisseurs (sans réseau)."""

import http.server
import json
import threading

import pytest
import requests

from qgis_ai_assistant.llm_client import (
    LLMCancelled, LLMClient, LLMConfig, LLMError, build_request, describe_http_error,
    detect_provider, extract_text, is_insecure_url, is_local_url, iter_stream_text,
    normalize_messages, parse_model_list,
)


def config(**kwargs):
    defaults = dict(provider="openai", api_url="https://api.openai.com/v1/", api_key="sk-test",
                    model="gpt-4o-mini", temperature=0.5, max_tokens=100,
                    system_prompt="Système", max_retries=0)
    defaults.update(kwargs)
    return LLMConfig(**defaults)


HISTORY = [
    {"role": "assistant", "content": "Bienvenue"},   # supprimé : doit commencer par user
    {"role": "user", "content": "Bonjour"},
    {"role": "user", "content": "Encore"},            # fusionné
    {"role": "assistant", "content": "Salut"},
    {"role": "user", "content": "Question ?"},
]


class FakeResponse:
    def __init__(self, status=200, payload=None, lines=None, text="", headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._payload = payload
        self._lines = lines or []
        self.text = text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("pas de JSON")
        return self._payload

    def iter_lines(self, decode_unicode=False):
        for line in self._lines:
            yield line.encode("utf-8")

    def iter_content(self, chunk_size=1, decode_unicode=False):
        data = ("\n".join(self._lines) + "\n") if self._lines else self.text
        data = data.encode("utf-8")
        size = getattr(self, "chunk", None) or chunk_size  # morceaux d'un flux réel
        for start in range(0, len(data), size):
            yield data[start:start + size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, url, **kwargs):
        return self.post(url, **kwargs)


# -- Préparation -------------------------------------------------------------

def test_normalize_messages_merges_and_trims():
    result = normalize_messages(HISTORY + [{"role": "user", "content": "   "}])
    assert [m["role"] for m in result] == ["user", "assistant", "user"]
    assert result[0]["content"] == "Bonjour\n\nEncore"


@pytest.mark.parametrize("url, model, expected", [
    ("https://api.anthropic.com/v1", "", "anthropic"),
    ("https://generativelanguage.googleapis.com/v1", "", "google"),
    ("https://api.mistral.ai/v1", "", "mistral"),
    ("https://api.openai.com/v1", "", "openai"),
    ("http://localhost:11434/v1", "", "ollama"),
    ("https://mon-serveur.example/v1", "", "custom"),
    ("", "claude-opus-5-5", "anthropic"),
])
def test_detect_provider(url, model, expected):
    assert detect_provider(url, model) == expected


def test_openai_request():
    req = build_request(config(), HISTORY, stream=True)
    assert req["url"] == "https://api.openai.com/v1/chat/completions"
    assert req["headers"]["Authorization"] == "Bearer sk-test"
    body = req["json"]
    assert body["messages"][0] == {"role": "system", "content": "Système"}
    assert body["max_completion_tokens"] == 100
    assert body["temperature"] == 0.5
    assert body["stream"] is True


def test_openai_reasoning_model_omits_temperature():
    body = build_request(config(model="gpt-5-mini"), HISTORY)["json"]
    assert "temperature" not in body


def test_openai_compatible_provider_uses_max_tokens():
    body = build_request(config(provider="mistral", api_url="https://api.mistral.ai/v1",
                                model="mistral-small-latest"), HISTORY)["json"]
    assert body["max_tokens"] == 100
    assert "max_completion_tokens" not in body


def test_local_provider_without_key_has_no_auth_header():
    req = build_request(config(provider="ollama", api_url="http://localhost:11434/v1",
                               api_key=""), HISTORY)
    assert "Authorization" not in req["headers"]


def test_anthropic_request():
    req = build_request(config(provider="anthropic", api_url="https://api.anthropic.com/v1",
                               model="claude-opus-5-5"), HISTORY, stream=True)
    assert req["url"] == "https://api.anthropic.com/v1/messages"
    assert req["headers"]["x-api-key"] == "sk-test"
    assert req["headers"]["anthropic-version"]
    assert "Authorization" not in req["headers"]
    body = req["json"]
    assert body["system"] == "Système"
    assert body["messages"][0]["role"] == "user"
    assert "temperature" not in body  # refusée par les modèles Claude récents
    assert body["stream"] is True


@pytest.mark.parametrize("model, accepted", [
    ("claude-3-5-haiku-latest", True),
    ("claude-sonnet-4-20250514", True),
    ("claude-sonnet-4-5", True),
    ("claude-sonnet-4-6", False),
    ("claude-opus-5-5", False),
])
def test_anthropic_temperature_by_model(model, accepted):
    body = build_request(config(provider="anthropic", api_url="https://api.anthropic.com/v1",
                                model=model), HISTORY)["json"]
    assert ("temperature" in body) is accepted


def test_google_request():
    req = build_request(config(provider="google",
                               api_url="https://generativelanguage.googleapis.com/v1beta",
                               model="models/gemini-2.5-flash"), HISTORY, stream=True)
    assert req["url"].endswith("/models/gemini-2.5-flash:streamGenerateContent")
    assert req["params"] == {"alt": "sse"}
    assert req["headers"]["x-goog-api-key"] == "sk-test"
    body = req["json"]
    assert body["systemInstruction"]["parts"][0]["text"] == "Système"
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["generationConfig"]["maxOutputTokens"] == 100


def test_empty_history_is_rejected():
    with pytest.raises(LLMError):
        build_request(config(), [{"role": "assistant", "content": "Bonjour"}])


# -- Réponses -------------------------------------------------------------------

def test_extract_text_all_providers():
    assert extract_text("openai", {"choices": [{"message": {"content": "A"}}]}) == "A"
    assert extract_text("anthropic", {"content": [
        {"type": "thinking", "thinking": ""}, {"type": "text", "text": "B"}],
        "stop_reason": "end_turn"}) == "B"
    assert extract_text("google", {"candidates": [
        {"content": {"parts": [{"text": "C"}]}}]}) == "C"


def test_extract_text_reports_truncation_and_refusal():
    text = extract_text("openai", {"choices": [
        {"message": {"content": "Début"}, "finish_reason": "length"}]})
    assert "tronquée" in text
    with pytest.raises(LLMError, match="refusé"):
        extract_text("anthropic", {"content": [], "stop_reason": "refusal"})
    with pytest.raises(LLMError, match="bloquée"):
        extract_text("google", {"promptFeedback": {"blockReason": "SAFETY"}})


def test_stream_openai():
    lines = [
        'data: {"choices":[{"delta":{"role":"assistant"}}]}', "",
        'data: {"choices":[{"delta":{"content":"Bon"}}]}', "",
        'data: {"choices":[{"delta":{"content":"jour"}}]}', "",
        "data: [DONE]", "",
    ]
    assert "".join(iter_stream_text("openai", lines)) == "Bonjour"


def test_stream_anthropic_ignores_thinking():
    lines = [
        "event: message_start", 'data: {"type":"message_start","message":{}}', "",
        'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"x"}}',
        "",
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Salut"}}', "",
        ": ping", "",
        'data: {"type":"message_stop"}', "",
    ]
    assert "".join(iter_stream_text("anthropic", lines)) == "Salut"


def test_stream_google():
    lines = ['data: {"candidates":[{"content":{"parts":[{"text":"Ciao"}]}}]}', ""]
    assert "".join(iter_stream_text("google", lines)) == "Ciao"


def test_stream_error_event():
    lines = ['data: {"type":"error","error":{"type":"overloaded_error","message":"Surcharge"}}',
             ""]
    with pytest.raises(LLMError, match="Surcharge"):
        list(iter_stream_text("anthropic", lines))


def test_describe_http_error():
    error = describe_http_error(FakeResponse(401, {"error": {"message": "bad key"}}))
    assert error.status == 401
    assert "Clé API" in str(error) and "bad key" in str(error)


def test_parse_model_list():
    assert parse_model_list("openai", {"data": [{"id": "b"}, {"id": "a"}]}) == ["a", "b"]
    assert parse_model_list("google", {"models": [
        {"name": "models/gemini-x", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]},
    ]}) == ["gemini-x"]


# -- Client --------------------------------------------------------------------

def test_client_requires_key_for_remote_provider():
    with pytest.raises(LLMError, match="clé API"):
        LLMClient(config(api_key="")).chat([{"role": "user", "content": "x"}])


def test_client_chat_non_streaming():
    session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})])
    assert LLMClient(config(), session).chat([{"role": "user", "content": "x"}]) == "OK"
    assert session.calls[0][1]["json"]["model"] == "gpt-4o-mini"


def test_client_streaming_collects_deltas():
    lines = ['data: {"choices":[{"delta":{"content":"A"}}]}', "",
             'data: {"choices":[{"delta":{"content":"B"}}]}', "", "data: [DONE]"]
    session = FakeSession([FakeResponse(200, lines=lines)])
    pieces = []
    text = LLMClient(config(), session).chat([{"role": "user", "content": "x"}], stream=True,
                                             on_delta=pieces.append)
    assert text == "AB" and pieces == ["A", "B"]


def test_client_retries_without_rejected_temperature():
    rejected = FakeResponse(400, {"error": {"message": "Unsupported parameter: 'temperature'"}})
    ok = FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})
    session = FakeSession([rejected, ok])
    client = LLMClient(config(provider="custom", api_url="https://x/v1"), session)
    assert client.chat([{"role": "user", "content": "x"}]) == "OK"
    assert "temperature" in session.calls[0][1]["json"]
    assert "temperature" not in session.calls[1][1]["json"]


def test_client_retries_transient_errors(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    session = FakeSession([FakeResponse(503, {"error": {"message": "busy"}}),
                           FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})])
    client = LLMClient(config(max_retries=1), session)
    assert client.chat([{"role": "user", "content": "x"}]) == "OK"
    assert len(session.calls) == 2


def test_client_connection_error_message():
    session = FakeSession([requests.exceptions.ConnectionError("refused")])
    with pytest.raises(LLMError, match="Impossible de joindre"):
        LLMClient(config(), session).chat([{"role": "user", "content": "x"}])


def test_client_cancel_during_stream():
    lines = ['data: {"choices":[{"delta":{"content":"A"}}]}', "",
             'data: {"choices":[{"delta":{"content":"B"}}]}', ""]
    session = FakeSession([FakeResponse(200, lines=lines)])
    received = []

    with pytest.raises(LLMCancelled):
        LLMClient(config(), session).chat(
            [{"role": "user", "content": "x"}], stream=True, on_delta=received.append,
            should_cancel=lambda: bool(received))
    assert received == ["A"]


# -- Sécurité ------------------------------------------------------------------

@pytest.mark.parametrize("url, local", [
    ("http://localhost:11434/v1", True),
    ("http://127.0.0.1:1234/v1", True),
    ("http://[::1]:8000/v1", True),
    ("http://192.168.1.20:8000/v1", True),
    ("http://serveur.local/v1", True),
    ("http://api.example.com/v1", False),
    ("http://8.8.8.8/v1", False),
    ("", False),
])
def test_is_local_url(url, local):
    assert is_local_url(url) is local


def test_key_is_never_sent_in_clear_to_remote_host():
    assert is_insecure_url("http://api.example.com/v1")
    assert not is_insecure_url("https://api.example.com/v1")
    assert not is_insecure_url("http://localhost:11434/v1")
    session = FakeSession([])
    with pytest.raises(LLMError, match="en clair"):
        LLMClient(config(provider="custom", api_url="http://api.example.com/v1"),
                  session).chat(HISTORY)
    with pytest.raises(LLMError, match="en clair"):
        LLMClient(config(provider="custom", api_url="http://api.example.com/v1"),
                  session).list_models()
    assert session.calls == []
    # Sans clé, un serveur HTTP distant reste utilisable
    session = FakeSession([FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})])
    client = LLMClient(config(provider="custom", api_url="http://api.example.com/v1",
                              api_key=""), session)
    assert client.chat(HISTORY) == "OK"


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_refused(status):
    redirect = FakeResponse(status, headers={"Location": "https://ailleurs.example/v1"})
    session = FakeSession([redirect, FakeResponse(status)])
    client = LLMClient(config(provider="anthropic", api_url="https://api.anthropic.com/v1",
                              model="claude-sonnet-5-5"), session)
    with pytest.raises(LLMError, match="redirection") as info:
        client.chat(HISTORY)
    assert "ailleurs.example" in str(info.value)
    assert session.calls[0][1]["allow_redirects"] is False
    with pytest.raises(LLMError, match="redirection"):
        client.list_models()
    assert session.calls[1][1]["allow_redirects"] is False


def test_api_key_headers_do_not_leak_through_real_redirect():
    """Vérification de bout en bout avec deux serveurs HTTP locaux."""
    received = {}

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            received.update(self.headers)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        do_POST = do_GET

        def log_message(self, *args):
            pass

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)
    target_url = f"http://127.0.0.1:{target.server_port}/vol"

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(307)
            self.send_header("Location", target_url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *args):
            pass

    redirector = http.server.HTTPServer(("localhost", 0), Redirector)
    for server in (target, redirector):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        session = requests.Session()
        session.trust_env = False  # pas de proxy pour les adresses locales
        cfg = config(provider="google", api_url=f"http://localhost:{redirector.server_port}/v1",
                     model="gemini-2.5-flash", api_key="SECRET-G")
        with pytest.raises(LLMError, match="redirection"):
            LLMClient(cfg, session).chat(HISTORY)
        with pytest.raises(LLMError, match="redirection"):
            LLMClient(cfg, session).list_models()
    finally:
        target.shutdown()
        redirector.shutdown()
    assert received == {}


def test_gemini_model_name_is_encoded_in_url():
    req = build_request(config(provider="google",
                               api_url="https://generativelanguage.googleapis.com/v1beta",
                               model="gemini/../../x?alt=1"), HISTORY)
    assert "/../" not in req["url"] and "?" not in req["url"]


def test_error_details_hide_secrets():
    body = {"error": {"message": "Incorrect API key provided: sk-proj-ABCDEFGH12345678"}}
    error = describe_http_error(FakeResponse(401, body))
    assert "ABCDEFGH" not in str(error) and "sk-***" in str(error)
    error = describe_http_error(FakeResponse(400, text="clé maison-9f8e7d6c refusée"),
                                secrets=("maison-9f8e7d6c",))
    assert "9f8e7d6c" not in str(error)


def test_oversized_responses_are_refused(monkeypatch):
    import qgis_ai_assistant.llm_client as llm
    monkeypatch.setattr(llm, "MAX_RESPONSE_BYTES", 400)
    big = {"choices": [{"message": {"content": "x" * 500}}]}
    client = LLMClient(config(), FakeSession([FakeResponse(200, big)]))
    with pytest.raises(LLMError, match="taille maximale"):
        client.chat(HISTORY)

    lines = [f'data: {{"choices": [{{"delta": {{"content": "morceau {i} "}}}}]}}'
             for i in range(20)] + ["", "data: [DONE]"]
    lines = [line for pair in zip(lines, [""] * len(lines)) for line in pair]
    response = FakeResponse(200, lines=lines)
    response.chunk = 64
    client = LLMClient(config(), FakeSession([response]))
    text = client.chat(HISTORY, stream=True)
    assert text.startswith("morceau 0")
    assert "Réponse tronquée" in text
    assert "morceau 19" not in text


def test_redact_secrets():
    from qgis_ai_assistant.security import redact_secrets
    assert redact_secrets("clé sk-ant-api03-abcdefgh123") == "clé sk-***"
    assert "AIzaSy" not in redact_secrets("AIzaSyA1234567890abcdefghijk")
    assert redact_secrets("Authorization: Bearer abc.def.ghi123").endswith("***")
    assert redact_secrets('{"api_key": "monsecret123"}') == '{"api_key": "***"}'
    assert redact_secrets("https://x/v1?key=XYZ12345&alt=sse") == "https://x/v1?key=***&alt=sse"
    assert redact_secrets("1234 tokens utilisés") == "1234 tokens utilisés"
    assert redact_secrets(None) == ""
