import json
import ipaddress
import socket
import textwrap
import os
from pathlib import Path
import re
import html as htmllib
import secrets
import threading
import time
from markupsafe import escape
from flask import Flask, request, redirect, session, jsonify
import pymysql
from werkzeug.security import generate_password_hash, check_password_hash


def load_windows_config():
    """Load the installer-managed settings when running as a Windows service."""
    if os.name != "nt":
        return
    program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    config_path = os.environ.get(
        "ADVANCED_BUSINESS_POS_CONFIG",
        os.path.join(program_data, "AdvancedBusinessPOS", "config.json"),
    )
    if not os.path.isfile(config_path):
        return
    with open(config_path, encoding="utf-8-sig") as config_file:
        settings = json.load(config_file)
    for name, value in settings.items():
        os.environ.setdefault(str(name), str(value))


load_windows_config()

app = Flask(__name__)
SHOP_NAME = str(escape(os.environ.get("SHOP_NAME", "My Shop")))
SHOP_ADDRESS = str(escape(os.environ.get("SHOP_ADDRESS", "")))
SHOP_PHONE = str(escape(os.environ.get("SHOP_PHONE", "")))
app.secret_key = os.environ.get("SECRET_KEY")
if not app.secret_key:
    raise RuntimeError("SECRET_KEY is missing. Run the Advanced Business POS installer again.")
APP_VERSION = (Path(__file__).resolve().with_name("VERSION").read_text(encoding="ascii").strip())
SPOOL_DIR = os.environ.get(
    "SPOOL_DIR",
    os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "AdvancedBusinessPOS", "spool")
    if os.name == "nt" else "/spool",
)

from markupsafe import escape


def clean(row):
    if row is None:
        return None
    return tuple(str(escape(v)) if isinstance(v, str) else v for v in row)


class SafeCursor(pymysql.cursors.Cursor):
    def fetchone(self):
        return clean(super().fetchone())

    def fetchall(self):
        return [clean(r) for r in super().fetchall()]


def get_db():
    return pymysql.connect(
        cursorclass=SafeCursor,
        host=os.environ.get("DB_HOST", "127.0.0.1" if os.name == "nt" else "mysql"),
        port=int(os.environ.get("DB_PORT", "3307" if os.name == "nt" else "3306")),
        user=os.environ.get("DB_USER", "shop_app"),
        password=os.environ["DB_PASSWORD"],
        database=os.environ.get("DB_NAME", "shop"),
        init_command="SET time_zone = '+01:00'"
    )


def get_shop_settings():
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT setting_key, setting_value FROM shop_settings")
    settings = dict(cur.fetchall())
    db.close()
    return {
        "name": settings.get("name", SHOP_NAME),
        "address": settings.get("address", SHOP_ADDRESS),
        "phone": settings.get("phone", SHOP_PHONE),
    }


def save_shop_settings(cur, name, address, phone):
    values = {
        "name": name,
        "address": address,
        "phone": phone,
    }
    for key, value in values.items():
        cur.execute(
            """INSERT INTO shop_settings (setting_key, setting_value)
               VALUES (%s, %s)
               ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)""",
            (key, value),
        )


DEFAULT_THEME = "#2e7d63"
DEFAULT_THEME_DARK = "#246650"
THEME_PRESETS = {
    "green": {"label": "Green (default)", "day": {"accent": "#2E7D63", "hover": "#246650", "pill": "#E4EFE9", "canvas": "#F7F8F6"}, "night": {"accent": "#3D997B", "hover": "#49AE8D", "pill": "#253831", "canvas": "#121715"}},
    "blue": {"label": "Ocean Blue", "day": {"accent": "#2B6CB0", "hover": "#22568E", "pill": "#E3EDF7", "canvas": "#F6F8FA"}, "night": {"accent": "#4A90E2", "hover": "#63A4EE", "pill": "#1E3147", "canvas": "#121519"}},
    "amber": {"label": "Warm Amber", "day": {"accent": "#B7791F", "hover": "#975A16", "pill": "#F7EEDB", "canvas": "#FAF8F4"}, "night": {"accent": "#D69E2E", "hover": "#E2AE46", "pill": "#362C19", "canvas": "#181612"}},
    "terracotta": {"label": "Terracotta", "day": {"accent": "#C05621", "hover": "#9C4216", "pill": "#F5E6DF", "canvas": "#FAF7F5"}, "night": {"accent": "#E07A4B", "hover": "#EB8E63", "pill": "#36231A", "canvas": "#181412"}},
    "crimson": {"label": "Crimson Clay", "day": {"accent": "#A83848", "hover": "#892B39", "pill": "#F5E3E6", "canvas": "#FAF6F7"}, "night": {"accent": "#D45D6E", "hover": "#E07584", "pill": "#381F23", "canvas": "#181314"}},
    "rosewood": {"label": "Rosewood", "day": {"accent": "#B55464", "hover": "#94414F", "pill": "#F6E6E9", "canvas": "#FAF7F8"}, "night": {"accent": "#D97787", "hover": "#E38D9B", "pill": "#382226", "canvas": "#181415"}},
    "brown": {"label": "Cocoa Brown", "day": {"accent": "#74422B", "hover": "#5C3320", "pill": "#EFE6E1", "canvas": "#F9F7F5"}, "night": {"accent": "#A66E53", "hover": "#B88167", "pill": "#30231D", "canvas": "#171412"}},
    "slate": {"label": "Warm Slate", "day": {"accent": "#4A5568", "hover": "#2D3748", "pill": "#E8EBEF", "canvas": "#F7F8F9"}, "night": {"accent": "#94A3B8", "hover": "#B0BDCE", "pill": "#252C36", "canvas": "#131518"}},
}

HEX_COLOUR = re.compile(r"#[0-9a-f]{6}")


def valid_hex(value):
    return bool(HEX_COLOUR.fullmatch(value or ""))


def _luminance(hex_colour):
    channels = []
    for i in (1, 3, 5):
        c = int(hex_colour[i:i + 2], 16) / 255
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def readable_with_white(hex_colour):
    """White text on this colour must have a contrast ratio of at least 3."""
    return 1.05 / (_luminance(hex_colour) + 0.05) >= 3


def theme_dark(hex_colour):
    if hex_colour == DEFAULT_THEME:
        return DEFAULT_THEME_DARK
    return "#" + "".join("%02x" % int(int(hex_colour[i:i + 2], 16) * 0.65) for i in (1, 3, 5))


def get_theme():
    """Saved main colour, or the default green if none/invalid/database unavailable."""
    try:
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT setting_value FROM shop_settings WHERE setting_key = 'theme_color'")
        row = cur.fetchone()
        db.close()
        if row and valid_hex(row[0]):
            return row[0]
    except Exception:
        pass
    return DEFAULT_THEME


LEGACY_THEME_CHOICES = {
    "#1a7f37": "green", "#1d4ed8": "blue", "#0f766e": "green",
    "#78350f": "brown", "#475569": "slate",
}


def get_theme_settings():
    defaults = {"theme_color": DEFAULT_THEME, "theme_choice": "green"}
    try:
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT setting_key, setting_value FROM shop_settings WHERE setting_key IN ('theme_color', 'theme_choice')")
        values = dict(cur.fetchall())
        db.close()
        color = values.get("theme_color", DEFAULT_THEME).lower()
        choice = values.get("theme_choice", "")
        if choice not in THEME_PRESETS and choice != "custom":
            choice = next((key for key, preset in THEME_PRESETS.items() if preset["day"]["accent"].lower() == color), LEGACY_THEME_CHOICES.get(color, "custom"))
        return {"theme_color": color if valid_hex(color) else DEFAULT_THEME, "theme_choice": choice}
    except Exception:
        return defaults


def accent_text(hex_colour):
    return "#FFFFFF" if readable_with_white(hex_colour.lower()) else "#17211C"


def get_theme_tokens(choice=None, color=None):
    selection = get_theme_settings()
    choice = choice or selection["theme_choice"]
    color = (color or selection["theme_color"]).lower()
    if choice in THEME_PRESETS:
        return THEME_PRESETS[choice]
    hover = theme_dark(color)
    night = "#" + "".join(f"{min(255, int(color[i:i+2], 16) + 28):02x}" for i in (1, 3, 5))
    return {"label": "Custom", "day": {"accent": color, "hover": hover, "pill": "#E4EFE9", "canvas": "#F7F8F6"},
            "night": {"accent": night, "hover": "#49AE8D", "pill": "#253831", "canvas": "#121715"}}


def get_printer_settings():
    values = {"printer_connection": "none", "printer_ip": "", "printer_port": "9100",
              "printer_paper_width": "80mm", "auto_print_receipt": "1"}
    try:
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT setting_key, setting_value FROM shop_settings WHERE setting_key IN ('printer_connection','printer_ip','printer_port','printer_paper_width','auto_print_receipt')")
        values.update(dict(cur.fetchall()))
        db.close()
    except Exception:
        pass
    if values["printer_connection"] not in ("none", "wifi", "usb"):
        values["printer_connection"] = "none"
    if values["printer_paper_width"] not in ("58mm", "80mm"):
        values["printer_paper_width"] = "80mm"
    try:
        port = int(values["printer_port"])
        values["printer_port"] = str(port if 1 <= port <= 65535 else 9100)
    except (TypeError, ValueError):
        values["printer_port"] = "9100"
    values["auto_print_receipt"] = str(values["auto_print_receipt"]).lower() in ("1", "true", "yes", "on")
    return values


_PRINTER_DEFAULTS_READY = False
_PRINTER_DEFAULTS_LOCK = threading.Lock()


def ensure_printer_defaults():
    """Idempotently add defaults for existing shops; never overwrite saved values."""
    global _PRINTER_DEFAULTS_READY
    if _PRINTER_DEFAULTS_READY:
        return
    with _PRINTER_DEFAULTS_LOCK:
        if _PRINTER_DEFAULTS_READY:
            return
        db = get_db()
        cur = db.cursor()
        cur.executemany("INSERT IGNORE INTO shop_settings (setting_key, setting_value) VALUES (%s, %s)", [
            ("printer_connection", "none"), ("printer_ip", ""), ("printer_port", "9100"),
            ("printer_paper_width", "80mm"), ("auto_print_receipt", "1"),
        ])
        db.commit()
        db.close()
        _PRINTER_DEFAULTS_READY = True


def receipt_data(sale_id):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT sales.sale_time, staff.name, sales.voided, sales.payment_type, sales.customer_id FROM sales JOIN staff ON sales.staff_id=staff.id WHERE sales.id=%s", (sale_id,))
    sale = cur.fetchone()
    if not sale:
        db.close()
        return None
    cur.execute("SELECT product_id, pack_id, quantity, price FROM sale_items WHERE sale_id=%s AND quantity>0", (sale_id,))
    items = []
    total = 0
    for product_id, pack_id, qty, price in cur.fetchall():
        if pack_id:
            cur.execute("SELECT pack_name FROM product_packs WHERE id=%s", (pack_id,))
        else:
            cur.execute("SELECT name FROM products WHERE id=%s", (product_id,))
        item_name = cur.fetchone()[0]
        line_total = qty * price
        total += line_total
        items.append({"name": item_name, "qty": qty, "price": price, "total": line_total})
    customer = ""
    if sale[4]:
        cur.execute("SELECT name FROM customers WHERE id=%s", (sale[4],))
        row = cur.fetchone()
        customer = row[0] if row else ""
    db.close()
    return {"sale_id": sale_id, "time": str(sale[0]), "cashier": sale[1], "voided": bool(sale[2]),
            "payment": sale[3], "customer": customer, "items": items, "total": total, "shop": get_shop_settings()}


def escpos_receipt(data, paper_width="80mm"):
    width = 32 if paper_width == "58mm" else 48
    out = ["\x1b@", "\x1ba\x01", data["shop"]["name"], "\x1ba\x00"]
    if data["shop"].get("address"):
        out.append(data["shop"]["address"])
    if data["shop"].get("phone"):
        out.append("Tel: " + data["shop"]["phone"])
    out += ["-" * width, f"Receipt #{data['sale_id']}", data["time"], "Cashier: " + data["cashier"], "Payment: " + data["payment"].upper()]
    if data.get("customer"):
        out.append("Customer: " + data["customer"])
    out.append("-" * width)
    for item in data["items"]:
        name = str(item["name"])
        out.extend(textwrap.wrap(name, width) or [""])
        line = f"{item['qty']} x {item['price']} = {item['total']}"
        out.append(line[:width])
    out += ["-" * width, f"TOTAL: {data['total']}", "Thank you!", "", "", "", "\x1dV\x00"]
    return "\n".join(out).encode("ascii", "replace")


def send_wifi_bytes(host, port, payload, timeout=4):
    """Send one ESC/POS job; return false on connection, timeout or write errors."""
    try:
        with socket.create_connection((host, int(port)), timeout=max(3, min(5, timeout))) as sock:
            sock.settimeout(max(3, min(5, timeout)))
            sock.sendall(payload)
        return True
    except (OSError, ValueError, socket.timeout):
        app.logger.warning("Receipt printer could not be reached at the configured network address")
        return False


def print_test_receipt_html(width):
    data = {"sale_id": "TEST", "time": "Printer test", "cashier": "POS", "payment": "TEST", "customer": "",
            "items": [{"name": "Test item", "qty": 1, "price": "1.00", "total": "1.00"}], "total": "1.00",
            "shop": get_shop_settings()}
    return receipt_html(data, width, auto_print=True)


def receipt_html(data, width="80mm", auto_print=False, printer_warning=False):
    width = width if width in ("58mm", "80mm") else "80mm"
    rows = "".join(f"<tr><td>{escape(str(item['name']))}</td><td>{item['qty']}</td><td>{item['price']}</td><td>{item['total']}</td></tr>" for item in data["items"])
    customer = f"<p>Customer: {escape(data['customer'])}</p>" if data.get("customer") else ""
    warning = "<p class='printer-warning'>Sale saved, but the network printer could not be reached. You can retry with Print.</p>" if printer_warning else ""
    auto_script = "<script>window.addEventListener('load',function(){window.print()})</script>" if auto_print else ""
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Receipt #{escape(str(data['sale_id']))}</title><style>@page{{size:{width} auto;margin:2mm}}*{{box-sizing:border-box}}body{{font:12px/1.35 ui-monospace,monospace;width:calc({width} - 4mm);max-width:100%;margin:0 auto;color:#111}}h1{{font-size:16px;text-align:center;margin:4px 0}}p{{margin:4px 0}}table{{width:100%;border-collapse:collapse;font-size:11px}}th,td{{text-align:left;padding:3px 1px;border-bottom:1px dashed #999}}th:nth-child(n+2),td:nth-child(n+2){{text-align:right}}.total{{text-align:right;font-size:16px;font-weight:700;margin:10px 0}}.printer-warning{{background:#fff1f0;padding:5px;border:1px solid #b42318}}.receipt-footer{{text-align:center;padding-bottom:10mm}}@media print{{.noprint{{display:none!important}}body{{width:calc({width} - 4mm)}}.receipt-footer{{padding-bottom:12mm}}}}</style></head><body>"
            f"<h1>{escape(data['shop']['name'])}</h1><p style='text-align:center'>{escape(data['shop'].get('address',''))}<br>{escape(data['shop'].get('phone',''))}</p>"
            f"<p>Receipt #{escape(str(data['sale_id']))}<br>{escape(data['time'])}<br>Cashier: {escape(data['cashier'])}<br>Payment: {escape(data['payment']).upper()}</p>"
            f"{customer}{warning}<table><thead><tr><th>Item</th><th>Qty</th><th>Price</th><th>Total</th></tr></thead><tbody>{rows}</tbody></table>"
            f"{'<h2 class=voided>VOIDED</h2>' if data.get('voided') else ''}<p class='total'>Total: {escape(str(data['total']))}</p><p class='receipt-footer'>Thank you!</p>"
            f"<p class='noprint'><button onclick='window.print()'>Print</button> <a href='/'>New Sale</a></p>{auto_script}</body></html>")


def save_setting(cur, key, value):
    cur.execute(
        """INSERT INTO shop_settings (setting_key, setting_value)
           VALUES (%s, %s)
           ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value)""",
        (key, value),
    )


@app.route("/healthz")
def healthz():
    try:
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        db.close()
    except Exception:
        return Response(json.dumps({"status": "error"}), status=503, mimetype="application/json")
    return Response(json.dumps({"status": "ok", "version": APP_VERSION}), mimetype="application/json")


