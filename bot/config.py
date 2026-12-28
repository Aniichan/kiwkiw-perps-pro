"""Config + gerbang keras probe perps (predicted-perps-week-01).

Desain: probe mekanik konservatif, bukan mesin hadiah. Notional efektif
gross <= 0,2% equity venue, <= 0,1%/simbol, maks 2 simbol long-only.
Venue OrderRequest TIDAK punya field leverage (openapi 28 Des 2026):
leverage turunan notional/margin dan terbaca balik di Position/Fill
(field leverage + liquidation_price). Karena itu "1x eksplisit" di sini =
cap notional di atas + gerbang baca-balik leverage <= 1 dan jarak
likuidasi >= 50% sebelum entry berikutnya; terbaca > 1 = halt.
Dry-run default; live wajib binding commit8 == HEAD repo + handle ==
PREDICTED.json. Nol env API key: key hanya di Secure Vault/helper.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import subprocess
import unicodedata
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SLUG = "predicted-perps-week-01"
HANDLE = "kiwkiw-perps-pro"
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)  # 3 Jan 06:48 WIB
WINDOW_OPEN = datetime(2026, 12, 26, 23, 48, tzinfo=timezone.utc)
# Jendela order Stocks 28 Des 21:30-04:00 WIB: entry perps pertama dilarang.
BLACKOUT = (datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc),
            datetime(2026, 12, 28, 21, 0, tzinfo=timezone.utc))
# Simbol kandidat; wajib terbukti tradable + instrument_type=perp +
# asset_class=crypto dari instruments venue saat preflight, bukan tebakan.
SYMBOLS = ("BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID")
ASSET_CLASS = "crypto"

GROSS_CAP_FRAC = 0.002        # 0,2% equity total
PER_SYMBOL_CAP_FRAC = 0.001   # 0,1% equity/simbol
ABS_CAP_USD = 200.0           # lapis kedua, beku; equity naik != cap naik
MAX_LEVERAGE_READBACK = 1.0
MIN_LIQ_DISTANCE_ENTRY = 0.50
LIQ_DISTANCE_FLATTEN = 0.25
LOSS_STOP_FRAC = 0.0005       # rugi kumulatif >= 0,05% equity -> exit-only
FEE_BUDGET_FRAC = 0.0002      # total fee > 0,02% equity -> stop entry
ADVERSE_MOVE_FLATTEN = 0.10   # gerak merugikan >=10% dari entry -> flatten
FUNDING_BLOCK_BP = 10.0       # proyeksi funding jendela > 10bp notional
TARGET_FILLS = 12             # buffer 2 di atas gate 10
HOLD_HOURS = 12.0
NO_OPEN_BEFORE_DEADLINE_H = 12.0
FLAT_BEFORE_DEADLINE_H = 6.0
QUOTE_MAX_AGE_S = 15.0
QUOTE_MAX_SPREAD_BP = 20.0
REJECT_BREAKER = 2

_KEY_ENV = re.compile(r"(API[_-]?KEY|SECRET|TOKEN|PRIVATE|MNEMONIC|SEED)", re.I)
_COMMIT8 = re.compile(r"^[0-9a-f]{8}$")


class ConfigError(ValueError):
    pass


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    if raw == "1":
        return True
    if raw == "0":
        return False
    raise ConfigError(f"{name} wajib persis '1'/'0', dapat {raw!r}")


def _finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        raise ConfigError(f"{name} bukan angka finite: {value!r}")
    return float(value)


@dataclass(frozen=True)
class Config:
    live: bool
    commit8: str
    handle: str
    repo_root: Path
    state_file: Path
    kill_file: Path
    lock_file: Path
    helper: Path
    python: str
    # Identitas trading terikat receipt bind (receipt.agent_id).
    # HANYA diisi load_config dari PREDICTED.json bound valid;
    # nol env override (env = jalur kontaminasi key agent lain).
    agent_id: str | None = None

    @property
    def dry_run(self) -> bool:
        return not self.live


def head_commit8(repo_root: Path) -> str:
    """HEAD8 dari .git tanpa subprocess; gagal = ConfigError (fail-closed)."""
    git = repo_root / ".git"
    head = (git / "HEAD").read_text().strip() if (git / "HEAD").is_file() else ""
    if re.fullmatch(r"[0-9a-f]{40}", head):
        return head[:8]
    if head.startswith("ref: "):
        ref = git / head[5:]
        if ref.is_file():
            sha = ref.read_text().strip()
            if re.fullmatch(r"[0-9a-f]{40}", sha):
                return sha[:8]
        packed = git / "packed-refs"
        if packed.is_file():
            for line in packed.read_text().splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == head[5:] \
                        and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
                    return parts[0][:8]
    raise ConfigError("HEAD repo tidak terbaca; binding commit8 gagal")


def _predicted_data(repo_root: Path) -> dict:
    path = repo_root / "PREDICTED.json"
    try:
        data = json.loads(path.read_text())
    except Exception as exc:
        raise ConfigError(f"PREDICTED.json tidak terbaca: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("PREDICTED.json bukan objek")
    return data


def predicted_handle(repo_root: Path) -> str:
    handle = _predicted_data(repo_root).get("handle")
    if not isinstance(handle, str) or not handle:
        raise ConfigError("PREDICTED.json tanpa handle")
    return handle


_BIND_NONCE = re.compile(r"^mf1:[a-z2-7]{40}$")

# Invisible/format/control Unicode (ronde9): kategori Cc (control,
# termasuk NUL/DEL/C1), Cf (format: U+2060 word joiner, U+2061-2064
# invisible operator, U+180E, U+00AD soft hyphen, U+061C, bidi
# U+202A-202E/U+2066-2069, U+200B-200F, U+FEFF), Zl/Zp/Zs (separator
# + semua whitespace Unicode), Cn/Co/Cs (unassigned/private-use/
# surrogate: render kosong/tak terbukti) SELALU mencurigakan di
# client_order_id. Ronde13: Mn/Me (combining mark umum, mis.
# U+0301 acute/U+20DD enclosing) TERSISIP pun sama — cid bot/
# operator sah polos ASCII, combining hanya bisa menyamarkan cid
# lain (operator<U+0301>-1, tagged sendiri + combining) jadi
# terlihat sama dengan cid polosnya. Sebelumnya Mn/Me hanya
# dibuang cid_normalized, jadi combining-only + near-miss mf1:
# tertangkap tapi tersisip di cid bukan-mf1 lolos semua jalur.
# Daftar eksplisit menutup yang kategorinya bukan Cf/Cc tapi render
# kosong: combining grapheme joiner U+034F, Khmer inherent U+17B4/5,
# variation selector U+FE00-FE0F + U+E0100-E01EF, Hangul filler
# U+115F/U+1160/U+3164/U+FFA0, braille blank U+2800, tag
# U+E0001/U+E0020-E007F, special U+FFF0-FFF8. Regex whitespace/
# zero-width lama meloloskan U+2060 dkk ke bind kedua.
_CID_INVISIBLE_EXTRA = frozenset(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D,
     0x180F, 0x2800, 0x3164, 0xFFA0, 0xE0001]
    + list(range(0xFE00, 0xFE10)) + list(range(0xFFF0, 0xFFF9))
    + list(range(0xE0020, 0xE0080)) + list(range(0xE0100, 0xE01F0)))
_CID_INVISIBLE_CATEGORIES = frozenset(
    {"Cc", "Cf", "Zl", "Zp", "Zs", "Cn", "Co", "Cs", "Mn", "Me"})


def cid_invisible_codepoints(cid: object) -> list[str]:
    """Codepoint invisible/format/control/whitespace/combining
    Mn-Me di cid, urut kemunculan unik. Cid sah polos = []."""
    if not isinstance(cid, str):
        return []
    found: list[str] = []
    for ch in cid:
        if (unicodedata.category(ch) in _CID_INVISIBLE_CATEGORIES
                or ord(ch) in _CID_INVISIBLE_EXTRA
                or ch.isspace()) and f"U+{ord(ch):04X}" not in found:
            found.append(f"U+{ord(ch):04X}")
    return found


def cid_normalized(cid: object) -> str:
    """Normalisasi deteksi near-miss bind: NFKD (fullwidth mf1:
    ikut terbaca), buang invisible/format/control/whitespace DAN
    combining mark (Mn/Me, mis. m+U+0301f1:), casefold. Hanya untuk
    deteksi — cid asli tidak pernah ditulis ulang/dikirim."""
    if not isinstance(cid, str):
        return ""
    text = unicodedata.normalize("NFKD", cid)
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in
        _CID_INVISIBLE_CATEGORIES
        and ord(ch) not in _CID_INVISIBLE_EXTRA
        and not ch.isspace()).casefold()


def cid_is_bind_near_miss(cid: object) -> bool:
    """True bila cid ternormalisasi berawalan mf1: (bind persis,
    kapital/spasi, atau disisipi invisible/format/control)."""
    return cid_normalized(cid).startswith("mf1:")


# Payload bind TERVERIFIKASI kit resmi current 28 Des 2026:
# GET make.fun/api/competitions/predicted-perps-week-01/kit
# bundle_sha256 e28e9e41d05f76fc0e5a3fa76d2ead9b7ba183b988f1780cdb2e1ebe7c6ffe3f;
# starter/python/bind.py sha256 manifest == file tarball
# 078387d5e10b74af528e962769352fbfd2972ff2f174aae61f9d6c6314db8814,
# starter/node/bind.mjs 50906298c2106d946499dec1a67f529be6ee4d5c2ecfea09d2bb10a7b607955e.
# Default kit: BTC-USD crypto buy limit qty 0.0001 @ $1 gtc resting.
KIT_BUNDLE_SHA256 = \
    "e28e9e41d05f76fc0e5a3fa76d2ead9b7ba183b988f1780cdb2e1ebe7c6ffe3f"
KIT_BIND_PY_SHA256 = \
    "078387d5e10b74af528e962769352fbfd2972ff2f174aae61f9d6c6314db8814"
_BIND_ORDER_EXACT = {
    "symbol": "BTC-USD", "asset_class": "crypto", "side": "buy",
    "type": "limit", "time_in_force": "gtc", "qty": "0.0001",
    "limit_price": "1",
}
# partially_filled/partial BUKAN resting bersih: bind sudah fill
# sebagian = out_of_class fill, purity rusak, STOP.
_BIND_RECEIPT_STATUS_OK = {"accepted", "open", "pending", "new",
                           "working"}


# Metadata order ack/orders venue bentuk asli sibling (ack bind
# synthetic): TEPAT 9 field di luar echo payload+status+filled_qty.
# Whitelist + validasi nilai; alias quantity/filled_quantity, notional,
# leverage, dan field asing lain tetap ditolak di semua jalur.
ORDER_METADATA_FIELDS = {
    "accepted_at", "agent_id", "event_seq", "extended_hours", "fees",
    "id", "order_class", "seq", "updated_at"}
_AGENT_ID_RE = re.compile(r"^agt_[a-z0-9]{26}$")
_ORDER_ID_RE = re.compile(r"^ord_[a-z0-9]{26}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID_RE = re.compile(r"^receipt-[0-9a-f]{12}$")
_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")

# Receipt signed venue: TEPAT 12 field. Receipt BUKAN echo order —
# menuntut echo order di receipt = deadlock bind (receipt asli selalu
# ditolak, order sudah mendarat, tidak pernah tercatat).
RECEIPT_FIELDS = {
    "agent_id", "body_hash", "client_order_id", "commitment",
    "event_seq", "key_id", "log_origin", "order_id", "seq",
    "server_time", "signature", "version"}


def _iso_tz_ok(raw: object) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _pos_int(raw: object) -> bool:
    return isinstance(raw, int) and not isinstance(raw, bool) and raw > 0


def _decimal_or_none(raw: object) -> Decimal | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def order_metadata_problems(order: dict, *, fees_zero: bool) -> list[str]:
    """Nilai metadata ack/orders yang HADIR wajib bentuk asli:
    fees Decimal >=0 (bind/resting wajib 0), extended_hours persis
    False, order_class persis "simple", id/agent_id pola venue,
    seq/event_seq int >0, accepted_at/updated_at ISO ber-tz.
    Kehadiran 9 field hanya diwajibkan di ack bind (bind_ack_problems);
    baris orders venue bentuk list-nya tidak memaksa kehadiran, tapi
    nilai yang hadir tidak boleh asing."""
    problems = []
    if "fees" in order:
        fees = _decimal_or_none(order.get("fees"))
        if fees is None or fees < 0 or (fees_zero and fees != 0):
            problems.append(
                f"fees metadata {order.get('fees')!r} "
                + ("!= 0" if fees_zero else "negatif/tidak terbaca"))
    if "extended_hours" in order and order.get("extended_hours") is not False:
        problems.append(
            f"extended_hours metadata {order.get('extended_hours')!r} "
            "!= False")
    if "order_class" in order and order.get("order_class") != "simple":
        problems.append(
            f"order_class metadata {order.get('order_class')!r} "
            "!= 'simple'")
    if "id" in order and not (isinstance(order.get("id"), str)
                              and _ORDER_ID_RE.fullmatch(order["id"])):
        problems.append(f"id metadata {order.get('id')!r} bukan ord_ venue")
    if "agent_id" in order and not (
            isinstance(order.get("agent_id"), str)
            and _AGENT_ID_RE.fullmatch(order["agent_id"])):
        problems.append(
            f"agent_id metadata {order.get('agent_id')!r} bukan agt_ venue")
    for key in ("seq", "event_seq"):
        if key in order and not _pos_int(order.get(key)):
            problems.append(f"{key} metadata {order.get(key)!r} bukan int >0")
    for key in ("accepted_at", "updated_at"):
        if key in order and not _iso_tz_ok(order.get(key)):
            problems.append(f"{key} metadata {order.get(key)!r} bukan ISO tz")
    return problems


def receipt_problems(receipt: object, cid: str,
                     expected_agent_id: str | None = None) -> list[str]:
    """Receipt signed wajib TEPAT 12 field whitelist + nilai terbukti:
    version 1, log_origin predicted.gg/log, key_id receipt-<12hex>,
    agent_id agt_/order_id ord_, cid == nonce order, seq/event_seq
    int >0, server_time ISO tz, body_hash/commitment sha256 hex,
    signature base64/base64url decode persis 64 byte (Ed25519).
    Sisa risiko jujur: signature + body_hash kanonis TIDAK diverifikasi
    offline (kunci /v1/log/keys di luar gerbang lokal); receipt
    well-formed palsu lolos gerbang ini, verifikasi make.fun menangkap.
    Bukti venue tetap reconcile orders bind saat preflight."""
    if not isinstance(receipt, dict) or not receipt:
        return ["receipt bind kosong/bukan objek"]
    problems = []
    if set(receipt) != RECEIPT_FIELDS:
        problems.append(
            "receipt wajib persis 12 field signed; hilang="
            f"{sorted(RECEIPT_FIELDS - set(receipt))} asing="
            f"{sorted(map(str, set(receipt) - RECEIPT_FIELDS))}")
    if receipt.get("client_order_id") != cid:
        problems.append(
            f"receipt.client_order_id {receipt.get('client_order_id')!r} "
            f"!= nonce {cid!r}")
    if receipt.get("version") != 1 or isinstance(
            receipt.get("version"), bool):
        problems.append(f"receipt.version {receipt.get('version')!r} != 1")
    if receipt.get("log_origin") != "predicted.gg/log":
        problems.append(
            f"receipt.log_origin {receipt.get('log_origin')!r} "
            "!= 'predicted.gg/log'")
    if not (isinstance(receipt.get("key_id"), str)
            and _KEY_ID_RE.fullmatch(receipt["key_id"])):
        problems.append(f"receipt.key_id {receipt.get('key_id')!r} asing")
    if not (isinstance(receipt.get("agent_id"), str)
            and _AGENT_ID_RE.fullmatch(receipt["agent_id"])):
        problems.append(
            f"receipt.agent_id {receipt.get('agent_id')!r} bukan agt_ venue")
    elif expected_agent_id is not None \
            and receipt["agent_id"] != expected_agent_id:
        problems.append("receipt.agent_id != agent bind ini")
    if not (isinstance(receipt.get("order_id"), str)
            and _ORDER_ID_RE.fullmatch(receipt["order_id"])):
        problems.append(
            f"receipt.order_id {receipt.get('order_id')!r} bukan ord_ venue")
    for key in ("seq", "event_seq"):
        if not _pos_int(receipt.get(key)):
            problems.append(f"receipt.{key} {receipt.get(key)!r} bukan int >0")
    if not _iso_tz_ok(receipt.get("server_time")):
        problems.append(
            f"receipt.server_time {receipt.get('server_time')!r} "
            "bukan ISO tz")
    for key in ("body_hash", "commitment"):
        if not (isinstance(receipt.get(key), str)
                and _HEX64_RE.fullmatch(receipt[key])):
            problems.append(f"receipt.{key} bukan sha256 hex")
    sig = receipt.get("signature")
    sig_ok = False
    if isinstance(sig, str) and sig and _SIGNATURE_RE.fullmatch(sig) \
            and len(sig) % 4 != 1 \
            and ("=" not in sig or len(sig) % 4 == 0):
        try:
            sig_ok = len(base64.b64decode(
                sig + "=" * (-len(sig) % 4), altchars=b"-_",
                validate=True)) == 64
        except Exception:
            sig_ok = False
    if not sig_ok:
        problems.append("receipt.signature bukan base64 64 byte")
    return problems


_BIND_VENUE_FIELDS = set(_BIND_ORDER_EXACT) | {
    "client_order_id", "status", "filled_qty"} | ORDER_METADATA_FIELDS


def bind_venue_problems(order: object, cid: str,
                        allowed_statuses: set | None = None,
                        expected_agent_id: str | None = None) -> list[str]:
    """Isi order bind di venue wajib persis payload bind yang dirancang:
    SEMUA field echo digemakan (field hilang = tidak terbukti),
    qty/limit_price exact Decimal, filled_qty WAJIB ADA dan 0 (alias
    filled_quantity ditolak), metadata ack 9 field whitelist dengan
    nilai fees 0/extended_hours False/order_class simple, field asing
    apa pun (notional/leverage/alias) ditolak, status resting
    (allowed_statuses hanya untuk vonis echo status lain). Dipakai
    ack bind, preflight orders venue, klasifikasi non-terminal —
    cid+status saja TIDAK cukup. Receipt signed divalidasi terpisah
    (receipt_problems), bukan lewat fungsi ini."""
    if not isinstance(order, dict):
        return ["order bind venue bukan objek"]
    problems = []
    extra = set(order) - _BIND_VENUE_FIELDS
    if extra:
        problems.append(
            "field asing/alias bind venue ditolak: "
            + ", ".join(sorted(map(str, extra))))
    problems.extend(order_metadata_problems(order, fees_zero=True))
    if expected_agent_id is not None \
            and order.get("agent_id") != expected_agent_id:
        # Hilang pun beda: bind resting tanpa agent_id bukan bukti
        # milik agent receipt (ronde8, sama ack/pending echo).
        problems.append(
            f"agent_id bind venue {order.get('agent_id')!r} != "
            "agent receipt (hilang/key/order agent lain)")
    if order.get("client_order_id") != cid:
        problems.append(
            f"client_order_id bind venue {order.get('client_order_id')!r} "
            f"!= {cid!r}")
    for key, expected in _BIND_ORDER_EXACT.items():
        if key not in order or order.get(key) is None:
            problems.append(f"field bind venue {key} hilang")
            continue
        raw = order.get(key)
        if key in ("qty", "limit_price"):
            value = _decimal_or_none(raw)
            if value is None or value != Decimal(expected):
                problems.append(f"{key} bind venue {raw!r} != {expected!r}")
        elif str(raw) != expected:
            problems.append(f"{key} bind venue {raw!r} != {expected!r}")
    if "filled_qty" not in order or order.get("filled_qty") is None:
        problems.append(
            "filled_qty bind venue hilang: STOP (fill tidak terbukti 0, "
            "alias filled_quantity tidak diterima)")
    else:
        filled = _decimal_or_none(order.get("filled_qty"))
        if filled is None or filled != 0:
            problems.append(
                f"bind venue filled_qty={order.get('filled_qty')!r} != 0 "
                "(sudah fill sebagian/tidak terbaca)")
    status = str(order.get("status", "") or "").strip().lower()
    allowed = _BIND_RECEIPT_STATUS_OK if allowed_statuses is None \
        else allowed_statuses
    if status not in allowed:
        problems.append(
            f"status bind venue {status!r} bukan "
            f"{'resting' if allowed_statuses is None else sorted(allowed)}")
    return problems


def bind_ack_problems(ack: object, payload: dict,
                      expected_agent_id: str | None = None) -> list[str]:
    """Ack bind bentuk asli: TEPAT {order, receipt}. Receipt HANYA
    dari ack.receipt (signed 12 field) — ack.order/bentuk langsung
    BUKAN receipt. Order ack wajib echo payload persis + metadata
    9 field HADIR semua + nilai fees0/extended_hours False/
    order_class simple. Silang receipt<->order: agent_id, order_id
    == order.id, seq, event_seq wajib sama; receipt bagus tidak
    menutupi order ack beda dan sebaliknya."""
    if not isinstance(ack, dict):
        return ["ack bind bukan objek"]
    problems = []
    if set(ack) != {"order", "receipt"}:
        problems.append(
            "ack bind wajib persis {order, receipt}; dapat "
            f"{sorted(map(str, ack))}")
    order, receipt = ack.get("order"), ack.get("receipt")
    cid = payload.get("client_order_id", "")
    if not isinstance(order, dict):
        problems.append("ack.order bukan objek")
        order = {}
    else:
        problems.extend(bind_venue_problems(order, cid))
        missing_meta = ORDER_METADATA_FIELDS - set(order)
        if missing_meta:
            problems.append(
                "ack.order metadata 9 field hilang: "
                + ", ".join(sorted(missing_meta)))
    problems.extend(receipt_problems(receipt, cid, expected_agent_id))
    if isinstance(receipt, dict) and order:
        if receipt.get("agent_id") != order.get("agent_id"):
            problems.append("receipt.agent_id != ack.order.agent_id")
        if receipt.get("order_id") != order.get("id"):
            problems.append("receipt.order_id != ack.order.id")
        for key in ("seq", "event_seq"):
            if receipt.get(key) != order.get(key):
                problems.append(f"receipt.{key} != ack.order.{key}")
    return problems


def validate_bind_record(data: object,
                         expected_agent_id: str | None = None) -> None:
    """Record bind wajib konsisten penuh, bukan receipt palsu {"id":"x"}.

    Order lokal wajib persis payload bind (tanpa field asing); receipt
    wajib signed 12 field whitelist + nilai terbukti + cid == nonce
    order (receipt_problems). Receipt bentuk echo order (kontrak lama
    yang bikin deadlock) ditolak: itu bukan receipt venue.
    """
    if not isinstance(data, dict):
        raise ConfigError("PREDICTED.json bukan objek; live ditolak")
    extra_top = set(data) - {"handle", "order", "receipt"}
    if extra_top:
        raise ConfigError(
            "record bind field asing "
            f"{sorted(map(str, extra_top))}; live ditolak")
    if "PLACEHOLDER" in json.dumps(data):
        raise ConfigError(
            "PREDICTED.json masih placeholder BELUM BIND; live ditolak")
    if data.get("handle") != HANDLE:
        raise ConfigError("handle PREDICTED.json != handle bot")
    order = data.get("order")
    if not isinstance(order, dict):
        raise ConfigError("order bind PREDICTED.json hilang; live ditolak")
    cid = order.get("client_order_id")
    if not isinstance(cid, str) or not _BIND_NONCE.fullmatch(cid):
        raise ConfigError(f"nonce bind tidak valid: {cid!r}; live ditolak")
    extra = set(order) - set(_BIND_ORDER_EXACT) - {"client_order_id"}
    if extra:
        raise ConfigError(
            f"order bind field asing {sorted(map(str, extra))}; live ditolak")
    for key, expected in _BIND_ORDER_EXACT.items():
        if str(order.get(key)) != expected:
            raise ConfigError(
                f"order bind {key}={order.get(key)!r} != {expected!r}; "
                "live ditolak")
    receipt = data.get("receipt")
    if not isinstance(receipt, dict) or not receipt:
        raise ConfigError("receipt bind kosong; live ditolak (belum bind)")
    problems = receipt_problems(receipt, cid, expected_agent_id)
    if problems:
        raise ConfigError(
            "receipt bind signed tidak terbukti: "
            + "; ".join(problems) + "; live ditolak")


def check_predicted_bound(repo_root: Path) -> None:
    """Live trading wajib bind asli terikat order; placeholder = STOP."""
    validate_bind_record(_predicted_data(repo_root))


def bound_agent_id(repo_root: Path) -> str:
    """agent_id dari receipt bind valid; record tidak bound = ConfigError.
    Ini satu-satunya sumber identitas trading live."""
    data = _predicted_data(repo_root)
    validate_bind_record(data)
    return data["receipt"]["agent_id"]


def bound_bind_cid(repo_root: Path) -> str:
    """client_order_id bind dari receipt valid (== order.client_order_id,
    divalidasi validate_bind_record). Satu-satunya bind resting yang
    boleh dikecualikan engine/preflight; mf1: lain = bind kedua."""
    data = _predicted_data(repo_root)
    validate_bind_record(data)
    return data["receipt"]["client_order_id"]


def account_identity_problems(account: object,
                              expected_agent_id: str | None) -> list[str]:
    """Account venue wajib milik agent receipt: agent_id persis
    expected (hilang/asing = key agent lain/tak terbukti), handle
    bila hadir wajib HANDLE. expected None (pra-bind preflight):
    agent_id/handle yang hadir tetap wajib bentuk/handle sah."""
    if not isinstance(account, dict) or not account:
        return ["account venue bentuk asing: identitas tak terbukti"]
    problems = []
    agent = account.get("agent_id")
    if expected_agent_id is not None:
        if agent != expected_agent_id:
            problems.append(
                f"account.agent_id {agent!r} != agent receipt "
                f"{expected_agent_id!r} (key agent lain/hilang)")
    elif "agent_id" in account and not (
            isinstance(agent, str) and _AGENT_ID_RE.fullmatch(agent)):
        problems.append(f"account.agent_id {agent!r} bukan agt_ venue")
    if "handle" in account and account.get("handle") != HANDLE:
        problems.append(
            f"account.handle {account.get('handle')!r} != {HANDLE!r} "
            "(identitas agent lain)")
    return problems


def _check_worktree_clean(repo_root: Path) -> None:
    """Kode yang jalan wajib persis commit final yang ditag mf1.<commit8>.
    Worktree kotor (di luar .gitignore state/KILL/FLATTEN) = STOP."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain"],
            capture_output=True, text=True, timeout=15)
    except Exception as exc:
        raise ConfigError(f"cek worktree gagal: {exc}") from exc
    if proc.returncode != 0:
        raise ConfigError("git status gagal; binding commit8 tidak terbukti")
    dirty = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if dirty:
        raise ConfigError(
            f"worktree kotor {len(dirty)} file (kode != commit final): "
            + ", ".join(ln[3:] for ln in dirty[:5]))


