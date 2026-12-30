"""Assistant de configuration : la clé USB, puis les appareils dans les options."""
from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .const import (
    ALL_KINDS,
    CONF_AREA,
    CONF_BUTTONS,
    CONF_DEVICES,
    CONF_KIND,
    CONF_PID,
    CONF_POLL_INTERVAL,
    CONF_PORT,
    CONF_REMOVE,
    CONF_LINKS,
    CONF_DIMMING,
    CONF_TIMER,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    KIND_DIMMER,
    KIND_SWITCH,
    LIGHT_KINDS,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    TIMER_CHOICES,
)
from .hub import DEVICE_KIND_TO_CONFIG_KIND, DeviceConfig, EdisioHub
from .migration import CONF_LEGACY_ENTRY, legacy_entries
from .pyedisio import (
    SWITCH_LAYOUTS,
    channels_for_buttons,
    normalize_pid,
    open_serial,
    smallest_layout_containing,
)

TITLE = "edisio"
CONNECT_TIMEOUT = 10

_KIND_LABELS = {
    "fr": {"dimmer": "variateur", "on_off": "module on/off", "switch": "interrupteur",
           "unknown": "type inconnu"},
    "en": {"dimmer": "dimmer", "on_off": "on/off module", "switch": "switch",
           "unknown": "unknown type"},
}


LISTEN_TIMEOUT = 60.0  # s : durée de l'écoute d'un nouvel appareil
LISTEN_GRACE = 1.5  # s : après le premier appareil entendu, d'autres éventuels


async def _wait_for_new_devices(hub: EdisioHub, since: float, tick: float = 0.1) -> list[str]:
    """Identifiants des appareils non configurés entendus depuis `since` ; vide si aucun."""
    loop = asyncio.get_running_loop()
    end = loop.time() + LISTEN_TIMEOUT
    while loop.time() < end:
        if hub.heard_unconfigured(since):
            await asyncio.sleep(LISTEN_GRACE)
            break
        await asyncio.sleep(tick)
    return [h.pid for h in hub.heard_unconfigured(since)]


def _list_serial_ports() -> list[str]:
    """Ports série présents : /dev/serial/by-id d'abord (noms stables), sinon pyserial."""
    base = "/dev/serial/by-id"
    if os.path.isdir(base):
        ports = sorted(os.path.join(base, name) for name in os.listdir(base))
        if ports:
            return ports
    try:
        from serial.tools import list_ports

        return sorted(port.device for port in list_ports.comports())
    except ImportError:
        return []


async def _async_test_port(port: str) -> str | None:
    """Ouvre puis ferme le port ; renvoie une clé d'erreur ou None."""
    try:
        _, writer = await asyncio.wait_for(open_serial(port), CONNECT_TIMEOUT)
    except ImportError:
        return "missing_dependency"
    except (OSError, TimeoutError):
        return "cannot_connect"
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return None


class EdisioConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is None and legacy_entries(self.hass) and not self._async_current_entries():
            # configuration de l'ancienne version (domaine « edisio ») : proposer de la reprendre
            return self.async_show_menu(step_id="user", menu_options=["import_legacy", "port"])
        return await self.async_step_port(user_input)

    async def async_step_import_legacy(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reprend réglages et appareils de l'ancienne version ; les entités suivent au démarrage."""
        legacy = next(iter(legacy_entries(self.hass)), None)
        if legacy is None:
            return await self.async_step_port()
        port = legacy.data[CONF_PORT]
        if user_input is not None:
            await self.async_set_unique_id(port)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=TITLE,
                data={CONF_PORT: port, CONF_LEGACY_ENTRY: legacy.entry_id},
                options=dict(legacy.options),
            )
        return self.async_show_form(
            step_id="import_legacy",
            data_schema=vol.Schema({}),
            description_placeholders={
                "port": port,
                "count": str(len(legacy.options.get(CONF_DEVICES, []))),
            },
        )

    async def async_step_port(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            port = user_input[CONF_PORT].strip()
            self._async_abort_entries_match({CONF_PORT: port})
            error = await _async_test_port(port)
            if error is None:
                await self.async_set_unique_id(port)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=TITLE,
                    data={CONF_PORT: port},
                    options={CONF_DEVICES: [], CONF_POLL_INTERVAL: DEFAULT_POLL_INTERVAL},
                )
            errors["base"] = error

        ports = await self.hass.async_add_executor_job(_list_serial_ports)
        schema = vol.Schema(
            {
                vol.Required(CONF_PORT, default=ports[0] if ports else vol.UNDEFINED): (
                    selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=ports,
                            custom_value=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="port",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> "EdisioOptionsFlow":
        return EdisioOptionsFlow()


class EdisioOptionsFlow(OptionsFlow):
    """Ajout et suppression d'appareils, réglage de l'interrogation périodique."""

    def __init__(self) -> None:
        self._pid: str | None = None
        self._area: str | None = None
        self._name: str = ""
        self._listen_task: asyncio.Task | None = None
        self._candidates: list[str] = []

    # --- utilitaires ------------------------------------------------------

    def _hub(self) -> EdisioHub | None:
        runtime = getattr(self.config_entry, "runtime_data", None)
        return runtime.hub if runtime is not None else None

    def _devices(self) -> list[dict]:
        return [dict(d) for d in self.config_entry.options.get(CONF_DEVICES, [])]

    def _labels(self) -> dict[str, str]:
        return _KIND_LABELS.get(self.hass.config.language[:2], _KIND_LABELS["en"])

    def _new_device(self, device: DeviceConfig) -> dict:
        """Appareil ajouté, avec la pièce choisie : elle est appliquée au prochain chargement."""
        data = device.as_dict()
        if self._area:
            data[CONF_AREA] = self._area
        return data

    def _save(self, **changes) -> ConfigFlowResult:
        return self.async_create_entry(title="", data={**self.config_entry.options, **changes})

    # --- menu -------------------------------------------------------------

    def _switches(self) -> list[dict]:
        return [d for d in self._devices() if d["kind"] == KIND_SWITCH]

    def _lights(self) -> list[dict]:
        return [d for d in self._devices() if d["kind"] in LIGHT_KINDS]

    @staticmethod
    def _device_options(devices: list[dict]) -> list:
        return [
            selector.SelectOptionDict(value=d["pid"], label=f"{d['name']} ({d['pid']})")
            for d in devices
        ]

    @staticmethod
    def _buttons_selector() -> selector.SelectSelector:
        return selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[str(n) for n in sorted(SWITCH_LAYOUTS)],
                translation_key="buttons",
                mode=selector.SelectSelectorMode.LIST,
            )
        )

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        menu = ["add_device"]
        if self._switches():
            menu.append("edit_buttons")
            if self._lights():
                menu.append("associate")
        if self._lights():
            menu.append("light_settings")
        menu += ["remove_device", "settings"]
        return self.async_show_menu(step_id="init", menu_options=menu)

    # --- ajout ------------------------------------------------------------

    async def async_step_add_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Détection (seuls les appareils entendus pendant l'écoute) ou saisie de l'identifiant."""
        if self._hub() is None:
            return await self.async_step_add_device_manual()
        return self.async_show_menu(
            step_id="add_device", menu_options=["add_device_listen", "add_device_manual"]
        )

    async def async_step_add_device_listen(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Écoute : attend qu'un appareil non configuré se manifeste (bouton « R », appui)."""
        hub = self._hub()
        if hub is None:
            return await self.async_step_add_device_manual()
        if self._listen_task is None:
            self._listen_task = self.hass.async_create_task(_wait_for_new_devices(hub, hub.now()))
        if not self._listen_task.done():
            return self.async_show_progress(
                step_id="add_device_listen",
                progress_action="listen",
                progress_task=self._listen_task,
                description_placeholders={"seconds": str(int(LISTEN_TIMEOUT))},
            )
        try:
            self._candidates = self._listen_task.result()
        except Exception:  # noqa: BLE001
            self._candidates = []
        self._listen_task = None
        if not self._candidates:
            return self.async_show_progress_done(next_step_id="add_device_nothing")
        if len(self._candidates) == 1:
            self._pid = self._candidates[0]
            return self.async_show_progress_done(next_step_id="add_device_details")
        return self.async_show_progress_done(next_step_id="add_device_pick")

    async def async_step_add_device_nothing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rien entendu : valider relance l'écoute."""
        if user_input is not None:
            return await self.async_step_add_device_listen()
        return self.async_show_form(
            step_id="add_device_nothing",
            data_schema=vol.Schema({}),
            description_placeholders={"seconds": str(int(LISTEN_TIMEOUT))},
        )

    async def async_step_add_device_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Plusieurs appareils entendus pendant l'écoute (rare) : choisir."""
        if user_input is not None:
            self._pid = user_input[CONF_PID]
            return await self.async_step_add_device_details()
        hub = self._hub()
        labels = self._labels()
        options = []
        for pid in self._candidates:
            item = hub.heard.get(pid) if hub is not None else None
            kind = DEVICE_KIND_TO_CONFIG_KIND.get(item.kind, "unknown") if item else "unknown"
            extra = f" ({', '.join(str(c) for c in sorted(item.channels))})" if item and item.channels else ""
            options.append(selector.SelectOptionDict(value=pid, label=f"{pid} — {labels[kind]}{extra}"))
        schema = vol.Schema(
            {
                vol.Required(CONF_PID): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=options, mode=selector.SelectSelectorMode.LIST)
                )
            }
        )
        return self.async_show_form(step_id="add_device_pick", data_schema=schema)

    async def async_step_add_device_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                pid = normalize_pid(user_input[CONF_PID])
            except ValueError:
                errors[CONF_PID] = "invalid_pid"
            else:
                if any(d["pid"] == pid for d in self._devices()):
                    errors[CONF_PID] = "already_configured"
                else:
                    self._pid = pid
                    return await self.async_step_add_device_details()
        schema = vol.Schema({vol.Required(CONF_PID): str})
        return self.async_show_form(
            step_id="add_device_manual",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_add_device_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._pid is not None
        hub = self._hub()
        heard = hub.heard.get(self._pid) if hub is not None else None
        default_kind = DEVICE_KIND_TO_CONFIG_KIND.get(heard.kind) if heard else None
        default_kind = default_kind or KIND_DIMMER

        if user_input is not None:
            self._name = user_input[CONF_NAME].strip()
            self._area = user_input.get(CONF_AREA) or None
            if user_input[CONF_KIND] == KIND_SWITCH:
                return await self.async_step_add_switch_buttons()
            device = DeviceConfig(self._pid, self._name, user_input[CONF_KIND])
            return self._save(**{CONF_DEVICES: [*self._devices(), self._new_device(device)]})

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=f"edisio {self._pid[-4:]}"): str,
                vol.Required(CONF_KIND, default=default_kind): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(ALL_KINDS),
                        translation_key="kind",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(CONF_AREA): selector.AreaSelector(),
            }
        )
        return self.async_show_form(
            step_id="add_device_details",
            data_schema=schema,
            description_placeholders={"pid": self._pid},
        )

    async def async_step_add_switch_buttons(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Nombre de boutons de l'interrupteur : les trames ne permettent pas de le deviner."""
        assert self._pid is not None
        if user_input is not None:
            buttons = int(user_input[CONF_BUTTONS])
            device = DeviceConfig(
                self._pid, self._name, KIND_SWITCH, channels_for_buttons(buttons), buttons
            )
            return self._save(**{CONF_DEVICES: [*self._devices(), self._new_device(device)]})
        hub = self._hub()
        heard = hub.heard.get(self._pid) if hub is not None else None
        suggested = smallest_layout_containing(heard.channels) if heard and heard.channels else 2
        schema = vol.Schema(
            {vol.Required(CONF_BUTTONS, default=str(suggested or 5)): self._buttons_selector()}
        )
        return self.async_show_form(
            step_id="add_switch_buttons",
            data_schema=schema,
            description_placeholders={"pid": self._pid},
        )

    # --- nombre de boutons d'un interrupteur existant ---------------------

    async def async_step_edit_buttons(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        switches = self._switches()
        if not switches:
            return self.async_abort(reason="no_switches")
        if user_input is not None:
            self._pid = user_input[CONF_PID]
            return await self.async_step_edit_buttons_count()
        schema = vol.Schema(
            {
                vol.Required(CONF_PID): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=d["pid"], label=f"{d['name']} ({d['pid']})")
                            for d in switches
                        ],
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="edit_buttons", data_schema=schema)

    async def async_step_edit_buttons_count(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        devices = self._devices()
        current = next((d for d in devices if d["pid"] == self._pid), None)
        if current is None:
            return self.async_abort(reason="no_switches")
        if user_input is not None:
            buttons = int(user_input[CONF_BUTTONS])
            current["buttons"] = buttons
            current["channels"] = list(channels_for_buttons(buttons))
            return self._save(**{CONF_DEVICES: devices})
        known = current.get("buttons") or smallest_layout_containing(current.get("channels", [])) or 2
        schema = vol.Schema({vol.Required(CONF_BUTTONS, default=str(known)): self._buttons_selector()})
        return self.async_show_form(
            step_id="edit_buttons_count",
            data_schema=schema,
            description_placeholders={"name": current["name"], "pid": current["pid"]},
        )

    # --- réglages d'une lumière (type, mode variateur, minuterie) -------------

    async def async_step_light_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choix de la lumière à régler ; son entité est conservée."""
        lights = self._lights()
        if not lights:
            return self.async_abort(reason="no_lights")
        if user_input is not None:
            self._pid = user_input[CONF_PID]
            return await self.async_step_light_settings_form()
        schema = vol.Schema(
            {
                vol.Required(CONF_PID): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=self._device_options(lights),
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="light_settings", data_schema=schema)

    async def async_step_light_settings_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Réglages faits sur le module, décrits à l'intégration (elle ne peut pas les écrire)."""
        devices = self._devices()
        current = next(
            (d for d in devices if d["pid"] == self._pid and d["kind"] in LIGHT_KINDS), None
        )
        if current is None:
            return self.async_abort(reason="no_lights")
        if user_input is not None:
            current[CONF_KIND] = user_input[CONF_KIND]
            current[CONF_DIMMING] = bool(user_input.get(CONF_DIMMING, True))
            current[CONF_TIMER] = int(user_input.get(CONF_TIMER, "0"))
            return self._save(**{CONF_DEVICES: devices})
        config = DeviceConfig.from_dict(current)
        schema = vol.Schema(
            {
                vol.Required(CONF_KIND, default=config.kind): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(LIGHT_KINDS),
                        translation_key="kind",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(CONF_DIMMING, default=config.dimming): selector.BooleanSelector(),
                vol.Required(CONF_TIMER, default=str(config.timer)): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[str(t) for t in TIMER_CHOICES],
                        translation_key="timer",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="light_settings_form",
            data_schema=schema,
            description_placeholders={"name": current["name"], "pid": current["pid"]},
        )

    # --- association interrupteur → lumières -------------------------------

    async def async_step_associate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choix de l'interrupteur dont on associe les boutons à des lumières."""
        switches = self._switches()
        if not switches:
            return self.async_abort(reason="no_switches")
        if user_input is not None:
            self._pid = user_input[CONF_PID]
            return await self.async_step_associate_buttons()
        schema = vol.Schema(
            {
                vol.Required(CONF_PID): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=self._device_options(switches),
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="associate",
            data_schema=schema,
            description_placeholders={"summary": self._links_summary()},
        )

    def _entity_registry(self):
        try:
            return er.async_get(self.hass)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _button_name(registry, pid: str, channel: int) -> str:
        """Nom de l'entité du bouton (« » si inconnu)."""
        if registry is None:
            return ""
        entity_id = registry.async_get_entity_id("event", DOMAIN, f"{pid}_{channel}")
        entry = registry.async_get(entity_id) if entity_id else None
        if entry is None:
            return ""
        return entry.name or entry.original_name or entity_id

    def _channel_word(self) -> str:
        return "canal" if self.hass.config.language[:2] == "fr" else "channel"

    def _button_names(self, pid: str, channels) -> str:
        """« canal 3 : Bouton cuisine » pour chaque bouton, d'après le nom de son entité."""
        registry = self._entity_registry()
        word = self._channel_word()
        lines = []
        for channel in channels:
            name = self._button_name(registry, pid, channel)
            lines.append(f"- {word} {channel}" + (f" : {name}" if name else ""))
        return "\n".join(lines)

    def _links_summary(self) -> str:
        """Associations de tous les interrupteurs, pour les voir sans les ouvrir un par un."""
        registry = self._entity_registry()
        word = self._channel_word()
        french = self.hass.config.language[:2] == "fr"
        none = "aucune relecture" if french else "no read-back"
        light_names = {d["pid"]: d["name"] for d in self._lights()}
        blocks = []
        for switch in self._switches():
            links = dict(DeviceConfig.from_dict(switch).links)
            channels = sorted({*(int(c) for c in switch.get("channels", [])), *links})
            lines = [f"**{switch['name']}**"]
            for channel in channels:
                name = self._button_name(registry, switch["pid"], channel)
                label = f"{word} {channel}" + (f" ({name})" if name else "")
                targets = ", ".join(light_names.get(p, p) for p in links.get(channel, ()))
                lines.append(f"- {label} → {targets or none}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    async def async_step_associate_buttons(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Lumières relues après un appui sur chaque bouton (aucune : pas de relecture)."""
        devices = self._devices()
        current = next(
            (d for d in devices if d["pid"] == self._pid and d["kind"] == KIND_SWITCH), None
        )
        if current is None:
            return self.async_abort(reason="no_switches")
        lights = self._lights()
        channels = sorted(int(c) for c in current.get("channels", []))
        links = {int(ch): pids for ch, pids in DeviceConfig.from_dict(current).links}
        if user_input is not None:
            known = {d["pid"] for d in lights}
            saved = {}
            for channel in channels:
                pids = [p for p in user_input.get(f"channel_{channel}", []) if p in known]
                if pids:
                    saved[str(channel)] = pids
            current[CONF_LINKS] = saved
            current.pop("targets", None)  # ancienne association par interrupteur (0.1.4)
            return self._save(**{CONF_DEVICES: devices})
        options = self._device_options(lights)
        schema = vol.Schema(
            {
                vol.Optional(f"channel_{channel}", default=list(links.get(channel, ()))): (
                    selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                )
                for channel in channels
            }
        )
        return self.async_show_form(
            step_id="associate_buttons",
            data_schema=schema,
            description_placeholders={
                "name": current["name"],
                "pid": current["pid"],
                "buttons": self._button_names(current["pid"], channels),
            },
        )

    # --- suppression ------------------------------------------------------

    async def async_step_remove_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        devices = self._devices()
        if not devices:
            return self.async_abort(reason="no_devices")
        if user_input is not None:
            removed = set(user_input[CONF_REMOVE])
            kept = [d for d in devices if d["pid"] not in removed]
            for device in kept:  # une lumière supprimée sort aussi des associations
                if device.get(CONF_LINKS):
                    links = {
                        ch: [p for p in pids if p not in removed]
                        for ch, pids in device[CONF_LINKS].items()
                    }
                    device[CONF_LINKS] = {ch: pids for ch, pids in links.items() if pids}
            return self._save(**{CONF_DEVICES: kept})
        schema = vol.Schema(
            {
                vol.Required(CONF_REMOVE): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=d["pid"], label=f"{d['name']} ({d['pid']})")
                            for d in devices
                        ],
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="remove_device", data_schema=schema)

    # --- réglages ---------------------------------------------------------

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            interval = int(user_input[CONF_POLL_INTERVAL])
            if 0 < interval < MIN_POLL_INTERVAL:
                errors[CONF_POLL_INTERVAL] = "poll_too_short"
            else:
                return self._save(**{CONF_POLL_INTERVAL: interval})
        current = self.config_entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        schema = vol.Schema(
            {
                vol.Required(CONF_POLL_INTERVAL, default=current): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0,
                        max=MAX_POLL_INTERVAL,
                        step=1,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                )
            }
        )
        return self.async_show_form(step_id="settings", data_schema=schema, errors=errors)