@app.route("/products")
def products():
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id, name, stock FROM products")
    rows = cur.fetchall()
    db.close()
    return "<br>".join(f"{r[0]} - {r[1]} - {r[2]} in stock" for r in rows)


def cart_snapshot(cart):
    db = get_db()
    cur = db.cursor()
    rows = ""
    total = 0
    for key, qty in cart.items():
        kind, item_id = key.split("-")
        if kind == "p":
            cur.execute("SELECT name, selling_price FROM products WHERE id = %s", (item_id,))
        else:
            cur.execute("SELECT pack_name, pack_price FROM product_packs WHERE id = %s", (item_id,))
        item = cur.fetchone()
        if item is None:
            continue
        name, price = item
        line = qty * price
        total += line
        rows += (f"<tr><td>{name}</td><td><a class='qty-adjuster qty-decrease' aria-label='Decrease quantity' href='/qty/{key}/{qty - 1}'>−</a> "
                 f"<form method='post' action='/setqty' style='display:inline'><input type='hidden' name='key' value='{key}'>"
                 f"<input type='number' name='qty' value='{qty}' min='0' style='width:60px'><button type='submit'>Set</button></form> "
                 f"<a class='qty-adjuster qty-increase' aria-label='Increase quantity' href='/qty/{key}/{qty + 1}'>+</a></td><td>{price}</td><td>{line}</td>"
                 f"<td><a href='/qty/{key}/0' class='remove-item'>Remove</a></td></tr>")
    db.close()
    return rows, total


def cart_empty_row():
    return "<tr><td colspan='5' style='padding:0;border:0'><div class='empty-state'><div class='empty-state-icon' aria-hidden='true'>🛒</div><p>No items in cart yet</p><span>Scan a barcode or search for an item above to begin</span></div></td></tr>"


@app.route("/")
def home():
    cart = session.get("cart", {})
    if "token" not in session:
        session["token"] = secrets.token_hex(8)
    rows, total = cart_snapshot(cart)
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id, name FROM customers ORDER BY name")
    cust_options = "".join(f"<option value='{c[0]}'>{c[1]}</option>" for c in cur.fetchall())
    db.close()
    html = ("<div class='page-header'><h1 class='page-title'>New Sale</h1>"
            f"<p class='page-subtitle'>Logged in as {session['name']} · Ready to scan</p></div>")
    for key, message in (("notfound", "Barcode not found"), ("nocustomer", "Choose a customer for an owing sale"), ("nostock", "Not enough stock for that item")):
        if request.args.get(key):
            html += f"<p class='page-alert' role='alert'>{message}</p>"
    html += "<div class='pos-grid'><div class='left-stack'>"
    html += "<section class='card'><h2 class='summary-title'>Add items</h2>"
    html += "<form method='post' action='/scan' class='search-bar-form' id='barcodeScanForm'><div class='input-wrapper'><input id='barcodeInput' class='text-input' name='barcode' placeholder='Scan barcode, then press Enter' autofocus autocomplete='off'><button class='btn btn-primary' type='submit'>Add item</button></div></form>"
    html += "<div id='scanToast' class='scan-toast' role='status' aria-live='polite'></div>"
    html += "<form method='get' action='/find' class='search-bar-form'><div class='input-wrapper'><input class='text-input' name='q' placeholder='Search item by name' autocomplete='off'><button class='btn btn-primary' type='submit'>Search</button></div></form></section>"
    html += "<section class='card cart-card'><table class='cart-table'><thead><tr><th>Item</th><th>Qty</th><th>Price</th><th>Total</th><th></th></tr></thead><tbody id='cartTableBody'>"
    html += rows or cart_empty_row()
    html += "</tbody></table></section></div>"
    html += "<aside class='card'><h2 class='summary-title'>Checkout Summary</h2>"
    html += f"<div class='total-box'><span class='total-label'>Total</span><span class='total-amount tabular-nums' id='cartTotalDisplay'>{total}</span></div>"
    html += "<form method='post' action='/complete' onsubmit=\"this.querySelector('button').disabled=true\"><input type='hidden' name='token' value='" + session["token"] + "'>"
    html += "<div class='form-group'><label class='form-label' for='payment'>Payment method</label><select id='payment' name='payment' class='select-input'><option value='cash'>Cash</option><option value='transfer'>Bank transfer</option><option value='pos'>POS / Card</option><option value='owing'>Customer credit (owing)</option></select></div>"
    html += "<div class='form-group'><label class='form-label' for='customer_id'>Customer if owing</label><select id='customer_id' name='customer_id' class='select-input'><option value=''>— None —</option>" + cust_options + "</select></div>"
    html += "<button type='submit' class='btn btn-primary btn-block'>Complete sale</button></form><a class='btn btn-ghost-danger' href='/clear'>Clear cart</a></aside></div>"
    return html


@app.route("/scan", methods=["POST"])
def scan():
    code = request.form.get("barcode", "").strip()
    wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.accept_mimetypes.best == "application/json"
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id FROM products WHERE barcode = %s", (code,))
    row = cur.fetchone()
    key = f"p-{row[0]}" if row else None
    if not row:
        cur.execute("SELECT id FROM product_packs WHERE barcode = %s", (code,))
        row = cur.fetchone()
        key = f"k-{row[0]}" if row else None
    if not key:
        db.close()
        return (jsonify(ok=False, message="Barcode not found"), 404) if wants_json else redirect("/?notfound=1")
    cart = session.get("cart", {})
    kind, item_id = key.split("-")
    if kind == "p":
        product_id, per = int(item_id), 1
    else:
        cur.execute("SELECT product_id, units_per_pack FROM product_packs WHERE id = %s", (item_id,))
        product_id, per = cur.fetchone()
    cur.execute("SELECT stock FROM products WHERE id = %s", (product_id,))
    stock = cur.fetchone()[0]
    in_cart = 0
    for existing_key, qty in cart.items():
        existing_kind, existing_id = existing_key.split("-")
        if existing_kind == "p":
            if int(existing_id) == product_id:
                in_cart += qty
        else:
            cur.execute("SELECT product_id, units_per_pack FROM product_packs WHERE id = %s", (existing_id,))
            pack_row = cur.fetchone()
            if pack_row and pack_row[0] == product_id:
                in_cart += qty * pack_row[1]
    db.close()
    if in_cart + per > stock:
        return (jsonify(ok=False, message="Not enough stock for that item"), 409) if wants_json else redirect("/?nostock=1")
    cart[key] = cart.get(key, 0) + 1
    session["cart"] = cart
    if wants_json:
        rows, total = cart_snapshot(cart)
        return jsonify(ok=True, rows=rows or cart_empty_row(), total=str(total), message="Item added")
    return redirect("/")


@app.route("/api/barcode-lookup")
def barcode_lookup():
    code = request.args.get("barcode", "").strip()
    if not code or len(code) > 50:
        return jsonify(found=False)
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id FROM products WHERE barcode=%s", (code,))
    row = cur.fetchone()
    if not row:
        cur.execute("SELECT id FROM product_packs WHERE barcode=%s", (code,))
        row = cur.fetchone()
    db.close()
    return jsonify(found=bool(row))


@app.route("/clear")
def clear():
    session["cart"] = {}
    return redirect("/")


SALE_LOCK = threading.Lock()
DONE_SALES = {}


@app.route("/complete", methods=["POST"])
def complete():
    cart = session.get("cart", {})
    if not cart:
        return redirect("/")
    token = request.form.get("token", "")
    if not token or token != session.get("token"):
        return redirect("/")
    with SALE_LOCK:
        if token in DONE_SALES:
            sale_id = DONE_SALES[token]
            session["cart"] = {}
            session.pop("token", None)
            return redirect(f"/receipt/{sale_id}")
        staff_id = session["staff_id"]
        db = get_db()
        cur = db.cursor()
        pay = request.form.get("payment", "cash")
        if pay not in ("cash", "transfer", "pos", "owing"):
            pay = "cash"
        customer_id = request.form.get("customer_id") or None
        if pay == "owing" and not customer_id:
            db.close()
            return redirect("/?nocustomer=1")
        if pay != "owing":
            customer_id = None
        if customer_id is not None:
            cur.execute("SELECT id FROM customers WHERE id = %s", (customer_id,))
            if cur.fetchone() is None:
                db.close()
                return redirect("/?nocustomer=1")
        for key in list(cart):
            kind, item_id = key.split("-")
            table = "products" if kind == "p" else "product_packs"
            cur.execute(f"SELECT id FROM {table} WHERE id = %s", (item_id,))
            if cur.fetchone() is None:
                db.close()
                session["cart"] = {}
                return redirect("/")
        needed = {}
        for key, quantity in cart.items():
            kind, item_id = key.split("-")
            if kind == "p":
                product_id, per = int(item_id), 1
            else:
                cur.execute("SELECT product_id, units_per_pack FROM product_packs WHERE id = %s", (item_id,))
                product_id, per = cur.fetchone()
            needed[product_id] = needed.get(product_id, 0) + quantity * per
        for product_id in sorted(needed):
            cur.execute("SELECT stock FROM products WHERE id = %s FOR UPDATE", (product_id,))
            if cur.fetchone()[0] < needed[product_id]:
                db.rollback()
                db.close()
                return redirect("/?nostock=1")
        # The existing InnoDB reduce_stock trigger decrements stock when each
        # sale_item is inserted. Keep these product row locks until commit so
        # concurrent checkouts cannot pass the same stock check; any later error
        # rolls back both sale rows and trigger-driven stock changes.
        cur.execute("INSERT INTO sales (staff_id, payment_type, customer_id) VALUES (%s, %s, %s)", (staff_id, pay, customer_id))
        sale_id = cur.lastrowid
        audit_action(cur, "sale_completed", f"sale #{sale_id}; payment={pay}")
        if pay == "owing":
            audit_action(cur, "credit_sale", f"sale #{sale_id}; customer_id={customer_id}")
        for key, quantity in cart.items():
            kind, item_id = key.split("-")
            if kind == "p":
                cur.execute("SELECT selling_price FROM products WHERE id = %s", (item_id,))
                price = cur.fetchone()[0]
                product_id, pack_id, units = item_id, None, quantity
            else:
                cur.execute("SELECT product_id, pack_price, units_per_pack FROM product_packs WHERE id = %s", (item_id,))
                product_id, price, per_pack = cur.fetchone()
                pack_id, units = item_id, quantity * per_pack
            cur.execute("SELECT cost_price FROM products WHERE id = %s", (product_id,))
            unit_cost = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO sale_items (sale_id, product_id, pack_id, quantity, units_sold, price, unit_cost) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (sale_id, product_id, pack_id, quantity, units, price, unit_cost),
            )
        db.commit()
        db.close()
        DONE_SALES[token] = sale_id
        if len(DONE_SALES) > 200:
            DONE_SALES.pop(next(iter(DONE_SALES)))
    session["cart"] = {}
    session.pop("token", None)
    printer = get_printer_settings()
    if printer["auto_print_receipt"] and printer["printer_connection"] == "wifi":
        try:
            data = receipt_data(sale_id)
            sent = bool(data and send_wifi_bytes(printer["printer_ip"], printer["printer_port"], escpos_receipt(data, printer["printer_paper_width"]), timeout=4))
        except Exception:
            app.logger.exception("Sale was saved, but receipt printing failed")
            sent = False
        return redirect(f"/receipt/{sale_id}" + ("" if sent else "?printer_error=1"))
    if printer["auto_print_receipt"] and printer["printer_connection"] == "usb":
        return redirect(f"/receipt/{sale_id}?print=1")
    return redirect(f"/receipt/{sale_id}")


@app.route("/reports")
def reports():
    db = get_db()
    cur = db.cursor()
    cur.execute(
        "SELECT SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id WHERE sales.voided = 0 AND sales.sale_time >= CURDATE()"
    )
    total = cur.fetchone()[0] or 0
    cur.execute(
        "SELECT staff.name, SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "JOIN staff ON sales.staff_id = staff.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= CURDATE() GROUP BY staff.name"
    )
    by_staff = cur.fetchall()
    cur.execute("SELECT name, stock FROM products WHERE stock <= low_stock_level")
    low = cur.fetchall()
    db.close()
    html = "<h2>Reports</h2><p><a href='/'>New Sale</a> | <a href='/reports/range'>Report by date</a> | <a href='/shop-settings'>Shop Settings</a></p>"
    html += f"<h3>Today's sales</h3><p>{total}</p><h3>Sales by staff today</h3>"
    for person in by_staff:
        html += f"{person[0]} - {person[1]}<br>"
    html += "<h3>Low stock</h3>"
    for item in low:
        html += f"{item[0]} - {item[1]} left<br>"
    return html


@app.route("/restock", methods=["GET", "POST"])
def restock():
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        kind, item_id = request.form["item"].split("-")
        try:
            qty = int(request.form["quantity"])
        except ValueError:
            qty = 0
        if qty < 1:
            db.close()
            return redirect("/restock?bad=1")
        if kind == "p":
            cur.execute("SELECT name FROM products WHERE id = %s", (item_id,))
            row = cur.fetchone()
            if row is None:
                db.close()
                return redirect("/restock?bad=1")
            cur.execute("UPDATE products SET stock = stock + %s WHERE id = %s", (qty, item_id))
            log_action(cur, "restock", f"{row[0]}: +{qty}")
        else:
            cur.execute(
                "SELECT product_packs.product_id, product_packs.units_per_pack, product_packs.pack_name FROM product_packs WHERE id = %s",
                (item_id,),
            )
            row = cur.fetchone()
            if row is None:
                db.close()
                return redirect("/restock?bad=1")
            product_id, per_pack, pack_name = row
            cur.execute("UPDATE products SET stock = stock + %s WHERE id = %s", (qty * per_pack, product_id))
            log_action(cur, "restock", f"{pack_name} x{qty} (+{qty * per_pack} units)")
        db.commit()
        db.close()
        return redirect("/restock?done=1")
    cur.execute("SELECT id, name FROM products")
    products = cur.fetchall()
    cur.execute("SELECT id, pack_name FROM product_packs")
    packs = cur.fetchall()
    db.close()
    options = ""
    for p in products:
        options += f"<option value='p-{p[0]}'>{p[1]}</option>"
    for k in packs:
        options += f"<option value='k-{k[0]}'>{k[1]}</option>"
    html = "<h2>Add Stock</h2><p><a href='/'>New Sale</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Stock added</p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>Quantity must be a whole number of 1 or more</p>"
    html += f"<form method='post'>Item: <select name='item'>{options}</select> "
    html += "Quantity: <input type='number' name='quantity' value='1' min='1'> <button type='submit'>Add</button></form>"
    return html


@app.route("/addproduct", methods=["GET", "POST"])
def addproduct():
    if request.method == "POST":
        name = request.form["name"].strip()
        barcode = request.form["barcode"].strip() or None
        db = get_db()
        cur = db.cursor()
        try:
            cur.execute(
                "INSERT INTO products (name, barcode, cost_price, selling_price, stock, low_stock_level) VALUES (%s, %s, %s, %s, %s, %s)",
                (name, barcode, request.form["cost_price"], request.form["selling_price"], request.form["stock"], request.form["low_stock_level"]),
            )
            db.commit()
            result = "done"
        except pymysql.err.IntegrityError:
            result = "dup"
        db.close()
        return redirect(f"/addproduct?{result}=1")
    html = "<h2>Add Product</h2><p><a href='/'>New Sale</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Product added</p>"
    if request.args.get("dup"):
        html += "<p style='color:red'>That barcode already exists</p>"
    html += "<form method='post'>"
    html += "Name: <input name='name' required><br><br>"
    html += "Barcode: <input name='barcode' autocomplete='off' data-enter-advance><br><br>"
    html += "Cost price: <input type='number' step='0.01' name='cost_price' required><br><br>"
    html += "Selling price: <input type='number' step='0.01' name='selling_price' required><br><br>"
    html += "Starting stock: <input type='number' name='stock' value='0' min='0'><br><br>"
    html += "Low stock warning at: <input type='number' name='low_stock_level' value='10' min='0'><br><br>"
    html += "<button type='submit'>Add product</button></form>"
    return html


