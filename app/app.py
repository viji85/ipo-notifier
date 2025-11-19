from flask import Flask, Response
from prometheus_client import Counter, generate_latest, CollectorRegistry, CONTENT_TYPE_LATEST

app = Flask(__name__)

# Prometheus metric name (counter)
run_scrape_counter = Counter(
    'ipo_run_scrape_requests_total',
    'Total number of /run-scrape requests',
    ['status']
)

@app.route('/run-scrape')
def run_scrape():
    # your existing work here...
    # increment counter - example showing status label
    run_scrape_counter.labels(status='200').inc()
    return "ok", 200

@app.route('/metrics')
def metrics():
    # default registry already contains our metrics
    data = generate_latest()
    return Response(data, mimetype=CONTENT_TYPE_LATEST)

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(__import__('os').environ.get('PORT', 8080)))

