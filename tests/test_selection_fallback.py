"""Issue #5: fallback de IA para regras locais nunca é silencioso,
e chave de API nunca vaza para log, banco ou HTML."""
import json
import logging
import os
import tempfile
import unittest
from unittest import mock

from cortai import clip_selection, db
from cortai.config import config
from cortai.providers.base import ProviderError, ProviderUnavailable
from cortai.providers.gemini import GeminiProvider
from cortai.providers.nvidia_nim import NvidiaNimProvider
from cortai.redaction import install_log_redaction, redact, register_secrets

FIXTURE_PATH = os.path.join(os.path.dirname(__file__), "fixtures", "flite_sample_transcript.json")
FAKE_KEY = "AIzaSyFAKEFAKEFAKEFAKEFAKEFAKE12345"
GOOD_CLIPS = [{"start": 0.2, "end": 5.3, "title": "T", "hook": "H",
               "justificativa": "J", "clip_score": 8.0}]


def _transcription() -> dict:
    with open(FIXTURE_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


class TestSelectClipsOutcome(unittest.TestCase):
    """Assinaturas reais: select_clips(transcription, min, max, ...,
    gemini_api_key=..., nvidia_api_key=...) e provider.suggest_clips(
    transcription, min, max, max_clips, language) -> list[dict]."""

    def setUp(self):
        self.transcription = _transcription()
        # Nenhuma chave vinda de env/config/settings interfere: cada
        # teste declara exatamente as chaves que quer.
        patchers = [
            mock.patch.object(config, "GEMINI_API_KEY", None),
            mock.patch.object(config, "NVIDIA_NIM_API_KEY", None),
            mock.patch.dict(os.environ, {}, clear=False),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("ANTHROPIC_API_KEY", None)

    def _select(self, **kwargs):
        return clip_selection.select_clips(
            self.transcription, min_duration=1.0, max_duration=6.0, **kwargs)

    def test_sem_chave_local_sem_aviso(self):
        outcome = self._select()
        self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL)
        self.assertIsNone(outcome.warning_text)
        self.assertTrue(all(c["source"] == "local" for c in outcome.clips))

    def test_chave_com_espacos_conta_como_sem_chave(self):
        outcome = self._select(gemini_api_key="  \n ")
        self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL)

    def test_gemini_chave_invalida_fallback_visivel(self):
        erro = ProviderUnavailable(
            "Gemini respondeu 400: API_KEY_INVALID",
            status_code=400, reason="chave de API inválida")
        with mock.patch.object(GeminiProvider, "suggest_clips", side_effect=erro):
            outcome = self._select(gemini_api_key=FAKE_KEY)
        self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL_FALLBACK)
        self.assertEqual(outcome.warning_text,
                         "Gemini: chave de API inválida (HTTP 400)")
        self.assertTrue(all(c["source"] == "local" for c in outcome.clips))
        fields = outcome.to_job_fields()
        self.assertEqual(fields["selection_engine"], "local_fallback")
        self.assertIsNone(fields["selection_provider"])

    def test_falha_parcial_usa_ia_e_avisa(self):
        erro = ProviderUnavailable("boom", status_code=503,
                                   reason="provedor indisponível")
        with mock.patch.object(GeminiProvider, "suggest_clips", side_effect=erro), \
             mock.patch.object(NvidiaNimProvider, "suggest_clips", return_value=GOOD_CLIPS):
            outcome = self._select(gemini_api_key=FAKE_KEY,
                                   nvidia_api_key="nvapi-fakefakefake")
        self.assertEqual(outcome.engine, clip_selection.ENGINE_AI)
        self.assertEqual(outcome.provider, "NVIDIA NIM")
        self.assertIn("Gemini", outcome.warning_text)

    def test_chave_na_url_nao_vaza_para_aviso_nem_log(self):
        erro = ProviderUnavailable(
            f"400 Client Error for url: https://generativelanguage.googleapis.com"
            f"/v1beta/models/m:generateContent?key={FAKE_KEY}",
            status_code=400, reason="chave de API inválida")
        with mock.patch.object(GeminiProvider, "suggest_clips", side_effect=erro):
            with self.assertLogs("cortai.clip_selection", level="WARNING") as logs:
                outcome = self._select(gemini_api_key=FAKE_KEY)
        for texto in (outcome.warning_text, outcome.failures[0].detail,
                      "\n".join(logs.output)):
            self.assertNotIn(FAKE_KEY, texto)

    def test_construtor_que_levanta_vira_fallback(self):
        with mock.patch.object(clip_selection, "GeminiProvider",
                               side_effect=RuntimeError("SDK ausente")):
            outcome = self._select(gemini_api_key=FAKE_KEY)
        self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL_FALLBACK)
        self.assertEqual(outcome.failures[0].label, "Gemini")

    def test_typeerror_nao_vira_resposta_invalida(self):
        with mock.patch.object(GeminiProvider, "suggest_clips",
                               side_effect=TypeError("assinatura errada")):
            outcome = self._select(gemini_api_key=FAKE_KEY)
        self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL_FALLBACK)
        self.assertEqual(outcome.failures[0].kind, "error")

    def test_resposta_malformada_vira_fallback(self):
        for raw in (None, {"clips": GOOD_CLIPS}, "texto", [{"start": "x"}]):
            with self.subTest(raw=raw):
                with mock.patch.object(GeminiProvider, "suggest_clips", return_value=raw):
                    outcome = self._select(gemini_api_key=FAKE_KEY)
                self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL_FALLBACK)
                self.assertEqual(outcome.failures[0].kind, "invalid_response")

    def test_sem_sugestao_valida_vira_fallback(self):
        with mock.patch.object(GeminiProvider, "suggest_clips", return_value=[]):
            outcome = self._select(gemini_api_key=FAKE_KEY)
        self.assertEqual(outcome.engine, clip_selection.ENGINE_LOCAL_FALLBACK)
        self.assertEqual(outcome.failures[0].kind, "empty")

    def test_status_200_nao_vira_erro_http(self):
        erro = ProviderError("algo estranho", status_code=200)
        with mock.patch.object(GeminiProvider, "suggest_clips", side_effect=erro):
            outcome = self._select(gemini_api_key=FAKE_KEY)
        self.assertEqual(outcome.failures[0].kind, "provider_error")
        self.assertIsNone(outcome.failures[0].status)

    def test_api_legada_retorna_lista(self):
        self.assertIsInstance(self._select().clips, list)
        with mock.patch.object(config, "GEMINI_API_KEY", None):
            resultado = clip_selection.suggest_clips(
                self.transcription, min_duration=1.0, max_duration=6.0)
        self.assertIsInstance(resultado, list)


