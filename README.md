# Amazon SES Email Forwarder - aws-ses-lambda

Forwards inbound emails received by AWS SES to any destination address.

**Architecture:** SES → S3 (stores raw email) → Lambda → SES (forward)

---

## Repository structure

```
aws-ses-lambda/
├── src/
│   ├── lambda_function.py        # Lambda handler
│   └── requirements.txt          # empty — boto3 is pre-installed in Lambda
├── tests/
│   ├── conftest.py               # shared fixtures
│   └── test_lambda_function.py   # unit tests (mocked boto3, no real AWS calls)
├── template.yaml                 # AWS SAM template
├── samconfig.toml.example        # SAM deploy config template
├── .env.example                  # env var reference
├── .gitignore
└── requirements-dev.txt          # pytest, boto3 for local dev
```

---

## Configuration

All configuration is via environment variables. Set them in `template.yaml` parameters (or `samconfig.toml`) for deployed Lambda, or in `.env` for local testing with `sam local`.

| Variable | Required | Default | Description |
|---|---|---|---|
| `EMAIL_BUCKET` | yes | — | S3 bucket where SES stores raw inbound emails |
| `EMAIL_KEY_PREFIX` | no | `""` | S3 key prefix, e.g. `email/` (include trailing slash) |
| `FORWARD_MAPPING` | yes | — | JSON: `{"addr@domain.com": ["dest@gmail.com"]}` |
| `FROM_EMAIL` | no | `""` | Verified SES sender address; falls back to original recipient if blank |
| `SUBJECT_PREFIX` | no | `""` | String prepended to the Subject header |
| `ALLOW_PLUS_SIGN` | no | `false` | Strip `+tag` from recipient before mapping lookup |

### FORWARD_MAPPING lookup precedence

For each inbound recipient address, the mapping is checked in this order:

1. **Exact match** — `"you@domain.com": [...]`
2. **Domain match** — `"@domain.com": [...]`
3. **User match** — `"you": [...]` (matches `you@` on any domain)
4. **Catch-all** — `"@": [...]`

Example:

```json
{
  "luis@example.com":    ["luis@gmail.com"],
  "bob@example.com":     ["bob@gmail.com"],
  "@example.com":        ["fallback@gmail.com"],
  "@":                   ["admin@gmail.com"]
}
```

---

## Local development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

pytest tests/ -v
```

All 24 unit tests run with mocked boto3 — no AWS credentials required.

---

## Deployment

### Prerequisites

- [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html)
- AWS credentials configured (`aws configure` or environment)
- A verified SES domain
- An SES receipt rule that stores inbound emails to S3

### 0. Point your domain's MX records to SES

SES can only receive email for your domain if its MX record points to the SES inbound SMTP endpoint for your region.

**MX record format:**

| Field | Value |
|---|---|
| Type | `MX` |
| Name | `@` (root domain) or a subdomain (e.g. `mail`) |
| Value / Mail server | `inbound-smtp.<region>.amazonaws.com` |
| Priority | `10` |

**Regional endpoints:**

| Region | Endpoint |
|---|---|
| US East (N. Virginia) | `inbound-smtp.us-east-1.amazonaws.com` |
| US West (Oregon) | `inbound-smtp.us-west-2.amazonaws.com` |
| EU (Ireland) | `inbound-smtp.eu-west-1.amazonaws.com` |

SES email receiving is only available in the three regions above. Your Lambda can live in any region, but the SES receipt rule must be in one of these.

**Example (receiving email for the root domain at Route 53):**

```
Record type:  MX
Record name:  (blank / @)
Value:        10 inbound-smtp.us-east-1.amazonaws.com
TTL:          300
```

> If you already have an MX record pointing to another mail provider (e.g. Google Workspace), removing it will stop email delivery to that provider. If you only want SES to handle certain addresses, consider routing a subdomain instead (e.g. `MX` on `mail.example.com` and forwarding addresses like `anything@mail.example.com`).

**Verify propagation:**

```bash
dig MX yourdomain.com +short
# should return: 10 inbound-smtp.us-east-1.amazonaws.com.
```

Once the MX record is in place, verify your domain in SES (**SES → Verified identities → Add domain**) and enable email receiving.

### 1. Configure samconfig.toml

```bash
cp samconfig.toml.example samconfig.toml
```

Edit `samconfig.toml` and fill in your values:

- `EmailBucket` — the S3 bucket your SES receipt rule writes to
- `ForwardMapping` — JSON mapping of recipient → destination(s)
- `FromEmail` — a verified SES sender address (optional but recommended)
- `EmailKeyPrefix` — the S3 key prefix configured in your receipt rule (e.g. `email/`)

### 2. Build and deploy

First deployment (interactive, creates S3 artifact bucket):

```bash
sam build
sam deploy --guided
```

Subsequent deployments:

```bash
sam build
sam deploy
```

### 3. Update your SES receipt rule

After deploying, SAM prints the Lambda ARN:

```
Outputs
-------
FunctionArn  arn:aws:lambda:us-east-1:123456789012:function:ses-email-forwarder
```

In the AWS Console:

1. Go to **SES → Email receiving → Receipt rule sets**
2. Open your receipt rule
3. Add or update the **Lambda** action to invoke the ARN above
4. Make sure the **S3** action (which stores the raw email) runs **before** the Lambda action

---

## How it works

1. SES receives an inbound email and stores the raw message to S3
2. SES triggers the Lambda with an event containing the message ID and recipient list
3. Lambda looks up each recipient in `FORWARD_MAPPING`
4. If a match is found, Lambda downloads the raw email from S3 and rewrites the headers:
   - Adds `Reply-To` from `From` (if absent)
   - Replaces `From` with the verified sender, preserving the original display name
   - Optionally prepends `SUBJECT_PREFIX` to the subject
   - Removes `Return-Path`, `Sender`, `Message-ID`, and `DKIM-Signature`
5. Lambda sends the rewritten email via SES `SendRawEmail` to the destination(s)