@app.route("/addpack", methods=["GET", "POST"])
def addpack():
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        barcode = request.form["barcode"].strip() or None
        try:
            cur.execute(
                "INSERT INTO product_packs (product_id, pack_name, units_per_pack, pack_price, barcode) VALUES (%s, %s, %s, %s, %s)",
                (request.form["product_id"], request.form["pack_name"].strip(), request.form["units_per_pack"], request.form["pack_price"], barcode),
            )
            log_action(cur, "pack_added", request.form["pack_name"].strip())
            db.commit()
            result = "done"
        except pymysql.err.IntegrityError:
            result = "dup"
        db.close()
        return redirect(f"/addpack?{result}=1")
    cur.execute("SELECT id, name FROM products")
    products = cur.fetchall()
    db.close()
    options = ""
    for p in products:
        options += f"<option value='{p[0]}'>{p[1]}</option>"
    html = "<h2>Add Pack</h2><p><a href='/'>New Sale</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Pack added</p>"
    if request.args.get("dup"):
        html += "<p style='color:red'>That barcode already exists</p>"
    html += "<form method='post'>"
    html += f"Product: <select name='product_id'>{options}</select><br><br>"
    html += "Pack name: <input name='pack_name' required><br><br>"
    html += "Bottles/items in pack: <input type='number' name='units_per_pack' min='2' required><br><br>"
    html += "Pack price: <input type='number' step='0.01' name='pack_price' required><br><br>"
    html += "Pack barcode: <input name='barcode' autocomplete='off' data-enter-advance><br><br>"
    html += "<button type='submit'>Add pack</button></form>"
    return html


@app.route("/receipt/<int:sale_id>")
def receipt(sale_id):
    data = receipt_data(sale_id)
    if not data:
        return redirect("/")
    if session.get("role") == "cashier":
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT staff_id FROM sales WHERE id=%s", (sale_id,))
        owner = cur.fetchone()
        db.close()
        if not owner or owner[0] != session.get("staff_id"):
            return Response("You can only view your own receipts.", status=403, mimetype="text/plain")
    printer = get_printer_settings()
    return receipt_html(data, printer["printer_paper_width"], auto_print=request.args.get("print") == "1",
                        printer_warning=request.args.get("printer_error") == "1")


@app.route("/inventory")
def inventory():
    db = get_db()
    cur = db.cursor()
    show_cost = session.get("role") == "owner"
    cur.execute("SELECT id, name, barcode, cost_price, selling_price, stock, low_stock_level FROM products")
    rows = ""
    for r in cur.fetchall():
        color = " style='color:red'" if r[5] <= r[6] else ""
        cost_cell = f"<td>{r[3]}</td>" if show_cost else ""
        actions = f"<td><a href='/edit/{r[0]}'>Edit</a> | <a href='/delete/{r[0]}'>Delete</a></td>" if show_cost else ""
        rows += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2] or ''}</td>{cost_cell}<td>{r[4]}</td><td{color}>{r[5]}</td><td>{r[6]}</td>{actions}</tr>"
    cur.execute(
        "SELECT product_packs.id, product_packs.pack_name, products.name, product_packs.units_per_pack, product_packs.pack_price "
        "FROM product_packs JOIN products ON product_packs.product_id = products.id ORDER BY product_packs.pack_name"
    )
    pack_list = cur.fetchall()
    db.close()
    html = "<h2>Inventory</h2><p><a href='/'>New Sale</a></p>"
    html += "<table border='1' cellpadding='6'><tr><th>ID</th><th>Name</th><th>Barcode</th>" + ("<th>Cost</th>" if show_cost else "") + "<th>Price</th><th>Stock</th><th>Low at</th>" + ("<th></th>" if show_cost else "") + "</tr>" + rows + "</table>"
    html += "<p>Red = stock is at or below its low-stock level</p>"
    html += "<h3>Packs</h3><table><tr><th>Pack</th><th>Of product</th><th>Items</th><th>Price</th><th></th></tr>"
    for k in pack_list:
        html += f"<tr><td>{k[1]}</td><td>{k[2]}</td><td>{k[3]}</td><td>{k[4]}</td><td><a href='/editpack/{k[0]}'>Edit</a> | <a href='/deletepack/{k[0]}'>Delete</a></td></tr>"
    html += "</table>"
    return html


@app.route("/edit/<int:product_id>", methods=["GET", "POST"])
def edit(product_id):
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        cur.execute("SELECT name, cost_price, selling_price, low_stock_level FROM products WHERE id = %s", (product_id,))
        old = cur.fetchone()
        cur.execute(
            "UPDATE products SET name = %s, cost_price = %s, selling_price = %s, low_stock_level = %s WHERE id = %s",
            (request.form["name"].strip(), request.form["cost_price"], request.form["selling_price"], request.form["low_stock_level"], product_id),
        )
        if old:
            log_action(
                cur,
                "edit_product",
                f"{old[0]}: cost {old[1]} to {request.form['cost_price']}, price {old[2]} to {request.form['selling_price']}, "
                f"low level {old[3]} to {request.form['low_stock_level']}, name now {request.form['name'].strip()}",
            )
        db.commit()
        db.close()
        return redirect("/inventory")
    cur.execute("SELECT name, cost_price, selling_price, low_stock_level FROM products WHERE id = %s", (product_id,))
    p = cur.fetchone()
    db.close()
    if not p:
        return redirect("/inventory")
    html = f"<h2>Edit Product {product_id}</h2><p><a href='/inventory'>Back to Inventory</a></p><form method='post'>"
    html += f"Name: <input name='name' value=\"{p[0]}\" required><br><br>"
    html += f"Cost price: <input type='number' step='0.01' name='cost_price' value='{p[1]}' required><br><br>"
    html += f"Selling price: <input type='number' step='0.01' name='selling_price' value='{p[2]}' required><br><br>"
    html += f"Low stock warning at: <input type='number' name='low_stock_level' value='{p[3]}' min='0'><br><br>"
    html += "<button type='submit'>Save</button></form>"
    return html


_RBAC_READY = False
_RBAC_LOCK = threading.Lock()

def ensure_rbac_schema():
    """Ensure an active owner exists after numbered migrations have run as database root."""
    global _RBAC_READY
    if _RBAC_READY:
        return
    with _RBAC_LOCK:
        if _RBAC_READY:
            return
        db = get_db()
        cur = db.cursor()
        cur.execute("UPDATE staff SET role='cashier' WHERE role IS NULL OR role NOT IN ('cashier','manager','owner')")
        cur.execute("SELECT id FROM staff WHERE active=1 AND role='owner' ORDER BY id LIMIT 1")
        if not cur.fetchone():
            cur.execute("SELECT id FROM staff WHERE active=1 ORDER BY id LIMIT 1")
            candidate = cur.fetchone()
            if candidate:
                cur.execute("UPDATE staff SET role='owner' WHERE id=%s", (candidate[0],))
        db.commit()
        db.close()
        _RBAC_READY = True


def audit_action(cur, action, details):
    user_id = session.get("staff_id")
    role = session.get("role", "cashier")
    cur.execute("INSERT INTO audit_logs (user_id, role, action, details) VALUES (%s,%s,%s,%s)",
                (user_id, role, str(action)[:80], htmllib.unescape(str(details))[:2000]))


ROLE_ACCESS = {
    "cashier": {"home", "scan", "barcode_lookup", "clear", "complete", "receipt", "myday", "find", "additem", "qty_link", "setqty", "customers", "addcustomer", "logout"},
    "manager": {"home", "scan", "barcode_lookup", "clear", "complete", "receipt", "myday", "find", "additem", "qty_link", "setqty", "customers", "addcustomer", "inventory", "restock", "addpack", "adjust", "history", "void_sale", "return_item", "customer_page", "logout"},
    "owner": {"*"},
}


@app.before_request
def guard():
    ensure_rbac_schema()
    if request.path not in ("/healthz", "/shop-settings/updates"):
        update_status = read_update_status() or {}
        if update_status.get("maintenance"):
            return Response(
                "<!doctype html><html><head><meta name='viewport' content='width=device-width,initial-scale=1'></head>"
                "<body><h1>POS update in progress</h1><p>Shop actions are paused briefly while the update is checked. "
                "Please wait a moment and reload.</p></body></html>",
                status=503, mimetype="text/html",
                headers={"Retry-After": "15", "Cache-Control": "no-store"},
            )
    if request.path in ("/login", "/setup", "/logout", "/healthz"):
        return None
    if "staff_id" not in session:
        return redirect("/login")
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT name, role, active FROM staff WHERE id = %s", (session["staff_id"],))
    row = cur.fetchone()
    db.close()
    if not row or not row[2]:
        session.clear()
        return redirect("/login")
    try:
        ensure_printer_defaults()
    except Exception:
        app.logger.exception("Could not initialize optional receipt printer defaults")
    role = row[1] if row[1] in ROLE_ACCESS else "cashier"
    session["name"], session["role"] = row[0], role
    allowed = ROLE_ACCESS[role]
    if "*" not in allowed and request.endpoint not in allowed:
        return Response("You do not have permission to access this page.", status=403, mimetype="text/plain")
    if request.endpoint == "receipt":
        db = get_db(); c = db.cursor()
        c.execute("SELECT staff_id FROM sales WHERE id=%s", (request.view_args.get("sale_id"),))
        sale_owner = c.fetchone(); db.close()
        if sale_owner and role == "cashier" and sale_owner[0] != session["staff_id"]:
            return Response("You can only view your own receipts.", status=403, mimetype="text/plain")
    if role == "cashier" and request.endpoint == "customer_page":
        return Response("Customer credit details require manager access.", status=403, mimetype="text/plain")


def log_action(cur, action, detail):
    """Write one line to the activity log (who did what). Called before db.commit()."""
    detail = htmllib.unescape(str(detail))[:255]
    cur.execute(
        "INSERT INTO activity_log (staff_id, action, detail) VALUES (%s, %s, %s)",
        (session["staff_id"], action, detail),
    )
    audit_action(cur, action, detail)


FAILS = {}
FAIL_LOCK = threading.Lock()
MAX_FAILS = 5
LOCK_SECONDS = 300


def login_locked(sid):
    with FAIL_LOCK:
        rec = FAILS.get(sid)
        return bool(rec and rec[0] >= MAX_FAILS and time.time() - rec[1] < LOCK_SECONDS)


def login_failed(sid):
    with FAIL_LOCK:
        count, last = FAILS.get(sid, (0, 0))
        if time.time() - last > LOCK_SECONDS:
            count = 0
        FAILS[sid] = (count + 1, time.time())


def login_clear(sid):
    with FAIL_LOCK:
        FAILS.pop(sid, None)


@app.route("/login", methods=["GET", "POST"])
def login():
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id, name, role, pin_hash FROM staff WHERE active = 1")
    people = cur.fetchall()
    db.close()
    if not any(p[3] for p in people):
        return redirect("/setup")
    if request.method == "POST":
        sid = request.form["staff_id"]
        if login_locked(sid):
            return redirect("/login?locked=1")
        for p in people:
            if str(p[0]) == sid and p[3] and check_password_hash(p[3], request.form["pin"]):
                login_clear(sid)
                session.clear()
                session["staff_id"] = p[0]
                session["name"] = p[1]
                session["role"] = p[2]
                return redirect("/")
        login_failed(sid)
        return redirect("/login?bad=1")
    html = "<!doctype html><html><head><title>Advanced Business POS</title></head><body><h1>Advanced Business POS</h1><h2>Shop Login</h2>"
    if request.args.get("locked"):
        html += "<p style='color:red'>Too many wrong PINs. Wait 5 minutes and try again.</p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>Wrong name or PIN</p>"
    html += "<form method='post'>Name: <select name='staff_id'>"
    for p in people:
        if p[3]:
            html += f"<option value='{p[0]}'>{p[1]}</option>"
    html += "</select><br><br>PIN: <input type='password' name='pin' inputmode='numeric' required><br><br><button type='submit'>Log in</button></form>"
    return html


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.route("/setup", methods=["GET", "POST"])
def setup():
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT pin_hash FROM staff")
    if any(r[0] for r in cur.fetchall()):
        db.close()
        return redirect("/login")


    if request.method == "POST":
        name = request.form["name"].strip()
        pin = request.form["pin"].strip()
        shop_name = request.form["shop_name"].strip()
        shop_address = request.form.get("shop_address", "").strip()
        shop_phone = request.form.get("shop_phone", "").strip()

        if not name or len(pin) < 4 or not shop_name:
            db.close()
            return redirect("/setup?bad=1")

        save_shop_settings(cur, shop_name, shop_address, shop_phone)
        cur.execute(
            "INSERT INTO staff (name, role, pin_hash) VALUES (%s, 'owner', %s)",
            (name, generate_password_hash(pin)),
        )
        db.commit()
        db.close()
        return redirect("/login")

    cur.execute("SELECT setting_key, setting_value FROM shop_settings")
    settings = dict(cur.fetchall())
    db.close()

    html = "<!doctype html><html><head><title>Advanced Business POS</title></head><body><h1>Advanced Business POS</h1><h2>First-time shop setup</h2>"
    html += "<p>Enter your shop details and create the owner login.</p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>Please enter a shop name, owner name and a PIN of at least 4 characters.</p>"
    html += "<form method='post'>"
    html += f"Shop name: <input name='shop_name' value=\"{settings.get('name', SHOP_NAME)}\" required><br><br>"
    html += f"Shop address: <input name='shop_address' value=\"{settings.get('address', SHOP_ADDRESS)}\"><br><br>"
    html += f"Shop phone: <input name='shop_phone' value=\"{settings.get('phone', SHOP_PHONE)}\"><br><br>"
    html += "<hr><h3>Owner login</h3>"
    html += "Owner name: <input name='name' required><br><br>"
    html += "PIN: <input type='password' name='pin' inputmode='numeric' minlength='4' required><br><br>"
    html += "<button type='submit'>Create owner</button></form>"
    return html


@app.route("/shop-settings")
def shop_settings():
    if session.get("role") != "owner":
        return redirect("/")
    items = [
        ("Shop information", "/shop-settings/info", "Name, address and phone shown on receipts"),
        ("Software updates", "/shop-settings/updates", "Installed version"),
        ("Staff", "/staff", "Add staff, reset PINs, deactivate"),
        ("Activity log", "/activity", "Who did what and when"),
        ("Reports", "/reports", "Sales, profit and low stock"),
        ("Interface colour", "/shop-settings/colour", "Choose the main colour of the POS"),
    ]
    printer = get_printer_settings()
    html = "<h1 class='page-title'>Shop Settings</h1><p><a href='/'>Back to POS</a></p><div class='settings-links'>"
    for label, url, note in items:
        html += f"<a class='settings-link card' href='{url}'><strong>{label}</strong><span>{note}</span></a>"
    html += "</div><section class='card printer-settings-card'><div class='page-header'><h2 class='summary-title'>Receipt Printer</h2><p class='page-subtitle'>Choose where sale receipts print from this terminal.</p></div>"
    if request.args.get("printer_saved"):
        html += "<p class='page-alert'>Printer settings saved.</p>"
    if request.args.get("printer_test") == "sent":
        html += "<p class='page-alert'>Test receipt sent to the network printer.</p>"
    elif request.args.get("printer_test") == "offline":
        html += "<p class='page-alert' role='alert'>Could not reach the printer. Check its IP address, port, and Wi-Fi connection.</p>"
    elif request.args.get("printer_test") == "none":
        html += "<p class='page-alert'>Choose Wi-Fi or USB before testing a printer.</p>"
    if request.args.get("printer_bad"):
        html += "<p class='page-alert' role='alert'>Check the printer address, port, and paper width.</p>"
    html += "<form method='post' action='/shop-settings/printer' id='printerSettingsForm'><fieldset class='printer-options'><legend>Connection</legend>"
    modes = [("none", "None", "Save receipts without sending them to a printer."), ("wifi", "Wi-Fi / Network", "Send ESC/POS receipts to a printer on your shop network."), ("usb", "USB (Browser printing)", "Print through the browser on this terminal; connect its USB printer to this computer.")]
    for value, label, note in modes:
        checked = " checked" if printer["printer_connection"] == value else ""
        html += f"<label class='printer-option'><input type='radio' name='printer_connection' value='{value}'{checked}><span class='printer-option-copy'><strong>{label}</strong><small>{note}</small></span><span class='radio-indicator' aria-hidden='true'></span></label>"
    html += "</fieldset><div id='wifiPrinterFields' class='printer-fields'><div class='form-group'><label class='form-label' for='printer_ip'>Printer IP</label>"
    html += f"<input class='text-input' id='printer_ip' name='printer_ip' inputmode='decimal' placeholder='192.168.1.50' value='{escape(printer['printer_ip'])}'></div><div class='form-group'><label class='form-label' for='printer_port'>Printer port</label>"
    html += f"<input class='text-input' id='printer_port' name='printer_port' type='number' min='1' max='65535' value='{printer['printer_port']}'></div></div>"
    html += "<div id='usbPrinterHelp' class='page-alert printer-fields'>USB prints through this browser. Set the thermal printer as the terminal’s default printer; Docker does not need direct USB access.</div>"
    html += "<div class='form-group'><label class='form-label' for='printer_paper_width'>Paper width</label><select class='select-input' id='printer_paper_width' name='printer_paper_width'>"
    for width in ("58mm", "80mm"):
        selected = " selected" if printer["printer_paper_width"] == width else ""
        html += f"<option value='{width}'{selected}>{width}</option>"
    checked = " checked" if printer["auto_print_receipt"] else ""
    html += f"</select></div><label class='auto-print-toggle'><input type='checkbox' name='auto_print_receipt' value='1'{checked}> Auto-print receipt after sale</label>"
    html += "<div class='printer-actions'><button class='btn btn-primary' type='submit' name='action' value='save'>Save printer settings</button><button class='btn btn-secondary' type='submit' name='action' value='test'>Test Print</button></div></form></section>"
    html += "<script>(function(){const form=document.getElementById('printerSettingsForm');if(!form)return;const fields=document.getElementById('wifiPrinterFields'),usb=document.getElementById('usbPrinterHelp');function update(){const mode=form.querySelector('input[name=printer_connection]:checked')?.value||'none';fields.hidden=mode!=='wifi';usb.hidden=mode!=='usb'}form.addEventListener('change',update);update()})()</script>"
    return html


