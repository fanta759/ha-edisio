"""Simulation du dongle et des modules, partagée par les tests du hub et des diagnostics."""
import asyncio

import conftest_path  # noqa: F401

from custom_components.ha_edisio.const import KIND_DIMMER, KIND_ON_OFF, KIND_SWITCH
from custom_components.ha_edisio.hub import DeviceConfig, EdisioHub
from custom_components.ha_edisio.pyedisio import EdisioClient, levels
from custom_components.ha_edisio.pyedisio.protocol import Frame

ACK = bytes.fromhex("71680201")
DIMMER, ON_OFF, SWITCH = "AB000001", "AB000002", "AB000003"


class FakeClock:
    now = 100.0

    def __call__(self):
        return self.now


class SimModule:
    """Module simulé avec les comportements constatés sur le matériel."""

    def __init__(self, pid, kind, on=False, step=32):
        self.pid, self.kind, self.on, self.step = pid, kind, on, step

    @property
    def mid(self):
        return 0x02 if self.kind == KIND_DIMMER else 0x06

    def status_data(self):
        if self.kind == KIND_DIMMER:
            return bytes([2 if self.on else 0, levels.reported_from_step(self.step)])
        return bytes([1 if self.on else 0])

    def on_command(self):
        if self.kind == KIND_DIMMER and self.on:
            self.step = levels.STEPS  # ON sur un variateur déjà allumé : 100 %
        self.on = True

    def dim_command(self, percent):
        self.step, self.on = levels.step_from_percent(percent), True


class FakeDongle:
    """Faux dongle : ACK de chaque trame, applique les commandes, répond aux interrogations."""

    def __init__(self, modules):
        self.reader = asyncio.StreamReader()
        self.modules = {m.pid: m for m in modules}
        self.written = []
        self.silent = set()
        self.drop_commands = 0  # commandes acquittées mais pas appliquées par le module
        self.ack = True  # False : le dongle n'acquitte plus rien
        self.custom_replies = {}  # données READ_CUSTOM → données REPORT_CUSTOM (défaut 00 64)

    def write(self, data):
        self.written.append(Frame.from_bytes(bytes(data)))
        frame = self.written[-1]
        reply = ACK if self.ack else b""
        module = self.modules.get(frame.pid)
        if module is not None:
            lost = frame.cmd in (0x01, 0x02, 0x04) and self.drop_commands > 0
            if lost:
                self.drop_commands -= 1
            if frame.cmd == 0x20 and frame.pid not in self.silent:
                reply += Frame(frame.pid, 1, module.mid, 0x21, 5, 0, 0x21,
                               module.status_data()).to_bytes()
            elif frame.cmd == 0x23 and frame.data and frame.pid not in self.silent:
                reply += Frame(frame.pid, 1, module.mid, 0x21, 5, 0, 0x29,
                               self.custom_replies.get(frame.data, b"\x00\x64")).to_bytes()
            elif frame.cmd == 0x01 and not lost:
                module.on_command()
            elif frame.cmd == 0x02 and not lost:
                module.on = False
            elif frame.cmd == 0x04 and not lost:
                module.dim_command(frame.data[0])
        asyncio.get_running_loop().call_later(0.003, self._feed, reply)

    def _feed(self, data):
        if not self.reader._eof:  # la clé est débranchée : plus rien n'arrive
            self.reader.feed_data(data)

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass

    def commands(self, cmd, pid=None):
        return [f for f in self.written if f.cmd == cmd and (pid is None or f.pid == pid)]


async def wait_until(predicate, timeout=1.5):
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition non atteinte à temps")
        await asyncio.sleep(0.01)


async def make_hub(modules=None, *, client_clock=None, poll_interval=1000, client_options=None, **hub_kwargs):
    """Hub démarré sur un faux dongle ; renvoie (dongle, client, hub)."""
    modules = modules if modules is not None else [
        SimModule(DIMMER, KIND_DIMMER, on=False, step=32),
        SimModule(ON_OFF, KIND_ON_OFF, on=False),
    ]
    dongle = FakeDongle(modules)
    options = dict(ack_timeout=0.05, report_timeout=0.15, query_retries=0, hold_timeout=0.1)
    if client_clock is not None:
        options["clock"] = client_clock
    options.update(client_options or {})
    client = EdisioClient(dongle.reader, dongle, **options)
    await client.start()
    devices = [DeviceConfig(DIMMER, "Salon", KIND_DIMMER),
               DeviceConfig(ON_OFF, "Couloir", KIND_ON_OFF),
               DeviceConfig(SWITCH, "Interrupteur", KIND_SWITCH)]
    hub_options = dict(poll_interval=poll_interval, refresh_delay=0.05, button_refresh_delay=0.05,
                       hold_refresh_delay=0.05)
    hub_options.update(hub_kwargs)
    hub = EdisioHub(client, devices, **hub_options)
    await hub.async_start()
    return dongle, client, hub
