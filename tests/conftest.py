import os
import sys
import tempfile

import pytest

# Antes de importar o cortai: app.py roda init_db(recover_orphans=True) na importação, e isso marcaria
# como interrompidos os projetos em andamento no banco real de quem roda os testes.
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="cortai-testes-"), "cortai.db")

from cortai import db  # noqa: E402


@pytest.fixture(autouse=True)
def _banco_temporario(tmp_path_factory, monkeypatch):
    """Nenhum teste usa o banco real (storage/cortai.db) nem as pastas reais de storage/.

    No banco ficam as chaves de IA de quem roda os testes; em downloads/, output/ e temp/ ficam os vídeos.
    Os módulos guardam o objeto `config` da primeira importação, então os caminhos são trocados em cada um.
    Testes que criam o próprio banco ou as próprias pastas no setUp continuam livres para sobrescrever.
    """
    db_file = str(tmp_path_factory.mktemp("banco") / "cortai.db")  # fora do tmp_path do teste
    caminhos = {"DB_PATH": db_file}
    for chave in ("YTDLP_OUTDIR", "OUTPUT_DIR", "TEMP_DIR"):
        caminhos[chave] = str(tmp_path_factory.mktemp(chave.lower()))
    for chave, valor in caminhos.items():
        monkeypatch.setenv(chave, valor)
    monkeypatch.setenv("CORTAI_PREPARO", "0")  # a tela de preparação não intercepta a home nos testes
    for name, module in list(sys.modules.items()):
        if not name.startswith("cortai"):
            continue  # getattr em módulos de terceiros pode disparar imports preguiçosos
        cfg = getattr(module, "config", None)
        if hasattr(cfg, "DB_PATH"):
            for chave, valor in caminhos.items():
                monkeypatch.setattr(cfg, chave, valor)
    db.init_db(db_file)
