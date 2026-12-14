# Cloudflare update server setup and deployment

This Worker serves signed Windows Setup.exe releases to registered, active shop installations. It keeps D1 for release metadata and shop registrations. The existing `PACKAGES` KV namespace holds rate-limit entries and release files; each installer is split into 20 MiB parts so it fits KV's per-value limit.

## Before deployment

1. Create or select a D1 database and KV namespace in your Cloudflare account. Replace the placeholder resource names and IDs in `wrangler.jsonc` with your own values for bindings `DB` and `PACKAGES`; this design does not require an R2 bucket.
2. Review `migrations/0002_update_results.sql`. It adds dashboard fields for each shop's last update result and reason. Do not run it against production until you have confirmed the selected Cloudflare account and D1 database and have an appropriate backup.
3. Apply migrations to the intended database when approved:

   ```powershell
   npx wrangler d1 migrations apply YOUR_D1_DATABASE_NAME --remote
   ```

4. Set the Worker secrets if they are not already configured. Keep the Ed25519 private key on the publisher laptop; do not upload it or copy it into either code project.
5. Deploy only after checking the D1 migration status and the admin dashboard configuration:

   ```powershell
   npx wrangler deploy
   ```

## Publish

The dashboard accepts a Windows Setup.exe and the `.sig.json` sidecar created by `tools/publish_release.py`. It checks the MZ executable header, SHA-256, version, and Ed25519 signature before splitting the installer across KV keys and writing release metadata to D1. A download requires an active registration and valid installation secret; the Worker streams the pieces back as one installer.

New installs use one-time registration codes created from the dashboard. The updater reports check-ins and update outcomes; the dashboard shows installed version, last check-in, and last update result.
