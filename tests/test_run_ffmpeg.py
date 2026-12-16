"""_run_ffmpeg: mesmo contrato do .run() do ffmpeg-python, mas interrompível pelo job."""

import shutil
import subprocess
import time

import ffmpeg
import pytest

from cortai import core

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg não está no PATH")


@pytest.fixture(autouse=True)
def _sem_cancelamento():
    core.set_cancel_check(None)
    yield
    core.set_cancel_check(None)


def _testsrc(duration, realtime=False):
    extra = {"re": None} if realtime else {}
    return ffmpeg.input(f"testsrc2=duration={duration}", f="lavfi", **extra).output("-", f="null")


def test_sucesso_devolve_stdout_e_stderr():
    out, err = core._run_ffmpeg(_testsrc(0.2))
    assert out == b""
    assert b"testsrc2" in err


def test_erro_levanta_ffmpeg_error_com_stderr(tmp_path):
    with pytest.raises(ffmpeg.Error) as info:
        core._run_ffmpeg(ffmpeg.input(str(tmp_path / "nao-existe.mp4")).output(str(tmp_path / "x.mp4")))
    assert b"nao-existe.mp4" in info.value.stderr


def test_cancelamento_mata_o_ffmpeg(monkeypatch):
    processos = []
    popen = subprocess.Popen

    def registra(*args, **kwargs):
        processos.append(popen(*args, **kwargs))
        return processos[-1]

    monkeypatch.setattr(ffmpeg._run.subprocess, "Popen", registra)
    inicio = time.monotonic()
    consultas = []

    def cancelado():
        consultas.append(time.monotonic())
        return time.monotonic() - inicio > 0.5

    core.set_cancel_check(cancelado)
    with pytest.raises(core.RenderCancelled):
        core._run_ffmpeg(_testsrc(60, realtime=True))  # -re: levaria 60 s sem cancelar

    assert time.monotonic() - inicio < 5
    assert processos[0].poll() is not None
    assert len(consultas) <= 4  # no máximo ~2 consultas ao banco por segundo
