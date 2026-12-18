"""Orquestrador de Seleção de Clipes por IA (Fase 3):
Gemini -> OpenAI -> Anthropic -> NVIDIA NIM -> Regras Locais Determinísticas.

Se NENHUMA chave de API estiver configurada, cai automaticamente para as
regras locais (segmentation.py) sem realizar chamadas externas.

Issue #5: se há chave configurada mas todos os provedores falham, o
fallback para as regras locais NÃO é silencioso. ``select_clips()``
devolve um ``SelectionOutcome`` dizendo qual motor escolheu os clipes
(``ai``/``local``/``local_fallback``), qual provedor respondeu e por que
cada provedor anterior falhou — sem vazar chave nem corpo de resposta.
``suggest_clips()`` continua existindo como API legada (só a lista).
"""
import json
import logging
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .providers.base import ProviderError, ProviderResponseInvalid
from .providers.gemini import GeminiProvider
from .providers.openai import OpenAIProvider
from .providers.anthropic import AnthropicProvider
from .providers.nvidia_nim import NvidiaNimProvider
from .redaction import redact, register_secrets
from .segmentation import generate_candidate_clips, snap_to_nearest_boundaries, categorize_local_text
from . import db
from .config import config

logger = logging.getLogger(__name__)

MIN_LOCAL_CLIP_SCORE = 5.0

ENGINE_AI = "ai"                          # clipes vieram de um provedor de IA
ENGINE_LOCAL = "local"                    # sem chave: local é o esperado
ENGINE_LOCAL_FALLBACK = "local_fallback"  # havia chave e todos falharam: AVISAR

_PROVIDER_LABELS = {
    "gemini": "Gemini",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "nvidia_nim": "NVIDIA NIM",
}

# Motivo curto e seguro para a tela quando o provedor não deu um motivo
# melhor (error.code/status do corpo, ver providers/base.py). Note que
# 400/429 significam coisas diferentes por provedor (chave inválida no
# Gemini é 400/API_KEY_INVALID; saldo no Anthropic é 400; cota no
# OpenAI é 429/insufficient_quota) — por isso o motivo do corpo manda.
_HTTP_REASONS = {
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
}
_STATUS_IN_MESSAGE = re.compile(r"(?i)\b(?:http|status(?:_code)?|code)\s*[:=]?\s*([45]\d{2})\b")


@dataclass(frozen=True)
class ProviderFailure:
    label: str
    reason: str               # curto, sanitizado, seguro para UI/banco
    kind: str                 # http|timeout|network|invalid_response|empty|provider_error|error
    status: int | None = None
    detail: str = ""          # sanitizado; só para log

    def short(self) -> str:
        suffix = f" (HTTP {self.status})" if self.status else ""
        return f"{self.label}: {self.reason}{suffix}"


@dataclass
class SelectionOutcome:
    clips: list
    engine: str
    provider: str | None = None
    failures: list = field(default_factory=list)

    @property
    def warning_text(self) -> str | None:
        if not self.failures:
            return None
        return _truncate("; ".join(failure.short() for failure in self.failures), 400)

    def to_job_fields(self) -> dict:
        """Campos do job (db.update_job). O aviso fica fora de ``error``:
        o job concluiu com degradação, não falhou."""
        return {
            "selection_engine": self.engine,
            "selection_provider": self.provider,
            "selection_warning": self.warning_text,
        }


def _truncate(text, limit: int) -> str:
    text = "".join(ch for ch in " ".join(str(text).split()) if ch.isprintable())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _label(name) -> str:
    raw = str(name or "").strip()
    return _PROVIDER_LABELS.get(raw.lower(), raw or "IA")


