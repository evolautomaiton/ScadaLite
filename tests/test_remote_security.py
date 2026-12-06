"""Accesso remoto: password, TOTP, utenti, blocco dei tentativi, sessioni, audit, TLS, configurazione."""

from __future__ import annotations

import json
import ssl
import stat

import pytest

from scada_core.config import ConfigFile
from scada_core.errors import ConfigError
from web_remote.config import RemoteConfig
from web_remote.security import (
    AuditLog,
    LoginThrottle,
    SessionStore,
    UserStore,
    hash_password,
    password_problem,
    totp_code,
    totp_match,
    totp_uri,
    verify_password,
)
from web_remote.tls import expires, fingerprint, generate_self_signed, server_context

PASSWORD = "Pompa-Nord-2026!"


def test_password_hash_and_policy():
    stored = hash_password(PASSWORD)
    assert stored.startswith("scrypt$32768$8$1$") and PASSWORD not in stored
    assert verify_password(PASSWORD, stored) and not verify_password(PASSWORD + "x", stored)
    assert hash_password(PASSWORD) != stored                      # sale diverso ogni volta
    assert not verify_password(PASSWORD, "md5$abc") and not verify_password(PASSWORD, "rotto")
    assert "12 caratteri" in password_problem("corta")
    assert "nome utente" in password_problem("mario-mario-2026", "mario")
    assert "ripetitiva" in password_problem("aaaaaaaaaaaaaab")
    assert password_problem(PASSWORD, "mario") == ""


