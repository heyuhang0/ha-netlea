# Netlea pump for Home Assistant

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=heyuhang0&repository=netlea-pump&category=integration)

Local Bluetooth integration for Netlea / Aqua Time pumps, ported from the Netlea
Smart app's model catalog and Sky `0x5A` BLE protocol.

The integration supports the **25 WiFi-flag pump models** present in the app's
pump catalog. Model detection uses the advertised BLE name, exactly like the app:
name → catalog entry → `sysConfigId` → pump config. Capabilities (Flow, Wave,
Feed, Pause, gear ranges, wave patterns, feed times, power table) come from that
per-model config.

## Install

Install through the Marketplace badge above. If installing manually, copy
`custom_components/netlea_pump` into the Home Assistant config directory,
restart, then add **Netlea Pump** from Settings → Devices & services. The pump
is discovered over Bluetooth and must be in range of an adapter or ESPHome
proxy.

The integration generates a per-entry BLE link token from the current Unix
timestamp, mirroring the app's add-device flow. No token entry is required.

## Entities

Entity visibility is determined by the detected model at setup. Example for
SG-2500-SP1w21:

| Entity | Type | Notes |
|---|---|---|
| Power | switch | Main entity; entity ID follows the device name (`switch.<device>`) |
| Mode | select | Flow, Wave, Feed, Pause |
| Flow level | number | Shared `grade`: Flow level and Wave peak flow; outside Flow/Wave it is kept for the next mode |
| Wave period level | number | Raw `waveLevel`; outside Wave it is kept for the next Wave |
| Feed duration | select | Exact model durations; used by the next Mode = Feed, or applied to a running feed (restarts its countdown) |
| Feed end time | timestamp | Relative “in N minutes”; unknown outside Feed |
| Estimated power | sensor | Flow/Wave table lookup; 0 W for off/Feed/Pause |
| Wave period | diagnostic sensor | Full-cycle seconds; from the SG series manual (SG2000–SG9000), SG series models only, verified on SG2500 |
| Problem | binary sensor | `errorCode != 0`; updated at once by the pump's alarm report (cmd 48) and by each state report |
| Error code | diagnostic sensor | `errorCode` |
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
python3 tools/build_pump_catalog.py --source /path/to/BasePairData.json
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests cover the generated catalog, model detection, capability ranges,
power policy, and the wave-period conversion. They do not require Home
Assistant or Bluetooth hardware.

## Notes

- Wave period seconds are from the SG series manual (1.2–12.0 s full cycle;
  the manual covers SG2000–SG9000) and apply to the SG series models; this has
  only been verified on SG2500. The raw wave period level remains available for
  every model.
- The integration uses the app's link handshake and control frame layout. The
  read path and the control frame format have been validated against the pump.
