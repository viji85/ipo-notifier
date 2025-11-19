# secrets_loader.py
import os
import logging
from functools import lru_cache
from typing import Dict, Iterable

logger = logging.getLogger("ipo-notifier.secrets_loader")

def _env_fallback_map() -> Dict[str, str]:
    """
    Map secret names to env var names for local development fallback.
    Example: SLACK_WEBHOOK secret -> SLACK_WEBHOOK env var.
    """
    return {
        "SLACK_WEBHOOK": "SLACK_WEBHOOK",
        "TWILIO_SID": "TWILIO_SID",
        "TWILIO_TOKEN": "TWILIO_TOKEN",
        "TWILIO_WHATSAPP_FROM": "TWILIO_WHATSAPP_FROM",
        "TWILIO_WHATSAPP_TO": "TWILIO_WHATSAPP_TO",
    }

@lru_cache(maxsize=32)
def _get_secret_from_gcp(project: str, secret_id: str) -> str:
    """
    Returns secret payload (string). Uses google-cloud-secret-manager.
    Raises exceptions for caller to handle.
    """
    from google.cloud import secretmanager
    client = secretmanager.SecretManagerServiceClient()
    name = f"projects/{project}/secrets/{secret_id}/versions/latest"
    response = client.access_secret_version(request={"name": name})
    payload = response.payload.data.decode("UTF-8")
    return payload

def fetch_and_export_secrets(project: str, secret_names: Iterable[str] = None) -> Dict[str, str]:
    """
    Fetch secrets from Secret Manager and export into os.environ.
    Returns a dict of secret_name -> value for verification (but do NOT log values).
    - If a secret fails to be fetched, fallback to existing environment variable if present.
    - Does NOT print secret values to logs.
    """
    if secret_names is None:
        secret_names = list(_env_fallback_map().keys())

    fetched = {}
    for secret in secret_names:
        env_var = _env_fallback_map().get(secret, secret)
        val = None
        # Try to fetch from Secret Manager
        try:
            val = _get_secret_from_gcp(project, secret)
            # DO NOT log the value. Log only success/failure.
            logger.info("Fetched secret %s from Secret Manager", secret)
        except Exception as e:
            # fallback to env var if present
            val = os.environ.get(env_var)
            if val is not None:
                logger.warning("Could not fetch secret %s from Secret Manager: %s. Falling back to environment variable.", secret, str(e))
            else:
                logger.warning("Could not fetch secret %s from Secret Manager and no environment fallback present: %s", secret, str(e))
        if val is not None:
            # Export into process env so existing code continues to use os.environ
            os.environ[env_var] = val
            fetched[secret] = val
    return fetched