class TestRedaction(unittest.TestCase):
    def test_padroes_conhecidos(self):
        casos = [
            f"https://x/y?key={FAKE_KEY}&alt=json",
            "Authorization: Bearer abcdefghijklmnop",
            "Authorization: Basic abcdefghijklmnop",
            f"x-goog-api-key: {FAKE_KEY}",
            '{"api_key": "segredo-segredo-segredo"}',
            "api_key='segredo-segredo-segredo'",
            "nvapi-ABCDEFGHIJKLMNOP",
            "sk-ant-ABCDEFGHIJKLMNOP",
        ]
        for texto in casos:
            with self.subTest(texto=texto):
                saida = redact(texto)
                self.assertIn("[REDACTED]", saida)
                self.assertNotIn(FAKE_KEY, saida)
                self.assertNotIn("abcdefghijklmnop", saida)
                self.assertNotIn("segredo-segredo", saida)

    def test_segredo_registrado_fora_dos_padroes(self):
        register_secrets(["chave-fora-do-padrao-123"])
        self.assertNotIn("chave-fora-do-padrao-123",
                         redact("falhou com chave-fora-do-padrao-123 aqui"))

    def test_log_de_biblioteca_e_redigido(self):
        install_log_redaction()
        registros = []

        class Coletor(logging.Handler):
            def emit(self, record):
                registros.append(self.format(record))

        logger = logging.getLogger("httpx.teste-redacao")
        logger.handlers = [Coletor()]
        logger.propagate = False  # handler próprio, como werkzeug/uvicorn
        logger.setLevel(logging.INFO)
        logger.info("HTTP Request: POST https://g/x?key=%s", FAKE_KEY)
        self.assertEqual(len(registros), 1)
        self.assertNotIn(FAKE_KEY, registros[0])
        self.assertIn("[REDACTED]", registros[0])


