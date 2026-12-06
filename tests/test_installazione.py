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


def _installer_copy(tmp_path: Path) -> Path:
    (tmp_path / "src/hmi/legal").mkdir(parents=True)
    shutil.copy(ROOT / "installa.sh", tmp_path / "installa.sh")
    shutil.copy(ROOT / "src/hmi/legal/eula.txt", tmp_path / "src/hmi/legal/eula.txt")
    return tmp_path


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("sha256sum") is None, reason="serve bash")
def test_installer_requires_eula_acceptance(tmp_path):
    root = _installer_copy(tmp_path)
    # senza terminale e senza --accetta-eula si ferma prima di installare qualsiasi cosa
    result = subprocess.run(["bash", str(root / "installa.sh")], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert result.returncode == 1 and "--accetta-eula" in result.stderr
    assert sorted(p.name for p in root.iterdir()) == ["installa.sh", "src"]

    # le funzioni dell'EULA: accettazione registrata, valida finché il testo non cambia
    functions = subprocess.run(["sed", "-n", "/^step()/,/^missing()/p;/^eula_hash()/,/^# =====/p", str(root / "installa.sh")],
                               capture_output=True, text=True, check=True).stdout
    script = (f'ROOT="{root}"; EULA="$ROOT/src/hmi/legal/eula.txt"; EULA_RECORD="$ROOT/eula-accettata.txt"; '
              f'accept_eula=1; RED=""; GREEN=""; YELLOW=""; CYAN=""; RESET=""\n{functions}\n'
              'accept_eula_or_exit && eula_accepted && echo SI-ACCETTATO')
    result = subprocess.run(["bash", "-c", script], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert "SI-ACCETTATO" in result.stdout, result.stderr
    record = (root / "eula-accettata.txt").read_text()
    assert "Testo: Versione 1.0" in record and "SHA-256: " in record and "Modo: opzione --accetta-eula" in record

    check = subprocess.run(["bash", str(root / "installa.sh"), "--verifica"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert "accettato da" in check.stdout

    with (root / "src/hmi/legal/eula.txt").open("a") as handle:   # testo cambiato: va riaccettato
        handle.write("\nnuova clausola\n")
    check = subprocess.run(["bash", str(root / "installa.sh"), "--verifica"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert "non ancora accettato" in check.stdout


def test_windows_installer_asks_for_eula_first():
    script = (ROOT / "windows/tools/installa.ps1").read_text(encoding="utf-8-sig")
    assert "[switch]$AccettaEula" in script and "function Confirm-Eula" in script
    assert script.index("\nConfirm-Eula\n") < script.index("Step \"Python $PythonVersion\"")   # prima di installare
    assert "eula-accettata.txt" in script and "notepad.exe" in script
    build = (ROOT / "windows/build.sh").read_text()
    assert '"$OUT/EULA.txt"' in build and '"$OUT/LICENZA.txt"' in build


def test_legal_texts_are_complete():
    for name in ("licenza", "eula"):
        text = (ROOT / f"src/hmi/legal/{name}.txt").read_text(encoding="utf-8")
        assert "[da completare]" not in text
        assert "Frederic Alfano" in text and "Evol Automation s.r.l.s." in text and "IT04117500712" in text
        assert "Foro di Foggia" in text and "via Manfredonia, 15 - 71121 Foggia" in text


def test_gnu_license_texts_are_the_official_ones():
    import hashlib

    official = {  # impronte SHA-256 dei testi pubblicati dalla FSF (gnu.org/licenses/*.txt)
        "gpl-3.0.txt": "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
        "lgpl-3.0.txt": "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118",
    }
    for name, digest in official.items():
        assert hashlib.sha256((ROOT / "src/hmi/legal" / name).read_bytes()).hexdigest() == digest, name
    licence = (ROOT / "src/hmi/legal/licenza.txt").read_text(encoding="utf-8")
    assert "lgpl-3.0.txt e gpl-3.0.txt" in licence
    build = (ROOT / "windows/build.sh").read_text()
    assert '"$OUT/licenze/LGPL-3.0.txt"' in build and '"$OUT/licenze/GPL-3.0.txt"' in build
