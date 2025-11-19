# metrics.py
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
import time
from flask import Response


# keep same metric names you already used
requests_total = Counter('ipo_requests_total', 'Total requests processed')
request_latency = Histogram('ipo_request_latency_seconds', 'Request latency seconds')

def instrument(func):
    # decorator to measure latency and increment count
    def wrapper(*args, **kwargs):
        start = time.time()
        try:
            return func(*args, **kwargs)
        finally:
            request_latency.observe(time.time() - start)
            requests_total.inc()
    # preserve function name / metadata if you care (optional)
    wrapper.__name__ = getattr(func, "__name__", "wrapped")
    return wrapper

def metrics_response():
    """
    Return (body, mimetype) for the /metrics endpoint.
    Call this from your Flask route.
    """
    data = generate_latest()
    return Response(data, mimetype=CONTENT_TYPE_LATEST)

