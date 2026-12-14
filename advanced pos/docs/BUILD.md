# Build and release Advanced Business POS

This repository includes a GitHub Actions workflow that builds the Windows installer on a Windows runner. The workflow runs when a version tag such as `v1.0.9` is pushed, or when an authorized repository user runs it manually for an existing tag.

## GitHub Actions build

The tag must match `application/VERSION`. For example, if the file contains `1.0.9`, the tag must be `v1.0.9`. The workflow builds `AdvancedBusinessPOS-Setup.exe`, calculates its SHA-256, and creates a draft GitHub Release. It does not sign the installer or publish it to Cloudflare.

### Make a new version

1. Make and commit the POS changes. Do not commit `.env` files, customer data, database dumps, registration credentials, or private signing material.
2. Update `application/VERSION` to the next three-part version.
3. Push the branch and a matching tag. For example:

   ```bash
   git push origin main
   git tag v1.0.9
   git push origin v1.0.9
   ```

   Replace `main` and `v1.0.9` with the branch and version you use. The tag must point to the commit containing the matching `VERSION` file.

4. In GitHub, open **Actions** and watch **Build Windows installer**.
5. Download `AdvancedBusinessPOS-Setup.exe` from the successful run's **Artifacts** section or its draft release. Test it on a clean Windows machine before customer release.
6. Sign the tested installer locally and publish it through `cloudflare-update-server/`; see [UPDATES.md](UPDATES.md).

The build workflow has no access to the signing private key and does not need Cloudflare credentials. For a public portfolio repository, avoid publishing customer installers as releases unless you intend them to be publicly downloadable.

## Build locally on Windows

Requirements: 64-bit Windows, Python 3.12.10, and Inno Setup 6.7.1 or a compatible Inno Setup 6 installation.

From the repository folder in PowerShell:

```powershell
py -3.12 -m venv build\.venv
build\.venv\Scripts\python.exe -m pip install -r application\requirements.txt -r build\requirements.txt
powershell -NoProfile -ExecutionPolicy Bypass -File windows\Build-WindowsInstaller.ps1
```

The build script downloads MariaDB, WinSW, and the Microsoft Visual C++ runtime into the ignored `build/.cache/vendor/` folder and checks each file against `build/third-party-checksums.json`. It stages and compiles the installer; intermediate files go under `installer/stage/` and `build/.generated/`.

By default, the finished installer is written beside the repository folder. GitHub Actions puts it in `build/artifacts/` for artifact upload.

## Repository setup

- Enable GitHub Actions for the repository.
- Allow the workflow's requested `contents: write` permission so it can create a draft release.
- Never put the signing private key in repository files, Actions secrets, or workflow variables.
- Do not commit customer data, local build caches, or generated installers.

The first tagged workflow run checks whether GitHub can build and attach the installer. A clean Windows machine or VM is needed to verify installation, services, POS startup, and upgrade behavior before customer release.
