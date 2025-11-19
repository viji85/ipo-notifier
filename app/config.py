# config.py (safe replacement)
import os
import logging
from dataclasses import dataclass

logger = logging.getLogger("ipo-notifier.config")

@dataclass
class Config:
    # HTTP / Scraper
    http_timeout: int
    user_agent: str
    # Notifications (may be empty strings in dev)
    slack_webhook: str
    twilio_sid: str
    twilio_token: str
    twilio_from: str
    twilio_to: str
    # retries
    retry_attempts: int
    retry_backoff: int
    # misc
    log_level: int
    storage_enabled: bool

def _get_secret_from_gcp(name: str) -> str:
    """
    Try to read a secret from GCP Secret Manager.
    Returns empty string on any failure (so local dev with env vars still works).
    """
    try:
        # import here so local dev without google libs won't fail on import time
        from google.cloud import secretmanager
        client = secretmanager.SecretManagerServiceClient()
        project_id = os.environ.get("GOOGLE_CLOUD_PROJECT")
        if not project_id:
            # try to read project id from metadata server (only on GCE)
            try:
                import requests
                md = requests.get(
                    "http://metadata.google.internal/computeMetadata/v1/project/project-id",
                    headers={"Metadata-Flavor": "Google"},
                    timeout=1
                )
                if md.ok:
                    project_id = md.text
            except Exception:
                project_id = None
        if not project_id:
            return ""
        name_path = f"projects/{project_id}/secrets/{name}/versions/latest"
        resp = client.access_secret_version(request={"name": name_path})
        return resp.payload.data.decode("utf-8")
    except Exception:
        # fail silently and let env var fallback work
        logger.debug("Secret Manager read failed for %s", name, exc_info=True)
        return ""

def get_config() -> Config:
    """
    Load config. Prefer environment variables for local testing; fall back to
    Secret Manager for production (VM) if needed.
    """
    http_timeout = int(os.environ.get("HTTP_TIMEOUT", "15"))
    user_agent = os.environ.get("USER_AGENT", "ipo-notifier-bot/1.0")

    # Prefer env vars (convenient for local dev). If not set, try Secret Manager.
    slack_webhook = os.environ.get("SLACK_WEBHOOK") or _get_secret_from_gcp("SLACK_WEBHOOK") or ""
    twilio_sid = os.environ.get("TWILIO_SID") or _get_secret_from_gcp("TWILIO_SID") or ""
    twilio_token = os.environ.get("TWILIO_TOKEN") or _get_secret_from_gcp("TWILIO_TOKEN") or ""
    twilio_from = os.environ.get("TWILIO_FROM") or _get_secret_from_gcp("TWILIO_FROM") or ""
    twilio_to = os.environ.get("TWILIO_TO") or _get_secret_from_gcp("TWILIO_TO") or ""

    retry_attempts = int(os.environ.get("RETRY_ATTEMPTS", "3"))
    retry_backoff = int(os.environ.get("RETRY_BACKOFF", "2"))
    log_level = int(os.environ.get("LOG_LEVEL", "20"))  # INFO
    storage_enabled = os.environ.get("STORAGE_ENABLED", "false").lower() == "true"

    cfg = Config(
        http_timeout=http_timeout,
        user_agent=user_agent,
        slack_webhook=slack_webhook,
        twilio_sid=twilio_sid,
        twilio_token=twilio_token,
        twilio_from=twilio_from,
        twilio_to=twilio_to,
        retry_attempts=retry_attempts,
        retry_backoff=retry_backoff,
        log_level=log_level,
        storage_enabled=storage_enabled
    )
    logger.debug("Loaded config: %s", cfg)
    return cfg

