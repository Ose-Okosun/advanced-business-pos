"""Detached installer, backup, and rollback helper for POS updates."""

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
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PUBLIC_KEY_B64 = "JuHunfSzYe5RB0hKLiF3doZ9cw7df9s/QSZm3Z4m38c="
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
PROGRAM_DATA = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "AdvancedBusinessPOS"
STATUS = PROGRAM_DATA / "spool" / "status.json"
CONFIG = PROGRAM_DATA / "config.json"
CREDENTIALS = PROGRAM_DATA / "update-credentials.json"
UPDATER_SERVICE = "AdvancedBusinessPOSUpdater"
POS_SERVICE = "AdvancedBusinessPOS"
DB_SERVICE = "AdvancedBusinessPOSMariaDB"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            json.dump(data, out, ensure_ascii=False, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass


def set_status(**changes) -> None:
    status = {}
    try:
        status = load(STATUS)
    except (OSError, ValueError):
        pass
    status.update(changes)
    save(STATUS, status)


def logger() -> logging.Logger:
    log_dir = PROGRAM_DATA / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    result = logging.getLogger("AdvancedBusinessPOSUpdateRunner")
    result.setLevel(logging.INFO)
    if not result.handlers:
        handler = RotatingFileHandler(log_dir / "updater.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        result.addHandler(handler)
    return result


def command(args: list[str], timeout: int = 60, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="mbcs", errors="replace", timeout=timeout, creationflags=NO_WINDOW, check=False, **kwargs)


def service(action: str, name: str, log: logging.Logger, allow_failure: bool = False) -> None:
    result = command(["sc.exe", action, name], timeout=45)
    if result.returncode and not allow_failure and "1056" not in (result.stdout + result.stderr):
        raise RuntimeError(f"Windows could not {action} service {name}: {(result.stderr or result.stdout).strip()}")
    log.info("Service command %s %s returned %s.", action, name, result.returncode)


def wait_service(name: str, desired: str, timeout: int = 60) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = command(["sc.exe", "query", name], timeout=10)
        if desired in result.stdout:
            return True
        time.sleep(1)
    return False


def wait_http(version: str, timeout: int = 180) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen("http://127.0.0.1:5001/healthz", timeout=3) as response:
                payload = json.loads(response.read().decode("utf-8"))
                if response.status == 200 and payload.get("status") == "ok" and payload.get("version") == version:
                    return True
        except (OSError, ValueError):
            pass
        time.sleep(2)
    return False


def server_report(job: dict, outcome: str, version: str, reason: str = "") -> None:
    try:
        endpoint = str(job["server_url"]).rstrip("/") + "/api/v1/report"
        body = json.dumps({"result": outcome, "installed_version": version, "reason": reason[:1000]}).encode("utf-8")
        req = Request(endpoint, data=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {job['installation_id']}.{job['installation_secret']}",
        })
        with urlopen(req, timeout=20) as response:
            response.read()
    except Exception as exc:
        logging.getLogger("AdvancedBusinessPOSUpdateRunner").warning("Could not report %s result to Worker: %s", outcome, exc)


def verify_release(setup_path: Path, job: dict) -> None:
    if not VERSION_RE.fullmatch(str(job.get("version", ""))):
        raise ValueError("Release version is invalid.")
    digest = hashlib.sha256()
    with setup_path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("The staged release is not a Windows installer.")
        stream.seek(0)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    sha = digest.hexdigest()
    if sha != job.get("sha256"):
        raise ValueError("The staged installer no longer matches its signed SHA-256.")
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY_B64, validate=True))
    message = f"pos-release:v1:{job['version']}:{sha}".encode("utf-8")
    try:
        key.verify(base64.b64decode(job["signature"], validate=True), message)
    except (InvalidSignature, ValueError) as exc:
        raise ValueError("The staged installer signature failed verification.") from exc


def write_client_file(config: dict) -> Path:
    path = PROGRAM_DATA / "updater" / "root-client.ini"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[client]\n"
        "user=root\n"
        f"password={config['MARIADB_ROOT_PASSWORD']}\n"
        "host=127.0.0.1\nport=3307\nprotocol=tcp\nskip-ssl\n",
        encoding="ascii",
    )
    return path


