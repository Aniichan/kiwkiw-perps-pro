"""Payload order perps + validasi keras. Decimal string, nol float bocor.

OrderRequest venue (openapi): client_order_id, symbol, asset_class, side,
type, time_in_force wajib; qty XOR notional; position_effect open/close;
additionalProperties=false dan TIDAK ada field leverage. Field asing =
ditolak di sini sebelum journal, bukan ditolak venue sesudah n terbakar.
"""
from __future__ import annotations

import math
import re
from decimal import ROUND_DOWN, Decimal, InvalidOperation

from .config import ASSET_CLASS, SYMBOLS

_FIELDS = {"client_order_id", "symbol", "asset_class", "side", "type",
           "time_in_force", "qty", "notional", "limit_price",
           "position_effect"}
_TAG = re.compile(r"^mf1\.([0-9a-f]{8})\.([1-9][0-9]*)$")
_DEC = re.compile(r"^[0-9]+(\.[0-9]+)?$")


class PayloadError(ValueError):
    pass


def tag(commit8: str, n: int) -> str:
    if not isinstance(commit8, str) \
            or not re.fullmatch(r"[0-9a-f]{8}", commit8) \
            or commit8 == "00000000":
        raise PayloadError("commit8 placeholder/invalid ditolak live")
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise PayloadError("n tag invalid")
    return f"mf1.{commit8}.{n}"


def parse_tag(cid: str) -> tuple[str, int] | None:
    m = _TAG.fullmatch(cid or "")
    return (m.group(1), int(m.group(2))) if m else None


def fmt_decimal(value: float, places: int = 8) -> str:
    """Format qty TIDAK PERNAH membulatkan ke atas (cap probe): floor
    ke `places` desimal. Rounding biasa bisa menaikkan qty melewati
    cap notional yang sudah dicek."""
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise PayloadError(f"angka order invalid: {value!r}")
    quantum = Decimal(1).scaleb(-places)
    floored = Decimal(repr(value)).quantize(quantum, rounding=ROUND_DOWN)
    text = format(floored.normalize(), "f") if floored > 0 else "0"
    if text in ("", "0") or not _DEC.fullmatch(text):
        raise PayloadError(f"hasil rounding nol/invalid: {value!r} -> {text!r}")
    return text


def _dec(name: str, raw: object) -> Decimal:
    if not isinstance(raw, str) or not _DEC.fullmatch(raw):
        raise PayloadError(f"{name} wajib decimal string positif: {raw!r}")
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise PayloadError(f"{name} invalid: {raw!r}") from exc
    if value <= 0:
        raise PayloadError(f"{name} <= 0")
    return value


def build_order(*, commit8: str, n: int, symbol: str, side: str,
                position_effect: str, qty: float | str) -> dict:
    if symbol not in SYMBOLS:
        raise PayloadError(f"simbol di luar whitelist perp: {symbol!r}")
    if side not in ("buy", "sell"):
        raise PayloadError(f"side invalid: {side!r}")
    if position_effect not in ("open", "close"):
        raise PayloadError(f"position_effect invalid: {position_effect!r}")
    if position_effect == "open" and side != "buy":
        raise PayloadError("probe long-only: open wajib buy (short dilarang)")
    qty_text = qty if isinstance(qty, str) else fmt_decimal(qty)
    _dec("qty", qty_text)
    payload = {
        "client_order_id": tag(commit8, n),
        "symbol": symbol,
        "asset_class": ASSET_CLASS,
        "side": side,
        "type": "market",
        "time_in_force": "gtc",
        "qty": qty_text,
        "position_effect": position_effect,
    }
    validate_payload(payload, commit8)
    return payload


