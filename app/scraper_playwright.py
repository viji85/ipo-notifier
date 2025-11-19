# scraper_playwright.py
# Final consolidated PlayScraper used by the IPO notifier project.
# Drop this file into your app directory, activate your venv and run.

import re
import json
import logging
from pathlib import Path
from typing import List, Dict, Any

import requests
from bs4 import BeautifulSoup
import difflib
import string

# Playwright imports are used lazily inside methods so the module can still be imported

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/117.0 Safari/537.36"
)

logger = logging.getLogger("ipo-notifier.scraper_playwright")
logger.setLevel(logging.INFO)


def _normalize_name_for_match(name: str) -> str:
    """Lowercase, remove punctuation/common stopwords to make fuzzy matching more robust."""
    if not name:
        return ""
    s = name.lower()
    # remove punctuation
    for ch in string.punctuation:
        s = s.replace(ch, " ")
    # remove common words that add noise
    for w in ("ltd", "limited", "pvt", "private", "india", "nse", "bse", "ipo", "u", "sme", "mainline"):
        s = re.sub(r"\b" + re.escape(w) + r"\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


class PlayScraper:
    def __init__(self, headless: bool = True):
        self.headless = headless
        self.base_dashboard = "https://www.chittorgarh.com/ipo/ipo_dashboard.asp"

    # ---------------------------- dashboard scraping ----------------------------
    def scrape_dashboard(self) -> List[Dict[str, Any]]:
        """
        Scrape the mainboard dashboard page and return a list of ipo records (minimal fields):
         - company, open_date, close_date, status, review_link (if available)
        The implementation uses Playwright to render the page because the site uses JS.
        """
        out: List[Dict[str, Any]] = []
        try:
            from playwright.sync_api import sync_playwright

            logger.info("Playwright: launching browser to fetch %s", self.base_dashboard)
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=self.headless)
                page = browser.new_page(user_agent=DEFAULT_USER_AGENT)
                try:
                    page.goto(self.base_dashboard, wait_until="networkidle", timeout=30000)
                except Exception:
                    logger.warning("Playwright navigation timed out; continuing with current DOM")
                try:
                    page.wait_for_timeout(1500)
                except Exception:
                    pass
                html = page.content()
                # Save rendered HTML for debugging (optional)
                Path("/tmp/chittorgarh_rendered.html").write_text(html, encoding="utf-8")
                # Save XHR responses if playwright tracing of requests was configured earlier
                browser.close()
        except Exception:
            logger.exception("Playwright render failed; falling back to requests (may show server HTML only)")
            try:
                resp = requests.get(self.base_dashboard, timeout=15, headers={"User-Agent": DEFAULT_USER_AGENT})
                html = resp.text
            except Exception:
                logger.exception("Failed to fetch dashboard")
                return out

        # parse with BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        # heuristics: find table whose header contains 'Company Name' and 'Open' and 'Close'
        tables = soup.find_all("table")
        chosen_table = None
        for i, t in enumerate(tables):
            headers = [th.get_text(" ", strip=True).lower() for th in t.find_all("th")]
            if any("company" in h for h in headers) and any("open" in h for h in headers) and any("close" in h for h in headers):
                chosen_table = t
                logger.info("Mainboard parser: chose table index=%d by exact header match headers=%s", i, headers)
                break
        if not chosen_table and tables:
            # fallback: pick the largest table
            chosen_table = max(tables, key=lambda x: len(x.get_text()))
            logger.info("Mainboard parser: fallback to largest table")

        # parse rows
        if chosen_table is not None:
            rows = []
            for tr in chosen_table.find_all("tr"):
                cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                if cells and any(cell.strip() for cell in cells):
                    rows.append(cells)
            # identify header row and data rows
            header = rows[0] if rows else []
            data_rows = rows[1:] if len(rows) > 1 else []
            # common header mapping
            for r in data_rows:
                # adapt to varying column counts
                # assume: Company | Open | Close | Status
                company = r[0] if len(r) > 0 else ""
                open_date = r[1] if len(r) > 1 else ""
                close_date = r[2] if len(r) > 2 else ""
                status = r[3] if len(r) > 3 else ""
                # try to extract review link if company cell has <a>
                review_link = None
                try:
                    # reparse original chosen_table row to get link
                    # find matching tr by searching for company substring
                    for tr in chosen_table.find_all("tr"):
                        if company and company in tr.get_text(" ", strip=True):
                            a = tr.find("a")
                            if a and a.get("href"):
                                review_link = a.get("href")
                                if review_link.startswith("/"):
                                    review_link = "https://www.chittorgarh.com" + review_link
                                break
                except Exception:
                    pass

                out.append({
                    "company": company,
                    "open_date": self._norm_date(open_date),
                    "close_date": self._norm_date(close_date),
                    "status": status,
                    "review_link": review_link,
                })
        else:
            logger.warning("No table found on dashboard")
        # logger.info("Filtered %d active IPOs (current/upcoming) from %d total.", len(out), len(tables))
        # Filter only current or upcoming IPOs
        out_filtered = [
            r for r in out
            if r.get("status") and any(
                kw in r.get("status", "").lower() for kw in ("current", "upcoming")
            ) 
        ]
        logger.info(
           "Filtered %d active IPOs (current/upcoming) from %d total.",
            len(out_filtered),
            len(out),
        )  
        return out_filtered

    # ---------------------------- enrichment & detail parse ----------------------------
    def enrich_with_details(self, recs: List[Dict[str, Any]], parallel: int = 4) -> List[Dict[str, Any]]:
        """
        Enrich IPO entries with detail page fields (lot_size, issue_size, recommendation) and GMP from Investorgain.
        Returns list of enriched records.
        """
        logger.info("Starting enrichment of %d IPOs", len(recs))

        # Fetch Investorgain GMP map once
        try:
            gmp_map = self.fetch_gmp_from_investorgain()
            logger.info("Integrating %d GMP entries from Investorgain", len(gmp_map))
        except Exception as e:
            logger.warning("Failed to fetch GMP data: %s", e)
            gmp_map = {}

        # also fetch Moneycontrol price bands map
        try:
            company_list = [(r.get("company") or "") for r in recs]
            mc_map = self.fetch_issue_price_from_moneycontrol_for_companies(company_list)
            logger.info("Integrating %d Issue Price entries from Moneycontrol", len(mc_map))
        except Exception as e:
            logger.warning("Failed to fetch Moneycontrol price bands: %s", e)
            mc_map = {}

        # local worker
        def work(rec: Dict[str, Any]) -> Dict[str, Any]:
            out = dict(rec)
            company = (rec.get("company") or "").strip()

            # fetch detail page if review_link exists
            detail_html = ""
            try:
                if rec.get("review_link"):
                    try:
                        from playwright.sync_api import sync_playwright
                        with sync_playwright() as p:
                            browser = p.chromium.launch(headless=self.headless)
                            page = browser.new_page(user_agent=DEFAULT_USER_AGENT)
                            try:
                                page.goto(rec.get("review_link"), wait_until="networkidle", timeout=20000)
                            except Exception:
                                logger.debug("Detail page navigation timed out for %s", rec.get("company"))
                            try:
                                page.wait_for_timeout(1000)
                            except Exception:
                                pass
                            detail_html = page.content()
                            browser.close()
                    except Exception:
                        # fallback to requests
                        r = requests.get(rec.get("review_link"), timeout=10, headers={"User-Agent": DEFAULT_USER_AGENT})
                        detail_html = r.text
            except Exception:
                logger.debug("Failed to fetch detail page for %s", company)

            # parse detail page heuristics
            parsed_detail = self._parse_detail_page_for_fields(detail_html)
            out.update(parsed_detail)

            # scan any saved XHR jsons for gmp/extra
            try:
                xhr_meta = self._scan_xhr_for_gmp_and_meta(company)
                # merge xhr meta if present (favor explicit fields)
                for k, v in xhr_meta.items():
                    if k not in out or not out.get(k):
                        out[k] = v
            except Exception:
                logger.debug("XHR scan failed for %s", company)

            # plug Moneycontrol price band if available
            try:
                nm = _normalize_name_for_match(company)
                for k, v in mc_map.items():
                    if not k:
                        continue
                    if _normalize_name_for_match(k) == nm:
                        if v and not out.get("price_band"):
                            out["price_band"] = v
                        break
            except Exception:
                pass

            # Apply Investorgain map if present (robust fuzzy matching)
            try:
                comp_lower = company or ""
                if comp_lower and gmp_map:
                    norm_comp = _normalize_name_for_match(comp_lower)
                    # prepare candidate keys once
                    best_key = None
                    best_score = 0.0
                    for k, v in gmp_map.items():
                        if not k:
                            continue
                        norm_k = _normalize_name_for_match(k)
                        if not norm_k:
                            continue
                        # compute similarity ratio
                        score = difflib.SequenceMatcher(a=norm_comp, b=norm_k).ratio()
                        # slight boost for token containment
                        if norm_k in norm_comp or norm_comp in norm_k:
                            score = max(score, 0.75)
                        if score > best_score:
                            best_score = score
                            best_key = k
                    # threshold: pick only if reasonably similar (tweak as needed)
                    SIMILARITY_THRESHOLD = 0.55
                    if best_key and best_score >= SIMILARITY_THRESHOLD:
                        v = gmp_map.get(best_key, {})
                        # attach gmp value
                        if v.get("gmp") not in (None, "") and not out.get("gmp"):
                            out["gmp"] = v.get("gmp")
                        # attach any trend list/raw
                        if v.get("trend") and not out.get("gmp_trend"):
                            out["gmp_trend"] = v.get("trend") if isinstance(v.get("trend"), list) else [(None, v.get("gmp"))]
                        # attach raw
                        if v.get("raw") and not out.get("gmp_raw"):
                            out["gmp_raw"] = v.get("raw")
                        # If investorgain provides a percentage column (raw may include it), try to extract
                        if v.get("raw") and not out.get("gmp_percent"):
                            mperc = re.search(r"\(([+-]?\d+(?:[.,]\d+)?)%\)", str(v.get("raw")))
                            if mperc:
                                try:
                                    out["gmp_percent"] = f"{float(mperc.group(1)):.2f}%"
                                except Exception:
                                    out["gmp_percent"] = mperc.group(1) + "%"
                        # fallback: if 'percent' key exists in v
                        if v.get("percent") and not out.get("gmp_percent"):
                            try:
                                out["gmp_percent"] = f"{float(v.get('percent')):.2f}%"
                            except Exception:
                                out["gmp_percent"] = str(v.get("percent"))
                        # derive recommendation if not already set
                        try:
                            gnum = None
                            if out.get("gmp") not in (None, ""):
                                gnum = float(str(out.get("gmp")).replace(",", ""))
                            elif v.get("gmp") not in (None, ""):
                                gnum = float(str(v.get("gmp")).replace(",", ""))
                            if gnum is not None and not out.get("recommendation"):
                                if gnum >= 50:
                                    out["recommendation"] = "Strong Subscribe"
                                elif gnum >= 10:
                                    out["recommendation"] = "Subscribe"
                                elif gnum > 0:
                                    out["recommendation"] = "Neutral / Watch"
                                else:
                                    out["recommendation"] = "Avoid"
                        except Exception:
                            pass
            except Exception:
                logger.exception("Error applying Investorgain map for %s", company)

            return out

        # run workers (simple sequential for now to avoid Playwright concurrency issues; parallel option reserved)
        results = []
        for rec in recs:
            results.append(work(rec))

        logger.info("Completed enrichment")
        return results

    # ---------------------------- Investorgain GMP fetch (Playwright-rendered) ----------------------------
    def fetch_gmp_from_investorgain(self, render_with_playwright: bool = True) -> Dict[str, Dict[str, Any]]:
        """
        Render the Investorgain GMP page with Playwright (site is client-side) and parse GMP rows.
        Returns mapping: company_lower -> {gmp, trend, raw}
        """
        url = "https://www.investorgain.com/report/live-ipo-gmp/331/"
        out: Dict[str, Dict[str, Any]] = {}
        try:
            if render_with_playwright:
                from playwright.sync_api import sync_playwright
                logger.info("Investorgain: rendering page with Playwright")
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=self.headless)
                    page = browser.new_page(user_agent=DEFAULT_USER_AGENT)
                    try:
                        page.goto(url, wait_until="networkidle", timeout=30000)
                    except Exception:
                        logger.debug("Investorgain: navigation timed out, continuing")
                    try:
                        page.wait_for_timeout(2000)
                    except Exception:
                        pass
                    rendered = page.content()
                    browser.close()
                soup = BeautifulSoup(rendered, "html.parser")
                tables = soup.find_all("table")
                candidate_tables = []
                for t in tables:
                    header_txt = " ".join([th.get_text(" ", strip=True).lower() for th in t.find_all("th")])
                    if "company" in header_txt and ("gmp" in header_txt or "grey" in header_txt or "gm" in header_txt):
                        candidate_tables.append(t)
                if not candidate_tables and tables:
                    for t in tables:
                        cells = [td.get_text(" ", strip=True) for td in t.find_all("td")]
                        numeric_count = sum(1 for c in cells if re.search(r"[+-]?\d+(?:[.,]\d+)?", c))
                        if numeric_count >= 1:
                            candidate_tables.append(t)
                for table in candidate_tables:
                    for tr in table.find_all("tr"):
                        cols = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                        if not cols or len(cols) < 2:
                            continue
                        company = cols[0].strip()
                        gmp_val = None
                        trend = ""
                        raw = " | ".join(cols)
                        for c in cols[1:]:
                            m = re.search(r"([+-]?\d+(?:[.,]\d+)?)", c.replace(",", ""))
                            if m:
                                try:
                                    gmp_val = float(m.group(1).replace(",", ""))
                                except Exception:
                                    gmp_val = m.group(1)
                                if re.search(r"[+-]\d+", c):
                                    trend = c
                                break
                        if company:
                            out[company.lower()] = {"gmp": gmp_val, "trend": trend, "raw": raw}
                if out:
                    logger.info("Fetched %d GMP entries from investorgain (playwright-rendered)", len(out))
                    return out
                # fallback: regex on rendered text
                text = soup.get_text("\n", strip=True)
            else:
                text = ""
        except Exception:
            logger.exception("Investorgain Playwright render failed; will try requests/regex fallback")
            text = ""

        # requests + regex fallback
        try:
            r = requests.get(url, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=15)
            text = (r.text or "") if not text else text
        except Exception:
            logger.debug("Requests fallback failed for investorgain")

        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for ln in lines:
            m = re.search(r"([A-Z][A-Za-z0-9&\-\.\s]{3,120}?)\s{1,40}([+-]?\d+(?:[.,]\d+)?)", ln)
            if m:
                comp = m.group(1).strip()
                val = m.group(2)
                try:
                    num = float(val.replace(",", ""))
                except Exception:
                    num = val
                out[comp.lower()] = {"gmp": num, "trend": "", "raw": ln}
        if out:
            logger.info("Fetched %d GMP entries from investorgain by regex", len(out))
        else:
            logger.info("Fetched 0 GMP entries from investorgain (all methods)")
        return out

    # ---------------------------- detail page parsing heuristics ----------------------------
    def _parse_detail_page_for_fields(self, html: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if not html:
            return out
        soup = BeautifulSoup(html, "html.parser")

        def norm_int(s: str) -> str:
            return re.sub(r"[^\d]", "", s or "")

        # tables with label/value
        for tr in soup.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if len(cells) >= 2:
                label = cells[0].get_text(" ", strip=True).lower()
                value = cells[1].get_text(" ", strip=True)
                if "lot" in label and "size" in label:
                    out.setdefault("lot_size", norm_int(value) or value)
                if "issue" in label and ("size" in label or "size (rs" in label):
                    out.setdefault("issue_size", value.strip())
                if "recommend" in label or "our view" in label:
                    out.setdefault("recommendation", value.strip().title())

        # dl/dt/dd pairs
        for dt in soup.find_all(["dt"]):
            label = dt.get_text(" ", strip=True).lower()
            dd = dt.find_next_sibling("dd")
            if dd:
                value = dd.get_text(" ", strip=True)
                if "lot" in label and "size" in label:
                    out.setdefault("lot_size", norm_int(value) or value)
                if "issue" in label and "size" in label:
                    out.setdefault("issue_size", value.strip())
                if "recommend" in label:
                    out.setdefault("recommendation", value.strip().title())

        # heuristic label scan
        for tag in soup.find_all(text=re.compile(r"lot\s*size", flags=re.I)):
            parent = tag.parent
            nxt = parent.find_next_sibling()
            if nxt and nxt.get_text(strip=True):
                out.setdefault("lot_size", norm_int(nxt.get_text(" ", strip=True)) or nxt.get_text(" ", strip=True))
            m = re.search(r"lot\s*size[:\-\s]*([0-9,]+)", parent.get_text(" ", strip=True), re.I)
            if m:
                out.setdefault("lot_size", norm_int(m.group(1)))

        page_text = soup.get_text(" ", strip=True)
        m = re.search(r"lot\s*size\s*[:\-\s]*([0-9,]+)", page_text, re.I)
        if m and not out.get("lot_size"):
            out["lot_size"] = norm_int(m.group(1))

        m = re.search(r"issue\s*size\s*[:\-\s]*([\d,\.]+\s*(?:cr|crore|mn|million|rs|₹)?)", page_text, re.I)
        if m and not out.get("issue_size"):
            out["issue_size"] = m.group(1).strip()

        # recommendation near top
        top_candidates = soup.find_all(["h1", "h2", "h3", "strong", "p"], limit=12)
        for el in top_candidates:
            txt = el.get_text(" ", strip=True)
            if any(k in txt.lower() for k in ("subscribe", "avoid", "hold", "buy", "neutral")):
                out.setdefault("recommendation", txt.strip().split(".")[0][:120].strip())
                break

        return out

    # ---------------------------- XHR JSON scanner ----------------------------
    def _scan_xhr_for_gmp_and_meta(self, company: str) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        path = Path("/tmp/playwright_xhr")
        if not path.exists():
            return result

        target = company.lower().strip()

        def walk(obj, ctx=None):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    k_low = str(k).lower()
                    if "lot" in k_low and "size" in k_low:
                        result.setdefault("lot_size", str(v))
                    if "issue" in k_low and "size" in k_low:
                        result.setdefault("issue_size", str(v))
                    if k_low in ("gmp", "grey_market_premium", "greymarketpremium"):
                        result.setdefault("gmp", v)
                    if "gmp" in k_low and isinstance(v, list):
                        try:
                            trend = []
                            for item in v:
                                if isinstance(item, dict):
                                    ts = item.get("time") or item.get("date") or item.get("timestamp")
                                    val = item.get("value") or item.get("gmp") or item.get("price")
                                    tsi = None
                                    if ts:
                                        try:
                                            from datetime import datetime
                                            tsi = datetime.fromisoformat(str(ts)).isoformat()
                                        except Exception:
                                            tsi = str(ts)
                                    trend.append((tsi, val))
                                elif isinstance(item, (int, float, str)):
                                    trend.append((None, item))
                            if trend:
                                result.setdefault("gmp_trend", []).extend(trend)
                        except Exception:
                            pass
                    if isinstance(v, (str, int, float)):
                        try:
                            if target and isinstance(v, str) and target in v.lower():
                                result.setdefault("_matched_files", []).append(ctx or "")
                        except Exception:
                            pass
                    walk(v, ctx)
            elif isinstance(obj, list):
                for it in obj:
                    walk(it, ctx)

        for p in sorted(path.glob("*")):
            if p.suffix.lower() not in (".json", ".txt", ".html"):
                continue
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
                try:
                    obj = json.loads(txt)
                    walk(obj, str(p))
                except Exception:
                    m = re.search(r"lot\s*size[:\-\s]*([0-9,]+)", txt, re.I)
                    if m and not result.get("lot_size"):
                        result["lot_size"] = re.sub(r"[^\d]", "", m.group(1))
                    m = re.search(r"issue\s*size[:\-\s]*([\d,\.]+\s*(?:cr|crore|mn|million|rs|₹)?)", txt, re.I)
                    if m and not result.get("issue_size"):
                        result["issue_size"] = m.group(1).strip()
                    m = re.search(r"gmp[:\s]*([+-]?\d+(?:\.\d+)?)", txt, re.I)
                    if m and not result.get("gmp"):
                        try:
                            result["gmp"] = float(m.group(1))
                        except Exception:
                            result["gmp"] = m.group(1)
            except Exception:
                continue

        if result.get("gmp_trend"):
            cleaned = []
            for ts, val in result.get("gmp_trend", []):
                try:
                    v = float(val)
                except Exception:
                    try:
                        v = float(re.sub(r"[^0-9\.-]", "", str(val)))
                    except Exception:
                        v = val
                tsi = None
                if ts:
                    try:
                        from datetime import datetime
                        tsi = datetime.fromisoformat(str(ts)).isoformat()
                    except Exception:
                        tsi = str(ts)
                cleaned.append((tsi, v))
            result["gmp_trend"] = cleaned

        return result

    # ---------------------------- Moneycontrol price band fetch ----------------------------
    def fetch_issue_price_from_moneycontrol_for_companies(self, company_list: List[str]) -> Dict[str, str]:
        """
        Fetch Issue Price (price band) from Moneycontrol open/upcoming IPO pages for given company names.
        Returns mapping company_name -> price_band string (e.g. "₹ 95 - ₹ 100 per share").
        This is a best-effort mapping by normalized company name.
        """
        out: Dict[str, str] = {}
        try:
            # fetch both open and upcoming pages
            pages = [
                ("open", "https://www.moneycontrol.com/ipo/open-ipos/"),
                ("upcoming", "https://www.moneycontrol.com/ipo/upcoming-ipos/"),
            ]
            for kind, url in pages:
                try:
                    r = requests.get(url, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=15)
                    if r.status_code != 200:
                        continue
                    soup = BeautifulSoup(r.text, "html.parser")
                    # Moneycontrol uses article/list blocks: find blocks with company title and details
                    for block in soup.find_all(True, {"class": re.compile(r"(ipo|ipolist|sp-ipo|listing|ipobox)", re.I)}):
                        # try to locate title
                        title = None
                        for ttag in ("h2", "h3", "h4", "a", "span", "p"):
                            el = block.find(ttag)
                            if el and el.get_text(strip=True):
                                title = el.get_text(" ", strip=True)
                                break
                        if not title:
                            continue
                        # try to extract Issue Price label near this block
                        txt = block.get_text(" ", strip=True)
                        m = re.search(r"Issue Price\s*[:\-]\s*([₹Rs\d\s\-–to,.]+)", txt, re.I)
                        if not m:
                            # alternative phrasing
                            m = re.search(r"Issue Price\s*([₹Rs\d\s\-–to,.]+)", txt, re.I)
                        band = None
                        if m:
                            band = m.group(1).strip()
                        else:
                            # sometimes the block shows 'Issue Price' as table rows
                            band = None
                        if band:
                            out[title.strip()] = band
                except Exception:
                    continue
            # fallback: try searching by company-specific pages is more elaborate; omitted for now
        except Exception:
            logger.exception("Moneycontrol fetch failed")
        if out:
            logger.info("Fetched %d Issue Price entries from Moneycontrol", len(out))
        return out

    # ---------------------------- dataframe & formatting ----------------------------
    def to_dataframe(self, records: list) -> "object":
        """
        Convert enriched records to a pandas DataFrame with normalized GMP fields.
        """
        import pandas as pd

        rows = []
        for r in records:
            company = r.get("company") or ""
            status = r.get("status") or ""
            open_date = r.get("open_date") or ""
            close_date = r.get("close_date") or ""
            price_band = r.get("price_band") or r.get("price_band_raw") or ""
            lot_size = r.get("lot_size") or ""
            issue_size = r.get("issue_size") or ""
            recommendation = r.get("recommendation") or r.get("rating") or ""

            gmp_trend = r.get("gmp_trend") or []
            if isinstance(gmp_trend, dict):
                try:
                    pts = gmp_trend.get("points") or gmp_trend.get("data") or []
                    gmp_trend = [(p.get("time") if isinstance(p, dict) else None, p.get("value") if isinstance(p, dict) else p) for p in pts]
                except Exception:
                    gmp_trend = []
            if not isinstance(gmp_trend, list):
                gmp_trend = [gmp_trend]

            gmp_latest = ""
            explicit_gmp = r.get("gmp")
            if explicit_gmp not in (None, ""):
                try:
                    gmp_latest = float(str(explicit_gmp).replace(",", "").strip())
                except Exception:
                    gmp_latest = explicit_gmp
            else:
                if gmp_trend:
                    last = gmp_trend[-1]
                    if isinstance(last, (list, tuple)) and len(last) >= 2:
                        candidate = last[1]
                    else:
                        candidate = last
                    try:
                        gmp_latest = float(str(candidate).replace(",", "").strip())
                    except Exception:
                        gmp_latest = candidate if candidate not in (None, "") else ""

            gmp_summary = ""
            try:
                if isinstance(gmp_trend, list) and len(gmp_trend) >= 2:
                    a = gmp_trend[-2]
                    b = gmp_trend[-1]
                    va = a[1] if isinstance(a, (list, tuple)) and len(a) > 1 else a
                    vb = b[1] if isinstance(b, (list, tuple)) and len(b) > 1 else b
                    try:
                        va_f = float(str(va).replace(",", ""))
                        vb_f = float(str(vb).replace(",", ""))
                        diff = vb_f - va_f
                        sign = "+" if diff > 0 else ("-" if diff < 0 else "")
                        gmp_summary = f"{sign}{int(diff) if float(diff).is_integer() else round(diff,2)}"
                    except Exception:
                        gmp_summary = ""
            except Exception:
                gmp_summary = ""

            rows.append({
                "company": company,
                "status": status,
                "open_date": open_date,
                "close_date": close_date,
                "price_band": price_band,
                "lot_size": lot_size,
                "issue_size": issue_size,
                "recommendation": recommendation,
                "gmp_latest": gmp_latest,
                "gmp_summary": gmp_summary,
                "gmp_percent": r.get("gmp_percent", ""),
                "gmp_trend": gmp_trend,
                "review_link": r.get("review_link") or r.get("detail_url") or "",
                "_raw": r,
            })

        df = pd.DataFrame(rows)
        cols = ["company", "status", "open_date", "close_date", "lot_size", "issue_size", "price_band", "gmp_latest", "gmp_summary", "recommendation", "review_link"]
        cols = [c for c in cols if c in df.columns] + [c for c in df.columns if c not in cols]
        df = df[cols]
        return df

    def format_summary(self, recs, destination="slack"):
        """
        Emoji-style per-IPO notification for Slack/WhatsApp.
        """
        if not recs:
            return "✅ No new IPOs found."

        parts = []
        for rec in recs:
            status = rec.get("status", "")
            status_emoji = "🟢" if "current" in status.lower() else ("🟡" if "upcoming" in status.lower() else "⚪")

            p = [
                f"🏢 *{rec.get('company', 'Unknown Company')}*",
                f"{status_emoji} *Status:* {status or '-'}",
                f"📅 *Open:* {rec.get('open_date', '')} | *Close:* {rec.get('close_date', '')}",
                f"📦 *Lot size:* {rec.get('lot_size', '-')}",
                f"🧾 *Issue size:* {rec.get('issue_size', '')}",
            ]

            # Issue price / price band
            if rec.get('price_band'):
                p.append(f"💰 *Issue Price Band:* {rec.get('price_band')}")

            # GMP display: prefer explicit gmp -> latest trend -> skip
            gmp_val = rec.get("gmp") if rec.get("gmp") not in (None, "") else ""
            gmp_percent = rec.get("gmp_percent") or rec.get("gmp_pct") or ""
            gmp_trend = rec.get("gmp_trend", "")

            if gmp_val not in (None, "") and gmp_val != "":
                try:
                    g_disp = int(gmp_val) if isinstance(gmp_val, (int, float)) and float(gmp_val).is_integer() else gmp_val
                    line = f"📈 *GMP:* ₹{g_disp}"
                    if gmp_percent:
                        line += f"  ({gmp_percent})"
                    p.append(line)
                except Exception:
                    p.append(f"📈 *GMP:* {gmp_val}")
            else:
                # try last trend point
                if isinstance(gmp_trend, (list, tuple)) and gmp_trend:
                    last = gmp_trend[-1]
                    candidate = (last[1] if isinstance(last, (list, tuple)) and len(last) > 1 else last)
                    if candidate not in (None, ""):
                        try:
                            cdisp = int(candidate) if isinstance(candidate, (int, float)) and float(candidate).is_integer() else candidate
                            line = f"📈 *GMP:* ₹{cdisp}"
                            if gmp_percent:
                                line += f"  ({gmp_percent})"
                            p.append(line)
                        except Exception:
                            p.append(f"📈 *GMP:* {candidate}")

            if rec.get("recommendation"):
                p.append(f"⭐ *Recommendation:* {rec.get('recommendation')}")

            if rec.get("review_link"):
                p.append(f"🔗 {rec.get('review_link')}")

            parts.append("\n".join(p))

        message = "🚨 *IPO Watchlist — Current & Upcoming IPOs*\n\n" + "\n\n".join(parts)
        return message

    # ---------------------------- utilities ----------------------------
    def _norm_date(self, txt: str) -> str:
        # naive normalizer — keeps original but can be extended
        return txt.strip() if txt else ""


# If run directly for manual testing
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    s = PlayScraper(headless=True)
    recs = s.scrape_dashboard()
    enriched = s.enrich_with_details(recs)
    print("Enriched:\n", json.dumps(enriched, indent=2, ensure_ascii=False)[:4000])
