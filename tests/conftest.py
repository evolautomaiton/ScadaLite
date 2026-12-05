from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

from scada_core.config import ConfigFile
from scada_core.registry import TagRegistry

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
# Copia fissa della configurazione d'esempio: config/ è modificabile dall'HMI (progetto, tag).
CONFIG_DIR = ROOT / "tests" / "fixtures"


@pytest.fixture
def config() -> ConfigFile:
    return ConfigFile.load(CONFIG_DIR / "plant.yaml")


@pytest.fixture
def registry() -> TagRegistry:
    return TagRegistry.from_file(CONFIG_DIR / "tags.csv")


@pytest.fixture
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
