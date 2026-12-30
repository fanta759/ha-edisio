"""Logique de l'intégration, indépendante de Home Assistant (donc testable seule).

Le hub possède le client pyedisio et tient à jour l'état des lumières :

* interrogation périodique (désactivable), puis une seconde environ après chaque appui de
  bouton (les modules n'émettent rien seuls quand un interrupteur appairé les commande) : seules
  les lumières associées à ce bouton sont relues, aucune s'il n'a pas d'association ;
* détection d'une clé figée (elle n'acquitte plus rien alors que le port reste ouvert) ;
* état optimiste après une commande, vérifié par une interrogation ;
* un variateur déjà allumé ne reçoit jamais ON (il passerait à 100 %) ;
* registre des appareils « entendus » (appui sur R, bouton) pour l'ajout guidé ;
* événements de boutons (appui court, début et fin d'appui long) et tension de pile.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .const import KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH, LIGHT_KINDS
from .const import EVENT_HOLD_END, EVENT_HOLD_START, EVENT_OFF, EVENT_ON, EVENT_TOGGLE
from .pyedisio import (
    ButtonAction,
    ButtonEvent,
    ButtonHold,
    ConnectionClosedError,
    DeviceKind,
    DimmerStatus,
    EdisioClient,
    EdisioError,
    HoldPhase,
    OnOffStatus,
    RawStatus,
    kind_for_mid,
    levels,
    normalize_pid,
)

_LOGGER = logging.getLogger(__name__)

_CONFIG_KIND_TO_DEVICE_KIND = {
    KIND_DIMMER: DeviceKind.DIMMER,
    KIND_ON_OFF: DeviceKind.ON_OFF,
}
DEVICE_KIND_TO_CONFIG_KIND = {
    DeviceKind.BUTTON: KIND_SWITCH,
    DeviceKind.DIMMER: KIND_DIMMER,
    DeviceKind.ON_OFF: KIND_ON_OFF,
}
_PRESS_EVENT_TYPES = {
    ButtonAction.TOGGLE: EVENT_TOGGLE,
    ButtonAction.ON: EVENT_ON,
    ButtonAction.OFF: EVENT_OFF,
}


@dataclass(frozen=True)
class DeviceConfig:
    pid: str
    name: str
    kind: str
    channels: tuple[int, ...] = ()  # canaux des boutons (interrupteurs seulement)
    buttons: int = 0  # nombre de boutons utilisables, 1 à 5 (interrupteurs seulement)
    # lumières commandées par chaque bouton (canal → identifiants), relues après un appui
    links: tuple[tuple[int, tuple[str, ...]], ...] = ()
    # réglages faits sur le module (lumières) : mode variateur (variateurs) et minuterie (minutes)
    dimming: bool = True
    timer: int = 0

    @property
    def dimmable(self) -> bool:
        """Variateur dont le mode variateur est actif : réglage de luminosité possible."""
        return self.kind == KIND_DIMMER and self.dimming

    @classmethod
    def from_dict(cls, data: dict) -> "DeviceConfig":
        return cls(
            pid=normalize_pid(data["pid"]),
            name=data["name"],
            kind=data["kind"],
            channels=tuple(sorted(int(c) for c in data.get("channels", []))),
            buttons=int(data.get("buttons", 0)),
            links=_parse_links(data),
            dimming=bool(data.get("dimming", True)),
            timer=int(data.get("timer", 0)),
        )

    def targets_for(self, channel: int) -> tuple[str, ...]:
        """Lumières associées à un bouton (vide : aucune relecture après un appui)."""
        return dict(self.links).get(channel, ())

    def as_dict(self) -> dict:
        data = {
            "pid": self.pid,
            "name": self.name,
            "kind": self.kind,
            "channels": list(self.channels),
            "buttons": self.buttons,
            "links": {str(ch): list(pids) for ch, pids in self.links},
        }
        if self.kind in LIGHT_KINDS:
            data.update(dimming=self.dimming, timer=self.timer)
        return data


def _parse_links(data: dict) -> tuple[tuple[int, tuple[str, ...]], ...]:
    links = {
        int(ch): tuple(normalize_pid(p) for p in pids)
        for ch, pids in (data.get("links") or {}).items()
        if pids
    }
    # 0.1.4 : association par interrupteur (« targets »), étendue à tous ses boutons
    legacy = tuple(normalize_pid(p) for p in data.get("targets", []))
    if legacy and not links:
        links = {int(ch): legacy for ch in data.get("channels", [])}
    return tuple(sorted(links.items()))


@dataclass
class LightState:
    available: bool = False
    is_on: bool | None = None
    brightness: int | None = None  # 1 à 255 ; niveau mémorisé, même éteint (variateur)
    step: int | None = None  # pas interne 0 à 64 (variateur)
    updated: float = 0.0  # dernier état confirmé par le module (horloge du hub)
    failures: int = 0


@dataclass
class HeardDevice:
    pid: str
    kind: DeviceKind
    last_seen: float
    channels: set[int] = field(default_factory=set)


@dataclass
class _Expectation:
    """Ce qu'on attend d'une commande : état et, pour une luminosité, le pas interne."""

    is_on: bool
    step: int | None = None
    retries_left: int = 2


ButtonListener = Callable[[str, int, str, dict], None]

TIMER_MARGIN = 10.0  # s ajoutées à la minuterie avant de relire (2 min mesurées ≈ 121 s)
TIMER_RECHECK = 60.0  # s : lumière encore allumée à la relecture, nouvel essai plus tard
TIMER_RECHECKS = 3


class EdisioHub:
    def __init__(
        self,
        client: EdisioClient,
        devices: list[DeviceConfig],
        *,
        poll_interval: float = 60.0,
        refresh_delay: float = 1.2,
        button_refresh_delay: float = 1.0,
        hold_refresh_delay: float = 0.8,
        unavailable_after: int = 3,
        stale_after: float = 2.0,
        command_retries: int = 2,
        frozen_after: int = 3,
        watchdog_interval: float = 900.0,
        watchdog_tick: float = 60.0,
        timer_margin: float = TIMER_MARGIN,
        timer_recheck: float = TIMER_RECHECK,
        timer_rechecks: int = TIMER_RECHECKS,
        timer_unit: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        poll_interval     : interrogation périodique de toutes les lumières (0 : désactivée) ;
        frozen_after      : envois consécutifs sans ACK (renvois compris) qui signalent une clé figée ;
        watchdog_interval : sans interrogation périodique, contrôle de la clé (une interrogation)
                            quand rien n'a été émis depuis ce délai ;
        timer_*           : relecture d'une lumière à minuterie, `timer_margin` s après la fin
                            du délai, puis jusqu'à `timer_rechecks` fois toutes les `timer_recheck` s.
        """
        self.client = client
        self.devices: dict[str, DeviceConfig] = {d.pid: d for d in devices}
        self.states: dict[str, LightState] = {
            d.pid: LightState() for d in devices if d.kind in LIGHT_KINDS
        }
        self.heard: dict[str, HeardDevice] = {}
        self.battery_raw: dict[str, int] = {}
        self.on_connection_lost: Callable[[], None] | None = None
        # Clé : None tant qu'aucun échange n'a eu lieu, True si elle acquitte, False si figée
        self.dongle_ok: bool | None = None
        self._dongle_listeners: list[Callable[[bool], None]] = []

        self._poll_interval = poll_interval
        self._refresh_delay = refresh_delay
        self._button_refresh_delay = button_refresh_delay
        self._hold_refresh_delay = hold_refresh_delay
        self._unavailable_after = unavailable_after
        self._stale_after = stale_after
        self._command_retries = command_retries
        self._frozen_after = frozen_after
        self._watchdog_interval = watchdog_interval
        self._watchdog_tick = watchdog_tick
        self._timer_margin = timer_margin
        self._timer_recheck = timer_recheck
        self._timer_rechecks = timer_rechecks
        self._timer_unit = timer_unit  # secondes par minute de minuterie (réduit dans les tests)
        self._last_exchange = clock()
        self._pending_refresh: set[str] = set()
        self._expected: dict[str, _Expectation] = {}
        self._clock = clock

        self._light_listeners: dict[str, list[Callable[[], None]]] = {}
        self._button_listeners: list[ButtonListener] = []
        self._channel_listeners: list[Callable[[str, int], None]] = []
        self._battery_listeners: dict[str, list[Callable[[int], None]]] = {}
        self._refresh_lock = asyncio.Lock()
        self._timers: dict[object, asyncio.TimerHandle] = {}
        self._tasks: set[asyncio.Task] = set()
        self._poll_task: asyncio.Task | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._lost = False

    # --- cycle de vie -----------------------------------------------------

    async def async_start(self) -> None:
        self._unsubscribe = self.client.add_listener(self._on_event)
        self._poll_task = asyncio.get_running_loop().create_task(self._poll_loop())

    async def async_stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()
        self._expected.clear()
        tasks = list(self._tasks)
        if self._poll_task is not None:
            tasks.append(self._poll_task)
            self._poll_task = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._tasks.clear()

    @property
    def connected(self) -> bool:
        return not self.client.is_closed

    # --- abonnements ------------------------------------------------------

    def add_light_listener(self, pid: str, callback: Callable[[], None]) -> Callable[[], None]:
        self._light_listeners.setdefault(pid, []).append(callback)
        return lambda: self._light_listeners.get(pid, []).remove(callback)

    def add_button_listener(self, callback: ButtonListener) -> Callable[[], None]:
        self._button_listeners.append(callback)
        return lambda: self._button_listeners.remove(callback)

    def add_channel_listener(self, callback: Callable[[str, int], None]) -> Callable[[], None]:
        self._channel_listeners.append(callback)
        return lambda: self._channel_listeners.remove(callback)

    def add_dongle_listener(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Appelé avec False quand la clé est jugée figée, puis True quand elle répond à nouveau."""
        self._dongle_listeners.append(callback)
        return lambda: self._dongle_listeners.remove(callback)

    def add_battery_listener(self, pid: str, callback: Callable[[int], None]) -> Callable[[], None]:
        self._battery_listeners.setdefault(pid, []).append(callback)
        return lambda: self._battery_listeners.get(pid, []).remove(callback)

    def now(self) -> float:
        """Horloge du hub (celle de `HeardDevice.last_seen`)."""
        return self._clock()

    def heard_unconfigured(self, since: float | None = None) -> list[HeardDevice]:
        """Appareils entendus (depuis `since`, si donné) et pas encore configurés, le plus
        récent d'abord."""
        return sorted(
            (
                h for pid, h in self.heard.items()
                if pid not in self.devices and (since is None or h.last_seen >= since)
            ),
            key=lambda h: h.last_seen,
            reverse=True,
        )

    # --- commandes --------------------------------------------------------

    async def async_turn_on(self, pid: str, brightness: int | None = None) -> None:
        device = self.devices[pid]
        state = self.states[pid]
        if device.dimmable and brightness is not None and brightness <= 0:
            await self.async_turn_off(pid)
            return
        previous = (state.is_on, state.brightness)
        try:
            if device.dimmable:
                step = levels.step_from_brightness(brightness) if brightness is not None else state.step
                if step is None:
                    # Niveau mémorisé inconnu : un ON passerait un variateur déjà allumé à 100 %,
                    # on vérifie donc son état avant.
                    await self._ensure_fresh(pid)
                    if state.is_on:
                        _LOGGER.debug("%s : déjà allumé, ON ignoré", device.name)
                        return
                    previous = (state.is_on, state.brightness)
                    self._set_optimistic(pid, True)
                    attempts = await self.client.turn_on(pid)
                    expectation = _Expectation(True, None, self._command_retries)
                    action = "ON"
                else:
                    # Allumer par une commande DIM au niveau voulu (ou au dernier niveau connu) :
                    # idempotente, sans l'effet « 100 % » d'un ON et sans interrogation préalable.
                    self._set_optimistic(pid, True, levels.brightness_from_step(step))
                    attempts = await self.client.set_level(pid, levels.command_percent_for_step(step))
                    expectation = _Expectation(True, step, self._command_retries)
                    action = f"niveau (pas {step})"
            else:
                self._set_optimistic(pid, True)
                attempts = await self.client.turn_on(pid)
                expectation = _Expectation(True, None, self._command_retries)
                action = "ON"
        except EdisioError as err:
            self._restore(pid, previous)
            if isinstance(err, ConnectionClosedError):
                self._connection_lost()
            else:
                self._check_dongle()
            raise
        self._check_dongle()
        _LOGGER.debug("%s : %s envoyé (ACK à l'essai %d)", device.name, action, attempts)
        self._expect(pid, expectation)
        self._start_timer_check(pid)

    async def async_turn_off(self, pid: str) -> None:
        state = self.states[pid]
        previous = (state.is_on, state.brightness)
        self._set_optimistic(pid, False)  # l'interface réagit tout de suite
        try:
            attempts = await self.client.turn_off(pid)
        except EdisioError as err:
            self._restore(pid, previous)
            if isinstance(err, ConnectionClosedError):
                self._connection_lost()
            else:
                self._check_dongle()
            raise
        self._check_dongle()
        _LOGGER.debug("%s : OFF envoyé (ACK à l'essai %d)", self.devices[pid].name, attempts)
        self._expect(pid, _Expectation(False, None, self._command_retries))
        self._cancel(("timer", pid))

    # --- vérification des commandes ---------------------------------------

    def _expect(self, pid: str, expectation: _Expectation) -> None:
        """Relit l'état après un délai : si le module n'a pas appliqué la commande, on la renvoie."""
        self._expected[pid] = expectation
        self._schedule(("verify", pid), self._refresh_delay, lambda: self._verify(pid))

    async def _verify(self, pid: str) -> None:
        expectation = self._expected.get(pid)
        name = self.devices[pid].name
        if not await self.async_refresh(pid):
            if expectation is not None and expectation.retries_left > 0:
                expectation.retries_left -= 1
                self._schedule(("verify", pid), 1.0, lambda: self._verify(pid))
            else:
                self._expected.pop(pid, None)
            return
        if expectation is None or self._expected.get(pid) is not expectation:
            return  # une commande plus récente a pris le relais
        state = self.states[pid]
        if expectation.is_on:
            applied = bool(state.is_on) and (
                expectation.step is None or state.step == expectation.step
            )
        else:
            applied = state.is_on is False
        if applied:
            _LOGGER.debug("%s : commande appliquée", name)
            self._expected.pop(pid, None)
            return
        if expectation.retries_left <= 0:
            _LOGGER.warning(
                "%s : commande non appliquée par le module après plusieurs essais "
                "(état lu : allumé=%s, pas=%s)", name, state.is_on, state.step,
            )
            self._expected.pop(pid, None)
            return
        expectation.retries_left -= 1
        _LOGGER.warning(
            "%s : état lu (allumé=%s, pas=%s) différent de la commande, renvoi (%d restant)",
            name, state.is_on, state.step, expectation.retries_left,
        )
        try:
            await self._resend(pid, expectation)
        except ConnectionClosedError:
            self._expected.pop(pid, None)
            self._connection_lost()
            return
        except EdisioError as err:
            _LOGGER.debug("%s : renvoi impossible : %s", name, err)
        self._check_dongle()
        self._schedule(("verify", pid), self._refresh_delay, lambda: self._verify(pid))

    async def _resend(self, pid: str, expectation: _Expectation) -> None:
        if not expectation.is_on:
            await self.client.turn_off(pid)
        elif expectation.step is not None:
            await self.client.set_level(pid, levels.command_percent_for_step(expectation.step))
        else:
            await self.client.turn_on(pid)

    # --- interrogation ----------------------------------------------------

    async def async_refresh(self, pid: str) -> bool:
        """Interroge un module ; renvoie True si son état a été lu."""
        device = self.devices[pid]
        state = self.states[pid]
        try:
            status = await self.client.query_status(
                pid, kind=_CONFIG_KIND_TO_DEVICE_KIND.get(device.kind)
            )
        except ConnectionClosedError:
            self._connection_lost()
            return False
        except EdisioError as err:
            self._check_dongle()
            state.failures += 1
            _LOGGER.debug("pas d'état pour %s (%s) : %s", device.name, pid, err)
            if state.failures >= self._unavailable_after and state.available:
                state.available = False
                self._notify_light(pid)
            return False
        _LOGGER.debug("%s : état lu %s", device.name, status)
        self._check_dongle()
        self._apply_status(status)
        return True

    async def async_refresh_one(self, pid: str) -> bool:
        """Lecture demandée (service, mise à jour d'entité) : attend les autres lectures."""
        async with self._refresh_lock:
            return await self.async_refresh(pid)

    async def async_refresh_all(self) -> None:
        await self.async_refresh_many(list(self.states))

    async def async_refresh_many(self, pids) -> None:
        async with self._refresh_lock:
            for pid in pids:
                if pid in self.states:
                    await self.async_refresh(pid)

    # --- état de la clé ---------------------------------------------------

    def _check_dongle(self) -> None:
        """Après un échange : la clé est-elle figée (plus aucun ACK) ou de nouveau active ?"""
        self._last_exchange = self._clock()
        silent = self.client.silent_sends
        if silent == 0:
            self._set_dongle_ok(True)
        elif silent >= self._frozen_after:
            self._set_dongle_ok(False)

    def _set_dongle_ok(self, ok: bool) -> None:
        if self.dongle_ok is ok:
            return
        self.dongle_ok = ok
        if ok:
            _LOGGER.info("la clé edisio répond")
        else:
            _LOGGER.warning(
                "la clé edisio ne répond plus : %d envois de suite sans accusé de réception, "
                "port série toujours ouvert (clé figée ?)", self.client.silent_sends,
            )
            for pid, state in self.states.items():
                if state.available:
                    state.available = False
                    self._notify_light(pid)
        for callback in list(self._dongle_listeners):
            self._safe_call(callback, ok)

    async def _ensure_fresh(self, pid: str) -> None:
        if self._clock() - self.states[pid].updated > self._stale_after:
            await self.async_refresh(pid)

    # --- état des lumières ------------------------------------------------

    def _apply_status(self, status) -> None:
        device = self.devices.get(status.pid)
        state = self.states.get(status.pid)
        if device is None or state is None:
            return
        was_on = state.is_on
        if isinstance(status, DimmerStatus):
            state.is_on = status.is_on
            if device.dimmable:
                state.brightness = status.brightness
                state.step = status.step
        elif isinstance(status, OnOffStatus):
            state.is_on = status.is_on
        else:
            return
        if not state.is_on:
            self._cancel(("timer", status.pid))
        elif not was_on:
            self._start_timer_check(status.pid)  # allumée autrement (bouton, au démarrage…)
        state.available = True
        state.failures = 0
        state.updated = self._clock()
        self._notify_light(status.pid)

    def _set_optimistic(self, pid: str, is_on: bool, brightness: int | None = None) -> None:
        state = self.states[pid]
        state.is_on = is_on
        if brightness is not None:
            state.brightness = brightness
        self._notify_light(pid)

    def _restore(self, pid: str, previous: tuple) -> None:
        """Annule l'état optimiste d'une commande qui n'a pas pu être envoyée."""
        state = self.states[pid]
        state.is_on, state.brightness = previous
        self._notify_light(pid)

    def _notify_light(self, pid: str) -> None:
        for callback in list(self._light_listeners.get(pid, [])):
            self._safe_call(callback)

    # --- réception --------------------------------------------------------

    def _on_event(self, event) -> None:
        try:
            if isinstance(event, ButtonEvent):
                self._on_button(event)
            elif isinstance(event, ButtonHold):
                self._on_hold(event)
            elif isinstance(event, (OnOffStatus, DimmerStatus)):
                kind = DeviceKind.DIMMER if isinstance(event, DimmerStatus) else DeviceKind.ON_OFF
                self._note_heard(event.pid, kind)
                self._apply_status(event)
            elif isinstance(event, RawStatus):
                self._note_heard(event.pid, kind_for_mid(event.mid))
        except Exception:  # noqa: BLE001
            _LOGGER.exception("erreur dans le traitement d'un événement edisio")

    def _note_heard(self, pid: str, kind: DeviceKind, channel: int | None = None) -> None:
        entry = self.heard.get(pid)
        if entry is None:
            entry = self.heard[pid] = HeardDevice(pid, kind, self._clock())
        else:
            entry.last_seen = self._clock()
            if kind is not DeviceKind.UNKNOWN:
                entry.kind = kind
        if channel is not None:
            entry.channels.add(channel)

    def _switch(self, pid: str) -> DeviceConfig | None:
        device = self.devices.get(pid)
        return device if device is not None and device.kind == KIND_SWITCH else None

    def _on_button(self, event: ButtonEvent) -> None:
        self._note_heard(event.pid, DeviceKind.BUTTON, event.channel)
        device = self._switch(event.pid)
        if device is None:
            return
        self._ensure_channel(device, event.channel)
        if event.battery_is_reliable:
            self.battery_raw[event.pid] = event.battery_raw
            for callback in list(self._battery_listeners.get(event.pid, [])):
                self._safe_call(callback, event.battery_raw)
        event_type = _PRESS_EVENT_TYPES.get(event.action)
        if event_type is not None:
            self._emit_button(event.pid, event.channel, event_type, event.action.value)
            self._schedule_refresh_for(device, event.channel, self._button_refresh_delay)

    def _on_hold(self, hold: ButtonHold) -> None:
        self._note_heard(hold.pid, DeviceKind.BUTTON, hold.channel)
        device = self._switch(hold.pid)
        if device is None:
            return
        self._ensure_channel(device, hold.channel)
        started = hold.phase is HoldPhase.START
        self._emit_button(
            hold.pid, hold.channel, EVENT_HOLD_START if started else EVENT_HOLD_END, hold.action.value
        )
        if not started:
            self._schedule_refresh_for(device, hold.channel, self._hold_refresh_delay)

    def _ensure_channel(self, device: DeviceConfig, channel: int) -> None:
        if channel in device.channels:
            return
        updated = dataclasses.replace(device, channels=tuple(sorted({*device.channels, channel})))
        self.devices[device.pid] = updated
        for callback in list(self._channel_listeners):
            self._safe_call(callback, device.pid, channel)

    def _emit_button(self, pid: str, channel: int, event_type: str, action: str) -> None:
        for callback in list(self._button_listeners):
            self._safe_call(callback, pid, channel, event_type, {"action": action})

    @staticmethod
    def _safe_call(callback, *args) -> None:
        try:
            callback(*args)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("écouteur en erreur")

    # --- tâches de fond ---------------------------------------------------

    def _spawn(self, coro: Awaitable) -> None:
        task = asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _schedule(self, key: object, delay: float, factory: Callable[[], Awaitable]) -> None:
        handle = self._timers.pop(key, None)
        if handle is not None:
            handle.cancel()

        def fire() -> None:
            self._timers.pop(key, None)
            self._spawn(factory())

        self._timers[key] = asyncio.get_running_loop().call_later(delay, fire)

    def _cancel(self, key: object) -> None:
        handle = self._timers.pop(key, None)
        if handle is not None:
            handle.cancel()

    # --- minuterie des modules ----------------------------------------------

    def _start_timer_check(self, pid: str) -> None:
        """Lumière allumée avec une minuterie réglée sur le module : relire son état à la fin du
        délai pour voir l'extinction, sans interrogation périodique."""
        timer = self.devices[pid].timer
        if timer <= 0:
            return
        self._schedule(
            ("timer", pid),
            timer * self._timer_unit + self._timer_margin,
            lambda: self._timer_check(pid, self._timer_rechecks),
        )

    async def _timer_check(self, pid: str, rechecks_left: int) -> None:
        async with self._refresh_lock:
            read = await self.async_refresh(pid)
        state = self.states[pid]
        if read and not state.is_on:
            _LOGGER.debug("%s : éteinte par sa minuterie", self.devices[pid].name)
            return
        if rechecks_left > 0:
            # encore allumée (minuterie relancée par un appui ?) ou pas de réponse : plus tard
            self._schedule(
                ("timer", pid),
                self._timer_recheck,
                lambda: self._timer_check(pid, rechecks_left - 1),
            )

    def _schedule_refresh_for(self, switch: DeviceConfig, channel: int, delay: float) -> None:
        """Relit les lumières associées au bouton ; aucune s'il n'a pas d'association."""
        targets = [pid for pid in switch.targets_for(channel) if pid in self.states]
        if not targets:
            _LOGGER.debug("%s, canal %d : aucune lumière associée, pas de relecture",
                          switch.name, channel)
            return
        self._pending_refresh.update(targets)

        async def refresh() -> None:
            pids = [pid for pid in self.states if pid in self._pending_refresh]
            self._pending_refresh.clear()
            await self.async_refresh_many(pids)

        self._schedule("refresh", delay, refresh)

    async def _poll_loop(self) -> None:
        """Lecture initiale, puis interrogation périodique ou, si elle est désactivée, simple
        contrôle de la clé quand rien n'a été émis depuis `watchdog_interval`."""
        await self._guarded(self.async_refresh_all)
        while True:
            if self._poll_interval > 0:
                await asyncio.sleep(self._poll_interval)
            else:
                remaining = self._last_exchange + self._watchdog_interval - self._clock()
                await asyncio.sleep(min(max(remaining, 0.0), self._watchdog_tick) or self._watchdog_tick)
            if self.client.is_closed:
                self._connection_lost()
                return
            if self._poll_interval > 0:
                await self._guarded(self.async_refresh_all)
            elif self._clock() - self._last_exchange >= self._watchdog_interval:
                await self._guarded(self._watchdog)

    async def _watchdog(self) -> None:
        """Une interrogation suffit à vérifier que la clé acquitte encore."""
        pids = list(self.states)
        if not pids:
            self._last_exchange = self._clock()
            return
        await self.async_refresh_many(pids[:1] if self.dongle_ok is not False else pids)

    @staticmethod
    async def _guarded(func) -> None:
        """Une erreur imprévue ne doit pas arrêter la boucle d'interrogation."""
        try:
            await func()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.exception("erreur dans l'interrogation périodique edisio")

    def _connection_lost(self) -> None:
        if self._lost:
            return
        self._lost = True
        _LOGGER.warning("liaison série edisio perdue")
        for pid, state in self.states.items():
            state.available = False
            self._notify_light(pid)
        if self.on_connection_lost is not None:
            self._safe_call(self.on_connection_lost)
