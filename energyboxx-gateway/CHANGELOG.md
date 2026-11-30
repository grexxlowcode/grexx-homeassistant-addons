# Changelog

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