def backup_database(app_root: Path, config: dict, current_version: str, log: logging.Logger) -> tuple[Path, str]:
    maria_bin = app_root / "mariadb" / "bin"
    dump_tool = maria_bin / "mariadb-dump.exe"
    if not dump_tool.is_file():
        raise FileNotFoundError("The bundled MariaDB backup tool is missing.")
    service("start", DB_SERVICE, log, allow_failure=True)
    if not wait_service(DB_SERVICE, "RUNNING", 90):
        raise RuntimeError("MariaDB did not start before the backup.")
    client_file = write_client_file(config)
    backup_dir = PROGRAM_DATA / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"pre-update-{current_version}-{timestamp}.sql"
    args = [
        str(dump_tool), f"--defaults-extra-file={client_file}", "--skip-ssl", "--single-transaction",
        "--routines", "--events", "--triggers", "--add-drop-table", "--databases", "shop",
        "--result-file=" + str(backup),
    ]
    result = command(args, timeout=900)
    if result.returncode:
        backup.unlink(missing_ok=True)
        raise RuntimeError((result.stderr or result.stdout).strip() or "MariaDB could not create a backup.")
    if not backup.is_file() or backup.stat().st_size < 1024:
        raise RuntimeError("The database backup is missing or too small to be valid.")
    with backup.open("rb") as stream:
        content_start = stream.read(8192)
    with backup.open("rb") as stream:
        stream.seek(max(0, backup.stat().st_size - 8192))
        content_end = stream.read()
    if b"CREATE DATABASE" not in content_start or b"Dump completed" not in content_end:
        raise RuntimeError("The database backup did not pass its completion checks.")
    hasher = hashlib.sha256()
    with backup.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    manifest = {"version": current_version, "file": backup.name, "size": backup.stat().st_size, "sha256": digest, "created_at": utc_now()}
    backup.with_suffix(".json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log.info("Verified database backup %s (%s bytes, SHA-256 %s).", backup, manifest["size"], digest)
    return backup, digest


def repair_data_acl(data_root: Path, log: logging.Logger) -> None:
    sid_result = command(["sc.exe", "showsid", DB_SERVICE], timeout=20)
    match = re.search(r"S-1-5-80-(?:\d+-?)+", sid_result.stdout + sid_result.stderr)
    if not match:
        raise RuntimeError("Windows could not resolve the MariaDB service SID for data recovery.")
    system, admins, service_sid = "*S-1-5-18", "*S-1-5-32-544", "*" + match.group(0)
    take = command(["takeown.exe", "/F", str(data_root), "/A", "/R", "/D", "Y"], timeout=300)
    if take.returncode:
        raise RuntimeError("Windows could not take ownership of the database files for ACL repair.")
    root = command(["icacls.exe", str(data_root), "/inheritance:r", "/grant:r", f"{system}:(OI)(CI)F", f"{admins}:(OI)(CI)F", f"{service_sid}:(OI)(CI)F"], timeout=120)
    if root.returncode:
        raise RuntimeError("Windows could not apply the MariaDB data-folder permissions.")
    tree = command(["icacls.exe", str(data_root), "/grant", f"{system}:F", f"{admins}:F", f"{service_sid}:F", "/T"], timeout=600)
    if tree.returncode:
        raise RuntimeError("Windows could not repair permissions on all MariaDB database files.")
    log.info("Repaired MariaDB data ACLs for SYSTEM, Administrators, and service SID %s.", match.group(0))


def run_setup(setup: Path, log_path: Path, timeout: int = 900) -> subprocess.CompletedProcess:
    args = [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log_path}"]
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW, check=False)


def restore_database(app_root: Path, backup: Path, log: logging.Logger) -> None:
    service("start", DB_SERVICE, log, allow_failure=True)
    if not wait_service(DB_SERVICE, "RUNNING", 90):
        raise RuntimeError("MariaDB did not start for backup restoration.")
    client_file = write_client_file(load(CONFIG))
    restore = app_root / "mariadb" / "bin" / "mariadb.exe"
    with backup.open("rb") as sql:
        result = subprocess.run(
            [str(restore), f"--defaults-extra-file={client_file}", "--skip-ssl", "--protocol=tcp", "--host=127.0.0.1", "--port=3307"],
            stdin=sql, capture_output=True, timeout=900, creationflags=NO_WINDOW, check=False,
        )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-1500:] or "MariaDB rejected the saved database backup.")
    log.info("Restored database backup %s.", backup)