def validate_payload(payload: object, commit8: str) -> dict:
    """Probe hanya market qty-exact: notional tanpa qty dan market
    dengan limit_price DITOLAK di sini (journal tamper dikarantina
    pemanggil), bukan crash KeyError qty di engine/retry/reconcile."""
    if not isinstance(payload, dict):
        raise PayloadError("payload bukan objek")
    extra = set(payload) - _FIELDS
    if extra:
        raise PayloadError(
            f"field asing ditolak: {sorted(map(str, extra))}")
    if "notional" in payload:
        raise PayloadError(
            "notional ditolak: probe wajib qty exact (qty hilang/"
            "notional saja tidak bisa retry/flatten qty-exact)")
    if "limit_price" in payload:
        raise PayloadError(
            "limit_price ditolak: probe hanya market tanpa limit_price")
    if "qty" not in payload:
        raise PayloadError("qty wajib ada (notional saja ditolak)")
    cid = payload.get("client_order_id")
    parsed = parse_tag(cid) if isinstance(cid, str) else None
    if parsed is None or parsed[0] != commit8:
        raise PayloadError("tag mf1 tidak cocok commit8 final")
    if payload.get("symbol") not in SYMBOLS:
        raise PayloadError("simbol di luar whitelist")
    if payload.get("asset_class") != ASSET_CLASS:
        raise PayloadError("asset_class bukan crypto (purity perp)")
    if payload.get("type") != "market" or payload.get("time_in_force") != "gtc":
        raise PayloadError("probe hanya market/gtc (resting dilarang)")
    if payload.get("position_effect") not in ("open", "close"):
        raise PayloadError("position_effect invalid")
    if payload.get("side") not in ("buy", "sell"):
        raise PayloadError("side invalid")
    if payload.get("position_effect") == "open" and payload.get("side") != "buy":
        raise PayloadError("short dilarang")
    if payload.get("position_effect") == "close" and payload.get("side") != "sell":
        raise PayloadError("close long-only wajib sell (anti posisi berbalik)")
    qty_dec = _dec("qty", payload["qty"])
    if payload.get("position_effect") == "open":
        # Cap qty absolut open (tamper journal qty raksasa ditolak
        # sebelum kirim; close qty-exact posisi tidak dicap).
        max_qty = {"BTC-PERP.HYPERLIQUID": Decimal("0.01"),
                   "ETH-PERP.HYPERLIQUID": Decimal("0.2")}
        if qty_dec > max_qty[payload["symbol"]]:
            raise PayloadError(
                f"qty open {qty_dec} > cap absolut probe "
                f"{max_qty[payload['symbol']]} {payload['symbol']}")
    return payload


# -- Instruments venue: gerbang entry terikat, bukan cuma preflight ------
# Field venue yang diakui (alias). Min order + leverage cap wajib terbukti
# dari instruments saat itu juga; tidak terbaca = entry STOP, bukan tebak.
_MIN_QTY_KEYS = ("min_qty", "min_quantity", "minimum_qty")
_MIN_NOTIONAL_KEYS = ("min_notional", "minimum_notional", "min_order_value")
_INCREMENT_KEYS = ("qty_increment", "quantity_increment", "step_size",
                   "qty_step")
# Venue live 28 Des 2026: instruments perp hanya membawa
# leverage_factor ("1" BTC/ETH-PERP.HYPERLIQUID), tanpa max/default.
# Diakui sebagai cap+default sekaligus fail-closed: factor>1 kena
# gerbang default>1 STOP, konflik dgn alias lain = None STOP.
_MAX_LEV_KEYS = ("max_leverage", "leverage_cap", "maximum_leverage",
                 "leverage_factor")
_DEFAULT_LEV_KEYS = ("default_leverage", "leverage_default",
                     "leverage_factor")


def _inst_num(inst: dict, keys: tuple[str, ...]) -> float | None:
    """Alias venue: null di satu alias tidak menutupi nilai alias lain;
    alias yang konflik (dua nilai beda) atau sampah = None (tidak
    terbukti), bukan pilih yang enak."""
    found: float | None = None
    for key in keys:
        if key not in inst or inst[key] is None:
            continue
        raw = inst[key]
        if isinstance(raw, bool):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(value):
            return None
        if found is not None and value != found:
            return None  # alias konflik: tidak terbukti
        found = value
    return found


