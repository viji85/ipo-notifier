# notifier.py
import os
import logging
import json
import requests
import time
from typing import List, Dict, Any

logger = logging.getLogger("ipo-notifier.notifier")
logger.setLevel(logging.INFO)

# Try Secret Manager client (optional)
try:
    from google.cloud import secretmanager
    _SM_CLIENT = secretmanager.SecretManagerServiceClient()
except Exception:
    _SM_CLIENT = None

# ---------- configuration ----------
WHATSAPP_CHAR_LIMIT = 1500  # safe cutoff under Twilio 1600 char limit (used for chunking)
SLEEP_BETWEEN_CHUNKS = 0.5  # seconds between chunk sends

# ---------- secret access helper ----------
def _access_secret(secret_name: str):
    """
    Try to access secret from environment first, then Secret Manager if available.
    Returns str or None.
    """
    # check environment
    v = os.environ.get(secret_name)
    if v:
        return v
    # try secret manager
    if _SM_CLIENT:
        try:
            project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCLOUD_PROJECT")
            if not project:
                # try gcloud config value (best-effort)
                try:
                    import subprocess
                    project = subprocess.check_output(["gcloud", "config", "get-value", "project"]).decode().strip()
                except Exception:
                    project = None
            if project:
                name = f"projects/{project}/secrets/{secret_name}/versions/latest"
                resp = _SM_CLIENT.access_secret_version(name=name)
                payload = resp.payload.data.decode("utf-8")
                return payload
        except Exception as e:
            logger.debug("Secret Manager access failed for %s: %s", secret_name, e)
    return None

# ---------- Slack (unchanged) ----------
def send_slack_message(webhook: str, text: str) -> dict:
    if not webhook:
        return {"ok": False, "error": "missing_slack_webhook"}
    try:
        headers = {"Content-Type": "application/json"}
        payload = {"text": text}
        r = requests.post(webhook, headers=headers, json=payload, timeout=10)
        if r.status_code == 200:
            logger.info("Slack message sent")
            return {"ok": True, "status_code": r.status_code}
        else:
            logger.error("Slack send failed: %s %s", r.status_code, r.text)
            return {"ok": False, "status_code": r.status_code, "body": r.text}
    except Exception as e:
        logger.exception("Slack send exception")
        return {"ok": False, "error": str(e)}

# ---------------- WhatsApp (Twilio) helpers ----------------
def _ensure_whatsapp_prefix(number: str) -> str:
    if not number:
        return number
    number = number.strip()
    if number.lower().startswith("whatsapp:"):
        return number
    return f"whatsapp:{number}"

