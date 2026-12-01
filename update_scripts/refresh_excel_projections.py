import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import time
from urllib.parse import parse_qs, quote, urlsplit
import pandas as pd
import requests
import yaml
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from webdriver_manager.chrome import ChromeDriverManager
from dotenv import load_dotenv

from utils.docker_running import is_running_in_docker
from utils.common_utils import get_repo_root, publish_dataset

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
_CONFIG_PATH = os.path.join(get_repo_root(), "config.yml")
with open(_CONFIG_PATH) as _f:
    CONFIG = yaml.safe_load(_f)

SELENIUM_GRID_URL = "http://selenium:4444/wd/hub"

# Load environment variables from a .env file
load_dotenv()

FANGRAPHS_USERNAME = os.getenv("FANGRAPHS_USERNAME")
FANGRAPHS_PASSWORD = os.getenv("FANGRAPHS_PASSWORD")

if not FANGRAPHS_USERNAME or not FANGRAPHS_PASSWORD:
    raise ValueError("FanGraphs credentials are missing! Set them in .env or environment variables.")

HOME_DIR = os.path.expanduser("~")

# Set the downloads folder
DOWNLOAD_FOLDER = os.path.join(HOME_DIR, "Downloads")

# URLs
LOGIN_URL = "https://blogs.fangraphs.com/wp-login.php"

