"""Configuration isolation for embedded and repeated application runs."""

from contextvars import Context

import pandas as pd
import pytest

from Sgp.params.SgpParams import SgpParams
from Sgp.processor.TeamProcessor import TeamProcessor
from utils import common_utils as common


def test_explicit_paths_ignore_cache_and_read_fresh(monkeypatch, tmp_path):
    cached = {"source": "cached"}
    monkeypatch.setattr(common, "_config_cache", cached)
    first = tmp_path / "first.yml"
    second = tmp_path / "second.yml"
    first.write_text("source: first\n")
    second.write_text("source: second\n")

    with common.use_config({"source": "active"}):
        assert common.load_config(first) == {"source": "first"}
        assert common.load_config(second) == {"source": "second"}
        first.write_text("source: updated\n")
        assert common.load_config(first) == {"source": "updated"}
        with pytest.raises(FileNotFoundError):
            common.load_config(tmp_path / "missing.yml")
        assert common.load_config() == {"source": "active"}
    assert common.load_config() is cached


def test_nested_configs_restore_after_exception_and_do_not_leak(monkeypatch):
    cached = {"source": "cached"}
    monkeypatch.setattr(common, "_config_cache", cached)
    with common.use_config({"source": "outer"}):
        with pytest.raises(RuntimeError):
            with common.use_config({}):
                assert common.load_config() == {}
                assert Context().run(common.load_config) is cached
                raise RuntimeError("failed")
        assert common.load_config() == {"source": "outer"}
    assert common.load_config() is cached


def test_team_processor_uses_active_config_in_sequential_runs(monkeypatch):
    monkeypatch.setattr(common, "_config_cache", {"defaults": {"num_teams": 99}})
    params = SgpParams()
    params.replacement_levels = {"OBP": 0.3}
    data = {
        "player_type": "hitting",
        "auc_calc": pd.DataFrame({"PlayerId": ["1"], "PA": [100]}),
        "proj_read": pd.DataFrame({"PlayerId": ["1"], "SH": [0], "AB": [80]}),
    }
    for bats in (2, 4):
        cfg = {
            "defaults": {"num_teams": 1, "num_bats": bats},
            "categories": {"hitters": {"rate": [["OBP", "PA_SH"]]}},
        }
        with common.use_config(cfg):
            processor = TeamProcessor(data, params)
            assert processor.team_opportunities["PA_SH"] == 100 * (bats - 1)
            assert processor.team_value[("OBP", "PA_SH")] == pytest.approx(30 * (bats - 1))
