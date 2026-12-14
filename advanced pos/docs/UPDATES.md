# POS software updates

The Windows installer installs the shop updater as a Windows service. A shop owner registers once with a one-use code, then checks for and installs updates from **Shop Settings → Software Updates**. The POS should continue working if the update server is offline.

## Prepare and publish a release

1. Make the app change in `application/` and update `application/VERSION`.
2. If the database schema changes, add a new numbered SQL file under `application/db/migrations/`. Never place shop data or customer database files in this source repository.
3. Build with GitHub Actions or locally using [BUILD.md](BUILD.md).
4. Download and test the generated installer. Sign it with the offline Ed25519 private key, which must stay outside this repository.
5. The publishing tool is `cloudflare-update-server/tools/publish_release.py`. It creates a `.sig.json` file beside the installer. Upload both files through the Cloudflare Worker dashboard's **Releases** page. The Worker checks the hash and signature before storing the release in KV chunks.

The GitHub workflow does not receive the signing key and does not publish to Cloudflare. Do not modify or repackage an installer after signing it.

## Cloudflare configuration

This public portfolio copy has placeholders in `cloudflare-update-server/wrangler.jsonc` and `updater/update_service.py`. Add your own Cloudflare database/KV IDs and Worker URL before deploying or building a customer installer. Never add Worker secrets, customer data, or the private signing key to this repository.
