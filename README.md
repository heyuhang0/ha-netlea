# Netlea pump for Home Assistant

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=heyuhang0&repository=netlea-pump&category=integration)

Local Bluetooth integration for Netlea / Aqua Time pumps, ported from the Netlea
Smart app's model catalog and Sky `0x5A` BLE protocol.

The integration supports the **57 pump models** present in the app's pump
catalog. Model detection uses the advertised BLE name, exactly like the app:
name → catalog entry → `sysConfigId` → pump config. Capabilities (Flow, Wave,
Feed, Pause, gear ranges, wave patterns, feed times, power table) come from that
per-model config.

## Install

### Marketplace / HACS

Use the button above to open this repository in the Marketplace (Home Assistant
2026.11+) and add it as a custom repository if prompted.

On Home Assistant versions before 2026.11, add this repository in HACS as an
**Integration** custom repository: `https://github.com/heyuhang0/netlea-pump`.

### Manual

Copy `custom_components/netlea_pump` into the Home Assistant config directory,
restart, then add **Netlea Pump** from Settings → Devices & services. The pump is
discovered over Bluetooth and must be in range of an adapter or ESPHome proxy.

The integration generates a per-entry BLE link token from the current Unix
timestamp, mirroring the app's add-device flow. No token entry is required.

## Entities

Entity visibility is determined by the detected model at setup. For
SG-2500-SP1w21:

| Entity | Type | Notes |
|---|---|---|
| Power | switch | Main entity; entity ID follows the device name (`switch.<device>`) |
| Mode | select | Flow, Wave, Feed, Pause |
| Flow level | number | Shared `grade`: Flow level and Wave peak flow |
| Wave period level | number | Raw `waveLevel` |
| Feed duration | number | Stores the duration; selecting Mode = Feed starts it |
| Feed end time | timestamp | Relative “in N minutes”; unknown outside Feed |
| Estimated power | sensor | Flow/Wave table lookup; 0 W for off/Feed/Pause |
| Wave period | diagnostic sensor | Full-cycle seconds, SG-2500-SP1w21 only |
| Problem | binary sensor | `errorCode != 0` |
| Error code | diagnostic sensor | Disabled by default |
| Screen sleep, Button lock, Buzzer | config switches | cmd 34 |
| Alarm sensitivity, Pause timeout | config selects | cmd 34 |

Wave pattern is exposed only when the model config allows more than one
pattern. Purge is exposed only when the config contains `paiqi`; no current
pump config does.

## Power

The app does not measure power. It looks up a static `{index, gear, power}`
table for Flow and Wave. The integration does the same:

- Flow on → `hengliu[index == grade].power`
- Wave on → `zaolang[index == grade].power` (peak power)
- Off / Feed / Pause → 0 W
- Missing table entry → unknown

Feed and Pause are feed pauses: the pump is stopped.

## Catalog

`pump_catalog.json` contains only pump models and configs from the app's
`BasePairData.json`. Regenerate it from an extracted APK with:

```bash
python3 tools/build_pump_catalog.py
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests cover the generated catalog, model detection, capability ranges,
power policy, and the SG-2500 wave-period mapping. They do not require
Home Assistant or Bluetooth hardware.

## Notes

- The period mapping (1.2–12.0 s full cycle) is from the SG-2500-SP1w21 manual;
  other models expose the raw wave level, as the app does.
- The integration uses the app's link handshake and control frame layout. The
  read path and the control frame format have been validated against the pump.
- The pump must never run dry. Keep it submerged or plumbed during testing.
