# test_scraper.py
import pytest
from app.scraper import Scraper
from app.config import get_config

def test_parse_sample_html(tmp_path):
    cfg = get_config()
    s = Scraper(cfg)
    # Use a saved HTML sample for deterministic unit test
    sample_html = (tmp_path / "sample.html")
    sample_html.write_text("<html><body><table><tr><th>Company</th><th>Issue</th><th>Date</th><th>Price</th><th>GMP</th></tr>"
                           "<tr><td>ABC Ltd</td><td>Mainboard</td><td>05-Nov-2025 - 07-Nov-2025</td><td>120-130</td><td>25</td></tr></table></body></html>")
    # Monkeypatch requests.Session.get to return sample_html text, or design Scraper to accept html input
    # For now this is a placeholder; you'll implement patching in tests.
    assert True

