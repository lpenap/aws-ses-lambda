# AGENTS.md — Instructions for AI Agents

## Project overview

Python 3.12 AWS Lambda that forwards inbound emails received by SES to configured destinations.

**Architecture:** SES → S3 (stores raw email) → Lambda → SES (forward)

## Key files

| File | Purpose |
|---|---|
| `src/lambda_function.py` | Lambda handler |
| `tests/test_lambda_function.py` | 24 unit tests, all mocked |
| `tests/conftest.py` | Shared pytest fixtures |
| `template.yaml` | AWS SAM template (python3.12) |
| `samconfig.toml` | SAM deploy config (gitignored, has real values) |
| `samconfig.toml.example` | Safe template to commit |
| `requirements-dev.txt` | pytest, boto3 for local dev |

## Running tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest tests/ -v
```

Always run tests after modifying `src/lambda_function.py`.

## Deployed Lambda

- **Function name:** `ses-email-forwarder`
- **Region:** `us-east-1`
- **Runtime:** python3.12
- **S3 bucket:** `ses-forwarding-unified-mailbox`
- **Key prefix:** `email/`

## Environment variables

| Variable | Required | Description |
|---|---|---|
| `EMAIL_BUCKET` | yes | S3 bucket where SES stores raw emails |
| `EMAIL_KEY_PREFIX` | no | S3 key prefix (e.g. `email/`) |
| `FORWARD_MAPPING` | yes | JSON mapping of recipient → destination(s) |
| `FROM_EMAIL` | no | Verified SES sender; falls back to original recipient |
| `SUBJECT_PREFIX` | no | String prepended to Subject header |
| `ALLOW_PLUS_SIGN` | no | Strip `+tag` before mapping lookup (`true`/`false`) |

## Updating FORWARD_MAPPING

**Do not use the AWS CLI shorthand syntax** — it breaks on JSON values containing `{` and `"`.

Instead, write the full environment to a temporary `env.json` file and pass it via `file://`:

### 1. Create env.json

```json
{
  "Variables": {
    "EMAIL_BUCKET": "ses-forwarding-unified-mailbox",
    "EMAIL_KEY_PREFIX": "email/",
    "FORWARD_MAPPING": "{\"user@domain.com\":[\"dest@gmail.com\"],\"other@domain.com\":[\"other@gmail.com\"]}",
    "FROM_EMAIL": "noreply@yourdomain.com"
  }
}
```

Inside the TOML/JSON string, all JSON double-quotes in `FORWARD_MAPPING` must be escaped as `\"`.

### 2. Apply it

```bash
aws lambda update-function-configuration \
  --function-name ses-email-forwarder \
  --environment file://env.json
```

### 3. Delete env.json

```bash
rm env.json
```

`env.json` is not gitignored — delete it immediately after use so credentials/mappings are not accidentally committed.

### 4. Keep samconfig.toml in sync

Update the `ForwardMapping` entry in `samconfig.toml` to match, using the same `\"` escaping:

```toml
"ForwardMapping={\"user@domain.com\":[\"dest@gmail.com\"],\"other@domain.com\":[\"other@gmail.com\"]}",
```

## Deploying code changes

```bash
sam build && sam deploy
```

SAM will error with "No changes to deploy" if only `samconfig.toml` changed (no template or code diff). In that case, use the `env.json` workaround above to update environment variables directly.

## FORWARD_MAPPING lookup precedence

For each inbound recipient, the mapping is checked in this order:

1. Exact match — `"user@domain.com"`
2. Domain match — `"@domain.com"`
3. User match — `"user"` (any domain)
4. Catch-all — `"@"`
