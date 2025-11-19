# gcp_metrics.py (rate-limited + retry-safe)
import time
import logging
import os
import json
from typing import Optional

logger = logging.getLogger("ipo-notifier.gcp_metrics")

# minimal interval between writes for the same timeseries (seconds)
MIN_INTERVAL_SECONDS = int(os.environ.get("METRIC_MIN_INTERVAL_SECONDS", "60"))
# small retry policy for transient/retryable errors
MAX_RETRIES = int(os.environ.get("METRIC_MAX_RETRIES", "3"))
RETRY_BACKOFF = float(os.environ.get("METRIC_RETRY_BACKOFF", "1.5"))
# persistent timestamp file (survives restarts) - optional
TIMESTAMP_FILE = os.environ.get("METRIC_TIMESTAMP_FILE", "/tmp/ipo_metric_ts.json")

def _get_project_id():
    project = os.environ.get("GOOGLE_CLOUD_PROJECT")
    if project:
        return project
    try:
        import requests
        md = requests.get("http://metadata.google.internal/computeMetadata/v1/project/project-id",
                          headers={"Metadata-Flavor": "Google"}, timeout=1)
        if md.ok:
            return md.text
    except Exception:
        pass
    return None

def _load_last_ts() -> Optional[float]:
    try:
        if os.path.exists(TIMESTAMP_FILE):
            with open(TIMESTAMP_FILE, "r") as f:
                data = json.load(f)
                return float(data.get("last_write", 0))
    except Exception:
        logger.debug("Could not load timestamp file", exc_info=True)
    return None

def _save_last_ts(ts: float):
    try:
        with open(TIMESTAMP_FILE, "w") as f:
            json.dump({"last_write": ts}, f)
    except Exception:
        logger.debug("Could not save timestamp file", exc_info=True)

def write_ipo_scrape_metric(value: float) -> bool:
    """
    Write a single data point to custom.googleapis.com/ipo_scrape_success.
    Rate-limited to MIN_INTERVAL_SECONDS between writes. Retries on transient errors.
    Returns True if a write was attempted and succeeded, False otherwise.
    """
    try:
        project_id = _get_project_id()
        if not project_id:
            logger.debug("No GCP project id; skipping Cloud Monitoring metric write.")
            return False

        now = time.time()
        last_ts = _load_last_ts() or 0
        if now - last_ts < MIN_INTERVAL_SECONDS:
            logger.debug("Skipping metric write; last write %.1fs ago (< %ds)",
                         now - last_ts, MIN_INTERVAL_SECONDS)
            return False

        # Lazy-import to avoid import-time dependency problems
        from google.cloud import monitoring_v3
        client = monitoring_v3.MetricServiceClient()
        project_name = f"projects/{project_id}"

        series = monitoring_v3.TimeSeries()
        series.metric.type = "custom.googleapis.com/ipo_scrape_success"
        series.metric.labels["job"] = "scraper"
        series.resource.type = "global"

        seconds = int(now)
        nanos = int((now - seconds) * 10**9)
        point = monitoring_v3.Point({
            "interval": {"end_time": {"seconds": seconds, "nanos": nanos}},
            "value": {"double_value": float(value)},
        })
        series.points = [point]

        attempt = 0
        while attempt < MAX_RETRIES:
            try:
                client.create_time_series(name=project_name, time_series=[series])
                logger.debug("Wrote metric custom.googleapis.com/ipo_scrape_success=%s", value)
                # persist the write timestamp
                _save_last_ts(now)
                return True
            except Exception as exc:
                attempt += 1
                # detect sampling-period error text (server returns INVALID_ARGUMENT)
                msg = str(exc)
                if "written more frequently than the maximum sampling period" in msg:
                    # Respect server rule: back off a bit longer
                    sleep_time = max(RETRY_BACKOFF * attempt, MIN_INTERVAL_SECONDS)
                    logger.warning("Metric write rejected due to sampling period; backing off %.1fs (attempt %d)",
                                   sleep_time, attempt)
                    time.sleep(sleep_time)
                    continue
                # For other transient errors, exponential backoff
                logger.warning("Metric write failed (attempt %d): %s", attempt, exc)
                time.sleep(RETRY_BACKOFF ** attempt)
        logger.error("Failed to write metric after %d attempts", MAX_RETRIES)
        return False
    except Exception as e:
        logger.exception("Unexpected error while writing metric: %s", e)
        return False

