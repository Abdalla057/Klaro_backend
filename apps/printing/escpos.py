from __future__ import annotations

import ipaddress
import re
import socket
import textwrap
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

ESC = b"\x1b"
GS = b"\x1d"
CP858 = 19


def _decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value if value is not None else 0))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _number(value: Any) -> str:
    number = _decimal(value)
    sign = "-" if number < 0 else ""
    text = f"{abs(number):,.2f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return sign + text.replace(",", " ")


def money(value: Any, currency: str = "XOF") -> str:
    label = (currency or "").strip()
    return f"{_number(value)} {label}".strip()


def wrap_text(value: Any, width: int) -> list[str]:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return [""]
    return textwrap.wrap(
        text,
        width=max(8, width),
        break_long_words=True,
        break_on_hyphens=False,
    ) or [""]


def _encode(value: str) -> bytes:
    return value.encode("cp858", errors="replace")


def _date_label(value: Any) -> str:
    if not value:
        return "-"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(value)


class EscPosBuilder:
    def __init__(self, paper_width: int = 80, cut: bool = False):
        self.paper_width = 58 if int(paper_width or 80) == 58 else 80
        self.width = 32 if self.paper_width == 58 else 48
        self.cut = bool(cut)
        self.buffer = bytearray()
        self.buffer += ESC + b"@"
        self.buffer += ESC + b"t" + bytes([CP858])

    def text(self, value: str) -> "EscPosBuilder":
        self.buffer += _encode(value)
        return self

    def line(self, value: str = "") -> "EscPosBuilder":
        self.text(value)
        self.buffer += b"\n"
        return self

    def feed(self, lines: int = 1) -> "EscPosBuilder":
        count = max(0, min(int(lines), 255))
        if count:
            self.buffer += ESC + b"d" + bytes([count])
        return self

    def align(self, mode: str = "left") -> "EscPosBuilder":
        value = {"left": 0, "center": 1, "right": 2}.get(mode, 0)
        self.buffer += ESC + b"a" + bytes([value])
        return self

    def bold(self, enabled: bool = True) -> "EscPosBuilder":
        self.buffer += ESC + b"E" + bytes([1 if enabled else 0])
        return self

    def double(self, enabled: bool = True) -> "EscPosBuilder":
        self.buffer += GS + b"!" + bytes([0x11 if enabled else 0x00])
        return self

    def separator(self, char: str = "-") -> "EscPosBuilder":
        return self.line(char * self.width)

    def two_col(self, left: Any, right: Any) -> "EscPosBuilder":
        left_text = str(left or "")
        right_text = str(right or "")
        if len(left_text) + 1 + len(right_text) <= self.width:
            self.line(left_text + " " * (self.width - len(left_text) - len(right_text)) + right_text)
            return self
        self.line(left_text)
        self.line(right_text.rjust(self.width))
        return self

    def wrapped_center(self, value: Any) -> "EscPosBuilder":
        self.align("center")
        for part in wrap_text(value, self.width):
            self.line(part)
        self.align("left")
        return self

    def wrapped_line(self, label: str, value: Any) -> "EscPosBuilder":
        text = f"{label}{value}" if label else str(value or "")
        for part in wrap_text(text, self.width):
            self.line(part)
        return self

    def finish(self) -> bytes:
        self.feed(3)
        if self.cut:
            self.buffer += GS + b"V" + bytes([66, 0])
        return bytes(self.buffer)


def render_invoice_receipt(
    payload: dict[str, Any],
    paper_width: int = 80,
    cut: bool = False,
    copies: int = 1,
) -> bytes:
    data = bytearray()
    for _ in range(max(1, min(int(copies or 1), 10))):
        data += _render_one(payload, paper_width, cut)
    return bytes(data)


