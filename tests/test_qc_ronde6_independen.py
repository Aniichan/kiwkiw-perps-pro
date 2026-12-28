"""QC hostile independen ronde6 (bukan builder). Mock, nol jaringan/order.

Vonis awal: STOP, 2 akar P0.
P0-1 Identitas trading tidak terikat receipt: engine/preflight hanya
     baca equity account venue; agent_id asing/hilang/handle asing
     tetap kirim 2 open. Bind pra-kirim ronde6 tidak menutup jalur
     trading bila key vault tertukar sesudah bind.
P0-2 Fill tagged identitas tak lengkap: agent_id asing, field asing
     (limit_price/leverage/notional di market), metadata asing
     (fees negatif/order_class margin/extended_hours True) tetap
     terhitung fills=1 tanpa halt + entry jalan.
P1   Existing bind near-miss (" mf1:"/"MF1:") tidak terdeteksi,
     bind kedua terkirim.
P2   Dry-run bind identitas sampah rc=0 + payload nonce sampah
     tercetak seolah sah (nol order, tapi menyesatkan operator).
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import HANDLE
from bot.state import load_state
from scripts.bind import bind_live
from tests.test_hostile_qc import COMMIT8, OPEN_T, Base
from tests.test_qc_ronde2 import BIND_ORDER, SYNTH_AGENT_ID, bind_ack
from tests.test_qc_ronde4 import venue_order

ACC = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
REPO = Path(__file__).resolve().parent.parent


class TestTradingIdentity(Base):
    def test_account_agent_asing_hilang_handle_asing_nol_open(self):
        for account in (
                {"agent_id": "agt_" + "z9" * 13, "equity": "100000"},
                {"equity": "100000"},
                {"agent_id": "agt_" + "a1" * 13, "equity": "100000",
                 "handle": "agent-lain"}):
            self.setUp()
            self.transport.account = lambda a=account: dict(a)
            self.engine.tick(OPEN_T)
            self.assertEqual(self.transport.sent, [], account)


class TestForeignFillIdentity(Base):
    def test_fill_field_metadata_agent_asing_tidak_terhitung_halt(self):
        for over in ({"agent_id": "agt_" + "z9" * 13},
                     {"limit_price": "1"},
                     {"leverage": "20"},
                     {"notional": "90"},
                     {"fees": "-5"},
                     {"order_class": "margin"},
                     {"extended_hours": True}):
            self.setUp()
            order = venue_order(cid=f"mf1.{COMMIT8}.1", status="filled",
                                filled_qty="0.001")
            order.update(over)
            self.transport.orders_list = [order]
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertEqual(state["fills"], 0, over)
            self.assertTrue(state["halted"], over)
            self.assertEqual(self.transport.sent, [], over)


class TestBindNearMiss(unittest.TestCase):
    def test_existing_bind_near_miss_stop_nol_order_kedua(self):
        for cid in (" mf1:" + "a" * 40, "MF1:" + "a" * 40,
                    "\tmf1:" + "a" * 40):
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


class TestBindDryRunIdentity(unittest.TestCase):
    def test_dry_run_identitas_sampah_rc_bukan_nol(self):
        proc = subprocess.run(
            [sys.executable, str(REPO / "scripts" / "bind.py"),
             "--makefun-account-id", "sampah",
             "--agent-id", "sampah"],
            capture_output=True, text=True, timeout=30)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)


if __name__ == "__main__":
    unittest.main()
