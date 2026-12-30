"""Download FanGraphs projections, actual stats, and auction workbooks."""
import argparse
from dataclasses import dataclass, replace
from pathlib import Path
import os
import sys
import time
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, quote, urlencode, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import requests

from utils.common_utils import load_config, publish_dataset, use_config
from utils.docker_running import is_running_in_docker

LOGIN_URL = "https://blogs.fangraphs.com/wp-login.php"

_HITTER_STAT_IDS: dict[str, int] = {
    "R":     1,
    "HR":    2,
    "RBI":   3,
    "SB":    4,
    "OBP":   5,
    "SLG":   6,
    "AVG":   7,
    "H":     8,
    "TB":    9,
    "BB":    10,
    "PA":    11,
    "AB":    12,
}

_PITCHER_STAT_IDS: dict[str, int] = {
    "W":      1,
    "SO":     2,
    "ERA":    3,
    "WHIP":   4,
    "SV":     5,
    "K9":     6,
    "BB9":    7,
    "K/BB":   8,
    "IP":     9,
    "QS":     13,
    "SV_HLD": 14,
    "HLD":    15,
}

# FanGraphs fixed position order for the `pos` query-string array.
# Each entry maps to an index in the 15-element roster array.
# [12] = generic P flex slot (unused), [13] = universal bench, [14] = extra RP bench
_FANGRAPHS_POS_ORDER = [
    "C", "1B", "2B", "SS", "OF", "3B", "CI", "MI",
    "DH", "UTIL", "SP", "RP", "P_FLEX", "BENCH", "BENCH_RP",
]


def build_auction_url(proj: str, player_type: str, cfg: dict = None) -> str:
    """
    Build a FanGraphs Auction Calculator URL driven entirely by config.yml.

    Parameters
    ----------
    proj        : projection system slug, e.g. 'atc', 'thebatx', 'oopsy'
    player_type : 'bat' for hitters, 'pit' for pitchers
    cfg         : parsed config dict (loaded on demand when omitted)
    """
    if cfg is None:
        cfg = load_config(Path(__file__).resolve().parents[1] / "config.yml")

    defaults   = cfg.get("defaults", {})
    pos_counts = cfg.get("hitter_position_counts", {})
    auc        = cfg.get("auction_calculator", {})
    categories = cfg.get("categories", {})

    teams   = defaults.get("num_teams", 12)
    dollars = auc.get("dollars", 260)
    split   = auc.get("hitter_pitcher_split", 65)
    mb      = auc.get("min_bid", 1)
    bench   = auc.get("bench", 0)

    # --- pos array ----------------------------------------------------------
    # FanGraphs fixed order: C,1B,2B,SS,OF,3B,CI,MI,DH,UTIL,SP,RP,bench_bat,bench_SP,bench_RP
    num_sp = defaults.get("num_starters", 8)
    num_rp = defaults.get("num_relievers", 4)

    pos_values = {
        "C":         pos_counts.get("C",    0),
        "1B":        pos_counts.get("1B",   0),
        "2B":        pos_counts.get("2B",   0),
        "SS":        pos_counts.get("SS",   0),
        "OF":        pos_counts.get("OF",   0),
        "3B":        pos_counts.get("3B",   0),
        "CI":        pos_counts.get("CI",   0),
        "MI":        pos_counts.get("MI",   0),
        "DH":        pos_counts.get("DH",   0),
        "UTIL":      pos_counts.get("UTIL", 0),
        "SP":     num_sp,
        "RP":     num_rp,
        "P_FLEX": 0,      # generic pitcher flex slot — not used
        "BENCH":  bench,  # universal bench (hitters + pitchers)
        "BENCH_RP": 0,
    }
    pos_str = ",".join(str(pos_values[p]) for p in _FANGRAPHS_POS_ORDER)

    # --- pp: position priority order for player assignment -----------------
    # Use explicit list from config if provided, otherwise fall back to
    # real positions in config key order (excluding utility slots).
    _UTILITY_SLOTS = {"MI", "CI", "UTIL", "DH"}
    default_pp = [p for p in pos_counts if p not in _UTILITY_SLOTS and pos_counts[p] > 0]
    pp_positions = auc.get("position_priority", default_pp)

    # --- scoring categories → stat IDs ------------------------------------
    hitter_cats = categories.get("hitters", {})
    hitter_names = (
        hitter_cats.get("counting", []) +
        [rate[0] for rate in hitter_cats.get("rate", [])]
    )
    hitter_ids = [str(_HITTER_STAT_IDS[s]) for s in hitter_names if s in _HITTER_STAT_IDS]

    pitcher_cats = categories.get("pitchers", {})
    pitcher_names = (
        pitcher_cats.get("counting", []) +
        [rate[0] for rate in pitcher_cats.get("rate", [])]
    )
    pitcher_ids = [str(_PITCHER_STAT_IDS[s]) for s in pitcher_names if s in _PITCHER_STAT_IDS]

    points_str = f"c|{','.join(hitter_ids)}|{','.join(pitcher_ids)}"

    # --- assemble URL -------------------------------------------------------
    # Keep a complete browser URL for Selenium; never replace it with an API URL.
    # Encode each value once (notably the points pipes and roster/priority commas).
    # auction_frame derives API parameters from this query, dropping only view.
    # Fixed values below match the captured FanGraphs requests; eligibility rules
    # beyond possrc=games remain FanGraphs defaults for this branch.
    params = [
        ("teams",   teams),
        ("lg",      "MLB"),
        ("dollars", dollars),
        ("mb",      mb),
        ("mp",      20),
        ("msp",     10),
        ("mrp",     1),
        ("possrc",  "games"),
        ("type",    player_type),
        ("players", ""),
        ("proj",    proj),
        ("split",   split),
        ("points",  points_str),
        ("rep",     0),
        ("drp",     0),
        ("dc",      0),
        ("pp",      ",".join(pp_positions)),
        ("pos",     pos_str),
        ("sort",    ""),
        ("view",    0),
        ("adp",     1000),
        ("adptf",   30),
        ("aav",     "avg_salary"),
        ("tiersd",  0.15),
    ]
    query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params)
    return f"https://www.fangraphs.com/fantasy-tools/auction-calculator?{query}"