@app.route("/shop-settings/printer", methods=["POST"])
def shop_printer():
    if session.get("role") != "owner":
        return redirect("/")
    mode = request.form.get("printer_connection", "none")
    width = request.form.get("printer_paper_width", "80mm")
    ip = request.form.get("printer_ip", "").strip()
    port_text = request.form.get("printer_port", "9100").strip()
    auto_print = "1" if request.form.get("auto_print_receipt") == "1" else "0"
    if mode not in ("none", "wifi", "usb") or width not in ("58mm", "80mm"):
        return redirect("/shop-settings?printer_bad=1")
    try:
        port = int(port_text)
        if port < 1 or port > 65535:
            raise ValueError
        if mode == "wifi":
            ip = str(ipaddress.ip_address(ip))
    except ValueError:
        return redirect("/shop-settings?printer_bad=1")
    if request.form.get("action") == "test":
        if mode == "none":
            return redirect("/shop-settings?printer_test=none")
        if mode == "usb":
            return print_test_receipt_html(width)
        sample = {"sale_id": "TEST", "time": "Printer test", "cashier": "POS", "payment": "TEST", "customer": "",
                  "items": [{"name": "Test item", "qty": 1, "price": "1.00", "total": "1.00"}], "total": "1.00", "shop": get_shop_settings()}
        ok = send_wifi_bytes(ip, port, escpos_receipt(sample, width), timeout=4)
        return redirect("/shop-settings?printer_test=sent" if ok else "/shop-settings?printer_test=offline")
    db = get_db()
    cur = db.cursor()
    for key, value in (("printer_connection", mode), ("printer_ip", ip if mode == "wifi" else ""),
                       ("printer_port", str(port)), ("printer_paper_width", width), ("auto_print_receipt", auto_print)):
        save_setting(cur, key, value)
    log_action(cur, "printer_settings", f"connection {mode}; paper {width}; auto-print {auto_print}")
    db.commit()
    db.close()
    return redirect("/shop-settings?printer_saved=1")


@app.route("/shop-settings/info", methods=["GET", "POST"])
def shop_info():
    if session.get("role") != "owner":
        return redirect("/")

    db = get_db()
    cur = db.cursor()

    if request.method == "POST":
        name = request.form.get("shop_name", "").strip()
        address = request.form.get("shop_address", "").strip()
        phone = request.form.get("shop_phone", "").strip()

        if not name:
            db.close()
            return redirect("/shop-settings/info?bad=1")

        save_shop_settings(cur, name, address, phone)
        log_action(cur, "shop_settings_changed", "shop details updated")
        db.commit()
        db.close()
        return redirect("/shop-settings/info?done=1")

    cur.execute("SELECT setting_key, setting_value FROM shop_settings")
    settings = dict(cur.fetchall())
    db.close()

    current = {
        "name": settings.get("name", SHOP_NAME),
        "address": settings.get("address", SHOP_ADDRESS),
        "phone": settings.get("phone", SHOP_PHONE),
    }

    html = "<h2>Shop Information</h2><p><a href='/shop-settings'>Back to Shop Settings</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Shop details saved successfully.</p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>Shop name is required.</p>"

    html += "<form method='post'>"
    html += f"Shop name: <input name='shop_name' value=\"{current['name']}\" required><br><br>"
    html += f"Shop address: <input name='shop_address' value=\"{current['address']}\"><br><br>"
    html += f"Shop phone: <input name='shop_phone' value=\"{current['phone']}\"><br><br>"
    html += "<button type='submit'>Save shop details</button></form>"
    return html


@app.route("/shop-settings/colour", methods=["GET", "POST"])
def shop_colour():
    if session.get("role") != "owner":
        return redirect("/")
    saved = get_theme_settings()
    if request.method == "POST":
        choice = request.form.get("choice", "")
        if choice in THEME_PRESETS:
            color = THEME_PRESETS[choice]["day"]["accent"].lower()
        elif choice == "custom":
            color = request.form.get("custom", "").strip().lower()
        else:
            return redirect("/shop-settings/colour?bad=1")
        if not valid_hex(color):
            return redirect("/shop-settings/colour?bad=1")
        if not readable_with_white(color):
            return redirect("/shop-settings/colour?light=1")
        db = get_db()
        cur = db.cursor()
        save_setting(cur, "theme_color", color)
        save_setting(cur, "theme_choice", choice)
        log_action(cur, "theme_color", f"{saved['theme_color']} to {color} ({choice})")
        db.commit()
        db.close()
        return redirect("/shop-settings/colour?done=1")
    current = saved["theme_color"]
    choice = saved["theme_choice"]
    html = "<div class='page-header'><h1 class='page-title'>Interface Colour</h1><p class='page-subtitle'>Choose a warm accent for this shop.</p><a href='/shop-settings'>Back to Shop Settings</a></div>"
    if request.args.get("done"):
        html += "<p class='page-alert'>Colour saved for this shop.</p>"
    if request.args.get("bad"):
        html += "<p class='page-alert' role='alert'>That colour is not valid.</p>"
    if request.args.get("light"):
        html += "<p class='page-alert' role='alert'>That colour is too light for readable button text.</p>"
    html += "<section class='card color-settings-card'><form method='post' action='/shop-settings/colour' id='themeColourForm'><fieldset class='swatch-grid'><legend class='sr-only'>Choose an interface colour</legend>"
    for key, preset in THEME_PRESETS.items():
        day = preset["day"]
        night = preset["night"]
        checked = " checked" if choice == key else ""
        selected = " selected" if choice == key else ""
        html += (f"<label class='swatch-card{selected}' data-day-accent='{day['accent']}' data-day-hover='{day['hover']}' data-day-pill='{day['pill']}' data-day-canvas='{day['canvas']}' "
                 f"data-night-accent='{night['accent']}' data-night-hover='{night['hover']}' data-night-pill='{night['pill']}' data-night-canvas='{night['canvas']}' data-choice='{key}'>"
                 f"<input type='radio' name='choice' value='{key}'{checked}><span class='swatch-card-top'><span class='swatch-dot' style='--swatch-color:{day['accent']}'></span><span class='swatch-label'>{preset['label']}</span><span class='radio-indicator'></span></span>"
                 f"<span class='swatch-preview'>Day <i style='--swatch-color:{day['accent']}'></i> <span class='night-preview'>Night <i style='--swatch-color:{night['accent']}'></i></span></span></label>")
    custom_checked = " checked" if choice == "custom" else ""
    custom_selected = " selected" if choice == "custom" else ""
    html += (f"<label class='swatch-card custom-swatch{custom_selected}' data-choice='custom' data-day-pill='#E4EFE9' data-day-canvas='#F7F8F6' data-night-pill='#253831' data-night-canvas='#121715'><input type='radio' name='choice' value='custom'{custom_checked}>"
             f"<span class='swatch-card-top'><span class='swatch-dot custom-dot' style='--swatch-color:{current}'></span><span class='swatch-label'>Custom</span><span class='radio-indicator'></span></span>"
             f"<span class='custom-picker-row'><input type='color' name='custom' value='{current}' aria-label='Custom accent color'><output id='customHex'>{current.upper()}</output></span></label>")
    html += "</fieldset><button class='btn btn-primary' type='submit'>Save Colour</button></form></section>"
    html += """<script>(function(){const root=document.documentElement,form=document.getElementById('themeColourForm');if(!form)return;const cards=[...form.querySelectorAll('.swatch-card')],picker=form.querySelector('input[name=custom][type=color]'),hex=document.getElementById('customHex');function apply(card){cards.forEach(c=>c.classList.toggle('selected',c===card));const dark=root.dataset.theme==='dark',p=dark?'night':'day';const accent=card.dataset[p+'Accent']||picker.value,hover=card.dataset[p+'Hover']||accent,pill=card.dataset[p+'Pill']||'#253831',canvas=card.dataset[p+'Canvas']||'#121715';root.dataset.accent=accent;root.style.setProperty('--accent-primary',accent);root.style.setProperty('--accent-hover',hover);root.style.setProperty('--bg-pill-active',pill);root.style.setProperty('--bg-canvas',canvas);root.style.setProperty('--accent-text', '#FFFFFF');const dot=card.querySelector('.swatch-dot');if(dot&&card.dataset.choice==='custom')dot.style.setProperty('--swatch-color',picker.value);if(hex)hex.value=picker.value.toUpperCase()}window.refreshColourPreview=()=>{const selected=form.querySelector('input[name=choice]:checked')?.closest('.swatch-card');if(selected)apply(selected)};cards.forEach(c=>c.addEventListener('change',e=>{if(e.target.matches('input[type=radio]')){if(c.dataset.choice==='custom')apply(c);else apply(c)}}));if(picker){picker.addEventListener('input',()=>{const custom=form.querySelector('input[name=choice][value=custom]');custom.checked=true;apply(form.querySelector('.custom-swatch'))})}const initial=form.querySelector('input[name=choice]:checked')?.closest('.swatch-card');if(initial)apply(initial);})();</script>"""
    return html


