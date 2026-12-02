"""Tradução da interface: português (padrão) e inglês.

O texto em português é a própria chave: no template, `{{ _('Novo corte') }}`; a versão
em inglês fica em `locales/en/*.json` (vários arquivos, juntados na carga). Texto sem
tradução aparece em português, então nada quebra.

Idioma: a configuração `idioma` (`auto`, `pt` ou `en`, na tela Configurações). Em `auto`,
segue o Accept-Language do navegador ou da janela do app (que usa o idioma do Windows):
português para quem usa português, inglês para o resto.
"""
import json
from pathlib import Path

from flask import g, has_request_context, request
from markupsafe import Markup

from . import config as config_module, db

SUPPORTED = ("pt", "en")
HTML_LANG = {"pt": "pt-BR", "en": "en"}
LOCALES_DIR = Path(__file__).parent / "locales"
_catalogs: dict[str, dict[str, str]] = {}


def catalog(lang: str) -> dict[str, str]:
    """Traduções de um idioma, juntando todos os arquivos `locales/<lang>/*.json`."""
    if lang not in _catalogs:
        merged: dict[str, str] = {}
        folder = LOCALES_DIR / lang
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                merged.update(json.loads(path.read_text(encoding="utf-8")))
        _catalogs[lang] = merged
    return _catalogs[lang]


def language_setting() -> str:
    # Lê pelo módulo, não pelo objeto: os testes recarregam a config.
    value = db.get_setting(config_module.config.DB_PATH, "idioma", "auto") or "auto"
    return value if value in SUPPORTED + ("auto",) else "auto"


def current_language() -> str:
    if not has_request_context():
        setting = language_setting()
        return setting if setting in SUPPORTED else "pt"
    if "ui_lang" not in g:
        setting = language_setting()
        if setting in SUPPORTED:
            g.ui_lang = setting
        elif not request.accept_languages:
            g.ui_lang = "pt"
        else:
            g.ui_lang = request.accept_languages.best_match(SUPPORTED, default="en")
    return g.ui_lang


def gettext(text: str, **values) -> str:
    """Traduz `text` (em português) para o idioma atual. `values` preenche `{nome}` no texto."""
    if not text:
        return text
    translated = text if current_language() == "pt" else catalog("en").get(text, text)
    return translated.format(**values) if values else translated


def gettext_html(text: str, **values) -> Markup:
    """Como `gettext`, para textos com HTML próprio (ex.: `<code>`). Os valores são escapados."""
    safe_values = {k: Markup.escape(v) for k, v in values.items()}
    return Markup(gettext(text, **safe_values))


def init_app(app) -> None:
    app.jinja_env.globals["_"] = gettext
    app.jinja_env.globals["_html"] = gettext_html

    @app.context_processor
    def _inject_language():
        lang = current_language()
        return {"ui_lang": lang, "ui_html_lang": HTML_LANG[lang], "ui_lang_setting": language_setting()}
