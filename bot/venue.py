"""Transport venue lewat helper vault (key tidak pernah masuk proses bot).

Helper: custom.predicted-gg-perps/bin/predicted.py (surrogate Secure
Vault, host terkunci predicted.gg). Perintah: account, positions,
orders, instruments, window <handle>, place-order <file.json>.
Kontrak helper (wajib dipenuhi connector, fail-closed bila beda):
- orders: objek {items|orders: [...], has_more: false} tuntas; bare list
  atau has_more bukan false = pagination tidak terbukti, entry blokir.
- positions/instruments: list objek, atau {items|positions|instruments}.
- Envelope HTTP {status, body} dikenali di mana pun.
Klasifikasi order (anti dobel): 429 = TransportRateLimited (journal
dipertahankan, retry payload+id sama sesudah Retry-After), 408/5xx/
timeout/output rusak/kode tak dikenal = TransportAmbiguous (mungkin
mendarat; retry hanya payload+id persis sama sesudah reconcile tuntas),
4xx definitif lain = TransportReject. 429/5xx TIDAK PERNAH reject:
menghapus journal di situ = order kedua dengan n baru.
Bentuk baca salah = TransportAmbiguous, bukan []/{} fail-open.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from .client import instrument_limits, validate_instrument
from .config import (Config, HANDLE, SLUG, SYMBOLS,
                     account_identity_problems, bind_venue_problems,
                     cid_invisible_codepoints, cid_is_bind_near_miss,
                     cid_normalized)
from .engine import (NONTERMINAL, TERMINAL, TransportAmbiguous,
                     TransportRateLimited, TransportReject)
from .feed import validate_quote

_DEFINITIVE_CODE = re.compile(
    r"(invalid|validation|insufficient|size_cap|unauthorized|forbidden|"
    r"not_found|bad_request|unprocessable)", re.I)


def _status_of(data: object) -> int | None:
    if not isinstance(data, dict):
        return None
    for key in ("status", "http_status", "status_code", "code"):
        raw = data.get(key)
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int) and 100 <= raw <= 599:
            return raw
        if isinstance(raw, str) and re.fullmatch(r"[1-5][0-9][0-9]", raw):
            return int(raw)
    return None


def _retry_after(data: object) -> str:
    if isinstance(data, dict):
        for key in ("retry_after", "retry-after", "Retry-After"):
            if data.get(key) is not None:
                return str(data[key])
        headers = data.get("headers")
        if isinstance(headers, dict):
            for key, value in headers.items():
                if str(key).lower() == "retry-after":
                    return str(value)
        body = data.get("body")
        if isinstance(body, dict):
            return _retry_after(body)
    return ""


def _raise_for_status(status: int, data: object, context: str) -> None:
    if status == 429:
        retry = _retry_after(data)
        raise TransportRateLimited(
            f"{context} 429 rate-limited"
            + (f" Retry-After={retry}" if retry else "")
            + "; journal dipertahankan, retry id sama")
    if status == 408 or status >= 500:
        raise TransportAmbiguous(
            f"{context} {status}: mungkin mendarat; reconcile dulu, "
            "retry hanya payload+id sama")
    if 400 <= status < 500:
        raise TransportReject(f"{context} ditolak venue {status}", str(status))


class HelperTransport:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _run(self, *args: str) -> object:
        if not self.cfg.helper.is_file():
            raise TransportAmbiguous(f"helper vault tidak ada: {self.cfg.helper}")
        try:
            proc = subprocess.run(
                [self.cfg.python, str(self.cfg.helper), *args],
                capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired as exc:
            raise TransportAmbiguous("helper timeout") from exc
        out = proc.stdout.strip()
        try:
            data = json.loads(out) if out else None
        except json.JSONDecodeError as exc:
            raise TransportAmbiguous(
                f"output helper bukan JSON (exit {proc.returncode})") from exc
        # Envelope HTTP dikenali sebelum exit code: status menentukan kelas.
        if isinstance(data, dict) and "status" in data and "body" in data:
            status = _status_of(data)
            if status is None:
                raise TransportAmbiguous("envelope status tidak terbaca")
            if status >= 400:
                _raise_for_status(status, data, "venue")
            if proc.returncode != 0:
                raise TransportAmbiguous(
                    f"helper exit {proc.returncode} tapi status {status}")
            return data["body"]
        if proc.returncode != 0:
            status = _status_of(data)
            if status is not None and status >= 400:
                _raise_for_status(status, data, "venue")
            code = str(data.get("code", "")) if isinstance(data, dict) else ""
            if code and _DEFINITIVE_CODE.search(code):
                raise TransportReject(f"venue menolak ({code})", code)
            # Exit nonzero tanpa status definitif = ambigu, bukan reject:
            # order bisa saja mendarat sebelum helper gagal.
            raise TransportAmbiguous(
                f"helper exit {proc.returncode} kode={code!r} tidak definitif")
        if isinstance(data, dict) and data.get("error"):
            status = _status_of(data)
            if status is not None and status >= 400:
                _raise_for_status(status, data, "venue")
            raise TransportAmbiguous(f"helper error tanpa status: "
                                     f"{str(data.get('error'))[:120]}")
        return data

    @staticmethod
    def _items(data: object, keys: tuple[str, ...], what: str) -> list:
        if isinstance(data, dict):
            for key in keys:
                if key in data:
                    data = data[key]
                    break
            else:
                raise TransportAmbiguous(
                    f"bentuk {what} tidak dikenal: kunci {sorted(data)[:6]}")
        if not isinstance(data, list) \
                or not all(isinstance(x, dict) for x in data):
            raise TransportAmbiguous(f"bentuk {what} bukan list objek")
        return data

    def account(self) -> dict:
        data = self._run("account")
        if not isinstance(data, dict) or not data:
            raise TransportAmbiguous("account venue bentuk tidak dikenal")
        return data

    def positions(self) -> list:
        return self._items(self._run("positions"),
                           ("items", "positions"), "positions")

    def orders(self) -> list:
        data = self._run("orders")
        if not isinstance(data, dict) or data.get("has_more") is not False:
            raise TransportAmbiguous(
                "orders pagination tidak terbukti tuntas "
                "(wajib objek has_more=false); entry blokir")
        return self._items(data, ("items", "orders"), "orders")

    def instruments(self) -> list:
        return self._items(self._run("instruments"),
                           ("items", "instruments"), "instruments")

    def window(self) -> dict:
        # Reject/error window = purity tidak terbukti, bukan {} lulus.
        try:
            data = self._run("window", HANDLE)
        except TransportReject as exc:
            raise TransportAmbiguous(
                "window reject, purity tidak terbukti") from exc
        if isinstance(data, dict):
            gates = data.get("gates") or data
            if isinstance(gates, dict) and gates:
                return gates
        raise TransportAmbiguous("window bentuk tidak dikenal, "
                                 "purity tidak terbukti")

    def place_order(self, payload: dict) -> dict:
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            json.dump(payload, fh)
            path = fh.name
        try:
            data = self._run("place-order", path)
        finally:
            Path(path).unlink(missing_ok=True)
        if not isinstance(data, dict) or not data:
            raise TransportAmbiguous("ack order bentuk tidak dikenal")
        return data


def preflight_instruments(transport) -> dict:
    """Simbol wajib terbukti perp+tradable+min+leverage-cap saat itu juga.
    Fungsi yang sama menggerbangi entry di engine (validate_instrument).
    Baris dobel untuk simbol whitelist = masalah (yang bagus tidak boleh
    menutupi yang buruk tergantung urutan)."""
    found = {}
    problems: list[str] = []
    for inst in transport.instruments():
        if isinstance(inst, dict) and inst.get("symbol") in SYMBOLS:
            symbol = inst["symbol"]
            if symbol in found:
                problems.append(f"{symbol} instruments dobel di venue")
                continue
            found[symbol] = inst
    limits = {}
    for symbol in SYMBOLS:
        inst = found.get(symbol)
        if inst is None:
            problems.append(f"{symbol} tidak ada di instruments")
            continue
        problems.extend(validate_instrument(inst, symbol))
        limits[symbol] = instrument_limits(inst)
    return {"slug": SLUG, "handle": HANDLE, "found": sorted(found),
            "limits": limits, "problems": problems, "ok": not problems}


def _pf_num(raw: object) -> float | None:
    import math
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def preflight_all(transport, feed=None, bind_cid=None,
                  expected_agent_id=None) -> dict:
    """Preflight penuh: instruments + equity + positions + orders +
    purity window + feed. Exit 0 HANYA bila semua terbukti bersih;
    purity rusak/feed mati/posisi asing tidak boleh exit 0.
    expected_agent_id (receipt bound): account agent_id wajib persis
    + handle bila hadir wajib HANDLE; key agent lain = tidak ok.
    Pra-bind (expected None): agent/handle hadir tetap wajib sah."""
    problems: list[str] = []
    report: dict = {}
    try:
        inst = preflight_instruments(transport)
        report["instruments"] = inst
        problems.extend(inst["problems"])
    except Exception as exc:
        problems.append(f"instruments error: {exc}")
    try:
        account = transport.account()
        equity = _pf_num(account.get("equity")) \
            if isinstance(account, dict) else None
        report["equity"] = equity
        for prob in account_identity_problems(account,
                                              expected_agent_id):
            problems.append(f"identitas account venue: {prob}")
        if equity is None or equity <= 0:
            problems.append("equity venue tidak terbaca/<=0")
    except Exception as exc:
        problems.append(f"account error: {exc}")
    try:
        positions = transport.positions()
        report["positions"] = len(positions)
        seen: set = set()
        for pos in positions:
            if not isinstance(pos, dict):
                problems.append("posisi venue bentuk asing")
                continue
            symbol = str(pos.get("symbol", "") or "")
            qty = _pf_num(pos.get("qty"))
            if qty is None:
                problems.append(f"qty posisi {symbol or '?'} tidak terbaca")
                continue
            if qty == 0:
                continue
            if symbol in seen:
                problems.append(f"posisi {symbol} dobel di venue")
            seen.add(symbol)
            if symbol not in SYMBOLS or qty < 0:
                problems.append(f"posisi asing/short: {symbol} qty={qty}")
                continue
            lev = _pf_num(pos.get("leverage"))
            if lev is None or lev <= 0 or lev > 1:
                problems.append(
                    f"leverage {symbol}={pos.get('leverage')!r} "
                    "tidak terbukti <=1")
            mark = _pf_num(pos.get("mark_price"))
            liq = _pf_num(pos.get("liquidation_price"))
            if mark is None or liq is None or mark <= 0 or liq <= 0 \
                    or liq >= mark:
                problems.append(
                    f"likuidasi long {symbol} tidak di bawah mark "
                    f"(mark={pos.get('mark_price')!r} "
                    f"liq={pos.get('liquidation_price')!r})")
            elif (mark - liq) / mark < 0.50:
                problems.append(
                    f"jarak likuidasi {symbol} "
                    f"{(mark - liq) / mark:.1%} < 50%")
    except Exception as exc:
        problems.append(f"positions error: {exc}")
    try:
        orders = transport.orders()
        report["orders"] = len(orders)
        cids = [str(o.get("client_order_id", "") or "")
                for o in orders if isinstance(o, dict)]
        if len(cids) != len(orders):
            problems.append("orders venue bentuk asing")
        dup = {c for c in cids if c and cids.count(c) > 1}
        if dup:
            problems.append(f"orders cid dobel di venue: {sorted(dup)[:3]}")
        # Bind mf1: LAIN status APA PUN (ronde10: terminal
        # cancelled/expired/filled termasuk near-miss invisible)
        # = preflight tidak ok, pra-bind maupun sesudah bound:
        # bind kedua pernah accepted, denominator/purity asing.
        # Order hidup selain bind resting persis juga tidak ok:
        # entry berikutnya bisa dobel/flip di atas order itu.
        for order in orders:
            if not isinstance(order, dict):
                continue
            status = str(order.get("status", "") or "").strip().lower()
            cid = str(order.get("client_order_id", "") or "")
            if cid_is_bind_near_miss(order.get("client_order_id")) \
                    and cid != bind_cid:
                problems.append(
                    f"bind mf1: lain di venue cid={cid!r} "
                    f"status={status!r}"
                    + (" tapi record belum bound: catat receipt via "
                       "bind recovery dulu, jangan bind kedua"
                       if bind_cid is None else
                       " != cid receipt: dobel bind/denominator asing")
                    + ", entry STOP")
                continue
            if status in TERMINAL:
                raw_cid = order.get("client_order_id")
                invisible = cid_invisible_codepoints(raw_cid)
                if not isinstance(raw_cid, str) or invisible \
                        or not cid_normalized(raw_cid):
                    # Ronde11 P1 + ronde12 sisa P1: cid
                    # type-confusion (list/int/None/bool/dict,
                    # termasuk hilang) DAN cid string kosong/
                    # whitespace/invisible-only/tersisip (kosong
                    # sesudah normalisasi) bind-shaped terminal =
                    # preflight tidak ok pra-bind maupun sesudah
                    # bound, vonis sama engine halt.
                    detail = (
                        f"bukan string {raw_cid!r}"
                        if not isinstance(raw_cid, str) else
                        "kosong/whitespace/invisible "
                        f"{raw_cid!r}"
                        + (f" {'/'.join(invisible)}"
                           if invisible else ""))
                    problems.append(
                        "order venue terminal client_order_id "
                        f"{detail} status={status!r}: isi tak "
                        "terbukti, entry STOP")
                continue
            if cid and bind_cid == cid \
                    and not bind_venue_problems(
                        order, cid,
                        expected_agent_id=expected_agent_id):
                continue
            if cid_invisible_codepoints(cid):
                problems.append(
                    f"order venue cid invisible/format/control "
                    f"{cid!r} {'/'.join(cid_invisible_codepoints(cid))}"
                    ": isi tak terbukti, entry STOP")
            elif status in NONTERMINAL:
                problems.append(
                    f"order venue non-terminal {cid or '(kosong)'} "
                    f"{order.get('symbol')!r}/"
                    f"{order.get('position_effect')!r} status={status}: "
                    "entry STOP sampai terminal/reconcile")
            else:
                problems.append(
                    f"order venue status asing {status!r} "
                    f"cid={cid or '(kosong)'}: isi tak terbukti")
        report["bound"] = bind_cid is not None
        if bind_cid is not None:
            bind_orders = [o for o in orders if isinstance(o, dict)
                           and o.get("client_order_id") == bind_cid]
            # Bind mf1: lain status apa pun sudah dilaporkan loop
            # di atas (ronde10), tidak didobel di sini.
            if not bind_orders:
                problems.append(
                    "receipt bind tidak terbukti di orders venue "
                    "(receipt palsu/belum mendarat)")
            else:
                # Isi venue wajib persis payload bind, bukan cid+status
                # saja: symbol/qty/price/side/type/tif/asset_class/
                # filled_qty semua dicocokkan.
                for row in bind_orders:
                    for prob in bind_venue_problems(
                            row, bind_cid,
                            expected_agent_id=expected_agent_id):
                        problems.append(f"isi bind venue: {prob}")
    except Exception as exc:
        problems.append(f"orders error: {exc}")
    try:
        gates = transport.window()
        report["window"] = gates
        if not isinstance(gates, dict):
            problems.append("window purity bentuk asing")
        else:
            for key in ("pre_window_fills", "out_of_class_fills",
                        "liquidations"):
                value = _pf_num(gates.get(key))
                if value is None or value < 0:
                    problems.append(f"purity {key} tidak terbukti")
                elif value > 0:
                    problems.append(f"purity rusak {key}={value:g}")
    except Exception as exc:
        problems.append(f"window error: {exc}")
    if feed is None:
        problems.append("feed tidak dicek di preflight")
    else:
        quotes = {}
        for symbol in SYMBOLS:
            try:
                quote = feed.quote(symbol)
                if getattr(quote, "symbol", None) != symbol:
                    problems.append(f"feed {symbol} symbol quote salah")
                else:
                    # Gerbang feed penuh sama engine: crossed/stale/
                    # spread/mark/funding non-finite = preflight
                    # tidak ok, bukan cuma symbol cocok.
                    validate_quote(quote)
                    quotes[symbol] = {"bid": quote.bid, "ask": quote.ask,
                                      "mark": quote.mark}
            except Exception as exc:
                problems.append(f"feed {symbol} error: {exc}")
        report["feed"] = quotes
    report["problems"] = problems
    report["ok"] = not problems
    return report
