"""Validated, immutable configuration for one processing execution."""

from dataclasses import asdict, dataclass
import json
import re
from typing import Optional


PROJECTION_PERIODS = ("pre", "td", "ros", "eoy")
PROJECTION_SYSTEMS = ("atc", "oopsy", "batx")
_SAFE_ADJUSTMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")


@dataclass(frozen=True)
class RunConfig:
    period: str
    hitter_system: str
    pitcher_system: str
    mode: str = "categories"
    include_stolen_bases: bool = False
    ip_adjustment: Optional[str] = None
    weeks_completed: Optional[int] = None
    refresh_projections: bool = False

    def validate(self):
        if not isinstance(self.period, str) or self.period not in PROJECTION_PERIODS:
            raise ValueError(f"Period must be one of {', '.join(PROJECTION_PERIODS)}.")
        if not isinstance(self.mode, str) or self.mode not in {"categories", "points"}:
            raise ValueError("Mode must be 'categories' (SGP) or 'points'.")
        allowed_systems = ("eoy",) if self.period == "eoy" else PROJECTION_SYSTEMS
        if not isinstance(self.hitter_system, str) or self.hitter_system not in allowed_systems:
            raise ValueError(
                f"Hitter system for {self.period} must be one of "
                f"{', '.join(allowed_systems)}."
            )
        if not isinstance(self.pitcher_system, str) or self.pitcher_system not in allowed_systems:
            raise ValueError(
                f"Pitcher system for {self.period} must be one of "
                f"{', '.join(allowed_systems)}."
            )
        if not isinstance(self.include_stolen_bases, bool):
            raise ValueError("Include-stolen-bases must be a boolean.")
        if not isinstance(self.refresh_projections, bool):
            raise ValueError("Refresh-projections must be a boolean.")
        if self.ip_adjustment is not None:
            if not isinstance(self.ip_adjustment, str):
                raise ValueError("IP adjustment must use a supported projection system.")
            adjustment = self.ip_adjustment.strip()
            adjustment_parts = adjustment.split("_")
            valid_adjustment = (
                adjustment in PROJECTION_SYSTEMS
                or (
                    len(adjustment_parts) == 2
                    and adjustment_parts[0] in PROJECTION_SYSTEMS
                    and adjustment_parts[1] in PROJECTION_PERIODS[:-1]
                )
            )
            if (
                adjustment != self.ip_adjustment
                or not _SAFE_ADJUSTMENT.fullmatch(adjustment)
                or not valid_adjustment
            ):
                raise ValueError("IP adjustment must use a supported projection system.")
        if self.weeks_completed is not None and (
            isinstance(self.weeks_completed, bool)
            or not isinstance(self.weeks_completed, int)
            or not 0 <= self.weeks_completed <= 26
        ):
            raise ValueError("Weeks completed must be between 0 and 26.")

    @property
    def hitter_projection(self):
        return "eoy" if self.period == "eoy" else f"{self.hitter_system}_{self.period}"

    @property
    def pitcher_projection(self):
        return "eoy" if self.period == "eoy" else f"{self.pitcher_system}_{self.period}"

    def to_dict(self):
        self.validate()
        return asdict(self)

    def to_json(self):
        return json.dumps(self.to_dict(), separators=(",", ":"), sort_keys=True)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Run configuration must be a JSON object.")
        allowed = set(cls.__dataclass_fields__)
        extra = set(data) - allowed
        if extra:
            raise ValueError(f"Unknown run configuration field(s): {', '.join(sorted(extra))}.")
        try:
            config = cls(**data)
        except TypeError as exc:
            raise ValueError(f"Incomplete run configuration: {exc}") from exc
        config.validate()
        return config

    @classmethod
    def from_json(cls, value):
        try:
            data = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Run configuration must be valid JSON.") from exc
        return cls.from_dict(data)

    @classmethod
    def from_legacy_args(
        cls,
        hitter_projection,
        pitcher_projection,
        *,
        mode="categories",
        include_stolen_bases=False,
        ip_adjustment=None,
        weeks_completed=None,
        refresh_projections=False,
    ):
        def split_projection(value, label):
            if value == "eoy":
                return "eoy", "eoy"
            try:
                system, period = value.rsplit("_", 1)
            except (AttributeError, ValueError) as exc:
                raise ValueError(
                    f"{label} must be a projection system followed by a period."
                ) from exc
            return system, period

        hitter_system, hitter_period = split_projection(hitter_projection, "Hitter projection")
        pitcher_system, pitcher_period = split_projection(pitcher_projection, "Pitcher projection")
        if hitter_period != pitcher_period:
            raise ValueError("Hitter and pitcher projections must use the same period.")
        config = cls(
            period=hitter_period,
            hitter_system=hitter_system,
            pitcher_system=pitcher_system,
            mode=mode,
            include_stolen_bases=include_stolen_bases,
            ip_adjustment=ip_adjustment,
            weeks_completed=weeks_completed,
            refresh_projections=refresh_projections,
        )
        config.validate()
        return config