# Example URLs (12 teams, $260, configured category/roster snapshot).
# Runtime URLs are generated from config; use --mode <mode> --dry-run to inspect
# current browser URLs. These examples document routing, not live-data guarantees.
#
# Preseason projection API (OOPSY hitters; stats=pit selects pitchers):
# https://www.fangraphs.com/api/projections?type=oopsy&stats=bat&pos=all&team=0&players=0&lg=all&download=1
# Browser fallback: https://www.fangraphs.com/projections?type=oopsy&stats=bat&pos=all
#
# ROS projection API (same endpoint, different type; pitcher OOPSY uses roopsydc):
# https://www.fangraphs.com/api/projections?type=rthebatx&stats=bat&pos=all&team=0&players=0&lg=all&download=1
# Browser fallback: https://www.fangraphs.com/projections?type=rthebatx&stats=bat&pos=all
#
# Actual stats API (first page; stats_frame follows totalCount):
# https://www.fangraphs.com/api/leaders/major-league/data?pos=all&stats=pit&lg=all&type=8&month=0&ind=0&team=0&qual=40&startdate=&enddate=&season1=2026&season=2026&pagenum=1&pageitems=500&baseball=mlb&level=0&org=0&nost=0&rost=0&age=&hand=&players=&postseason=&sortdir=default&sortstat=WAR
# Browser fallback uses the original export columns (type=0 for pitchers):
# https://www.fangraphs.com/leaders/major-league?pos=all&stats=pit&lg=all&type=0&month=0&ind=0&team=0&qual=40&startdate=&enddate=&season1=2026&season=2026&pagenum=1&pageitems=2000000000
#
# Auction API (type=pit selects pitchers; proj=rthebatx selects hitter ROS,
# proj=2026 selects completed-season actuals; league settings stay the same):
# https://www.fangraphs.com/api/fantasy/auction-calculator/data?teams=12&lg=MLB&dollars=260&mb=1&mp=20&msp=10&mrp=1&possrc=games&type=bat&players=&proj=oopsy&split=65&points=c%7C1%2C2%2C3%2C4%2C5%2C6%7C13%2C14%2C2%2C3%2C4%2C8&rep=0&drp=0&dc=0&pp=C%2C2B%2CSS%2C3B%2COF%2C1B&pos=1%2C1%2C1%2C1%2C5%2C1%2C1%2C1%2C0%2C1%2C8%2C4%2C0%2C1%2C0&sort=&adp=1000&adptf=30&aav=avg_salary&tiersd=0.15
# Browser fallback (same query, plus display-only view=0):
# https://www.fangraphs.com/fantasy-tools/auction-calculator?teams=12&lg=MLB&dollars=260&mb=1&mp=20&msp=10&mrp=1&possrc=games&type=bat&players=&proj=oopsy&split=65&points=c%7C1%2C2%2C3%2C4%2C5%2C6%7C13%2C14%2C2%2C3%2C4%2C8&rep=0&drp=0&dc=0&pp=C%2C2B%2CSS%2C3B%2COF%2C1B&pos=1%2C1%2C1%2C1%2C5%2C1%2C1%2C1%2C0%2C1%2C8%2C4%2C0%2C1%2C0&sort=&view=0&adp=1000&adptf=30&aav=avg_salary&tiersd=0.15


