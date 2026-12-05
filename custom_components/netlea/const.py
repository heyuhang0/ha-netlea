"""Constants for the Netlea integration."""

DOMAIN = "netlea"

MANUFACTURER = "Netlea"

CONF_ADDRESS = "address"
CONF_NAME = "name"
CONF_MODEL = "model"
CONF_SYS_CONFIG_ID = "sys_config_id"
CONF_DEVICE_TYPE = "device_type"
CONF_TOKEN = "token"

DEFAULT_POLL_INTERVAL = 30

SERVICE_UUID = "0000fffa-0000-1000-8000-00805f9b34fb"
ADVERTISED_SERVICE_UUID = "0000faff-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
OTA_NOTIFY_UUID = "0000fffd-0000-1000-8000-00805f9b34fb"

PUMP_PLATFORMS = ["binary_sensor", "number", "select", "sensor", "switch"]
LIGHT_PLATFORMS = ["light", "sensor"]
