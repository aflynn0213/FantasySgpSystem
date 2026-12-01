import importlib
import sys
import types

import pandas as pd
import pytest


@pytest.fixture
def refresh_module(tmp_path, monkeypatch):
    monkeypatch.setenv("FANGRAPHS_USERNAME", "test-user")
    monkeypatch.setenv("FANGRAPHS_PASSWORD", "test-password")
    webdriver_manager = types.ModuleType("webdriver_manager")
    chrome_manager = types.ModuleType("webdriver_manager.chrome")
    chrome_manager.ChromeDriverManager = type(
        "ChromeDriverManager", (), {"install": lambda self: None}
    )
    dotenv = types.ModuleType("dotenv")
    dotenv.load_dotenv = lambda: None
    webdriver_manager.chrome = chrome_manager
    monkeypatch.setitem(sys.modules, "dotenv", dotenv)
    monkeypatch.setitem(sys.modules, "webdriver_manager", webdriver_manager)
    monkeypatch.setitem(sys.modules, "webdriver_manager.chrome", chrome_manager)
    module_name = "update_scripts.refresh_excel_projections"
    sys.modules.pop(module_name, None)
    module = importlib.import_module(module_name)
    yield module
    sys.modules.pop(module_name, None)


def test_auction_api_request_uses_browser_session_and_calculator_params(
    refresh_module, monkeypatch
):
    class CookieJar:
        def __init__(self):
            self.values = []

        def set(self, *args, **kwargs):
            self.values.append((args, kwargs))

    class Response:
        status_code = 200
        headers = {"Content-Type": "application/json"}

        @staticmethod
        def json():
            return {"data": [{"PlayerName": "Player", "playerid": "42", "POS": "1B"}]}

    class Session:
        instance = None

        def __init__(self):
            self.cookies = CookieJar()
            self.headers = {}
            self.request = None
            Session.instance = self

        def get(self, url, params, timeout):
            self.request = (url, params, timeout)
            return Response()

    class Driver:
        def get(self, url):
            self.url = url

        @staticmethod
        def get_cookies():
            return [{"name": "session", "value": "test-cookie", "domain": ".fangraphs.com"}]

        @staticmethod
        def execute_script(_script):
            return "test-agent"

    monkeypatch.setattr(refresh_module.requests, "Session", Session)
    page_url = (
        "https://www.fangraphs.com/fantasy-tools/auction-calculator?"
        "type=bat&proj=oopsy&players=&sort="
    )

    result = refresh_module._fangraphs_auction_calculator_api_request(
        Driver(), page_url
    )

    session = Session.instance
    request_url, params, timeout = session.request
    assert request_url == (
        "https://www.fangraphs.com/api/fantasy/auction-calculator/data"
    )
    assert params["type"] == "bat"
    assert params["proj"] == "oopsy"
    assert params["players"] == ""
    assert params["sort"] == ""
    assert params["z"].isdigit()
    assert timeout == 60
    assert session.headers["X-FG-Auction"] == "1"
    assert session.cookies.values[0][0] == ("session", "test-cookie")
    assert result.loc[0, "playerid"] == "42"


def test_auction_api_download_normalizes_excel_columns(
    refresh_module, tmp_path, monkeypatch
):
    rows = pd.DataFrame(
        {
            "Name": ['<a href="player">Player</a>'],
            "PlayerName": ["Player"],
            "playerid": ["42"],
            "POS": ["1B"],
            "Dollars": [12.5],
        }
    )
    monkeypatch.setattr(
        refresh_module, "_fangraphs_auction_calculator_api_request", lambda *_: rows
    )
    output = tmp_path / "auction.xlsx"

    refresh_module.download_auction_calculator_json(None, "https://example.test", output)

    exported = pd.read_excel(output)
    assert exported.loc[0, "Name"] == "Player"
    assert exported.loc[0, "PlayerId"] == 42
    assert exported.loc[0, "POS"] == "1B"
    assert exported.loc[0, "Dollars"] == pytest.approx(12.5)


def test_auction_api_failure_falls_back_to_export_button(
    refresh_module, monkeypatch
):
    calls = []

    def api_failure(*_args):
        raise RuntimeError("API unavailable")

    monkeypatch.setattr(
        refresh_module,
        "download_fangraphs_csv",
        lambda driver, url, path: calls.append((driver, url, path)),
    )

    refresh_module.download_with_api_fallback(
        "driver", "auction-url", "auction.xlsx", api_failure, "Auction calculator"
    )

    assert calls == [("driver", "auction-url", "auction.xlsx")]