@dataclass(frozen=True)
class Dataset:
    path: str
    url: str
    kind: str
    season: int
    projection_system: str
    period: str


def build_stats_url(player_type, season, minimum):
    # Preserve the existing export columns and playing-time thresholds.
    columns = "c,4,5,6,19,11,12,13,21,-1,34,35,40,41,-1,23,37,38,50,317,61,-1,111,-1,203,199,58"
    params = dict(pos="all", stats=player_type, lg="all", type=columns if player_type == "bat" else "0",
                  month=0, ind=0, team=0, qual=minimum, startdate="", enddate="",
                  season1=season, season=season, pagenum=1, pageitems=2000000000)
    return "https://www.fangraphs.com/leaders/major-league?" + urlencode(params)


def build_datasets(cfg, mode, stats_season=None, projection_season=None):
    if mode not in {"preseason", "inseason", "eoy"}:
        raise ValueError("Choose preseason, inseason, or eoy")
    settings = cfg.get("downloads", {})
    stats_year = stats_season if stats_season is not None else settings.get("stats_season")
    projection_year = projection_season if projection_season is not None else settings.get("projection_season")
    years = {}
    if mode != "preseason":
        years["stats_season"] = stats_year
    if mode != "eoy":
        years["projection_season"] = projection_year
    for key, year in years.items():
        if not isinstance(year, int) or isinstance(year, bool) or not 1871 <= year <= 9999:
            raise ValueError(f"Set downloads.{key} to a valid year")
    if mode == "inseason" and stats_year != projection_year:
        raise ValueError("Inseason requires matching stats and projection seasons; set --stats-season to the current projection season, or use --mode eoy for completed stats")

    datasets = []
    for role, stat in (("hitting", "bat"), ("pitching", "pit")):
        if mode != "preseason":
            minimum = settings.get("stats_min_pa" if stat == "bat" else "stats_min_ip", 100 if stat == "bat" else 40)
            period = "td" if mode == "inseason" else "eoy"
            datasets.append(Dataset(f"stats/fangraphs_{role}_stats.xlsx",
                build_stats_url(stat, stats_year, minimum), "stats", stats_year, "actual", period))
        if mode == "eoy":
            datasets.append(Dataset(f"auction_calculator_exports/auc_calc_{role}_eoy.xlsx",
                build_auction_url(str(stats_year), stat, cfg), "auction", stats_year, "actual", "eoy"))
            continue

        is_ros = mode == "inseason"
        key = "ros_systems" if is_ros else "projection_systems"
        default = ({"batx": "rthebatx"} if stat == "bat" else {"oopsy": "roopsydc"}) if is_ros else {"oopsy": "oopsy"}
        systems = settings.get(key, {}).get(role, default)
        if not isinstance(systems, dict) or not systems:
            raise ValueError(f"downloads.{key}.{role} must define at least one projection system")
        folder, suffix, period = ("ros", "_ros", "ros") if is_ros else ("projections", "", "preseason")
        for name, slug in systems.items():
            query = urlencode(dict(type=slug, stats=stat, pos="all"))
            datasets.append(Dataset(f"{folder}/fangraphs_{role}_{name}{suffix}.xlsx",
                f"https://www.fangraphs.com/projections?{query}", "projection", projection_year, name, period))
            datasets.append(Dataset(f"auction_calculator_exports/auc_calc_{role}_{name}{suffix}.xlsx",
                build_auction_url(slug, stat, cfg), "auction", projection_year, name, period))
    return datasets


