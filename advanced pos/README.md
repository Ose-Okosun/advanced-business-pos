# Advanced Business POS

Advanced Business POS is a Windows point-of-sale application built with Flask and MariaDB. This portfolio repository contains the POS application, Windows installer and updater, automated Windows build workflow, and the Cloudflare Worker used to distribute signed releases.

## Project layout

- `application/` — Flask application, pinned runtime dependencies, version, database schema, and migrations.
- `installer/` — Inno Setup definition, Windows service configuration, installation scripts, and app icon.
- `updater/` — Windows update service and update/rollback runner installed on shop computers.
- `build/` — Windows packaging script, pinned build dependencies, checksum manifest, and smoke-check source.
- `.github/workflows/` — GitHub Actions workflow that builds the Windows installer on a version tag.
- `cloudflare-update-server/` — Worker API/dashboard, D1 migrations, and local release-signing utility.
- `docs/` — development, build, and release workflow guides.

## Release overview

Update `application/app.py` and `application/VERSION`, push a matching version tag, and GitHub Actions builds `AdvancedBusinessPOS-Setup.exe` on Windows. The installer is tested and signed locally with an offline Ed25519 key, then published through the Cloudflare Worker. Shop computers check for and install verified updates through the POS Software Updates page.

The public copy intentionally uses placeholders for the Cloudflare resource IDs and Worker URL. Configure your own Cloudflare account and resources before deploying it. Keep the Ed25519 private signing key, customer data, and production credentials outside this repository.

See [the development and release workflow](docs/DEVELOPMENT-AND-RELEASE-WORKFLOW.md) for the full process, [the build guide](docs/BUILD.md), and [the update guide](docs/UPDATES.md).

## Security and customer data

The repository contains source code and schema definitions only. Do not commit customer databases, backups, registration codes, installation credentials, local `.env` files, private keys, or generated installers.
