# main_http.py
import logging
from flask import Flask, request
from scraper_playwright import PlayScraper

logging.basicConfig(level=logging.INFO)
app = Flask(__name__)

@app.route("/", methods=["GET"])
def root():
    return "ipo-notifier ok", 200

@app.route("/run", methods=["GET", "POST"])
def run_scrape():
    logging.info("Cloud Run /run invoked (method=%s)", request.method)
    try:
        s = PlayScraper(headless=True)
        recs = s.scrape_dashboard()
        enriched = s.enrich_with_details(recs)
        # optionally notify inside here; or return summary
        msg = s.format_summary(enriched, destination="slack")
        logging.info("Scrape finished, sending notifications (or returning summary)")
        return "Scrape executed", 200
    except Exception as e:
        logging.exception("Scrape run failed")
        return f"Error: {e}", 500

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))