_SELECTED_SYSTEM_SLUGS = {
    "pre": {"atc": "atc", "oopsy": "oopsy", "batx": "thebatx"},
    "ros": {"atc": "ratcdc", "oopsy": "roopsydc", "batx": "rthebatx"},
}


def build_selected_datasets(run_config, cfg):
    """Build the workbooks needed to refresh one validated processing run."""
    run_config.validate()
    settings = cfg.get("downloads", {})
    projection_year = settings.get("projection_season")

    def selected_systems(period, hitter, pitcher):
        key = "ros_systems" if period == "ros" else "projection_systems"
        selected = {}
        for role, name in (("hitting", hitter), ("pitching", pitcher)):
            configured = settings.get(key, {}).get(role, {})
            slug = configured.get(name, _SELECTED_SYSTEM_SLUGS[period][name])
            if not isinstance(slug, str) or not slug.strip():
                raise ValueError(f"downloads.{key}.{role}.{name} must be a system slug")
            selected[role] = {name: slug}
        return {**cfg, "downloads": {**settings, key: selected}}

    if run_config.period == "eoy":
        datasets = build_datasets(cfg, "eoy")
    elif run_config.period == "td":
        selected = selected_systems(
            "pre", run_config.hitter_system, run_config.pitcher_system
        )
        datasets = build_datasets(selected, "preseason")
        datasets += [
            replace(item, period="td")
            for item in build_datasets(cfg, "eoy", stats_season=projection_year)
            if item.kind == "stats"
        ]
    else:
        period = run_config.period
        selected = selected_systems(
            period, run_config.hitter_system, run_config.pitcher_system
        )
        if period == "pre":
            datasets = build_datasets(selected, "preseason")
        else:
            datasets = [
                item for item in build_datasets(
                    selected, "inseason", stats_season=projection_year
                )
                if item.kind != "stats"
            ]

    if run_config.ip_adjustment:
        adjustment = run_config.ip_adjustment
        parts = adjustment.split("_")
        system = parts[0]
        period = "ros" if len(parts) == 2 and parts[1] == "ros" else "pre"
        selected = selected_systems(period, system, system)
        if period == "ros":
            adjustment_datasets = build_datasets(
                selected, "inseason", stats_season=projection_year
            )
        else:
            adjustment_datasets = build_datasets(selected, "preseason")
        for item in adjustment_datasets:
            if item.kind == "stats" or "_pitching_" not in item.path:
                continue
            if item.kind == "auction" and not (
                run_config.period == "pre" and run_config.mode == "categories"
            ):
                continue
            folder = "projections" if item.kind == "projection" else "auction_calculator_exports"
            prefix = "fangraphs" if item.kind == "projection" else "auc_calc"
            path = f"{folder}/{prefix}_pitching_{adjustment}.xlsx"
            datasets.append(replace(item, path=path))

    unique = {}
    for item in datasets:
        if item.path in unique and unique[item.path].url != item.url:
            raise ValueError(f"Conflicting refresh inputs for {item.path}")
        unique[item.path] = item
    return list(unique.values())


def create_driver(download_folder):
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service

    options = Options()
    options.add_experimental_option("prefs", {
        "download.default_directory": str(download_folder),
        "download.prompt_for_download": False,
        "download.directory_upgrade": True,
    })
    if is_running_in_docker():
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1920,1080"):
            options.add_argument(arg)
        options.binary_location = "/usr/bin/google-chrome"
        service = Service("/usr/local/bin/chromedriver")
    else:
        from webdriver_manager.chrome import ChromeDriverManager
        service = Service(ChromeDriverManager().install())
    return webdriver.Chrome(service=service, options=options)


def login_to_fangraphs(driver, username, password):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    driver.get(LOGIN_URL)
    wait = WebDriverWait(driver, 30)
    field = wait.until(EC.presence_of_element_located((By.ID, "user_login")))
    field.send_keys(username)
    driver.find_element(By.ID, "user_pass").send_keys(password, Keys.RETURN)
    wait.until(lambda browser: "wp-login.php" not in browser.current_url or browser.find_elements(By.LINK_TEXT, "Log Out"))


