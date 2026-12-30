"""Client asyncio pour la clé edisio.

* envoi avec attente de l'accusé de réception (ACK) du dongle et renvoi ;
* élimination des doublons : chaque trame radio est émise en 2 à 4 exemplaires
  espacés de moins de 100 ms ;
* interrogation d'état avec attente de la réponse du module ;
* notification des appuis de boutons et des statuts à des écouteurs ;
* appuis longs : début et fin synthétisés (ButtonHold), la fin étant déduite d'un silence.

Observations sur le matériel : le premier envoi qui suit une réception n'est en pratique
jamais acquitté par le dongle, d'où le renvoi automatique. On ignore si les modules ratent
parfois une commande émise juste après leur propre réponse : `tx_guard` impose un silence
minimal avant d'émettre, et l'intégration Home Assistant vérifie l'état après chaque commande
(avec renvoi). La bibliothèque ne propose pas de TOGGLE : son effet sur un module n'est pas établi.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Callable, Union

from . import levels
from .devices import (
    ButtonEvent,
    ButtonHold,
    DeviceKind,
    DimmerStatus,
    HoldPhase,
    OnOffStatus,
    RawStatus,
    Status,
    decode_button_event,
    decode_status,
)
from .protocol import (
    Ack,
    Command,
    Frame,
    FrameParser,
    Junk,
    command_frame,
    normalize_pid,
    query_frame,
    read_custom_frame,
)

_LOGGER = logging.getLogger(__name__)

_IDLE_FLUSH = 0.25  # silence (s) après lequel les octets orphelins sont abandonnés

Event = Union[ButtonEvent, ButtonHold, OnOffStatus, DimmerStatus, RawStatus, Frame]
Listener = Callable[[Event], None]


class EdisioError(Exception):
    """Erreur de la bibliothèque."""


class NoAckError(EdisioError):
    """Le dongle n'a pas acquitté la trame après tous les essais."""


class NoReplyError(EdisioError):
    """Le module n'a pas répondu à l'interrogation d'état."""


class ConnectionClosedError(EdisioError):
    """La liaison série est fermée."""


