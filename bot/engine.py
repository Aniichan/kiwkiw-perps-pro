"""Orkestrasi tick probe perps: reconcile -> gerbang -> journal -> kirim.

Satu kiriman per maksud; pending memblokir plan sejenis; ambiguous/429/5xx
= journal dipertahankan + berhenti + baca venue tuntas, retry hanya
payload+id persis sama (pending yang tidak terlihat di venue). Flatten
keselamatan (qty-exact venue, position_effect=close) tidak digerbangi
feed/kill/halt/error baca orders-account-window-instruments: positions
dibaca independen, error baca lain hanya memblokir entry. Pengecualian
akar: orders venue non-terminal per simbol (bind resting persis kecuali)
memblokir retry/flatten/window-close/open baru simbol itu, isi tak
terbukti = halt, tanpa simbol terbaca = blokir semua kiriman. Leverage/
likuidasi tidak terbaca = fail-closed (halt entry + flatten), bukan lolos.
Pace: 3 jendela holding >=12 jam x 2 simbol x open+close = 12 fills
(gate 10) + 1 jendela makeup 2 Jan hanya untuk simbol yang dibutuhkan
mengejar target bila leg gagal; pace tak terkejar = entry berhenti.
Entry terikat instruments venue tiap tick (perp/tradable/min/leverage
cap terbukti) — preflight saja tidak cukup.
Identitas trading terikat receipt bind (ronde7): expected agent =
receipt.agent_id (load_config; nol env override). Account venue
terbaca dengan agent_id asing/hilang atau handle asing = key agent
lain terbukti: SEMUA kiriman tick itu ditahan (open/retry/close/
flatten/window-close — trading di akun lain bukan flatten kita).
Account error (identitas tak terbaca, bukan terbukti asing) tetap
arsitektur lama: entry blokir, flatten/close qty-exact jalan.
Fill tagged terhitung pace hanya identitas lengkap: expected agent
terikat receipt + agent_id persis receipt + metadata 9 field HADIR
semua dan sah + nol field asing di market; selain itu fills tidak
naik + halt entry. Ack/pending echo wajib agent_id persis receipt
(hilang = beda), klaim fill (filled/partial/filled_qty>0) wajib
metadata 9 lengkap.
Urutan tick live (ronde8): identitas account dibaca SEBELUM
reconcile. Account asing/hilang/handle asing, receipt tak terikat,
atau account error = orders venue tidak terbukti milik agent ini:
reconcile DITAHAN (state nol kontaminasi fills/tagged/untagged/
next_n/pending/fees/intent dari orders agent lain). Account asing
terbukti/unbound = nol kiriman + positions/window tidak dinilai;
account error (bukan terbukti asing) flatten qty-exact positions
tetap jalan, entry+reconcile tahan.
Ronde9: bind resting yang dikecualikan HANYA cid receipt persis —
bind mf1: lain (termasuk near-miss invisible/format/control
Unicode ternormalisasi) resting/status asing = halt entry tick
live (flatten qty-exact tetap jalan). tagged_accepted hanya naik
untuk agent_id persis receipt/expected; tagged asing/hilang/
expected kosong tidak naik + halt, status terminal apa pun.
Ronde10: bind mf1: lain status APA PUN (terminal cancelled/
expired/filled/canceled/rejected termasuk near-miss invisible)
= halt entry — bind kedua pernah accepted walau sudah terminal;
bind receipt sendiri tidak resting persis juga halt. Preflight
pra-bind vonis sama. tagged_accepted hanya naik untuk identitas
lengkap: agent persis receipt + race persis (simbol whitelist/
crypto/market/gtc/effect-side) + qty/filled_qty konsisten status
+ nol field asing + metadata 9 hadir semua dan sah untuk
terminal/partial (non-terminal resting: nilai metadata hadir
wajib sah, kehadiran tidak dipaksa anti-deadlock bentuk list
venue); selain itu tidak naik + halt, dinilai per baris mentah
(baris asing tidak ditutupi dedupe cid sama).
Ronde11: bind cid receipt ABSEN dari orders venue live bound =
halt entry + venue_entry_block (divergensi preflight ditutup;
orders kosong/terminal asing saja bukan bukti bind mendarat),
flatten qty-exact tetap jalan. Konflik dobel cid sama kunci apa
pun masuk tagged_bad: pemenang dedupe tidak menaikkan
tagged_accepted/fills dan pending cid itu tidak diselesaikan.
Cid bukan string (list/int/None/dll) status terminal = halt
entry engine + preflight tidak ok (type-confusion bind-shaped
tidak lolos sebagai untagged polos); non-terminal sudah halt +
blokir simbol lewat klasifikasi isi tak terbukti.
Ronde12: cid string terminal kosong/whitespace/invisible-only
atau mengandung invisible/format/control/whitespace (kosong
sesudah normalisasi termasuk) bind-shaped vonis sama halt entry
+ preflight tidak ok pra/sesudah bound, flatten tetap jalan;
kontrol cid asing sah terminal tetap jalan.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .client import (PayloadError, apply_instrument_limits, build_order,
                     instrument_limits, parse_tag, validate_instrument,
                     validate_payload)
from .feed import validate_quote
from .config import (ADVERSE_MOVE_FLATTEN, ASSET_CLASS, BLACKOUT,
                     Config, DEADLINE,
                     FLAT_BEFORE_DEADLINE_H, FUNDING_BLOCK_BP, HOLD_HOURS,
                     LIQ_DISTANCE_FLATTEN, LOSS_STOP_FRAC, FEE_BUDGET_FRAC,
                     MAX_LEVERAGE_READBACK, MIN_LIQ_DISTANCE_ENTRY,
                     NO_OPEN_BEFORE_DEADLINE_H, ORDER_METADATA_FIELDS,
                     REJECT_BREAKER, SYMBOLS, TARGET_FILLS, WINDOW_OPEN,
                     account_identity_problems, bind_venue_problems,
                     bound_agent_id, bound_bind_cid, caps,
                     cid_invisible_codepoints, cid_is_bind_near_miss,
                     cid_normalized, order_metadata_problems)
from .lock import FileLock
from .state import StateError, default_state, load_state, save_state

# Jadwal jendela (UTC): open 09:00 WIB, close 21:00 WIB hari sama (12 jam).
# Jendela 4 = makeup buffer pace 2 Jan, hanya bila fills < target.
WINDOWS = [
    (datetime(2026, 12, 29, 2, 0, tzinfo=timezone.utc),
     datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)),
    (datetime(2026, 12, 30, 2, 0, tzinfo=timezone.utc),
     datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)),
    (datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc),
     datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)),
    (datetime(2027, 1, 2, 2, 0, tzinfo=timezone.utc),
     datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc)),
]
MAKEUP_WINDOW = 4
GATE_FILLS = 10
TERMINAL = {"filled", "rejected", "cancelled", "canceled", "expired"}
NONTERMINAL = {"accepted", "open", "pending", "new", "working",
               "partially_filled", "partial"}
ACK_OK = {"accepted", "filled", "partially_filled", "partial", "open",
          "pending", "new", "working"}


class TransportReject(Exception):
    """4xx definitif venue (bukan 429/408)."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


class TransportAmbiguous(Exception):
    """Timeout/408/5xx/output rusak: order mungkin mendarat."""


class TransportRateLimited(TransportAmbiguous):
    """429: belum tentu mendarat; journal tahan, retry id sama."""


@dataclass
class TickResult:
    actions: list[str] = field(default_factory=list)
    blocked: str | None = None


def _f(raw: object, default: float = 0.0) -> float:
    value = _strict(raw)
    return default if value is None else value


def _strict(raw: object) -> float | None:
    """Angka venue ketat: bool/NaN/inf/teks sampah = None (fail-closed)."""
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _qty_text(raw: object) -> str:
    """Qty venue exact ke decimal polos. String notasi ilmiah venue
    ("1e-3") WAJIB bisa flatten: parse Decimal lalu format polos,
    bukan diteruskan mentah ke regex payload yang menolaknya."""
    if isinstance(raw, bool) or raw is None:
        raise PayloadError(f"qty venue tidak terbaca: {raw!r}")
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise PayloadError(f"qty venue invalid: {raw!r}") from exc
    if not value.is_finite() or value <= 0:
        raise PayloadError(f"qty venue <= 0/invalid: {raw!r}")
    return format(value.normalize(), "f")


def _status(raw: object) -> str:
    """Status venue dinormalisasi case/space ("FILLED" == "filled")."""
    return str(raw or "").strip().lower()


