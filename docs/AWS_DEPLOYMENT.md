# PipeCraft 2.0 — AWS Deployment Guide (Single EC2 + Docker Compose + S3)

## 1. Architecture Overview

- **Compute:** Single EC2 instance (`t3.small` or `t3.micro` on Free Tier) running Docker Compose (`frontend`, `api`, `worker`, `postgres`).
- **Storage:** Amazon S3 (`STORAGE_BACKEND=s3`) accessed via the EC2 IAM Instance Profile (`boto3` default credential chain — no static AWS keys).
- **Networking:** `postgres` and `worker` are isolated on `backend_net` (`internal: true`); `api` bridges `backend_net` and `frontend_net`; `frontend` (Nginx) exposes port `80` (or `443` behind Caddy).

---

## 2. Required Environment Variables

Create `/opt/pipecraft/.env` on EC2 (`chmod 600`):

```env
APP_ENV=production
PLATFORM_PERSISTENCE=postgres
DB_NAME=pipecraft
DB_USER=pipecraft
DB_PASSWORD=<strong-random-password>
JWT_SECRET_KEY=<at-least-32-char-random-secret>
STORAGE_BACKEND=s3
S3_BUCKET=<your-pipecraft-bucket>
S3_REGION=ap-south-1
```

---

## 3. S3 Bucket & Least-Privilege IAM Policy

- Enable **Block Public Access** and default SSE-S3 encryption on the S3 bucket.
- Attach an IAM Instance Profile to the EC2 instance with:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::<your-pipecraft-bucket>"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::<your-pipecraft-bucket>/*"
    }
  ]
}
```

---

## 4. Startup, Database Initialization & Shutdown

```bash
# Build & start stack in AWS mode
docker compose -f docker-compose.yml -f deploy/docker-compose.aws.yml up -d --build

# Apply DDL 01-05 (first-time setup)
for f in sql/ddl/01_create_schemas_and_tables.sql \
         sql/ddl/02_phase4_safe_migrations.sql \
         sql/ddl/03_platform_and_workspace_isolation.sql \
         sql/ddl/04_worker_claim_ownership.sql \
         sql/ddl/05_data_quality_persistence.sql; do
  docker compose -f docker-compose.yml -f deploy/docker-compose.aws.yml exec -T postgres \
    psql -U "$DB_USER" -d "$DB_NAME" -X -v ON_ERROR_STOP=1 < "$f"
done

# Verify health
curl -sf http://127.0.0.1/api/v1/health/live
curl -sf http://127.0.0.1/api/v1/health/ready

# Stop stack (preserves pgdata volume)
docker compose -f docker-compose.yml -f deploy/docker-compose.aws.yml down
```

---

## 5. HTTPS & Cost Controls

- **HTTPS:** Point your domain's DNS `A` record to the EC2 Elastic/Public IP and run Caddy (`reverse_proxy 127.0.0.1:80`) for automatic Let's Encrypt TLS.
- **Cost Controls:** Set an AWS Budgets alert (\$5 / \$10) and stop the EC2 instance when not actively demoing (EBS + S3 idle cost ~\$2–\$4/mo).

---

## 6. Validation Status

- **Locally Validated:** Base and AWS Compose config interpolation, `S3StorageBackend` mocked unit tests (`tests/test_s3_storage_and_worker.py`).
- **Pending AWS Provisioning (`DEP-05B`):** Live S3 upload/download and EC2 IAM role verification (`STR01-03`).