def _exception_chain(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _http_status(exc) -> int | None:
    """Status HTTP da falha, só >= 400 (um 200 na cadeia não é erro)."""
    for item in _exception_chain(exc):
        for obj in (item, getattr(item, "response", None)):
            value = getattr(obj, "status_code", None) if obj is not None else None
            if isinstance(value, int) and not isinstance(value, bool) and 400 <= value <= 599:
                return value
        match = _STATUS_IN_MESSAGE.search(str(item))
        if match:
            return int(match.group(1))
    return None


def _classify_failure(label: str, exc: BaseException, secrets) -> ProviderFailure:
    detail = _truncate(redact(f"{type(exc).__name__}: {exc}", secrets), 300)
    status = _http_status(exc)
    if status:
        reason = getattr(exc, "reason", None) or _HTTP_REASONS.get(status) or (
            "erro no provedor" if status >= 500 else "requisição recusada")
        return ProviderFailure(label, _truncate(redact(reason, secrets), 120),
                               "http", status, detail)
    chain = list(_exception_chain(exc))
    names = {cls.__name__ for item in chain for cls in type(item).__mro__}
    if any(isinstance(item, TimeoutError) for item in chain) or any("Timeout" in n for n in names):
        return ProviderFailure(label, "tempo de resposta esgotado", "timeout", None, detail)
    if any(isinstance(item, ConnectionError) for item in chain) or any("Connect" in n for n in names):
        return ProviderFailure(label, "falha de conexão", "network", None, detail)
    if isinstance(exc, ProviderResponseInvalid) or isinstance(exc, json.JSONDecodeError):
        return ProviderFailure(label, "resposta em formato inválido",
                               "invalid_response", None, detail)
    if isinstance(exc, ProviderError):
        reason = getattr(exc, "reason", None) or "provedor indisponível"
        return ProviderFailure(label, reason or "erro do provedor",
                               "provider_error", None, detail)
    # Bug nosso (TypeError de assinatura, KeyError...) não vira
    # "resposta inválida": fica visível como erro inesperado.
    return ProviderFailure(label, f"erro inesperado ({type(exc).__name__})",
                           "error", None, detail)


def _normalize_suggestions(raw) -> list[dict]:
    """Valida o retorno do provedor: lista de dicts com start/end/score
    numéricos finitos (formato real de providers/base.py). Qualquer outra
    coisa é resposta inválida do provedor, não crash do job."""
    if not isinstance(raw, list):
        raise ProviderResponseInvalid(
            f"esperava lista de sugestões, recebeu {type(raw).__name__}")
    normalized = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
            score = float(item.get("clip_score") or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(start) and math.isfinite(end) and end > start:
            normalized.append({
                **item,
                "start": start,
                "end": end,
                "clip_score": score if math.isfinite(score) else 0.0,
            })
    if raw and not normalized:
        raise ProviderResponseInvalid("nenhuma sugestão com start/end válidos")
    return normalized


def local_candidate_to_suggestion(candidate) -> dict:
    words_preview = candidate.text.split()
    title_text = " ".join(words_preview[:6]).strip(".,!?;:")
    title = f"Clipe: {title_text.capitalize()}" if title_text else "Clipe sem título"
    hook = " ".join(words_preview[:12])
    cat = categorize_local_text(candidate.text)

    return {
        "start": candidate.start,
        "end": candidate.end,
        "title": title,
        "hook": hook,
        "justificativa": f"[{cat['label']}] Selecionado por regra local determinística.",
        "clip_score": MIN_LOCAL_CLIP_SCORE,
        "source": "local",
        "category": cat["category"],
        "category_label": cat["label"],
        "category_icon": cat["icon"],
        "category_badge_class": cat["badge_class"],
    }


def reconcile_suggestions(suggestions: list[dict], transcription: dict,
                           min_duration: float, max_duration: float,
                           tolerance: float = 2.5) -> list[dict]:
    """Snaps each suggestion to real word boundaries, drops anything that
    doesn't land near a valid boundary or falls outside the requested
    duration range after snapping, and removes overlapping duplicates
    (keeping the higher-scored clip)."""
    used_ranges: list[tuple[int, int]] = []
    reconciled = []

    for suggestion in sorted(suggestions, key=lambda s: -(s.get("clip_score") or 0.0)):
        snapped = snap_to_nearest_boundaries(transcription, suggestion["start"], suggestion["end"], tolerance)
        if snapped is None:
            logger.info("Descartando sugestao sem fronteira valida proxima: %s", suggestion)
            continue

        duration = snapped["end"] - snapped["start"]
        if duration < min_duration or duration > max_duration:
            logger.info("Descartando sugestao fora da duracao [%s, %s] apos snap: %.2fs",
                        min_duration, max_duration, duration)
            continue

        overlaps = any(
            not (snapped["word_end_index"] < used_start or snapped["word_start_index"] > used_end)
            for used_start, used_end in used_ranges
        )
        if overlaps:
            continue

        used_ranges.append((snapped["word_start_index"], snapped["word_end_index"]))
        reconciled.append({
            **suggestion,
            "start": snapped["start"],
            "end": snapped["end"],
        })

    reconciled.sort(key=lambda c: c["start"])
    return reconciled


def _clean(value):
    """Chave colada com espaço/quebra de linha vira 401 silencioso; e
    string vazia/só espaços conta como 'sem chave'."""
    if isinstance(value, str):
        return value.strip() or None
    return value or None


def select_clips(transcription: dict, min_duration: float, max_duration: float,
                 max_clips: int = 5, language: str = None,
                 gemini_api_key: str = None, nvidia_api_key: str = None,
                 openai_api_key: str = None, anthropic_api_key: str = None,
                 gemini_model: str = None, nvidia_model: str = None,
                 openai_model: str = None, anthropic_model: str = None) -> SelectionOutcome:
    """Como suggest_clips, mas informa o motor usado e as falhas (issue #5).

    Verifica se há chaves salvas no banco de dados SQLite (tabela settings)
    ou nas variáveis de ambiente. Se NENHUMA chave for configurada, roda
    100% local (engine=local, sem aviso). Se há chave e todos os
    provedores falham, roda local com engine=local_fallback e o motivo
    de cada falha em ``failures``/``warning_text``.
    """
    db_path = config.DB_PATH

    # Load API keys from settings DB first, falling back to arguments/env
    gemini_key = _clean(db.get_setting(db_path, "gemini_api_key", gemini_api_key or config.GEMINI_API_KEY))
    openai_key = _clean(db.get_setting(db_path, "openai_api_key", openai_api_key or os.getenv("OPENAI_API_KEY")))
    anthropic_key = _clean(db.get_setting(db_path, "anthropic_api_key", anthropic_api_key or os.getenv("ANTHROPIC_API_KEY")))
    nvidia_key = _clean(db.get_setting(db_path, "nvidia_nim_api_key", nvidia_api_key or config.NVIDIA_NIM_API_KEY))

    gemini_m = db.get_setting(db_path, "gemini_model", gemini_model or config.GEMINI_MODEL)
    openai_m = db.get_setting(db_path, "openai_model", openai_model or "gpt-4o-mini")
    anthropic_m = db.get_setting(db_path, "anthropic_model", anthropic_model or "claude-haiku-5-5")
    nvidia_m = db.get_setting(db_path, "nvidia_nim_model", nvidia_model or config.NVIDIA_NIM_MODEL)

    secrets = [key for key in (gemini_key, openai_key, anthropic_key, nvidia_key) if key]
    register_secrets(secrets)
    failures: list[ProviderFailure] = []

    # Construção dentro do try: provedor que nem constrói (SDK ausente,
    # erro de configuração) também é falha visível, não crash nem silêncio.
    provider_specs = [
        ("gemini", gemini_key, lambda: GeminiProvider(gemini_key, model=gemini_m)),
        ("openai", openai_key, lambda: OpenAIProvider(openai_key, model=openai_m)),
        ("anthropic", anthropic_key, lambda: AnthropicProvider(anthropic_key, model=anthropic_m)),
        ("nvidia_nim", nvidia_key, lambda: NvidiaNimProvider(nvidia_key, model=nvidia_m)),
    ]
    providers = []
    for name, key, build in provider_specs:
        if not key:
            continue
        try:
            providers.append(build())
        except Exception as exc:  # noqa: BLE001 - falha de provedor nunca derruba o job
            failure = _classify_failure(_label(name), exc, secrets)
            failures.append(failure)
            logger.warning("Provedor %s nao pode ser iniciado: %s | %s",
                           failure.label, failure.short(), failure.detail)
            logger.debug("Detalhe da falha ao iniciar %s", failure.label, exc_info=True)

    for provider in providers:
        label = _label(getattr(provider, "name", None))
        try:
            logger.info("Tentando selecao com provedor IA: %s", provider.name)
            raw_suggestions = provider.suggest_clips(
                transcription, min_duration, max_duration, max_clips, language)
        except Exception as exc:  # noqa: BLE001 - idem: degrada, não derruba
            failure = _classify_failure(label, exc, secrets)
            failures.append(failure)
            logger.warning("Provedor %s falhou: %s | %s",
                           label, failure.short(), failure.detail)
            logger.debug("Detalhe da falha do provedor %s", label, exc_info=True)
            continue
        try:
            reconciled = reconcile_suggestions(
                _normalize_suggestions(raw_suggestions),
                transcription, min_duration, max_duration)
        except Exception as exc:  # noqa: BLE001 - resposta torta também degrada
            failure = _classify_failure(label, exc, secrets)
            failures.append(failure)
            logger.warning("Provedor %s falhou: %s | %s",
                           label, failure.short(), failure.detail)
            logger.debug("Detalhe da falha do provedor %s", label, exc_info=True)
            continue
        if reconciled:
            for clip in reconciled:
                clip["source"] = provider.name
            return SelectionOutcome(reconciled[:max_clips], ENGINE_AI, label, failures)
        failures.append(ProviderFailure(label, "nenhum trecho válido na resposta", "empty"))
        logger.warning("Provedor %s respondeu mas nenhuma sugestao passou na reconciliacao",
                       provider.name)

    # O motor depende de chave configurada, não de provedor construído:
    # chave presente + nenhum provedor utilizável também é fallback.
    if secrets:
        engine = ENGINE_LOCAL_FALLBACK
        logger.warning(
            "Todos os provedores de IA falharam (%s); usando regras locais",
            "; ".join(failure.short() for failure in failures) or "sem provedor utilizável")
    else:
        engine = ENGINE_LOCAL
        logger.info("Nenhuma chave de API configurada — executando 100% OFFLINE / LOCAL")
    local_candidates = generate_candidate_clips(transcription, min_duration, max_duration, max_clips=max_clips)
    return SelectionOutcome(
        [local_candidate_to_suggestion(c) for c in local_candidates],
        engine, None, failures)


def suggest_clips(*args, on_fallback: Callable[[str], None] | None = None, **kwargs) -> list[dict]:
    """Mantém o aviso opcional da API legada só para a troca por regras locais."""
    outcome = select_clips(*args, **kwargs)
    if on_fallback and outcome.engine == ENGINE_LOCAL_FALLBACK and outcome.warning_text:
        on_fallback(outcome.warning_text)
    return outcome.clips


# Alias for backwards compatibility
suggest_clips_for_video = suggest_clips
