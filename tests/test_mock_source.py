from __future__ import annotations

import asyncio

import pytest

from scada_core.errors import TagNotWritableError, TagValueError, UnknownTagError
from scada_core.mock_source import MockTagSource
from scada_core.sources import create_source


async def test_write_read_and_subscribe(registry):
    source = MockTagSource(registry, update_interval_s=0.02, simulation={"Motor_Running": {"kind": "follow", "source": "Motor_Start"}})
    received = []
    async with source:
        source.subscribe("Motor_Running", received.append)
        assert received and received[-1].value is False  # valore iniziale consegnato subito
        await source.write_tag("Motor_Start", "true")
        assert (await source.read_tag("Motor_Start")).value is True
        await asyncio.sleep(0.1)
        assert received[-1].value is True


async def test_async_callback_supported(registry):
    got = asyncio.Event()

    async def callback(value):
        got.set()

    async with MockTagSource(registry, update_interval_s=0.02) as source:
        source.subscribe("Tank_Level", callback)
        await asyncio.wait_for(got.wait(), 1)


async def test_write_protection(registry):
    async with MockTagSource(registry) as source:
        with pytest.raises(TagNotWritableError):
            await source.write_tag("Tank_Level", 10)
        with pytest.raises(TagValueError):
            await source.write_tag("Recipe_Number", 99999)  # Int16
        with pytest.raises(UnknownTagError):
            await source.write_tag("Nope", 1)


async def test_failing_callback_does_not_break_others(registry):
    good = []

    def broken(value):
        raise RuntimeError("boom")

    async with MockTagSource(registry) as source:
        source.subscribe("Speed_Setpoint", broken)
        source.subscribe("Speed_Setpoint", good.append)
        await source.write_tag("Speed_Setpoint", 100)
        assert good[-1].value == 100.0


def test_factory(registry, config):
    assert isinstance(create_source("mock", registry, config), MockTagSource)
