"""Test d'integrazione del daemon contro il PLC simulato (server asyncua in-process)."""

from __future__ import annotations

import asyncio

import pytest

from plc_daemon.backoff import ExponentialBackoff
from plc_daemon.client import OpcUaTagSource
from plc_daemon.config import OpcUaConfig
from plc_daemon.simulator import SimulatedPlc
from scada_core.errors import ConfigError, SourceNotConnectedError, TagNotWritableError
from scada_core.models import DataType, Quality, TagDefinition
from scada_core.registry import TagRegistry


def make_config(port: int) -> OpcUaConfig:
    return OpcUaConfig.from_dict(
        {
            "endpoint": f"opc.tcp://127.0.0.1:{port}",
            "timeout_s": 2,
            "watchdog_interval_s": 0.3,
            "publishing_interval_ms": 50,
            "sampling_interval_ms": 20,
            "reconnect": {"initial_s": 0.2, "max_s": 0.5, "jitter": 0},
        }
    )


async def wait_for(predicate, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condizione non raggiunta entro il timeout")
        await asyncio.sleep(0.05)


@pytest.fixture
async def plc(registry, free_port):
    server = SimulatedPlc(registry, f"opc.tcp://127.0.0.1:{free_port}", animate=False)
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
async def source(registry, free_port, plc):
    src = OpcUaTagSource(registry, make_config(free_port))
    await src.start()
    assert await src.wait_connected(5)
    yield src
    await src.stop()


async def test_read_write(source, plc):
    await source.write_tag("Speed_Setpoint", 1234.5)
    assert await plc.get_value("Speed_Setpoint") == pytest.approx(1234.5)
    value = await source.read_tag("Speed_Setpoint")
    assert value.quality is Quality.GOOD and value.value == pytest.approx(1234.5)
    await source.write_tag("Recipe_Number", "7")  # conversione al VariantType Int16
    assert await plc.get_value("Recipe_Number") == 7


async def test_write_rejected_for_read_only_tag(source, plc):
    await plc.set_value("Tank_Level", 12.0)
    with pytest.raises(TagNotWritableError):
        await source.write_tag("Tank_Level", 50)
    assert await plc.get_value("Tank_Level") == 12.0


async def test_subscription(source, plc):
    received = []
    source.subscribe("Tank_Level", received.append)
    await wait_for(lambda: received)
    await plc.set_value("Tank_Level", 77.0)
    await wait_for(lambda: received[-1].value == pytest.approx(77.0))
    assert received[-1].is_good


async def test_missing_node_is_bad_but_daemon_survives(free_port, plc, registry):
    tags = list(registry) + [
        TagDefinition("Ghost", 'ns=3;s="DB_HMI"."Ghost"', DataType.FLOAT),
        TagDefinition("Broken", "questo non è un node id", DataType.FLOAT),
    ]
    src = OpcUaTagSource(TagRegistry(tags), make_config(free_port))
    async with src:
        assert await src.wait_connected(5)
        ghost, broken, level = [], [], []
        src.subscribe("Ghost", ghost.append)
        src.subscribe("Broken", broken.append)
        src.subscribe("Tank_Level", level.append)
        await wait_for(lambda: ghost and broken and level)
        assert ghost[-1].quality is Quality.BAD
        assert broken[-1].quality is Quality.BAD
        assert level[-1].is_good
        assert (await src.read_tag("Ghost")).quality is Quality.BAD
        assert src.connected


async def test_reconnects_after_server_restart(registry, free_port):
    endpoint = f"opc.tcp://127.0.0.1:{free_port}"
    plc = SimulatedPlc(registry, endpoint, animate=False)
    await plc.start()
    src = OpcUaTagSource(registry, make_config(free_port))
    states = []
    src.add_connection_listener(states.append)
    received = []
    try:
        await src.start()
        assert await src.wait_connected(5)
        src.subscribe("Tank_Level", received.append)
        await wait_for(lambda: received and received[-1].is_good)

        await plc.stop()
        await wait_for(lambda: not src.connected, timeout=10)
        await wait_for(lambda: received[-1].quality is Quality.BAD)
        with pytest.raises(SourceNotConnectedError):
            await src.write_tag("Speed_Setpoint", 1)

        plc = SimulatedPlc(registry, endpoint, animate=False)
        await plc.start()
        await wait_for(lambda: src.connected, timeout=10)
        await plc.set_value("Tank_Level", 42.0)
        # La subscription è stata ricreata automaticamente dopo la riconnessione.
        await wait_for(lambda: received[-1].is_good and received[-1].value == pytest.approx(42.0), timeout=10)
        assert states[:3] == [True, False, True]
    finally:
        await src.stop()
        await plc.stop()


async def test_starts_without_server_and_keeps_retrying(registry, free_port):
    src = OpcUaTagSource(registry, make_config(free_port))
    async with src:
        assert not await src.wait_connected(0.5)
        value = await src.read_tag("Tank_Level")
        assert value.quality is Quality.BAD


def test_backoff_growth_and_cap():
    backoff = ExponentialBackoff(initial_s=1, max_s=8, factor=2, jitter=0)
    assert [backoff.next_delay() for _ in range(5)] == [1, 2, 4, 8, 8]
    backoff.reset()
    assert backoff.next_delay() == 1


def test_backoff_jitter_bounds():
    backoff = ExponentialBackoff(initial_s=10, max_s=100, jitter=0.2)
    assert 8 <= backoff.next_delay() <= 12


@pytest.mark.parametrize(
    "data",
    [{}, {"endpoint": "http://x"}, {"endpoint": "opc.tcp://x:4840", "security": {"policy": "Basic256Sha256"}},
     {"endpoint": "opc.tcp://x:4840", "security": {"policy": "Rot13"}}],
)
def test_opcua_config_validation(data):
    with pytest.raises(ConfigError):
        OpcUaConfig.from_dict(data)


def test_opcua_config_from_example(config):
    cfg = OpcUaConfig.from_config(config)
    assert cfg.endpoint.startswith("opc.tcp://") and cfg.username is None and not cfg.security.enabled
