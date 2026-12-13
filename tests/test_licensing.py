"""Licenze offline: codice richiesta, firma, macchina, limiti, scadenze e applicazione nelle sorgenti."""

from __future__ import annotations

import base64
import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scada_core import licensing
from scada_core.config import ConfigFile
from scada_core.licensing import (
    DEMO,
    LicenseError,
    UsageState,
    build_payload,
    decode_request_code,
    evaluate,
    format_license_file,
    install_license,
    load_status,
    machine_matches,
    parse_license,
    request_code,
    sign_license,
)

PC = ["guid-1234", "disco-abcd", "pc-ufficio"]
CUSTOMER = {"codice": "C-0117", "ragione_sociale": "Rossi Impianti srl", "indirizzo": "Via Roma 12, Milano",
            "email": "info@rossi.example", "telefono": "+39 02 1234567"}


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> Ed25519PrivateKey:
    """Coppia di chiavi di prova al posto di quella vera; impronta del PC fissa."""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(licensing, "PUBLIC_KEY", base64.b64encode(public).decode())
    monkeypatch.setattr(licensing, "machine_components", lambda: list(PC))
    return private


def make(key: Ed25519PrivateKey, **kwargs) -> str:  # type: ignore[no-untyped-def]
    args = {"serial": "SL-2026-0001", "customer": CUSTOMER, "machine": request_code(PC), "edition": "runtime"} | kwargs
    payload = build_payload(**args)
    return format_license_file(sign_license(payload, key), payload)


@pytest.fixture
def config(tmp_path: Path) -> ConfigFile:
    (tmp_path / "plant.yaml").write_text("tags_file: tags.csv\nhmi:\n  project: progetto.json\n", encoding="utf-8")
    pages = [{"id": f"p{i}", "title": f"P{i}", "widgets": []} for i in range(3)]
    (tmp_path / "progetto.json").write_text(json.dumps({"name": "x", "pages": pages}), encoding="utf-8")
    return ConfigFile.load(tmp_path / "plant.yaml")


def test_request_code_roundtrip_and_typos() -> None:
    code = request_code(PC)
    assert code.startswith("SL1-") and len(code.replace("-", "")) == 27
    parts = decode_request_code(code)
    assert len(parts) == 3
    assert decode_request_code(code.lower().replace("-", " ")) == parts   # minuscole e spazi
    broken = code[:-1] + ("A" if code[-1] != "A" else "B")
    with pytest.raises(LicenseError, match="controllo"):
        decode_request_code(broken)
    with pytest.raises(LicenseError):
        decode_request_code("SL1-ABCD")


def test_machine_match_tolerates_one_change() -> None:
    code = request_code(PC)
    assert machine_matches(code, PC)
    assert machine_matches(code, ["guid-1234", "disco-NUOVO", "pc-ufficio"])     # disco cambiato
    assert not machine_matches(code, ["altro", "disco-NUOVO", "pc-ufficio"])     # due su tre diversi
    assert not machine_matches(request_code(["x", "y", "z"]), PC)
    assert machine_matches(request_code(["g", "", ""]), ["g", "", "altro"])      # unico componente noto


def test_signed_license_with_customer_data(key: Ed25519PrivateKey) -> None:
    text = make(key, max_tags=500, options={"remoto": False})
    lic = parse_license(text)
    assert lic.edition == "runtime" and not lic.editor
    assert lic.serial == "SL-2026-0001" and lic.max_tags == 500 and lic.max_pages is None
    assert lic.customer == CUSTOMER
    assert lic.allows("plc") and not lic.allows("remoto")
    assert "INIZIO LICENZA" in text
    # incollata spezzata e con spazi va bene lo stesso
    token = licensing.find_token(text)
    assert parse_license("  ".join(token[i:i + 10] for i in range(0, len(token), 10))).serial == lic.serial


