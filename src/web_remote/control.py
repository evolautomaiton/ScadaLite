"""Controllo del servizio remoto da un altro processo (finestra «Gestione remota», script).

Il servizio scrive `run/remote.pid` (PID e porta) all'avvio e lo toglie all'uscita. Per fermarlo
si crea `run/remote.stop`: il servizio lo vede entro un secondo ed esce in modo pulito (registro
chiuso, browser avvisati) anche su Windows, dove non ci sono i segnali POSIX; se non esce entro
il tempo previsto, il processo viene terminato.
Niente Qt qui: usato anche dai test e dalla riga di comando.
"""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scada_core.config import ConfigFile

from .config import RemoteConfig

START_TIMEOUT_S = 20.0
STOP_TIMEOUT_S = 10.0


@dataclass
class ServiceStatus:
    running: bool
    pid: int | None = None
    port: int | None = None
    ours: bool = True          # False: la porta è occupata da un altro programma

    @property
    def text(self) -> str:
        if self.running:
            return f"attivo (PID {self.pid}, porta {self.port})" if self.pid else f"attivo sulla porta {self.port}"
        if not self.ours:
            return f"porta {self.port} occupata da un altro programma"
        return "fermo"


def run_dir(config: ConfigFile) -> Path:
    """Cartella `run` accanto a `config` (la stessa di scada.sh)."""
    return config.base_dir.resolve().parent / "run"


def pid_file(config: ConfigFile) -> Path:
    return run_dir(config) / "remote.pid"


def stop_file(config: ConfigFile) -> Path:
    return run_dir(config) / "remote.stop"


def service_log(config: ConfigFile) -> Path:
    return config.base_dir.resolve().parent / "logs" / "remote_service.log"


def write_pid(config: ConfigFile, port: int) -> None:
    """Chiamata dal servizio all'avvio."""
    path = pid_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    stop_file(config).unlink(missing_ok=True)
    path.write_text(json.dumps({"pid": os.getpid(), "port": port}), encoding="utf-8")


def clear_pid(config: ConfigFile) -> None:
    """Chiamata dal servizio all'uscita."""
    for path in (pid_file(config), stop_file(config)):
        path.unlink(missing_ok=True)


def stop_requested(config: ConfigFile) -> bool:
    return stop_file(config).exists()


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:   # figlio di questo processo (avviato da qui) già uscito: va raccolto, altrimenti resta «zombie»
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def status(config: ConfigFile, remote: RemoteConfig) -> ServiceStatus:
    try:
        data = json.loads(pid_file(config).read_text(encoding="utf-8"))
        pid, port = int(data["pid"]), int(data["port"])
    except (OSError, ValueError, KeyError, TypeError):
        pid, port = None, remote.port
    if pid is not None and _pid_alive(pid):
        return ServiceStatus(True, pid, port)
    if port_open(remote.port, remote.host):
        return ServiceStatus(False, None, remote.port, ours=False)
    return ServiceStatus(False, None, remote.port)


def start(config: ConfigFile, remote: RemoteConfig, source: str | None = None) -> tuple[bool, str]:
    """Avvia il servizio in un processo separato (sopravvive alla finestra che lo avvia)."""
    current = status(config, remote)
    if current.running:
        return True, f"il servizio è già {current.text}"
    if not current.ours:
        return False, current.text
    if config.path is None:
        return False, "configurazione senza file"
    log = service_log(config)
    log.parent.mkdir(parents=True, exist_ok=True)
    stop_file(config).unlink(missing_ok=True)
    python = Path(sys.executable)
    if sys.platform == "win32" and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")   # pythonw non ha la console: con python i log vanno nel file
    cmd = [str(python), "-m", "web_remote", "-c", str(config.path)]
    if source:
        cmd += ["--source", source]
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "cwd": str(config.base_dir.resolve().parent)}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[1])   # funziona anche senza pacchetto installato
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    with log.open("ab") as out:
        out.write(f"\n---- avvio {time.strftime('%d/%m/%Y %H:%M:%S')} ----\n".encode())
        out.flush()
        process = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, env=env, **kwargs)
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            return False, f"il servizio si è fermato all'avvio (codice {code}):\n{last_error(log)}"
        if port_open(remote.port, remote.host):
            return True, f"servizio avviato (PID {process.pid})"
        time.sleep(0.2)
    return False, f"il servizio non risponde sulla porta {remote.port} dopo {START_TIMEOUT_S:.0f} s"


