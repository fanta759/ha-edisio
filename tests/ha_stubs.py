"""Faux modules Home Assistant, juste assez complets pour importer et exercer le code de
l'intégration. Ils traduisent MES hypothèses sur l'API de Home Assistant : ils attrapent
les fautes de frappe et les incohérences internes, pas les écarts avec la vraie API.
"""
import enum
import sys
import types


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


class _Entity:
    def async_on_remove(self, func):
        self.__dict__.setdefault("removers", []).append(func)

    def async_write_ha_state(self):
        self.__dict__["writes"] = self.__dict__.get("writes", 0) + 1

    async def async_added_to_hass(self):
        pass


class _EventEntity(_Entity):
    def _trigger_event(self, event_type, event_attributes=None):
        if event_type not in self._attr_event_types:
            raise ValueError(f"type d'événement inconnu : {event_type}")
        self.__dict__.setdefault("triggered", []).append((event_type, event_attributes))


class _RestoreSensor(_Entity):
    async def async_get_last_sensor_data(self):
        return self.__dict__.get("restored")


class _Flow:
    hass = None
    unique_id = None

    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)

    def async_show_form(self, **kw):
        return {"type": "form", **kw}

    def async_create_entry(self, **kw):
        return {"type": "create_entry", **kw}

    def async_show_menu(self, **kw):
        return {"type": "menu", **kw}

    def async_show_progress(self, **kw):
        return {"type": "progress", **kw}

    def async_show_progress_done(self, **kw):
        return {"type": "progress_done", **kw}

    def async_abort(self, **kw):
        return {"type": "abort", **kw}

    def add_suggested_values_to_schema(self, schema, values):
        return schema

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        pass

    def _async_current_entries(self):
        return []

    def _async_abort_entries_match(self, match):
        pass


class _Config:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


class _Required:
    def __init__(self, key, default=None):
        self.key, self.default = key, default


class _Error(Exception):
    def __init__(self, *args, **kwargs):
        super().__init__(*args)
        self.kwargs = kwargs


class _Enum(enum.Enum):
    pass


def install():
    if "homeassistant" in sys.modules:
        return
    platform = enum.Enum("Platform", {"LIGHT": "light", "EVENT": "event", "SENSOR": "sensor",
                                         "BINARY_SENSOR": "binary_sensor"})
    category = enum.Enum("EntityCategory", {"DIAGNOSTIC": "diagnostic"})
    volt = enum.Enum("UnitOfElectricPotential", {"VOLT": "V"})
    class _ConfigEntry:
        def __class_getitem__(cls, item):
            return cls
    _module("homeassistant")
    _module("homeassistant.config_entries", ConfigEntry=_ConfigEntry, ConfigFlow=_Flow,
            ConfigFlowResult=dict, OptionsFlow=_Flow,
            ConfigEntryState=enum.Enum("ConfigEntryState", "LOADED NOT_LOADED SETUP_ERROR"))
    _module("homeassistant.const", Platform=platform, EntityCategory=category,
            UnitOfElectricPotential=volt, CONF_NAME="name", ATTR_ENTITY_ID="entity_id")
    _module("homeassistant.core", HomeAssistant=object, ServiceCall=object,
            SupportsResponse=enum.Enum("SupportsResponse", "NONE OPTIONAL ONLY"), callback=lambda func: func)
    _module("homeassistant.exceptions", ConfigEntryNotReady=_Error, HomeAssistantError=_Error,
            ServiceValidationError=_Error)
    helpers = _module("homeassistant.helpers")
    registry = _module("homeassistant.helpers.device_registry", DeviceInfo=dict, DeviceEntry=object,
                       async_get=None, async_entries_for_config_entry=None)
    _module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
    entity_registry = _module("homeassistant.helpers.entity_registry", async_get=None,
                              async_entries_for_config_entry=None)
    _module("homeassistant.helpers.selector",
            SelectSelector=_Config, SelectSelectorConfig=_Config, SelectOptionDict=dict,
            SelectSelectorMode=enum.Enum("SelectSelectorMode", "DROPDOWN LIST"),
            NumberSelector=_Config, NumberSelectorConfig=_Config, BooleanSelector=_Config,
            AreaSelector=_Config,
            NumberSelectorMode=enum.Enum("NumberSelectorMode", "BOX SLIDER"))
    issues = _module("homeassistant.helpers.issue_registry", created={},
                     IssueSeverity=enum.Enum("IssueSeverity", {"ERROR": "error", "WARNING": "warning"}))
    issues.async_create_issue = lambda hass, domain, issue_id, **kw: issues.created.__setitem__(
        (domain, issue_id), kw)
    issues.async_delete_issue = lambda hass, domain, issue_id: issues.created.pop((domain, issue_id), None)
    helpers.issue_registry = issues
    helpers.device_registry = registry
    helpers.area_registry = _module("homeassistant.helpers.area_registry", async_get=None)
    helpers.entity_registry = entity_registry
    helpers.config_validation = _module("homeassistant.helpers.config_validation",
                                        config_entry_only_config_schema=lambda domain: {}, entity_id=str,
                                        entity_ids=lambda v: [v] if isinstance(v, str) else list(v))
    helpers.selector = sys.modules["homeassistant.helpers.selector"]
    components = _module("homeassistant.components")
    notifications = []
    components.persistent_notification = _module(
        "homeassistant.components.persistent_notification",
        created=notifications,
        async_create=lambda hass, message, title=None, notification_id=None: notifications.append(
            {"message": message, "title": title, "notification_id": notification_id}),
    )
    _module("homeassistant.components.light", ATTR_BRIGHTNESS="brightness", LightEntity=_Entity,
            ColorMode=enum.Enum("ColorMode", {"BRIGHTNESS": "brightness", "ONOFF": "onoff"}))
    _module("homeassistant.components.event", EventEntity=_EventEntity,
            EventDeviceClass=enum.Enum("EventDeviceClass", {"BUTTON": "button"}))
    _module("homeassistant.components.binary_sensor", BinarySensorEntity=_Entity,
            BinarySensorDeviceClass=enum.Enum("BinarySensorDeviceClass", {"PROBLEM": "problem"}))
    _module("homeassistant.components.sensor", RestoreSensor=_RestoreSensor,
            SensorDeviceClass=enum.Enum("SensorDeviceClass", {"VOLTAGE": "voltage"}),
            SensorStateClass=enum.Enum("SensorStateClass", {"MEASUREMENT": "measurement"}))
    _module("voluptuous", Schema=lambda schema: schema, Required=_Required, Optional=_Required,
            In=lambda options: options, All=lambda *rules: rules, Coerce=lambda kind: kind,
            Range=lambda **limits: limits, UNDEFINED=object())