def read_update_status():
    """Status file written by the host-side updater. None if missing or unreadable (POS works regardless)."""
    try:
        with open(os.path.join(SPOOL_DIR, "status.json")) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def update_csrf_token():
    token = session.get("update_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["update_csrf_token"] = token
    return token


def valid_update_csrf():
    expected = session.get("update_csrf_token", "")
    provided = request.form.get("csrf_token", "")
    return bool(expected and provided and secrets.compare_digest(expected, provided))


@app.route("/shop-settings/updates")
def shop_updates():
    if session.get("role") != "owner":
        return redirect("/")
    st = read_update_status() or {}
    html = "<h2>Software Updates</h2><p><a href='/shop-settings'>Back to Shop Settings</a></p>"
    if request.args.get("requested"):
        html += "<p style='color:green'>Check requested. Reload this page in a minute.</p>"
    if request.args.get("install_requested"):
        html += "<p style='color:green'>Update requested. Reload this page shortly for progress and the result.</p>"
    if request.args.get("register_requested"):
        html += "<p style='color:green'>Connection requested. This page will show the result when the update service responds.</p>"
    if request.args.get("failed"):
        html += "<p style='color:red'>Could not send the request. Please try again.</p>"
    if request.args.get("csrf"):
        html += "<p style='color:red'>This page expired. Reload it and try again.</p>"
    html += f"<p>Installed version: <b>{APP_VERSION}</b></p>"
    if not st:
        st = {"registered": False, "state": "offline", "message": "The update service has not checked in yet."}
    if not st.get("registered"):
        html += f"<p>{escape(st.get('message', 'This shop is not connected to the update server yet.'))}</p>"
        csrf = escape(update_csrf_token())
        html += ("<form method='post' action='/shop-settings/updates/register'>"
                 f"<input type='hidden' name='csrf_token' value='{csrf}'>"
                 "<label>One-use connection code: <input name='registration_code' required maxlength='80' autocomplete='off'></label> "
                 "<button type='submit'>Connect to update server</button></form>")
        return html
    state = str(st.get("state", ""))
    colour = {"ok": "green", "offline": "#b45309"}.get(state, "red")
    html += f"<p style='color:{colour}'>{escape(st.get('message', ''))}</p>"
    if state in ("preparing", "updating", "rolling_back"):
        try:
            progress = max(0, min(100, int(st.get("progress", 0) or 0)))
        except (TypeError, ValueError):
            progress = 0
        html += ("<p>Update progress:</p><progress value='" + str(progress) + "' max='100' style='width:100%;height:24px'></progress>"
                 f"<p>{progress}%</p>")
    if st.get("update_available") and st.get("latest_version"):
        html += f"<p>Newest version: <b>{escape(st['latest_version'])}</b></p>"
        if st.get("release_notes"):
            html += f"<p>What is new: {escape(st['release_notes'])}</p>"
        if state == "ok" and not st.get("maintenance"):
            html += ("<form method='post' action='/shop-settings/updates/install' "
                     "onsubmit=\"return confirm('Create and verify a database backup, then install this POS update?');\">"
                     f"<input type='hidden' name='csrf_token' value='{escape(update_csrf_token())}'>"
                     "<button type='submit'>UPDATE POS</button></form>")
        elif state in ("preparing", "updating", "rolling_back"):
            html += "<p>The update is being processed. Do not turn off this server.</p>"
    html += f"<p>Last checked: {escape(st.get('last_check', 'never'))} UTC<br>Last successful check: {escape(st.get('last_success', 'never'))} UTC</p>"
    if st.get("last_result"):
        html += f"<p>Last update result: {escape(st['last_result'])}</p>"
    html += "<p>The POS checks automatically every few hours and keeps working without internet.</p>"
    if state not in ("preparing", "updating", "rolling_back") and not st.get("maintenance"):
        csrf = escape(update_csrf_token())
        html += (f"<form method='post' action='/shop-settings/updates/check'><input type='hidden' name='csrf_token' value='{csrf}'>"
                 "<button type='submit'>Check for updates now</button></form>")
    return html


@app.route("/shop-settings/updates/register", methods=["POST"])
def shop_updates_register():
    if session.get("role") != "owner":
        return redirect("/")
    if not valid_update_csrf():
        return redirect("/shop-settings/updates?csrf=1")
    code = request.form.get("registration_code", "").strip().upper()
    if not re.fullmatch(r"POS-[0-9A-F]{32}", code):
        return redirect("/shop-settings/updates?failed=1")
    try:
        shop_name = get_shop_settings().get("name") or "My Shop"
        os.makedirs(SPOOL_DIR, exist_ok=True)
        tmp = os.path.join(SPOOL_DIR, f".registration-request.{secrets.token_hex(8)}")
        with open(tmp, "x", encoding="utf-8") as f:
            json.dump({"token": code, "shop_name": shop_name, "installed_version": APP_VERSION,
                       "requested_at": time.time()}, f)
        os.replace(tmp, os.path.join(SPOOL_DIR, "registration-request.json"))
    except OSError:
        return redirect("/shop-settings/updates?failed=1")
    db = get_db()
    cur = db.cursor()
    log_action(cur, "update_registration_requested", "update-server registration requested")
    db.commit()
    db.close()
    return redirect("/shop-settings/updates?register_requested=1")


@app.route("/shop-settings/updates/check", methods=["POST"])
def shop_updates_check():
    if session.get("role") != "owner":
        return redirect("/")
    if not valid_update_csrf():
        return redirect("/shop-settings/updates?csrf=1")
    try:
        tmp = os.path.join(SPOOL_DIR, f".check-request.{secrets.token_hex(4)}")
        with open(tmp, "w") as f:
            json.dump({"requested_by": session["staff_id"], "requested_at": time.time()}, f)
        os.replace(tmp, os.path.join(SPOOL_DIR, "check-request.json"))
    except OSError:
        return redirect("/shop-settings/updates?failed=1")
    db = get_db()
    cur = db.cursor()
    log_action(cur, "update_check", "manual update check requested")
    db.commit()
    db.close()
    return redirect("/shop-settings/updates?requested=1")


@app.route("/shop-settings/updates/install", methods=["POST"])
def shop_updates_install():
    if session.get("role") != "owner":
        return redirect("/")
    if not valid_update_csrf():
        return redirect("/shop-settings/updates?csrf=1")
    status = read_update_status() or {}
    version = status.get("latest_version")
    if (not status.get("registered") or not status.get("update_available")
            or status.get("state") != "ok" or status.get("maintenance")
            or not isinstance(version, str) or not re.fullmatch(r"\d{1,4}\.\d{1,4}\.\d{1,4}", version)):
        return redirect("/shop-settings/updates?failed=1")
    try:
        os.makedirs(SPOOL_DIR, exist_ok=True)
        tmp = os.path.join(SPOOL_DIR, f".update-request.{secrets.token_hex(8)}")
        with open(tmp, "x", encoding="utf-8") as f:
            json.dump({"version": version, "requested_by": int(session["staff_id"]), "requested_at": time.time()}, f)
        os.replace(tmp, os.path.join(SPOOL_DIR, "update-request.json"))
    except (OSError, TypeError, ValueError):
        return redirect("/shop-settings/updates?failed=1")
    db = get_db()
    cur = db.cursor()
    log_action(cur, "update_install_requested", f"POS update {version} requested")
    db.commit()
    db.close()
    return redirect("/shop-settings/updates?install_requested=1")


@app.route("/staff", methods=["GET", "POST"])
def staff_page():
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        if request.form.get("new_role") and request.form.get("staff_id"):
            target_id = int(request.form["staff_id"])
            new_role = request.form["new_role"]
            if new_role not in ("cashier", "manager", "owner"):
                db.close(); return redirect("/staff?bad=1")
            cur.execute("SELECT role FROM staff WHERE id=%s", (target_id,))
            target = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM staff WHERE active=1 AND role='owner'")
            owner_count = cur.fetchone()[0]
            if target and target[0] == "owner" and new_role != "owner" and owner_count <= 1:
                db.close(); return redirect("/staff?last_owner=1")
            cur.execute("UPDATE staff SET role=%s WHERE id=%s", (new_role, target_id))
            log_action(cur, "staff_role_changed", f"staff id {target_id}: {target[0] if target else 'unknown'} to {new_role}")
            db.commit(); db.close(); return redirect("/staff?done=1")
        if len(request.form["pin"].strip()) < 4 or request.form.get("role", "cashier") not in ("cashier", "manager", "owner"):
            db.close()
            return redirect("/staff?bad=1")
        pin = generate_password_hash(request.form["pin"])
        if request.form.get("staff_id"):
            cur.execute("UPDATE staff SET pin_hash = %s WHERE id = %s", (pin, request.form["staff_id"]))
            log_action(cur, "pin_reset", f"staff id {request.form['staff_id']}")
        else:
            cur.execute(
                "INSERT INTO staff (name, role, pin_hash) VALUES (%s, %s, %s)",
                (request.form["name"].strip(), request.form["role"], pin),
            )
            log_action(cur, "staff_add", f"{request.form['name'].strip()} ({request.form['role']})")
        db.commit()
        db.close()
        return redirect("/staff?done=1")
    cur.execute("SELECT id, name, role, pin_hash, active FROM staff")
    people = cur.fetchall()
    db.close()
    html = "<h2>Staff</h2><p><a href='/'>New Sale</a> | <a href='/shop-settings'>Shop Settings</a></p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>The PIN must be at least 4 characters</p>"
    if request.args.get("last_owner"):
        html += "<p style='color:red'>At least one active owner must remain.</p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Saved</p>"
    html += "<table border='1' cellpadding='6'><tr><th>Name</th><th>Role</th><th>PIN</th><th>Set new PIN</th><th>Active</th><th></th></tr>"
    for p in people:
        status = "set" if p[3] else "not set"
        role_form = f"<form method='post'><input type='hidden' name='staff_id' value='{p[0]}'><select name='new_role'><option value='cashier' {'selected' if p[2]=='cashier' else ''}>Cashier</option><option value='manager' {'selected' if p[2]=='manager' else ''}>Manager</option><option value='owner' {'selected' if p[2]=='owner' else ''}>Owner</option></select><button type='submit'>Save role</button></form>"
        html += f"<tr><td>{p[1]}</td><td>{role_form}</td><td>{status}</td><td><form method='post'><input type='hidden' name='staff_id' value='{p[0]}'><input type='password' name='pin' inputmode='numeric' minlength='4' required> <button type='submit'>Set</button></form></td><td>{'Yes' if p[4] else 'No'}</td><td><a href='/staff/toggle/{p[0]}'>{'Deactivate' if p[4] else 'Reactivate'}</a></td></tr>"
    html += "</table><h3>Add staff</h3><form method='post'>"
    html += "Name: <input name='name' required> Role: <select name='role'><option value='cashier'>Cashier</option><option value='manager'>Manager</option><option value='owner'>Owner</option></select> "
    html += "PIN: <input type='password' name='pin' inputmode='numeric' minlength='4' required> <button type='submit'>Add</button></form>"
    return html


def set_quantity(key, qty):
    cart = session.get("cart", {})
    if key not in cart:
        return redirect("/")
    if qty <= 0:
        del cart[key]
        session["cart"] = cart
        return redirect("/")
    db = get_db()
    cur = db.cursor()
    kind, item_id = key.split("-")
    if kind == "p":
        product_id, per = int(item_id), 1
    else:
        cur.execute("SELECT product_id, units_per_pack FROM product_packs WHERE id = %s", (item_id,))
        product_id, per = cur.fetchone()
    cur.execute("SELECT stock FROM products WHERE id = %s", (product_id,))
    stock = cur.fetchone()[0]
    others = 0
    for k, q in cart.items():
        if k == key:
            continue
        kd, iid = k.split("-")
        if kd == "p":
            if int(iid) == product_id:
                others += q
        else:
            cur.execute("SELECT product_id, units_per_pack FROM product_packs WHERE id = %s", (iid,))
            pid, pp = cur.fetchone()
            if pid == product_id:
                others += q * pp
    db.close()
    if others + qty * per > stock:
        return redirect("/?nostock=1")
    cart[key] = qty
    session["cart"] = cart
    return redirect("/")


@app.route("/qty/<key>/<int:n>")
def qty_link(key, n):
    return set_quantity(key, n)


@app.route("/setqty", methods=["POST"])
def setqty():
    try:
        n = int(request.form["qty"])
    except ValueError:
        return redirect("/")
    return set_quantity(request.form["key"], n)


@app.route("/history")
def history():
    db = get_db()
    cur = db.cursor()
    cur.execute(
        "SELECT sales.id, sales.sale_time, staff.name, SUM(sale_items.quantity * sale_items.price), sales.voided "
        "FROM sales JOIN staff ON sales.staff_id = staff.id "
        "JOIN sale_items ON sale_items.sale_id = sales.id "
        "GROUP BY sales.id, sales.sale_time, staff.name, sales.voided "
        "ORDER BY sales.id DESC LIMIT 50"
    )
    rows = ""
    for r in cur.fetchall():
        status = "<span style='color:red'>VOIDED</span>" if r[4] else f"<a href='/return/{r[0]}'>Return</a> | <a href='/void/{r[0]}'>Void</a>"
        rows += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td><td><a href='/receipt/{r[0]}'>Receipt</a></td><td>{status}</td></tr>"
    db.close()
    html = "<h2>Sales History</h2><p><a href='/'>New Sale</a></p>"
    html += "<table border='1' cellpadding='6'><tr><th>Sale</th><th>Time</th><th>Staff</th><th>Total</th><th></th><th></th></tr>" + rows + "</table>"
    html += "<p>Latest 50 sales, newest first</p>"
    return html


STYLE_TEMPLATE = '<!doctype html>\n<html lang="en" data-theme="light" data-accent="__ACCENT__"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark"><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet"><title>POS</title><style>\n/* =========================================================\n1. DESIGN TOKENS — DAY SHIFT & NIGHT SHIFT\n========================================================= */\n:root {\n/* Day Shift: Warm paper-like canvas, soft sage accents */\n--bg-canvas: #F7F8F6;\n--bg-surface: #FFFFFF;\n--bg-subtle: #F0F3F1;\n--bg-pill-active: #E4EFE9;\n--border-soft: #E3E8E5;\n--border-input: #D5DDD8;\n\n--text-primary: #1D2822;\n--text-secondary: #5C6B63;\n--text-muted: #84928B;\n\n--accent-primary: __PRIMARY__;\n--accent-hover: __HOVER__;\n--accent-text: #FFFFFF;\n--danger-soft: #C04A4A;\n\n--shadow-card: 0 4px 20px rgba(24, 39, 31, 0.035);\n--radius-card: 20px;\n--radius-control: 12px;\n--radius-pill: 999px;\n--transition: 0.2s cubic-bezier(0.2, 0.8, 0.2, 1);\n}\n\n[data-theme="dark"] {\n/* Night Shift: Deep charcoal-sage, zero harsh pure black/white */\n--bg-canvas: #121715;\n--bg-surface: #1B2320;\n--bg-subtle: #232D29;\n--bg-pill-active: #253831;\n--border-soft: #2A3530;\n--border-input: #34423C;\n\n--text-primary: #EDF2EF;\n--text-secondary: #A3B2AA;\n--text-muted: #6E7E76;\n\n--accent-primary: __DARK_ACCENT__;\n--accent-hover: #49AE8D;\n--accent-text: #0E1714;\n--danger-soft: #E06C6C;\n\n--shadow-card: 0 6px 24px rgba(0, 0, 0, 0.25);\n}\n\n/* =========================================================\n2. RESET & BASE TYPOGRAPHY\n========================================================= */\n* {\nbox-sizing: border-box;\nmargin: 0;\npadding: 0;\n}\n\nbody {\nfont-family: \'Plus Jakarta Sans\', -apple-system, BlinkMacSystemFont, sans-serif;\nbackground-color: var(--bg-canvas);\ncolor: var(--text-primary);\nline-height: 1.5;\n-webkit-font-smoothing: antialiased;\ntransition: background-color var(--transition), color var(--transition);\nmin-height: 100vh;\n}\n\n.tabular-nums {\nfont-variant-numeric: tabular-nums;\n}\n\n/* =========================================================\n3. TOP NAVIGATION BAR (PROGRESSIVE DISCLOSURE)\n========================================================= */\n.topbar {\nbackground-color: var(--bg-surface);\nborder-bottom: 1px solid var(--border-soft);\npadding: 0 32px;\nheight: 68px;\ndisplay: flex;\nalign-items: center;\njustify-content: space-between;\nposition: sticky;\ntop: 0;\nz-index: 50;\ntransition: background-color var(--transition), border-color var(--transition);\n}\n\n.nav-left {\ndisplay: flex;\nalign-items: center;\ngap: 28px;\n}\n\n.brand {\ndisplay: flex;\nalign-items: center;\ngap: 10px;\nfont-weight: 700;\nfont-size: 1.05rem;\ncolor: var(--accent-primary);\ntext-decoration: none;\n}\n\n.nav-links {\ndisplay: flex;\nalign-items: center;\ngap: 6px;\nlist-style: none;\n}\n\n.nav-link {\ndisplay: inline-flex;\nalign-items: center;\ngap: 6px;\npadding: 8px 16px;\nborder-radius: var(--radius-control);\nfont-size: 0.92rem;\nfont-weight: 500;\ncolor: var(--text-secondary);\ntext-decoration: none;\nborder: none;\nbackground: transparent;\ncursor: pointer;\nfont-family: inherit;\ntransition: all var(--transition);\n}\n\n.nav-link:hover {\nbackground-color: var(--bg-subtle);\ncolor: var(--text-primary);\n}\n\n.nav-link.active {\nbackground-color: var(--bg-pill-active);\ncolor: var(--accent-primary);\nfont-weight: 600;\n}\n\n/* Dropdown Menu for Secondary Routes */\n.dropdown {\nposition: relative;\n}\n\n.dropdown-menu {\nposition: absolute;\ntop: calc(100% + 8px);\nleft: 0;\nmin-width: 200px;\nbackground-color: var(--bg-surface);\nborder: 1px solid var(--border-soft);\nborder-radius: 16px;\npadding: 8px;\nbox-shadow: var(--shadow-card);\ndisplay: none;\nflex-direction: column;\ngap: 2px;\nz-index: 100;\n}\n\n.dropdown.open .dropdown-menu {\ndisplay: flex;\n}\n\n.dropdown-item {\npadding: 10px 14px;\nborder-radius: 10px;\nfont-size: 0.9rem;\ncolor: var(--text-primary);\ntext-decoration: none;\ntransition: background-color var(--transition);\n}\n\n.dropdown-item:hover {\nbackground-color: var(--bg-subtle);\n}\n\n.dropdown-divider {\nheight: 1px;\nbackground-color: var(--border-soft);\nmargin: 6px 8px;\n}\n\n/* Right Controls: User & Night Shift Toggle */\n.nav-right {\ndisplay: flex;\nalign-items: center;\ngap: 20px;\n}\n\n.user-badge {\ndisplay: flex;\nalign-items: center;\ngap: 8px;\nfont-size: 0.9rem;\ncolor: var(--text-secondary);\nfont-weight: 500;\n}\n\n.logout-link {\nfont-size: 0.9rem;\ncolor: var(--text-secondary);\ntext-decoration: none;\npadding: 6px 10px;\nborder-radius: 8px;\ntransition: color var(--transition), background-color var(--transition);\n}\n\n.logout-link:hover {\ncolor: var(--danger-soft);\nbackground-color: var(--bg-subtle);\n}\n\n/* Night Shift Switch */\n.theme-toggle {\ndisplay: inline-flex;\nalign-items: center;\ngap: 8px;\npadding: 6px 12px;\nborder-radius: var(--radius-pill);\nborder: 1px solid var(--border-soft);\nbackground-color: var(--bg-subtle);\ncolor: var(--text-secondary);\nfont-size: 0.82rem;\nfont-weight: 600;\ncursor: pointer;\nfont-family: inherit;\ntransition: all var(--transition);\n}\n\n.theme-toggle:hover {\nborder-color: var(--accent-primary);\ncolor: var(--text-primary);\n}\n\n/* =========================================================\n4. MAIN WORKSPACE & TWO-COLUMN LAYOUT\n========================================================= */\n.container {\nmax-width: 1280px;\nmargin: 0 auto;\npadding: 32px;\n}\n\n.page-header {\nmargin-bottom: 24px;\n}\n\n.page-title {\nfont-size: 1.75rem;\nfont-weight: 700;\nletter-spacing: -0.02em;\n}\n\n.page-subtitle {\nfont-size: 0.9rem;\ncolor: var(--text-secondary);\nmargin-top: 4px;\n}\n\n.pos-grid {\ndisplay: grid;\ngrid-template-columns: 1.65fr 1fr;\ngap: 24px;\nalign-items: start;\n}\n\n@media (max-width: 960px) {\n.pos-grid {\ngrid-template-columns: 1fr;\n}\n.topbar {\npadding: 0 16px;\n}\n.container {\npadding: 20px 16px;\n}\n}\n\n.card {\nbackground-color: var(--bg-surface);\nborder: 1px solid var(--border-soft);\nborder-radius: var(--radius-card);\npadding: 24px;\nbox-shadow: var(--shadow-card);\ntransition: background-color var(--transition), border-color var(--transition);\n}\n\n.left-stack {\ndisplay: flex;\nflex-direction: column;\ngap: 20px;\n}\n\n/* =========================================================\n5. UNIFIED SCANNER & SEARCH BAR\n========================================================= */\n.search-bar-form {\ndisplay: flex;\ngap: 12px;\n}\n\n.input-wrapper {\nposition: relative;\nflex: 1;\ndisplay: flex;\nalign-items: center;\n}\n\n.input-icon {\nposition: absolute;\nleft: 16px;\ncolor: var(--text-muted);\npointer-events: none;\ndisplay: flex;\n}\n\n.text-input,\n.select-input {\nwidth: 100%;\nheight: 48px;\nborder-radius: var(--radius-control);\nborder: 1px solid var(--border-input);\nbackground-color: var(--bg-surface);\ncolor: var(--text-primary);\nfont-family: inherit;\nfont-size: 0.95rem;\npadding: 0 16px;\ntransition: border-color var(--transition), box-shadow var(--transition);\n}\n\n.text-input.has-icon {\npadding-left: 44px;\n}\n\n.text-input::placeholder {\ncolor: var(--text-muted);\n}\n\n.text-input:focus,\n.select-input:focus {\noutline: none;\nborder-color: var(--accent-primary);\nbox-shadow: 0 0 0 3px rgba(46, 125, 99, 0.14);\n}\n\n/* =========================================================\n6. BUTTONS (SOFT ROUNDED EDGES)\n========================================================= */\n.btn {\nheight: 48px;\npadding: 0 22px;\nborder-radius: var(--radius-control);\nfont-family: inherit;\nfont-size: 0.95rem;\nfont-weight: 600;\nborder: none;\ncursor: pointer;\ndisplay: inline-flex;\nalign-items: center;\njustify-content: center;\ngap: 8px;\ntransition: all var(--transition);\nwhite-space: nowrap;\n}\n\n.btn-primary {\nbackground-color: var(--accent-primary);\ncolor: var(--accent-text);\n}\n\n.btn-primary:hover {\nbackground-color: var(--accent-hover);\ntransform: translateY(-1px);\n}\n\n.btn-primary:active {\ntransform: translateY(0);\n}\n\n.btn-block {\nwidth: 100%;\nheight: 52px;\nfont-size: 1rem;\n}\n\n.btn-ghost-danger {\nbackground: transparent;\ncolor: var(--text-secondary);\nheight: 40px;\nfont-size: 0.88rem;\nfont-weight: 500;\nwidth: 100%;\nmargin-top: 8px;\n}\n\n.btn-ghost-danger:hover {\ncolor: var(--danger-soft);\nbackground-color: var(--bg-subtle);\n}\n\n/* =========================================================\n7. CART TABLE & EMPTY STATE\n========================================================= */\n.cart-card {\npadding: 0;\noverflow: hidden;\n}\n\n.cart-table {\nwidth: 100%;\nborder-collapse: collapse;\ntext-align: left;\n}\n\n.cart-table th {\nbackground-color: var(--bg-subtle);\ncolor: var(--text-secondary);\nfont-size: 0.82rem;\nfont-weight: 600;\ntext-transform: uppercase;\nletter-spacing: 0.04em;\npadding: 14px 24px;\nborder-bottom: 1px solid var(--border-soft);\n}\n\n.cart-table td {\npadding: 16px 24px;\nborder-bottom: 1px solid var(--border-soft);\nfont-size: 0.95rem;\n}\n\n.qty-adjuster {\nwidth: 48px;\nheight: 48px;\nbox-sizing: border-box;\ndisplay: inline-flex;\nalign-items: center;\njustify-content: center;\nmargin: 0 4px;\nborder: 2px solid var(--accent-primary);\nborder-radius: 12px;\nbackground: var(--bg-pill-active);\ncolor: var(--accent-primary);\nfont-size: 1.65rem;\nfont-weight: 800;\nline-height: 1;\nvertical-align: middle;\ntouch-action: manipulation;\n}\n\n.qty-adjuster:hover,\n.qty-adjuster:focus-visible {\nbackground: var(--accent-primary);\ncolor: var(--accent-text);\n}\n\n.qty-adjuster:focus-visible {\noutline: 3px solid color-mix(in srgb, var(--accent-primary) 35%, transparent);\noutline-offset: 2px;\n}\n\n.cart-table th:last-child,\n.cart-table td:last-child {\ntext-align: right;\n}\n\n.empty-state {\npadding: 64px 24px;\ntext-align: center;\ncolor: var(--text-muted);\n}\n\n.empty-state-icon {\nwidth: 48px;\nheight: 48px;\nmargin: 0 auto 12px;\nborder-radius: 14px;\nbackground-color: var(--bg-subtle);\ndisplay: flex;\nalign-items: center;\njustify-content: center;\ncolor: var(--text-secondary);\n}\n\n.empty-state p {\nfont-size: 0.95rem;\ncolor: var(--text-secondary);\nfont-weight: 500;\n}\n\n.empty-state span {\ndisplay: block;\nfont-size: 0.84rem;\nmargin-top: 4px;\n}\n\n/* =========================================================\n8. RIGHT CHECKOUT SUMMARY PANEL\n========================================================= */\n.summary-title {\nfont-size: 1.15rem;\nfont-weight: 700;\nmargin-bottom: 20px;\n}\n\n.form-group {\nmargin-bottom: 18px;\n}\n\n.form-label {\ndisplay: block;\nfont-size: 0.86rem;\nfont-weight: 600;\ncolor: var(--text-secondary);\nmargin-bottom: 8px;\n}\n\n.total-box {\nmargin: 24px 0 20px;\npadding: 20px;\nborder-radius: 16px;\nbackground-color: var(--bg-subtle);\ndisplay: flex;\nalign-items: baseline;\njustify-content: space-between;\n}\n\n.total-label {\nfont-size: 1.05rem;\nfont-weight: 600;\ncolor: var(--text-secondary);\n}\n\n.total-amount {\nfont-size: 2rem;\nfont-weight: 700;\ncolor: var(--accent-primary);\nletter-spacing: -0.02em;\n}\n\n/* Shared styling for the existing POS pages */\na { color: var(--accent-primary); text-decoration: none; }\na:hover { color: var(--accent-hover); }\nbutton, input, select, textarea { font: inherit; }\nbutton { cursor: pointer; }\ninput:not([type="hidden"]), select, textarea {\n  min-height: 44px; padding: 9px 12px; border: 1px solid var(--border-input);\n  border-radius: var(--radius-control); background: var(--bg-surface); color: var(--text-primary);\n}\ninput:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent-primary); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-primary) 16%, transparent); }\nbutton, input[type="submit"] {\n  min-height: 42px; padding: 9px 16px; border: 0; border-radius: var(--radius-control);\n  background: var(--accent-primary); color: var(--accent-text); font-weight: 600;\n}\nbutton:hover, input[type="submit"]:hover { background: var(--accent-hover); }\n.container > h1, .container > h2, .container > h3 { margin: 0 0 16px; }\n.container > p { margin: 0 0 14px; }\n.container form { margin: 12px 0; }\n.container table:not(.cart-table) { width: 100%; border-collapse: collapse; background: var(--bg-surface); border-radius: 12px; overflow: hidden; }\n.container table:not(.cart-table) th { background: var(--bg-subtle); color: var(--text-secondary); text-align: left; }\n.container table:not(.cart-table) td, .container table:not(.cart-table) th { border-bottom: 1px solid var(--border-soft); padding: 12px 14px; }\n.container table:not(.cart-table) tr:last-child td { border-bottom: 0; }\n.container hr { border: 0; border-top: 1px solid var(--border-soft); margin: 20px 0; }\n.page-alert { padding: 12px 16px; margin: 0 0 16px; border-radius: 12px; background: var(--bg-subtle); color: var(--text-secondary); }\n.topbar { gap: 16px; }\n.brand { white-space: nowrap; }\n.more-toggle { list-style: none; }\n.more-toggle::-webkit-details-marker { display: none; }\n.dropdown[open] .dropdown-menu { display: flex; }\n@media (max-width: 760px) {\n  .topbar { height: auto; min-height: 68px; padding: 10px 14px; flex-wrap: wrap; }\n  .nav-left { gap: 10px; flex-wrap: wrap; }\n  .nav-links { flex-wrap: wrap; }\n  .nav-right { gap: 8px; margin-left: auto; }\n  .nav-link { padding: 7px 10px; }\n  .container { padding: 18px 14px; }\n  .card { padding: 16px; }\n  .search-bar-form { flex-direction: column; }\n  .cart-card { overflow-x: auto; }\n  .cart-table { min-width: 560px; }\n}\n\n</style></head><body>\n'


STYLE_TEMPLATE = STYLE_TEMPLATE.replace("</style></head>", "\n\n.color-settings-card, .printer-settings-card { border-radius:20px; border:1px solid var(--border-soft); background:var(--bg-surface); }\n.swatch-grid { border:0; display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:14px; margin:0 0 22px; }\n.swatch-card { position:relative; display:flex; flex-direction:column; gap:12px; padding:16px; min-height:112px; border:1px solid var(--border-soft); border-radius:14px; background:var(--bg-surface); cursor:pointer; transition:all var(--transition); }\n.swatch-card:hover { border-color:var(--accent-primary); transform:translateY(-1px); }\n.swatch-card.selected { border:2px solid var(--accent-primary); background:var(--bg-subtle); box-shadow:0 0 0 3px color-mix(in srgb,var(--accent-primary) 12%,transparent); padding:15px; }\n.swatch-card input[type=radio] { position:absolute; inset:0; opacity:0; width:100%; height:100%; min-height:0; margin:0; cursor:pointer; }\n.swatch-card:focus-within { outline:3px solid color-mix(in srgb,var(--accent-primary) 30%,transparent); outline-offset:2px; }\n.swatch-card-top { display:flex; align-items:center; gap:10px; }\n.swatch-dot { width:28px; height:28px; border-radius:50%; background:var(--swatch-color); border:2px solid var(--border-soft); flex:0 0 auto; }\n.swatch-label { color:var(--text-primary); font-weight:600; flex:1; }\n.radio-indicator { width:20px; height:20px; border:2px solid var(--border-input); border-radius:50%; position:relative; flex:0 0 auto; }\n.swatch-card.selected .radio-indicator { border-color:var(--accent-primary); }\n.swatch-card.selected .radio-indicator:after { content:''; position:absolute; inset:4px; border-radius:50%; background:var(--accent-primary); }\n.swatch-preview { font-size:.78rem; color:var(--text-muted); display:flex; align-items:center; gap:6px; }\n.swatch-preview i { display:inline-block; width:14px; height:14px; border-radius:50%; background:var(--swatch-color); }\n.night-preview { margin-left:auto; display:inline-flex; align-items:center; gap:5px; }\n.custom-picker-row { display:flex; align-items:center; gap:10px; color:var(--text-secondary); font-size:.85rem; }\n.custom-picker-row input[type=color] { min-height:34px; width:48px; height:34px; padding:3px; border-radius:9px; }\n.custom-picker-row output { font-variant-numeric:tabular-nums; letter-spacing:.04em; }\n.sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }\n.scan-toast { min-height:0; color:var(--danger-soft); font-size:.88rem; margin:0; transition:all var(--transition); }\n.scan-toast:not(:empty) { margin:0 0 8px; padding:9px 12px; background:var(--bg-subtle); border-radius:10px; }\n.remove-item { display:inline-block; padding:7px 10px; border-radius:9px; color:var(--danger-soft); background:var(--bg-subtle); }\n.settings-links { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; margin:20px 0; }\n.settings-link { display:flex; flex-direction:column; gap:5px; color:var(--text-primary); text-decoration:none; }\n.settings-link span { color:var(--text-secondary); font-size:.86rem; }\n.printer-settings-card { margin-top:22px; }\n.printer-options { border:0; display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin:0 0 18px; }\n.printer-options legend { font-weight:700; margin-bottom:10px; }\n.printer-option { position:relative; display:flex; align-items:flex-start; gap:10px; padding:14px; border:1px solid var(--border-soft); border-radius:14px; cursor:pointer; background:var(--bg-surface); }\n.printer-option:has(input:checked) { border:2px solid var(--accent-primary); background:var(--bg-subtle); padding:13px; }\n.printer-option input { min-height:0; width:18px; height:18px; margin:2px 0 0; accent-color:var(--accent-primary); }\n.printer-option-copy { flex:1; display:flex; flex-direction:column; gap:5px; }\n.printer-option-copy small { color:var(--text-secondary); line-height:1.4; }\n.printer-fields { display:flex; gap:16px; align-items:flex-start; }\n.printer-fields[hidden] { display:none!important; }\n.printer-fields .form-group { flex:1; }\n.auto-print-toggle { display:flex; align-items:center; gap:9px; margin:12px 0 18px; font-weight:600; color:var(--text-secondary); }\n.auto-print-toggle input { min-height:0; width:18px; height:18px; accent-color:var(--accent-primary); }\n.printer-actions { display:flex; flex-wrap:wrap; gap:10px; }\n.btn-secondary { background:var(--bg-subtle); color:var(--text-primary); border:1px solid var(--border-soft); }\n.btn-secondary:hover { background:var(--bg-pill-active); }\n@media(max-width:760px) { .swatch-grid,.printer-options { grid-template-columns:repeat(2,minmax(0,1fr)); } .printer-fields { display:block; } }\n@media(max-width:480px) { .swatch-grid,.printer-options { grid-template-columns:1fr; } }\n" + "</style></head>")

def build_style():
    selection = get_theme_settings()
    choice, color = selection["theme_choice"], selection["theme_color"]
    tokens = get_theme_tokens(choice, color)
    day, night = tokens["day"], tokens["night"]
    css = (STYLE_TEMPLATE.replace("__PRIMARY__", day["accent"])
           .replace("__HOVER__", day["hover"])
           .replace("__DARK_ACCENT__", night["accent"]))
    overrides = (f"<style>:root{{--accent-primary:{day['accent']};--accent-hover:{day['hover']};--bg-pill-active:{day['pill']};--bg-canvas:{day['canvas']};--accent-text:{accent_text(day['accent'])};}}"
                 f"[data-theme=dark]{{--accent-primary:{night['accent']};--accent-hover:{night['hover']};--bg-pill-active:{night['pill']};--bg-canvas:{night['canvas']};--accent-text:{accent_text(night['accent'])};}}</style>")
    css = css.replace("__ACCENT__", color)
    return css.replace("</head>", overrides + "</head>")


@app.after_request
def add_style(resp):
    is_usb_test_print = (request.path == "/shop-settings/printer" and request.method == "POST"
                         and request.form.get("action") == "test" and request.form.get("printer_connection") == "usb")
    if (200 <= resp.status_code < 300 and resp.mimetype == "text/html"
            and not request.path.startswith("/receipt") and not is_usb_test_print):
        body = resp.get_data(as_text=True)
        full_body = re.search(r"<body\b[^>]*>(.*?)</body\s*>", body, re.IGNORECASE | re.DOTALL)
        if full_body:
            body = full_body.group(1)
        bar = nav_bar() if "staff_id" in session else ""
        shell = build_style() + bar + "<main class='container'>" + body + "</main>"
        shell += """<script>
(function(){
  const root=document.documentElement, toggle=document.getElementById('themeToggle');
  const icon=document.getElementById('themeIcon'), label=document.getElementById('themeLabel');
  function applyTheme(theme){root.setAttribute('data-theme',theme);try{localStorage.setItem('pos-theme',theme)}catch(e){} if(icon)icon.textContent=theme==='dark'?'🌙':'☀️';if(label)label.textContent=theme==='dark'?'Night':'Day';if(window.refreshColourPreview)window.refreshColourPreview();}
  let saved='light';try{saved=localStorage.getItem('pos-theme')||'light'}catch(e){} applyTheme(saved);
  if(toggle)toggle.addEventListener('click',function(){applyTheme(root.getAttribute('data-theme')==='dark'?'light':'dark')});
  document.querySelectorAll('.dropdown-toggle').forEach(function(b){b.addEventListener('click',function(e){e.stopPropagation();b.closest('.dropdown').classList.toggle('open')})});
  document.addEventListener('click',function(){document.querySelectorAll('.dropdown.open').forEach(function(d){d.classList.remove('open')})});
  const scanForm=document.getElementById('barcodeScanForm'), scanInput=document.getElementById('barcodeInput'), cartBody=document.getElementById('cartTableBody'), cartTotal=document.getElementById('cartTotalDisplay'), toast=document.getElementById('scanToast');
  document.querySelectorAll('input[data-enter-advance]').forEach(function(input){input.addEventListener('keydown',function(event){if(event.key!=='Enter')return;event.preventDefault();const fields=Array.from(input.form.querySelectorAll('input:not([type="hidden"]),select,textarea,button[type="submit"]')).filter(function(field){return !field.disabled});const next=fields.indexOf(input)+1;if(next>0&&next<fields.length)fields[next].focus()})});
  if(scanForm&&scanInput){let busy=false,timer=null,toastTimer=null;function showMessage(message){if(!toast)return;toast.textContent=message;clearTimeout(toastTimer);toastTimer=setTimeout(()=>toast.textContent='',2500)}
    async function addCode(){const code=scanInput.value.trim();if(!code||busy)return;busy=true;clearTimeout(timer);const body=new FormData(scanForm);try{const res=await fetch(scanForm.action,{method:'POST',body,headers:{'Accept':'application/json','X-Requested-With':'XMLHttpRequest'}});const data=await res.json();if(!data.ok){showMessage(data.message||'Could not add item');}else{if(cartBody)cartBody.innerHTML=data.rows;if(cartTotal)cartTotal.textContent=data.total;showMessage('Item added');}}catch(e){scanForm.submit();return}finally{busy=false;scanInput.value='';scanInput.focus()}}
    scanForm.addEventListener('submit',e=>{e.preventDefault();addCode()});scanInput.addEventListener('input',()=>{clearTimeout(timer);const code=scanInput.value.trim();if(code.length<3)return;timer=setTimeout(async()=>{if(busy||scanInput.value.trim()!==code)return;try{const r=await fetch('/api/barcode-lookup?barcode='+encodeURIComponent(code),{headers:{'Accept':'application/json'}});const d=await r.json();if(d.found&&scanInput.value.trim()===code)addCode()}catch(e){}},350)});window.addEventListener('load',()=>scanInput.focus());
  }
})();
</script></body></html>"""
        resp.set_data(shell)
    return resp


from datetime import datetime, timedelta, timezone


@app.route("/reports/range")
def report_range():
    now = datetime.now(timezone(timedelta(hours=1))).date()
    monday = now - timedelta(days=now.weekday())
    first = now.replace(day=1)
    last_month_end = first - timedelta(days=1)
    quick = [
        ("Today", now, now),
        ("Yesterday", now - timedelta(days=1), now - timedelta(days=1)),
        ("This week", monday, now),
        ("Last week", monday - timedelta(days=7), monday - timedelta(days=1)),
        ("This month", first, now),
        ("Last month", last_month_end.replace(day=1), last_month_end),
    ]
    start_text = str(escape(request.args.get("from", "")))
    end_text = str(escape(request.args.get("to", "")))
    html = "<h2>Report by date</h2><p><a href='/reports'>Reports</a> | <a href='/'>New Sale</a></p><p>"
    for label, a, b in quick:
        html += f"<a href='/reports/range?from={a}&to={b}'><button type='button'>{label}</button></a> "
    html += "</p>"
    html += f"<form method='get'>From: <input type='date' name='from' value='{start_text}' required> "
    html += f"To: <input type='date' name='to' value='{end_text}' required> <button type='submit'>Show report</button></form>"
    if not start_text or not end_text:
        return html
    try:
        start = datetime.strptime(start_text, "%Y-%m-%d").date()
        end = datetime.strptime(end_text, "%Y-%m-%d").date()
    except ValueError:
        return html + "<p style='color:red'>Invalid date</p>"
    if start > end:
        return html + "<p style='color:red'>The From date must not be after the To date</p>"
    stop = end + timedelta(days=1)
    db = get_db()
    cur = db.cursor()
    cur.execute(
        "SELECT SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= %s AND sales.sale_time < %s",
        (start, stop),
    )
    total = cur.fetchone()[0] or 0
    cur.execute("SELECT id FROM sales WHERE voided = 0 AND sale_time >= %s AND sale_time < %s", (start, stop))
    count = len(cur.fetchall())
    cur.execute(
        "SELECT staff.name, SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "JOIN staff ON sales.staff_id = staff.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= %s AND sales.sale_time < %s GROUP BY staff.name",
        (start, stop),
    )
    by_staff = cur.fetchall()
    cur.execute(
        "SELECT products.name, SUM(sale_items.units_sold) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "JOIN products ON sale_items.product_id = products.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= %s AND sales.sale_time < %s "
        "GROUP BY products.name ORDER BY SUM(sale_items.units_sold) DESC",
        (start, stop),
    )
    items = cur.fetchall()
    cur.execute(
        "SELECT SUM(sale_items.units_sold * sale_items.unit_cost) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "JOIN products ON sale_items.product_id = products.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= %s AND sales.sale_time < %s",
        (start, stop),
    )
    cost = cur.fetchone()[0] or 0
    cur.execute(
        "SELECT sales.payment_type, SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= %s AND sales.sale_time < %s GROUP BY sales.payment_type",
        (start, stop),
    )
    by_pay = cur.fetchall()
    cur.execute(
        "SELECT method, SUM(amount) FROM customer_payments "
        "WHERE pay_time >= %s AND pay_time < %s GROUP BY method",
        (start, stop),
    )
    debt = cur.fetchall()
    db.close()
    html += f"<h3>{start} to {end}</h3><p><a href='/export?from={start}&to={end}'>Download CSV</a></p>"
    html += f"<p><b>Total sales: {total}</b><br>Cost of items sold: {cost}<br><b>Profit: {total - cost}</b><br>Number of sales: {count}</p>"
    html += "<h3>Sales by staff</h3>"
    for person in by_staff:
        html += f"{person[0]} - {person[1]}<br>"
    html += "<h3>Sales by payment type</h3>"
    for pt in by_pay:
        html += f"{pt[0].upper()} - {pt[1]}<br>"
    html += "<h3>Debt payments received</h3>"
    for d in debt:
        html += f"{d[0].upper()} - {d[1]}<br>"
    html += "<h3>Items sold (single units)</h3>"
    for item in items:
        html += f"{item[0]} - {item[1]}<br>"
    return html


@app.route("/void/<int:sale_id>", methods=["GET", "POST"])
def void_sale(sale_id):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT voided FROM sales WHERE id = %s", (sale_id,))
    row = cur.fetchone()
    if not row or row[0]:
        db.close()
        return redirect("/history")
    if request.method == "POST":
        reason = request.form.get("reason", "").strip()
        if not reason:
            db.close()
            return redirect(f"/void/{sale_id}")
        cur.execute("UPDATE sales SET voided = 1 WHERE id = %s AND voided = 0", (sale_id,))
        if cur.rowcount == 1:
            cur.execute("SELECT product_id, units_sold FROM sale_items WHERE sale_id = %s", (sale_id,))
            for product_id, units in cur.fetchall():
                cur.execute("UPDATE products SET stock = stock + %s WHERE id = %s", (units, product_id))
            log_action(cur, "void_sale", f"sale #{sale_id}: {reason}")
        db.commit()
        db.close()
        return redirect("/history")
    db.close()
    html = f"<h2>Void sale #{sale_id}?</h2>"
    html += "<p>The items go back into stock and the sale stops counting in reports. This cannot be undone.</p>"
    html += f"<form method='post'>Reason: <input name='reason' maxlength='150' required autocomplete='off'><br><br><button type='submit' style='background:#c62828'>Yes, void sale #{sale_id}</button></form>"
    html += "<p><a href='/history'>Cancel</a></p>"
    return html


@app.route("/find")
def find():
    q = request.args.get("q", "").strip()
    html = "<h2>Find item</h2><p><a href='/'>Back to sale</a></p>"
    html += f"<form method='get'>Name: <input name='q' value=\"{escape(q)}\" autocomplete='off' autofocus> <button type='submit'>Search</button></form>"
    if not q:
        return html
    pattern = "%" + q + "%"
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT id, name, selling_price, stock FROM products WHERE name LIKE %s ORDER BY name", (pattern,))
    singles = cur.fetchall()
    cur.execute("SELECT id, pack_name, pack_price, units_per_pack FROM product_packs WHERE pack_name LIKE %s ORDER BY pack_name", (pattern,))
    packs = cur.fetchall()
    db.close()
    if not singles and not packs:
        return html + "<p style='color:red'>No item found</p>"
    html += "<table><tr><th>Item</th><th>Price</th><th>Info</th><th></th></tr>"
    for r in singles:
        html += f"<tr><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]} in stock</td><td><form method='post' action='/additem'><input type='hidden' name='key' value='p-{r[0]}'><button type='submit'>Add</button></form></td></tr>"
    for r in packs:
        html += f"<tr><td>{r[1]}</td><td>{r[2]}</td><td>pack of {r[3]}</td><td><form method='post' action='/additem'><input type='hidden' name='key' value='k-{r[0]}'><button type='submit'>Add</button></form></td></tr>"
    html += "</table>"
    return html


@app.route("/additem", methods=["POST"])
def additem():
    key = request.form["key"]
    if not re.fullmatch(r"[pk]-\d+", key):
        return redirect("/")
    cart = session.get("cart", {})
    new_qty = cart.get(key, 0) + 1
    if key not in cart:
        cart[key] = 0
        session["cart"] = cart
    resp = set_quantity(key, new_qty)
    cart = session.get("cart", {})
    if cart.get(key) == 0:
        del cart[key]
        session["cart"] = cart
    return resp


@app.route("/editpack/<int:pack_id>", methods=["GET", "POST"])
def editpack(pack_id):
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        cur.execute("SELECT pack_name, units_per_pack, pack_price FROM product_packs WHERE id = %s", (pack_id,))
        old = cur.fetchone()
        cur.execute(
            "UPDATE product_packs SET pack_name = %s, units_per_pack = %s, pack_price = %s WHERE id = %s",
            (request.form["pack_name"].strip(), request.form["units_per_pack"], request.form["pack_price"], pack_id),
        )
        if old:
            log_action(
                cur,
                "edit_pack",
                f"{old[0]}: items {old[1]} to {request.form['units_per_pack']}, price {old[2]} to {request.form['pack_price']}, "
                f"name now {request.form['pack_name'].strip()}",
            )
        db.commit()
        db.close()
        return redirect("/inventory")
    cur.execute("SELECT pack_name, units_per_pack, pack_price FROM product_packs WHERE id = %s", (pack_id,))
    k = cur.fetchone()
    db.close()
    if not k:
        return redirect("/inventory")
    html = f"<h2>Edit Pack {pack_id}</h2><p><a href='/inventory'>Back to Inventory</a></p><form method='post'>"
    html += f"Pack name: <input name='pack_name' value=\"{k[0]}\" required><br><br>"
    html += f"Items in pack: <input type='number' name='units_per_pack' value='{k[1]}' min='2' required><br><br>"
    html += f"Pack price: <input type='number' step='0.01' name='pack_price' value='{k[2]}' required><br><br>"
    html += "<button type='submit'>Save</button></form>"
    return html


@app.route("/delete/<int:product_id>", methods=["GET", "POST"])
def delete_product(product_id):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT name FROM products WHERE id = %s", (product_id,))
    p = cur.fetchone()
    if not p:
        db.close()
        return redirect("/inventory")
    cur.execute("SELECT COUNT(*) FROM sale_items WHERE product_id = %s", (product_id,))
    sold = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM stock_adjustments WHERE product_id = %s", (product_id,))
    adjusted = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM product_packs WHERE product_id = %s", (product_id,))
    pack_count = cur.fetchone()[0]
    if sold or adjusted:
        db.close()
        return (
            f"<h2>Cannot delete {p[0]}</h2>"
            "<p>This product already has sales or stock-adjustment records. "
            "Deleting it would break old receipts and reports.</p>"
            "<p><a href='/inventory'>Back to Inventory</a></p>"
        )
    if request.method == "POST":
        cur.execute("DELETE FROM product_packs WHERE product_id = %s", (product_id,))
        cur.execute("DELETE FROM products WHERE id = %s", (product_id,))
        log_action(cur, "delete_product", p[0])
        db.commit()
        db.close()
        return redirect("/inventory")
    db.close()
    html = f"<h2>Delete {p[0]}?</h2>"
    if pack_count:
        html += f"<p>Its {pack_count} pack(s) will be deleted too.</p>"
    html += "<p>This cannot be undone.</p>"
    html += "<form method='post'><button type='submit' style='background:#c62828;color:#fff'>Yes, delete</button></form>"
    html += "<p><a href='/inventory'>Cancel</a></p>"
    return html


@app.route("/deletepack/<int:pack_id>", methods=["GET", "POST"])
def delete_pack(pack_id):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT pack_name FROM product_packs WHERE id = %s", (pack_id,))
    k = cur.fetchone()
    if not k:
        db.close()
        return redirect("/inventory")
    cur.execute("SELECT COUNT(*) FROM sale_items WHERE pack_id = %s", (pack_id,))
    sold = cur.fetchone()[0]
    if sold:
        db.close()
        return (
            f"<h2>Cannot delete {k[0]}</h2>"
            "<p>This pack already appears on past sales. "
            "Deleting it would break old receipts and reports.</p>"
            "<p><a href='/inventory'>Back to Inventory</a></p>"
        )
    if request.method == "POST":
        cur.execute("DELETE FROM product_packs WHERE id = %s", (pack_id,))
        log_action(cur, "delete_pack", k[0])
        db.commit()
        db.close()
        return redirect("/inventory")
    db.close()
    html = f"<h2>Delete pack {k[0]}?</h2><p>This cannot be undone.</p>"
    html += "<form method='post'><button type='submit' style='background:#c62828;color:#fff'>Yes, delete</button></form>"
    html += "<p><a href='/inventory'>Cancel</a></p>"
    return html


@app.route("/adjust", methods=["GET", "POST"])
def adjust():
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        try:
            product_id = int(request.form["product_id"])
            counted = int(request.form["counted"])
        except ValueError:
            db.close()
            return redirect("/adjust")
        reason = request.form["reason"].strip()
        cur.execute("SELECT stock FROM products WHERE id = %s", (product_id,))
        row = cur.fetchone()
        if row and reason and counted >= 0:
            diff = counted - row[0]
            if diff != 0:
                cur.execute("UPDATE products SET stock = stock + %s WHERE id = %s", (diff, product_id))
                cur.execute(
                    "INSERT INTO stock_adjustments (product_id, staff_id, change_units, reason) VALUES (%s, %s, %s, %s)",
                    (product_id, session["staff_id"], diff, reason),
                )
                db.commit()
        db.close()
        return redirect("/adjust?done=1")
    cur.execute("SELECT id, name, stock FROM products ORDER BY name")
    products = cur.fetchall()
    cur.execute(
        "SELECT stock_adjustments.adj_time, products.name, stock_adjustments.change_units, stock_adjustments.reason, staff.name "
        "FROM stock_adjustments JOIN products ON stock_adjustments.product_id = products.id "
        "JOIN staff ON stock_adjustments.staff_id = staff.id "
        "ORDER BY stock_adjustments.id DESC LIMIT 20"
    )
    log = cur.fetchall()
    db.close()
    options = ""
    for p in products:
        options += f"<option value='{p[0]}'>{p[1]} (system: {p[2]})</option>"
    html = "<h2>Adjust Stock</h2><p><a href='/'>New Sale</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Saved</p>"
    html += "<form method='post'>"
    html += f"Item: <select name='product_id'>{options}</select><br><br>"
    html += "Counted stock now: <input type='number' name='counted' min='0' required><br><br>"
    html += "Reason: <input name='reason' maxlength='200' required><br><br>"
    html += "<button type='submit'>Adjust</button></form>"
    html += "<h3>Latest adjustments</h3><table><tr><th>Time</th><th>Item</th><th>Change</th><th>Reason</th><th>By</th></tr>"
    for r in log:
        html += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td><td>{r[4]}</td></tr>"
    html += "</table>"
    return html


@app.route("/staff/toggle/<int:staff_id>")
def staff_toggle(staff_id):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT role, active FROM staff WHERE id=%s", (staff_id,))
    target = cur.fetchone()
    if target and target[0] == "owner" and target[1]:
        cur.execute("SELECT COUNT(*) FROM staff WHERE role='owner' AND active=1")
        if cur.fetchone()[0] <= 1:
            db.close(); return redirect("/staff?last_owner=1")
    if staff_id != session["staff_id"] and target:
        cur.execute("UPDATE staff SET active = 1 - active WHERE id = %s", (staff_id,))
        log_action(cur, "staff_toggle", f"staff id {staff_id}")
        db.commit()
    db.close()
    return redirect("/staff")


@app.route("/customers", methods=["GET", "POST"])
def customers():
    db = get_db()
    cur = db.cursor()
    if request.method == "POST":
        cur.execute(
            "INSERT INTO customers (name, phone) VALUES (%s, %s)",
            (request.form["name"].strip(), request.form["phone"].strip() or None),
        )
        db.commit()
        db.close()
        return redirect("/customers?done=1")
    cur.execute("SELECT id, name, phone FROM customers ORDER BY name")
    rows = cur.fetchall()
    owed, paid = {}, {}
    if session.get("role") != "cashier":
        cur.execute(
            "SELECT sales.customer_id, SUM(sale_items.quantity * sale_items.price) FROM sale_items "
            "JOIN sales ON sale_items.sale_id = sales.id "
            "WHERE sales.voided = 0 AND sales.payment_type = 'owing' GROUP BY sales.customer_id"
        )
        owed = dict(cur.fetchall())
        cur.execute("SELECT customer_id, SUM(amount) FROM customer_payments GROUP BY customer_id")
        paid = dict(cur.fetchall())
    db.close()
    html = "<h2>Customers</h2><p><a href='/'>New Sale</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Customer added</p>"
    html += "<form method='post'>Name: <input name='name' required> Phone: <input name='phone'> <button type='submit'>Add customer</button></form><br>"
    html += "<table><tr><th>Name</th><th>Phone</th>" + ("<th>Owes</th>" if session.get("role") != "cashier" else "") + "</tr>"
    for r in rows:
        name = f"<a href='/customer/{r[0]}'>{r[1]}</a>" if session.get("role") != "cashier" else r[1]
        balance = f"<td>{owed.get(r[0], 0) - paid.get(r[0], 0)}</td>" if session.get("role") != "cashier" else ""
        html += f"<tr><td>{name}</td><td>{r[2] or ''}</td>{balance}</tr>"
    html += "</table>"
    return html


from decimal import Decimal


@app.route("/customer/<int:cid>", methods=["GET", "POST"])
def customer_page(cid):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT name, phone FROM customers WHERE id = %s", (cid,))
    c = cur.fetchone()
    if not c:
        db.close()
        return redirect("/customers")
    cur.execute(
        "SELECT SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "WHERE sales.voided = 0 AND sales.payment_type = 'owing' AND sales.customer_id = %s",
        (cid,),
    )
    owed = cur.fetchone()[0] or 0
    cur.execute("SELECT SUM(amount) FROM customer_payments WHERE customer_id = %s", (cid,))
    paid = cur.fetchone()[0] or 0
    balance = owed - paid
    if request.method == "POST":
        method = request.form.get("method", "cash")
        if method not in ("cash", "transfer", "pos"):
            method = "cash"
        try:
            amount = Decimal(request.form["amount"]).quantize(Decimal("0.01"))
            ok = 0 < amount <= balance
        except Exception:
            ok = False
        if ok:
            cur.execute(
                "INSERT INTO customer_payments (customer_id, staff_id, amount, method) VALUES (%s, %s, %s, %s)",
                (cid, session["staff_id"], amount, method),
            )
            audit_action(cur, "customer_payment", f"customer_id={cid}; amount={amount}; method={method}")
            db.commit()
        db.close()
        return redirect(f"/customer/{cid}?done=1" if ok else f"/customer/{cid}?bad=1")
    cur.execute(
        "SELECT sales.id, sales.sale_time, sales.voided, SUM(sale_items.quantity * sale_items.price) "
        "FROM sales JOIN sale_items ON sale_items.sale_id = sales.id "
        "WHERE sales.payment_type = 'owing' AND sales.customer_id = %s "
        "GROUP BY sales.id, sales.sale_time, sales.voided ORDER BY sales.id DESC LIMIT 50",
        (cid,),
    )
    sales_rows = cur.fetchall()
    cur.execute("SELECT pay_time, amount, method FROM customer_payments WHERE customer_id = %s ORDER BY id DESC LIMIT 50", (cid,))
    pays = cur.fetchall()
    db.close()
    html = f"<h2>{c[0]}</h2><p><a href='/customers'>Customers</a> | Phone: {c[1] or '-'}</p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Payment saved</p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>Amount must be above 0 and not more than the balance</p>"
    html += f"<h3>Balance owed: {balance}</h3>"
    html += "<form method='post'>Amount: <input type='number' step='0.01' name='amount' min='0.01' required> Paid by: <select name='method'><option value='cash'>Cash</option><option value='transfer'>Transfer</option><option value='pos'>POS</option></select> <button type='submit'>Record payment</button></form>"
    html += "<h3>Owing sales</h3><table><tr><th>Sale</th><th>Time</th><th>Total</th><th></th></tr>"
    for r in sales_rows:
        state = "<span style='color:red'>VOIDED</span> " if r[2] else ""
        html += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[3]}</td><td>{state}<a href='/receipt/{r[0]}'>Receipt</a></td></tr>"
    html += "</table><h3>Payments</h3><table><tr><th>Time</th><th>Amount</th><th>Method</th></tr>"
    for r in pays:
        html += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2].upper()}</td></tr>"
    html += "</table>"
    return html


