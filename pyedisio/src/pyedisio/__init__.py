"""pyedisio : client asyncio pour la clé USB edisio."""
from . import levels
from .client import (
    ConnectionClosedError,
    EdisioClient,
    EdisioError,
    NoAckError,
    NoReplyError,
)
from .devices import (
    ButtonAction,
    ButtonEvent,
    ButtonHold,
    DeviceKind,
    DimmerStatus,
    HoldPhase,
    OnOffStatus,
    RawStatus,
    decode_status,
    kind_for_mid,
)
from .protocol import Command, Frame, FrameParser, ProtocolError, normalize_pid
from .switches import (
    MODE2_OFF_CHANNELS,
    MODE2_ON_CHANNELS,
    SWITCH_LAYOUTS,
    channels_for_buttons,
    mode2_role,
    smallest_layout_containing,
)
from .transport import open_serial, pulse_control_lines

__version__ = "0.1.10"

__all__ = [
    "MODE2_OFF_CHANNELS",
    "MODE2_ON_CHANNELS",
    "SWITCH_LAYOUTS",
    "ButtonAction",
    "ButtonEvent",
    "ButtonHold",
    "Command",
    "ConnectionClosedError",
    "DeviceKind",
    "DimmerStatus",
    "EdisioClient",
    "EdisioError",
    "Frame",
    "FrameParser",
    "HoldPhase",
    "NoAckError",
    "NoReplyError",
    "OnOffStatus",
    "ProtocolError",
    "RawStatus",
    "channels_for_buttons",
    "decode_status",
    "kind_for_mid",
    "levels",
    "mode2_role",
    "normalize_pid",
    "open_serial",
    "pulse_control_lines",
    "smallest_layout_containing",
]
