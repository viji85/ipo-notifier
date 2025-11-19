# storage.py
import logging
import json
from typing import List, Dict

logger = logging.getLogger("ipo-notifier.storage")

class Storage:
    """
    Minimal storage wrapper. For local dev this stores last result in a local JSON file.
    In GCP, replace with Firestore client (google-cloud-firestore).
    """
    def __init__(self, cfg, filename="last_ipos.json"):
        self.filename = filename

    def load_last(self):
        try:
            with open(self.filename, "r") as f:
                return json.load(f)
        except Exception:
            return []

    def save_and_detect_changes(self, ipos: List[Dict]):
        """
        Save new data and return list of items considered "changed" vs last snapshot.
        For demo: changes = ipos (always) unless identical by company+open_date.
        """
        last = self.load_last()
        last_keys = {(i.get("company"), i.get("open_date")) for i in last}
        changes = []
        for ipo in ipos:
            key = (ipo.get("company"), ipo.get("open_date"))
            if key not in last_keys:
                changes.append(ipo)
        # save current snapshot
        try:
            with open(self.filename, "w") as f:
                json.dump(ipos, f, indent=2)
        except Exception:
            logger.exception("Failed to save snapshot")
        return changes

