"""Script di installazione e verifica delle librerie."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scada_core import verifica_installazione

ROOT = Path(__file__).resolve().parents[1]


def test_verifica_reports_missing_libraries(monkeypatch, capsys):
    monkeypatch.setattr(verifica_installazione, "LIBRARIES",
                        [("yaml", "PyYAML", "configurazione"), ("modulo_che_non_esiste", "fantasma", "prova")])
    assert verifica_installazione.main([]) == 1
    out = capsys.readouterr().out
    assert "PyYAML" in out and "fantasma" in out and "manca" in out and "ModuleNotFoundError" in out
    assert {d for d, *_ in verifica_installazione.check(dev=True)} >= {"PyYAML", "pytest"}


def test_driver_libraries_are_checked():
    names = {dist for _m, dist, _p in verifica_installazione.LIBRARIES}
    assert {"asyncua", "pycomm3", "pyserial", "python-can", "PySide6-Essentials", "aiomysql"} <= names


@pytest.mark.skipif(shutil.which("bash") is None, reason="serve bash")
def test_shell_scripts_syntax_and_help():
    for script in ("installa.sh", "scada.sh"):
        subprocess.run(["bash", "-n", str(ROOT / script)], check=True)
    result = subprocess.run(["bash", str(ROOT / "installa.sh"), "--help"], capture_output=True, text=True, check=True)
    assert "--verifica" in result.stdout and "--can IF:BITRATE" in result.stdout
    bad = subprocess.run(["bash", str(ROOT / "installa.sh"), "--boh"], capture_output=True, text=True)
    assert bad.returncode == 2


@pytest.mark.skipif(shutil.which("bash") is None, reason="serve bash")
def test_scada_sh_loads_env_file(tmp_path):
    (tmp_path / "ambiente.env").write_text('A=1\n  B = "due parole" \r\n# C=no\nD=x=y\nE=\'tre\'\nF=nuovo\nriga senza uguale\n')
    script = (f'CONFIG="{tmp_path}/plant.yaml"; eval "$(sed -n "/^load_env_file()/,/^}}/p" "{ROOT}/scada.sh")"; '
              'load_env_file; echo "[$A][$B][${C:-x}][$D][$E][$F]"')
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True,
                            env={**os.environ, "F": "esistente"})
    assert result.stdout.strip() == "[1][due parole][x][x=y][tre][esistente]"


def test_legal_texts_are_complete():
    for name in ("licenza", "eula"):
        text = (ROOT / f"src/hmi/legal/{name}.txt").read_text(encoding="utf-8")
        assert "[da completare]" not in text
        assert "Frederic Alfano" in text and "Evol Automation s.r.l.s." in text and "IT04117500712" in text
        assert "Foro di Foggia" in text and "via Manfredonia, 15 - 71121 Foggia" in text