def test_totp_rfc6238_vectors_and_window():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"      # "12345678901234567890" (RFC 6238, SHA-1)
    assert totp_code(secret, 59 // 30)[-6:] == "287082"
    assert totp_code(secret, 1111111109 // 30) == "081804"
    assert totp_code(secret, 1234567890 // 30) == "005924"
    now = 1_700_000_000
    code = totp_code(secret, now // 30)
    assert totp_match(secret, code, now) == now // 30
    assert totp_match(secret, code[:3] + " " + code[3:], now + 30) == now // 30   # intervallo vicino, spazi ammessi
    assert totp_match(secret, code, now + 90) is None and totp_match(secret, "12345", now) is None
    uri = totp_uri("mario rossi", secret)
    assert uri.startswith("otpauth://totp/scada-lite%3Amario%20rossi?secret=") and "period=30" in uri


def test_user_store(tmp_path):
    path = tmp_path / "remote_users.yaml"
    store = UserStore(path)
    user = store.add("mario", PASSWORD, "operatore")
    assert user.can_write and len(user.totp_secret) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert PASSWORD not in path.read_text()
    again = UserStore(path).get("mario")
    assert again.role == "operatore" and verify_password(PASSWORD, again.password_hash)
    for bad, message in ((("mario", PASSWORD, "operatore"), "esiste già"), (("luigi", "corta", "operatore"), "12 caratteri"),
                         (("luigi", PASSWORD, "admin"), "ruolo"), (("lu igi", PASSWORD, "operatore"), "nome utente")):
        with pytest.raises(ValueError, match=message):
            store.add(*bad)
    old_secret = user.totp_secret
    assert store.reset_totp("mario").totp_secret != old_secret
    store.set_role("mario", "visualizzatore")
    store.set_enabled("mario", False)
    other = UserStore(path)
    assert other.get("mario").role == "visualizzatore" and not other.get("mario").enabled
    store.set_password("mario", "Un'altra-password-lunga")
    assert verify_password("Un'altra-password-lunga", other.get("mario").password_hash)   # riletta dal disco
    store.remove("mario")
    assert other.all() == []
    path.write_text("users:\n  x: {role: capo, password: a, totp: b}\n")
    with pytest.raises(ConfigError, match="incompleto"):
        UserStore(path)


def test_login_throttle_per_user_and_ip():
    throttle = LoginThrottle(attempts=3, minutes=1)
    assert throttle.locked_for("mario", "10.0.0.1", now=0) == 0
    assert not throttle.failure("mario", "10.0.0.1", now=1) and not throttle.failure("mario", "10.0.0.2", now=2)
    assert throttle.failure("mario", "10.0.0.3", now=3)           # 3 errori sullo stesso utente da IP diversi
    assert throttle.locked_for("mario", "10.0.0.9", now=4) == pytest.approx(59)
    assert throttle.locked_for("luigi", "10.0.0.9", now=4) == 0
    assert throttle.locked_for("mario", "10.0.0.9", now=64) == 0  # blocco scaduto
    for n, user in enumerate(("a", "b", "c")):                     # 3 utenti diversi dallo stesso IP
        throttle.failure(user, "10.9.9.9", now=100 + n)
    assert throttle.locked_for("nuovo", "10.9.9.9", now=103) > 0
    throttle.failure("x", "10.1.1.1", now=200)
    throttle.success("x", "10.1.1.1")
    throttle.failure("x", "10.1.1.2", now=201)
    assert throttle.locked_for("x", "10.1.1.3", now=202) == 0


def test_sessions_expiry_revoke_and_totp_replay(tmp_path):
    store = UserStore(tmp_path / "u.yaml")
    user = store.add("mario", PASSWORD, "operatore")
    sessions = SessionStore(idle_minutes=1, max_hours=1)
    token, session = sessions.create(user, "10.0.0.1")
    assert token not in str(sessions._sessions) and session.can_write and len(session.csrf) >= 24
    assert sessions.get(token) is session and sessions.get("falso") is None and sessions.get(None) is None
    session.last_seen -= 61
    assert sessions.get(token) is None                              # inattività
    token, session = sessions.create(user, "10.0.0.1")
    session.created -= 3601
    assert sessions.get(token) is None                              # durata massima
    t1, _ = sessions.create(user, "10.0.0.1")
    t2, _ = sessions.create(user, "10.0.0.2")
    assert sessions.revoke(t1) is not None and sessions.get(t1) is None
    assert sessions.revoke_user("mario") == 1 and sessions.get(t2) is None
    assert sessions.use_totp_step("mario", 100) and not sessions.use_totp_step("mario", 100)
    assert not sessions.use_totp_step("mario", 99) and sessions.use_totp_step("mario", 101)


def test_audit_log(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.log")
    log.write("login", user="mario", ip="10.0.0.1")
    log.write("write", user="mario", ip="10.0.0.1", tag="Motor_Start", value=True, ok=False)
    lines = [json.loads(line) for line in (tmp_path / "logs" / "audit.log").read_text().splitlines()]
    assert [e["event"] for e in lines] == ["login", "write"] and lines[1]["tag"] == "Motor_Start" and not lines[1]["ok"]


def test_self_signed_certificate(tmp_path):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    generate_self_signed(cert, key, ["192.168.10.5", "scada.impianto.local"])
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert len(fingerprint(cert).split(":")) == 32 and expires(cert).year >= 2027
    from cryptography import x509

    san = x509.load_pem_x509_certificate(cert.read_bytes()).extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "scada.impianto.local" in san.get_values_for_type(x509.DNSName)
    assert "192.168.10.5" in [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    assert server_context(cert, key).minimum_version == ssl.TLSVersion.TLSv1_2


def test_remote_config(tmp_path):
    base = ConfigFile(data={}, base_dir=tmp_path)
    remote = RemoteConfig.from_config(base)
    assert not remote.enabled and remote.port == 8443 and remote.users_file == tmp_path / "remote_users.yaml"
    assert remote.ip_allowed("192.168.1.20") and remote.ip_allowed("::ffff:10.1.2.3") and not remote.ip_allowed("8.8.8.8")
    custom = RemoteConfig.from_config(ConfigFile(data={"remote": {"enabled": True, "allow": ["203.0.113.0/24"], "trusted_proxies": "10.0.0.5"}}, base_dir=tmp_path))
    assert custom.ip_allowed("203.0.113.7") and not custom.ip_allowed("192.168.1.1") and custom.is_trusted_proxy("10.0.0.5")
    assert RemoteConfig.from_config(ConfigFile(data={"remote": {"allow": []}}, base_dir=tmp_path)).ip_allowed("8.8.8.8")
    for bad in ({"port": 70000}, {"certificate": "c.pem"}, {"allow": ["non-una-rete"]}):
        with pytest.raises(ConfigError, match="remote"):
            RemoteConfig.from_config(ConfigFile(data={"remote": bad}, base_dir=tmp_path))
