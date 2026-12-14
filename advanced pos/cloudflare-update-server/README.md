# Cloudflare POS Update Server

This folder contains the Cloudflare Worker component for Advanced Business POS.

- `src/index.js` — Worker routes and dashboard for registration, update checks, releases, and verified downloads.
- `migrations/` — numbered D1 database migrations.
- `wrangler.jsonc` — Worker configuration. Replace the D1/KV placeholders with resources in your Cloudflare account before deployment.
- `tools/publish_release.py` — local tool that hashes and signs the Windows installer. Keep the matching private Ed25519 key offline and outside this repository.

Release files are split into 20 MiB parts and stored in KV. See [CLOUDFLARE-SETUP.md](CLOUDFLARE-SETUP.md) for setup notes. Do not apply migrations to a live database without confirming the account and protecting its data.
