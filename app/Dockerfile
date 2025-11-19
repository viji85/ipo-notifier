# Use official Python slim image
FROM python:3.11-slim

# Install apt deps required for Playwright browsers + common libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget ca-certificates gnupg2 curl git build-essential \
    libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libatspi2.0-0 \
    libxcomposite1 libxdamage1 libxext6 libxfixes3 libxrandr2 libgbm1 \
    libxkbcommon0 libasound2 libpangocairo-1.0-0 libcups2 libdrm2 \
    fonts-liberation fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

# Create app directory
WORKDIR /app

# Copy requirements early for caching
COPY requirements.txt /app/requirements.txt

# Install Python deps
RUN pip install --upgrade pip setuptools wheel
RUN pip install -r /app/requirements.txt

# Install Playwright browsers and deps
# 'playwright install-deps' may not be available on all images; playwright CLI supports install
RUN python -m playwright install --with-deps

# Copy application
COPY . /app

# Expose port
EXPOSE 8080

# Run Gunicorn (same as your local run)
CMD ["gunicorn", "main:app", "-b", "0.0.0.0:8080", "--workers", "1", "--threads", "4"]