def test_tampered_or_foreign_license_is_refused(key: Ed25519PrivateKey) -> None:
    token = licensing.find_token(make(key))
    prefix, body, sig = token.split(".")
    data = json.loads(base64.urlsafe_b64decode(body + "=="))
    data["limiti"]["tag"] = None    # tentativo di togliere il limite
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    with pytest.raises(LicenseError, match="firma"):
        parse_license(f"{prefix}.{forged}.{sig}")
    other = Ed25519PrivateKey.generate()   # firmata da chi non ha la nostra chiave
    with pytest.raises(LicenseError, match="firma"):
        parse_license(make(other))
    with pytest.raises(LicenseError, match="altro PC"):
        parse_license(make(key, machine=request_code(["a", "b", "c"])))
    with pytest.raises(LicenseError, match="nessuna licenza"):
        parse_license("testo qualunque")


def test_missing_or_invalid_license_means_demo(key: Ed25519PrivateKey, config: ConfigFile) -> None:
    status = load_status(config)
    assert status.license is DEMO and not status.plc_allowed and status.editor and not status.problem
    assert status.allows("remoto") and status.allows("storico") and status.allows("ricette")
    assert "DEMO" in status.summary()
    licensing.license_path(config).write_text("rovinata", encoding="utf-8")
    status = load_status(config)
    assert status.license is DEMO and "nessuna licenza" in status.problem


def test_install_and_limits(key: Ed25519PrivateKey, config: ConfigFile) -> None:
    lic = install_license(config, make(key, edition="sviluppo", max_tags=10, max_pages=2))
    assert lic.editor and licensing.license_path(config).exists()
    status = evaluate(config, tags=5)       # 3 pagine nel progetto, la licenza ne consente 2
    assert not status.plc_allowed and "3 pagine" in status.limit_problems[0]
    status = evaluate(config, tags=11, pages=2)
    assert not status.plc_allowed and "11 tag" in status.limit_problems[0]
    status = evaluate(config, tags=10, pages=2)
    assert status.plc_allowed and status.limit_problems == []
    with pytest.raises(LicenseError):
        install_license(config, make(key, machine=request_code(["a", "b", "c"])))
    assert load_status(config).license.serial == "SL-2026-0001"   # quella buona resta


def test_expiry_date_and_clock_rollback(key: Ed25519PrivateKey, config: ConfigFile) -> None:
    install_license(config, make(key, expires=date.today() + timedelta(days=10)))
    status = load_status(config)
    assert status.license.serial and status.plc_allowed
    future = (date.today() + timedelta(days=20)).strftime("%s")
    status.tick(float(future))            # il PC ha visto una data oltre la scadenza…
    assert status.license is DEMO and "scaduta" in status.problem
    status = load_status(config)          # …e riportare indietro l'orologio non basta
    assert status.license is DEMO and "scaduta" in status.problem


def test_usage_hours(key: Ed25519PrivateKey, config: ConfigFile) -> None:
    install_license(config, make(key, max_hours=1))
    status = load_status(config)
    t = 1_000_000.0
    status.tick(t)                        # primo istante: si parte da qui
    for _ in range(59):                   # 59 minuti di funzionamento
        t += 60
        assert not status.tick(t)
    t += 10_000                           # PC spento: non si conta
    status.tick(t)
    assert 0.98 < status.hours_used < 1.0
    t += 60
    assert status.tick(t)                 # 60 minuti: ore esaurite
    assert status.license is DEMO and "ore" in status.problem


def test_usage_state_tampering(key: Ed25519PrivateKey, config: ConfigFile) -> None:
    install_license(config, make(key, max_hours=100))
    status = load_status(config)
    status.tick(1000.0)
    status.tick(1060.0)
    path = licensing.state_path(config)
    data = json.loads(path.read_text())
    data["secondi"] = 0
    path.write_text(json.dumps(data))
    status = load_status(config)
    assert status.license is DEMO and "alterato" in status.problem
    state = UsageState(path, parse_license(licensing.license_path(config).read_text()))
    assert state.tampered


