# scraper.py
import logging
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from typing import List, Dict
import re
import time

logger = logging.getLogger("ipo-notifier.scraper")

DEFAULT_USER_AGENT = "ipo-notifier-bot/1.0 (+https://example.com/contact)"

class Scraper:
    """
    Scraper for Chittorgarh IPO Dashboard (mainboard/IPO list).
    This implementation is intentionally conservative: single request, parse table rows.
    """

    DASHBOARD_URL = "https://www.chittorgarh.com/ipo/ipo_dashboard.asp"

    def __init__(self, cfg):
        self.timeout = cfg.http_timeout
        self.user_agent = cfg.user_agent or DEFAULT_USER_AGENT
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent})

    def scrape_dashboard(self) -> List[Dict]:
        """
        Returns list of IPO dicts with keys:
         - company
         - issue_type (Mainboard / Book)
         - open_date (iso)
         - close_date (iso)
         - price_band (string)
         - gmp (string)
         - review_link (if found)
        """
        logger.info("Fetching dashboard: %s", self.DASHBOARD_URL)
        r = self.session.get(self.DASHBOARD_URL, timeout=self.timeout)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")

        # The site has tables. We'll search for a table that contains "Company Name" header.
        tables = soup.find_all("table")
        results = []
        for table in tables:
            headers = [th.get_text(strip=True).lower() for th in table.find_all("th")]
            if any("company" in h for h in headers) and ("gmp" in " ".join(headers) or "gmp" in "".join(headers)):
                # parse rows
                for tr in table.find_all("tr"):
                    tds = tr.find_all("td")
                    if not tds or len(tds) < 4:
                        continue
                    # Heuristic mapping: adapt if site layout changes
                    try:
                        company = tds[0].get_text(strip=True)
                        issue_type = tds[1].get_text(strip=True)
                        date_str = tds[2].get_text(strip=True)
                        price_band = tds[3].get_text(strip=True)
                        gmp = tds[-1].get_text(strip=True)
                        review_link = None
                        # try to find anchor in company cell
                        a = tds[0].find("a", href=True)
                        if a:
                            review_link = a["href"]
                            if not review_link.startswith("http"):
                                review_link = "https://www.chittorgarh.com" + review_link
                        open_date, close_date = self._parse_date_range(date_str)
                        ipo = {
                            "company": company,
                            "issue_type": issue_type,
                            "open_date": open_date,
                            "close_date": close_date,
                            "price_band": price_band,
                            "gmp": gmp,
                            "review_link": review_link
                        }
                        results.append(ipo)
                    except Exception:
                        logger.debug("Skipping a table row due to parse error", exc_info=True)
                # break after first matching table
                break
        logger.info("Parsed %d IPO entries", len(results))
        return results

    def _parse_date_range(self, date_str):
        """
        Parse strings like "05-Nov-2025 to 07-Nov-2025" or single dates.
        Returns ISO date strings (YYYY-MM-DD) or None.
        """
        # Normalize
        date_str = date_str.replace("\u2013", "-").replace(" to ", "-").replace(" to ", "-")
        parts = re.split(r"\s*[-–]\s*", date_str)
        def _to_iso(s):
            s = s.strip()
            try:
                return datetime.strptime(s, "%d-%b-%Y").date().isoformat()
            except Exception:
                return None
        if len(parts) == 1:
            return _to_iso(parts[0]), None
        elif len(parts) >= 2:
            return _to_iso(parts[0]), _to_iso(parts[1])
        return None, None

    def format_summary(self, ipos):
        """
        Build a concise Slack/WhatsApp-friendly message summarizing IPOs list.
        """
        lines = []
        now = datetime.utcnow().strftime("%d %b %Y %H:%M UTC")
        lines.append(f"*IPO Summary* ({now})\n")
        for ipo in ipos:
            company = ipo.get("company")
            pd = f"{ipo.get('open_date') or 'TBD'} — {ipo.get('close_date') or 'TBD'}"
            band = ipo.get("price_band") or "N/A"
            gmp = ipo.get("gmp") or "N/A"
            link = ipo.get("review_link") or ""
            lines.append(f"*{company}*\n`{pd}` | Price: {band} | GMP: {gmp}\n{link}\n")
        return "\n".join(lines)

