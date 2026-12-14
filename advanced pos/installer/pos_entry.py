"""Windows entry point for the Advanced Business POS service and shortcuts."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import datetime as dt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

APP_URL = "http://localhost:5001"
HEALTH_URL = "http://127.0.0.1:5001/healthz"
DB_SERVICE = "AdvancedBusinessPOSMariaDB"
POS_SERVICE = "AdvancedBusinessPOS"
PROGRAM_DATA = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "AdvancedBusinessPOS"
BACKUP_ENTROPY = b"AdvancedBusinessPOS backup v1"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def show_message(message: str, title: str = "Advanced Business POS", error: bool = False) -> None:
    flag = 0x10 if error else 0x40
    ctypes.windll.user32.MessageBoxW(None, message, title, flag)


def command(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace",
        creationflags=NO_WINDOW,
        check=False,
    )


def service_running(name: str) -> bool:
    result = command("sc.exe", "query", name)
    return "RUNNING" in (result.stdout or "")


def start_service(name: str) -> None:
    if not service_running(name):
        result = command("sc.exe", "start", name)
        if result.returncode != 0 and "1056" not in (result.stdout + result.stderr):
            raise RuntimeError(f"Windows could not start the {name} service.")


def wait_for_pos(timeout: int = 180) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=2) as response:
                import json

                body = json.loads(response.read().decode("utf-8"))
                if response.status == 200 and body.get("status") == "ok":
                    return True
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(1)
    return False


def launch() -> int:
    try:
        start_service(DB_SERVICE)
        start_service(POS_SERVICE)
        if not wait_for_pos():
            raise RuntimeError("The POS is still starting. Wait a moment and click its desktop icon again.")
        os.startfile(APP_URL)  # noqa: S606 - open the installed local POS in the default browser.
        return 0
    except Exception as exc:
        show_message(
            f"The POS could not start.\n\n{exc}\n\nMake sure the computer has finished starting, then try again.",
            error=True,
        )
        return 1


def decrypt_backup_password() -> str:
    encrypted = (PROGRAM_DATA / "backup.credential").read_bytes()
    raw_input = (ctypes.c_byte * len(encrypted)).from_buffer_copy(encrypted)
    input_blob = DataBlob(len(encrypted), ctypes.cast(raw_input, ctypes.POINTER(ctypes.c_byte)))
    entropy_buffer = (ctypes.c_byte * len(BACKUP_ENTROPY)).from_buffer_copy(BACKUP_ENTROPY)
    entropy_blob = DataBlob(len(BACKUP_ENTROPY), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_byte)))
    output_blob = DataBlob()
    crypt32 = ctypes.windll.crypt32
    if not crypt32.CryptUnprotectData(
        ctypes.byref(input_blob), None, ctypes.byref(entropy_blob), None, None, 0x1, ctypes.byref(output_blob)
    ):
        raise OSError("Windows could not open the protected backup credentials.")
    try:
        clear = ctypes.string_at(output_blob.pbData, output_blob.cbData)
        return clear.decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(output_blob.pbData)


def backup() -> int:
    try:
        start_service(DB_SERVICE)
        server = Path(sys.executable).resolve().parent.parent
        dump = server / "mariadb" / "bin" / "mariadb-dump.exe"
        if not dump.is_file():
            raise FileNotFoundError("The bundled database backup tool is missing. Repair the POS installation.")

        documents = Path(os.path.expandvars(r"%USERPROFILE%\Documents"))
        backup_dir = documents / "Advanced Business POS Backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
        backup_file = backup_dir / f"Advanced-Business-POS-{stamp}.sql"
        password = decrypt_backup_password()
        with tempfile.TemporaryDirectory(prefix="abpos-backup-") as scratch:
            credential_file = Path(scratch) / "client.ini"
            credential_file.write_text(
                "[client]\n"
                "user=shop_app\n"
                f"password={password}\n"
                "host=127.0.0.1\n"
                "port=3307\n"
                "protocol=tcp\n",
                encoding="ascii",
            )
            result = subprocess.run(
                [
                    str(dump),
                    f"--defaults-extra-file={credential_file}",
                    "--skip-ssl",
                    "--single-transaction",
                    "--skip-lock-tables",
                    "--no-create-info",
                    "--skip-triggers",
                    "--skip-add-locks",
                    "--skip-comments",
                    "--result-file=" + str(backup_file),
                    "shop",
                ],
                capture_output=True,
                text=True,
                encoding="mbcs",
                errors="replace",
                creationflags=NO_WINDOW,
                check=False,
            )
            if result.returncode != 0:
                backup_file.unlink(missing_ok=True)
                detail = (result.stderr or "").strip()
                raise RuntimeError(detail or "MariaDB could not create the backup file.")

        show_message(f"Backup saved to Documents\\Advanced Business POS Backups.\n\n{backup_file.name}")
        return 0
    except Exception as exc:
        show_message(f"The backup could not be created.\n\n{exc}", "Backup failed", error=True)
        return 1


def run_service() -> int:
    log_dir = PROGRAM_DATA / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log = (log_dir / "pos-service.log").open("a", encoding="utf-8", buffering=1)
    sys.stdout = log
    sys.stderr = log
    from waitress import serve

    from app import app

    serve(app, host="0.0.0.0", port=5001, threads=8, ident="AdvancedBusinessPOS")
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        show_message("Use the Advanced Business POS desktop shortcut to open the shop.")
        return 2
    action = sys.argv[1].lower()
    if action == "service":
        return run_service()
    if action == "updater":
        from update_service import main as updater_main

        return updater_main()
    if action == "open":
        return launch()
    if action == "backup":
        return backup()
    show_message("The POS shortcut is not configured correctly. Repair the installation.", error=True)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
