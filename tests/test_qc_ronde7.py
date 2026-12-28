"""Regresi builder ronde7 atas QC independen ronde6. Mock, nol jaringan.

P0-1 identitas trading terikat receipt: account agent asing/hilang/
     handle asing = nol kiriman apa pun (open/retry/close/flatten/
     window-close); cfg tanpa agent / receipt beda/hilang = nol
     trading live; preflight expected_agent_id sama.
P0-2 fill tagged identitas tak lengkap (agent hilang/asing, fees
     hilang, field asing market, metadata asing, cid dobel agent
     beda) tidak terhitung pace + halt; fill lengkap terhitung.
P1   existing bind near-miss/cid rusak STOP nol order kedua.
P2   dry-run bind identitas sampah rc!=0 nol payload; sah rc=0.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import HANDLE, load_config
from bot.engine import Engine
from bot.state import load_state
from bot.venue import preflight_all
from scripts.bind import bind_live
from tests.test_hostile_qc import (BTC, CLOSE_T, COMMIT8, OPEN_T, Base,
                                   MockFeed, good_position,
                                   receipt_bind_row)
from tests.test_qc_ronde2 import (BIND_ORDER, BIND_RECEIPT,
                                   ORDER_METADATA, SYNTH_AGENT_ID,
                                   bind_ack)
from tests.test_qc_ronde4 import SeedBase, venue_order

ACC = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
FOREIGN = "agt_" + "z9" * 13
REPO = Path(__file__).resolve().parent.parent
BAD_ACCOUNTS = (
    {"agent_id": FOREIGN, "equity": "100000"},
    {"equity": "100000"},
    {"agent_id": SYNTH_AGENT_ID, "equity": "100000",
     "handle": "agent-lain"},
    {"agent_id": SYNTH_AGENT_ID, "equity": "100000", "handle": None},
    {"agent_id": None, "equity": "100000"},
)


class TestTradingIdentityAllSends(SeedBase):
    def test_account_asing_blokir_open_flatten_retry_close(self):
        for account in BAD_ACCOUNTS:
            # Open baru.
            self.setUp()
            self.transport.account = lambda a=account: dict(a)
            self.engine.tick(OPEN_T)
            self.assertEqual(self.transport.sent, [], account)
            # Flatten keselamatan pun tidak trading di agent lain.
            self.setUp()
            (self.root / "FLATTEN").write_text("1")
            self.transport.positions_list = [good_position()]
            self.transport.account = lambda a=account: dict(a)
            self.engine.tick(OPEN_T)
            self.assertEqual(self.transport.sent, [], account)
            # Retry close pending tidak terkirim ke agent lain.
            self.setUp()
            self.seed("close")
            self.transport.positions_list = [good_position()]
            self.transport.account = lambda a=account: dict(a)
            self.engine.tick(OPEN_T)
            self.assertEqual(self.transport.sent, [], account)

    def test_identitas_benar_flatten_jalan_kontrol(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)

    def test_account_error_flatten_tetap_jalan_entry_tahan(self):
        # Error baca != terbukti agent lain: arsitektur keselamatan
        # lama dipertahankan eksplisit.
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        self.transport.read_fail = {"account"}
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)
        self.setUp()
        self.transport.read_fail = {"account"}
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])

    def test_cfg_tanpa_agent_receipt_hilang_nol_trading(self):
        cfg = replace(self.cfg, agent_id=None)
        engine = Engine(cfg, self.transport, MockFeed())
        # Receipt di root tetap ada: expected dari receipt, account
        # mock cocok -> jalan. Hapus receipt -> nol trading.
        (self.root / "PREDICTED.json").unlink()
        engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def test_cfg_agent_beda_receipt_nol_trading(self):
        cfg = replace(self.cfg, agent_id=FOREIGN)
        self.transport.account = lambda: {
            "agent_id": FOREIGN, "equity": "100000"}
        Engine(cfg, self.transport, MockFeed()).tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def test_receipt_placeholder_live_nol_trading(self):
        (self.root / "PREDICTED.json").write_text(json.dumps(
            {"handle": HANDLE, "order": BIND_ORDER, "receipt": {}}))
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def test_load_config_agent_dari_receipt_nol_env(self):
        record = {"handle": HANDLE, "order": dict(BIND_ORDER),
                  "receipt": dict(BIND_RECEIPT)}
        (self.root / "PREDICTED.json").write_text(json.dumps(record))
        (self.root / ".git").mkdir(exist_ok=True)
        (self.root / ".git" / "HEAD").write_text(COMMIT8 + "0" * 32 + "\n")
        env = {"PATH": os.environ.get("PATH", ""),
               "HOME": str(Path.home()), "BOT_LIVE": "1",
               "BOT_COMMIT8": COMMIT8, "BOT_AGENT_HANDLE": HANDLE,
               "BOT_AGENT_ID": FOREIGN}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = load_config(self.root, allow_unbound=True)
        self.assertEqual(cfg.agent_id, SYNTH_AGENT_ID)

    def test_preflight_expected_agent_asing_hilang_handle(self):
        for account in BAD_ACCOUNTS:
            self.setUp()
            self.transport.account = lambda a=account: dict(a)
            report = preflight_all(
                self.transport, MockFeed(),
                expected_agent_id=SYNTH_AGENT_ID)
            self.assertFalse(report["ok"], account)
            self.assertTrue(any("identitas account" in p
                                for p in report["problems"]), account)
        self.setUp()
        self.transport.orders_list = []  # pra-bind venue kosong
        report = preflight_all(self.transport, MockFeed(),
                               expected_agent_id=SYNTH_AGENT_ID)
        self.assertTrue(report["ok"], report)


class TestFillIdentityComplete(Base):
    def _filled(self, n=1, **over):
        order = venue_order(cid=f"mf1.{COMMIT8}.{n}", status="filled",
                            filled_qty="0.001")
        order.update(over)
        return order

    def test_fill_tak_lengkap_asing_tidak_terhitung_halt(self):
        variants = [
            {"agent_id": FOREIGN}, {"limit_price": "1"},
            {"leverage": "20"}, {"notional": "90"},
            {"quantity": "0.001"}, {"filled_quantity": "0.001"},
            {"fees": "-5"}, {"fees": "sampah"},
            {"order_class": "margin"}, {"extended_hours": True},
            {"id": "ord_sampah"}, {"seq": 0}, {"event_seq": True},
            {"accepted_at": "kemarin"},
        ]
        for over in variants:
            self.setUp()
            self.transport.orders_list = [self._filled(**over)]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["fills"], 0, over)
            self.assertIn("identitas asing", state["halted"] or "", over)
            self.assertEqual(self.transport.sent, [], over)
        for drop in ("agent_id", "fees"):
            self.setUp()
            order = self._filled()
            del order[drop]
            self.transport.orders_list = [order]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["fills"], 0, drop)
            self.assertIn("tak lengkap", state["halted"] or "", drop)
            self.assertEqual(self.transport.sent, [], drop)

    def test_fill_lengkap_metadata9_terhitung_kontrol(self):
        order = self._filled()
        order.update(ORDER_METADATA)
        order["fees"] = "0.01"
        self.transport.orders_list = [receipt_bind_row(), order]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 1)
        self.assertFalse(state["halted"])

    def test_fill_cid_dobel_agent_beda_halt_tidak_menggelembung(self):
        self.transport.orders_list = [
            self._filled(1), self._filled(1, agent_id=FOREIGN)]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertTrue(state["halted"])
        self.assertLessEqual(state["fills"], 1)

    def test_ack_dan_pending_agent_asing_halt_pending_utuh(self):
        orig = self.transport.place_order

        def bad_ack(payload):
            ack = orig(payload)
            ack["order"]["agent_id"] = FOREIGN
            return ack
        self.transport.place_order = bad_ack
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("agent_id", state["halted"] or "")
        self.assertEqual(len(state["pending"]), 1)


class TestBindNearMissDanDryRun(unittest.TestCase):
    def test_existing_near_miss_cid_rusak_stop_nol_order(self):
        for cid in (" mf1:" + "a" * 40, "MF1:" + "a" * 40,
                    "\tmf1:" + "a" * 40, "mf1:" + "a" * 40 + " ",
                    "", None, 123, {"x": 1}):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                (root / "PREDICTED.json").write_text(json.dumps(
                    {"handle": HANDLE, "order": BIND_ORDER,
                     "receipt": {}}))
                placed = []

                class T:
                    def account(self):
                        return {"agent_id": SYNTH_AGENT_ID,
                                "equity": "100000"}

                    def orders(self):
                        return [{"client_order_id": cid,
                                 "status": "accepted"}]

                    def place_order(self, p):
                        placed.append(p)
                        return bind_ack(p)
                rc = bind_live(
                    SimpleNamespace(live=True, repo_root=root,
                                    handle=HANDLE),
                    T(), ACC, SYNTH_AGENT_ID)
                self.assertNotEqual(rc, 0, cid)
                self.assertEqual(placed, [], cid)
                self.assertFalse((root / "bind-journal.json").exists())

    def test_dry_run_sampah_rc_bukan_nol_nol_payload(self):
        proc = subprocess.run(
            [sys.executable, str(REPO / "scripts" / "bind.py"),
             "--makefun-account-id", "sampah", "--agent-id", "sampah"],
            check=False, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("mf1:", proc.stdout)

    def test_dry_run_sah_rc_nol(self):
        proc = subprocess.run(
            [sys.executable, str(REPO / "scripts" / "bind.py"),
             "--makefun-account-id", ACC,
             "--agent-id", SYNTH_AGENT_ID],
            check=False, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DRY-RUN", proc.stdout)


if __name__ == "__main__":
    unittest.main()