def test_build_source_without_plc_uses_simulation(tmp_path: Path) -> None:
    from scada_core.mock_source import MockTagSource
    from scada_core.sources import build_source, load_registry

    config = ConfigFile.load(Path(__file__).parent / "fixtures" / "plant.yaml")
    registry = load_registry(config)
    real = build_source(registry, config)
    demo = build_source(registry, config, plc_allowed=False)
    assert all(isinstance(child, MockTagSource) for child in demo.children.values())
    assert set(demo.children) == set(real.children)
    assert isinstance(build_source(registry, config, "opcua", plc_allowed=False), MockTagSource)


# ---- HMI ----------------------------------------------------------------------------------------
def _window(status):  # type: ignore[no-untyped-def]
    from hmi.main_window import MainWindow
    from hmi.project import HmiProject
    from hmi.tag_bus import TagBus
    from scada_core.registry import TagRegistry

    fixtures = Path(__file__).parent / "fixtures"
    registry = TagRegistry.from_file(fixtures / "tags.csv")
    project = HmiProject.load(fixtures / "hmi_project.json")
    return MainWindow(TagBus(), registry, project, license_status=lambda: status)


def test_hmi_runtime_license_blocks_editor(qapp) -> None:  # type: ignore[no-untyped-def]
    from scada_core.licensing import License, LicenseStatus

    window = _window(LicenseStatus(License(edition="runtime", serial="SL-1", options={"plc": True, "ricette": False})))
    assert not window.edit_action.isEnabled() and not window.save_action.isEnabled()
    window.set_edit_mode(True)
    assert not window.edit_mode
    assert window.admin_mode               # utenti remoti e log restano configurabili
    assert window.remote_action.isEnabled() is False   # senza tag_config: nessuna configurazione d'impianto
    assert window.run_recipe("load", "x", "y", interactive=False) == "ricette non incluse nella licenza"
    assert window._license_button.text() == "Runtime"
    assert "[DEMO]" not in window.windowTitle()


def test_hmi_demo_and_page_limit(qapp) -> None:  # type: ignore[no-untyped-def]
    from scada_core.licensing import License, LicenseStatus

    window = _window(LicenseStatus())
    assert window._license_button.text() == "DEMO" and "[DEMO]" in window.windowTitle()
    assert window.source_label == "SIMULAZIONE"
    window.set_edit_mode(True)
    assert window.edit_mode
    pages = len(window.project.pages)
    limited = _window(LicenseStatus(License(edition="sviluppo", serial="SL-2", max_pages=pages,
                                            options={"plc": True})))
    limited.set_edit_mode(True)
    from PySide6.QtWidgets import QMessageBox

    shown = []
    original = QMessageBox.warning
    QMessageBox.warning = staticmethod(lambda *a, **k: shown.append(a[2]))  # type: ignore[method-assign]
    try:
        assert limited.new_page(ask=False) is None
    finally:
        QMessageBox.warning = original  # type: ignore[method-assign]
    assert len(limited.project.pages) == pages and "al massimo" in shown[0]


def test_runtime_switches_to_plc_after_activation(qapp, key, tmp_path) -> None:  # type: ignore[no-untyped-def]
    import shutil as sh

    from hmi.runtime import HmiRuntime
    from hmi.tag_bus import TagBus
    from scada_core.mock_source import MockTagSource

    fixtures = Path(__file__).parent / "fixtures"
    for name in ("plant.yaml", "tags.csv", "connections.yaml", "hmi_project.json"):
        sh.copy(fixtures / name, tmp_path / name)
    config = ConfigFile.load(tmp_path / "plant.yaml")
    runtime = HmiRuntime(config, TagBus())
    assert runtime.license.license is DEMO and runtime.label == "SIMULAZIONE"
    assert all(isinstance(c, MockTagSource) for c in runtime.source.children.values())
    install_license(config, make(key, edition="sviluppo"))
    runtime = HmiRuntime(config, TagBus())
    assert runtime.license.plc_allowed and runtime.label == "PLC"
    assert runtime.source.children and not any(isinstance(c, MockTagSource) for c in runtime.source.children.values())
