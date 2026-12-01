# Changelog

## [1.4.0] - 2026-11-30
### Changed
- Grid power is sent as one signed `currentPower` (W): positive while importing, negative while exporting, like the dongles. `currentPowerExport` is no longer sent. With separate import and export sensors the add-on sends import − export. Before, `currentPower` was cut off at 0, so export was missing from Energyboxx's live views.

## [1.3.1] - 2026-11-30
### Changed
- Sidebar icon: a house with a lightning bolt (`mdi:home-lightning-bolt`).
- The "Energyboxx Flow Params" dashboard icon is a group of homes (`mdi:home-group`); existing dashboards are updated on start.

## [1.3.0] - 2026-11-30
### Changed
- Solar, battery, EV and heat pump are sent as energy meter readings (kWh) instead of power (W), because Energyboxx calculates the energy per quarter from them. From the Energy dashboard: solar energy produced → `solarOut`, battery energy charged/discharged → `batteryIn`/`batteryOut`. The setup page offers only kWh sensors for these. Sensors you picked by hand for them as power sensors have to be chosen again.

### Fixed
- DOCS: the "What is sent as what" table and the section on several homes are back.

## [1.2.3] - 2026-11-30
### Fixed
- The "Energyboxx Flow Params" dashboard's add-on update tile works again: the update entity is found whatever the repository prefix or add-on name.

## [1.2.2] - 2026-11-30
### Changed
- Setup page: sensors are chosen with a searchable picker in Home Assistant's style (name, entity id and live value; type to filter; keyboard and Escape) instead of the browser's dropdown.

## [1.2.1] - 2026-11-30
### Changed
- Setup page with several homes: every home has its own colour and badge; Measurements shows one home at a time with a home switcher and an "editing" bar; measurement sections are grey sub-cards, so homes and sections are easy to tell apart.

## [1.2.0] - 2026-11-30
### Changed
- Topics go by community key, like the dongles: the connection code's `base` is `energyboxx/<community key>/<home id>`, and community data comes from `energyboxx/<community key>/community/#`. The `community` field in the code is no longer used. Use the community's Energylink username and password in the code.

## [1.1.0] - 2026-11-30
### Changed
- One code: the connection code can carry remote access (`remote`), so there is no separate remote access code any more. The setup page has one section for the connection and remote access; remote access stays optional with its switch.

### Removed
- The `remote_access_code` option. Paste a new connection code from the Energyboxx platform that includes remote access.

## [1.0.1] - 2026-11-30
### Changed
- Remote access comes first: on the setup page (status, tabs, section 1) and in the Configuration tab. It stays optional.

## [1.0.0] - 2026-11-30
### Added
- One add-on for everything, now called **Energyboxx**: measurements, community data and remote access.
- A setup page (Open web UI, or Energyboxx in the sidebar) in Dutch and English with step-by-step instructions: paste the codes, pick sensors from dropdowns with live values, switch remote access on or off, and see live whether data flows.
- Community data (from the former Flow Params add-on): `sensor.community_*` sensors and the "Energyboxx Flow Params" dashboard, restored after a Home Assistant restart.
- Remote access (from the former Remote Access add-on), with frpc 0.72 from the frp releases, to match the tunnel server.

### Removed
- The inventory topic; the setup page replaces it.
- The separate Energyboxx Flow Params and Energyboxx Remote Access add-ons are removed from this repository; this add-on replaces both.

### Changed
- The add-on keeps running without a code, so the setup page can be used for the first setup.

## [0.3.0] - 2026-11-30
### Changed
- The add-on decides which sensor is which Energyboxx measurement and only sends those, on `<base>/energyboxx/<measurement>/<entity_id>/...`. It reads the Energy dashboard (grid tariffs 1 and 2, grid power, solar, battery power and charge level, gas); the Configuration tab can override each measurement and adds EV and heat pump.
- The inventory includes the mapping. With `homes`, it only contains that home's mapping.

### Added
- `homes`: one Home Assistant can serve several Energyboxx homes, each with its own code and sensors.

## [0.2.0] - 2026-11-27
### Added
- Sends an inventory of candidate energy sensors, their devices and the Energy dashboard configuration, so the platform's setup page works without access to Home Assistant.

## [0.1.0] - 2026-11-26
### Added
- First version: publishes Home Assistant energy, power, gas and battery sensors to the Energyboxx broker, configured with a single connection code.
