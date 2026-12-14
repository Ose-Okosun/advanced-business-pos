"""Isolated MariaDB/app smoke test using the staged Windows runtime."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APPLICATION_ROOT = PROJECT_ROOT / "application"
STAGED_MARIADB = PROJECT_ROOT / "installer" / "stage" / "mariadb" / "bin"
APP_VERSION = (APPLICATION_ROOT / "VERSION").read_text(encoding="ascii").strip()
PORT = 13307
ROOT_PASSWORD = "SmokeRoot0123456789"
APP_PASSWORD = "SmokeApp0123456789"
PYTHON_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def run_client(defaults: Path, *arguments: str, sql: str | None = None) -> str:
    command = [
        str(STAGED_MARIADB / "mariadb.exe"),
        f"--defaults-extra-file={defaults}",
        f"--port={PORT}",
        "--protocol=tcp",
        "--skip-ssl",
        *arguments,
    ]
    result = subprocess.run(
        command,
        input=sql.encode("utf-8") if sql is not None else None,
        capture_output=True,
        creationflags=PYTHON_NO_WINDOW,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip() or "MariaDB client failed.")
    return result.stdout.decode("utf-8", "replace")


def main() -> int:
    require((STAGED_MARIADB / "mysqld.exe").is_file(), "Run Build-WindowsInstaller.ps1 first to stage MariaDB.")
    require((STAGED_MARIADB / "mariadb-install-db.exe").is_file(), "The staged database initializer is missing.")

    with tempfile.TemporaryDirectory(prefix="advanced-business-pos-smoke-") as temporary:
        root = Path(temporary)
        data = root / "data"
        data.mkdir()
        template = root / "template.ini"
        template.write_text(f"[mysqld]\nbind-address=127.0.0.1\nport={PORT}\n", encoding="ascii")

        install = subprocess.run(
            [
                str(STAGED_MARIADB / "mariadb-install-db.exe"),
                f"--datadir={data}",
                f"--password={ROOT_PASSWORD}",
                f"--port={PORT}",
                f"--config={template}",
            ],
            capture_output=True,
            creationflags=PYTHON_NO_WINDOW,
            check=False,
        )
        if install.returncode:
            raise RuntimeError((install.stderr + install.stdout).decode("utf-8", "replace").strip())

        root_defaults = root / "root.ini"
        root_defaults.write_text(
            f"[client]\nuser=root\npassword={ROOT_PASSWORD}\nhost=127.0.0.1\nport={PORT}\nprotocol=tcp\nskip-ssl\n",
            encoding="ascii",
        )
        log = (root / "mariadb.log").open("wb")
        server = subprocess.Popen(
            [str(STAGED_MARIADB / "mariadbd.exe"), f"--defaults-file={data / 'my.ini'}", "--console"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=PYTHON_NO_WINDOW,
        )
        try:
            ready = False
            for _ in range(90):
                if server.poll() is not None:
                    log.flush()
                    raise RuntimeError((root / "mariadb.log").read_text(encoding="utf-8", errors="replace"))
                try:
                    run_client(root_defaults, "--batch", "--skip-column-names", "-e", "SELECT 1")
                    ready = True
                    break
                except RuntimeError:
                    time.sleep(1)
            require(ready, "The temporary MariaDB server did not become ready.")

            run_client(
                root_defaults,
                sql=(
                    "CREATE DATABASE shop CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;\n"
                    f"CREATE USER 'shop_app'@'%' IDENTIFIED BY '{APP_PASSWORD}';\n"
                    "GRANT USAGE ON *.* TO 'shop_app'@'%';\n"
                ),
            )
            schema = (APPLICATION_ROOT / "db" / "01-schema.sql").read_text(encoding="utf-8-sig")
            run_client(root_defaults, "--default-character-set=utf8mb4", "--database=shop", sql=schema)
            grants = (APPLICATION_ROOT / "db" / "02-grants.sql").read_text(encoding="utf-8-sig")
            run_client(root_defaults, sql=grants)
            metadata = run_client(
                root_defaults,
                "--batch",
                "--skip-column-names",
                "--database=shop",
                "-e",
                "SELECT (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='shop'), "
                "(SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema='shop' "
                "AND trigger_name='reduce_stock')",
            ).strip()
            require(metadata == "12\t1", f"Expected 12 tables and the reduce_stock trigger; received {metadata!r}.")

            os.environ.update(
                {
                    "DB_HOST": "127.0.0.1",
                    "DB_PORT": str(PORT),
                    "DB_NAME": "shop",
                    "DB_USER": "shop_app",
                    "DB_PASSWORD": APP_PASSWORD,
                    "SECRET_KEY": "smoke-test-session-secret",
                    "PROGRAMDATA": str(root / "programdata"),
                    "SPOOL_DIR": str(root / "spool"),
                }
            )
            sys.path.insert(0, str(APPLICATION_ROOT))
            from app import app

            client = app.test_client()
            health = client.get("/healthz")
            require(health.status_code == 200, f"Health check returned {health.status_code}.")
            require(health.json == {"status": "ok", "version": APP_VERSION}, f"Health response did not report {APP_VERSION}.")
            require(client.get("/setup").status_code == 200, "The first-run setup screen did not open.")
            setup = client.post(
                "/setup",
                data={"shop_name": "Smoke Shop", "name": "Owner", "pin": "1234", "shop_address": "", "shop_phone": ""},
            )
            require(setup.status_code == 302 and setup.location == "/login", "Owner setup did not finish.")
            owner_id = run_client(root_defaults, "--batch", "--skip-column-names", "--database=shop", "-e", "SELECT id FROM staff WHERE role='owner'").strip()
            login = client.post("/login", data={"staff_id": owner_id, "pin": "1234"})
            require(login.status_code == 302, "Owner sign-in failed.")
            updates = client.get("/shop-settings/updates")
            require(updates.status_code == 200 and b"Connect to update server" in updates.data, "The owner update-registration screen did not load.")
            csrf_match = re.search(rb"name='csrf_token' value='([^']+)'", updates.data)
            require(csrf_match is not None, "The update-registration form has no CSRF token.")
            registration = client.post(
                "/shop-settings/updates/register",
                data={"csrf_token": csrf_match.group(1).decode("ascii"), "registration_code": "POS-" + "A" * 32},
            )
            request_file = Path(os.environ["SPOOL_DIR"]) / "registration-request.json"
            require(registration.status_code == 302 and request_file.is_file(), "The owner registration request was not written to the spool.")
            registration_data = json.loads(request_file.read_text(encoding="utf-8"))
            require(registration_data["token"] == "POS-" + "A" * 32 and registration_data["installed_version"] == APP_VERSION, "The registration request did not carry the expected code and version.")
            product = client.post(
                "/addproduct",
                data={"name": "Smoke Product", "barcode": "SMOKE-001", "cost_price": "1.00", "selling_price": "2.00", "stock": "10", "low_stock_level": "2"},
            )
            require(product.status_code == 302, "Adding a product failed.")
            product_id = run_client(root_defaults, "--batch", "--skip-column-names", "--database=shop", "-e", "SELECT id FROM products WHERE barcode='SMOKE-001'").strip()
            home = client.get("/")
            token_match = re.search(rb"name='token' value='([^']+)'", home.data)
            require(home.status_code == 200 and token_match is not None, "The sales screen did not load.")
            client.post("/additem", data={"key": f"p-{product_id}"})
            checkout = client.post("/complete", data={"token": token_match.group(1).decode("ascii"), "payment": "cash"})
            require(checkout.status_code == 302 and checkout.location.startswith("/receipt/"), "Checkout did not complete.")
            receipt = client.get(checkout.location)
            require(receipt.status_code == 200 and b"Receipt #" in receipt.data, "The receipt page did not open.")
            stock = run_client(root_defaults, "--batch", "--skip-column-names", "--database=shop", "-e", f"SELECT stock FROM products WHERE id={product_id}").strip()
            require(stock == "9", f"The stock trigger should reduce stock from 10 to 9; received {stock!r}.")
            print("PASS: MariaDB initialization, schema and trigger, health/setup/sign-in, update registration spool, product checkout, and receipt.")
        finally:
            try:
                run_client(root_defaults, "-e", "SHUTDOWN")
            except Exception:
                pass
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.terminate()
                server.wait(timeout=10)
            log.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"FAIL: {error}", file=sys.stderr)
        raise SystemExit(1)
