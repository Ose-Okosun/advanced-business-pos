"""Windows update-check service for Advanced Business POS."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SERVER_URL = "https://your-worker-name.workers.dev"
PUBLIC_KEY_B64 = "JuHunfSzYe5RB0hKLiF3doZ9cw7df9s/QSZm3Z4m38c="
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
POLL_SECONDS = 5
CHECK_INTERVAL_SECONDS = 4 * 60 * 60
MAX_SETUP_BYTES = 150 * 1024 * 1024
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
BREAKAWAY_FROM_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)

PROGRAM_DATA = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "AdvancedBusinessPOS"
SPOOL = PROGRAM_DATA / "spool"
CONFIG = PROGRAM_DATA / "config.json"
CREDENTIALS = PROGRAM_DATA / "update-credentials.json"
STATUS = SPOOL / "status.json"
JOB_FILE = PROGRAM_DATA / "updater" / "update-job.json"
HELPER_SOURCE = Path(sys.executable).resolve().parent.parent / "UpdateRunner.exe"


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def app_root() -> Path:
    return Path(sys.executable).resolve().parent.parent


def current_version() -> str:
    value = (app_root() / "VERSION").read_text(encoding="ascii").strip()
    if not VERSION_RE.fullmatch(value):
        raise ValueError("The installed POS version file is invalid.")
    return value


def configure_logging() -> logging.Logger:
    log_dir = PROGRAM_DATA / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("AdvancedBusinessPOSUpdater")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(log_dir / "updater.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger


def read_json(path: Path, default: dict | None = None) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else (default or {})
    except (OSError, ValueError):
        return default or {}


def save_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


class Updater:
    def __init__(self) -> None:
        self.log = configure_logging()
        self.base_status = {
            "registered": CREDENTIALS.is_file(),
            "state": "offline",
            "message": "Waiting for an update-server check.",
            "progress": 0,
            "update_available": False,
            "latest_version": "",
            "release_notes": "",
            "last_check": "never",
            "last_success": "never",
            "last_result": "",
            "maintenance": False,
        }
        self.status = {**self.base_status, **read_json(STATUS)}
        self.creds = read_json(CREDENTIALS)
        self.last_auto_check = 0.0
        self.write_status()

    def write_status(self, **changes) -> None:
        self.status.update(changes)
        self.status["registered"] = bool(self.creds.get("installation_id") and self.creds.get("secret"))
        save_json(STATUS, self.status)

    def api(self, endpoint: str, payload: dict | None = None, authenticated: bool = False, timeout: int = 25):
        headers = {"Accept": "application/json"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if authenticated:
            headers["Authorization"] = f"Bearer {self.creds['installation_id']}.{self.creds['secret']}"
        req = Request(urljoin(self.creds.get("server_url", SERVER_URL).rstrip("/") + "/", endpoint.lstrip("/")), data=body, headers=headers)
        with urlopen(req, timeout=timeout) as response:
            raw = response.read()
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"Update server returned HTTP {response.status}.")
            if "json" in response.headers.get("Content-Type", ""):
                return json.loads(raw.decode("utf-8"))
            return raw

    def process_registration(self) -> None:
        path = SPOOL / "registration-request.json"
        if not path.is_file():
            return
        try:
            request = read_json(path)
            token = str(request.get("token", "")).strip().upper()
            shop = str(request.get("shop_name", "")).strip()[:100]
            version = str(request.get("installed_version", current_version()))
            if not re.fullmatch(r"POS-[0-9A-F]{32}", token) or not shop or not VERSION_RE.fullmatch(version):
                raise ValueError("The connection request is incomplete or invalid.")
            if self.creds.get("installation_id"):
                raise ValueError("This shop is already connected to the update server.")
            self.write_status(state="offline", message="Connecting to the update server…")
            result = self.api("/api/v1/register", {"token": token, "shop_name": shop, "installed_version": version})
            iid, secret = str(result.get("installation_id", "")), str(result.get("secret", ""))
            if not re.fullmatch(r"[0-9a-f-]{36}", iid) or len(secret) < 32:
                raise RuntimeError("The update server returned an invalid registration response.")
            self.creds = {"installation_id": iid, "secret": secret, "server_url": SERVER_URL}
            save_json(CREDENTIALS, self.creds)
            self.log.info("Shop registered with update server (installation %s).", iid)
            self.write_status(state="ok", message="This shop is connected to the update server.", last_success=utc_now(), last_result="Connected to update server.")
        except (OSError, ValueError, URLError, HTTPError, RuntimeError, KeyError) as exc:
            self.log.warning("Registration failed: %s", exc)
            self.write_status(state="offline", message=f"Could not connect this shop. Check the code and internet connection. {exc}", last_check=utc_now())
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def check_for_updates(self) -> None:
        if not self.status.get("registered"):
            return
        try:
            version = current_version()
            result = self.api("/api/v1/checkin", {"installed_version": version}, authenticated=True)
            latest = result.get("latest") or {}
            latest_version = str(latest.get("version", ""))
            if latest_version and not VERSION_RE.fullmatch(latest_version):
                raise ValueError("The update server sent an invalid release version.")
            blocked = str(self.status.get("blocked_version", ""))
            available = bool(result.get("update_available")) and latest_version != blocked
            self.last_auto_check = time.monotonic()
            self.write_status(
                state="ok",
                message=(f"Version {blocked} was rolled back and is waiting for a corrected release." if blocked and latest_version == blocked else "Update check complete."),
                update_available=available,
                latest_version=latest_version,
                release_notes=str(latest.get("notes", ""))[:1000],
                release=latest,
                last_check=utc_now(),
                last_success=utc_now(),
            )
        except (OSError, ValueError, URLError, HTTPError, RuntimeError, KeyError) as exc:
            self.log.info("Update check unavailable: %s", exc)
            self.write_status(state="offline", message="Update server is unavailable. The POS will continue working normally.", last_check=utc_now(), update_available=False)

    def report(self, result: str, version: str, reason: str = "") -> None:
        if not self.creds.get("installation_id"):
            return
        try:
            self.api("/api/v1/report", {"result": result, "installed_version": version, "reason": reason[:1000]}, authenticated=True)
        except Exception as exc:
            self.log.info("Could not send update result to server: %s", exc)

    def download_verified(self, release: dict) -> Path:
        version = str(release.get("version", ""))
        sha = str(release.get("sha256", ""))
        signature = str(release.get("signature", ""))
        expected_size = int(release.get("size", 0))
        if not VERSION_RE.fullmatch(version) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("The release metadata is invalid.")
        if expected_size <= 0 or expected_size > MAX_SETUP_BYTES:
            raise ValueError("The installer size is outside the allowed range.")
        url = urljoin(self.creds.get("server_url", SERVER_URL).rstrip("/") + "/", str(release.get("download_url", "")))
        trusted_origin = urlsplit(self.creds.get("server_url", SERVER_URL))
        download_origin = urlsplit(url)
        if download_origin.scheme != "https" or download_origin.netloc != trusted_origin.netloc:
            raise ValueError("The release download link is outside the trusted update server.")
        request = Request(url, headers={"Authorization": f"Bearer {self.creds['installation_id']}.{self.creds['secret']}", "Accept": "application/octet-stream"})
        target_dir = PROGRAM_DATA / "updater" / "downloads"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"AdvancedBusinessPOS-{version}.exe"
        digest = hashlib.sha256()
        total = 0
        fd, temp_name = tempfile.mkstemp(prefix=f".{version}.", suffix=".download", dir=target_dir)
        try:
            with os.fdopen(fd, "wb") as output, urlopen(request, timeout=120) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_SETUP_BYTES:
                        raise ValueError("The installer exceeds the size limit.")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if total != expected_size or digest.hexdigest() != sha:
                raise ValueError("The installer SHA-256 or file size does not match the signed release.")
            with open(temp_name, "rb") as binary:
                if binary.read(2) != b"MZ":
                    raise ValueError("The signed release is not a Windows executable.")
            public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY_B64, validate=True))
            signed_message = f"pos-release:v1:{version}:{sha}".encode("utf-8")
            try:
                public_key.verify(base64.b64decode(signature, validate=True), signed_message)
            except (InvalidSignature, ValueError) as exc:
                raise ValueError("The release signature could not be verified. The installer was rejected.") from exc
            os.replace(temp_name, target)
            return target
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

    def spawn_update(self, version: str, setup_path: Path, release: dict) -> None:
        helper = PROGRAM_DATA / "updater" / "UpdateRunner.exe"
        if not HELPER_SOURCE.is_file():
            raise FileNotFoundError("The update helper is missing. Repair the POS installation.")
        helper.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HELPER_SOURCE, helper)
        job = {
            "version": version,
            "sha256": release["sha256"],
            "signature": release["signature"],
            "setup_path": str(setup_path),
            "server_url": self.creds.get("server_url", SERVER_URL),
            "installation_id": self.creds["installation_id"],
            "installation_secret": self.creds["secret"],
            "app_root": str(app_root()),
        }
        save_json(JOB_FILE, job)
        self.write_status(state="preparing", message="The update is verified. Preparing a database backup…", progress=10, maintenance=True)
        flags = DETACHED | NEW_PROCESS_GROUP | BREAKAWAY_FROM_JOB
        args = [str(helper), "--job", str(JOB_FILE)]
        try:
            subprocess.Popen(args, cwd=str(helper.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)
        except OSError:
            subprocess.Popen(args, cwd=str(helper.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, creationflags=DETACHED | NEW_PROCESS_GROUP)
        self.log.info("Started detached update helper for version %s.", version)

    def process_update(self) -> None:
        path = SPOOL / "update-request.json"
        if not path.is_file() or self.status.get("maintenance"):
            return
        try:
            request = read_json(path)
            version = str(request.get("version", ""))
            release = self.status.get("release") or {}
            if version != release.get("version") or not self.status.get("update_available"):
                raise ValueError("The requested update is no longer the active release.")
            self.write_status(state="preparing", message="Downloading and verifying the signed installer…", progress=1, maintenance=False)
            setup = self.download_verified(release)
            self.spawn_update(version, setup, release)
        except (OSError, ValueError, URLError, HTTPError, RuntimeError, KeyError) as exc:
            self.log.exception("Update preparation failed")
            self.write_status(state="ok", message=f"Update not started: {exc}", progress=0, maintenance=False, last_result=f"Update rejected: {exc}")
            self.report("failed", current_version(), str(exc))
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def run(self) -> int:
        self.log.info("Updater service started.")
        self.write_status(message="Update service is running.")
        while True:
            try:
                self.creds = read_json(CREDENTIALS)
                self.status["registered"] = bool(self.creds.get("installation_id") and self.creds.get("secret"))
                self.process_registration()
                manual_check = (SPOOL / "check-request.json").exists()
                if manual_check:
                    try:
                        (SPOOL / "check-request.json").unlink()
                    except OSError:
                        pass
                    self.check_for_updates()
                elif time.monotonic() - self.last_auto_check >= CHECK_INTERVAL_SECONDS:
                    self.check_for_updates()
                self.process_update()
            except Exception:
                self.log.exception("Unexpected updater-service error")
            time.sleep(POLL_SECONDS)


def main() -> int:
    try:
        return Updater().run()
    except Exception:
        logging.exception("Updater could not start")
        return 1
