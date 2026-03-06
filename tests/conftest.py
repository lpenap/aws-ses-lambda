"""Shared pytest fixtures."""

import json
import pytest


@pytest.fixture
def base_config():
    return {
        "email_bucket": "test-bucket",
        "email_key_prefix": "email/",
        "forward_mapping": {
            "luis@example.com": ["luis@gmail.com"],
            "@example.com": ["domain@gmail.com"],
            "info": ["info@gmail.com"],
            "@": ["catchall@gmail.com"],
        },
        "from_email": "noreply@example.com",
        "subject_prefix": "",
        "allow_plus_sign": False,
    }


@pytest.fixture
def ses_event():
    """Minimal valid SES Lambda event."""
    return {
        "Records": [
            {
                "eventSource": "aws:ses",
                "eventVersion": "1.0",
                "ses": {
                    "mail": {
                        "messageId": "abc123",
                        "source": "sender@external.com",
                        "commonHeaders": {
                            "from": ["Sender Name <sender@external.com>"],
                            "subject": "Test Subject",
                        },
                    },
                    "receipt": {
                        "recipients": ["luis@example.com"],
                    },
                },
            }
        ]
    }


@pytest.fixture
def raw_email_bytes():
    return (
        b"From: Sender Name <sender@external.com>\r\n"
        b"To: luis@example.com\r\n"
        b"Subject: Hello\r\n"
        b"Message-ID: <msgid@external.com>\r\n"
        b"DKIM-Signature: v=1; ...\r\n"
        b"Return-Path: <bounce@external.com>\r\n"
        b"Sender: sender@external.com\r\n"
        b"\r\n"
        b"Body text here.\r\n"
    )
