"""Reviewed native equivalents of BatteryView's bundled monitoring profiles.

The bundled getpwr layouts share eight scalar fields and four fields per cell.
GeneralRegout overrides control extension commands, not arbitrary scripts/regexes.

High-voltage towers (a CMU management unit in front of H48050/H48074 modules) use
the same getpwr layout, but expose their module table through ``unit`` and answer
``pwr`` with a single tower summary. They also reject an addressed ``getpwr``.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MonitoringProfile:
    name: str
    pwr_extension: bool = True
    addressed_pwrsys: bool = True
    system_pwrsys: bool = True
    trailer_from_end: bool = False
    # Which read provides the per-module table: a rack ``pwr`` table or ``unit``.
    module_table: str = "pwr"
    # Cells per module in a tower-wide ``getpwr`` reply; None keeps one module.
    cells_per_module: int | None = None


PROFILES = {name: MonitoringProfile(name) for name in ("generic", "US3000C", "Forcel_C")}
PROFILES["US2K"] = MonitoringProfile("US2K", trailer_from_end=True)
for _name in ("UP2500", "2500LFP2"):
    PROFILES[_name] = MonitoringProfile(
        _name, pwr_extension=False, addressed_pwrsys=False, system_pwrsys=False
    )
PROFILES["PowerCubeHV"] = MonitoringProfile(
    "PowerCubeHV",
    pwr_extension=False,
    addressed_pwrsys=False,
    system_pwrsys=False,
    module_table="unit",
    cells_per_module=15,
)

# The console reports the management unit's own name, not the installation model.
DEVICE_ALIASES = {"CMU_A": "PowerCubeHV", "CMU_B": "PowerCubeHV"}


def monitoring_profile(name: str | None, *, explicit: bool = False) -> MonitoringProfile:
    name = DEVICE_ALIASES.get(name, name) if isinstance(name, str) else name
    if name in PROFILES:
        return PROFILES[name]
    if explicit:
        raise ValueError(f"Unknown monitoring profile: {name}; choose from {', '.join(PROFILES)}")
    return PROFILES["generic"]