def _chunk_message(text: str, limit: int = WHATSAPP_CHAR_LIMIT) -> List[str]:
    """
    Split `text` into chunks <= limit characters, breaking on whitespace where possible.
    Keeps words intact and avoids super-short trailing chunks.
    """
    if not text:
        return []
    text = text.strip()
    if len(text) <= limit:
        return [text]

    parts: List[str] = []
    start = 0
    n = len(text)

    while start < n:
        # If the remaining text is short enough, append it
        if n - start <= limit:
            parts.append(text[start:].strip())
            break

        end = start + limit
        if end >= n:
            parts.append(text[start:].strip())
            break

        # If char at end is space, easy cut
        if text[end].isspace():
            parts.append(text[start:end].strip())
            start = end + 1
            continue

        # Otherwise, backtrack to the last whitespace within the window
        back = text.rfind(" ", start, end)
        if back > start:
            parts.append(text[start:back].strip())
            start = back + 1
            continue

        # If no whitespace found (very long token), hard split at limit
        parts.append(text[start:end].strip())
        start = end

    # cleanup: avoid tiny last chunk — if last chunk is very short, merge with previous
    if len(parts) >= 2 and len(parts[-1]) < max(80, limit // 10):
        parts[-2] = parts[-2] + "\n\n" + parts[-1]
        parts.pop()

    return parts

def _send_single_twilio_message(sid: str, token: str, from_no: str, to_no: str, body: str, timeout: int = 12) -> Dict[str, Any]:
    """
    Low-level single request to Twilio Messages endpoint using requests.
    Returns dict with status and body/text.
    """
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    data = {
        "From": from_no,
        "To": to_no,
        "Body": body
    }
    try:
        r = requests.post(url, data=data, auth=(sid, token), timeout=timeout)
        if r.status_code in (200, 201):
            try:
                j = r.json()
            except Exception:
                j = {"text": r.text}
            return {"ok": True, "status_code": r.status_code, "body": j}
        else:
            return {"ok": False, "status_code": r.status_code, "body": r.text}
    except Exception as e:
        logger.exception("Twilio send exception")
        return {"ok": False, "error": str(e)}

def _send_chunked_flow_or_return(sid: str, token: str, from_field: str, to_field: str, body: str, limit: int) -> Dict[str, Any]:
    """
    Attempt to send message by chunking. Returns aggregated results dict.
    """
    chunks = _chunk_message(body or "", limit=limit)
    if not chunks:
        return {"ok": False, "error": "empty_message"}
    results: Dict[str, Any] = {"ok": True, "parts": []}
    for idx, chunk in enumerate(chunks, start=1):
        logger.info("WhatsApp: sending chunk %d/%d (len=%d)", idx, len(chunks), len(chunk))
        part_res = _send_single_twilio_message(sid, token, from_field, to_field, chunk)
        entry = {"index": idx, "ok": part_res.get("ok", False)}
        if part_res.get("ok"):
            entry["status_code"] = part_res.get("status_code")
            entry["body"] = part_res.get("body")
            logger.info("WhatsApp chunk %d sent: status=%s", idx, part_res.get("status_code"))
        else:
            entry["status_code"] = part_res.get("status_code")
            entry["error"] = part_res.get("body") or part_res.get("error")
            logger.error("WhatsApp chunk %d failed: %s", idx, entry.get("error"))
            results["ok"] = False
        results["parts"].append(entry)

        if idx < len(chunks):
            time.sleep(SLEEP_BETWEEN_CHUNKS)
    results["overall_ok"] = all(p.get("ok") for p in results["parts"])
    return results

def send_whatsapp_twilio(tw_sid: str, tw_token: str, tw_from: str, tw_to: str, body: str,
                         max_length: int = WHATSAPP_CHAR_LIMIT) -> dict:
    """
    Simplified WhatsApp sender: send separate WhatsApp message for each IPO block.
    We treat 'blocks' as paragraphs separated by one or more blank lines.
    For each block:
      - if block length <= max_length: send single message
      - else: chunk the block and send multiple messages (with short sleep)
    Returns aggregated results across all blocks.
    """
    if not (tw_sid and tw_token and tw_from and tw_to):
        return {"ok": False, "error": "twilio_config_missing"}

    from_field = _ensure_whatsapp_prefix(tw_from)
    to_field = _ensure_whatsapp_prefix(tw_to)

    if not body or not body.strip():
        return {"ok": False, "error": "empty_message"}

    # Split into blocks by blank lines (one or more)
    blocks = [b.strip() for b in [blk for blk in body.split("\n\n") if blk.strip()]]

    if not blocks:
        return {"ok": False, "error": "no_blocks_extracted"}

    overall_results = {"ok": True, "blocks": []}

    for idx, blk in enumerate(blocks, start=1):
        logger.info("WhatsApp: sending block %d/%d (len=%d)", idx, len(blocks), len(blk))
        block_res = {"block_index": idx, "ok": None, "parts": []}

        # If block small enough, try single send
        if len(blk) <= max_length:
            res = _send_single_twilio_message(tw_sid, tw_token, from_field, to_field, blk)
            if res.get("ok"):
                block_res["ok"] = True
                block_res["parts"].append({"index": 1, "ok": True, "status_code": res.get("status_code")})
            else:
                # single send failed, try chunking fallback for this block
                logger.warning("WhatsApp block single send failed; attempting chunking for block %d: %s", idx, res.get("body"))
                chunked = _send_chunked_flow_or_return(tw_sid, tw_token, from_field, to_field, blk, limit=max_length)
                block_res["parts"] = chunked.get("parts", [])
                block_res["ok"] = chunked.get("overall_ok", False)
        else:
            # chunk the block and send parts
            chunked = _send_chunked_flow_or_return(tw_sid, tw_token, from_field, to_field, blk, limit=max_length)
            block_res["parts"] = chunked.get("parts", [])
            block_res["ok"] = chunked.get("overall_ok", False)

        if not block_res["ok"]:
            overall_results["ok"] = False
        overall_results["blocks"].append(block_res)

        # small pause between blocks to avoid rate limits
        time.sleep(0.3)

    overall_results["overall_ok"] = all(b.get("ok") for b in overall_results["blocks"])
    return overall_results

# ---------- send both ----------
def send_to_all(slack_msg: str=None, whatsapp_msg: str=None) -> dict:
    """
    Send slack_msg to Slack (webhook) and whatsapp_msg to Twilio WhatsApp.
    Will attempt to read credentials (env -> Secret Manager).
    For WhatsApp, the message will be split into separate messages per IPO block.
    """
    results = {"slack": None, "whatsapp": None}

    # Slack
    slack_webhook = _access_secret("SLACK_WEBHOOK")
    if slack_msg:
        res = send_slack_message(slack_webhook, slack_msg)
        results["slack"] = res
    else:
        results["slack"] = {"ok": False, "error": "no_message"}

    # WhatsApp via Twilio
    tw_sid = _access_secret("TWILIO_SID")
    tw_token = _access_secret("TWILIO_TOKEN")
    tw_from = _access_secret("TWILIO_WHATSAPP_FROM")
    tw_to = _access_secret("TWILIO_WHATSAPP_TO")

    if whatsapp_msg:
        try:
            res2 = send_whatsapp_twilio(tw_sid, tw_token, tw_from, tw_to, whatsapp_msg)
            results["whatsapp"] = res2
        except Exception as e:
            logger.exception("WhatsApp send failed")
            results["whatsapp"] = {"ok": False, "error": str(e)}
    else:
        results["whatsapp"] = {"ok": False, "error": "no_message"}

    logger.info("Notification results: %s", results)
    return results

# If run as script for quick test (not used in Cloud Run)
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # quick dry-run print (no real secrets)
    slack = send_slack_message("https://example.com", "test")
    print("slack:", slack)
    # can't test Twilio without credentials
