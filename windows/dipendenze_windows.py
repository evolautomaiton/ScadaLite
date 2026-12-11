"""Completa la cartella pacchetti con le dipendenze che servono solo su Windows (usato da build.sh).

`pip download --platform win_amd64` valuta i marcatori (es. ``sys_platform == "win32"``) sul PC
dove gira, cioè Linux: le dipendenze solo-Windows (colorama e win32-setctime per loguru,
pywin32 per python-can...) vengono saltate e l'installazione offline su Windows fallisce con
"from versions: none". Qui si rileggono i metadati di ogni wheel, si valutano i marcatori come
su Windows 64 bit con Python 3.12 e si scarica ciò che manca, finché l'insieme è chiuso.

    python dipendenze_windows.py CARTELLA --python-version 3.12 [--constraint FILE]
        --root "scada-lite[hmi]" [--optional "python-can[serial]" ...]

Esce con 1 se manca una dipendenza dei --root (quelle dei --optional producono solo un avviso).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename


def windows_environment(python_version: str) -> dict[str, str]:
    env = default_environment()
    env.update(
        os_name="nt",
        sys_platform="win32",
        platform_system="Windows",
        platform_machine="AMD64",
        platform_release="10",
        implementation_name="cpython",
        platform_python_implementation="CPython",
        python_version=python_version,
        python_full_version=f"{python_version}.0",
        implementation_version=f"{python_version}.0",
    )
    return env


class Folder:
    """Wheel presenti nella cartella, per nome normalizzato."""

    def __init__(self, path: Path):
        self.path = path
        self.wheels: dict[str, list[tuple[object, Path]]] = {}
        self.rescan()

    def rescan(self) -> None:
        self.wheels.clear()
        for wheel in sorted(self.path.glob("*.whl")):
            name, version, _build, _tags = parse_wheel_filename(wheel.name)
            self.wheels.setdefault(canonicalize_name(name), []).append((version, wheel))

    def find(self, req: Requirement) -> Path | None:
        candidates = [(v, w) for v, w in self.wheels.get(canonicalize_name(req.name), [])
                      if not req.specifier or req.specifier.contains(v, prereleases=True)]
        return max(candidates, key=lambda c: c[0])[1] if candidates else None


def requires_dist(wheel: Path) -> list[Requirement]:
    with zipfile.ZipFile(wheel) as archive:
        metadata = next(n for n in archive.namelist()
                        if n.count("/") == 1 and n.endswith(".dist-info/METADATA"))
        message = Parser().parsestr(archive.read(metadata).decode("utf-8"))
    return [Requirement(line) for line in message.get_all("Requires-Dist") or []]


def download(req: Requirement, args: argparse.Namespace) -> bool:
    spec = f"{req.name}{req.specifier}"
    command = [sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check",
               "--no-deps", "--only-binary=:all:", "--platform", "win_amd64",
               "--python-version", args.python_version, "--implementation", "cp",
               "--dest", str(args.folder), spec]
    if args.constraint:
        command[4:4] = ["--constraint", str(args.constraint)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 and args.constraint:
        # il vincolo dell'ambiente di sviluppo può non esistere per Windows: si riprova senza
        command[4:6] = []
        result = subprocess.run(command, capture_output=True, text=True)
    return result.returncode == 0


def close(roots: list[str], folder: Folder, env: dict[str, str], args: argparse.Namespace,
          added: list[str]) -> list[str]:
    """Visita le dipendenze dei roots; restituisce quelle che non si sono potute procurare."""
    missing: list[str] = []
    queue: list[tuple[Requirement, str]] = [(Requirement(r), "") for r in roots]
    seen: set[tuple[str, str]] = set()
    while queue:
        req, extra = queue.pop()
        key = (canonicalize_name(req.name), extra)
        if key in seen:
            continue
        seen.add(key)
        wheel = folder.find(req)
        if wheel is None:
            if download(req, args):
                folder.rescan()
                wheel = folder.find(req)
            if wheel is None:
                missing.append(str(req))
                continue
            added.append(wheel.name)
        for dep in requires_dist(wheel):
            if dep.marker is None or dep.marker.evaluate({**env, "extra": extra}):
                queue.append((dep, ""))
        queue.extend((req, e) for e in req.extras if (canonicalize_name(req.name), e) not in seen)
    return missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--python-version", default="3.12")
    parser.add_argument("--constraint", type=Path)
    parser.add_argument("--root", action="append", default=[])
    parser.add_argument("--optional", action="append", default=[])
    args = parser.parse_args()

    folder = Folder(args.folder)
    env = windows_environment(args.python_version)
    added: list[str] = []
    missing = close(args.root, folder, env, args, added)
    for optional in args.optional:
        for item in close([optional], folder, env, args, added):
            print(f"   ! facoltativo {optional}: manca {item}")
    for name in added:
        print(f"   + {name} (dipendenza solo per Windows)")
    for item in missing:
        print(f"   x manca {item}: nessun wheel per Windows {args.python_version} 64 bit", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
