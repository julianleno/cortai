import json
import re
from pathlib import Path

import pytest

from cortai import i18n

SRC = Path(i18n.__file__).parent
# _('texto') ou _html('texto', ...) com aspas simples ou duplas
KEY_RE = re.compile(r"""\b_(?:html)?\(\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""")
PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")


def _marked_keys():
    files = list((SRC / "templates").glob("*.html")) + [SRC / "app.py"]
    keys = {}
    for path in files:
        for single, double in KEY_RE.findall(path.read_text(encoding="utf-8")):
            raw = single or double
            keys[raw.replace("\\'", "'").replace('\\"', '"')] = path.name
    return keys


def test_every_marked_text_has_english():
    missing = {k: f for k, f in _marked_keys().items() if k not in i18n.catalog("en")}
    assert not missing, f"Sem tradução em locales/en: {missing}"


def test_translations_keep_placeholders_and_files_are_valid_json():
    for path in (SRC / "locales" / "en").glob("*.json"):
        for pt, en in json.loads(path.read_text(encoding="utf-8")).items():
            assert set(PLACEHOLDER_RE.findall(pt)) == set(PLACEHOLDER_RE.findall(en)), (path.name, pt)


@pytest.fixture
def client():
    from cortai import app as app_module
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


def test_auto_follows_accept_language(client):
    assert 'lang="en"' in client.get("/settings", headers={"Accept-Language": "en-US"}).get_data(as_text=True)
    page = client.get("/settings", headers={"Accept-Language": "pt-BR,pt;q=0.9"}).get_data(as_text=True)
    assert 'lang="pt-BR"' in page and "Chaves de API" in page
    # sem cabeçalho (testes, scripts): português
    assert "Chaves de API" in client.get("/settings").get_data(as_text=True)


def test_saved_language_wins_over_browser(client):
    client.post("/settings", data={"idioma": "en"})
    page = client.get("/settings", headers={"Accept-Language": "pt-BR"}).get_data(as_text=True)
    assert "API keys" in page and 'value="en" selected' in page


def test_invalid_language_falls_back_to_auto(client):
    client.post("/settings", data={"idioma": "xx"})
    assert i18n.language_setting() == "auto"


def test_untranslated_text_and_values():
    from cortai.app import app
    with app.test_request_context(headers={"Accept-Language": "en"}):
        assert i18n.gettext("Texto que não existe no catálogo") == "Texto que não existe no catálogo"
        assert i18n.gettext("Configuração inválida: {erro}", erro="x") == "Invalid configuration: x"
        assert str(i18n.gettext_html("Modelo padrão: <code>{modelo}</code>", modelo="<b>")) == \
            "Default model: <code>&lt;b&gt;</code>"
