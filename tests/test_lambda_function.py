"""Unit tests for lambda_function — all AWS calls are mocked."""

import json
from email import message_from_bytes
from unittest.mock import MagicMock, patch

import pytest

from src.lambda_function import (
    fetch_message,
    lambda_handler,
    parse_event,
    process_message,
    send_message,
    transform_recipients,
)


# ---------------------------------------------------------------------------
# parse_event
# ---------------------------------------------------------------------------

class TestParseEvent:
    def test_valid_event(self, ses_event):
        mail, recipients = parse_event(ses_event)
        assert mail["messageId"] == "abc123"
        assert recipients == ["luis@example.com"]

    def test_wrong_event_source(self, ses_event):
        ses_event["Records"][0]["eventSource"] = "aws:s3"
        with pytest.raises(ValueError, match="eventSource"):
            parse_event(ses_event)

    def test_wrong_event_version(self, ses_event):
        ses_event["Records"][0]["eventVersion"] = "2.0"
        with pytest.raises(ValueError, match="eventVersion"):
            parse_event(ses_event)

    def test_multiple_records(self, ses_event):
        ses_event["Records"].append(ses_event["Records"][0])
        with pytest.raises(ValueError, match="1 SES record"):
            parse_event(ses_event)

    def test_no_records(self):
        with pytest.raises(ValueError, match="1 SES record"):
            parse_event({"Records": []})


# ---------------------------------------------------------------------------
# transform_recipients
# ---------------------------------------------------------------------------

class TestTransformRecipients:
    def test_exact_match(self, base_config):
        new_r, orig = transform_recipients(["luis@example.com"], base_config)
        assert new_r == ["luis@gmail.com"]
        assert orig == "luis@example.com"

    def test_domain_match(self, base_config):
        new_r, orig = transform_recipients(["other@example.com"], base_config)
        assert new_r == ["domain@gmail.com"]
        assert orig == "other@example.com"

    def test_user_match(self, base_config):
        # Remove domain entry so it falls through to user match
        cfg = {**base_config, "forward_mapping": {"info": ["info@gmail.com"]}}
        new_r, orig = transform_recipients(["info@anywhere.com"], cfg)
        assert new_r == ["info@gmail.com"]

    def test_catchall(self, base_config):
        cfg = {**base_config, "forward_mapping": {"@": ["catchall@gmail.com"]}}
        new_r, orig = transform_recipients(["unknown@example.com"], cfg)
        assert new_r == ["catchall@gmail.com"]

    def test_plus_sign_stripped_when_enabled(self, base_config):
        cfg = {**base_config, "allow_plus_sign": True}
        new_r, orig = transform_recipients(["luis+tag@example.com"], cfg)
        assert new_r == ["luis@gmail.com"]

    def test_plus_sign_not_stripped_when_disabled(self, base_config):
        # "luis+tag@example.com" does not match exact "luis@example.com"
        # falls through to domain match
        new_r, orig = transform_recipients(["luis+tag@example.com"], base_config)
        assert new_r == ["domain@gmail.com"]

    def test_no_match_returns_empty(self, base_config):
        cfg = {**base_config, "forward_mapping": {}}
        new_r, orig = transform_recipients(["nobody@elsewhere.com"], cfg)
        assert new_r == []
        assert orig is None


# ---------------------------------------------------------------------------
# process_message
# ---------------------------------------------------------------------------

class TestProcessMessage:
    def test_from_replaced_with_verified_sender(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert "noreply@example.com" in msg["From"]

    def test_display_name_preserved(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert "Sender Name" in msg["From"]

    def test_from_falls_back_to_original_recipient(self, raw_email_bytes, base_config):
        cfg = {**base_config, "from_email": ""}
        result = process_message(raw_email_bytes, "luis@example.com", cfg)
        msg = message_from_bytes(result)
        assert "luis@example.com" in msg["From"]

    def test_reply_to_added(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert msg["Reply-To"] is not None

    def test_reply_to_not_duplicated(self, base_config):
        raw = (
            b"From: Sender <sender@external.com>\r\n"
            b"Reply-To: custom-reply@external.com\r\n"
            b"\r\n"
            b"body\r\n"
        )
        result = process_message(raw, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert msg["Reply-To"] == "custom-reply@external.com"

    def test_dkim_removed(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert msg["DKIM-Signature"] is None

    def test_return_path_removed(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert msg["Return-Path"] is None

    def test_sender_removed(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert msg["Sender"] is None

    def test_message_id_removed(self, raw_email_bytes, base_config):
        result = process_message(raw_email_bytes, "luis@example.com", base_config)
        msg = message_from_bytes(result)
        assert msg["Message-ID"] is None

    def test_subject_prefix(self, raw_email_bytes, base_config):
        cfg = {**base_config, "subject_prefix": "[FWD] "}
        result = process_message(raw_email_bytes, "luis@example.com", cfg)
        msg = message_from_bytes(result)
        assert msg["Subject"].startswith("[FWD] ")


# ---------------------------------------------------------------------------
# lambda_handler (integration, mocked boto3)
# ---------------------------------------------------------------------------

class TestLambdaHandler:
    def _env(self, mapping=None, **overrides):
        defaults = {
            "EMAIL_BUCKET": "test-bucket",
            "EMAIL_KEY_PREFIX": "email/",
            "FORWARD_MAPPING": json.dumps(
                mapping or {"luis@example.com": ["luis@gmail.com"]}
            ),
            "FROM_EMAIL": "noreply@example.com",
        }
        defaults.update(overrides)
        return defaults

    def test_success_path(self, ses_event, raw_email_bytes, monkeypatch):
        monkeypatch.setenv("EMAIL_BUCKET", "test-bucket")
        monkeypatch.setenv("EMAIL_KEY_PREFIX", "email/")
        monkeypatch.setenv(
            "FORWARD_MAPPING",
            json.dumps({"luis@example.com": ["luis@gmail.com"]}),
        )
        monkeypatch.setenv("FROM_EMAIL", "noreply@example.com")

        mock_s3 = MagicMock()
        mock_s3.get_object.return_value = {"Body": MagicMock(read=lambda: raw_email_bytes)}
        mock_ses = MagicMock()
        mock_ses.send_raw_email.return_value = {"MessageId": "sent123"}

        def fake_client(service, **_):
            return mock_s3 if service == "s3" else mock_ses

        with patch("src.lambda_function.boto3.client", side_effect=fake_client):
            result = lambda_handler(ses_event, None)

        assert result["status"] == "success"
        assert "luis@gmail.com" in result["forwarded_to"]
        mock_ses.send_raw_email.assert_called_once()

    def test_no_mapping_returns_early(self, ses_event, monkeypatch):
        monkeypatch.setenv("EMAIL_BUCKET", "test-bucket")
        monkeypatch.setenv("FORWARD_MAPPING", json.dumps({}))

        with patch("src.lambda_function.boto3.client") as mock_client:
            result = lambda_handler(ses_event, None)

        assert result == {"status": "no_mapping"}
        mock_client.assert_not_called()
