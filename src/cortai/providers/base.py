"""Provider-agnostic contract for clip-suggestion intelligence (Fase 3).

CLAUDE.md requires the AI layer to be a swappable abstraction that never
gets treated as an operational result until its response passes schema
validation, and that failures degrade to a controlled fallback instead of
crashing the job.
"""
import json

from ..redaction import redact


def _error_code_from_body(body_text: str) -> str:
    """error.status/code/type do corpo JSON do provedor, se houver.

    É isso que distingue, por exemplo, Gemini 400/API_KEY_INVALID
    (chave inválida), OpenAI 429/insufficient_quota (sem créditos) e
    Anthropic 400 de saldo baixo — o status HTTP sozinho não distingue.
    """
    try:
        body = json.loads(body_text or "")
    except (ValueError, TypeError):
        return ""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if not isinstance(error, dict):
        return ""
    parts = []
    for field in ("status", "code", "type", "message"):
        value = error.get(field)
        if isinstance(value, str) and value:
            parts.append(value)
    # Gemini põe o motivo fino em error.details[].reason (API_KEY_INVALID)
    details = error.get("details")
    if isinstance(details, list):
        for detail in details:
            if isinstance(detail, dict) and isinstance(detail.get("reason"), str):
                parts.append(detail["reason"])
    return " ".join(parts)


def http_error_reason(status_code: int, body_text: str = "") -> str:
    """Motivo curto (pt-BR) e seguro para UI a partir de status + corpo."""
    code = _error_code_from_body(body_text).lower()
    if any(marker in code for marker in (
            "api_key_invalid", "invalid_api_key", "authentication",
            "invalid x-api-key", "api key not valid", "permission_denied")):
        return "chave de API inválida"
    if "resource_exhausted" in code or ("rate" in code and "limit" in code):
        return "limite de uso ou cota atingida"
    if any(marker in code for marker in (
            "insufficient_quota", "credit balance", "billing", "quota")):
        return "créditos esgotados"
    if "not_found" in code or "model" in code and status_code == 404:
        return "modelo não encontrado"
    return {
        400: "requisição rejeitada pelo provedor",
        401: "chave de API inválida",
        402: "créditos esgotados",
        403: "acesso negado",
        404: "modelo não encontrado",
        408: "tempo de resposta esgotado",
        413: "transcrição grande demais",
        429: "limite de uso ou cota atingida",
        500: "erro interno do provedor",
        502: "provedor indisponível",
        503: "provedor indisponível",
        504: "tempo de resposta esgotado no provedor",
        529: "provedor sobrecarregado",
    }.get(status_code, "erro no provedor" if status_code >= 500 else "requisição recusada")


class ProviderError(Exception):
    """Base class for all provider failures (network, auth, invalid response).

    ``status_code``/``reason`` (issue #5): status HTTP e motivo curto e
    seguro para a tela, extraídos sem exibir o corpo da resposta nem a
    chave. Quem captura (clip_selection) usa os dois para avisar o
    usuário quando a seleção cai para as regras locais.
    """

    def __init__(self, message: str = "", *, status_code: int | None = None,
                 reason: str | None = None):
        super().__init__(redact(message))
        self.status_code = status_code
        self.reason = reason


class ProviderUnavailable(ProviderError):
    """Provider could not be reached or is not configured (e.g. missing API key)."""


class ProviderResponseInvalid(ProviderError):
    """Provider responded, but the payload failed schema validation."""


REQUIRED_CLIP_FIELDS = ("start", "end", "title", "hook", "justificativa", "clip_score")


def validate_clip_suggestions_schema(payload: dict) -> list[dict]:
    """Validates the provider-agnostic clip-suggestion schema.

    Expected shape: {"clips": [{"start": number, "end": number, "title": str,
    "hook": str, "justificativa": str, "clip_score": number}, ...]}

    Never raises on a malformed individual item — that item is dropped and
    counted as invalid, since one bad suggestion must not fail the whole
    provider response. Raises ProviderResponseInvalid only if the payload
    has no usable structure at all (e.g. not a dict, or no valid clips).
    """
    if not isinstance(payload, dict) or "clips" not in payload:
        raise ProviderResponseInvalid(f"Resposta sem chave 'clips': {redact(repr(payload))[:200]}")

    raw_clips = payload["clips"]
    if not isinstance(raw_clips, list):
        raise ProviderResponseInvalid(f"'clips' nao e uma lista: {redact(repr(raw_clips))[:200]}")

    valid_clips = []
    for item in raw_clips:
        if not isinstance(item, dict):
            continue
        if not all(field in item for field in REQUIRED_CLIP_FIELDS):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
            clip_score = float(item["clip_score"])
        except (TypeError, ValueError):
            continue
        if start < 0 or end <= start:
            continue
        if not (0 <= clip_score <= 10):
            continue
        if not isinstance(item["title"], str) or not isinstance(item["hook"], str) \
                or not isinstance(item["justificativa"], str):
            continue

        valid_clips.append({
            "start": start,
            "end": end,
            "title": item["title"].strip(),
            "hook": item["hook"].strip(),
            "justificativa": item["justificativa"].strip(),
            "clip_score": clip_score,
        })

    if not valid_clips:
        raise ProviderResponseInvalid("Nenhum clipe valido na resposta apos validacao de schema")

    return valid_clips
