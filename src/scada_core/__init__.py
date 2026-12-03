"""Core condiviso: modelli, interfacce, registro tag, configurazione, sorgente mock."""

from .config import ConfigFile
from .errors import (
    ConfigError,
    ScadaError,
    SourceNotConnectedError,
    TagCommunicationError,
    TagNotWritableError,
    TagValueError,
    UnknownTagError,
)
from .interfaces import BaseTagSource, Subscription, TagCallback, TagSource
from .models import DataType, Quality, TagDefinition, TagValue, coerce_value, utc_now
from .registry import TagRegistry

__all__ = [
    "BaseTagSource",
    "ConfigError",
    "ConfigFile",
    "DataType",
    "Quality",
    "ScadaError",
    "SourceNotConnectedError",
    "Subscription",
    "TagCallback",
    "TagCommunicationError",
    "TagDefinition",
    "TagNotWritableError",
    "TagRegistry",
    "TagSource",
    "TagValue",
    "TagValueError",
    "UnknownTagError",
    "coerce_value",
    "utc_now",
]