@app.route("/return/<int:sale_id>", methods=["GET", "POST"])
def return_item(sale_id):
    db = get_db()
    cur = db.cursor()
    cur.execute("SELECT voided FROM sales WHERE id = %s", (sale_id,))
    sale = cur.fetchone()
    if not sale or sale[0]:
        db.close()
        return redirect("/history")
    if request.method == "POST":
        try:
            line_id = int(request.form["line_id"])
            n = int(request.form["qty"])
        except ValueError:
            db.close()
            return redirect(f"/return/{sale_id}")
        reason = request.form["reason"].strip()
        cur.execute(
            "SELECT product_id, quantity, units_sold, price FROM sale_items WHERE id = %s AND sale_id = %s",
            (line_id, sale_id),
        )
        line = cur.fetchone()
        if line and reason and 0 < n <= line[1]:
            product_id, quantity, units_sold, price = line
            per = units_sold // quantity
            cur.execute(
                "UPDATE sale_items SET quantity = quantity - %s, units_sold = units_sold - %s WHERE id = %s AND quantity >= %s",
                (n, n * per, line_id, n),
            )
            if cur.rowcount == 1:
                cur.execute("UPDATE products SET stock = stock + %s WHERE id = %s", (n * per, product_id))
                cur.execute(
                    "INSERT INTO sale_returns (sale_id, sale_item_id, staff_id, quantity, units, refund, reason) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (sale_id, line_id, session["staff_id"], n, n * per, n * price, reason),
                )
                db.commit()
        db.close()
        return redirect(f"/return/{sale_id}?done=1")
    cur.execute("SELECT id, product_id, pack_id, quantity, price FROM sale_items WHERE sale_id = %s AND quantity > 0", (sale_id,))
    lines = cur.fetchall()
    rows = ""
    for line_id, product_id, pack_id, qty, price in lines:
        if pack_id:
            cur.execute("SELECT pack_name FROM product_packs WHERE id = %s", (pack_id,))
        else:
            cur.execute("SELECT name FROM products WHERE id = %s", (product_id,))
        name = cur.fetchone()[0]
        rows += (
            f"<tr><td>{name}</td><td>{qty}</td><td>{price}</td><td>"
            f"<form method='post'><input type='hidden' name='line_id' value='{line_id}'>"
            f"<input type='number' name='qty' value='1' min='1' max='{qty}' style='width:90px'> "
            f"<input name='reason' placeholder='Reason' required> <button type='submit'>Return</button></form></td></tr>"
        )
    cur.execute(
        "SELECT sale_returns.return_time, sale_returns.quantity, sale_returns.refund, sale_returns.reason, staff.name "
        "FROM sale_returns JOIN staff ON sale_returns.staff_id = staff.id "
        "WHERE sale_returns.sale_id = %s ORDER BY sale_returns.id DESC",
        (sale_id,),
    )
    log = cur.fetchall()
    db.close()
    html = f"<h2>Return from sale #{sale_id}</h2><p><a href='/history'>Sales History</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Done. Items went back into stock. Give the customer the refund shown in the log.</p>"
    html += "<table><tr><th>Item</th><th>Qty</th><th>Price</th><th>Return</th></tr>" + rows + "</table>"
    html += "<h3>Returns on this sale</h3><table><tr><th>Time</th><th>Qty</th><th>Refund</th><th>Reason</th><th>By</th></tr>"
    for r in log:
        html += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td><td>{r[4]}</td></tr>"
    html += "</table>"
    return html


