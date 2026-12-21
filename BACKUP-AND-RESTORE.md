# SmartServe Backup and Restore Guide

Last reviewed: 2026-12-21

This file records the verified production architecture and the backup procedure. It intentionally contains no passwords, API keys, database URLs, or other credentials.

## 1. Production configuration

### Source code
- GitHub repository: https://github.com/Hagios633/SmartServe
- Default branch: `main`
- Repository visibility: **Public**
- Production commit at the time this guide was created: `7a6624dad5795b6d246eff79eeac736495e41f49`

GitHub is the source-of-truth for application code. Do not commit database dumps, `.env` files, API keys, passwords, or private customer data.

### Application hosting — Render
- Service: `smartserve-backend`
- Service ID: `srv-dck46deq1p3s738v1f40`
- Workspace: `tea-dck428gm7kps73c0o08g`
- URL: https://smartserve-backend-7jmt.onrender.com
- Plan/runtime: Free / Python
- Region: Oregon
- Branch: `main`
- Auto-deploy: enabled on commits
- Build command:
  `pip install -r requirements.txt && python manage.py collectstatic --noinput`
- Start command:
  `python manage.py migrate --noinput && gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120`

Dashboard: https://dashboard.render.com/web/srv-dck46deq1p3s738v1f40

### Database — Neon
- Project name: `smartserve`
- Project ID: `shy-rice-02088332`
- Region: `aws-eu-central-1`
- PostgreSQL: 18
- Production branch: `production`
- Production branch ID: `br-steep-recipe-bgmf3ivt`
- Existing recovery branch: `before-smartserve-menu-dedup-20261221`
- Existing recovery branch ID: `br-gentle-cherry-bguxdm4p`

The project currently reports **6 hours of point-in-time history retention**. This is useful for short-window recovery, but it is not a substitute for independent long-term backups.

Neon console: https://console.neon.tech/

### Image storage — ImageKit
- ImageKit endpoint: `https://ik.imagekit.io/6krltiagu`

The endpoint is not a secret. ImageKit private keys and upload credentials must remain in the secure environment configuration and must not be placed in this document or GitHub.

## 2. Automated database backup

Workflow: [SmartServe encrypted database backup](.github/workflows/smartserve-db-backup.yml)

- Schedule: daily at 02:30 UTC.
- Manual run: GitHub → Actions → SmartServe encrypted database backup → Run workflow.
- Backup format: PostgreSQL custom-format dump.
- Encryption: GPG symmetric AES-256 before upload.
- Cloud destination: GitHub Actions workflow artifact.
- Artifact retention: 30 days.
- Only the encrypted `.gpg` file is uploaded. The unencrypted temporary dump and temporary passphrase file are removed from the runner.

### Important: complete the one-time secret setup

The workflow will not produce a backup until both repository secrets are added.

1. Open https://github.com/Hagios633/SmartServe/settings/secrets/actions
2. Select **New repository secret**.
3. Add `SMARTSERVE_DATABASE_URL` using the production Neon PostgreSQL connection string. Use the direct connection string from the Neon console, with SSL enabled (for example, `sslmode=require`). Do not paste it into a GitHub file, issue, chat, or commit.
4. Add `SMARTSERVE_BACKUP_PASSPHRASE` using a strong, unique random passphrase. Keep a separate copy in a password manager or another secure place. Do not lose it: without it, encrypted backups cannot be decrypted.
5. Open the Actions tab and manually run **SmartServe encrypted database backup** once. Confirm the run succeeds and an encrypted artifact is attached.

Do not use the production database URL as a normal text value anywhere in the repository. GitHub Actions secrets are used only at runtime.

### Public-repository security note

The SmartServe GitHub repository is currently public. Treat workflow artifacts as potentially accessible to anyone who can view the public repository. The database backup is therefore encrypted before upload. Keep the encryption passphrase private and strong. Never upload a plain `.sql` or `.dump` file to this repository or its workflow artifacts.

GitHub Actions artifacts are temporary cloud storage, not permanent archival storage. Download each backup to a private location before its 30-day expiry. When an external drive becomes available, keep an additional offline copy there.

## 3. Download and restore a backup

1. Open the repository's **Actions** tab.
2. Open a successful **SmartServe encrypted database backup** run.
3. Download its encrypted artifact ZIP and extract the `.gpg` file.
4. On a trusted computer with GPG and PostgreSQL 18 client tools installed, decrypt it:

   ```bash
   gpg --output smartserve.dump --decrypt smartserve-db-YYYYMMDDTHHMMSSZ.dump.gpg
   ```

   GPG will ask for the backup passphrase.

5. Restore into a **new, empty recovery database/project**, not over the live production database:

   ```bash
   pg_restore --exit-on-error --no-owner --no-acl --dbname="$RECOVERY_DATABASE_URL" smartserve.dump
   ```

6. Verify the recovered application and data before changing Render to point at any recovery database.

Do not run a restore against the production database unless a deliberate recovery decision has been made and a fresh pre-restore backup exists.

## 4. Other configuration and media

- Render environment variables remain configured in the Render service. Keep a secure inventory of variable **names** and store their values only in a password manager or the relevant provider's secret manager.
- Neon connection strings and credentials must be kept private.
- ImageKit private keys must be kept private. The endpoint URL alone is not sufficient to recover uploaded media.
- This guide records known deployment settings, but it does not contain or replace the actual secret values.
- Keep a separate secure copy of any custom domain/DNS settings, provider account recovery details, and ImageKit upload credentials.

## 5. Backup checklist

- [ ] Add the two GitHub Actions repository secrets.
- [ ] Run the backup workflow manually and confirm it succeeds.
- [ ] Download and retain a copy of the encrypted artifact somewhere private.
- [ ] Store the encryption passphrase separately from the backup.
- [ ] When the external drive is available, add an offline copy of source, encrypted database backups, configuration inventory, and required media.
- [ ] Periodically test a restore into a separate recovery database.

## 6. Recovery priorities

1. Recover the source code from GitHub.
2. Recover PostgreSQL data from the newest valid encrypted backup, or use Neon point-in-time recovery if the incident is within its available history window.
3. Recreate the Render service using the recorded build/start commands and secure environment values.
4. Reconnect ImageKit using its private credentials and verify stored media.
5. Test sign-in, menu management, ordering, branch isolation, imports, and the customer-facing flows before returning to normal operation.