# ---------------------------------------------------------------------------
# FanGraphs stat-ID lookup tables (used by build_auction_url)
# Keys match the stat names used in config.yml → categories.
# ---------------------------------------------------------------------------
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
    cfg         : parsed config dict (defaults to module-level CONFIG)
    """
    if cfg is None:
        cfg = CONFIG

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
    # mp/msp/mrp are FanGraphs internal max-salary-% guardrails; not exposed in the UI
    # so we keep them at FanGraphs defaults (20/10/1) rather than cluttering config.
    params = [
        ("teams",   teams),
        ("lg",      "MLB"),
        ("dollars", dollars),
        ("mb",      mb),
        ("mp",      20),
        ("msp",     10),
        ("mrp",     1),
        ("type",    player_type),
        ("players", ""),
        ("proj",    proj),
        ("split",   split),
        ("points",  points_str),
        ("rep",     0),
        ("drp",     0),
        ("pp",      ",".join(pp_positions)),
        ("pos",     pos_str),
        ("sort",    ""),
        ("view",    0),
    ]
    query = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in params)
    return f"https://www.fangraphs.com/fantasy-tools/auction-calculator?{query}"


# Projection download URLs — raw FanGraphs data exports.
# Auction-calculator entries are built dynamically from config.yml via build_auction_url().
#
# ── TEST URLS (current config snapshot) ──────────────────────────────────────
# Copy into a browser to verify the auction calculator loads with the right settings.
#
# auc_calc_hitting_atc:
#   https://www.fangraphs.com/fantasy-tools/auction-calculator?teams=12&lg=MLB&dollars=260&mb=1&mp=20&msp=10&mrp=1&type=bat&players=&proj=atc&split=65&points=c%7C1%2C2%2C3%2C4%2C5%2C6%7C13%2C14%2C2%2C3%2C4%2C8&rep=0&drp=0&pp=C%2C2B%2COF%2CSS%2C3B%2C1B&pos=1%2C1%2C1%2C1%2C5%2C1%2C1%2C1%2C0%2C1%2C8%2C4%2C0%2C1%2C0&sort=&view=0
#
# auc_calc_pitching_atc:
#   https://www.fangraphs.com/fantasy-tools/auction-calculator?teams=12&lg=MLB&dollars=260&mb=1&mp=20&msp=10&mrp=1&type=pit&players=&proj=atc&split=65&points=c%7C1%2C2%2C3%2C4%2C5%2C6%7C13%2C14%2C2%2C3%2C4%2C8&rep=0&drp=0&pp=C%2C2B%2COF%2CSS%2C3B%2C1B&pos=1%2C1%2C1%2C1%2C5%2C1%2C1%2C1%2C0%2C1%2C8%2C4%2C0%2C1%2C0&sort=&view=0
#
# auc_calc_pitching_oopsy:
#   https://www.fangraphs.com/fantasy-tools/auction-calculator?teams=12&lg=MLB&dollars=260&mb=1&mp=20&msp=10&mrp=1&type=pit&players=&proj=oopsy&split=65&points=c%7C1%2C2%2C3%2C4%2C5%2C6%7C13%2C14%2C2%2C3%2C4%2C8&rep=0&drp=0&pp=C%2C2B%2COF%2CSS%2C3B%2C1B&pos=1%2C1%2C1%2C1%2C5%2C1%2C1%2C1%2C0%2C1%2C8%2C4%2C0%2C1%2C0&sort=&view=0
#
# (pos array: C=1,1B=1,2B=1,SS=1,OF=5,3B=1,CI=1,MI=1,DH=0,UTIL=1,SP=8,RP=4,P_flex=0,bench=1,0)
# (points:    hitters=R,HR,RBI,SB,OBP,SLG  pitchers=QS,SV_HLD,SO,ERA,WHIP,K/BB)
# ─────────────────────────────────────────────────────────────────────────────
PROJECTIONS_URLS = {
    #"fangraphs_hitting_atc":    "https://www.fangraphs.com/projections?type=atc&stats=bat&pos=all",
    "fangraphs_hitting_oopsy":  "https://www.fangraphs.com/projections?type=oopsy&stats=bat&pos=all",
    #"fangraphs_hitting_batx":   "https://www.fangraphs.com/projections?pos=all&stats=bat&type=thebatx",
    #"fangraphs_pitching_atc":   "https://www.fangraphs.com/projections?type=atc&stats=pit&pos=all",
    "fangraphs_pitching_oopsy": "https://www.fangraphs.com/projections?type=oopsy&stats=pit&pos=all",
    #"fangraphs_pitching_batx":  "https://www.fangraphs.com/projections?type=thebat&stats=pit&pos=all",

    # Auction-calculator URLs — generated from config.yml (teams, positions, categories, budget).
    #"auc_calc_hitting_atc":    build_auction_url("atc",     "bat"),
    "auc_calc_hitting_oopsy":  build_auction_url("oopsy",   "bat"),
    #"auc_calc_hitting_batx":  build_auction_url("thebatx", "bat"),
    #"auc_calc_pitching_atc":   build_auction_url("atc",     "pit"),
    "auc_calc_pitching_oopsy": build_auction_url("oopsy",   "pit"),
    #"auc_calc_pitching_batx": build_auction_url("thebatx", "pit"),
}


BASE_DIR = os.path.abspath(os.getcwd())

# Where to save files
SAVE_FOLDER = os.path.join(BASE_DIR, "projections")
SAVE_FOLDER_AUC = os.path.join(BASE_DIR,"auction_calculator_exports")

os.makedirs(SAVE_FOLDER, exist_ok=True)
os.makedirs(SAVE_FOLDER_AUC,exist_ok=True)

def login_to_fangraphs(driver):
        
    """Logs into FanGraphs."""
    print("Navigating to FanGraphs login page...")
    driver.get(LOGIN_URL)
    time.sleep(3)

    # username
    print("Entering username...")
    username_field = driver.find_element(By.ID, "user_login")
    username_field.send_keys(FANGRAPHS_USERNAME)

    # password
    print("Entering password...")
    password_field = driver.find_element(By.ID, "user_pass")
    password_field.send_keys(FANGRAPHS_PASSWORD)
    password_field.send_keys(Keys.RETURN)  # Press Enter to log in

    time.sleep(5)  # Wait for login to process
    print("Successfully logged in!")

def download_fangraphs_csv(driver, url, save_path):
    """Navigates to FanGraphs projections page, clicks 'Export Data', and downloads CSV."""
    print(f"Navigating to: {url}")
    driver.get(url)
    time.sleep(5)

    try:
        # Find and click the "Export Data" button
        print("Searching for 'Export Data' button...")
        export_button = driver.find_element(By.LINK_TEXT, "Export Data")
        
        # Scroll to the button (optional)
        driver.execute_script("arguments[0].scrollIntoView();", export_button)
        time.sleep(1)

        # Click using JavaScript to bypass UI blocking issues
        print("Clicking 'Export Data' button via JavaScript...")
        driver.execute_script("arguments[0].click();", export_button)
    except Exception as e:
        raise RuntimeError("Projection export download failed") from e

    # Wait for the file to download
    time.sleep(10)  

    # Find the latest downloaded file
    files = sorted(
        os.listdir(DOWNLOAD_FOLDER), 
        key=lambda x: os.path.getmtime(os.path.join(DOWNLOAD_FOLDER, x)), 
        reverse=True
    )
    
    csv_file = next((f for f in files if f.endswith(".csv")), None)

    if not csv_file:
        raise RuntimeError("No downloaded projection CSV found")

    csv_path = os.path.join(DOWNLOAD_FOLDER, csv_file)
    print(f"Downloaded file: {csv_path}")

    # Convert CSV to Excel
    df = pd.read_csv(csv_path)
    df.to_excel(save_path, index=False)
    os.remove(csv_path)
    print(f"File saved: {save_path}")


def _fangraphs_api_session(driver, page_url, additional_headers=None):
    """Create an HTTP session authenticated with the current browser cookies."""
    driver.get(page_url)

    session = requests.Session()
    for cookie in driver.get_cookies():
        cookie_kwargs = {"path": cookie.get("path", "/")}
        if cookie.get("domain"):
            cookie_kwargs["domain"] = cookie["domain"]
        session.cookies.set(cookie["name"], cookie["value"], **cookie_kwargs)

    session.headers.update(
        {
            "Accept": "application/json, text/plain, */*",
            "Referer": page_url,
            "User-Agent": driver.execute_script("return navigator.userAgent"),
        }
    )
    if additional_headers:
        session.headers.update(additional_headers)
    return session


def _fangraphs_projection_api_request(driver, page_url):
    """Fetch a FanGraphs projection export using the logged-in browser session.

    FanGraphs protects direct non-browser requests with Cloudflare.  Reusing the
    Selenium cookies keeps this request authenticated without persisting session
    credentials or cookies to disk.  The caller is responsible for handling a
    failed request by falling back to the existing Selenium CSV exporter.
    """
    page_query = parse_qs(urlsplit(page_url).query)
    projection_type = page_query.get("type", [None])[0]
    stats = page_query.get("stats", [None])[0]

    if not projection_type or stats not in {"bat", "pit"}:
        raise ValueError(f"Unable to derive projection parameters from URL: {page_url}")

    session = _fangraphs_api_session(driver, page_url)

    response = session.get(
        "https://www.fangraphs.com/api/projections",
        params={
            "type": projection_type,
            "stats": stats,
            "pos": page_query.get("pos", ["all"])[0],
            "team": page_query.get("team", [0])[0],
            "players": page_query.get("players", [0])[0],
            "lg": page_query.get("lg", ["all"])[0],
            "download": 1,
        },
        timeout=60,
    )

    content_type = response.headers.get("Content-Type", "").lower()
    if response.status_code == 403:
        raise RuntimeError("FanGraphs/Cloudflare rejected the projection API request")
    if response.status_code >= 400:
        raise RuntimeError(f"FanGraphs projection API returned HTTP {response.status_code}")
    if "json" not in content_type:
        raise RuntimeError(
            f"FanGraphs projection API returned unexpected content type: {content_type}"
        )

    payload = response.json()
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = next(
            (payload[key] for key in ("data", "rows", "players") if isinstance(payload.get(key), list)),
            None,
        )
    else:
        rows = None

    if not rows:
        raise RuntimeError("FanGraphs projection API returned no player rows")

    return pd.DataFrame(rows)


def _fangraphs_auction_calculator_api_request(driver, page_url):
    """Fetch auction-calculator rows using FanGraphs' authenticated data API."""
    params = {
        key: values[0]
        for key, values in parse_qs(
            urlsplit(page_url).query, keep_blank_values=True
        ).items()
    }
    calculator_type = params.get("type")
    if calculator_type not in {"bat", "pit"}:
        raise ValueError(
            f"Unable to derive auction-calculator type from URL: {page_url}"
        )
    params["z"] = str(int(time.time() * 1000))

    session = _fangraphs_api_session(
        driver, page_url, additional_headers={"X-FG-Auction": "1"}
    )
    response = session.get(
        "https://www.fangraphs.com/api/fantasy/auction-calculator/data",
        params=params,
        timeout=60,
    )

    content_type = response.headers.get("Content-Type", "").lower()
    if response.status_code == 403:
        raise RuntimeError(
            "FanGraphs/Cloudflare rejected the auction-calculator API request"
        )
    if response.status_code >= 400:
        raise RuntimeError(
            f"FanGraphs auction-calculator API returned HTTP {response.status_code}"
        )
    if "json" not in content_type:
        raise RuntimeError(
            "FanGraphs auction-calculator API returned unexpected content type: "
            f"{content_type}"
        )

    payload = response.json()
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(
            "FanGraphs auction-calculator API returned no player rows"
        )
    return pd.DataFrame(rows)