def _render_one(payload: dict[str, Any], paper_width: int, cut: bool) -> bytes:
    builder = EscPosBuilder(paper_width=paper_width, cut=cut)
    seller = payload.get("seller") or {}
    customer = payload.get("customer") or {}
    totals = payload.get("totals") or {}
    meta = payload.get("meta") or {}
    currency = payload.get("currency") or "XOF"
    width = builder.width

    builder.align("center").bold(True)
    for part in wrap_text(seller.get("name") or "Commerce", width):
        builder.line(part)
    builder.bold(False)
    for key in ("address", "phone", "email", "tax_id"):
        value = seller.get(key)
        if value:
            for part in wrap_text(value, width):
                builder.line(part)
    builder.align("left").separator()

    builder.align("center").bold(True).line("TICKET DE VENTE").bold(False)
    builder.align("left")
    builder.line(f"No: {payload.get('number') or '-'}")
    builder.line(f"Date: {_date_label(payload.get('issued_at'))}")
    builder.line(f"Client: {customer.get('name') or 'Client'}")
    if customer.get("phone"):
        builder.line(f"Tel: {customer.get('phone')}")
    if meta.get("sale_reference"):
        builder.line(f"Ref vente: {meta.get('sale_reference')}")
    builder.separator()

    builder.bold(True)
    builder.two_col("ARTICLE", "TOTAL")
    builder.bold(False)
    builder.separator()

    for item in payload.get("lines") or []:
        name = item.get("name") or "Article"
        for part in wrap_text(name, width):
            builder.line(part)
        quantity = item.get("quantity") or "0"
        unit_price = money(item.get("unit_price"), currency)
        discount = _decimal(item.get("discount"))
        meta_text = f"{quantity} x {unit_price}"
        if discount:
            meta_text += f" remise {money(discount, currency)}"
        builder.two_col(meta_text, money(item.get("total"), currency))
        description = (item.get("description") or "").strip()
        if description and description != name:
            for part in wrap_text(description, width):
                builder.line(part)
        builder.separator()

    if not payload.get("lines"):
        builder.line("Aucune ligne")
        builder.separator()

    builder.two_col("TOTAL", money(totals.get("total"), currency))
    builder.two_col("PAYE", money(totals.get("paid"), currency))
    builder.bold(True)
    builder.two_col("RESTE A PAYER", money(totals.get("remaining"), currency))
    builder.bold(False)
    payments = [str(item).strip() for item in (totals.get("payment_modes") or []) if str(item).strip()]
    if payments:
        builder.wrapped_line("MODE(S): ", ", ".join(payments))
    if totals.get("status"):
        builder.line(f"Statut: {totals.get('status')}")

    footer = (payload.get("rendering") or {}).get("footer_text")
    if footer:
        builder.separator()
        builder.wrapped_center(footer)
    if meta.get("sale_reference"):
        builder.wrapped_center(f"Ref: {meta.get('sale_reference')}")
    return builder.finish()


def render_test_ticket(paper_width: int = 80, cut: bool = False) -> bytes:
    payload = {
        "document_type": "INVOICE",
        "document_id": 0,
        "number": "TEST-PRINT-001",
        "issued_at": datetime.now().isoformat(),
        "currency": "XOF",
        "seller": {
            "name": "KLARO PRINT ENGINE",
            "address": "Test imprimante thermique",
            "phone": "000000000",
            "email": "",
            "tax_id": "",
        },
        "customer": {"name": "Aïssata Traoré", "phone": "000000000"},
        "lines": [
            {
                "name": "Produit de test avec un libellé assez long pour vérifier le retour à la ligne",
                "description": "Ligne de contrôle",
                "unit": "pcs",
                "quantity": "2",
                "unit_price": "1250000",
                "discount": "0",
                "total": "2500000",
            }
        ],
        "totals": {
            "total": "2500000",
            "paid": "1000000",
            "remaining": "1500000",
            "status": "Partiellement payée",
            "payment_modes": ["ESPECES", "WAVE"],
        },
        "meta": {"sale_reference": "TEST-PRINT"},
        "rendering": {"footer_text": "Test ESC/POS: accents é è à ç ô û"},
    }
    return render_invoice_receipt(payload, paper_width=paper_width, cut=cut, copies=1)


def _normalize_host(value: Any) -> str:
    host = str(value or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def validate_network_endpoint(host: Any, port: Any = 9100) -> tuple[str, int]:
    normalized = _normalize_host(host)
    if not normalized:
        raise ValueError("Adresse IP de l'imprimante manquante.")
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError as exc:
        raise ValueError("Adresse IP invalide. Utilisez une adresse IPv4/IPv6 de votre réseau local.") from exc
    if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_global:
        raise ValueError("Seules les imprimantes du réseau local privé sont autorisées.")
    if not (address.is_private or address.is_link_local):
        raise ValueError("Adresse hors réseau local privé refusée.")
    try:
        port_number = int(port if port is not None else 9100)
    except (TypeError, ValueError) as exc:
        raise ValueError("Port invalide.") from exc
    if port_number < 1 or port_number > 65535:
        raise ValueError("Le port doit être compris entre 1 et 65535.")
    return str(address), port_number


def network_endpoint(printer) -> tuple[str, int]:
    config = printer.connection_config or {}
    host = config.get("host") or config.get("ip")
    port = config.get("port", 9100)
    return validate_network_endpoint(host, port)


def send_network_bytes(printer, data: bytes, timeout: float = 4.0) -> dict[str, Any]:
    host, port = network_endpoint(printer)
    started = time.perf_counter()
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.settimeout(timeout)
        connection.sendall(data)
    elapsed = round((time.perf_counter() - started) * 1000, 1)
    return {"host": host, "port": port, "bytes": len(data), "latency_ms": elapsed}


def probe_network_printer(printer, timeout: float = 3.0) -> dict[str, Any]:
    host, port = network_endpoint(printer)
    started = time.perf_counter()
    with socket.create_connection((host, port), timeout=timeout):
        pass
    elapsed = round((time.perf_counter() - started) * 1000, 1)
    return {"host": host, "port": port, "latency_ms": elapsed}
