#!/bin/bash
# Activate virtual environment and run the scraper

cd /home/smile_viji/src/app || exit 1
source .venv/bin/activate
echo "[$(date)] Starting IPO scraper" >> /home/smile_viji/src/app/scraper.log
python main.py >> /home/smile_viji/src/app/scraper.log 2>&1
echo "[$(date)] IPO scraper completed" >> /home/smile_viji/src/app/scraper.log

