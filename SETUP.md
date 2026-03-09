# Setup Guide — SES Email Forwarder

Complete installation walkthrough for a fresh AWS account and domain.

> **Note:** SAM handles Lambda packaging, IAM roles, and deployment. This guide covers only what SAM does not: domain verification, DNS, S3 bucket, and SES receipt rules.

---

## Prerequisites

- AWS account with CLI access configured (`aws configure`)
- [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) installed
- Python 3.x installed locally (for running tests)
- A domain you control with access to its DNS settings

---

## 1. Pick a region

SES email **receiving** is only available in three regions. Choose one and use it for everything in this guide.

| Region | SES inbound endpoint |
|---|---|
| US East (N. Virginia) | `inbound-smtp.us-east-1.amazonaws.com` |
| US West (Oregon) | `inbound-smtp.us-west-2.amazonaws.com` |
| EU (Ireland) | `inbound-smtp.eu-west-1.amazonaws.com` |

> Your Lambda can be deployed to any region, but the SES receipt rule and S3 bucket must be in one of the three above.

---

## 2. Verify your domain in SES

SES must verify that you own the domain before it can send or receive email on your behalf.

1. Go to **AWS Console → SES → Verified identities → Create identity**
2. Choose **Domain**, enter your domain name, and click **Create identity**
3. SES will show you a set of DNS records to add — add all of them to your DNS provider:

| Type | Name | Value | Purpose |
|---|---|---|---|
| TXT | `_amazonses.yourdomain.com` | (token provided by SES) | Domain ownership proof |
| CNAME | `xxxxxxxxxx._domainkey.yourdomain.com` | `xxxxxxxxxx.dkim.amazonses.com` | DKIM signing key 1 |
| CNAME | `yyyyyyyyyy._domainkey.yourdomain.com` | `yyyyyyyyyy.dkim.amazonses.com` | DKIM signing key 2 |
| CNAME | `zzzzzzzzzz._domainkey.yourdomain.com` | `zzzzzzzzzz.dkim.amazonses.com` | DKIM signing key 3 |
| TXT | `yourdomain.com` | `v=spf1 include:amazonses.com ~all` | SPF (authorises SES to send) |

4. Wait for SES to detect the records — the identity status will change from **Pending** to **Verified**. This typically takes a few minutes but can take up to 72 hours depending on DNS TTL.

Verify from the command line:
```bash
aws ses get-identity-verification-attributes \
  --identities yourdomain.com \
  --query 'VerificationAttributes.*.VerificationStatus'
# should return: ["Success"]
```

---

## 3. Set up the email storage S3 bucket

SAM does not create this bucket. It must exist before the SES receipt rule can write to it.

### Create the bucket

```bash
aws s3api create-bucket \
  --bucket your-bucket-name \
  --region us-east-1
```

> Choose a unique bucket name. Bucket names are global across all AWS accounts.

### Grant SES permission to write to the bucket

SES needs an explicit bucket policy to store incoming emails:

```bash
aws s3api put-bucket-policy \
  --bucket your-bucket-name \
  --policy '{
    "Version": "2012-10-17",
    "Statement": [{
      "Sid": "AllowSESPuts",
      "Effect": "Allow",
      "Principal": {"Service": "ses.amazonaws.com"},
      "Action": "s3:PutObject",
      "Resource": "arn:aws:s3:::your-bucket-name/*",
      "Condition": {
        "StringEquals": {"AWS:SourceAccount": "YOUR_ACCOUNT_ID"}
      }
    }]
  }'
```

Replace `YOUR_ACCOUNT_ID` with your 12-digit AWS account ID (`aws sts get-caller-identity --query Account --output text`).

### Add a lifecycle rule to auto-delete old emails (recommended)

```bash
aws s3api put-bucket-lifecycle-configuration \
  --bucket your-bucket-name \
  --lifecycle-configuration '{
    "Rules": [{
      "ID": "expire-emails",
      "Status": "Enabled",
      "Filter": {"Prefix": "email/"},
      "Expiration": {"Days": 7}
    }]
  }'
```

Adjust `Days` to your preferred retention period.

---

## 4. Point your MX records to SES

SES can only receive email for your domain if its MX record points to the SES inbound endpoint.

| Field | Value |
|---|---|
| Type | `MX` |
| Name | `@` (root domain) |
| Value | `10 inbound-smtp.us-east-1.amazonaws.com` |
| TTL | `300` |

> **Important:** If you already have an MX record pointing to another mail provider (e.g. Google Workspace), removing it will stop delivery to that provider. If you only want SES to handle specific addresses, consider routing a subdomain (e.g. `mail.yourdomain.com`) instead.

Verify propagation:
```bash
dig MX yourdomain.com +short
# should return: 10 inbound-smtp.us-east-1.amazonaws.com.
```

---

## 5. Deploy the Lambda with SAM

### Clone and configure

```bash
git clone https://github.com/your-org/aws-ses-lambda.git
cd aws-ses-lambda
cp samconfig.toml.example samconfig.toml
```

Edit `samconfig.toml` and fill in your values:

```toml
parameter_overrides = [
  "EmailBucket=your-bucket-name",
  "EmailKeyPrefix=email/",
  "ForwardMapping={\"you@yourdomain.com\":[\"dest@gmail.com\"]}",
  "FromEmail=noreply@yourdomain.com",
]
```

> **JSON escaping gotcha:** `sam deploy --guided` does not handle JSON values well in the interactive prompt — it will mangle the `ForwardMapping` value. Instead, enter a placeholder (`{}`) when prompted, then manually edit `samconfig.toml` afterwards with the correct value using `\"` to escape inner quotes.

> **Empty values:** Do not include parameters with empty values (e.g. `SubjectPrefix=`) — SAM CLI will reject them. Parameters with defaults in `template.yaml` can simply be omitted.

### Build and deploy

```bash
sam build
sam deploy --guided
```

SAM will walk you through stack name, region, and capabilities. After a successful deploy it prints:

```
Outputs
-------
FunctionArn  arn:aws:lambda:us-east-1:123456789012:function:ses-email-forwarder
```

Save the `FunctionArn` — you'll need it in the next step.

Subsequent deployments (after code or template changes):

```bash
sam build && sam deploy
```

---

## 6. Create the SES receipt rule

The receipt rule tells SES what to do with incoming emails. It must perform two actions **in order**: store to S3 first, then invoke the Lambda.

### Create or activate a rule set

If you don't already have an active rule set:

```bash
aws ses create-receipt-rule-set --rule-set-name default-rule-set
aws ses set-active-receipt-rule-set --rule-set-name default-rule-set
```

### Create the receipt rule

Replace `YOUR_FUNCTION_ARN`, `your-bucket-name`, and the recipient list with your values:

```bash
aws ses create-receipt-rule \
  --rule-set-name default-rule-set \
  --rule '{
    "Name": "yourdomain-com-email-forwarding",
    "Enabled": true,
    "TlsPolicy": "Optional",
    "Recipients": ["you@yourdomain.com"],
    "Actions": [
      {
        "S3Action": {
          "BucketName": "your-bucket-name",
          "ObjectKeyPrefix": "email/"
        }
      },
      {
        "LambdaAction": {
          "FunctionArn": "YOUR_FUNCTION_ARN",
          "InvocationType": "Event"
        }
      }
    ],
    "ScanEnabled": true
  }'
```

### Grant SES permission to invoke the Lambda

```bash
aws lambda add-permission \
  --function-name ses-email-forwarder \
  --statement-id allowSesInvoke-yourdomain \
  --action lambda:InvokeFunction \
  --principal ses.amazonaws.com \
  --source-account YOUR_ACCOUNT_ID \
  --source-arn arn:aws:ses:us-east-1:YOUR_ACCOUNT_ID:receipt-rule-set/default-rule-set:receipt-rule/yourdomain-com-email-forwarding
```

> This permission is scoped to the specific receipt rule. If you add a second rule for a new domain, repeat this command with the new rule name and a different `--statement-id`.

---

## 7. Test

Send an email to one of your configured recipient addresses and check that it arrives at the forwarding destination.

If it doesn't arrive, check CloudWatch logs:

```bash
aws logs tail /aws/lambda/ses-email-forwarder --follow
```

### Common errors

| Error | Cause | Fix |
|---|---|---|
| `NoSuchBucket` | `EMAIL_BUCKET` env var doesn't match the actual bucket name | Update Lambda env var — see below |
| `AccessDenied` on `GetObject` | IAM policy has wrong bucket name | Update `SesForwarderFunctionRolePolicy0` via console or CLI |
| `AccessDenied` on `PutObject` | Missing SES bucket policy | Re-run the `put-bucket-policy` command in step 3 |
| `{"status": "no_mapping"}` | Recipient address not found in `FORWARD_MAPPING` | Update `FORWARD_MAPPING` — see below |

---

## 8. Updating FORWARD_MAPPING after deploy

SAM will error with "No changes to deploy" when only env vars change. Update them directly instead:

**1. Create a temporary `env.json`:**

```json
{
  "Variables": {
    "EMAIL_BUCKET": "your-bucket-name",
    "EMAIL_KEY_PREFIX": "email/",
    "FORWARD_MAPPING": "{\"you@yourdomain.com\":[\"dest@gmail.com\"]}",
    "FROM_EMAIL": "noreply@yourdomain.com"
  }
}
```

**2. Apply it:**

```bash
aws lambda update-function-configuration \
  --function-name ses-email-forwarder \
  --environment file://env.json
```

**3. Delete `env.json` immediately** — it is not gitignored:

```bash
rm env.json
```

**4. Keep `samconfig.toml` in sync** by updating the `ForwardMapping` line with the same value.

---

## 9. Adding a second domain

1. Verify the new domain in SES (step 2)
2. Add an MX record pointing to SES inbound (step 4)
3. Create a new receipt rule for the new domain (step 6) — reuse the same bucket and Lambda ARN
4. Add a Lambda invoke permission scoped to the new rule name (step 6)
5. Update `FORWARD_MAPPING` with the new domain's addresses (step 8)