def request_json(page_url, api_url, params):
    """Request API data directly, without opening the corresponding browser page."""
    print(f"Fetching JSON request from: {api_url}")
    response = requests.get(api_url, params=params, headers={
        "Accept": "application/json",
        "Referer": page_url,
    }, timeout=60)
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        status_code = response.status_code
        if status_code == 403:
            message = "FanGraphs/Cloudflare rejected the API request"
        elif isinstance(status_code, int):
            message = f"FanGraphs API returned HTTP {status_code}"
        else:
            raise
        raise requests.HTTPError(message, response=response) from exc
    if "json" not in response.headers.get("Content-Type", "").lower():
        raise ValueError("FanGraphs API did not return JSON")
    return response.json()


def normalize_rows(payload):
    rows = payload if isinstance(payload, list) else next(
        (payload[key] for key in ("data", "rows", "players") if isinstance(payload, dict) and isinstance(payload.get(key), list)), None)
    if not rows:
        raise ValueError("FanGraphs API returned no player rows")
    frame = pd.DataFrame(rows)
    id_column = next((column for column in ("PlayerId", "playerid", "playerids") if column in frame), None)
    # Leaderboards supply HTML links in Name/Team alongside plain-text fields.
    if "PlayerName" in frame:
        frame["Name"] = frame["PlayerName"]
        frame = frame.drop(columns=["PlayerName"])
    if "TeamName" in frame:
        frame["Team"] = frame["TeamName"]
    if "PlayerId" not in frame:
        for alias in ("playerid", "playerids"):
            if alias in frame:
                frame = frame.rename(columns={alias: "PlayerId"})
                break
    if not {"Name", "PlayerId"}.issubset(frame.columns):
        raise ValueError("FanGraphs response needs Name and PlayerId columns")
    # Preserve missing IDs and avoid pandas converting integer IDs to floats.
    frame["PlayerId"] = pd.array([row.get(id_column) for row in rows], dtype="string")
    return frame


def projection_frame(url):
    query = parse_qs(urlsplit(url).query)
    params = {key: query.get(key, [default])[0] for key, default in
              (("type", ""), ("stats", ""), ("pos", "all"), ("team", 0), ("players", 0), ("lg", "all"))}
    params["download"] = 1
    return normalize_rows(request_json(url, "https://www.fangraphs.com/api/projections", params))


def auction_frame(url):
    """Reuse the league query for the auction API and normalize its rows."""
    params = {key: values[0] for key, values in parse_qs(
        urlsplit(url).query, keep_blank_values=True).items()}
    params.pop("view", None)  # Browser display option, absent from captured API calls.
    if params.get("type") not in {"bat", "pit"} or not params.get("proj"):
        raise ValueError("Auction URL requires a projection system and bat/pit type")
    payload = request_json(url,
        "https://www.fangraphs.com/api/fantasy/auction-calculator/data", params)
    return normalize_rows(payload)


def stats_frame(url, page_size=500):
    """Fetch the complete leaderboard; reject incomplete pagination."""
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    params = {key: values[0] for key, values in query.items()}
    params.update(type=8, pageitems=page_size, pagenum=1, baseball="mlb", level=0,
                  org=0, nost=0, rost=0, age="", hand="", players="", postseason="",
                  sortdir="default", sortstat="WAR")
    frames = []
    total = None
    received = 0
    for page in range(1, 1001):
        params["pagenum"] = page
        payload = request_json(url, "https://www.fangraphs.com/api/leaders/major-league/data", params)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Unexpected stats API response structure")
        count = payload.get("totalCount")
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            raise ValueError("Stats API returned no players or an invalid totalCount")
        if total is not None and count != total:
            raise ValueError("Stats leaderboard changed during pagination")
        total = count
        frame = normalize_rows(payload["data"])
        frames.append(frame)
        received += len(frame)
        if received > total:
            raise ValueError("Stats API row count exceeds totalCount")
        if received == total:
            return pd.concat(frames, ignore_index=True)
    raise ValueError("Stats API pagination exceeded its safety limit")