def stop(config: ConfigFile, remote: RemoteConfig, timeout: float = STOP_TIMEOUT_S) -> tuple[bool, str]:
    current = status(config, remote)
    if not current.running:
        return True, "il servizio era già fermo" if current.ours else current.text
    path = stop_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("stop", encoding="utf-8")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if current.pid is None or not _pid_alive(current.pid):
            path.unlink(missing_ok=True)
            return True, "servizio fermato"
        time.sleep(0.2)
    try:   # non ha risposto alla richiesta: si termina
        os.kill(current.pid, signal.SIGTERM)
    except OSError as exc:
        return False, f"impossibile fermare il processo {current.pid}: {exc}"
    time.sleep(1)
    clear_pid(config)
    return True, "servizio terminato (non rispondeva alla richiesta di arresto)"


def last_error(log: Path, lines: int = 8) -> str:
    """Ultime righe del log del servizio (per spiegare un avvio fallito)."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    tail = text[-lines:]
    errors = [line for line in tail if "ERROR" in line or "Errore" in line]
    return "\n".join(errors or tail)


# ---- plant.yaml -----------------------------------------------------------------------------------
_REMOTE = re.compile(r"^remote:[ \t]*(#.*)?$", re.M)


def set_enabled(path: Path, enabled: bool) -> None:
    """Imposta `remote.enabled` in plant.yaml modificando solo quella riga (commenti conservati).
    Se la sezione `remote` manca, la aggiunge in fondo."""
    text = Path(path).read_text(encoding="utf-8")
    value = "true" if enabled else "false"
    match = _REMOTE.search(text)
    if match is None:
        text = text.rstrip("\n") + f"\n\nremote:\n  enabled: {value}\n"
    else:
        start_at = match.end()
        end = re.search(r"^\S", text[start_at + 1:], re.M)
        block_end = start_at + 1 + end.start() if end else len(text)
        block = text[start_at:block_end]
        line = re.compile(r"^([ \t]+enabled:[ \t]*)(\S+)", re.M)
        if line.search(block):
            block = line.sub(lambda m: m.group(1) + value, block, count=1)
        else:
            indent = re.search(r"^([ \t]+)\S", block, re.M)
            block = f"\n{indent.group(1) if indent else '  '}enabled: {value}" + block
        text = text[:start_at] + block + text[block_end:]
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---- registro delle attività ----------------------------------------------------------------------
def audit_tail(remote: RemoteConfig, count: int = 200) -> list[dict[str, Any]]:
    """Ultimi eventi del registro, dal più recente."""
    if remote.audit_file is None:
        return []
    try:
        with remote.audit_file.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 256 * 1024))
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    events = []
    for line in reversed(lines[-count:]):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            events.append(entry)
    return events


def urls(remote: RemoteConfig) -> list[str]:
    """Indirizzi con cui aprire il servizio da questo computer e dalla rete."""
    from .tls import local_names

    if remote.host not in ("0.0.0.0", "::", ""):
        return [f"https://{remote.host}:{remote.port}"]
    _names, found_ips = local_names()
    ips = set(found_ips)
    if sys.platform.startswith("linux"):   # tutte le schede di rete, non solo quella principale
        try:
            ips.update(subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=2).stdout.split())
        except (OSError, subprocess.SubprocessError):
            pass
    found = [f"https://localhost:{remote.port}"]
    for ip in sorted(ips):
        if ":" in ip or ip.startswith("127."):
            continue
        found.append(f"https://{ip}:{remote.port}")
    return found
