import pandas as pd
import pytest

from Sgp.calc.SgpCalculator import SgpCalculator
from Sgp.params.SgpParams import SgpParams


class StubTeamProcessor:
    team_value = {("OBP", "PA_SH"): 0.300 * 500}
    team_opportunities = {"PA_SH": 500.0}


def calculator(stats, weeks=26, role="hitting"):
    params = SgpParams()
    params.replacement_levels = {"R": 10.0, "OBP": 0.300}
    params.cat_stds = {"R": 5.0, "OBP": 0.050}
    return SgpCalculator(
        {"weeks": weeks, "stats": pd.DataFrame(stats)},
        params,
        StubTeamProcessor(),
        role,
    )


def test_counting_stat_uses_replacement_level_and_week_factor():
    result = calculator({"R": [20.0]}).cat_calc_sgp(["R"])

    assert result.loc[0, "SGP_R"] == pytest.approx(2.0)


def test_counting_stat_scales_for_rest_of_season():
    result = calculator({"R": [15.0]}, weeks=13).cat_calc_sgp(["R"])

    # (15 - .5 * 10) / (.5 * 5)
    assert result.loc[0, "SGP_R"] == pytest.approx(4.0)


def test_rate_stat_calculation_combines_team_and_player_opportunities():
    # Hitting SGP derives PA_SH as PA - SH before blending with the team.
    calc = calculator({"OBP": [0.400], "PA": [110.0], "SH": [10.0]})

    result = calc.rate_calc_sgp([("OBP", "PA_SH")])

    player_pa = 110.0 - 10.0
    expected_team_rate = (0.300 * 500 + 0.400 * player_pa) / (500 + player_pa)
    assert result.loc[0, "SGP_OBP"] == pytest.approx(
        (expected_team_rate - 0.300) / 0.050
    )
