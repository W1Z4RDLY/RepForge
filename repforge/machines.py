"""Machine profiles.  Numbers come from ReplicatorG 0040's machine definitions."""

from dataclasses import dataclass, field, asdict

REP_EXTRUDER_SPM = 96.275201870333662468889989185642


@dataclass
class Machine:
    key: str
    name: str
    steps_per_mm: dict           # axis -> steps/mm
    max_feedrate: dict           # axis -> mm/min
    homing_feedrate: dict        # axis -> mm/min
    home_xy_max: bool            # X/Y endstops at maximum
    home_z_min: bool             # Z endstop at minimum
    bed_size: tuple              # (x, y, z) mm; origin at the centre of the bed
    extruders: int = 1
    heated_bed: bool = True
    has_cooling_fan: bool = False
    filament_diameter: float = 1.75
    baud: int = 115200
    # Home-position offsets are stored in the printer's EEPROM and recalled with
    # M132 after homing, exactly like ReplicatorG's start.gcode.
    park_position: tuple = (-110.5, -74.0, 150.0)
    # MakerBot's own drivers use negative steps/mm for the Replicator's
    # extruder axes: a positive step count pulls filament *back*.  The app
    # has a "Reverse extruder direction" switch if a machine is wired the
    # other way.
    invert_extruder: bool = True

    def to_dict(self):
        d = asdict(self)
        d["bed_size"] = list(self.bed_size)
        d["park_position"] = list(self.park_position)
        return d


def _spm(xy):
    return {"x": xy, "y": xy, "z": 400.0, "a": REP_EXTRUDER_SPM, "b": REP_EXTRUDER_SPM}


MACHINES = {
    "replicator_single": Machine(
        key="replicator_single",
        name="The Replicator (Single)",
        steps_per_mm=_spm(94.139704),
        max_feedrate={"x": 12450, "y": 12450, "z": 1170, "a": 1600, "b": 1600},
        homing_feedrate={"x": 2500, "y": 2500, "z": 1100},
        home_xy_max=True, home_z_min=True,
        bed_size=(225.0, 145.0, 150.0),
        extruders=1, heated_bed=True,
    ),
    "replicator_dual": Machine(
        key="replicator_dual",
        name="The Replicator (Dual)",
        steps_per_mm=_spm(94.139704),
        max_feedrate={"x": 18000, "y": 18000, "z": 1170, "a": 1600, "b": 1600},
        homing_feedrate={"x": 2500, "y": 2500, "z": 1100},
        home_xy_max=True, home_z_min=True,
        bed_size=(225.0, 145.0, 150.0),
        extruders=2, heated_bed=True,
    ),
    "replicator2": Machine(
        key="replicator2",
        name="Replicator 2",
        steps_per_mm=_spm(88.573186),
        max_feedrate={"x": 18000, "y": 18000, "z": 1170, "a": 1600, "b": 1600},
        homing_feedrate={"x": 2500, "y": 2500, "z": 1100},
        home_xy_max=True, home_z_min=True,
        bed_size=(285.0, 153.0, 155.0),
        extruders=1, heated_bed=False, has_cooling_fan=True,
        park_position=(-140.0, -75.0, 155.0),
    ),
    "replicator2x": Machine(
        key="replicator2x",
        name="Replicator 2X",
        steps_per_mm=_spm(88.573186),
        max_feedrate={"x": 18000, "y": 18000, "z": 1170, "a": 1600, "b": 1600},
        homing_feedrate={"x": 2500, "y": 2500, "z": 1100},
        home_xy_max=True, home_z_min=True,
        bed_size=(246.0, 152.0, 155.0),
        extruders=2, heated_bed=True, has_cooling_fan=True,
        park_position=(-120.0, -75.0, 155.0),
    ),
}

DEFAULT_MACHINE = "replicator_single"


def get_machine(key):
    return MACHINES.get(key) or MACHINES[DEFAULT_MACHINE]
