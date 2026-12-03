"""Widget HMI. L'import dei moduli registra i tipi in `WIDGET_TYPES`."""

from .base import WIDGET_TYPES, HmiWidget, PropDef, UnknownWidget, create_widget, register_widget
from .bar_gauge import BarGaugeWidget
from .button import ButtonWidget
from .led import LedWidget
from .numeric_display import NumericDisplayWidget
from .numeric_input import NumericInputWidget

__all__ = [
    "WIDGET_TYPES",
    "BarGaugeWidget",
    "ButtonWidget",
    "HmiWidget",
    "LedWidget",
    "NumericDisplayWidget",
    "NumericInputWidget",
    "PropDef",
    "UnknownWidget",
    "create_widget",
    "register_widget",
]