class Engine:
    def __init__(self, cfg: Config, transport, feed):
        self.cfg = cfg
        self.transport = transport
        self.feed = feed
        self._unsafe_flatten: set[str] = set()
        self._attempted: set[str] = set()
        self._instruments: dict | None = None
        self._instruments_error: str | None = None
        # Blokir orders venue non-terminal tick ini (diisi reconcile):
        # simbol whitelist dengan order hidup di venue tidak boleh
        # dikirimi retry/flatten/window-close/open baru (dobel/flip/
        # reopen); isi tak terbukti tanpa simbol = blokir semua kiriman
        # + halt. Bind resting persis dikecualikan.
        self._venue_block_symbols: set[str] = set()
        self._venue_block_all: str | None = None
        self._venue_entry_block: str | None = None
        # Identitas receipt tick ini; _identity_block = nol kiriman
        # apa pun (key agent lain terbukti / identitas live tak terikat).
        self._expected_agent_id: str | None = None
        self._expected_bind_cid: str | None = None
        self._identity_block: str | None = None

    def _resolve_identity(self) -> None:
        """Expected agent dari cfg.agent_id (load_config mengisinya
        HANYA dari receipt bound) disilang PREDICTED.json di repo_root
        bila file ada: receipt beda/rusak sesudah load = blokir.
        Live tanpa expected = tidak terikat receipt = nol trading.
        Dry-run simulasi tanpa identitas venue."""
        cfg_agent = getattr(self.cfg, "agent_id", None)
        problems: list[str] = []
        if cfg_agent is not None and not (
                isinstance(cfg_agent, str)
                and re.fullmatch(r"agt_[a-z0-9]{26}", cfg_agent)):
            problems.append(f"cfg.agent_id {cfg_agent!r} bukan agt_ venue")
            cfg_agent = None
        receipt_agent = None
        receipt_bind_cid = None
        if self.cfg.live:
            if not (self.cfg.repo_root / "PREDICTED.json").is_file():
                problems.append(
                    "PREDICTED.json hilang: identitas trading tak "
                    "terikat receipt")
            else:
                try:
                    receipt_agent = bound_agent_id(self.cfg.repo_root)
                    receipt_bind_cid = bound_bind_cid(
                        self.cfg.repo_root)
                except Exception as exc:
                    problems.append(
                        f"PREDICTED.json receipt tidak terbukti ({exc}): "
                        "identitas trading tak terikat receipt")
        if cfg_agent and receipt_agent and cfg_agent != receipt_agent:
            problems.append(
                "cfg.agent_id != receipt.agent_id PREDICTED.json: "
                "identitas trading tidak terikat receipt")
        self._expected_agent_id = receipt_agent or cfg_agent
        self._expected_bind_cid = receipt_bind_cid
        if self.cfg.live and self._expected_agent_id is None \
                and not problems:
            problems.append(
                "identitas trading live tidak terikat receipt bind: "
                "nol trading sampai bound")
        self._identity_block = "; ".join(problems) or None

    # -- orders venue non-terminal: akar blokir dobel/flip ---------------
    def _echo_problems(self, order: dict, payload: object) -> list[str]:
        """Order venue/ack wajib menggemakan payload journal persis +
        whitelist field: echo payload + status + filled_qty + metadata
        9 field (nilai fees/extended_hours False/order_class simple
        divalidasi). Field asing apa pun — limit_price di market,
        notional, alias quantity/filled_quantity, leverage — = beda.
        Payload rusak (notional tanpa qty) = echo beda, bukan crash."""
        if not isinstance(payload, dict):
            return ["payload"]
        bad = []
        allowed = set(payload) | {"status", "filled_qty"} \
            | ORDER_METADATA_FIELDS
        for key in sorted(set(order) - allowed, key=str):
            bad.append(str(key))
        for key in ("symbol", "side", "position_effect", "asset_class",
                    "type", "time_in_force"):
            if str(order.get(key, "") or "") != str(payload.get(key, "")):
                bad.append(key)
        try:
            if isinstance(order.get("qty"), bool) \
                    or Decimal(str(order.get("qty")).strip()) != \
                    Decimal(str(payload.get("qty")).strip()):
                bad.append("qty")
        except Exception:
            bad.append("qty")
        # fees wajib 0 selama belum ada fill terbukti; partial/filled
        # fees >= 0 (fee nyata). extended_hours/order_class tetap.
        fq = order.get("filled_qty")
        try:
            fees_zero = fq is None or Decimal(str(fq).strip()) == 0
        except Exception:
            fees_zero = True
        bad.extend(order_metadata_problems(order, fees_zero=fees_zero))
        # Agent wajib HADIR persis receipt: ack/pending tanpa
        # agent_id bukan echo terbukti (ronde8). Live tanpa expected
        # (receipt tak terikat) juga beda: tidak ada agent sah yang
        # bisa dicocokkan, bukan lolos karena expected kosong.
        if (self.cfg.live or self._expected_agent_id is not None) \
                and order.get("agent_id") != self._expected_agent_id:
            bad.append("agent_id")
        # Klaim fill wajib metadata 9 field lengkap: filled/partial
        # atau filled_qty>0 (cancelled/expired partial) dengan 7
        # field metadata hilang bukan fill identitas lengkap.
        status = _status(order.get("status"))
        claims_fill = status in ("filled", "partially_filled",
                                 "partial")
        if not claims_fill and fq is not None:
            try:
                claims_fill = not isinstance(fq, bool) \
                    and Decimal(str(fq).strip()) > 0
            except Exception:
                claims_fill = False
        if claims_fill:
            for key in sorted(ORDER_METADATA_FIELDS - set(order)):
                if key not in bad:
                    bad.append(key)
        return bad

    def _classify_venue_nonterminal(self, state: dict, orders: list,
                                    result: TickResult) -> None:
        """Setiap baris orders venue (bind dinilai status apa pun,
        sisanya non-terminal/status asing):
        - bind resting cid RECEIPT PERSIS + isi persis
          (bind_venue_problems kosong) = dikecualikan, memang
          dirancang resting selamanya; bind mf1: LAIN status apa pun
          (terminal termasuk near-miss invisible/format/control
          ternormalisasi dan bentuk sempurna) dan bind receipt
          tidak resting persis = halt entry, flatten tetap jalan;
        - cocok pending journal + echo persis + isi terbukti = order
          kita yang hidup: blokir kiriman simbol itu (pending sudah
          memblokir plan, flatten/window-close/open ikut ditahan),
          simbol lain tetap jalan;
        - selain itu (cid asing/commit lama/karantina/intent done):
          blokir semua kiriman simbol itu + entry/retry-open simbol
          mana pun tick ini sampai order itu terminal/reconcile;
        - isi tak terbukti (status asing, symbol/effect/side/qty/
          type/tif/asset beda/hilang, limit_price/notional/alias,
          filled_qty inkonsisten, simbol asing) = HALT entry;
          simbol hilang/tak terbaca = blokir SEMUA kiriman termasuk
          flatten (tidak bisa di-scope, flip tidak bisa disingkirkan).
        Baris mentah yang dinilai, bukan pemenang dedupe: baris
        non-terminal tidak boleh ditutupi baris terminal cid sama."""
        if self.cfg.live and self._expected_bind_cid \
                and not any(order.get("client_order_id")
                            == self._expected_bind_cid
                            for order in orders):
            # Ronde11 P0: receipt bound tapi bind tidak terlihat di
            # orders venue tuntas (kosong/terminal asing saja):
            # receipt palsu/belum mendarat/bind hilang tidak
            # terbukti. Preflight sudah menolak; engine tick live
            # wajib vonis sama. Halt ENTRY saja; flatten qty-exact
            # positions tetap jalan (bukan _venue_block_all).
            # Dinilai sebelum loop agar alasan spesifik per baris
            # (bind lain/isi tak terbukti) tetap menimpa halted.
            reason = (
                f"bind receipt cid={self._expected_bind_cid!r} "
                "absen dari orders venue: STOP entry, receipt "
                "tidak terbukti mendarat, operator reconcile bind, "
                "flatten qty-exact tetap jalan")
            state["halted"] = reason
            result.blocked = result.blocked or reason
            result.actions.append(reason)
            self._venue_entry_block = \
                self._venue_entry_block or reason
        for order in orders:
            status = _status(order.get("status"))
            cid = str(order.get("client_order_id", "") or "")
            if cid_is_bind_near_miss(order.get("client_order_id")) \
                    and cid != self._expected_bind_cid:
                # Bind kedua/asing status APA PUN (ronde10: terminal
                # cancelled/expired/filled/canceled/rejected dan
                # near-miss invisible ikut, bukan resting saja):
                # bind lain pernah accepted = denominator tagging +
                # purity tak terbukti. Halt ENTRY tick ini; flatten
                # qty-exact simbol perp tidak diblokir bind spot ini.
                reason = (
                    f"bind mf1: lain di venue cid={cid!r} "
                    f"status={status!r} != cid receipt "
                    f"{self._expected_bind_cid!r}: STOP entry, "
                    "operator reconcile bind kedua/asing, flatten "
                    "qty-exact tetap jalan")
                state["halted"] = reason
                result.blocked = result.blocked or reason
                result.actions.append(reason)
                self._venue_entry_block = \
                    self._venue_entry_block or reason
                continue
            if cid and cid == self._expected_bind_cid:
                bind_problems = bind_venue_problems(
                    order, cid,
                    expected_agent_id=self._expected_agent_id)
                if not bind_problems:
                    continue  # bind receipt persis: bukan risiko dobel
                # Bind receipt sendiri tidak resting persis (terminal
                # cancelled/filled, isi beda, agent asing): bukti
                # bind hilang/rusak, halt entry status apa pun.
                reason = (
                    f"bind receipt cid={cid!r} status={status!r} "
                    "tidak resting persis: "
                    + "; ".join(bind_problems)
                    + ": STOP entry, operator reconcile bind, "
                    "flatten qty-exact tetap jalan")
                state["halted"] = reason
                result.blocked = result.blocked or reason
                result.actions.append(reason)
                self._venue_entry_block = \
                    self._venue_entry_block or reason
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
                    # sesudah normalisasi, mis. combining-only)
                    # bind-shaped terminal bukan untagged polos:
                    # isi tak terbukti, bisa bind kedua yang
                    # disamarkan tipe/karakter tak terlihat.
                    # Halt ENTRY; flatten tetap jalan.
                    # Non-terminal cid begitu sudah halt +
                    # blokir simbol di klasifikasi bawah.
                    detail = (
                        f"bukan string {raw_cid!r}"
                        if not isinstance(raw_cid, str) else
                        "kosong/whitespace/invisible "
                        f"{raw_cid!r}"
                        + (f" {'/'.join(invisible)}"
                           if invisible else ""))
                    reason = (
                        "order venue terminal client_order_id "
                        f"{detail} status={status!r}: STOP entry, "
                        "isi tak terbukti, operator reconcile, "
                        "flatten qty-exact tetap jalan")
                    state["halted"] = reason
                    result.blocked = result.blocked or reason
                    result.actions.append(reason)
                    self._venue_entry_block = \
                        self._venue_entry_block or reason
                continue
            symbol = order.get("symbol")
            symbol = symbol if isinstance(symbol, str) else ""
            # Near-miss strip/upper (" btc-perp.hyperliquid ") bisa jadi
            # order hidup simbol kita yang salah label: blokir flatten/
            # retry/open simbol ternormalisasi itu, bukan cuma halt.
            near_miss = symbol.strip().upper() \
                if symbol not in SYMBOLS else ""
            block_symbol = symbol if symbol in SYMBOLS else \
                near_miss if near_miss in SYMBOLS else ""
            effect = str(order.get("position_effect", "") or "")
            problems: list[str] = []
            if status not in NONTERMINAL:
                problems.append(f"status asing {status!r}")
            if symbol not in SYMBOLS:
                problems.append(
                    f"symbol near-miss {symbol!r} != {block_symbol!r}"
                    if block_symbol else
                    f"symbol asing/hilang {symbol!r}")
            if effect not in ("open", "close"):
                problems.append(f"position_effect asing/hilang {effect!r}")
            elif str(order.get("side", "") or "") != (
                    "buy" if effect == "open" else "sell"):
                problems.append(f"side {order.get('side')!r} != effect")
            if order.get("asset_class") != "crypto":
                problems.append("asset_class bukan crypto/hilang")
            if order.get("type") != "market" \
                    or order.get("time_in_force") != "gtc":
                problems.append("type/tif bukan market/gtc")
            qty_dec = None
            try:
                if isinstance(order.get("qty"), bool):
                    raise InvalidOperation
                qty_dec = Decimal(str(order.get("qty")).strip())
                if not qty_dec.is_finite() or qty_dec <= 0:
                    raise InvalidOperation
            except Exception:
                problems.append(f"qty tidak terbaca {order.get('qty')!r}")
                qty_dec = None
            allowed_fields = {
                "client_order_id", "symbol", "asset_class", "side",
                "type", "time_in_force", "qty", "position_effect",
                "status", "filled_qty"} | ORDER_METADATA_FIELDS
            for key in sorted(set(order) - allowed_fields, key=str):
                problems.append(f"field {key} asing/alias di market")
            problems.extend(order_metadata_problems(
                order, fees_zero=status not in
                ("partially_filled", "partial")))
            if status in ("partially_filled", "partial"):
                missing_meta = sorted(
                    ORDER_METADATA_FIELDS - set(order))
                if missing_meta:
                    problems.append(
                        "metadata fill 9 field hilang: "
                        + ", ".join(missing_meta))
            if (self.cfg.live
                    or self._expected_agent_id is not None) \
                    and order.get("agent_id") != \
                    self._expected_agent_id:
                problems.append(
                    f"agent_id {order.get('agent_id')!r} != agent "
                    "receipt (hilang/order agent lain)")
            if order.get("filled_qty") is not None and qty_dec is not None:
                try:
                    if isinstance(order.get("filled_qty"), bool):
                        raise InvalidOperation
                    fq = Decimal(str(order["filled_qty"]).strip())
                    consistent = fq.is_finite() and (
                        0 < fq < qty_dec
                        if status in ("partially_filled", "partial")
                        else fq == 0)
                except Exception:
                    consistent = False
                if not consistent:
                    problems.append(
                        f"filled_qty {order.get('filled_qty')!r} "
                        "inkonsisten qty/status non-terminal")
            invisible = cid_invisible_codepoints(cid)
            if not isinstance(order.get("client_order_id"), str) \
                    or invisible or not cid_normalized(cid):
                # Whitespace/invisible/format/control (U+2060 dkk,
                # ronde9) di cid mana pun, kosong sesudah
                # normalisasi, atau bukan string = tak terbukti,
                # bukan cid sah yang lolos klasifikasi.
                problems.append(
                    "client_order_id kosong/whitespace/invisible"
                    + (f" {'/'.join(invisible)}" if invisible else ""))
            entry = state["pending"].get(cid) if cid else None
            payload = entry.get("payload") if isinstance(entry, dict) \
                else None
            if entry is not None and not problems \
                    and not self._echo_problems(order, payload):
                self._venue_block_symbols.add(symbol)
                continue  # order pending kita sendiri, terbukti
            if block_symbol:
                self._venue_block_symbols.add(block_symbol)
            tagged = parse_tag(cid)
            untagged = not (tagged and tagged[0] == self.cfg.commit8)
            scope = f"{symbol or '?'}+{effect or '?'}"
            if problems:
                reason = (
                    f"order venue non-terminal isi tak terbukti "
                    f"cid={cid or '(kosong)'} {scope} status={status!r}: "
                    + "; ".join(problems)
                    + (" (untagged)" if untagged else "")
                    + ": STOP entry, blokir retry/flatten/window-close/"
                    "open simbol itu, operator reconcile")
                state["halted"] = reason
                result.blocked = result.blocked or reason
                self._venue_entry_block = \
                    self._venue_entry_block or reason
                if symbol not in SYMBOLS and not symbol:
                    self._venue_block_all = \
                        self._venue_block_all or reason
            else:
                reason = (
                    f"order venue non-terminal {scope} cid={cid} "
                    "di luar pending journal: blokir retry/flatten/"
                    "window-close/open simbol itu + entry tick ini "
                    "sampai terminal/reconcile")
                result.blocked = result.blocked or reason
                result.actions.append(reason)
                self._venue_entry_block = \
                    self._venue_entry_block or reason

    def _tagged_identity_problems(self, order: dict) -> list[str]:
        """Identitas lengkap order tagged commit ini (ronde10):
        tagged_accepted/venue_fills hanya boleh naik dari baris yang
        terbukti milik agent receipt DAN bentuk race persis. Agent
        persis saja tidak cukup: metadata 9 hilang/asing, field
        asing (leverage/limit_price/notional/alias), simbol/asset/
        type/tif/effect-side asing, qty sampah, filled_qty
        inkonsisten status, status asing/hilang semua = masalah.
        Metadata 9 HADIR semua wajib untuk terminal/partial (klaim
        selesai/fill); non-terminal resting kehadiran metadata +
        filled_qty tidak dipaksa (bentuk list venue belum terbukti,
        anti-deadlock order kita sendiri yang hidup — nilai yang
        hadir tetap wajib sah dan klasifikasi non-terminal +
        echo pending tetap menggerbangi kiriman)."""
        problems: list[str] = []
        status = _status(order.get("status"))
        if status not in TERMINAL and status not in NONTERMINAL:
            problems.append(f"status asing/hilang {status!r}")
        if self._expected_agent_id is None:
            problems.append(
                "expected agent tidak terikat receipt (hilang): "
                "tagged tak terbukti milik agent ini")
        elif order.get("agent_id") != self._expected_agent_id:
            problems.append(
                f"agent_id={order.get('agent_id')!r} != agent "
                "receipt/expected "
                f"{self._expected_agent_id!r} (asing/hilang)")
        if not (order.get("symbol") in SYMBOLS
                and order.get("asset_class") == ASSET_CLASS
                and order.get("type") == "market"
                and order.get("time_in_force") == "gtc"
                and (order.get("position_effect"),
                     order.get("side")) in
                (("open", "buy"), ("close", "sell"))):
            problems.append(
                f"race {order.get('symbol')!r}/"
                f"{order.get('asset_class')!r}/"
                f"{order.get('type')!r}/"
                f"{order.get('time_in_force')!r}/"
                f"{order.get('position_effect')!r}/"
                f"{order.get('side')!r} bukan identitas perp race")
        allowed = {
            "client_order_id", "symbol", "asset_class", "side",
            "type", "time_in_force", "qty", "position_effect",
            "status", "filled_qty"} | ORDER_METADATA_FIELDS
        for key in sorted(set(order) - allowed, key=str):
            problems.append(f"field {key} asing di market")
        qty_dec = None
        try:
            if isinstance(order.get("qty"), bool):
                raise InvalidOperation
            qty_dec = Decimal(str(order.get("qty")).strip())
            if not qty_dec.is_finite() or qty_dec <= 0:
                raise InvalidOperation
        except Exception:
            problems.append(f"qty tidak terbaca {order.get('qty')!r}")
            qty_dec = None
        fq_dec = None
        fq_raw = order.get("filled_qty")
        if fq_raw is not None:
            try:
                if isinstance(fq_raw, bool):
                    raise InvalidOperation
                fq_dec = Decimal(str(fq_raw).strip())
                if not fq_dec.is_finite() or fq_dec < 0:
                    raise InvalidOperation
            except Exception:
                problems.append(
                    f"filled_qty tidak terbaca {fq_raw!r}")
                fq_dec = None
        partial = status in ("partially_filled", "partial")
        if status in TERMINAL or partial:
            if fq_raw is None:
                problems.append(
                    "filled_qty hilang di status terminal/partial")
            elif fq_dec is not None and qty_dec is not None:
                consistent = (
                    fq_dec == qty_dec if status == "filled" else
                    0 < fq_dec < qty_dec if partial else
                    fq_dec == 0 if status == "rejected" else
                    0 <= fq_dec < qty_dec)
                if not consistent:
                    problems.append(
                        f"filled_qty {fq_raw!r} inkonsisten "
                        f"qty {order.get('qty')!r}/status {status!r}")
            missing_meta = sorted(ORDER_METADATA_FIELDS - set(order))
            if missing_meta:
                problems.append(
                    "metadata 9 field hilang: "
                    + ", ".join(missing_meta))
        elif fq_dec is not None and fq_dec != 0:
            problems.append(
                f"filled_qty {fq_raw!r} != 0 di status resting "
                f"{status!r}")
        problems.extend(order_metadata_problems(
            order, fees_zero=fq_dec is None or fq_dec == 0))
        return problems

    # -- reconcile ------------------------------------------------------
    def _seed_and_reconcile(self, state: dict, result: TickResult) -> list:
        orders = self.transport.orders()  # wajib tuntas (has_more=false)
        if not isinstance(orders, list) \
                or not all(isinstance(o, dict) for o in orders):
            raise TransportAmbiguous("orders bentuk tidak dikenal")
        by_cid = {}
        max_n = 0
        tagged = untagged = venue_fills = 0
        # Baris dobel cid sama dihitung SEKALI (denominator tagging dan
        # fills tidak boleh digelembungkan venue/dobel baca); status
        # terminal/filled menang atas non-terminal untuk cid yang sama.
        deduped: dict[str, dict] = {}
        # Ronde11 P0: konflik dobel cid sama kunci APA PUN dicatat
        # per cid dan masuk tagged_bad di bawah: baris pemenang
        # dedupe (mis. filled penuh) tidak boleh menaikkan
        # tagged_accepted/fills di atas baris konfliknya
        # (cancelled fq=0 cid sama), dan pending cid itu tidak
        # diselesaikan dari pemenang dedupe.
        conflict_bad: dict[str, list[str]] = {}
        for order in orders:
            cid = str(order.get("client_order_id", "") or "")
            if not cid:
                deduped[f"\x00{len(deduped)}"] = order
                continue
            prev = deduped.get(cid)
            if prev is None:
                deduped[cid] = order
            else:
                def _rank(o):
                    st = _status(o.get("status"))
                    return 3 if st == "filled" else \
                        2 if st in TERMINAL else 1
                if _rank(order) > _rank(prev):
                    deduped[cid] = order
                # Baris cid sama tapi isi/status beda = venue/tamper
                # tidak terbukti; baris yang "menang" tidak boleh
                # menutupi (terminal vs non-terminal cid sama = halt,
                # klasifikasi non-terminal menilai baris mentah).
                def _conflict(reason: str) -> None:
                    state["halted"] = reason
                    conflict_bad.setdefault(cid, []).append(reason)
                for key in ("symbol", "side", "position_effect",
                            "asset_class", "type", "time_in_force",
                            "status", "agent_id", "order_class",
                            "extended_hours", "id", "seq", "event_seq",
                            "accepted_at", "updated_at"):
                    if (key in prev) != (key in order):
                        # Baris lengkap tidak menutupi baris cid sama
                        # yang metadata/echo-nya hilang (ronde8).
                        _conflict(
                            f"orders cid {cid} dobel {key} "
                            "ada-vs-hilang: STOP entry, "
                            "reconcile operator")
                    elif key in prev and \
                            str(prev.get(key)) != str(order.get(key)):
                        _conflict(
                            f"orders cid {cid} dobel isi beda {key}: "
                            "STOP entry, reconcile operator")
                for key in ("qty", "filled_qty", "limit_price",
                            "notional", "fees", "leverage"):
                    if key in prev and key in order:
                        try:
                            if Decimal(str(prev[key]).strip()) != \
                                    Decimal(str(order[key]).strip()):
                                _conflict(
                                    f"orders cid {cid} dobel {key} beda: "
                                    "STOP entry, reconcile operator")
                        except Exception:
                            _conflict(
                                f"orders cid {cid} {key} dobel "
                                "tidak terbaca")
                    elif (key in prev) != (key in order) \
                            and prev.get(key) is not None \
                            or (key in prev) != (key in order) \
                            and order.get(key) is not None:
                        _conflict(
                            f"orders cid {cid} dobel {key} "
                            "ada-vs-hilang: STOP entry")
        self._classify_venue_nonterminal(state, orders, result)
        # Identitas tagged dinilai per BARIS MENTAH (ronde10): baris
        # terminal identitas asing tidak boleh ditutupi baris cid
        # sama yang bersih lewat dedupe. Cid dengan masalah apa pun
        # tidak menaikkan tagged_accepted/venue_fills + halt.
        tagged_bad: dict[str, list[str]] = {}
        for order in orders:
            cid = str(order.get("client_order_id", "") or "")
            parsed = parse_tag(cid)
            if parsed and parsed[0] == self.cfg.commit8:
                problems = self._tagged_identity_problems(order)
                if problems and cid not in tagged_bad:
                    tagged_bad[cid] = problems
        # Ronde11: konflik dobel cid sama (kunci apa pun) masuk
        # tagged_bad walau tiap baris mentah identitasnya lengkap:
        # cancelled fq=0 + filled penuh cid sama tidak menaikkan
        # tagged_accepted/fills dari pemenang dedupe.
        for cid, reasons in conflict_bad.items():
            parsed = parse_tag(cid)
            if parsed and parsed[0] == self.cfg.commit8:
                tagged_bad.setdefault(cid, []).extend(
                    f"konflik dobel cid: {r}" for r in reasons)
        for order in deduped.values():
            cid = str(order.get("client_order_id", "") or "")
            by_cid[cid] = order
            parsed = parse_tag(cid)
            status = _status(order.get("status"))
            if parsed and parsed[0] == self.cfg.commit8:
                max_n = max(max_n, parsed[1])
                if cid in tagged_bad:
                    # Agent persis saja tidak cukup (ronde10):
                    # metadata/identitas asing atau tak lengkap
                    # status apa pun tidak menaikkan numerator
                    # tagging/pace + halt entry.
                    state["halted"] = (
                        f"order venue tagged {cid} status={status!r} "
                        "identitas asing/tak lengkap: "
                        + "; ".join(tagged_bad[cid])
                        + ": tagged_accepted TIDAK naik, STOP entry, "
                        "reconcile operator")
                    result.blocked = result.blocked or state["halted"]
                else:
                    if status != "rejected":
                        tagged += 1
                    if status == "filled":
                        # Identitas lengkap sudah termasuk
                        # filled_qty penuh persis qty.
                        venue_fills += 1
            else:
                # Bind mf1:, commit lama, cid asing, DAN cid kosong semua
                # untagged di denominator sampai terbukti dikecualikan.
                if status != "rejected":
                    untagged += 1
        if max_n >= state["next_n"]:
            state["next_n"] = max_n + 1
        state["tagged_accepted"] = tagged
        state["untagged_accepted"] = untagged
        for cid, entry in list(state["pending"].items()):
            order = by_cid.get(cid)
            if order is None:
                continue  # belum terlihat: pending tetap, retry id sama
            if cid in conflict_bad:
                # Ronde11: pemenang dedupe cid konflik bukan bukti
                # intent selesai: pending dipertahankan (intent/
                # fees/fills tidak dicatat), halt sudah terpasang,
                # flatten qty-exact positions tetap jalan.
                result.blocked = result.blocked or state["halted"]
                continue
            status = _status(order.get("status"))
            # Order venue cid sama wajib menggemakan payload journal
            # persis sebelum fill/terminal dipercaya: fill qty/symbol/
            # side beda bukan bukti intent ini selesai.
            payload = entry.get("payload") if isinstance(entry, dict) \
                else None
            echo_bad = self._echo_problems(order, payload)
            # filled_qty wajib konsisten status dan WAJIB ADA untuk
            # terminal/partial: filled penuh persis qty, partial di
            # antara, rejected 0, cancelled/expired 0<=fq<qty (fq>0 =
            # partial terminal, ditangani flatten sisa di bawah),
            # resting 0 bila hadir. Hilang di terminal = tidak
            # terbukti, pending dipertahankan + halt.
            fq_dec = None
            if isinstance(payload, dict):
                fq_raw = order.get("filled_qty")
                try:
                    if isinstance(fq_raw, bool) or fq_raw is None:
                        raise InvalidOperation
                    fq_dec = Decimal(str(fq_raw).strip())
                    qty_dec = Decimal(str(payload.get("qty")).strip())
                    fq_ok = fq_dec.is_finite() and (
                        fq_dec == qty_dec if status == "filled" else
                        0 < fq_dec < qty_dec
                        if status in ("partially_filled", "partial") else
                        fq_dec == 0 if status == "rejected" else
                        0 <= fq_dec < qty_dec
                        if status in ("cancelled", "canceled",
                                      "expired") else
                        fq_dec == 0)
                except Exception:
                    fq_ok = False
                    fq_dec = None
                if status in NONTERMINAL and status not in (
                        "partially_filled", "partial") \
                        and fq_raw is None:
                    fq_ok = True  # resting: filled_qty boleh belum ada
                if not fq_ok:
                    echo_bad.append("filled_qty")
            if echo_bad:
                # Non-terminal pun halt: order hidup isi beda bukan
                # bukti intent ini berjalan; entry simbol lain tidak
                # boleh jalan di atas isi venue yang tak terbukti.
                state["halted"] = (
                    f"order venue {cid} status {status} isi beda "
                    f"{echo_bad} dari journal: STOP entry, pending "
                    "dipertahankan, operator reconcile")
                result.blocked = result.blocked or state["halted"]
                continue
            if status == "filled":
                fees = _strict(order.get("fees"))
                if fees is None or fees < 0:
                    state["halted"] = (
                        f"fees fill {cid} tidak terbaca/negatif "
                        f"{order.get('fees')!r}: STOP entry, pending "
                        "dipertahankan")
                    result.blocked = result.blocked or state["halted"]
                    continue
                state["cum_fees_usd"] += fees
                intent = entry.get("intent")
                if intent and intent not in state["intents_done"]:
                    state["intents_done"].append(intent)
                del state["pending"][cid]
                result.actions.append(f"fill tercatat {cid}")
            elif status in TERMINAL:
                if status in ("cancelled", "canceled", "expired") \
                        and fq_dec is not None and fq_dec > 0:
                    # Partial terminal: sebagian ter-fill lalu batal.
                    # Intent TIDAK done; sisa posisi wajib flatten
                    # qty-exact venue (open: sisa = filled; close:
                    # sisa = qty - filled). Fees partial wajib terbaca.
                    fees = _strict(order.get("fees"))
                    if fees is None or fees < 0:
                        state["halted"] = (
                            f"fees partial {status} {cid} tidak "
                            f"terbaca/negatif {order.get('fees')!r}: "
                            "STOP entry, pending dipertahankan")
                        result.blocked = result.blocked or state["halted"]
                        continue
                    state["cum_fees_usd"] += fees
                    qty_dec = Decimal(str(payload.get("qty")).strip())
                    sisa = fq_dec if payload.get(
                        "position_effect") == "open" else qty_dec - fq_dec
                    symbol = payload.get("symbol")
                    state.setdefault("sisa_flatten", {})[symbol] = {
                        "qty": format(sisa.normalize(), "f"),
                        "intent": entry.get("intent") or f"flatten-{symbol}",
                        "cid": cid}
                    self._unsafe_flatten.add(symbol)
                    state["halted"] = (
                        f"order {cid} {status} partial filled "
                        f"{fq_dec}/{qty_dec}: intent "
                        f"{entry.get('intent')} TIDAK done, STOP entry, "
                        f"flatten sisa {symbol} qty-exact venue")
                    result.blocked = result.blocked or state["halted"]
                    del state["pending"][cid]
                    result.actions.append(
                        f"pending {status} partial {cid}: flatten sisa "
                        f"{symbol} {format(sisa.normalize(), 'f')}")
                    continue
                del state["pending"][cid]
                if status == "rejected":
                    state["reject_streak"] += 1
                result.actions.append(f"pending terminal {status} {cid}")
            # non-terminal/partial/status asing: journal dipertahankan,
            # blokir plan sejenis (pending_symbols).
        # Fills dari venue (tagged filled) tidak boleh hilang bila state
        # tertinggal; pending filled di atas sudah terhitung di venue_fills.
        state["fills"] = max(state["fills"], venue_fills)
        return orders

    def _save_safe(self, state: dict, result: TickResult) -> bool:
        try:
            save_state(self.cfg.state_file, state)
            return True
        except Exception as exc:  # disk/state gagal != flatten macet
            result.actions.append(f"save state GAGAL: {exc}")
            return False

    def _send(self, state: dict, payload: dict, intent: str,
              result: TickResult) -> bool:
        if self._identity_block:
            reason = (f"identitas trading ditahan: "
                      f"{self._identity_block}; {intent} nol kiriman "
                      "(key agent lain tidak bisa trading)")
            result.actions.append(reason)
            result.blocked = result.blocked or reason
            return False
        validate_payload(payload, self.cfg.commit8)
        # Gerbang akar terakhir semua jalur kirim (retry/flatten/
        # window-close/open baru): order venue non-terminal simbol
        # ini / isi tak terbukti tanpa scope = nol kiriman kedua.
        if self._venue_block_all or \
                payload["symbol"] in self._venue_block_symbols:
            reason = self._venue_block_all or (
                f"order venue non-terminal {payload['symbol']} hidup: "
                f"{intent} ditahan, nol order kedua/flip")
            result.actions.append(reason)
            result.blocked = result.blocked or reason
            return False
        cid = payload["client_order_id"]
        self._attempted.add(payload["symbol"])
        if cid not in state["pending"]:
            state["pending"][cid] = {"payload": payload, "intent": intent,
                                     "sent": False}
            n = parse_tag(cid)[1]  # type: ignore[index]
            state["next_n"] = max(state["next_n"], n + 1)
            if not self._save_safe(state, result) \
                    and payload["position_effect"] == "open":
                # Open tanpa journal = risiko dobel: jangan kirim.
                # Close/flatten keselamatan tetap kirim qty-exact.
                result.blocked = "journal open gagal disimpan: nol kirim"
                return False
        entry = state["pending"][cid]
        try:
            ack = self.transport.place_order(payload)
        except TransportReject as exc:
            # Definitif tidak diterima: journal boleh dibuang, n tidak
            # dipakai ulang (next_n sudah maju).
            del state["pending"][cid]
            state["reject_streak"] += 1
            self._save_safe(state, result)
            result.actions.append(f"reject definitif {cid}: {exc}")
            return False
        except Exception as exc:
            # 429/5xx/timeout/error transport asing: mungkin mendarat.
            # Journal WAJIB bertahan; tick berikut reconcile, retry
            # payload+id persis sama. Error asing tidak boleh crash tick
            # dan memacetkan flatten simbol lain.
            entry["sent"] = True
            self._save_safe(state, result)
            result.blocked = f"ambiguous {cid}: {exc}; reconcile tick berikut"
            return False
        # Wrapper {order: ...} rusak tidak boleh jatuh ke field
        # wrapper sebagai bukti ack.
        if isinstance(ack, dict) and "order" in ack \
                and not isinstance(ack.get("order"), dict):
            entry["sent"] = True
            state["halted"] = (
                f"ack order bentuk asing untuk {cid}: STOP entry, "
                "pending dipertahankan, reconcile venue")
            self._save_safe(state, result)
            result.blocked = state["halted"]
            return False
        order = ack.get("order") if isinstance(ack, dict) \
            and isinstance(ack.get("order"), dict) else \
            ack if isinstance(ack, dict) else {}
        ack_cid = str(order.get("client_order_id", "") or "")
        if ack_cid != cid:
            entry["sent"] = True
            state["halted"] = f"ack cid mismatch {ack_cid!r} != {cid!r}"
            self._save_safe(state, result)
            result.blocked = state["halted"]
            return False
        # Ack wajib menggemakan payload persis (symbol/side/effect/
        # asset/type/tif/qty, tanpa limit_price/notional/alias);
        # ack order lain bukan bukti diterima.
        ack_problems = []
        for key in self._echo_problems(order, payload):
            if key == "agent_id":
                ack_problems.append(
                    f"agent_id ack={order.get(key)!r} != agent "
                    f"receipt {self._expected_agent_id!r} "
                    "(hilang/asing)")
            elif key in ORDER_METADATA_FIELDS:
                ack_problems.append(
                    f"{key} ack={order.get(key)!r} metadata fill "
                    "9 field wajib hadir sah")
            else:
                ack_problems.append(
                    f"{key} ack={order.get(key)!r} "
                    f"!= {payload.get(key)!r}")
        if ack_problems:
            entry["sent"] = True
            state["halted"] = ("ack mismatch " + "; ".join(ack_problems)
                               + f" untuk {cid}: STOP entry, reconcile")
            self._save_safe(state, result)
            result.blocked = state["halted"]
            return False
        # filled_qty ack wajib konsisten penuh qty/status: status
        # filled/partial tanpa filled_qty terbukti, filled_qty penuh
        # tapi status bukan filled, filled_qty >0 tapi rejected/
        # resting, atau >qty = halt, journal TIDAK dibuang.
        st_tmp = _status(order.get("status"))
        fq_raw = order.get("filled_qty")
        bad_fq = False
        if fq_raw is None:
            bad_fq = st_tmp in ("filled", "partially_filled", "partial")
        else:
            try:
                if isinstance(fq_raw, bool):
                    raise InvalidOperation
                fq = Decimal(str(fq_raw).strip())
                qty_dec = Decimal(str(payload["qty"]))
                bad_fq = not fq.is_finite() or not (
                    fq == qty_dec if st_tmp == "filled" else
                    0 < fq < qty_dec
                    if st_tmp in ("partially_filled", "partial")
                    else fq == 0)
            except Exception:
                bad_fq = True
        if bad_fq:
            entry["sent"] = True
            state["halted"] = (
                f"ack filled_qty={fq_raw!r} status={st_tmp!r} tidak "
                f"konsisten qty/status untuk {cid}: STOP entry, "
                "pending dipertahankan")
            self._save_safe(state, result)
            result.blocked = state["halted"]
            return False
        status = _status(order.get("status"))
        if status == "rejected":
            del state["pending"][cid]
            state["reject_streak"] += 1
            self._save_safe(state, result)
            result.actions.append(f"ack rejected {cid}")
            return False
        if status not in ACK_OK:
            # Ack tanpa status eksplisit != diterima (desain §6.5).
            entry["sent"] = True
            state["halted"] = (f"ack status tidak terbukti {status!r} "
                               f"untuk {cid}: STOP entry, reconcile venue")
            self._save_safe(state, result)
            result.blocked = state["halted"]
            return False
        entry["sent"] = True
        state["reject_streak"] = 0
        self._save_safe(state, result)
        result.actions.append(f"terkirim {cid} {payload['symbol']} "
                              f"{payload['side']}/{payload['position_effect']}")
        return True

    def _quarantine_pending(self, state, cid, entry, reason, result):
        """Pending berbahaya dikeluarkan dari jalur kirim (bukan dihapus
        diam-diam): entry halt, flatten qty-exact venue tetap bisa jalan
        dengan cid baru, operator reset manual sesudah reconcile."""
        quarantined = state.get("quarantined_pending")
        if not isinstance(quarantined, dict):
            # State rusak yang lolos ke memori tidak boleh crash
            # karantina; bukti rusaknya dipertahankan terlabel.
            quarantined = {"__rusak__": {
                "payload": {"client_order_id": "__rusak__"},
                "intent": "quarantined_pending-rusak",
                "raw": repr(quarantined)[:500]}}
            state["quarantined_pending"] = quarantined
        quarantined[cid] = entry
        del state["pending"][cid]
        state["halted"] = reason
        result.blocked = result.blocked or reason
        result.actions.append(f"pending {cid} karantina: {reason}")
        self._save_safe(state, result)

    def _gross_now(self, by_symbol: dict) -> tuple[float, bool]:
        gross, unknown = 0.0, False
        for pos in by_symbol.values():
            mv = _strict(pos.get("market_value"))
            qty_v, mark_v = _strict(pos.get("qty")), \
                _strict(pos.get("mark_price"))
            calc = abs(qty_v * mark_v) if qty_v is not None \
                and mark_v is not None else None
            if mv is None and calc is None:
                unknown = True
                continue
            gross += max(abs(mv) if mv is not None else 0.0, calc or 0.0)
        return gross, unknown

    def _retry_pending(self, state: dict, venue_cids: set,
                       result: TickResult, now: datetime, ctx: dict) -> None:
        """Pending TIDAK terlihat di orders venue tuntas: kirim ulang
        payload+id persis sama HANYA sesudah gerbang penuh tick ini.

        Close: posisi venue wajib terbaca dan qty-nya PERSIS qty payload
        — posisi sudah tertutup/menyusut/bertambah membuat sell lama
        berisiko flip short / sisa tak tertutup; pending dikarantina +
        halt, flatten/window-close qty-exact cid baru yang jalan.
        Positions tidak terbaca = close retry DITAHAN (tidak menebak).
        Open: gerbang yang sama dengan open baru — cap gross/per-simbol
        di harga+equity sekarang, purity/read-error, jadwal jendela+
        makeup+pace+target, instruments, feed/funding, loss/fee/reject/
        tagging/liq, posisi/pending konflik. Satu saja gagal = tahan.
        """
        by_symbol = ctx["by_symbol"]
        # Close keselamatan diproses sebelum open simbol mana pun.
        items = sorted(
            list(state["pending"].items()),
            key=lambda kv: 0 if isinstance(kv[1], dict) and isinstance(
                kv[1].get("payload"), dict) and kv[1]["payload"].get(
                    "position_effect") == "close" else 1)
        for cid, entry in items:
            if cid not in state["pending"]:
                continue
            if cid in venue_cids:
                continue
            if (result.blocked or "").startswith("ambiguous"):
                break
            payload = entry.get("payload") if isinstance(entry, dict) else None
            intent = entry.get("intent") if isinstance(entry, dict) else None
            try:
                if not isinstance(payload, dict) \
                        or payload.get("client_order_id") != cid \
                        or not isinstance(intent, str) or not intent:
                    raise PayloadError("journal pending rusak/tamper")
                validate_payload(payload, self.cfg.commit8)
            except PayloadError as exc:
                self._quarantine_pending(
                    state, cid, entry,
                    f"pending {cid} karantina: {exc}", result)
                continue
            symbol = payload["symbol"]
            if self._venue_block_all or \
                    symbol in self._venue_block_symbols:
                result.actions.append(
                    f"retry {cid} ditahan: order venue non-terminal "
                    f"{symbol} hidup/isi tak terbukti, nol kiriman "
                    "kedua/flip, pending dipertahankan")
                continue
            if intent in state["intents_done"]:
                self._quarantine_pending(
                    state, cid, entry,
                    f"pending {cid} intent {intent} sudah done: "
                    "retry dobel ditolak, karantina", result)
                continue
            if payload.get("position_effect") == "close":
                expected_close = {f"w{i}-{symbol}-close"
                                  for i in range(1, len(WINDOWS) + 1)} | \
                    {f"flatten-{symbol}"}
                if intent not in expected_close:
                    self._quarantine_pending(
                        state, cid, entry,
                        f"pending {cid} intent close asing {intent!r}",
                        result)
                    continue
                if not ctx["positions_ok"]:
                    result.actions.append(
                        f"retry close {cid} ditahan: positions tidak "
                        "terbaca, qty tidak ditebak (anti flip short)")
                    continue
                pos = by_symbol.get(symbol)
                pos_qty = None
                if pos is not None:
                    try:
                        pos_qty = Decimal(_qty_text(pos.get("qty")))
                    except PayloadError:
                        pos_qty = None
                if pos_qty is None or pos_qty != Decimal(payload["qty"]):
                    self._quarantine_pending(
                        state, cid, entry,
                        f"retry close {cid} qty payload {payload['qty']} "
                        f"!= posisi venue {symbol} "
                        f"{pos.get('qty') if pos else None!r}: sell lama "
                        "berisiko flip/sisa, karantina + halt entry, "
                        "flatten qty-exact yang jalan", result)
                    if pos_qty is not None and pos_qty > 0:
                        # Tutup exact posisi venue sekarang juga (cid
                        # baru): halt entry tidak boleh memacetkan close
                        # keselamatan sampai forced-flat deadline.
                        try:
                            exact = build_order(
                                commit8=self.cfg.commit8,
                                n=state["next_n"], symbol=symbol,
                                side="sell", position_effect="close",
                                qty=_qty_text(pos.get("qty")))
                            self._send(state, exact,
                                       f"flatten-{symbol}", result)
                        except Exception as exc:
                            result.actions.append(
                                f"close exact {symbol} sesudah "
                                f"karantina GAGAL: {exc}")
                    continue
                result.actions.append(f"retry pending id sama {cid}")
                self._send(state, payload, intent, result)
                continue
            # ---- retry OPEN: gerbang penuh, sama seperti open baru ----
            reasons: list[str] = []
            expected = {f"w{i}-{symbol}-open"
                        for i in range(1, len(WINDOWS) + 1)}
            if intent not in expected:
                reasons.append(f"intent open asing {intent!r}")
                widx = None
            else:
                widx = int(intent[1])
                open_at, _close_at = WINDOWS[widx - 1]
                if not (open_at <= now < self._open_cutoff(widx)):
                    reasons.append("di luar jendela intent/cutoff lewat")
            if ctx["kill"] or ctx["flatten"] or ctx["forced_flat"]:
                reasons.append("KILL/FLATTEN/forced-flat")
            if state.get("halted"):
                reasons.append(f"halted: {state['halted']}")
            if ctx["read_errors"]:
                reasons.append("read-error/purity: "
                               + "; ".join(ctx["read_errors"]))
            if self._venue_entry_block:
                reasons.append("order venue non-terminal di luar "
                               "journal: " + self._venue_entry_block)
            if not ctx["positions_ok"]:
                reasons.append("positions tidak terbaca")
            equity = ctx["equity"]
            if equity is None:
                reasons.append("equity tidak terbaca")
            if now < WINDOW_OPEN or now >= DEADLINE:
                reasons.append("di luar window race")
            if BLACKOUT[0] <= now < BLACKOUT[1]:
                reasons.append("blackout Stocks")
            if now >= DEADLINE - timedelta(
                    hours=NO_OPEN_BEFORE_DEADLINE_H):
                reasons.append("no-open <12 jam sebelum deadline")
            if symbol in by_symbol:
                reasons.append(f"posisi {symbol} sudah ada di venue "
                               "(open lama mungkin mendarat)")
            others = [c for c, e in state["pending"].items()
                      if c != cid and isinstance(e, dict)
                      and isinstance(e.get("payload"), dict)
                      and e["payload"].get("symbol") == symbol]
            if others:
                reasons.append(f"pending konflik simbol sama {others}")
            if not ctx["liq_ok"]:
                reasons.append("jarak likuidasi <50%/tidak terbaca")
            pace_max = ctx["pace_max"]
            if pace_max < GATE_FILLS and now >= WINDOWS[0][0]:
                reasons.append(f"pace maks {pace_max} < gate {GATE_FILLS}")
            if state["untagged_accepted"] > 0 and \
                    state["tagged_accepted"] < \
                    4 * state["untagged_accepted"] and \
                    pace_max < 4 * state["untagged_accepted"] + 2:
                reasons.append("anggaran untagged tagging tak terkejar")
            if equity is not None:
                loss = max(0.0, _f(state.get("start_equity")) - equity)
                if loss >= equity * LOSS_STOP_FRAC and state["fills"] > 0:
                    reasons.append("rugi kumulatif >= stop probe")
                if state["cum_fees_usd"] > equity * FEE_BUDGET_FRAC:
                    reasons.append("fee budget probe habis")
            if state["reject_streak"] >= REJECT_BREAKER:
                reasons.append("reject circuit-breaker")
            # Proyeksi/target/makeup: pending ini = pasangan open+close.
            pending_open = sum(
                1 for e in state["pending"].values()
                if isinstance(e, dict) and isinstance(e.get("payload"), dict)
                and e["payload"].get("position_effect") == "open")
            pending_close_syms = {
                e["payload"]["symbol"] for e in state["pending"].values()
                if isinstance(e, dict) and isinstance(e.get("payload"), dict)
                and e["payload"].get("position_effect") == "close"}
            projected = state["fills"] + len(state["pending"]) \
                + pending_open + sum(
                    1 for sym in by_symbol
                    if sym not in pending_close_syms)
            if projected > TARGET_FILLS:
                reasons.append(
                    f"proyeksi fills {projected} > target {TARGET_FILLS}")
            if widx == MAKEUP_WINDOW:
                needed = max(0, TARGET_FILLS - (projected - 2)) // 2
                if SYMBOLS.index(symbol) >= needed:
                    reasons.append("makeup tidak dibutuhkan simbol ini")
            # Instruments + feed/funding + cap di harga sekarang.
            inst = self._instrument(symbol)
            if inst is None:
                reasons.append(self._instruments_error
                               or f"{symbol} tidak ada di instruments")
            else:
                problems = validate_instrument(inst, symbol)
                if problems:
                    reasons.append("; ".join(problems))
            quote = None
            try:
                quote = self.feed.quote(symbol)
                validate_quote(quote)
                if getattr(quote, "symbol", None) != symbol:
                    reasons.append("quote symbol salah")
                    quote = None
            except Exception as exc:
                reasons.append(f"feed {symbol}: {exc}")
                quote = None
            if quote is not None:
                funding_bp = quote.funding_hourly * HOLD_HOURS * 10_000
                if funding_bp > FUNDING_BLOCK_BP:
                    reasons.append(
                        f"funding proyeksi {funding_bp:.1f}bp > "
                        f"{FUNDING_BLOCK_BP}bp")
                if inst is not None and equity is not None:
                    gross_cap, per_cap = caps(equity)
                    qty_dec = Decimal(payload["qty"])
                    notional = float(qty_dec) * quote.ask
                    if notional > per_cap + 1e-9:
                        reasons.append(
                            f"notional retry ${notional:.2f} > cap "
                            f"per-simbol ${per_cap:.2f} di harga/equity "
                            "sekarang")
                    gross_now, gross_unknown = self._gross_now(by_symbol)
                    reserve_others = sum(
                        1 for c, e in state["pending"].items()
                        if c != cid and isinstance(e, dict)
                        and isinstance(e.get("payload"), dict)
                        and e["payload"].get("position_effect") == "open"
                    ) * per_cap
                    if gross_unknown:
                        reasons.append("gross posisi tidak terbaca")
                    elif gross_now + reserve_others + notional \
                            > gross_cap + 1e-9:
                        reasons.append(
                            f"gross retry ${gross_now + reserve_others + notional:.2f} "
                            f"> cap gross ${gross_cap:.2f}")
                    limits = instrument_limits(inst)
                    inc = limits["qty_increment"]
                    if inc is not None and inc > 0:
                        if qty_dec % Decimal(repr(inc)) != 0:
                            reasons.append(
                                "qty retry bukan kelipatan qty_increment "
                                "venue sekarang")
                    if limits["min_qty"] is not None and qty_dec < \
                            Decimal(repr(limits["min_qty"])):
                        reasons.append("qty retry < min_qty venue sekarang")
                    if limits["min_notional"] is not None and \
                            Decimal(repr(notional)) < \
                            Decimal(repr(limits["min_notional"])):
                        reasons.append(
                            "notional retry < min_notional venue sekarang")
            if reasons:
                result.actions.append(
                    f"retry open {cid} ditahan: " + "; ".join(reasons))
                continue
            plan = state["positions_plan"].get(symbol, {})
            if not isinstance(plan, dict) or plan.get("window") != widx:
                # opened_at hanya dicatat sekali (retry berulang tidak
                # menggeser holding); entry_price dari quote sekarang.
                state["positions_plan"][symbol] = {
                    "entry_price": quote.ask if quote else None,
                    "window": widx, "opened_at": now.isoformat()}
            result.actions.append(f"retry pending id sama {cid}")
            self._send(state, payload, intent, result)

    # -- gerbang posisi ---------------------------------------------------
    def _check_positions(self, positions: list, state: dict,
                         result: TickResult) -> dict:
        by_symbol = {}
        for pos in positions:
            if not isinstance(pos, dict):
                state["halted"] = "posisi venue bentuk asing FATAL"
                result.blocked = state["halted"]
                continue
            symbol = str(pos.get("symbol", "") or "")
            qty = _strict(pos.get("qty"))
            if qty is None:
                # Qty tidak terbaca != posisi nol (fail-open lama).
                state["halted"] = (f"qty posisi tidak terbaca FATAL: "
                                   f"{symbol or '?'} qty={pos.get('qty')!r}")
                result.blocked = state["halted"]
                continue
            if qty == 0:
                continue
            if symbol not in SYMBOLS or qty < 0:
                state["halted"] = f"posisi asing/short FATAL: {symbol} qty={qty}"
                result.blocked = state["halted"]
                # Near-miss strip/upper bisa jadi posisi simbol kita
                # salah label: flatten simbol ternormalisasi diblokir
                # (qty flatten tidak terbukti, risiko flip/sisa).
                norm = symbol.strip().upper()
                if norm in SYMBOLS:
                    self._venue_block_symbols.add(norm)
                continue
            if symbol in by_symbol:
                # Posisi dobel simbol sama TIDAK ditimpa: qty/mv dijumlah
                # exact untuk flatten+gross, entry halt (bentuk venue
                # tidak sesuai desain satu posisi/simbol).
                prev = by_symbol[symbol]
                try:
                    total_qty = Decimal(str(prev.get("qty")).strip()) \
                        + Decimal(str(pos.get("qty")).strip())
                    prev = dict(prev)
                    prev["qty"] = format(total_qty.normalize(), "f")
                except Exception:
                    state["halted"] = f"qty posisi dobel {symbol} rusak"
                    result.blocked = state["halted"]
                    self._unsafe_flatten.add(symbol)
                    continue
                mv_prev, mv_new = _strict(prev.get("market_value")), \
                    _strict(pos.get("market_value"))
                if mv_prev is not None and mv_new is not None:
                    prev["market_value"] = str(mv_prev + mv_new)
                # Likuidasi terdekat (terbesar untuk long) yang berlaku.
                liq_prev = _strict(prev.get("liquidation_price"))
                liq_new = _strict(pos.get("liquidation_price"))
                if liq_new is not None and (liq_prev is None
                                            or liq_new > liq_prev):
                    prev["liquidation_price"] = pos.get("liquidation_price")
                by_symbol[symbol] = prev
                state["halted"] = (f"posisi {symbol} dobel di venue: "
                                   "entry STOP, flatten qty total")
                result.blocked = result.blocked or state["halted"]
            else:
                by_symbol[symbol] = pos
            leverage = _strict(pos.get("leverage"))
            if leverage is None or leverage <= 0 \
                    or leverage > MAX_LEVERAGE_READBACK:
                state["halted"] = (
                    f"leverage terbaca {pos.get('leverage')!r} di {symbol} "
                    f"tidak terbukti <=1: STOP entry + flatten")
                result.blocked = state["halted"]
                self._unsafe_flatten.add(symbol)
            dist = self._liq_distance(pos)
            if dist is None:
                state["halted"] = (
                    f"jarak likuidasi {symbol} tidak terbaca "
                    f"(mark={pos.get('mark_price')!r} "
                    f"liq={pos.get('liquidation_price')!r}): "
                    "STOP entry + flatten")
                result.blocked = result.blocked or state["halted"]
                self._unsafe_flatten.add(symbol)
            elif dist < MIN_LIQ_DISTANCE_ENTRY:
                result.actions.append(
                    f"jarak likuidasi {symbol} {dist:.1%} < 50%: "
                    "entry tahan" + (" + flatten" if dist < LIQ_DISTANCE_FLATTEN
                                     else ""))
                if dist < LIQ_DISTANCE_FLATTEN:
                    self._unsafe_flatten.add(symbol)
        return by_symbol

    def _liq_distance(self, pos: dict) -> float | None:
        """Jarak likuidasi LONG berarah: liq wajib DI BAWAH mark.
        Liq di atas mark (abs lama meloloskan) = jarak negatif =
        flatten, bukan aman."""
        mark = _strict(pos.get("mark_price"))
        liq = _strict(pos.get("liquidation_price"))
        if mark is None or liq is None or mark <= 0 or liq <= 0:
            return None
        return (mark - liq) / mark

    def _entry_liq_ok(self, by_symbol: dict) -> bool:
        for pos in by_symbol.values():
            dist = self._liq_distance(pos)
            if dist is None or dist < MIN_LIQ_DISTANCE_ENTRY:
                return False
        return True

    # -- instruments terikat entry ---------------------------------------
    def _instrument(self, symbol: str) -> dict | None:
        if self._instruments is None and self._instruments_error is None:
            fetch = getattr(self.transport, "instruments", None)
            if not callable(fetch):
                self._instruments_error = (
                    "transport tanpa instruments: entry STOP "
                    "(preflight belum terikat)")
            else:
                try:
                    items = fetch()
                    if not isinstance(items, list) or not all(
                            isinstance(x, dict) for x in items):
                        raise TransportAmbiguous(
                            "instruments bentuk tidak dikenal")
                    found: dict = {}
                    for x in items:
                        sym = str(x.get("symbol", ""))
                        if sym in SYMBOLS and sym in found:
                            raise TransportAmbiguous(
                                f"instruments {sym} dobel di venue: "
                                "entry STOP")
                        found[sym] = x
                    self._instruments = found
                except Exception as exc:  # error baca = entry blokir saja
                    self._instruments_error = f"instruments error: {exc}"
        if self._instruments_error:
            return None
        return (self._instruments or {}).get(symbol)

    # -- pace --------------------------------------------------------------
    @staticmethod
    def _open_cutoff(idx: int) -> datetime:
        """Open terakhir jendela idx: sebelum close jendela DAN cukup
        ruang holding 12 jam sebelum forced-flat. Open menit terakhir
        jendela normal hanya boleh karena close digeser ke opened+12j
        (bukan close menit berikutnya = manufaktur fills)."""
        _open_at, close_at = WINDOWS[idx - 1]
        return min(close_at, DEADLINE - timedelta(
            hours=FLAT_BEFORE_DEADLINE_H + HOLD_HOURS))

    def _pace_max(self, state: dict, by_symbol: dict,
                  pending_symbols: set, now: datetime) -> int:
        """Fills maksimum masih terkejar dari rencana, dibatasi target.

        Hitung: fills + pending (tiap pending 1) + close masa depan
        posisi/pending-open (1/simbol) + pasangan open+close jendela
        yang cutoff open-nya belum lewat dan intent-nya belum done.
        Simbol terisi (posisi/pending) hanya bisa pasangan di jendela
        masa depan (open_at > now), bukan jendela berjalan. Hasil
        di-cap TARGET_FILLS (rencana tidak overshoot)."""
        pending_effects: dict[str, set] = {}
        for entry in state["pending"].values():
            if isinstance(entry, dict) and isinstance(
                    entry.get("payload"), dict):
                pending_effects.setdefault(
                    entry["payload"].get("symbol"), set()).add(
                        entry["payload"].get("position_effect"))
        total = state["fills"] + len(state["pending"])
        for symbol in SYMBOLS:
            effects = pending_effects.get(symbol, set())
            occupied = symbol in by_symbol or "open" in effects
            if occupied and "close" not in effects and now < DEADLINE:
                total += 1  # close posisi/pending-open masa depan
            for idx, (open_at, _close_at) in enumerate(WINDOWS, start=1):
                if f"w{idx}-{symbol}-open" in state["intents_done"]:
                    continue
                if now >= self._open_cutoff(idx):
                    continue
                if occupied and open_at <= now:
                    continue  # jendela berjalan terisi; masa depan bisa
                if "close" in effects and open_at <= now:
                    continue  # baru bebas sesudah close pending mendarat
                total += 2
        return min(total, TARGET_FILLS) if state["fills"] <= TARGET_FILLS \
            else total

    # -- tick -------------------------------------------------------------
    def tick(self, now: datetime | None = None) -> TickResult:
        now = now or datetime.now(timezone.utc)
        result = TickResult()
        self._unsafe_flatten = set()
        self._attempted = set()
        self._instruments = None
        self._instruments_error = None
        self._venue_block_symbols = set()
        self._venue_block_all = None
        self._venue_entry_block = None
        self._resolve_identity()
        # Flatten/forced-flat menunggu lock tick lain (maks 30 dtk),
        # bukan langsung macet LockBusy di lapisan luar.
        urgent = (self.cfg.repo_root / "FLATTEN").exists() or now >= \
            DEADLINE - timedelta(hours=FLAT_BEFORE_DEADLINE_H)
        with FileLock(self.cfg.lock_file, timeout=30.0 if urgent else 0.0):
            mode = "live" if self.cfg.live else "dry"
            try:
                state = load_state(self.cfg.state_file, self.cfg.commit8,
                                   mode)
            except StateError as exc:
                if not self.cfg.live:
                    raise
                # State corrupt/tamper TIDAK memacetkan flatten: file
                # rusak dikarantina utuh, state baru HALTED (entry mati
                # sampai operator reset), next_n di-seed jauh di atas
                # tag venue/epoch agar close tidak tabrakan id, lalu
                # tick lanjut flatten-only.
                stamp = int(now.timestamp())
                for suffix in ("", ".tombstone"):
                    bad = self.cfg.state_file.with_name(
                        self.cfg.state_file.name + suffix)
                    if bad.exists():
                        bad.replace(bad.with_name(
                            bad.name + f".karantina-{stamp}"))
                state = default_state(self.cfg.commit8, mode)
                state["next_n"] = stamp
                state["halted"] = (f"state corrupt dikarantina ({exc}): "
                                   "entry STOP, flatten saja, reset manual")
                result.actions.append(state["halted"])
                result.blocked = state["halted"]
            state.setdefault("mode", mode)
            if state.get("commit8") == "00000000" and self.cfg.live:
                state["commit8"] = self.cfg.commit8
            read_errors: list[str] = []

            # 1) Identitas account DULU (ronde8): reconcile orders
            #    sebelum identitas terbukti mengontaminasi state
            #    (fills/tagged/untagged/next_n/pending/fees/intent)
            #    dengan orders agent lain. Live reconcile hanya bila
            #    account.agent_id persis receipt + handle sah +
            #    receipt terikat (identity_block kosong). Account
            #    asing/hilang/handle asing/unbound = nol kiriman +
            #    nol reconcile/positions/window dinilai. Account
            #    ERROR (identitas tak terbaca, bukan terbukti asing):
            #    reconcile+entry tahan, flatten qty-exact positions
            #    tetap jalan (arsitektur keselamatan lama).
            equity: float | None = None
            identity_proven = not self.cfg.live
            try:
                account = self.transport.account()
                if not isinstance(account, dict) or not account:
                    raise TransportAmbiguous("account bentuk asing")
                if self.cfg.live:
                    id_problems = account_identity_problems(
                        account, self._expected_agent_id)
                    if self._expected_agent_id is None:
                        id_problems.append(
                            "expected agent tidak terikat receipt")
                    if self._identity_block:
                        id_problems.append(self._identity_block)
                    if id_problems:
                        reason = ("identitas account venue asing/"
                                  "tak terikat: "
                                  + "; ".join(id_problems))
                        if not self._identity_block:
                            self._identity_block = reason
                        elif reason not in self._identity_block:
                            self._identity_block += "; " + reason
                        read_errors.append(reason)
                        result.blocked = result.blocked or reason
                        result.actions.append(
                            reason + "; reconcile DITAHAN (state nol "
                            "kontaminasi orders agent lain), nol "
                            "open/retry/close/flatten tick ini, "
                            "betulkan key vault/receipt")
                        raise TransportAmbiguous(reason)
                    identity_proven = True
                equity = _strict(account.get("equity"))
                if equity is None or equity <= 0:
                    read_errors.append("equity venue tidak terbaca/finite")
                    equity = None
            except Exception as exc:
                if not str(exc).startswith("identitas account venue"):
                    read_errors.append(f"account error: {exc}")
                    if self.cfg.live:
                        result.actions.append(
                            "identitas account tidak terbaca: "
                            "reconcile DITAHAN (orders tak terbukti "
                            "milik agent ini), entry STOP, flatten "
                            "qty-exact positions tetap jalan")
            if equity is not None and identity_proven \
                    and "start_equity" not in state:
                state["start_equity"] = equity
                self._save_safe(state, result)

            # 2) Reconcile orders hanya sesudah identitas terbukti
            #    (live) / simulasi dry. Error di sini TIDAK
            #    memacetkan flatten.
            venue_cids: set | None = None
            if identity_proven:
                try:
                    orders = self._seed_and_reconcile(state, result)
                    venue_cids = {
                        str(o.get("client_order_id", "") or "")
                        for o in orders}
                except Exception as exc:
                    read_errors.append(f"orders error: {exc}")
                self._save_safe(state, result)
            elif self.cfg.live and not self._identity_block:
                # Account error saja: orders dibaca HANYA daftar cid
                # mentah agar retry close id-sama qty-exact tidak
                # deadlock (pending close memblokir flatten cid
                # baru). Nol reconcile/klasifikasi/mutasi state dari
                # orders yang identitasnya belum terbukti; retry
                # open tetap ditahan read_errors account.
                try:
                    raw_orders = self.transport.orders()
                    if not isinstance(raw_orders, list) or not all(
                            isinstance(o, dict) for o in raw_orders):
                        raise TransportAmbiguous(
                            "orders bentuk tidak dikenal")
                    venue_cids = {
                        str(o.get("client_order_id", "") or "")
                        for o in raw_orders}
                except Exception as exc:
                    read_errors.append(f"orders error: {exc}")

            # 3) Positions independen: satu-satunya syarat flatten
            #    qty-exact. Identitas asing/unbound terbukti =
            #    positions agent lain tidak dinilai/diflatten.
            positions: list | None = None
            by_symbol: dict = {}
            positions_ok = False
            if self.cfg.live and self._identity_block:
                result.actions.append(
                    "positions tidak dinilai: identitas trading "
                    "ditahan, posisi agent lain bukan flatten kita")
            else:
                try:
                    raw_positions = self.transport.positions()
                    if not isinstance(raw_positions, list):
                        raise TransportAmbiguous(
                            "positions bentuk asing")
                    positions = raw_positions
                    positions_ok = True
                    by_symbol = self._check_positions(
                        positions, state, result)
                except Exception as exc:
                    read_errors.append(f"positions error: {exc}")
                    result.actions.append(
                        "positions tidak terbaca: flatten tidak bisa "
                        "qty-exact, entry STOP, retry tick berikut")

            # 4) Purity window hanya identitas terbukti/dry: gates
            #    agent lain tidak boleh meng-halt state kita.
            #    Error/bentuk asing = entry STOP, flatten jalan.
            window_fn = getattr(self.transport, "window", None)
            if self.cfg.live and not identity_proven:
                pass  # alasan identitas/account sudah di read_errors
            elif not callable(window_fn):
                read_errors.append("window purity tidak tersedia")
            else:
                try:
                    gates = window_fn()
                    if not isinstance(gates, dict):
                        raise TransportAmbiguous("window bentuk asing")
                    vals = {k: _strict(gates.get(k)) for k in
                            ("pre_window_fills", "out_of_class_fills",
                             "liquidations")}
                    if any(v is None or v < 0 for v in vals.values()):
                        read_errors.append(
                            f"window gates tidak terbukti: {gates}")
                    elif any(v > 0 for v in vals.values()):
                        state["halted"] = f"purity rusak: {vals}"
                        result.blocked = state["halted"]
                except Exception as exc:
                    read_errors.append(f"window error: {exc}")
            self._save_safe(state, result)

            kill = self.cfg.kill_file.exists() \
                or os.environ.get("BOT_KILL") == "1"
            flatten_file = self.cfg.repo_root / "FLATTEN"
            forced_flat = now >= DEADLINE - timedelta(
                hours=FLAT_BEFORE_DEADLINE_H)
            want_flatten = flatten_file.exists() or forced_flat

            # Snapshot gerbang likuidasi SEBELUM flatten mem-pop posisi:
            # sesudah flatten unsafe, entry simbol lain tetap tahan tick ini.
            liq_entry_ok = self._entry_liq_ok(by_symbol)
            # 2) Retry pending HANYA sesudah orders+account+positions+
            #    window terbaca tick ini: close terikat qty posisi
            #    persis (anti flip), open tergerbang cap/jadwal/purity/
            #    instruments/feed penuh. Error baca lain menahan open,
            #    close qty-exact tetap jalan bila positions terbaca.
            if venue_cids is not None and state["pending"]:
                retry_pending_symbols = {
                    e["payload"]["symbol"]
                    for e in state["pending"].values()
                    if isinstance(e, dict)
                    and isinstance(e.get("payload"), dict)}
                self._retry_pending(state, venue_cids, result, now, {
                    "by_symbol": by_symbol,
                    "positions_ok": positions_ok,
                    "equity": equity,
                    "read_errors": list(read_errors),
                    "kill": kill, "flatten": flatten_file.exists(),
                    "forced_flat": forced_flat,
                    "liq_ok": liq_entry_ok,
                    "pace_max": self._pace_max(
                        state, by_symbol, retry_pending_symbols, now),
                })
                self._save_safe(state, result)
                # Retry bisa mengubah posisi teramati? Tidak: posisi
                # venue dibaca ulang tick berikut; by_symbol snapshot
                # tetap untuk flatten tick ini (pending close yang baru
                # terkirim memblokir flatten dobel di bawah).
                liq_entry_ok = liq_entry_ok and self._entry_liq_ok(by_symbol)
            # 6) Flatten keselamatan: menembus kill/halt/feed/error baca
            #    orders-account-window. Per simbol gagal != simbol lain macet.
            if positions is not None:
                # Sisa partial terminal yang posisinya sudah tidak ada
                # = flat terbukti, sisa selesai. Posisi masih ada =
                # flatten qty-exact venue di loop bawah.
                for sym in list(state.get("sisa_flatten", {})):
                    if sym not in by_symbol:
                        del state["sisa_flatten"][sym]
                        result.actions.append(
                            f"sisa flatten {sym} flat terbukti venue")
                pending_close = {
                    e["payload"]["symbol"] for e in state["pending"].values()
                    if isinstance(e, dict)
                    and isinstance(e.get("payload"), dict)
                    and e["payload"].get("position_effect") == "close"}
                for symbol, pos in list(by_symbol.items()):
                    plan = state["positions_plan"].get(symbol, {})
                    entry_px = _strict(plan.get("entry_price")) \
                        if isinstance(plan, dict) else None
                    mark = _strict(pos.get("mark_price"))
                    adverse = bool(entry_px and mark and entry_px > 0
                                   and mark > 0 and mark <= entry_px
                                   * (1 - ADVERSE_MOVE_FLATTEN))
                    if not (want_flatten or adverse
                            or symbol in self._unsafe_flatten
                            or symbol in state.get("sisa_flatten", {})):
                        continue
                    if symbol in pending_close:
                        result.actions.append(
                            f"flatten {symbol} pending id sama menunggu "
                            "reconcile (tidak order kedua)")
                        continue
                    if self._venue_block_all or \
                            symbol in self._venue_block_symbols:
                        result.actions.append(
                            f"flatten {symbol} ditahan: order venue "
                            "non-terminal hidup/isi tak terbukti, "
                            "nol close kedua/flip")
                        result.blocked = result.blocked or \
                            self._venue_block_all or \
                            f"flatten {symbol} ditahan order venue " \
                            "non-terminal"
                        continue
                    try:
                        payload = build_order(
                            commit8=self.cfg.commit8, n=state["next_n"],
                            symbol=symbol, side="sell",
                            position_effect="close",
                            qty=_qty_text(pos.get("qty")))
                    except PayloadError as exc:
                        result.actions.append(
                            f"flatten {symbol} GAGAL payload: {exc}")
                        result.blocked = result.blocked or \
                            f"flatten {symbol} gagal: {exc}"
                        continue
                    try:
                        self._send(state, payload, f"flatten-{symbol}",
                                   result)
                    except Exception as exc:
                        result.actions.append(
                            f"flatten {symbol} error lapisan luar: {exc}")
                        result.blocked = result.blocked or \
                            f"flatten {symbol} gagal: {exc}"
                    by_symbol.pop(symbol, None)
            if want_flatten:
                result.blocked = result.blocked or "mode flatten/forced-flat"
                self._save_safe(state, result)
                return result
            if kill:
                result.blocked = result.blocked or \
                    "KILL: entry mati, reconcile saja"
                self._save_safe(state, result)
                return result
            if state.get("halted"):
                result.blocked = result.blocked or f"halted: {state['halted']}"
                self._save_safe(state, result)
                return result
            if (result.blocked or "").startswith("ambiguous"):
                self._save_safe(state, result)
                return result

            # 7) Gerbang entry (close jendela tetap jalan di bawah).
            pending_symbols = {
                e["payload"]["symbol"] for e in state["pending"].values()
                if isinstance(e, dict) and isinstance(e.get("payload"), dict)}
            pace_max = self._pace_max(state, by_symbol, pending_symbols, now)
            entry_blocked: str | None = None
            if self._venue_entry_block:
                entry_blocked = self._venue_entry_block
            elif state.get("sisa_flatten"):
                entry_blocked = ("sisa partial belum flat: "
                                 + ", ".join(sorted(state["sisa_flatten"])))
            elif read_errors:
                entry_blocked = "; ".join(read_errors)
            elif equity is None:
                entry_blocked = "equity tidak terbaca"
            else:
                loss = max(0.0, _f(state.get("start_equity")) - equity)
                if loss >= equity * LOSS_STOP_FRAC and state["fills"] > 0:
                    entry_blocked = f"rugi kumulatif ${loss:.2f} >= stop probe"
                elif state["cum_fees_usd"] > equity * FEE_BUDGET_FRAC:
                    entry_blocked = "fee budget probe habis: stop entry"
                elif state["reject_streak"] >= REJECT_BREAKER:
                    entry_blocked = \
                        "reject circuit-breaker: reset manual operator"
                elif state["untagged_accepted"] > 0 and \
                        state["tagged_accepted"] < \
                        4 * state["untagged_accepted"] and \
                        pace_max < 4 * state["untagged_accepted"] + 2:
                    # Tagging >=80% butuh tagged >= 4x untagged. Di gate
                    # 10, 3 untagged = 10/13 = 76,9% GAGAL; mengejar
                    # persis 12 tagged tanpa buffer pace bukan anggaran
                    # aman. Wajib buffer 2 di atas kebutuhan tagged.
                    entry_blocked = (
                        "anggaran untagged tagging tak terkejar >=80% "
                        f"di gate {GATE_FILLS} (untagged="
                        f"{state['untagged_accepted']} tagged="
                        f"{state['tagged_accepted']} maks={pace_max})")
                elif now < WINDOW_OPEN or now >= DEADLINE:
                    entry_blocked = "di luar window race"
                elif BLACKOUT[0] <= now < BLACKOUT[1]:
                    entry_blocked = "blackout jendela Stocks: entry perps tahan"
                elif not liq_entry_ok:
                    entry_blocked = \
                        "jarak likuidasi posisi <50%/tidak terbaca: entry tahan"
                elif state["fills"] + len(state["pending"]) >= TARGET_FILLS:
                    entry_blocked = "target fills tercapai: nol churn tambahan"

            if entry_blocked is None and pace_max < GATE_FILLS \
                    and now >= WINDOWS[0][0]:
                entry_blocked = (f"pace tak terkejar: maks {pace_max} fills "
                                 f"< gate {GATE_FILLS}; entry berhenti, "
                                 "close/flatten saja")
            if entry_blocked:
                result.blocked = result.blocked or entry_blocked

            gross_cap = per_cap = 0.0
            if equity is not None:
                gross_cap, per_cap = caps(equity)
            gross_now = 0.0
            gross_unknown = False
            for pos in by_symbol.values():
                mv = _strict(pos.get("market_value"))
                qty_v = _strict(pos.get("qty"))
                mark_v = _strict(pos.get("mark_price"))
                calc = abs(qty_v * mark_v) if qty_v is not None \
                    and mark_v is not None else None
                if mv is None and calc is None:
                    gross_unknown = True
                    continue
                # market_value venue yang mengecil tidak boleh
                # undercount gross: ambil yang terbesar terbukti.
                gross_now += max(abs(mv) if mv is not None else 0.0,
                                 calc or 0.0)
            # Pending open adalah eksposur masa depan: reserve cap
            # per-simbol penuh agar gross tidak undercount.
            pending_open_count = sum(
                1 for e in state["pending"].values()
                if isinstance(e, dict) and isinstance(e.get("payload"), dict)
                and e["payload"].get("position_effect") == "open")
            gross_now += pending_open_count * per_cap
            if gross_unknown and entry_blocked is None:
                entry_blocked = "gross posisi tidak terbaca: entry STOP"
                result.blocked = result.blocked or entry_blocked
            # Proyeksi fills total (anti overshoot > target): fills +
            # pending + close masa depan posisi/pending-open.
            pending_close_symbols = {
                e["payload"]["symbol"] for e in state["pending"].values()
                if isinstance(e, dict) and isinstance(e.get("payload"), dict)
                and e["payload"].get("position_effect") == "close"}
            projected = state["fills"] + len(state["pending"]) \
                + pending_open_count + sum(
                    1 for sym in by_symbol
                    if sym not in pending_close_symbols)

            # Kebutuhan makeup dibekukan sebelum loop: pending yang baru
            # dibuat tick ini tidak mengecilkan kebutuhan di tengah jalan.
            makeup_needed_pairs = max(
                0, TARGET_FILLS - projected) // 2
            for idx, (open_at, close_at) in enumerate(WINDOWS, start=1):
                if (result.blocked or "").startswith("ambiguous") \
                        or state.get("halted"):
                    break  # ambiguous/halt = berhenti, reconcile berikut
                for sym_idx, symbol in enumerate(SYMBOLS):
                    if (result.blocked or "").startswith("ambiguous") \
                            or state.get("halted"):
                        break
                    intent_open = f"w{idx}-{symbol}-open"
                    intent_close = f"w{idx}-{symbol}-close"
                    pos = by_symbol.get(symbol)
                    # Close jendela: qty exact venue, tanpa gerbang feed/
                    # instruments/entry (keselamatan + pace leg kedua).
                    # Close tidak sebelum holding 12 jam dari opened_at
                    # tercatat (open menit terakhir != close menit
                    # berikutnya); forced-flat/flatten di atas menembus.
                    earliest_close = close_at
                    plan = state["positions_plan"].get(symbol, {})
                    # Close jendela hanya untuk jendela plan posisi itu.
                    # Tanpa plan (recovery) hanya jendela terakhir yang
                    # sudah mulai — posisi jendela 2 tidak boleh ditutup
                    # memakai intent jendela 1 yang close-nya sudah lewat
                    # (holding manufaktur / close menit berikutnya).
                    plan_window = plan.get("window") \
                        if isinstance(plan, dict) else None
                    latest_started = max(
                        (i for i, (o, _c) in enumerate(WINDOWS, start=1)
                         if o <= now), default=None)
                    close_window_ok = (
                        plan_window == idx if isinstance(plan_window, int)
                        else idx == latest_started)
                    if isinstance(plan, dict) \
                            and plan.get("window") == idx \
                            and isinstance(plan.get("opened_at"), str):
                        try:
                            opened = datetime.fromisoformat(
                                plan["opened_at"])
                            if opened.tzinfo is None:
                                raise ValueError("opened_at tanpa tz")
                            earliest_close = max(
                                close_at, opened + timedelta(
                                    hours=HOLD_HOURS))
                        except ValueError:
                            pass
                    if pos is not None and close_window_ok \
                            and now >= earliest_close \
                            and intent_close not in state["intents_done"] \
                            and symbol not in pending_symbols \
                            and symbol not in self._attempted \
                            and venue_cids is not None \
                            and not self._venue_block_all \
                            and symbol not in self._venue_block_symbols:
                        try:
                            payload = build_order(
                                commit8=self.cfg.commit8, n=state["next_n"],
                                symbol=symbol, side="sell",
                                position_effect="close",
                                qty=_qty_text(pos.get("qty")))
                        except PayloadError as exc:
                            result.blocked = result.blocked or \
                                f"close {symbol} gagal: {exc}"
                            continue
                        try:
                            sent = self._send(state, payload,
                                              intent_close, result)
                        except Exception as exc:
                            result.blocked = result.blocked or \
                                f"close {symbol} error: {exc}"
                            sent = False
                        if sent:
                            pending_symbols.add(symbol)
                        continue
                    # Open jendela.
                    if entry_blocked:
                        continue
                    if pos is not None or symbol in pending_symbols \
                            or symbol in self._attempted \
                            or self._venue_block_all \
                            or symbol in self._venue_block_symbols:
                        continue
                    if intent_open in state["intents_done"]:
                        continue
                    if not (open_at <= now < self._open_cutoff(idx)):
                        continue
                    if projected + 2 > TARGET_FILLS:
                        # Pasangan open+close berikutnya overshoot
                        # target (mis. 11 -> 13): nol churn tambahan.
                        result.blocked = result.blocked or (
                            f"proyeksi fills {projected}+2 > target "
                            f"{TARGET_FILLS}: open tahan")
                        continue
                    if idx == MAKEUP_WINDOW:
                        # Buffer pace: hanya simbol yang dibutuhkan untuk
                        # target; fills cukup = makeup tidak menyala.
                        if sym_idx >= makeup_needed_pairs:
                            continue
                    if now >= DEADLINE - timedelta(
                            hours=NO_OPEN_BEFORE_DEADLINE_H):
                        result.blocked = "open baru <12 jam sebelum deadline"
                        continue
                    if gross_now >= gross_cap - 1e-9:
                        result.blocked = "cap gross 0,2% equity tercapai"
                        continue
                    inst = self._instrument(symbol)
                    if inst is None:
                        result.blocked = self._instruments_error or \
                            f"{symbol} tidak ada di instruments venue"
                        continue
                    problems = validate_instrument(inst, symbol)
                    if problems:
                        result.blocked = "; ".join(problems)
                        continue
                    try:
                        quote = self.feed.quote(symbol)
                        # Quote wajib lolos gerbang feed penuh di engine
                        # juga (stale/crossed/spread/mark), bukan hanya
                        # ask/funding: feed pengganti tidak boleh lolos.
                        validate_quote(quote)
                    except Exception as exc:
                        result.blocked = f"feed {symbol}: {exc}"
                        continue
                    if getattr(quote, "symbol", None) != symbol \
                            or _strict(getattr(quote, "ask", None)) is None \
                            or quote.ask <= 0 \
                            or _strict(getattr(quote, "funding_hourly",
                                               None)) is None:
                        result.blocked = f"quote {symbol} bentuk/symbol salah"
                        continue
                    # Proyeksi funding selama holding (long bayar bila rate>0).
                    funding_bp = quote.funding_hourly * HOLD_HOURS * 10_000
                    if funding_bp > FUNDING_BLOCK_BP:
                        result.blocked = (f"funding proyeksi {funding_bp:.1f}bp "
                                          f"> {FUNDING_BLOCK_BP}bp {symbol}")
                        continue
                    notional = min(per_cap, gross_cap - gross_now)
                    try:
                        qty = apply_instrument_limits(
                            notional / quote.ask, quote.ask, inst)
                        if float(qty) * quote.ask > notional + 1e-9:
                            raise PayloadError(
                                "qty sesudah rounding melewati cap")
                        payload = build_order(
                            commit8=self.cfg.commit8, n=state["next_n"],
                            symbol=symbol, side="buy",
                            position_effect="open", qty=qty)
                    except PayloadError as exc:
                        result.blocked = f"payload {symbol}: {exc}"
                        continue
                    state["positions_plan"][symbol] = {
                        "entry_price": quote.ask, "window": idx,
                        "opened_at": now.isoformat()}
                    # Reserve gross+proyeksi sebelum kirim: ambiguous
                    # pending tetap eksposur, simbol berikut tidak
                    # boleh undercount.
                    gross_now += float(qty) * quote.ask
                    projected += 2
                    try:
                        sent = self._send(state, payload, intent_open,
                                          result)
                    except Exception as exc:
                        result.blocked = result.blocked or \
                            f"open {symbol} error: {exc}"
                        sent = False
                    if sent:
                        pending_symbols.add(symbol)
            remaining = TARGET_FILLS - state["fills"]
            result.actions.append(
                f"pace fills={state['fills']}/{TARGET_FILLS} sisa={remaining} "
                f"maks_terkejar={pace_max} "
                f"tagged={state['tagged_accepted']} "
                f"untagged={state['untagged_accepted']} "
                f"equity={equity if equity is not None else 'GAK_TAU'}")
            self._save_safe(state, result)
            return result
