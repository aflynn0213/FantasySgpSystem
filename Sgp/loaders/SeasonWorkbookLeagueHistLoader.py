import math
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple, Union

from openpyxl import load_workbook


SeasonWeights = Mapping[Union[int, str], float]


class SeasonWorkbookLeagueHistLoader:
    """Derive replacement levels and SGP denominators from per-season sheets."""

    _CATEGORY_ALIASES = {
        "K": "SO",
        "SVHD": "SV_HLD",
        "SV/HLD": "SV_HLD",
    }

    def __init__(
        self,
        workbook_path: str,
        season_weights: Optional[SeasonWeights] = None,
        lower_is_better: Iterable[str] = ("ERA", "WHIP"),
        category_divisors: Optional[Mapping[str, float]] = None,
        expected_team_count: Optional[int] = None,
        expected_categories: Optional[Iterable[str]] = None
    ):
        self.workbook_path = workbook_path
        self.season_weights = season_weights
        self.lower_is_better = {
            self._canonical_category(category) for category in lower_is_better
        }
        self.category_divisors = {
            self._canonical_category(category): divisor
            for category, divisor in (category_divisors or {}).items()
        }
        self.expected_team_count = expected_team_count
        self.expected_categories = (
            {self._canonical_category(category) for category in expected_categories}
            if expected_categories is not None
            else None
        )

    @classmethod
    def _canonical_category(cls, category: str) -> str:
        normalized = str(category).strip().upper()
        return cls._CATEGORY_ALIASES.get(normalized, normalized)

    @staticmethod
    def _default_weights(years: List[int]) -> Dict[int, float]:
        season_count = len(years)
        if season_count < 5:
            return {
                year: float(index + 1)
                for index, year in enumerate(years)
            }
        return {
            year: float(max(1, 5 - (season_count - index - 1)))
            for index, year in enumerate(years)
        }

    def _weights_for(self, years: List[int]) -> Dict[int, float]:
        if self.season_weights is None:
            weights = self._default_weights(years)
        else:
            weights = {}
            for year_key, weight in self.season_weights.items():
                try:
                    year = int(year_key)
                    numeric_weight = float(weight)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"Invalid season weight {year_key!r}: {weight!r}"
                    ) from exc
                if year in weights:
                    raise ValueError(f"Duplicate season weight for {year}")
                if not math.isfinite(numeric_weight) or numeric_weight < 0:
                    raise ValueError(
                        f"Season weight for {year} must be a finite non-negative number"
                    )
                weights[year] = numeric_weight

            unknown_years = set(weights) - set(years)
            missing_years = set(years) - set(weights)
            if unknown_years or missing_years:
                details = []
                if unknown_years:
                    details.append(f"unknown years: {sorted(unknown_years)}")
                if missing_years:
                    details.append(f"missing years: {sorted(missing_years)}")
                raise ValueError("Season weights do not match workbook sheets (" + ", ".join(details) + ")")

        if sum(weights.values()) <= 0:
            raise ValueError("At least one season must have a positive weight")
        return weights

    @staticmethod
    def _read_season(sheet) -> Dict[str, List[float]]:
        rows = sheet.iter_rows(values_only=True)
        header_row = next(rows, None)
        if not header_row:
            raise ValueError(f"Season sheet {sheet.title!r} is empty")

        last_header = max(
            (index for index, value in enumerate(header_row) if value is not None),
            default=-1,
        )
        if last_header < 0:
            raise ValueError(f"Season sheet {sheet.title!r} has no category headers")

        headers = []
        for value in header_row[:last_header + 1]:
            if value is None or not str(value).strip():
                raise ValueError(
                    f"Season sheet {sheet.title!r} has a blank category header"
                )
            headers.append(SeasonWorkbookLeagueHistLoader._canonical_category(value))
        if len(set(headers)) != len(headers):
            raise ValueError(
                f"Season sheet {sheet.title!r} has duplicate category headers"
            )

        columns = {header: [] for header in headers}
        team_count = 0
        for row_number, row in enumerate(rows, start=2):
            values = row[:last_header + 1]
            if all(value is None for value in values):
                continue
            if len(values) < len(headers) or any(value is None for value in values):
                raise ValueError(
                    f"Season sheet {sheet.title!r}, row {row_number} has missing category values"
                )
            for category, value in zip(headers, values):
                if isinstance(value, bool):
                    raise ValueError(
                        f"Season sheet {sheet.title!r}, row {row_number}, "
                        f"category {category} is not numeric"
                    )
                try:
                    numeric_value = float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"Season sheet {sheet.title!r}, row {row_number}, "
                        f"category {category} is not numeric"
                    ) from exc
                if not math.isfinite(numeric_value):
                    raise ValueError(
                        f"Season sheet {sheet.title!r}, row {row_number}, "
                        f"category {category} must be finite"
                    )
                columns[category].append(numeric_value)
            team_count += 1

        if team_count < 4:
            raise ValueError(
                f"Season sheet {sheet.title!r} must contain at least 4 teams "
                "to fit standings places 2 through N-1"
            )
        return columns

    @staticmethod
    def _fit_line(places: List[int], values: List[float]) -> Tuple[float, float]:
        x_mean = sum(places) / len(places)
        y_mean = sum(values) / len(values)
        x_variance = sum((place - x_mean) ** 2 for place in places)
        if x_variance == 0:
            raise ValueError("Cannot fit standings line without distinct places")
        slope = sum(
            (place - x_mean) * (value - y_mean)
            for place, value in zip(places, values)
        ) / x_variance
        if slope == 0:
            raise ValueError("Cannot calculate SGPs or fit standings line with zero slope")
        intercept = y_mean - slope * x_mean
        return slope, intercept

    def load(self) -> Dict[str, Tuple[float, float]]:
        path = Path(self.workbook_path)
        workbook = load_workbook(path, data_only=True, read_only=True)
        try:
            season_sheets = {}
            for sheet in workbook.worksheets:
                if sheet.title.isdigit():
                    year = int(sheet.title)
                    if year in season_sheets:
                        raise ValueError(f"Duplicate season sheet for {year}")
                    season_sheets[year] = self._read_season(sheet)
            if not season_sheets:
                raise ValueError(
                    f"Workbook {path} must contain sheets named by season year"
                )

            years = sorted(season_sheets)
            weights = self._weights_for(years)
            categories = set(season_sheets[years[0]])
            if (self.expected_categories is not None
                and categories != self.expected_categories):
                raise ValueError(
                    f"Season sheet {years[0]} categories do not match configuration: "
                    f"missing {sorted(self.expected_categories - categories)}, "
                    f"unexpected {sorted(categories - self.expected_categories)}" )
            
            team_counts = {
                year: len(next(iter(season_sheets[year].values())))
                for year in years
            }

            for year in years:
                if set(season_sheets[year]) != categories:
                    raise ValueError(
                        f"Season sheet {year} has different categories from the other seasons"
                    )
                if len(set(team_counts.values())) != 1:
                    raise ValueError(
                        "Season sheets must contain the same number of teams"
                    )

            team_count = team_counts[years[0]]
            if (
                self.expected_team_count is not None
                and team_count != self.expected_team_count
            ):
                raise ValueError(
                    f"Workbook has {team_count} teams per season; "
                    f"configuration expects {self.expected_team_count}"
                )

            total_weight = sum(weights.values())
            places = list(range(2, team_count))
            result = {}
            self.average_standings = {}
            self.season_weights_used = weights

            for category in sorted(categories):
                sorted_by_season = {}
                for year in years:
                    values = season_sheets[year][category]
                    sorted_by_season[year] = sorted(
                        values,
                        reverse=category not in self.lower_is_better,
                    )

                average_values = [
                    sum(
                        sorted_by_season[year][place - 1] * weights[year]
                        for year in years
                    ) / total_weight
                    for place in range(1, team_count + 1)
                ]
                self.average_standings[category] = average_values
                regression_values = [
                    average_values[place - 1] for place in places
                ]
                slope, intercept = self._fit_line(places, regression_values)

                divisor = self.category_divisors.get(category, 1.0)
                if (
                    not isinstance(divisor, (int, float))
                    or isinstance(divisor, bool)
                    or not math.isfinite(float(divisor))
                    or divisor <= 0
                ):
                    raise ValueError(
                        f"Category divisor for {category} must be a finite positive number"
                    )

                replacement = (slope * team_count + intercept) / float(divisor)
                result[category] = (replacement, -slope)

            self.data = result
            return result
        finally:
            workbook.close()
