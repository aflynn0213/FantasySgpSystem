import pandas as pd
import pytest

from Sgp.params.SgpParams import SgpParams
from utils.common_utils import validate_export_columns


def test_parameters_are_normalized_and_missing_values_default_to_zero():
    params = SgpParams(expected_categories={"HR", "OBP"})

    params.process_parameters_map({" hr ": (12, 3), "obp": (None, None)})

    assert params.replacement_levels == {"HR": 12.0, "OBP": 0.0}
    assert params.cat_stds == {"HR": 3.0, "OBP": 0.0}


def test_parameters_require_expected_categories():
    with pytest.raises(KeyError, match="Missing expected categories"):
        SgpParams(expected_categories={"HR", "OBP"}).process_parameters_map(
            {"HR": (12, 3)}
        )


def test_export_column_validation_reports_context_and_missing_columns():
    with pytest.raises(ValueError, match=r"Export column\(s\) missing \(Hitters\)"):
        validate_export_columns(pd.DataFrame({"Name": ["A"]}), ["Name", "PA"], "Hitters")
