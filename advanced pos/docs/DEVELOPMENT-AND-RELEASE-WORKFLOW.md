# Development and release workflow

This guide describes the current setup for changing Advanced Business POS on Ubuntu, building its Windows installer with GitHub Actions, and publishing the update through the Cloudflare Worker.

## Project folders

- `advanced-business-pos/` is the private GitHub repository. It contains the POS app, installer, shop updater, Windows build scripts, and GitHub Actions workflow.
- `cloudflare-update-server/` contains the Cloudflare Worker, its D1 migrations, and the release signing/publishing tool. In this portfolio package it is included as a subfolder.
- `archive/` holds the old Docker version and older installer/source/transfer packages. It is not part of the current release process.

Do not put the private signing key, customer data, database backups, generated installers, or local build cache in the POS GitHub repository.

## Make and publish an app change

### 1. Edit the app on Ubuntu

Open the cloned `advanced-business-pos` repository on Ubuntu. For a visual app change, edit `application/app.py`. Update `application/VERSION` to the next three-part version. For example, if the current version is `1.0.8`, use `1.0.9` for the next release.

If the change requires a database schema change, add a new, numbered SQL migration under `application/db/migrations/`. Do not edit a shop's live database manually as part of preparing a release.

### 2. Commit and push the change

Open Terminal in the cloned repository and run:

```bash
git status
git add application/app.py application/VERSION
git commit -m "Describe the app change"
git push
```

If you added a database migration, include it in `git add`, for example:

```bash
git add application/db/migrations/0002_example_change.sql
```

If several files changed, `git add -A` stages all changes. Before using it, check `git status` and make sure you have not added secrets, customer data, or unrelated files.

### 3. Start the Windows build on GitHub

The version in `application/VERSION` and the tag must match exactly, except the tag starts with `v`. For version `1.0.9`, create and push tag `v1.0.9`:

```bash
git tag v1.0.9
git push origin v1.0.9
```

Pushing the tag starts `.github/workflows/build-windows.yml`. In GitHub, open **Actions** and follow the **Build Windows installer** run. The workflow checks the tag against `application/VERSION`, builds on a Windows runner, and creates a draft GitHub Release with the installer and SHA-256 information.

Download `AdvancedBusinessPOS-Setup.exe` from the successful run's **Artifacts** or the draft release. The workflow does not sign the installer and does not publish to Cloudflare.

### 4. Test and sign the installer on your laptop

Test the installer before making it available to shops. The signing key stays on your laptop and must never be added to GitHub, either project folder, or the installer.

The publisher is `cloudflare-update-server/tools/publish_release.py`. Install its pinned Python dependency on the laptop if needed:

```bash
python3 -m pip install -r cloudflare-update-server/tools/requirements.txt
```

Run the publisher with the paths to your downloaded installer and private key. Replace the example paths, version, and notes with your actual values:

```bash
python3 cloudflare-update-server/tools/publish_release.py \
  /path/to/AdvancedBusinessPOS-Setup.exe 1.0.9 \
  --key /path/to/private.pem \
  --notes "Improved shop icons"
```

It calculates the installer's SHA-256 and creates a matching `.sig.json` file next to the installer. Do not modify or repackage the installer after signing it.

### 5. Publish the signed release to Cloudflare

Open the Cloudflare Worker dashboard and go to **Releases**. Upload both:

- `AdvancedBusinessPOS-Setup.exe`
- the matching `.sig.json` created by the publisher

Enter the version and release notes as requested by the dashboard. The Worker checks the installer and signature before storing and publishing the release. Do not apply database migrations or change live Cloudflare resources unless you have confirmed the target account/database and protected its data.

### 6. Shops receive the update

The updater service checks the server periodically and when the shop owner requests a check. On the POS computer, the owner opens **Shop Settings → Software Updates**, checks for the new release, and clicks **UPDATE POS**. The updater verifies the download before installing it. The POS is intended to continue operating if the update service is offline.

## Files used in this process

| File | Purpose |
|---|---|
| `application/app.py` | POS application code; edit this for app behavior and visual changes. |
| `application/VERSION` | Release version used by the app, installer, and tag check. |
| `application/db/migrations/` | Numbered schema changes for future database upgrades. |
| `.github/workflows/build-windows.yml` | Builds the Windows installer when a matching version tag is pushed. |
| `build/Build-WindowsInstaller.ps1` | Packages the POS, updater, database runtime, and installer. |
| `installer/AdvancedBusinessPOS.iss` | Inno Setup instructions for the Windows Setup.exe. |
| `updater/` | Updater service and update/rollback runner installed at each shop. |
| `cloudflare-update-server/src/index.js` | Cloudflare Worker API and dashboard. |
| `cloudflare-update-server/tools/publish_release.py` | Creates the release hash and signature locally. |

## In short

```text
Edit app.py and VERSION on Ubuntu
  → commit and push
  → push matching vX.Y.Z tag
  → GitHub Actions builds Setup.exe
  → download and test it
  → sign it on your laptop
  → upload Setup.exe and .sig.json to Cloudflare Releases
  → shop owner installs it from Software Updates
```

This describes the intended workflow. The first complete release and customer update should be tested end to end before relying on it for customer installations.
