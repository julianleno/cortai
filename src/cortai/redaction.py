"""Redação de segredos para log, banco e HTML (issue #5).

Chaves de API aparecem em mensagens de erro de provedores — o caso
clássico é a URL do Gemini com ``?key=...``, que bibliotecas HTTP logam
e que exceções carregam na mensagem. Nada disso pode ir para o log, para
o banco (campo ``error``/``selection_warning`` do job) nem para a tela.

Uso:
- ``register_secrets([...])`` ao ler/salvar chaves: ``redact()`` passa a
  remover esses valores exatos mesmo fora dos padrões conhecidos.
- ``redact(texto)`` em qualquer texto de erro antes de gravar/exibir.
- ``install_log_redaction()`` uma vez na subida do app: redige toda
  mensagem de log na criação do registro, inclusive de bibliotecas
  (httpx) e de loggers com handlers próprios (werkzeug/uvicorn).
"""
from __future__ import annotations

import logging
import re

REDACTED = "[REDACTED]"

_PATTERNS = [
    # ?key=..., &api_key=..., ?access_token=... (URL do Gemini e afins)
    (re.compile(r"(?i)([?&](?:key|api_key|apikey|access_token|token)=)[^&\s\"'#]+"),
     r"\1" + REDACTED),
    # api_key='...', "api_key": "...", x-api-key: ..., authorization=...
    (re.compile(r"(?i)\b((?:x-goog-api-key|x-api-key|api[_-]?key|access_token|authorization)"
                r"[\"']?\s*[:=]\s*[\"']?(?:bearer\s+|basic\s+)?)[^\s\"',;}&]+"),
     r"\1" + REDACTED),
    # Authorization: Bearer/Basic xxx solto no texto
    (re.compile(r"(?i)\b((?:bearer|basic)\s+)[A-Za-z0-9._~+/=\-]{8,}"),
     r"\1" + REDACTED),
    # Formatos conhecidos de chave, mesmo sem contexto
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), REDACTED),          # Google/Gemini
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{12,}"), REDACTED),  # OpenAI/Anthropic
    (re.compile(r"\bnvapi-[A-Za-z0-9_\-]{12,}"), REDACTED),        # NVIDIA NIM
]

_registered_secrets: set[str] = set()


def register_secrets(secrets) -> None:
    """Registra valores exatos de chaves para ``redact()`` removê-los sempre."""
    for secret in secrets or ():
        if isinstance(secret, str) and len(secret.strip()) >= 8:
            _registered_secrets.add(secret.strip())


def redact(text, secrets=()) -> str:
    """Remove segredos de ``text``. ``None`` vira ``""`` — quem grava no
    banco deve preservar ``None`` antes de chamar (ver db.update_job)."""
    text = "" if text is None else str(text)
    for secret in list(secrets or ()) + sorted(_registered_secrets):
        if isinstance(secret, str) and len(secret) >= 8:
            text = text.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _redact_value(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


_installed = False


def install_log_redaction() -> None:
    """Redige msg/args de todo LogRecord na criação (idempotente).

    Via ``setLogRecordFactory`` — e não filtro de handler — porque pega
    também loggers com ``propagate=False`` e handlers próprios
    (werkzeug/uvicorn) e handlers criados depois. ``exc_info`` é mantido
    (outros handlers, ex.: Sentry, continuam vendo a exceção); só os
    argumentos textuais da exceção são redigidos, pois é deles que o
    traceback formatado tira a mensagem.
    """
    global _installed
    if _installed:
        return
    _installed = True
    previous_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous_factory(*args, **kwargs)
        try:
            if record.args:
                # Formata primeiro: redigir o template destruiria os
                # placeholders (%s viraria [REDACTED] em "?key=%s") e o
                # getMessage() quebraria com args sobrando.
                record.msg = redact(record.getMessage())
                record.args = ()
            elif isinstance(record.msg, str):
                record.msg = redact(record.msg)
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                if exc.args:
                    exc.args = tuple(_redact_value(arg) for arg in exc.args)
        except Exception:  # noqa: BLE001 - logging nunca pode quebrar o app
            pass
        return record

    logging.setLogRecordFactory(factory)
