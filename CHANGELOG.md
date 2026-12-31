# Changelog

## [0.2.0] - 2026-12-31

### Added

- First tagged release of Danfoss Heating for Home Assistant, with native support for Danfoss Icon and DEVIreg Smart over SecureDeviceGrid.
- Danfoss Icon pairing with Android and iPhone sharing codes or an existing paired key.
- Icon room temperature and preset controls, heating and communication diagnostics, and controller connectivity. Room output duty cycle is optional where the controller reports it.
- DEVIreg Smart thermostat control, weekly schedules, and timed boost.

### Changed

- **Breaking change:** The Home Assistant integration domain is now `danfoss_heating`.
- The integration installs `pydanfoss-heating==0.1.0` from PyPI.