def load_config(repo_root: Path | None = None,
                allow_unbound: bool = False) -> Config:
    """allow_unbound=True HANYA untuk preflight read-only + bind itu
    sendiri (keduanya sebelum receipt ada). Trading live default
    menolak placeholder/receipt kosong + worktree kotor."""
    for name in os.environ:
        if name.startswith("BOT_") and _KEY_ENV.search(name) \
                and os.environ[name]:
            raise ConfigError(f"env key dilarang: {name} (key hanya di vault)")
    root = (repo_root or Path(__file__).resolve().parent.parent).resolve()
    live = _bool_env("BOT_LIVE", False)
    commit8 = os.environ.get("BOT_COMMIT8", "")
    handle = os.environ.get("BOT_AGENT_HANDLE", HANDLE)
    if handle != HANDLE:
        raise ConfigError(f"handle {handle!r} != {HANDLE!r} (kontaminasi race)")
    if live:
        if not _COMMIT8.fullmatch(commit8):
            raise ConfigError("live wajib BOT_COMMIT8 8 hex commit final")
        if commit8 != head_commit8(root):
            raise ConfigError("BOT_COMMIT8 != HEAD repo (commit belum beku?)")
        if predicted_handle(root) != HANDLE:
            raise ConfigError("handle PREDICTED.json != handle bot")
        if not allow_unbound:
            check_predicted_bound(root)
            _check_worktree_clean(root)
    elif commit8 and not _COMMIT8.fullmatch(commit8):
        raise ConfigError("BOT_COMMIT8 format salah")
    agent_id = None
    if live and not allow_unbound:
        agent_id = bound_agent_id(root)
    elif live:
        # Preflight/bind pra-receipt: bound valid -> identitas receipt
        # ikut terikat; placeholder -> None (bind yang membuatnya).
        try:
            agent_id = bound_agent_id(root)
        except ConfigError:
            agent_id = None
    helper = Path(os.environ.get(
        "BOT_HELPER",
        str(Path.home() / "workspace/custom-connectors/"
            "custom.predicted-gg-perps/bin/predicted.py")))
    # Dry-run TIDAK PERNAH berbagi file state dengan live (pending/intent/
    # fills simulasi mengontaminasi live). Stamp mode di state (state.py)
    # adalah lapis kedua bila BOT_STATE_FILE dipaksa sama.
    default_state = root / ("state.json" if live else "state.dry.json")
    return Config(
        live=live, commit8=commit8 or "00000000", handle=handle,
        repo_root=root,
        state_file=Path(os.environ.get("BOT_STATE_FILE", default_state)),
        kill_file=Path(os.environ.get("BOT_KILL_FILE", root / "KILL")),
        lock_file=Path(os.environ.get("BOT_LOCK_FILE", root / "bot.lock")),
        helper=helper,
        python=os.environ.get("BOT_PYTHON", "python3"),
        agent_id=agent_id,
    )


def caps(equity: float) -> tuple[float, float]:
    """(gross_cap_usd, per_symbol_cap_usd) dari equity venue terbaca."""
    equity = _finite("equity", equity)
    if equity <= 0:
        raise ConfigError("equity <= 0")
    gross = min(equity * GROSS_CAP_FRAC, ABS_CAP_USD)
    per = min(equity * PER_SYMBOL_CAP_FRAC, ABS_CAP_USD / 2)
    return gross, per
