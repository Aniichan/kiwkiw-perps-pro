#!/usr/bin/env python3
"""Bind nonce predicted-perps-week-01. Dry-run default, nol order.

Nonce: mf1: + 40 char pertama base32 RFC4648 lowercase unpadded dari
sha256("makefun predicted bind v1\\n<slug>\\n<makefunAccountId>\\n<agentId>").

Payload kit resmi current TERVERIFIKASI 28 Des 2026 (ronde6):
kit.json bundle_sha256
e28e9e41d05f76fc0e5a3fa76d2ead9b7ba183b988f1780cdb2e1ebe7c6ffe3f,
starter/python/bind.py sha256 manifest == file tarball
078387d5e10b74af528e962769352fbfd2972ff2f174aae61f9d6c6314db8814
(node/bind.mjs 50906298...955e, default sama). Default kit:
BTC-USD crypto limit buy qty 0.0001 @ $1 GTC resting, tidak fill,
jangan cancel — persis payload di bawah. Kit berubah sesudah
tanggal itu = verifikasi ulang hash+payload sebelum bind live.

Identitas pra-kirim (ronde6): format account UUID + agent agt_
divalidasi, handle cfg/PREDICTED wajib HANDLE, dan SEBELUM journal/
POST account venue (openapi Account.agent_id) wajib == --agent-id
+ equity finite >0. Key agent lain / identitas tak terbukti =
STOP nol order, nol journal (retry sesudah betulkan identitas).

Keselamatan receipt (akar deadlock ronde5): receipt signed venue
hanya ada di ack pertama (ack.receipt, 12 field) dan tidak bisa
direkonstruksi dari daftar orders. Karena itu:
- journal bind-journal.json ditulis+fsync SEBELUM POST;
- raw ack ditulis ke journal+fsync SEGERA sesudah place_order
  kembali, SEBELUM validasi apa pun;
- receipt HANYA diambil dari ack.receipt (ack.order/bentuk langsung
  bukan receipt), order ack wajib echo payload + metadata 9 field
  nilai fees0/extended_hours False/order_class simple;
- existing mf1: di venue tanpa receipt di tangan = STOP, nol order
  kedua (termasuk rejected: receipt tidak bisa dibuat ulang);
  near-miss mf1: sesudah normalisasi NFKD + buang SEMUA invisible/
  format/control/whitespace Unicode (U+2060 dkk, ronde9), dan cid
  apa pun yang mengandung karakter itu, juga STOP;
- rerun hanya recovery dari raw ack journal (nol panggilan venue
  untuk order), journal tanpa raw ack/rusak/identitas beda = STOP
  manual. Satu POST maksimum seumur journal.
Live hanya lewat helper vault.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

SLUG = "predicted-perps-week-01"
HANDLE = "kiwkiw-perps-pro"


def bind_nonce(account_id: str, agent_id: str, slug: str = SLUG) -> str:
    material = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode()).digest()
    nonce = "mf1:" + base64.b32encode(digest[:25]).decode().rstrip("=").lower()
    assert re.fullmatch(r"mf1:[a-z2-7]{40}", nonce), nonce
    return nonce


def bind_payload(account_id: str, agent_id: str) -> dict:
    return {
        "client_order_id": bind_nonce(account_id, agent_id),
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "time_in_force": "gtc",
        "qty": "0.0001",
        "limit_price": "1",
    }


def _write_json_fsync(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=1) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _journal_path(cfg) -> Path:
    state_file = getattr(cfg, "state_file", None)
    base = Path(state_file).parent if state_file else cfg.repo_root
    return base / "bind-journal.json"


def _record_from_ack(payload: dict, ack, agent_id: str) -> dict:
    """Record PREDICTED.json kanonis dari ack, atau ConfigError.
    Jalur segar dan recovery journal memakai vonis identik."""
    from bot.config import ConfigError, bind_ack_problems, \
        validate_bind_record
    problems = bind_ack_problems(ack, payload, agent_id)
    if problems:
        raise ConfigError("; ".join(problems))
    record = {"handle": HANDLE, "order": payload,
              "receipt": ack["receipt"]}
    validate_bind_record(record, expected_agent_id=agent_id)
    return record


def _recover_from_journal(cfg, journal_path: Path, payload: dict,
                          agent_id: str) -> int:
    """Rerun sesudah journal ada: nol order baru. Raw ack valid ->
    PREDICTED.json dari journal. Selain itu STOP manual (rc 5)."""
    from bot.config import ConfigError, validate_bind_record
    predicted_path = cfg.repo_root / "PREDICTED.json"
    try:
        current = json.loads(predicted_path.read_text())
    except Exception:
        current = None
    if isinstance(current, dict) and current.get("order") == payload:
        try:
            validate_bind_record(current, expected_agent_id=agent_id)
            print("PREDICTED.json sudah bound persis payload ini; "
                  "nol bind ulang")
            return 0
        except ConfigError:
            pass  # vonis journal di bawah, jangan timpa diam-diam
    try:
        journal = json.loads(journal_path.read_text())
    except Exception as exc:
        print(f"STOP fail-closed: journal bind rusak ({exc}); bind "
              "tidak pernah diulang lewat script ini. Manual QC "
              "operator.", file=sys.stderr)
        return 5
    if not isinstance(journal, dict) \
            or journal.get("payload") != payload \
            or journal.get("handle") != HANDLE \
            or journal.get("agent_id") != agent_id:
        print("STOP fail-closed: identitas journal bind beda dari "
              "payload/account/agent run ini; jangan bind ulang, "
              "manual QC operator.", file=sys.stderr)
        return 5
    if "raw_ack" not in journal:
        print(f"STOP fail-closed: journal bind sudah ada {journal_path} "
              "tanpa raw ack; bind tidak pernah diulang lewat script "
              "ini (receipt ack pertama tidak bisa direkonstruksi). "
              "Manual QC operator.", file=sys.stderr)
        return 5
    try:
        record = _record_from_ack(payload, journal["raw_ack"], agent_id)
    except ConfigError as exc:
        print(f"STOP fail-closed: raw ack di journal tidak valid "
              f"({exc}); receipt terjaga di {journal_path} untuk "
              "manual QC operator, JANGAN bind ulang.", file=sys.stderr)
        return 5
    if predicted_path.exists() and isinstance(current, dict) \
            and current.get("receipt") \
            and "PLACEHOLDER" not in json.dumps(current) \
            and current != record:
        print("STOP PREDICTED.json non-placeholder beda dari raw ack "
              "journal; jangan timpa bukti apa pun, manual QC operator.",
              file=sys.stderr)
        return 5
    _write_json_fsync(predicted_path, record)
    journal["status"] = "bound_record_written"
    journal["recovered_from_raw_ack"] = True
    _write_json_fsync(journal_path, journal)
    print("PREDICTED.json dipulihkan dari raw ack journal; nol bind "
          "ulang. Verifikasi orders venue sebelum commit final")
    return 0


_ACCOUNT_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_AGENT_ID_RE = re.compile(r"^agt_[a-z0-9]{26}$")


def identity_problems(account_id: object, agent_id: object) -> list[str]:
    """Format identitas bind: makefun account UUID lowercase,
    agent agt_<26>. Salah ketik = nonce salah selamanya; tolak
    sebelum journal/order apa pun."""
    problems = []
    if not isinstance(account_id, str) \
            or not _ACCOUNT_ID_RE.fullmatch(account_id):
        problems.append(
            f"makefun account id {account_id!r} bukan UUID lowercase")
    if not isinstance(agent_id, str) \
            or not _AGENT_ID_RE.fullmatch(agent_id):
        problems.append(f"agent id {agent_id!r} bukan agt_<26>")
    return problems


def _venue_identity_problems(transport, agent_id: str) -> list[str]:
    """Pra-kirim: key di vault wajib milik agent ini. Account venue
    (openapi Account) agent_id wajib persis --agent-id + equity
    finite >0; handle bila hadir wajib HANDLE. Tanpa bukti ini
    order bisa mendarat di agent lain sebelum ack terdeteksi."""
    import math
    account_fn = getattr(transport, "account", None)
    if not callable(account_fn):
        return ["transport tanpa account(): identitas key tak terbukti"]
    try:
        account = account_fn()
    except Exception as exc:
        return [f"account venue error pra-kirim: {exc}"]
    if not isinstance(account, dict) or not account:
        return ["account venue bentuk asing pra-kirim"]
    problems = []
    if account.get("agent_id") != agent_id:
        problems.append(
            f"account.agent_id {account.get('agent_id')!r} != "
            f"--agent-id {agent_id!r} (key agent lain?)")
    if "handle" in account and account.get("handle") != HANDLE:
        problems.append(
            f"account.handle {account.get('handle')!r} != {HANDLE!r}")
    equity = account.get("equity")
    try:
        equity_ok = not isinstance(equity, bool) \
            and math.isfinite(float(equity)) and float(equity) > 0
    except (TypeError, ValueError):
        equity_ok = False
    if not equity_ok:
        problems.append(f"account.equity {equity!r} tidak terbukti >0")
    return problems


def bind_live(cfg, transport, account_id: str, agent_id: str) -> int:
    """Jalur live terpisah supaya bisa dites mock penuh. Nol retry
    otomatis: satu POST maksimum seumur journal."""
    from bot.config import ConfigError, validate_bind_record
    problems = identity_problems(account_id, agent_id)
    cfg_handle = getattr(cfg, "handle", HANDLE)
    if cfg_handle != HANDLE:
        problems.append(f"cfg.handle {cfg_handle!r} != {HANDLE!r}")
    if problems:
        print("STOP identitas bind tidak sah pra-kirim: "
              + "; ".join(problems) + "; nol order/journal",
              file=sys.stderr)
        return 2
    payload = bind_payload(account_id, agent_id)
    journal_path = _journal_path(cfg)
    if journal_path.exists():
        return _recover_from_journal(cfg, journal_path, payload, agent_id)
    # PREDICTED.json: placeholder boleh lanjut; bound substantif atau
    # bentuk asing non-placeholder = STOP, jangan timpa bukti apa pun.
    try:
        current = json.loads((cfg.repo_root / "PREDICTED.json").read_text())
    except Exception:
        current = None
    # Receipt kosong {} = belum bind (placeholder), bukan bukti yang
    # dilindungi; receipt terisi non-placeholder wajib valid persis.
    if isinstance(current, dict) and current.get("receipt") \
            and "PLACEHOLDER" not in json.dumps(current):
        try:
            validate_bind_record(current, expected_agent_id=agent_id)
            print("PREDICTED.json sudah bound; JANGAN bind ulang",
                  file=sys.stderr)
        except ConfigError as exc:
            print(f"STOP PREDICTED.json non-placeholder tidak sah ({exc}); "
                  "jangan timpa, manual QC", file=sys.stderr)
        return 3
    if isinstance(current, dict) and current.get("handle") != HANDLE:
        print(f"STOP PREDICTED.json handle {current.get('handle')!r} "
              f"!= {HANDLE!r} pra-kirim; nol order/journal",
              file=sys.stderr)
        return 2
    problems = _venue_identity_problems(transport, agent_id)
    if problems:
        print("STOP identitas venue tidak terbukti pra-kirim: "
              + "; ".join(problems) + "; nol order/journal",
              file=sys.stderr)
        return 2
    raw_orders = transport.orders()
    if not isinstance(raw_orders, list) or not all(
            isinstance(o, dict) for o in raw_orders):
        print("orders venue bentuk asing; JANGAN bind, operator periksa",
              file=sys.stderr)
        return 4
    # Near-miss bind dan cid hilang/bukan string/kosong sesudah
    # normalisasi = existing tak terbukti bersih: STOP, nol order
    # kedua. Normalisasi ronde9 (bot.config): NFKC + buang SEMUA
    # invisible/format/control/whitespace Unicode (kategori
    # Cc/Cf/Zl/Zp/Zs/Cn/Co/Cs + daftar render-kosong: U+2060 word joiner,
    # U+2061-2064, U+180E, U+00AD, U+061C, bidi, variation
    # selector, Hangul filler, braille blank, NUL/DEL/C1) dan
    # combining mark. Regex whitespace/zero-width lama meloloskan
    # U+2060mf1:... ke bind kedua. Cid apa pun yang MENGANDUNG
    # karakter itu (walau bukan mf1:, mis. operator<U+2060>-1)
    # juga STOP: existing tak terbukti bersih.
    from bot.config import (cid_invisible_codepoints,
                            cid_is_bind_near_miss, cid_normalized)
    existing = [o for o in raw_orders
                if not isinstance(o.get("client_order_id"), str)
                or cid_invisible_codepoints(o["client_order_id"])
                or not cid_normalized(o["client_order_id"])
                or cid_is_bind_near_miss(o["client_order_id"])]
    if existing:
        # Existing tanpa receipt = STOP nol order kedua, status apa
        # pun (accepted/rejected/filled/cancelled/asing/dobel/lain):
        # receipt signed hanya ada di ack pertama yang tidak di tangan.
        print("STOP sudah ada bind mf1: di venue tanpa receipt di "
              "tangan: "
              + ", ".join(str(o.get("client_order_id"))
                          for o in existing[:3])
              + "; JANGAN order kedua, manual QC operator",
              file=sys.stderr)
        return 3
    journal = {"payload": payload, "handle": HANDLE,
               "agent_id": agent_id, "status": "journaled_before_post",
               "created_at": datetime.now(timezone.utc).isoformat()}
    _write_json_fsync(journal_path, journal)
    try:
        ack = transport.place_order(payload)
    except Exception as exc:
        journal["status"] = "ambiguous_place_order_error"
        _write_json_fsync(journal_path, journal)
        print(f"STOP bind ambiguous/gagal: {exc}; journal ditandai, "
              "rerun MENOLAK bind ulang. Cek orders venue + manual QC, "
              "JANGAN order kedua.", file=sys.stderr)
        return 4
    # Raw ack ke journal + fsync SEGERA, sebelum validasi apa pun,
    # supaya receipt tidak hilang bila bentuk ack tak terduga/crash.
    try:
        raw_ack = json.loads(json.dumps(ack, default=str))
    except (TypeError, ValueError, RecursionError):
        raw_ack = {"unserializable_ack_repr": repr(ack)[:2000]}
    journal["raw_ack"] = raw_ack
    journal["ack_received_at"] = datetime.now(timezone.utc).isoformat()
    journal["status"] = "ack_received_unvalidated"
    journal_ok = True
    try:
        _write_json_fsync(journal_path, journal)
    except OSError as exc:
        journal_ok = False
        print(f"PERINGATAN raw ack gagal terjournal ({exc}); lanjut "
              "validasi demi menjaga receipt di PREDICTED.json",
              file=sys.stderr)
    try:
        record = _record_from_ack(payload, raw_ack, agent_id)
    except ConfigError as exc:
        journal["status"] = "ambiguous_ack_tidak_terbukti"
        if journal_ok:
            _write_json_fsync(journal_path, journal)
        else:
            print("raw ack (journal gagal, simpan manual): "
                  + json.dumps(raw_ack), file=sys.stderr)
        print(f"STOP ack bind tidak terbukti ({exc}); raw ack terjaga "
              "di journal, PREDICTED.json tidak ditulis, rerun menolak "
              "bind ulang. Manual QC operator.", file=sys.stderr)
        return 4
    _write_json_fsync(cfg.repo_root / "PREDICTED.json", record)
    journal["status"] = "bound_record_written"
    if journal_ok:
        _write_json_fsync(journal_path, journal)
    print(f"PREDICTED.json ditulis "
          f"{(cfg.repo_root / 'PREDICTED.json').stat().st_size}B; "
          "verifikasi orders venue sebelum commit final")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--makefun-account-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--live", action="store_true",
                        help="kirim via helper vault (satu kali, jangan cancel)")
    args = parser.parse_args()
    problems = identity_problems(args.makefun_account_id, args.agent_id)
    if problems:
        # Dry-run pun menolak identitas sampah: payload nonce sampah
        # tercetak seolah sah menyesatkan operator (nol order tapi
        # rc=0). Nol payload dicetak.
        print("STOP identitas bind tidak sah: " + "; ".join(problems)
              + "; nol payload/order", file=sys.stderr)
        return 2
    payload = bind_payload(args.makefun_account_id, args.agent_id)
    print(json.dumps(payload, indent=1))
    print("payload bind terverifikasi kit resmi current 28 Des 2026 "
          "(starter/python/bind.py sha256 078387d5...8814, bundle "
          "e28e9e41...ffe3f); kit berubah = verifikasi ulang.",
          file=sys.stderr)
    if not args.live:
        print("DRY-RUN: nol order terkirim")
        return 0
    from bot.config import load_config
    from bot.lock import FileLock
    from bot.venue import HelperTransport
    # Bind adalah langkah yang MEMBUAT receipt: allow_unbound khusus di sini.
    cfg = load_config(allow_unbound=True)
    if not cfg.live:
        print("live bind wajib BOT_LIVE=1", file=sys.stderr)
        return 2
    lock_file = getattr(cfg, "lock_file", None) \
        or cfg.repo_root / "bot.lock"
    with FileLock(lock_file):
        return bind_live(cfg, HelperTransport(cfg),
                         args.makefun_account_id, args.agent_id)


if __name__ == "__main__":
    raise SystemExit(main())
