# Changelog

## [1.0.1] - 2026-11-30
### Deprecated
- Replaced by the Energyboxx add-on (measurements, community data and remote access, set up on one page). Install it, set it up there, then uninstall this add-on.

## [1.0.0] - 2026-11-30
### Changed
- Connects over a WebSocket on HTTPS (`wss://ha.grexxconnect.com`, port 443) instead of TLS on port 7000, so it works behind any firewall that allows web traffic.
- Access codes are signed by the Energyboxx platform: the secret is `hex(HMAC-SHA256(base64decode(key), home))`. Codes may be standard or URL-safe base64.
- Starts with Home Assistant (`boot: auto`).

### Added
- The log shows the support address (`https://<home>.ha.grexxconnect.com`) once the connection is up.

## [0.1.0] - 2026-11-27
### Added
- First version: opens the Home Assistant web interface to Energyboxx support through an outgoing tunnel, configured with a single access code.