def prune_backups(keep: int = 5) -> None:
    files = sorted((PROGRAM_DATA / "backups").glob("pre-update-*.sql"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)


def run(job_path: Path) -> int:
    log = logger()
    job = load(job_path)
    app_root = Path(job["app_root"])
    version = str(job["version"])
    previous_version = (app_root / "VERSION").read_text(encoding="ascii").strip()
    if not VERSION_RE.fullmatch(previous_version):
        raise RuntimeError("The installed version file is invalid.")
    setup_path = Path(job["setup_path"])
    rollback_setup = PROGRAM_DATA / "rollback" / f"setup-{previous_version}.exe"
    rollback_log = PROGRAM_DATA / "logs" / f"setup-rollback-{previous_version}.log"
    update_log = PROGRAM_DATA / "logs" / f"setup-update-{version}.log"
    installed = False
    backup = None
    reason = ""
    set_status(state="preparing", message="Creating and verifying a full database backup…", progress=20, maintenance=True)
    try:
        verify_release(setup_path, job)
        config = load(CONFIG)
        if not rollback_setup.is_file():
            raise FileNotFoundError(f"The rollback installer for version {previous_version} is missing. The update was not started.")
        backup, _ = backup_database(app_root, config, previous_version, log)
        set_status(state="updating", message=f"Installing POS version {version}…", progress=45, maintenance=True)
        service("stop", UPDATER_SERVICE, log, allow_failure=True)
        result = run_setup(setup_path, update_log)
        log.info("Update installer exited with code %s.", result.returncode)
        if result.returncode != 0:
            raise RuntimeError(f"The installer exited with code {result.returncode}.")
        set_status(state="updating", message="Waiting for the updated POS to become ready…", progress=85, maintenance=True)
        if not wait_http(version, 210):
            raise RuntimeError("The updated POS did not report the expected version before the startup timeout.")
        installed = True
        rollbacks = PROGRAM_DATA / "rollback"
        rollbacks.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(setup_path, rollbacks / f"setup-{version}.exe")
        set_status(state="ok", message=f"POS updated successfully to version {version}.", progress=100, maintenance=False, update_available=False, last_success=utc_now(), last_result=f"Updated to {version}.")
        server_report(job, "success", version)
        prune_backups()
        log.info("Update to version %s completed.", version)
        return 0
    except Exception as exc:
        reason = str(exc)
        log.exception("Update failed: %s", reason)
        if backup is None:
            set_status(state="ok", message=f"Update cancelled before installation: {reason}", progress=0, maintenance=False, last_result=f"Update failed: {reason}")
            server_report(job, "failed", previous_version, reason)
            return 1
        set_status(state="rolling_back", message=f"Update failed. Restoring version {previous_version} and the database backup…", progress=10, maintenance=True, last_result=f"Update failed: {reason}")
        try:
            service("stop", POS_SERVICE, log, allow_failure=True)
            service("stop", DB_SERVICE, log, allow_failure=True)
            service("stop", UPDATER_SERVICE, log, allow_failure=True)
            result = run_setup(rollback_setup, rollback_log)
            log.info("Rollback installer exited with code %s.", result.returncode)
            service("stop", POS_SERVICE, log, allow_failure=True)
            service("stop", DB_SERVICE, log, allow_failure=True)
            repair_data_acl(PROGRAM_DATA / "data", log)
            restore_database(app_root, backup, log)
            service("start", POS_SERVICE, log, allow_failure=True)
            if not wait_http(previous_version, 210):
                raise RuntimeError("The previous POS version did not become healthy after database restoration.")
            set_status(state="ok", message=f"Update failed and was rolled back. {reason}", progress=100, maintenance=False, update_available=False, blocked_version=version, last_result=f"Rolled back to {previous_version}: {reason}")
            # This detached helper stopped the updater before running Setup.
            service("start", UPDATER_SERVICE, log, allow_failure=True)
            server_report(job, "rolled_back", previous_version, reason)
            log.info("Rollback to version %s completed.", previous_version)
            return 1
        except Exception as rollback_error:
            log.exception("Rollback failed: %s", rollback_error)
            set_status(state="offline", message=f"Automatic rollback needs support: {rollback_error}", progress=100, maintenance=True, last_result=f"Rollback failed: {rollback_error}")
            server_report(job, "failed", previous_version, f"Update failed: {reason}; rollback failed: {rollback_error}")
            return 2
    finally:
        try:
            job_path.unlink()
        except OSError:
            pass


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] != "--job":
        return 2
    return run(Path(sys.argv[2]))
