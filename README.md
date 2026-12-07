# Netlea for Home Assistant

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=heyuhang0&repository=ha-netlea&category=integration)

[![Release](https://img.shields.io/github/v/release/heyuhang0/ha-netlea)](https://github.com/heyuhang0/ha-netlea/releases)
[![Validate](https://github.com/heyuhang0/ha-netlea/actions/workflows/validate.yml/badge.svg)](https://github.com/heyuhang0/ha-netlea/actions/workflows/validate.yml)
[![Tests](https://github.com/heyuhang0/ha-netlea/actions/workflows/tests.yml/badge.svg)](https://github.com/heyuhang0/ha-netlea/actions/workflows/tests.yml)

Local Bluetooth control of **Netlea / Aqua Time (水族时光)** aquarium pumps and
lights. No cloud and no Netlea account. Works with a local Bluetooth adapter or
an ESPHome Bluetooth proxy.

- **Pumps:** power, Flow / Wave / Feed / Pause, flow and wave levels, feed
  duration, alarms, device settings, estimated power.
- **Lights:** on/off, the app's preset scenes (as effects) with their brightness
  levels, custom RGBW colour, estimated power.

The device models, their capabilities and the BLE protocol come from the
Netlea Smart app. This project is not affiliated with Netlea.

## Supported devices

The integration recognises a device by its Bluetooth name, the same way the
app does, and reads that model's capabilities from the app's catalog. That
covers the app's WiFi-flag models:

| Kind | Models | Tested on |
|---|---|---|
| Pump | 25 models, e.g. SG-2000…9000-SP, SG-1800/3000/3700-DB, NL-C… | SG-2500-SP1w21 |
| Light | 89 models, e.g. SG-500…1000 Ultra, SG-600/900, SG-X-PRO, SG-S…-PRO, NL-5S/6S/7S | SG-600-YDw11 |

Models other than the tested ones use the same protocol and the app's own
tables, so they are expected to work. If yours doesn't, please
[open an issue](https://github.com/heyuhang0/ha-netlea/issues) with its
Bluetooth name.

Older models without the WiFi flag (names ending in `b11`/`b12`, e.g.
`SG-2500-SPb11`) use a different link and are not supported.

## Installation

### HACS (recommended)

1. Click the badge above, or add `https://github.com/heyuhang0/ha-netlea` as a
   custom repository (category **Integration**) in HACS.
2. Download **Netlea** and restart Home Assistant.

### Manual

Copy `custom_components/netlea` into your Home Assistant `config/custom_components/`
folder and restart.

## Setup

Devices are discovered over Bluetooth. Accept the discovery under
**Settings → Devices & services**, or add **Netlea** there and pick the device.

Before you start:

- The device must be powered on and in range of a Bluetooth adapter or proxy.
- **Close the Netlea app on your phone** (or turn off its Bluetooth). A device
  accepts only one Bluetooth connection, and Home Assistant keeps its
  connection open.

### Lights: Home Assistant becomes the owner

A light only takes commands from the phone or system that added it last. When
you add a light, Home Assistant pairs with it the same way the app's
"add device" does. After that:

- The Netlea app can no longer control the light.
- To use the app again, delete the light in the app and add it again. Home
  Assistant then loses control and asks you to **re-authenticate**
  (Settings → Devices & services). Confirming makes Home Assistant the owner
  again.

If the light refuses ("The light refused Home Assistant as its owner"),
unplug it, plug it back in, and submit again. Lights accept a new owner after
a power cycle, but may refuse later on.

Pumps are not paired this way; Home Assistant simply connects to them.

## Pumps

Entities depend on the model. Example for SG-2500-SP1w21:

| Entity | Type | Notes |
|---|---|---|
| Power | switch | Main entity, named after the device (`switch.<device>`) |
| Mode | select | Flow, Wave, Feed, Pause |
| Flow level | number | Flow level and Wave peak flow. Set outside Flow/Wave, it is used the next time either runs |
| Wave period level | number | Raw wave level. Set outside Wave, it is used the next time Wave runs |
| Wave pattern | select | Only when the model has more than one pattern |
| Feed duration | select | The model's durations. Used by the next Feed; during a feed it restarts the countdown |
| Feed end time | sensor | When the current feed pause ends; unknown outside Feed |
| Estimated power | sensor | From the app's power table for Flow/Wave; 0 W when off, Feed or Pause |
| Problem | binary sensor | On while the pump reports a fault (e.g. dry run / jam); updated the moment the pump reports it |
| Error code | diagnostic sensor | The pump's raw error code |
| Screen sleep, Button lock, Buzzer | config switches | |
| Alarm sensitivity, Pause timeout | config selects | |

Feed and Pause stop the pump. Purge is exposed only for models that have it
(none in the current catalog).

## Lights

| Entity | Type | Notes |
|---|---|---|
| Light | light | Main entity, named after the device (`light.<device>`) |
| Estimated power | sensor | From the app's tables; 0 W when off |
| Fan level | diagnostic sensor | 0–10, as the light reports it (models with a fan) |
| Control | diagnostic sensor | Manual, Light's schedule (a schedule stored on the light is running) or Temporary override |
| Red / White / Green / Blue channel | diagnostic sensors, disabled by default | The raw channel values the light reports (0 while off) |

How the light entity maps to the app:

- **Effects are the app's scenes** (Stream, Paludarium, South America, Algae,
  Pure White, High CRI, Sunset, Moonlight, …), shown in your language. In
  automations use the effect's key, e.g. `effect: south_america`.
  **Brightness moves through the scene's levels** (1–20 on SG-600, the app's
  slider) and smoothly between them: in-between brightness mixes the two
  neighbouring levels, so power changes evenly. Below the first level it
  dims further towards off, which the app can't do; the colour balance gets
  coarse there because the values are small.
- **Setting a colour switches to the app's custom mode.** The R, G, B and W
  channels map to Home Assistant's RGBW colour. **Brightness is a share of
  the full power** (the brightest effect's top level), estimated from the
  channel values. Effects rise about evenly in power too, so a colour at 30 %
  gives about the light of an effect at 30 %, and switching between them keeps
  the light level. A single channel can't reach the full power, so it stops at
  its own maximum (on SG-600 red at about 24 %, green 28 %, blue 55 %, white 63 %).
  The app caps custom colours at the model's power limit (61 W on SG-600);
  when a colour and brightness would exceed it, the brightness is lowered to
  fit.
- **Turning on without options** restores what was on before, also after a
  Home Assistant restart.
- Changes made on the light by other means (e.g. a schedule stored on the
  light) are read back and shown as the matching scene and level, or as a
  custom colour.

**The fan is automatic.** It follows the app's own rule: each scene level has
its fan speed (between levels, the brighter level's), and a custom colour gets
the minimum speed the app enforces for that power. Home Assistant never runs
the LEDs with less cooling than the app would. The Fan level sensor shows it.

Models without custom-colour tables (e.g. SG-S…-PRO) offer scenes only (a
brightness light with effects).

## Limitations

- **One connection at a time.** While Home Assistant is connected, the phone
  app can't connect. Disable the config entry to use the app.
- **Lights:** only the main light is controlled. Spotlight / ambient
  sub-lights, the light's own schedules, sunrise/sunset and voice settings are
  not supported; use Home Assistant automations instead.
- **Pumps:** the pump's own schedules are not supported.
- Estimated power comes from the app's tables; nothing is measured.

## Troubleshooting

- **Not discovered / "No supported Netlea device was found":** power the device
  on, close the phone app, and check that an adapter or proxy is close by.
  The model is recognised from the name in the Bluetooth scan response, so the
  scanner must use active scanning (ESPHome proxies do this on request).
- **A light says it is paired with the Netlea app:** it was re-added in the
  app. Confirm the re-authentication prompt to take it back.
- **Unavailable after a while:** the device went out of range or lost power.
  The integration reconnects on the next poll (every 30 s) or command.
- **Diagnostics:** the device page's ⋮ menu → **Download diagnostics** gives
  the model, firmware and raw state (the link token is removed). Attach it to
  issues.
- **Debug logs:** add this to `configuration.yaml`:

  ```yaml
  logger:
    logs:
      custom_components.netlea: debug
  ```

## Removal

1. Delete the device's entry under Settings → Devices & services.
2. Remove **Netlea** in HACS (or delete `custom_components/netlea`) and restart.

To control a light from the phone app again, delete and re-add it in the app.

## Development

The tests need neither Home Assistant nor Bluetooth hardware:

```bash
python3 -m unittest discover -s tests -v
```

They cover the frame codec (pinned to frames captured from real devices), the
catalog and capability logic, and the pump and light coordinators.

The catalog (`custom_components/netlea/catalog.json`) is generated from the
app's `BasePairData.json` (in the APK under
`assets/apps/<app id>/www/static/app/`):

```bash
python3 tools/build_catalog.py --source /path/to/BasePairData.json
```

Protocol notes are in the module docstrings: `protocol.py` (frames),
`pump_client.py` and `light_client.py` (commands and link handshake).