import csv
import io
from flask import Response


@app.route("/export")
def export_csv():
    try:
        start = datetime.strptime(request.args.get("from", ""), "%Y-%m-%d").date()
        end = datetime.strptime(request.args.get("to", ""), "%Y-%m-%d").date()
    except ValueError:
        return redirect("/reports/range")
    stop = end + timedelta(days=1)
    db = get_db()
    cur = db.cursor(pymysql.cursors.Cursor)
    cur.execute(
        "SELECT sales.id, sales.sale_time, staff.name, sales.payment_type, sale_items.product_id, sale_items.pack_id, "
        "sale_items.quantity, sale_items.price, sale_items.units_sold, sale_items.unit_cost "
        "FROM sale_items JOIN sales ON sale_items.sale_id = sales.id JOIN staff ON sales.staff_id = staff.id "
        "WHERE sales.voided = 0 AND sales.sale_time >= %s AND sales.sale_time < %s ORDER BY sales.id",
        (start, stop),
    )
    lines = cur.fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Sale", "Time", "Staff", "Payment", "Item", "Qty", "Price", "Amount", "Cost", "Profit"])
    for sid, t, staff_name, pay, product_id, pack_id, qty, price, units, ucost in lines:
        if pack_id:
            cur.execute("SELECT pack_name FROM product_packs WHERE id = %s", (pack_id,))
        else:
            cur.execute("SELECT name FROM products WHERE id = %s", (product_id,))
        name = cur.fetchone()[0]
        amount = qty * price
        cost = units * ucost if ucost is not None else ""
        profit = amount - cost if ucost is not None else ""
        w.writerow([sid, t, staff_name, pay, name, qty, price, amount, cost, profit])
    db.close()
    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=sales_{start}_to_{end}.csv"},
    )


