import subprocess
import sys
from pathlib import Path


def test_common_utils_import_does_not_require_selenium():
    repo_root = Path(__file__).resolve().parents[1]
    script = """
import importlib.abc
import sys

class BlockSelenium(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "selenium" or fullname.startswith("selenium."):
            raise ModuleNotFoundError("Selenium imports are blocked", name=fullname)

sys.meta_path.insert(0, BlockSelenium())
from utils.common_utils import load_config, publish_dataset
assert callable(load_config)
assert callable(publish_dataset)
assert not any(name == "selenium" or name.startswith("selenium.") for name in sys.modules)
"""
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