def instrument_limits(inst: object) -> dict:
    if not isinstance(inst, dict):
        return {}
    return {
        "min_qty": _inst_num(inst, _MIN_QTY_KEYS),
        "min_notional": _inst_num(inst, _MIN_NOTIONAL_KEYS),
        "qty_increment": _inst_num(inst, _INCREMENT_KEYS),
        "max_leverage": _inst_num(inst, _MAX_LEV_KEYS),
        "default_leverage": _inst_num(inst, _DEFAULT_LEV_KEYS),
    }


def validate_instrument(inst: object, symbol: str) -> list[str]:
    """[] = lulus. Perp+crypto+tradable+min+leverage-cap wajib terbukti."""
    if not isinstance(inst, dict):
        return [f"{symbol} instrument bukan objek"]
    problems = []
    if inst.get("symbol") != symbol:
        problems.append(f"{symbol} symbol instrument={inst.get('symbol')!r}")
    if inst.get("instrument_type") != "perp":
        problems.append(
            f"{symbol} instrument_type={inst.get('instrument_type')!r} != perp")
    if inst.get("asset_class") != ASSET_CLASS:
        problems.append(
            f"{symbol} asset_class={inst.get('asset_class')!r} != {ASSET_CLASS}")
    if inst.get("tradable") is not True:
        problems.append(f"{symbol} tradable={inst.get('tradable')!r} != true")
    limits = instrument_limits(inst)
    if limits["min_qty"] is None and limits["min_notional"] is None:
        problems.append(f"{symbol} min_qty/min_notional tidak terbukti")
    if limits["qty_increment"] is None:
        # Tanpa increment terbukti qty bisa melanggar step venue /
        # dibulatkan venue ke atas melewati cap: entry STOP.
        problems.append(f"{symbol} qty_increment tidak terbukti")
    for name in ("min_qty", "min_notional", "qty_increment"):
        value = limits[name]
        if value is not None and value <= 0:
            problems.append(f"{symbol} {name}={value} <= 0")
    if limits["max_leverage"] is None:
        problems.append(f"{symbol} leverage cap tidak terbukti di instruments")
    elif limits["max_leverage"] < 1:
        problems.append(f"{symbol} max_leverage={limits['max_leverage']} < 1")
    default_lev = limits["default_leverage"]
    if default_lev is not None and default_lev > 1:
        problems.append(
            f"{symbol} default_leverage={default_lev} > 1 (STOP entry)")
    return problems


def apply_instrument_limits(qty: float, price: float,
                            inst: dict) -> str:
    """Qty string exact dibulatkan TURUN ke increment (Decimal, nol
    float/rounding naik); di bawah min = PayloadError. Dilarang
    menaikkan size untuk mengejar min venue (cap probe beku).
    Increment hilang = STOP (tidak terbukti)."""
    limits = instrument_limits(inst)
    increment = limits["qty_increment"]
    if increment is None or increment <= 0:
        raise PayloadError("qty_increment venue tidak terbukti; STOP entry")
    if isinstance(qty, bool) or not math.isfinite(qty) or qty <= 0 \
            or isinstance(price, bool) or not math.isfinite(price) \
            or price <= 0:
        raise PayloadError("qty/price invalid sebelum increment")
    inc = Decimal(repr(increment))
    steps = (Decimal(repr(qty)) / inc).to_integral_value(
        rounding=ROUND_DOWN)
    qty_dec = steps * inc
    if qty_dec <= 0:
        raise PayloadError("qty sesudah increment nol/invalid")
    if limits["min_qty"] is not None \
            and qty_dec < Decimal(repr(limits["min_qty"])):
        raise PayloadError(
            f"qty {qty_dec} < min_qty venue {limits['min_qty']}; STOP, "
            "jangan naikkan size")
    notional = qty_dec * Decimal(repr(price))
    if limits["min_notional"] is not None \
            and notional < Decimal(repr(limits["min_notional"])):
        raise PayloadError(
            f"notional {notional:.4f} < min_notional venue "
            f"{limits['min_notional']}; STOP, jangan naikkan size")
    return format(qty_dec.normalize(), "f")