def download_fangraphs_json(driver, url, save_path):
    """Download a projection JSON payload and save it in the existing Excel format."""
    print(f"Fetching projection JSON from: {url}")
    df = _fangraphs_projection_api_request(driver, url)

    # Match the column names consumed by ExcelProjectionLoader and the SGP code.
    df = df.rename(columns={"PlayerName": "Name"})
    if "PlayerId" not in df.columns:
        if "playerid" in df.columns:
            df = df.rename(columns={"playerid": "PlayerId"})
        elif "playerids" in df.columns:
            df = df.rename(columns={"playerids": "PlayerId"})
    if "playerids" in df.columns and "PlayerId" in df.columns:
        df = df.drop(columns=["playerids"])

    required = {"Name", "PlayerId"}
    missing = required.difference(df.columns)
    if missing:
        raise RuntimeError(
            f"FanGraphs projection API response is missing required columns: {sorted(missing)}"
        )

    df["PlayerId"] = df["PlayerId"].astype(str)
    df.to_excel(save_path, index=False)
    print(f"Projection JSON saved: {save_path} ({len(df)} rows)")


def download_auction_calculator_json(driver, url, save_path):
    """Download auction-calculator API rows to the existing Excel format."""
    print(f"Fetching auction-calculator data from: {url}")
    df = _fangraphs_auction_calculator_api_request(driver, url)

    if "PlayerId" not in df.columns and "playerid" in df.columns:
        df = df.rename(columns={"playerid": "PlayerId"})
    elif "playerid" in df.columns and "PlayerId" in df.columns:
        df = df.drop(columns=["playerid"])
    if "PlayerName" in df.columns:
        df["Name"] = df["PlayerName"]

    required = {"Name", "PlayerId", "POS"}
    missing = required.difference(df.columns)
    if missing:
        raise RuntimeError(
            "FanGraphs auction-calculator API response is missing required "
            f"columns: {sorted(missing)}"
        )

    df["PlayerId"] = df["PlayerId"].astype(str)
    df.to_excel(save_path, index=False)
    print(f"Auction-calculator data saved: {save_path} ({len(df)} rows)")


