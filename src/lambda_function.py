"""AWS SES Email Forwarder — Python 3.12

Architecture: SES → S3 (stores raw email) → Lambda (this) → SES (forward)

Environment variables:
  EMAIL_BUCKET    (required) S3 bucket where SES stores raw emails
  EMAIL_KEY_PREFIX           S3 key prefix, e.g. "email/"  (default: "")
  FORWARD_MAPPING (required) JSON mapping, e.g. '{"addr@ex.com": ["dest@gmail.com"]}'
  FROM_EMAIL                 Verified SES sender address (default: original recipient)
  SUBJECT_PREFIX             String prepended to Subject  (default: "")
  ALLOW_PLUS_SIGN            "true" to strip +tag before lookup (default: "false")
"""

import json
import logging
import os
from email import message_from_bytes
from email.generator import BytesGenerator
from email.utils import formataddr, parseaddr
from io import BytesIO

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config() -> dict:
    """Read configuration from environment variables.

    Raises KeyError if a required variable is missing.
    """
    return {
        "email_bucket": os.environ["EMAIL_BUCKET"],
        "email_key_prefix": os.environ.get("EMAIL_KEY_PREFIX", ""),
        "forward_mapping": json.loads(os.environ["FORWARD_MAPPING"]),
        "from_email": os.environ.get("FROM_EMAIL", ""),
        "subject_prefix": os.environ.get("SUBJECT_PREFIX", ""),
        "allow_plus_sign": os.environ.get("ALLOW_PLUS_SIGN", "false").lower() == "true",
    }


# ---------------------------------------------------------------------------
# Pipeline steps
# ---------------------------------------------------------------------------

def parse_event(event: dict) -> tuple[dict, list[str]]:
    """Extract mail metadata and recipients from an SES Lambda event.

    Returns (mail, recipients).
    Raises ValueError for unexpected event shapes.
    """
    records = event.get("Records", [])
    if len(records) != 1:
        raise ValueError(f"Expected exactly 1 SES record, got {len(records)}")

    record = records[0]
    if record.get("eventSource") != "aws:ses":
        raise ValueError(f"Unexpected eventSource: {record.get('eventSource')}")
    if record.get("eventVersion") != "1.0":
        raise ValueError(f"Unexpected eventVersion: {record.get('eventVersion')}")

    mail = record["ses"]["mail"]
    recipients = record["ses"]["receipt"]["recipients"]
    return mail, recipients


def transform_recipients(
    recipients: list[str], config: dict
) -> tuple[list[str], str | None]:
    """Map original SES recipients to forwarding destinations.

    Lookup precedence for each recipient:
      1. Exact email match
      2. Domain match  (@domain.com)
      3. User match    (user, no domain)
      4. Catch-all     (@)

    Returns (new_recipients, original_recipient).
    Returns ([], None) when no mapping is found.
    """
    mapping = config["forward_mapping"]
    new_recipients: list[str] = []
    original_recipient: str | None = None

    for addr in recipients:
        key = addr.lower()
        if config["allow_plus_sign"]:
            local, _, domain = key.partition("@")
            local = local.split("+")[0]
            key = f"{local}@{domain}" if domain else local

        if key in mapping:
            new_recipients.extend(mapping[key])
            original_recipient = addr
            continue

        pos = key.rfind("@")
        if pos == -1:
            user, domain_part = key, ""
        else:
            domain_part = key[pos:]   # includes "@"
            user = key[:pos]

        if domain_part and domain_part in mapping:
            new_recipients.extend(mapping[domain_part])
            original_recipient = addr
        elif user and user in mapping:
            new_recipients.extend(mapping[user])
            original_recipient = addr
        elif "@" in mapping:
            new_recipients.extend(mapping["@"])
            original_recipient = addr

    if not new_recipients:
        logger.info("No forward mapping found for: %s", ", ".join(recipients))

    return new_recipients, original_recipient


def fetch_message(message_id: str, config: dict) -> bytes:
    """Download raw email bytes from S3."""
    bucket = config["email_bucket"]
    key = config["email_key_prefix"] + message_id
    logger.info("Fetching s3://%s/%s", bucket, key)
    s3 = boto3.client("s3")
    response = s3.get_object(Bucket=bucket, Key=key)
    return response["Body"].read()


def process_message(
    raw_email: bytes, original_recipient: str, config: dict
) -> bytes:
    """Rewrite email headers for forwarding.

    - Adds Reply-To from From (if absent)
    - Replaces From with verified sender, preserving display name
    - Adds subject prefix (if configured)
    - Removes Return-Path, Sender, Message-ID, DKIM-Signature
    """
    msg = message_from_bytes(raw_email)

    # Add Reply-To if absent
    if "Reply-To" not in msg:
        from_header = msg.get("From", "")
        if from_header:
            msg["Reply-To"] = from_header
            logger.info("Added Reply-To: %s", from_header)

    # Replace From, preserving display name
    from_header = msg.get("From", "")
    display_name, _ = parseaddr(from_header)
    sender = config["from_email"] if config["from_email"] else original_recipient
    del msg["From"]
    msg["From"] = formataddr((display_name, sender))

    # Subject prefix
    if config["subject_prefix"]:
        subject = msg.get("Subject", "")
        del msg["Subject"]
        msg["Subject"] = config["subject_prefix"] + subject

    # Remove headers that break re-sending or cause SES errors
    for header in ("Return-Path", "Sender", "Message-ID", "DKIM-Signature"):
        del msg[header]  # del removes all occurrences; no-op if absent

    buf = BytesIO()
    gen = BytesGenerator(buf, mangle_from_=False)
    gen.flatten(msg)
    return buf.getvalue()


def send_message(
    raw_email: bytes, recipients: list[str], original_recipient: str
) -> dict:
    """Send the rewritten email via SES sendRawEmail."""
    logger.info("Forwarding to: %s", ", ".join(recipients))
    ses = boto3.client("ses")
    return ses.send_raw_email(
        Source=original_recipient,
        Destinations=recipients,
        RawMessage={"Data": raw_email},
    )


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

def lambda_handler(event: dict, context) -> dict:
    config = load_config()

    mail, recipients = parse_event(event)
    new_recipients, original_recipient = transform_recipients(recipients, config)

    if not new_recipients:
        return {"status": "no_mapping"}

    raw_email = fetch_message(mail["messageId"], config)
    processed = process_message(raw_email, original_recipient, config)
    send_message(processed, new_recipients, original_recipient)

    logger.info("Successfully forwarded to: %s", ", ".join(new_recipients))
    return {"status": "success", "forwarded_to": new_recipients}
