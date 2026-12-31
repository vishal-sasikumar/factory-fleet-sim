"""The results in the README must be the results in the raw data."""

from pathlib import Path

import pytest

from benchmark.report import load, make_report

ROOT = Path(__file__).parent.parent
FULL = ROOT / "results" / "full"


@pytest.mark.skipif(not FULL.exists(), reason="no benchmark results yet")
def test_readme_shows_exactly_the_measured_results():
    readme = (ROOT / "README.md").read_text()
    shown = readme.split("<!-- results start -->\n")[1]
    shown = shown.split("<!-- results end -->")[0]
    assert shown == make_report(*load(FULL))
