"""Widget HMI. L'import dei moduli registra i tipi in `WIDGET_TYPES`."""

from .base import WIDGET_TYPES, HmiWidget, PropDef, UnknownWidget, create_widget, register_widget
from .ais_targets import AisTargetsWidget
from .bar_gauge import BarGaugeWidget
from .button import ButtonWidget
from .camera import CameraWidget
from .clock import ClockWidget
from .gauge import GaugeWidget
from .image import ImageWidget
from .led import LedWidget
from .macro_button import MacroButtonWidget
from .multistate import MultiStateWidget
from .numeric_display import NumericDisplayWidget
from .numeric_input import NumericInputWidget
from .page_button import PageButtonWidget
from .recipe_button import RecipeButtonWidget
from .slider import KnobWidget, SliderWidget
from .shapes import EllipseShape, LineShape, PolygonShape, RectShape, ShapeWidget
from .text import TextWidget
from .text_input import TextInputWidget
from .trend import TrendWidget
from .viewer_button import ViewerButtonWidget

__all__ = [
    "WIDGET_TYPES",
    "AisTargetsWidget",
    "BarGaugeWidget",
    "EllipseShape",
    "LineShape",
    "PolygonShape",
    "RectShape",
    "ShapeWidget",
    "SliderWidget",
    "ButtonWidget",
    "CameraWidget",
    "ClockWidget",
    "GaugeWidget",
    "HmiWidget",
    "ImageWidget",
    "KnobWidget",
    "LedWidget",
    "MacroButtonWidget",
    "MultiStateWidget",
    "NumericDisplayWidget",
    "NumericInputWidget",
    "PageButtonWidget",
    "PropDef",
    "RecipeButtonWidget",
    "TextInputWidget",
    "TextWidget",
    "TrendWidget",
    "UnknownWidget",
    "ViewerButtonWidget",
    "create_widget",
    "register_widget",
]