class EdisioClient:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        ack_timeout: float = 0.2,
        retries: int = 2,
        report_timeout: float = 1.5,
        query_retries: int = 2,
        dedupe_window: float = 0.15,
        hold_timeout: float = 0.6,
        tx_guard: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        ack_timeout   : attente de l'ACK (il arrive 80 à 100 ms après l'envoi) ;
        retries       : renvois si pas d'ACK (donc retries + 1 essais) ;
        report_timeout: attente de la réponse du module (elle arrive ~0,4 s après) ;
        query_retries : nouvelles interrogations si le module ne répond pas ;
        dedupe_window : deux trames identiques plus proches que cela sont un doublon
                        (copies radio : 80 ms au plus ; répétition d'un appui long : 208 ms) ;
        hold_timeout  : silence qui marque la fin d'un appui long (période 208 ms, un peu
                        plus si une trame est perdue) ;
        tx_guard      : silence minimal (s) après la dernière trame reçue avant d'émettre
                        (0 : désactivé). Précaution contre les commandes ratées juste après
                        une réponse de module ; 0,6 s est conseillé.
        """
        self._reader = reader
        self._writer = writer
        self._ack_timeout = ack_timeout
        self._retries = retries
        self._report_timeout = report_timeout
        self._query_retries = query_retries
        self._dedupe_window = dedupe_window
        self._tx_guard = tx_guard
        self._last_frame_rx = float("-inf")  # horloge monotonic de la dernière trame reçue
        self._last_tx = float("-inf")  # horloge monotonic de la dernière trame émise
        self._clock = clock
        self._parser = FrameParser()
        self._ack = asyncio.Event()
        self._tx_lock = asyncio.Lock()
        self._listeners: list[Listener] = []
        self._waiters: dict[str, list[asyncio.Future[Frame]]] = {}
        self._raw_watchers: list[Callable[[Frame], None]] = []  # toutes les trames, doublons compris
        self._seen: dict[tuple, float] = {}
        self._hold_timeout = hold_timeout
        self._holds: dict[tuple, asyncio.TimerHandle] = {}
        self._task: asyncio.Task | None = None
        self._closed = False
        self._silent_sends = 0  # envois consécutifs restés sans ACK après tous les essais

    # --- cycle de vie -----------------------------------------------------

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._read_loop())

    async def close(self) -> None:
        self._closed = True
        for handle in self._holds.values():
            handle.cancel()
        self._holds.clear()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._writer.close()
        with contextlib.suppress(Exception):
            await self._writer.wait_closed()
        self._fail_waiters(ConnectionClosedError("client fermé"))

    async def __aenter__(self) -> "EdisioClient":
        await self.start()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    @property
    def tx_guard(self) -> float:
        """Silence minimal (s) imposé après une réception avant d'émettre."""
        return self._tx_guard

    @tx_guard.setter
    def tx_guard(self, value: float) -> None:
        self._tx_guard = max(0.0, float(value))

    @property
    def is_closed(self) -> bool:
        """Vrai quand la liaison série est fermée ou perdue."""
        return self._closed

    @property
    def silent_sends(self) -> int:
        """Nombre d'envois consécutifs restés sans ACK malgré les renvois (0 dès qu'un ACK arrive).

        Une valeur qui grimpe signale une clé figée : elle n'acquitte plus rien, alors que le port
        série reste ouvert (observé sur le matériel ; seul un débranchement la relance).
        """
        return self._silent_sends

    # --- écouteurs --------------------------------------------------------

    def add_listener(self, callback: Listener) -> Callable[[], None]:
        """Reçoit ButtonEvent, ButtonHold, statuts (OnOffStatus, DimmerStatus, RawStatus) et autres trames.

        Renvoie une fonction qui retire l'écouteur.
        """
        self._listeners.append(callback)

        def remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return remove

    # --- émission ---------------------------------------------------------

    async def send_frame(self, frame: Frame, *, retries: int | None = None) -> int:
        """Envoie une trame et attend l'ACK ; renvoie le nombre d'essais utilisés."""
        if self._closed:
            raise ConnectionClosedError("liaison série fermée")
        attempts = (self._retries if retries is None else retries) + 1
        async with self._tx_lock:
            await self._wait_quiet()
            for attempt in range(1, attempts + 1):
                if self._closed:
                    raise ConnectionClosedError("liaison série fermée")
                self._ack.clear()
                started = self._last_tx = time.monotonic()
                try:
                    self._writer.write(frame.to_bytes())
                    await self._writer.drain()
                except (asyncio.CancelledError, KeyboardInterrupt):
                    raise
                except Exception as err:  # SerialException, OSError… : clé débranchée
                    self._closed = True
                    raise ConnectionClosedError(f"écriture impossible : {err}") from err
                try:
                    await asyncio.wait_for(self._ack.wait(), self._ack_timeout)
                except asyncio.TimeoutError:
                    _LOGGER.debug("pas d'ACK (essai %d/%d) : %s", attempt, attempts, frame)
                    continue
                _LOGGER.debug(
                    "ACK en %.0f ms (essai %d/%d) : %s",
                    (time.monotonic() - started) * 1000, attempt, attempts, frame,
                )
                self._silent_sends = 0
                return attempt
        if self._closed:
            raise ConnectionClosedError("liaison série fermée")
        self._silent_sends += 1
        raise NoAckError(f"pas d'ACK après {attempts} essai(s) : {frame}")

    async def _wait_quiet(self) -> None:
        """Respecte le silence `tx_guard` après la dernière trame reçue."""
        while self._tx_guard > 0:
            remaining = self._tx_guard - (time.monotonic() - self._last_frame_rx)
            if remaining <= 0:
                return
            _LOGGER.debug("attente de %.0f ms après une réception avant d'émettre", remaining * 1000)
            await asyncio.sleep(remaining)

    async def turn_on(self, pid: str, *, channel: int = 1) -> int:
        """Envoie ON.

        Attention, sur un variateur, ON peut passer la luminosité à 100 % : constaté sur un
        variateur déjà allumé, et le 21/12/2026 aussi depuis l'état éteint (niveau mémorisé 23 %).
        Pour allumer un variateur à un niveau donné, utiliser set_level ou set_brightness.
        """
        return await self.send_frame(command_frame(pid, Command.ON, channel=channel))

    async def turn_off(self, pid: str, *, channel: int = 1) -> int:
        return await self.send_frame(command_frame(pid, Command.OFF, channel=channel))

    async def set_level(self, pid: str, percent: int, *, channel: int = 1) -> int:
        """Commande DIM de 0 à 100 %. Le niveau 0 allume au minimum (n'éteint pas)."""
        if not 0 <= percent <= 100:
            raise ValueError(f"pourcentage hors limites : {percent}")
        frame = command_frame(pid, Command.DIM, channel=channel, data=bytes([percent]))
        return await self.send_frame(frame)

    async def set_brightness(self, pid: str, brightness: int, *, channel: int = 1) -> int:
        """Luminosité Home Assistant (0 à 255) ; 0 éteint, sinon DIM au pas le plus proche."""
        if not 0 <= brightness <= 255:
            raise ValueError(f"luminosité hors limites : {brightness}")
        if brightness == 0:
            return await self.turn_off(pid, channel=channel)
        percent = levels.command_percent_for_brightness(brightness)
        return await self.set_level(pid, percent, channel=channel)

    async def query_status(
        self, pid: str, *, channel: int = 1, kind: DeviceKind | None = None
    ) -> Status:
        """Interroge un module et renvoie son statut décodé.

        Lève NoReplyError si le module ne répond pas après les renvois.
        """
        pid = normalize_pid(pid)
        frame = query_frame(pid, channel=channel)
        loop = asyncio.get_running_loop()
        last_error: Exception | None = None
        for _ in range(self._query_retries + 1):
            waiter: asyncio.Future[Frame] = loop.create_future()
            self._waiters.setdefault(pid, []).append(waiter)
            try:
                started = time.monotonic()
                await self.send_frame(frame)
                reply = await asyncio.wait_for(waiter, self._report_timeout)
                _LOGGER.debug("réponse de %s en %.0f ms", pid, (time.monotonic() - started) * 1000)
                return decode_status(reply, kind)
            except (asyncio.TimeoutError, NoAckError) as err:
                last_error = err
            finally:
                waiters = self._waiters.get(pid, [])
                if waiter in waiters:
                    waiters.remove(waiter)
                if waiter.done() and not waiter.cancelled():
                    waiter.exception()  # marque l'exception comme lue (évite un message parasite)
        raise NoReplyError(f"pas de réponse de {pid}") from last_error

    async def read_custom(
        self, pid: str, data: bytes, *, channel: int = 1, wait: float = 1.5
    ) -> tuple[int, list[Frame]]:
        """Envoie READ_CUSTOM (lecture seule) et collecte les trames du module pendant `wait`.

        Renvoie (essais avant l'ACK, trames reçues de ce module). Lève NoAckError sans ACK.
        """
        pid = normalize_pid(pid)
        frame = read_custom_frame(pid, data, channel=channel)
        received: list[Frame] = []
        sent_at = [float("inf")]

        def watch(item: Frame) -> None:
            if item.pid == pid and time.monotonic() >= sent_at[0]:
                received.append(item)

        self._raw_watchers.append(watch)
        try:
            sent_at[0] = time.monotonic()
            attempts = await self.send_frame(frame)
            await asyncio.sleep(wait)
        finally:
            self._raw_watchers.remove(watch)
        return attempts, received

    # --- réception --------------------------------------------------------

    async def _read_loop(self) -> None:
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(self._reader.read(256), _IDLE_FLUSH)
                except asyncio.TimeoutError:
                    items = self._parser.flush()
                else:
                    if not chunk:
                        break
                    items = self._parser.feed(chunk)
                for item in items:
                    self._dispatch(item)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("erreur dans la boucle de lecture")
        finally:
            self._closed = True
            self._fail_waiters(ConnectionClosedError("liaison série fermée"))

    def _dispatch(self, item: Frame | Ack | Junk) -> None:
        if isinstance(item, Ack):
            self._ack.set()
        elif isinstance(item, Junk):
            _LOGGER.debug("octets hors trame : %s", item.data.hex().upper())
        else:
            self._last_frame_rx = time.monotonic()
            self._handle_frame(item)

    def _handle_frame(self, frame: Frame) -> None:
        for watcher in list(self._raw_watchers):
            watcher(frame)
        if frame.cmd == Command.REPORT_STATUS and time.monotonic() >= self._last_tx:
            # Une réponse reçue après notre dernière émission résout l'attente, même si une réponse
            # identique est arrivée peu avant : le dédoublonnage ne concerne que les écouteurs.
            for waiter in self._waiters.get(frame.pid, []):
                if not waiter.done():
                    waiter.set_result(frame)
        now = self._clock()
        self._seen = {k: t for k, t in self._seen.items() if now - t < 5.0}
        last = self._seen.get(frame.key)
        if last is not None and now - last < self._dedupe_window:
            return  # doublon radio
        self._seen[frame.key] = now

        if frame.cmd == Command.REPORT_STATUS:
            self._notify(decode_status(frame))
            return
        event = decode_button_event(frame)
        if event is None:
            self._notify(frame)
            return
        self._notify(event)
        if event.is_hold:
            self._track_hold(event)

    def _track_hold(self, event: ButtonEvent) -> None:
        key = (event.pid, event.channel, event.command)
        handle = self._holds.pop(key, None)
        if handle is not None:
            handle.cancel()
        else:
            self._notify(ButtonHold(event.pid, event.channel, event.action, HoldPhase.START))
        self._holds[key] = asyncio.get_running_loop().call_later(
            self._hold_timeout, self._end_hold, key, event
        )

    def _end_hold(self, key: tuple, event: ButtonEvent) -> None:
        self._holds.pop(key, None)
        self._notify(ButtonHold(event.pid, event.channel, event.action, HoldPhase.END))

    def _notify(self, event: Event) -> None:
        for callback in list(self._listeners):
            try:
                callback(event)
            except Exception:
                _LOGGER.exception("écouteur en erreur")

    def _fail_waiters(self, error: Exception) -> None:
        for waiters in self._waiters.values():
            for waiter in waiters:
                if not waiter.done():
                    waiter.set_exception(error)
        self._waiters.clear()