class TestProviderHttpErrors(unittest.TestCase):
    def test_gemini_chave_vai_no_header_e_erro_tem_status_e_motivo(self):
        corpo = {"error": {"status": "INVALID_ARGUMENT",
                           "message": "API key not valid. Please pass a valid API key.",
                           "details": [{"reason": "API_KEY_INVALID"}]}}
        response = mock.Mock(status_code=400, text=json.dumps(corpo))
        with mock.patch("cortai.providers.gemini.httpx.post",
                        return_value=response) as post:
            with self.assertRaises(ProviderUnavailable) as ctx:
                GeminiProvider(FAKE_KEY).suggest_clips(_transcription(), 1.0, 6.0)
        kwargs = post.call_args.kwargs
        self.assertNotIn("params", kwargs)
        self.assertEqual(kwargs["headers"]["x-goog-api-key"], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, post.call_args.args[0])
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.reason, "chave de API inválida")
        self.assertNotIn(FAKE_KEY, str(ctx.exception))

    def test_openai_sem_creditos(self):
        from cortai.providers.openai import OpenAIProvider
        corpo = {"error": {"code": "insufficient_quota",
                           "message": "You exceeded your current quota"}}
        response = mock.Mock(status_code=429, text=json.dumps(corpo))
        with mock.patch("cortai.providers.openai.httpx.post", return_value=response):
            with self.assertRaises(ProviderError) as ctx:
                OpenAIProvider("sk-fakefakefakefake").suggest_clips(
                    _transcription(), 1.0, 6.0)
        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.reason, "créditos esgotados")


class TestDbSelectionFields(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "cortai.db")
        db.init_db(self.db_path)
        db.create_job(self.db_path, "job-1", "https://youtu.be/abc", "0", "10")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.test_dir)

    def test_aviso_sobrevive_a_conclusao_e_error_none_continua_none(self):
        db.update_job(self.db_path, "job-1",
                      selection_engine="local_fallback",
                      selection_warning=f"Gemini: chave inválida ?key={FAKE_KEY}")
        db.update_job(self.db_path, "job-1", status="completed", error=None)
        job = db.get_job(self.db_path, "job-1")
        self.assertEqual(job["selection_engine"], "local_fallback")
        self.assertNotIn(FAKE_KEY, job["selection_warning"])
        self.assertIsNone(job["error"])

    def test_erro_gravado_sem_chave(self):
        db.update_job(self.db_path, "job-1", status="failed",
                      error=f"falhou https://g/x?key={FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, db.get_job(self.db_path, "job-1")["error"])

    def test_ultimo_job_de_selecao(self):
        self.assertIsNone(db.get_last_selection_job(self.db_path))
        db.update_job(self.db_path, "job-1", selection_engine="ai",
                      selection_provider="Gemini")
        ultimo = db.get_last_selection_job(self.db_path)
        self.assertEqual(ultimo["id"], "job-1")
        self.assertEqual(ultimo["selection_provider"], "Gemini")


class TestStatusPageWarning(unittest.TestCase):
    def test_aviso_anterior_sem_motor_continua_visivel(self):
        from cortai import app as app_module
        db.create_job(config.DB_PATH, "legado", "https://youtu.be/abc", "0", "10")
        db.update_job(config.DB_PATH, "legado", status="completed",
                      selection_warning="gemini: HTTP 402, créditos esgotados")
        pagina = app_module.app.test_client().get(
            "/status/legado", headers={"Accept-Language": "pt-BR"}).get_data(as_text=True)
        self.assertIn("O motor local foi usado", pagina)
        self.assertEqual(pagina.count("HTTP 402"), 1)

    def test_status_mostra_aviso_de_fallback_sem_chave(self):
        from cortai import app as app_module
        app_module.app.config["TESTING"] = True
        db.create_job(config.DB_PATH, "job-fallback", "https://youtu.be/abc", "0", "10")
        db.update_job(config.DB_PATH, "job-fallback", status="completed",
                      selection_engine="local_fallback",
                      selection_warning=f"Gemini: chave de API inválida (HTTP 400) ?key={FAKE_KEY}")
        pagina = app_module.app.test_client().get(
            "/status/job-fallback",
            headers={"Accept-Language": "pt-BR"}).get_data(as_text=True)
        self.assertIn("A IA não respondeu", pagina)
        self.assertIn("regras locais", pagina)
        self.assertNotIn(FAKE_KEY, pagina)
        self.assertEqual(pagina.count("HTTP 400"), 1)
        client = app_module.app.test_client()
        status = client.get("/api/status/job-fallback").get_json()
        self.assertEqual(status["selection_engine"], "local_fallback")
        self.assertNotIn(FAKE_KEY, status["selection_warning"])
        db.set_setting(config.DB_PATH, "gemini_api_key", FAKE_KEY)
        with mock.patch.object(app_module.preparo, "needs_setup", return_value=False):
            home = client.get("/", headers={"Accept-Language": "pt-BR"}).get_data(as_text=True)
        self.assertIn("o último corte usou regras locais", home)
        self.assertNotIn(FAKE_KEY, home)
        self.assertIn('data-case="titlecase"', home)


if __name__ == "__main__":
    unittest.main()
