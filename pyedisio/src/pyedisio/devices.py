"""Types d'appareils et décodage des statuts, d'après les captures réelles.

* MID 0x01 : bouton. Un interrupteur a deux modes, vérifiés sur capture
  (canaux 7 et 8 d'un interrupteur ; les canaux 7 et 8 existent à partir de 3 boutons) :
    - mode TOGGLE : appui court = TOGGLE (0x03) ; appui long = trames répétées
      DIM_A (0x07) ;
    - mode on/off : appui court = ON (0x01) ou OFF (0x02) suivi d'une trame
      SHUTTER_OPEN (0x09) ou SHUTTER_CLOSE (0x0A), qui pilotent un volet roulant ;
      appui long = trames répétées DIM_UP (0x05) sur ON et DIM_DOWN (0x06) sur OFF ;
  pendant un appui long la trame est répétée toutes les ~208 ms ; rien n'est émis au
  relâchement (la fin se déduit d'un silence) ;
* MID 0x02 : variateur (ED-LI-07). REPORT_STATUS = 2 octets : état (00 éteint,
  02 allumé) puis niveau mémorisé (0 à 100, même éteint) ;
* MID 0x06 : module on/off (ED-LI-02). REPORT_STATUS = 1 octet : 00 éteint, 01 allumé.

Les autres MID sont inconnus : leurs statuts sont renvoyés tels quels (RawStatus).
"""
from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Union

from . import levels
from .protocol import BUTTON_MID, Command, Frame
from .switches import mode2_role


class ButtonAction(enum.Enum):
    """Sens d'une trame de bouton (voir la description des deux modes ci-dessus)."""

    TOGGLE = "toggle"
    ON = "on"
    OFF = "off"
    HOLD = "hold"  # mode TOGGLE, appui long (trames répétées)
    HOLD_UP = "hold_up"  # mode on/off, appui long sur ON
    HOLD_DOWN = "hold_down"  # mode on/off, appui long sur OFF
    SHUTTER_OPEN = "shutter_open"  # mode on/off : trame 0x09 qui suit ON (volet roulant)
    SHUTTER_CLOSE = "shutter_close"  # mode on/off : trame 0x0A qui suit OFF (volet roulant)
    UNKNOWN = "unknown"


_ACTIONS = {
    Command.TOGGLE: ButtonAction.TOGGLE,
    Command.ON: ButtonAction.ON,
    Command.OFF: ButtonAction.OFF,
    Command.DIM_A: ButtonAction.HOLD,
    Command.DIM_UP: ButtonAction.HOLD_UP,
    Command.DIM_DOWN: ButtonAction.HOLD_DOWN,
    Command.SHUTTER_OPEN: ButtonAction.SHUTTER_OPEN,
    Command.SHUTTER_CLOSE: ButtonAction.SHUTTER_CLOSE,
}


class DeviceKind(enum.Enum):
    BUTTON = "button"
    ON_OFF = "on_off"
    DIMMER = "dimmer"
    UNKNOWN = "unknown"


MID_KINDS = {
    0x01: DeviceKind.BUTTON,
    0x02: DeviceKind.DIMMER,
    0x06: DeviceKind.ON_OFF,
}


def kind_for_mid(mid: int) -> DeviceKind:
    return MID_KINDS.get(mid, DeviceKind.UNKNOWN)


@dataclass(frozen=True)
class OnOffStatus:
    pid: str
    is_on: bool


@dataclass(frozen=True)
class DimmerStatus:
    pid: str
    is_on: bool
    level_percent: int  # niveau rapporté par le module (0 à 100), mémorisé même éteint
    step: int  # pas interne (0 à 64)

    @property
    def brightness(self) -> int:
        """Luminosité Home Assistant (1 à 255)."""
        return levels.brightness_from_step(self.step)


@dataclass(frozen=True)
class RawStatus:
    pid: str
    mid: int
    data: bytes


@dataclass(frozen=True)
class ButtonEvent:
    pid: str
    channel: int  # numéro du bouton
    command: int  # commande brute de la trame (voir `action`)
    battery_raw: int  # octet BL brut : ~30 au repos, 25-26 sous charge (dixièmes de volt ?)

    @property
    def mode2_role(self) -> str | None:
        """Rôle du canal en mode on/off : 'on', 'off', ou None (canaux 2 et 5, qui gardent le
        comportement du mode TOGGLE)."""
        return mode2_role(self.channel)

    @property
    def action(self) -> ButtonAction:
        return _ACTIONS.get(self.command, ButtonAction.UNKNOWN)

    @property
    def is_toggle(self) -> bool:
        return self.action is ButtonAction.TOGGLE

    @property
    def is_on(self) -> bool:
        return self.action is ButtonAction.ON

    @property
    def is_off(self) -> bool:
        return self.action is ButtonAction.OFF

    @property
    def is_press(self) -> bool:
        """Appui court (TOGGLE, ON ou OFF)."""
        return self.action in (ButtonAction.TOGGLE, ButtonAction.ON, ButtonAction.OFF)

    @property
    def is_hold(self) -> bool:
        """Trame répétée pendant un appui long (aucune trame au relâchement)."""
        return self.action in (ButtonAction.HOLD, ButtonAction.HOLD_UP, ButtonAction.HOLD_DOWN)

    @property
    def is_shutter(self) -> bool:
        return self.action in (ButtonAction.SHUTTER_OPEN, ButtonAction.SHUTTER_CLOSE)

    @property
    def battery_is_reliable(self) -> bool:
        """BL baisse sur les trames qui suivent la première (30 puis 26, 25) : on ne
        l'utilise que sur la première trame d'un appui court."""
        return self.is_press


class HoldPhase(enum.Enum):
    START = "start"
    END = "end"


@dataclass(frozen=True)
class ButtonHold:
    """Début ou fin d'un appui long, synthétisés par le client.

    Le matériel n'émet rien au relâchement : la fin est déduite d'un silence.
    """

    pid: str
    channel: int
    action: ButtonAction  # HOLD, HOLD_UP ou HOLD_DOWN
    phase: HoldPhase


Status = Union[OnOffStatus, DimmerStatus, RawStatus]


def decode_status(frame: Frame, kind: DeviceKind | None = None) -> Status:
    """Décode un REPORT_STATUS ; `kind` ne sert que si le MID n'est pas reconnu.

    Le type annoncé par le module prime sur celui configuré : un variateur dont le mode variateur
    est coupé (réglage du module) peut être configuré « on/off » et répond toujours en variateur.
    """
    if frame.cmd != Command.REPORT_STATUS:
        raise ValueError("ce n'est pas un REPORT_STATUS")
    announced = kind_for_mid(frame.mid)
    kind = announced if announced is not DeviceKind.UNKNOWN else kind
    data = frame.data
    if kind is DeviceKind.ON_OFF and len(data) == 1:
        return OnOffStatus(frame.pid, data[0] != 0)
    if kind is DeviceKind.DIMMER and len(data) == 2:
        level = min(data[1], 100)
        return DimmerStatus(frame.pid, data[0] != 0, level, levels.step_from_reported(level))
    return RawStatus(frame.pid, frame.mid, data)


def decode_button_event(frame: Frame) -> ButtonEvent | None:
    """ButtonEvent pour une trame émise par un bouton, sinon None."""
    if frame.mid != BUTTON_MID:
        return None
    return ButtonEvent(frame.pid, frame.cid, frame.cmd, frame.bl)
