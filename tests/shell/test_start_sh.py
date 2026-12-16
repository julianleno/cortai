import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"}, reason="start.sh targets Linux and macOS"
)


@pytest.mark.parametrize(
    ("venv_version", "expected_returncode"),
    [("3.11.9", 1), ("3.12.0", 0)],
)
def test_start_sh_checks_python_version_created_by_uv(
    tmp_path: Path, venv_version: str, expected_returncode: int
) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required to test start.sh")

    repository = Path(__file__).resolve().parents[2]
    script = tmp_path / "start.sh"
    shutil.copy2(repository / "start.sh", script)
    shutil.copy2(repository / ".env.example", tmp_path / ".env.example")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()

    stubs = {
        "python3": """#!/bin/sh
if [ "$1" = "--version" ]; then
    printf 'Python 3.12.0\\n'
fi
exit 0
""",
        "ffmpeg": "#!/bin/sh\nexit 0\n",
        "ffprobe": "#!/bin/sh\nexit 0\n",
        "lsof": "#!/bin/sh\nexit 1\n",
        "uv": """#!/bin/sh
case "$1" in
    venv)
        mkdir -p .venv/bin
        cat > .venv/bin/python <<'PYTHON'
#!/bin/sh
if [ "$1" = "--version" ]; then
    printf 'Python %s\\n' "$CORTAI_VENV_PYTHON_VERSION"
    exit 0
fi
if [ "$1" = "-c" ]; then
    [ "$CORTAI_VENV_PYTHON_VERSION" = "3.12.0" ]
    exit $?
fi
exit 0
PYTHON
        chmod +x .venv/bin/python
        ;;
    pip)
        exit 0
        ;;
esac
""",
    }
    for name, contents in stubs.items():
        stub = fake_bin / name
        stub.write_text(contents, encoding="utf-8")
        stub.chmod(0o755)

    environment = os.environ.copy()
    environment["PATH"] = os.pathsep.join((str(fake_bin), "/usr/bin", "/bin"))
    environment["CORTAI_VENV_PYTHON_VERSION"] = venv_version
    result = subprocess.run(
        [bash, str(script)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == expected_returncode
    if venv_version == "3.11.9":
        assert "Python 3.11.9" in output
        assert "uv python pin 3.12" in output
        assert "Dependências instaladas" not in output
    else:
        assert "OK: Ambiente virtual pronto" in output
