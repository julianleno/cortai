# CLAUDE.md — Cortaí

App desktop local-first (Python/Flask) que transforma vídeos longos em clipes verticais 9:16 e horizontais 16:9 legendados. Open source (GPL-3.0), repositório público `julianleno/cortai`. Memória de trabalho entre sessões: `ORCHESTRATOR.md`.

## Stack
- Python 3.12 (`.python-version`), pacote em `src/cortai/`, instalado com `pip install -e .`.
- Flask + templates Jinja (`src/cortai/templates/`), janela própria no Windows via pywebview.
- SQLite (`storage/cortai.db`, caminho em `DB_PATH`).
- faster-whisper (transcrição), FFmpeg/ffprobe (vídeo), yt-dlp (YouTube), OpenCV + YuNet (rosto).
- IA opcional para escolher trechos: `src/cortai/providers/` (Gemini, OpenAI, Anthropic, NVIDIA NIM), com fallback local.
- i18n: `src/cortai/i18n.py` + `src/cortai/locales/en/*.json` (pt-BR é o texto-fonte).

## Comandos (Windows, a partir da raiz)
- Rodar: `.venv\Scripts\python -m cortai` (ou `start.bat`). `CORTAI_JANELA=0` usa o navegador em http://127.0.0.1:5000.
- Testes: `.venv\Scripts\python -m pytest -q` (~40 s; usa banco temporário via `tests/conftest.py`).
- Lint: `black src tests` / `flake8 src tests`. **Não está aplicado hoje** (sem config; black reformataria 56 arquivos, flake8 acusa ~1.400 itens). Não reformate arquivos inteiros num PR de outra coisa.
- Build do .exe: `python build_exe.py` → `dist\Cortai.exe` (PyInstaller; gera `cortai.spec`, ignorado no git).

## CI / release
- `.github/workflows/tests.yml`: pytest no Ubuntu com FFmpeg, em push na `main` e em PR. Não roda lint.
- `.github/workflows/boas-vindas.yml`: comenta na primeira issue/PR de cada pessoa.
- Release manual (README, "Publicar uma release"): subir `version` em `pyproject.toml` e `__version__` em `src/cortai/__init__.py`, gerar o .exe, criar release `vX.Y.Z` com o anexo exato `Cortai.exe`. As notas da release viram o aviso de atualização no app (`updater.py`).
- Não há deploy de servidor: o produto é distribuído como .exe e código-fonte.
- Site cortai.xyz: repositório separado `cortai-site` (pasta ao lado, `../cortai-site`; `index.html` estático + `CNAME`). O botão de download aponta para `releases/latest/download/Cortai.exe`, então cada release nova já aparece no site sem mudança lá.

## Convenções
- Textos, commits e PRs em pt-BR. Decisões de arquitetura em `DECISIONS.md` (ADRs).
- Texto de interface vai em `{{ _('texto em português') }}`, e a tradução em `locales/en/*.json`. `tests/test_i18n.py::test_every_marked_text_has_english` falha se faltar.
- Bug corrigido → teste que falharia sem a correção (CONTRIBUTING).
- Contribuidores aceitos entram em "Quem já contribuiu" no README.

## Segurança
- `.env` está no `.gitignore` (assim como `storage/*`, `dist/`, `build/`, vídeos e `*.spec`). Chaves de API também podem ficar no SQLite via tela Configurações.
- `FLASK_HOST` deve ficar em `127.0.0.1`.
