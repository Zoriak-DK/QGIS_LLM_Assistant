"""Tests de l'extraction/exécution de code, des invites et de la configuration."""

from qgis_ai_assistant.code_runner import (
    check_syntax, execute_code, extract_code_blocks, extract_python_blocks,
    find_risky_operations,
)
from qgis_ai_assistant.config import PluginSettings
from qgis_ai_assistant.prompts import (
    CODE_EXECUTION_PROMPT, LEGACY_DEFAULT_PROMPTS, build_system_prompt,
)

RESPONSE = """Voici le code :

```python
layer = project.mapLayersByName("routes")[0]
print(layer.name())
```

Et une expression :

```sql
"population" > 1000
```

```py
print("deuxième")
```
"""


def test_extract_blocks():
    blocks = extract_code_blocks(RESPONSE)
    assert [b.language for b in blocks] == ["python", "sql", "py"]
    python = extract_python_blocks(RESPONSE)
    assert len(python) == 2
    assert python[0].code.startswith("layer = ")


def test_execute_code_captures_output():
    result = execute_code("print(answer * 2)", {"answer": 21})
    assert result.success
    assert result.output.strip() == "42"
    assert "✅" in result.to_markdown()


def test_execute_code_reports_errors_with_line():
    result = execute_code("x = 1\nraise ValueError('boum')")
    assert not result.success
    assert "ValueError: boum" in result.error
    assert "ligne 2" in result.error
    assert "raise ValueError" in result.error
    assert "❌" in result.to_markdown()


def test_execute_code_handles_syntax_error_and_exit():
    assert not execute_code("def (").success
    assert check_syntax("def (") is not None
    assert check_syntax("print(1)") is None
    assert not execute_code("raise SystemExit(1)").success


def test_risky_operations():
    risks = find_risky_operations("import os\nos.remove('a.shp')\nlayer.deleteFeatures([1])")
    assert "suppression de fichiers" in risks
    assert "suppression d'entités ou de champs" in risks
    assert find_risky_operations("print('ok')") == []


def test_build_system_prompt():
    prompt = build_system_prompt("Réponds en anglais", "- Projet : test", allow_code=True)
    assert CODE_EXECUTION_PROMPT in prompt
    assert "Réponds en anglais" in prompt
    assert "- Projet : test" in prompt
    without_code = build_system_prompt(LEGACY_DEFAULT_PROMPTS[0], "", allow_code=False)
    assert CODE_EXECUTION_PROMPT not in without_code
    assert LEGACY_DEFAULT_PROMPTS[0] not in without_code


def test_plugin_settings_legacy_values(fake_settings):
    # Paramètres enregistrés par la version 1.0 : pas de fournisseur, valeurs en chaînes
    fake_settings.values.update({
        "api_url": "https://generativelanguage.googleapis.com/v1",
        "model_id": "gemini-1.5-pro",
        "temperature": "0.3",
        "max_tokens": "2048",
        "streaming": "false",
    })
    prefs = PluginSettings(fake_settings)
    assert prefs.provider == "google"
    assert prefs.api_url.endswith("/v1beta")
    assert prefs.get_bool("streaming") is False
    assert prefs.get_bool("include_project_context") is True
    config = prefs.llm_config("sys")
    assert config.temperature == 0.3
    assert config.max_tokens == 2048
    assert config.system_prompt == "sys"
    assert "Google" in prefs.model_label()
