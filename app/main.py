# main.py
import logging
import os
import time
from flask import Flask, jsonify, request
from scraper_playwright import PlayScraper
from notifier import send_to_all

# Optional: you already call start_metrics_server(9000)
# keep it if your metrics.py starts a Prometheus HTTP endpoint.
# from metrics import start_metrics_server
# start_metrics_server(9000)

# We'll also use prometheus_client here to register counters/histograms.
# If metrics.py already starts a server, this extra HTTP server might be redundant.
# In Cloud Run you only need one /metrics endpoint. If you prefer metrics.py to
# handle the HTTP server, remove the start_http_server(...) line below.
from prometheus_client import Counter, Histogram, start_http_server
from metrics import metrics_response, instrument, requests_total, request_latency

# --- Prometheus metrics ---
RUN_SCRAPE_COUNTER = Counter(
    "ipo_run_scrape_requests_total",
    "Total number of /run-scrape requests",
    ["method", "status"]  # labels: HTTP method and status (ok/error)
)
RUN_SCRAPE_DURATION = Histogram(
    "ipo_run_scrape_duration_seconds",
    "Duration of /run-scrape handler in seconds"
)

# Start a prometheus HTTP server on port 9000 (serves /metrics)
# If your existing metrics.start_metrics_server already does this, you can remove this line.

# ----------------------------------------------------------------
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ipo-notifier")

app = Flask("ipo-notifier")

# configure scraper
HEADLESS = os.environ.get("PLAYWRIGHT_HEADLESS", "true").lower() != "false"
scraper = PlayScraper(headless=HEADLESS)

# remove start_http_server(9000)


@app.route("/metrics")
def metrics():
    return metrics_response()

@app.route("/", methods=["GET"])
def index():
    return "IPO Notifier - OK"

@app.route("/run-scrape", methods=["POST", "GET"])
def run_scrape():
    method = request.method
    start = time.time()
    status_label = "error"
    with RUN_SCRAPE_DURATION.time():
        try:
            logger.info("Starting scrape run...")
            recs = scraper.scrape_dashboard()
            enriched = scraper.enrich_with_details(recs, parallel=1)

            # save CSV snapshot for debug (non-blocking if it fails)
            try:
                df = scraper.to_dataframe(enriched)
                csv_path = "/tmp/ipo_latest.csv"
                df.to_csv(csv_path, index=False)
                logger.info("Saved enriched IPO data to %s", csv_path)
            except Exception as e:
                logger.debug("Dataframe save failed: %s", e)

            # prepare messages in emoji style
            slack_msg = scraper.format_summary(enriched, destination="slack")
            whatsapp_msg = slack_msg  # reuse same body for now (text)

            results = send_to_all(slack_msg=slack_msg, whatsapp_msg=whatsapp_msg)

            status_label = "ok"
            return jsonify({"status":"ok","ipos_found":len(enriched),"notifications":results})
        except Exception as e:
            logger.exception("Scrape run failed")
            # status_label stays "error"
            return jsonify({"status":"error","reason": str(e)}), 500
        finally:
            # increment Prometheus counter with the final status
            RUN_SCRAPE_COUNTER.labels(method=method, status=status_label).inc()
            request_latency.observe(time.time() - start)
            requests_total.inc()

if __name__ == "__main__":
    # Cloud Run uses PORT env var; default 8080 locally
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)

