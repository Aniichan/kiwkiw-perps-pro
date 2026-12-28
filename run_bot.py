#!/usr/bin/env python3
"""Runner probe perps. Dry-run default (nol helper, nol order).

Live: BOT_LIVE=1 BOT_COMMIT8=<HEAD8 final> BOT_AGENT_HANDLE=kiwkiw-perps-pro
python3 run_bot.py --live --once   (satu tick idempotent, aman cron 15 mnt)
Live trading menolak PREDICTED.json placeholder/receipt kosong dan
worktree kotor. Preflight read-only (sebelum bind boleh):
BOT_LIVE=1 BOT_COMMIT8=<HEAD8> python3 run_bot.py --preflight
exit != 0 bila instruments/account/positions/orders/window bermasalah.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bot.config import (SYMBOLS, ConfigError, load_config,
                        validate_bind_record)
from bot.engine import Engine
from bot.feed import HyperliquidFeed
from bot.venue import HelperTransport, preflight_all


class DryTransport:
    """Dry-run: nol jaringan/helper; equity simulasi, nol posisi/order."""

    def account(self):
        return {"equity": "100000", "cash": "100000"}

    def positions(self):
        return []

    def orders(self):
        return []

    def instruments(self):
        return [{"symbol": s, "instrument_type": "perp",
                 "asset_class": "crypto", "tradable": True,
                 "min_qty": "0.00001", "qty_increment": "0.00001",
                 "max_leverage": "20"} for s in SYMBOLS]

    def window(self):
        return {"pre_window_fills": 0, "out_of_class_fills": 0,
                "liquidations": 0, "window_fills": 0}

    def place_order(self, payload):
        return {"order": {**payload, "status": "accepted"}}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    try:
        # Preflight read-only boleh sebelum bind; trading tidak.
        cfg = load_config(allow_unbound=args.preflight)
    except ConfigError as exc:
        print(f"config ditolak: {exc}", file=sys.stderr)
        return 2
    if args.preflight:
        if not cfg.live:
            print("preflight butuh BOT_LIVE=1 (read-only venue)")
            return 2
        transport = HelperTransport(cfg)
        # Record bound wajib valid lokal + terbukti di orders venue;
        # placeholder (belum bind) preflight read-only tetap jalan.
        bind_cid = None
        try:
            record = json.loads(
                (cfg.repo_root / "PREDICTED.json").read_text())
            if "PLACEHOLDER" not in json.dumps(record):
                validate_bind_record(record)
                bind_cid = record["order"]["client_order_id"]
        except Exception as exc:
            print(f"preflight record bind TIDAK OK: {exc}",
                  file=sys.stderr)
            return 1
        # Exit 0 hanya bila instruments+equity+positions+orders+
        # purity window+feed semua terbukti bersih.
        report = preflight_all(
            transport, HyperliquidFeed(), bind_cid=bind_cid,
            expected_agent_id=getattr(cfg, "agent_id", None))
        print(json.dumps(report, indent=1, default=str))
        if not report["ok"]:
            print("preflight TIDAK OK: entry STOP: "
                  + "; ".join(report["problems"]), file=sys.stderr)
            return 1
        return 0
    if args.live != cfg.live:
        print("flag --live dan BOT_LIVE tidak cocok; tahan", file=sys.stderr)
        return 2
    transport = HelperTransport(cfg) if cfg.live else DryTransport()
    engine = Engine(cfg, transport, HyperliquidFeed())
    try:
        result = engine.tick()
    except Exception as exc:
        # Lapisan luar tidak boleh crash diam/traceback tanpa status:
        # flatten yang gagal harus terlihat + exit nonzero untuk cron.
        print(f"tick GAGAL lapisan luar: {exc}", file=sys.stderr)
        return 1
    for action in result.actions:
        print(action)
    if result.blocked:
        print(f"blocked: {result.blocked}")
    print("mode:", "LIVE" if cfg.live else "DRY-RUN (nol order venue)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