def nav_bar():
    role = session.get("role", "cashier")
    primary = [("New Sale", "/"), ("My Day", "/myday"), ("Customers", "/customers")]
    secondary = [("Add Customer", "/addcustomer")]
    if role in ("manager", "owner"):
        primary.append(("Inventory", "/inventory"))
        secondary += [("Add Stock", "/restock"), ("Add Pack", "/addpack"), ("Adjust Stock", "/adjust"), ("Sales History", "/history")]
    if role == "owner":
        secondary += [("Add Product", "/addproduct"), ("Shop Settings", "/shop-settings"), ("Reports", "/reports"), ("Staff", "/staff"), ("Activity", "/activity")]
    shop = get_shop_settings()
    current = request.path
    html = "<header class='topbar'><div class='nav-left'>"
    html += f"<a class='brand' href='/'><span aria-hidden='true'>⌂</span><span>{shop['name']}</span></a>"
    html += "<nav aria-label='Main navigation'><ul class='nav-links'>"
    for label, url in primary:
        active = " active" if current == url else ""
        html += f"<li><a class='nav-link{active}' href='{url}'>{label}</a></li>"
    if secondary:
        html += "<li class='dropdown'><button type='button' class='nav-link dropdown-toggle'>More ▾</button><div class='dropdown-menu'>"
        for label, url in secondary:
            html += f"<a class='dropdown-item' href='{url}'>{label}</a>"
        html += "</div></li>"
    html += "</ul></nav></div><div class='nav-right'>"
    html += f"<span class='user-badge'>{session.get('name', '')} · {role.title()}</span>"
    html += "<a class='logout-link' href='/logout'>Logout</a>"
    html += "<button type='button' class='theme-toggle' id='themeToggle' aria-label='Toggle Day or Night theme'><span id='themeIcon'>☀️</span><span id='themeLabel'>Day</span></button>"
    return html + "</div></header>"


@app.route("/myday")
def myday():
    db = get_db()
    cur = db.cursor()
    cur.execute(
        "SELECT sales.payment_type, SUM(sale_items.quantity * sale_items.price) FROM sale_items "
        "JOIN sales ON sale_items.sale_id = sales.id "
        "WHERE sales.voided = 0 AND sales.staff_id = %s AND sales.sale_time >= CURDATE() "
        "GROUP BY sales.payment_type",
        (session["staff_id"],),
    )
    by_type = dict(cur.fetchall())
    cur.execute(
        "SELECT sales.id, sales.sale_time, sales.payment_type, sales.voided, SUM(sale_items.quantity * sale_items.price) "
        "FROM sales JOIN sale_items ON sale_items.sale_id = sales.id "
        "WHERE sales.staff_id = %s AND sales.sale_time >= CURDATE() "
        "GROUP BY sales.id, sales.sale_time, sales.payment_type, sales.voided "
        "ORDER BY sales.id DESC",
        (session["staff_id"],),
    )
    sales_rows = cur.fetchall()
    db.close()
    cash = by_type.get("cash", 0)
    transfer = by_type.get("transfer", 0)
    pos = by_type.get("pos", 0)
    owing = by_type.get("owing", 0)
    count = len([r for r in sales_rows if not r[3]])
    html = f"<h2>My day: {session['name']}</h2>"
    html += "<table><tr><th>Payment</th><th>Amount</th></tr>"
    html += f"<tr><td>Cash</td><td>{cash}</td></tr>"
    html += f"<tr><td>Transfer</td><td>{transfer}</td></tr>"
    html += f"<tr><td>POS</td><td>{pos}</td></tr>"
    html += f"<tr><td>Credit (owing)</td><td>{owing}</td></tr>"
    html += f"<tr><th>Total sold</th><th>{cash + transfer + pos + owing}</th></tr></table>"
    html += f"<p>Number of sales: {count}<br>Money received (cash + transfer + POS): <b>{cash + transfer + pos}</b></p>"
    html += "<h3>My sales today</h3><table><tr><th>Sale</th><th>Time</th><th>Payment</th><th>Total</th><th></th></tr>"
    for r in sales_rows:
        state = "<span style='color:red'>VOIDED</span> " if r[3] else ""
        html += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2].upper()}</td><td>{r[4]}</td><td>{state}<a href='/receipt/{r[0]}'>Receipt</a></td></tr>"
    html += "</table>"
    return html


@app.route("/addcustomer", methods=["GET", "POST"])
def addcustomer():
    if request.method == "POST":
        name = request.form["name"].strip()
        phone = request.form["phone"].strip() or None
        if not name:
            return redirect("/addcustomer?bad=1")
        db = get_db()
        cur = db.cursor()
        cur.execute("SELECT id FROM customers WHERE name = %s", (name,))
        if cur.fetchone():
            db.close()
            return redirect("/addcustomer?dup=1")
        cur.execute("INSERT INTO customers (name, phone) VALUES (%s, %s)", (name, phone))
        db.commit()
        db.close()
        return redirect("/addcustomer?done=1")
    html = "<h2>Add customer</h2><p><a href='/'>Back to sale</a></p>"
    if request.args.get("done"):
        html += "<p style='color:green'>Customer added. Pick them in the Customer list on the sales screen.</p>"
    if request.args.get("dup"):
        html += "<p style='color:red'>A customer with that name already exists. Pick them from the list instead.</p>"
    if request.args.get("bad"):
        html += "<p style='color:red'>Enter a name</p>"
    html += "<form method='post'>Name: <input name='name' required autocomplete='off'><br><br>"
    html += "Phone: <input name='phone' autocomplete='off'><br><br>"
    html += "<button type='submit'>Add customer</button></form>"
    return html



@app.route("/activity")
def activity():
    db = get_db()
    cur = db.cursor()
    cur.execute(
        "SELECT activity_log.log_time, staff.name, activity_log.action, activity_log.detail "
        "FROM activity_log JOIN staff ON activity_log.staff_id = staff.id "
        "ORDER BY activity_log.id DESC LIMIT 100"
    )
    rows = cur.fetchall()
    cur.execute("SELECT created_at, user_id, role, action, details FROM audit_logs ORDER BY id DESC LIMIT 100")
    audit_rows = cur.fetchall()
    db.close()
    html = "<h2>Activity</h2><p><a href='/'>New Sale</a> | <a href='/shop-settings'>Shop Settings</a></p><p>Latest 100 changes: who did what and when.</p>"
    html += "<table><tr><th>Time</th><th>Who</th><th>What</th><th>Details</th></tr>"
    for r in rows:
        html += f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{r[3]}</td></tr>"
    html += "</table><h3>Security and sensitive actions</h3><table><tr><th>Time</th><th>User ID</th><th>Role</th><th>Action</th><th>Details</th></tr>"
    for r in audit_rows:
        html += f"<tr><td>{r[0]}</td><td>{r[1] or ''}</td><td>{r[2]}</td><td>{r[3]}</td><td>{r[4]}</td></tr>"
    html += "</table>"
    return html


@app.errorhandler(500)
def server_error(e):
    return (
        "<h2>That did not work</h2>"
        "<p>The action was not completed. Go back to the sale screen and try again. "
        "If it keeps happening, tell the person who installed the system.</p>"
        "<p><a href='/'>Back to New Sale</a></p>"
    ), 500
