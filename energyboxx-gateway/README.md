# Energyboxx Gateway Add-on

Home Assistant add-on that sends your energy sensors (P1 meter, solar, battery, EV charger, gas) to the Energyboxx platform, so your home counts in your energy community.

## Usage

1. Open your home's "Connect Home Assistant" page on the Energyboxx platform and copy the connection code.
2. Install this add-on, paste the code in its Configuration tab and start it.
3. The add-on reads your Energy dashboard to know which sensor is which. For an EV charger or heat pump, or to change a choice, fill in the sensor fields in the Configuration tab.
4. One Home Assistant for several homes: add one entry per home under `homes`, each with its own code and sensors.

See [DOCS.md](DOCS.md) for details.