def download_with_api_fallback(
    driver, url, save_path, api_downloader, dataset_label
):
    try:
        api_downloader(driver, url, save_path)
    except Exception as exc:
        print(f"[WARN] {dataset_label} API unavailable: {exc}")
        print("[WARN] Falling back to the existing Selenium CSV exporter.")
        download_fangraphs_csv(driver, url, save_path)


def wait_for_selenium(timeout=1500):
    """Wait for Selenium Grid to be available."""
    print("Waiting for Selenium Grid to be ready...")
    for i in range(timeout):
        try:
            response = requests.get(SELENIUM_GRID_URL)
            if response.status_code == 200 and response.json().get("value", {}).get("ready", False):
                print("Selenium Grid is ready!")
                return
        except requests.exceptions.RequestException:
            pass  # Keep trying
        
        print(f"Selenium not ready, retrying... ({i+1}/{timeout})")
        time.sleep(1)  # Wait 1 second before retrying

    print("[ERROR] Selenium did not start in time. Exiting...")
    exit(1)

def main():
    # **Detect if running inside Docker**
    running_in_docker = is_running_in_docker()
    options = Options()
    
    if running_in_docker:
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")  # Required inside Docker
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")

        print("Running inside Docker, using locally installed ChromeDriver...")
        driver = webdriver.Chrome(service=Service("/usr/local/bin/chromedriver"), options=options)

    else:
        options.add_argument("--start-maximized")

        # Set up WebDriver
        driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)

    # Log in to FanGraphs
    login_to_fangraphs(driver)

    # Download each dataset
    for filename, url in PROJECTIONS_URLS.items():
        print(f"\n Processing: {filename}")
        save_path = os.path.join(SAVE_FOLDER, f"{filename}.xlsx") if "fangraphs" in filename else os.path.join(SAVE_FOLDER_AUC, f"{filename}.xlsx")
        gcs_blob_name = f"projections/{filename}.xlsx" if "fangraphs" in filename else f"auction_calculator_exports/{filename}.xlsx"
        if filename.startswith("fangraphs_"):
            api_downloader = download_fangraphs_json
            dataset_label = f"Projection for {filename}"
        else:
            api_downloader = download_auction_calculator_json
            dataset_label = f"Auction calculator for {filename}"

        download_with_api_fallback(
            driver, url, save_path, api_downloader, dataset_label
        )
        publish_dataset(save_path, gcs_blob_name, projection_system=filename.rsplit("_", 1)[-1])
        
    print("\n Done!")
    driver.quit()

if __name__ == "__main__":
    main()