def csv_frame(driver, url, download_folder, timeout=90):
    """Wait for this export's completed file, never reuse an old download."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    before = set(download_folder.iterdir())
    driver.get(url)
    button = WebDriverWait(driver, 30).until(EC.element_to_be_clickable((By.LINK_TEXT, "Export Data")))
    driver.execute_script("arguments[0].click();", button)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        new_files = set(download_folder.iterdir()) - before
        completed = [path for path in new_files if path.suffix.lower() == ".csv"]
        if completed and not any(path.suffix == ".crdownload" for path in new_files):
            path = max(completed, key=lambda item: item.stat().st_mtime_ns)
            frame = pd.read_csv(path, dtype={"PlayerId": str, "playerid": str, "playerids": str})
            return normalize_rows(frame.to_dict("records"))
        time.sleep(0.5)
    raise TimeoutError("No new completed FanGraphs CSV download")


def validate_dataset(frame, dataset):
    """Check nonempty data and required columns, preserving all cell values.

    Cell-value handling belongs to downstream processing. API pagination
    completeness checks remain in stats_frame.
    """
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        raise ValueError(f"{dataset.path}: no player rows")
    query = parse_qs(urlsplit(dataset.url).query)
    role = query.get("type" if dataset.kind == "auction" else "stats", [None])[0]
    if role not in {"bat", "pit"}:
        raise ValueError(f"{dataset.path}: missing bat/pit role")
    required = {"Name", "PlayerId"}
    if dataset.kind == "auction":
        required |= {"POS", "PA" if role == "bat" else "IP"}
    elif dataset.kind in {"stats", "projection"}:
        required |= {"PA", "AB", "SH", "R", "HR", "RBI", "SB", "OBP", "SLG"} if role == "bat" else {
            "GS", "IP", "QS", "SV", "HLD", "SO", "BB", "ER", "H", "TBF"}
    elif dataset.kind != "projection":
        raise ValueError(f"Unknown dataset kind: {dataset.kind}")
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{dataset.path}: missing required columns: {sorted(missing)}")
    return frame


def download_dataset(dataset, root, download_folder, get_driver):
    fetch = {"projection": projection_frame, "stats": stats_frame, "auction": auction_frame}[dataset.kind]
    try:
        frame = fetch(dataset.url)
        validate_dataset(frame, dataset)
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        print(f"[WARN] {dataset.kind} API unavailable ({type(exc).__name__}); falling back to CSV")
        frame = csv_frame(get_driver(), dataset.url, download_folder)
        # Invalid fallback data is fatal.
        validate_dataset(frame, dataset)
    path = root / dataset.path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp.xlsx")
    try:
        frame.to_excel(temporary, index=False)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    publish_dataset(str(path), dataset.path, season=dataset.season,
                    projection_system=dataset.projection_system, period=dataset.period)


def download_datasets(datasets, root, cfg):
    """Download and publish datasets using one lazily created browser."""
    with use_config(cfg), TemporaryDirectory(prefix="fangraphs-") as directory:
        download_folder = Path(directory).resolve()
        driver = None

        def get_driver():
            nonlocal driver
            if driver is None:
                username, password = os.getenv("FANGRAPHS_USERNAME"), os.getenv("FANGRAPHS_PASSWORD")
                if not username or not password:
                    raise ValueError("Set FANGRAPHS_USERNAME and FANGRAPHS_PASSWORD in the environment or .env")
                driver = create_driver(download_folder)
                login_to_fangraphs(driver, username, password)
            return driver

        try:
            for dataset in datasets:
                print(f"Downloading {dataset.path}")
                download_dataset(dataset, root, download_folder, get_driver)
        finally:
            if driver is not None:
                driver.quit()


def refresh_for_run(run_config, repo_root, cfg):
    datasets = build_selected_datasets(run_config, cfg)
    download_datasets(datasets, Path(repo_root), cfg)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("preseason", "inseason", "eoy"),
                        help="preseason: projections; inseason: actual stats + ROS; eoy: completed stats (each includes auction exports)")
    parser.add_argument("--stats-season", type=int)
    parser.add_argument("--projection-season", type=int, help="Publication year; FanGraphs projection URLs serve the current release")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Show files and URLs without login, downloads, or publication")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    cfg = load_config(args.config or root / "config.yml")
    try:
        datasets = build_datasets(cfg, args.mode, args.stats_season, args.projection_season)
    except ValueError as exc:
        parser.error(str(exc))
    if args.dry_run:
        for dataset in datasets:
            print(f"{dataset.path} (season={dataset.season})\n  {dataset.url}")
        return

    download_datasets(datasets, root, cfg)


if __name__ == "__main__":
    main()


