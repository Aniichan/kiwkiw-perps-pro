"""Regresi QC independen ronde3 (15 celah, 3 P0). Mock, nol jaringan.

P0-1 retry close flip short, P0-2 retry open tembus cap/jadwal/purity,
P0-3 bind isi venue belum terikat persis. Plus celah turunan: intent
done/konflik, reconcile/ack echo, close antar-jendela, feed crossed.
"""
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.config import ConfigError, validate_bind_record
from bot.engine import Engine
from bot.feed import Quote
from bot.state import default_state, load_state, save_state
from bot.venue import preflight_all
from tests.test_hostile_qc import (BTC, COMMIT8, ETH, MAKEUP_T, OPEN_T,
                                   MockFeed, MockTransport, good_instruments,
                                   good_position, make_cfg)
from tests.test_qc_ronde2 import (BIND_ORDER, BIND_RECEIPT,
                                   SYNTH_AGENT_ID, bind_ack)

W2_T = datetime(2026, 12, 30, 3, 0, tzinfo=timezone.utc)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_cfg(self.root)
        self.transport = MockTransport()
        self.engine = Engine(self.cfg, self.transport, MockFeed())

    def tearDown(self):
        self.tmp.cleanup()

    def opens(self):
        return [p for p in self.transport.sent
                if p["position_effect"] == "open"]

    def closes(self):
        return [p for p in self.transport.sent
                if p["position_effect"] == "close"]

    def seed(self, effect="open", symbol=BTC, qty="0.001", intent=None,
             n=1, extra_state=None):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.{n}",
                   "symbol": symbol, "asset_class": "crypto",
                   "side": "buy" if effect == "open" else "sell",
                   "type": "market", "time_in_force": "gtc", "qty": qty,
                   "position_effect": effect}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload,
                             "intent": intent or f"w1-{symbol}-{effect}",
                             "sent": True}}
        state["next_n"] = n + 1
        if extra_state:
            extra_state(state)
        save_state(self.cfg.state_file, state)
        return payload


class TestRetryCloseFlip(Base):
    def test_posisi_hilang_no_flip_karantina(self):
        self.seed("close")
        self.transport.positions_list = []  # sudah tertutup di venue
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["pending"], {})
        self.assertIn(f"mf1.{COMMIT8}.1",
                      state.get("quarantined_pending") or {})
        self.assertIn("flip", state["halted"] or "")

    def test_posisi_menyusut_flatten_exact_sisa(self):
        (self.root / "FLATTEN").write_text("1")
        self.seed("close", qty="0.001")
        self.transport.positions_list = [good_position(qty="0.0004",
                                                       market_value="36")]
        self.engine.tick(OPEN_T)
        # Sell lama 0.001 TIDAK dikirim; flatten exact sisa 0.0004 saja.
        self.assertEqual([p["qty"] for p in self.closes()], ["0.0004"])
        self.assertNotEqual(self.closes()[0]["client_order_id"],
                            f"mf1.{COMMIT8}.1")

    def test_posisi_bertambah_close_lama_ditahan(self):
        self.seed("close", qty="0.001")
        self.transport.positions_list = [good_position(qty="0.002",
                                                       market_value="180")]
        self.engine.tick(OPEN_T)
        # Sell lama 0.001 tidak dikirim; close exact venue 0.002 jalan
        # walau entry halt (tidak macet sampai forced-flat).
        self.assertEqual([p["qty"] for p in self.closes()], ["0.002"])
        self.assertNotEqual(self.closes()[0]["client_order_id"],
                            f"mf1.{COMMIT8}.1")

    def test_positions_error_close_retry_ditahan_pending_utuh(self):
        self.seed("close")
        self.transport.read_fail = {"positions"}
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(len(state["pending"]), 1)

    def test_close_exact_tetap_jalan_saat_window_error(self):
        self.seed("close")
        self.transport.positions_list = [good_position()]
        self.transport.read_fail = {"window", "account"}
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)


class TestRetryOpenGerbangPenuh(Base):
    def test_equity_jatuh_cap_per_simbol(self):
        class Poor(MockTransport):
            def account(self):
                return {"agent_id": "agt_" + "a1" * 13,
                        "equity": "10000"}  # per-cap $10 < notional $90
        self.transport = Poor()
        self.engine = Engine(self.cfg, self.transport, MockFeed())
        self.seed("open")
        result = self.engine.tick(OPEN_T)
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])
        self.assertTrue(any("cap per-simbol" in a for a in result.actions))

    def test_gross_posisi_lain(self):
        self.seed("open")
        self.transport.positions_list = [good_position(
            symbol=ETH, qty="0.05", market_value="150",
            mark_price="3000", liquidation_price="100")]
        result = self.engine.tick(OPEN_T)  # 150 + 90 > gross cap 200
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])
        self.assertTrue(any("cap gross" in a for a in result.actions))

    def test_purity_rusak_dan_window_error(self):
        self.seed("open")
        self.transport.gates["out_of_class_fills"] = 1
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.setUp()
        self.seed("open")
        self.transport.read_fail = {"window"}
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])

    def test_jadwal_belum_jendela_intent(self):
        self.seed("open", intent=f"w2-{BTC}-open")
        self.engine.tick(OPEN_T)  # masih jendela 1
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])

    def test_makeup_tidak_dibutuhkan(self):
        def full(state):
            state["fills"] = 12
            state["tagged_accepted"] = 12
        self.seed("open", intent=f"w4-{BTC}-open", extra_state=full)
        self.engine.tick(MAKEUP_T)
        self.assertEqual(self.opens(), [])

    def test_posisi_sudah_ada_duplikat_ditahan(self):
        self.seed("open")
        self.transport.positions_list = [good_position()]
        self.engine.tick(OPEN_T)
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])

    def test_instruments_feed_funding(self):
        self.seed("open")
        inst = good_instruments()
        inst[0]["tradable"] = False
        self.transport.instruments_list = inst
        self.engine.tick(OPEN_T)
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])
        self.setUp()
        self.seed("open")

        class HotFeed:
            def quote(self, symbol):
                px = 90000.0 if symbol.startswith("BTC") else 3000.0
                return Quote(symbol, px, px * 1.0005, px, 0.01,
                             time.time())  # funding 1200bp/12j
        self.engine.feed = HotFeed()
        self.engine.tick(OPEN_T)
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])

    def test_intent_done_karantina_dan_konflik_pending(self):
        def done(state):
            state["intents_done"] = [f"w1-{BTC}-open"]
        self.seed("open", extra_state=done)
        self.engine.tick(OPEN_T)
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("sudah done", state["halted"] or "")

    def test_retry_open_sehat_tetap_jalan(self):
        payload = self.seed("open")
        self.engine.tick(OPEN_T)
        sent = [p for p in self.opens() if p["symbol"] == BTC]
        self.assertEqual([p["client_order_id"] for p in sent],
                         [payload["client_order_id"]])


class TestBindIsiPersis(unittest.TestCase):
    def _record(self, receipt):
        return {"handle": "kiwkiw-perps-pro", "order": dict(BIND_ORDER),
                "receipt": receipt}

    def test_receipt_parsial_filled_field_asing_ditolak(self):
        for receipt in (
                {"client_order_id": BIND_ORDER["client_order_id"],
                 "symbol": "BTC-USD", "status": "accepted"},
                {**BIND_ORDER, "status": "accepted", "filled_qty": "0.0001"},
                {**BIND_ORDER, "status": "accepted", "qty": "0.001"},
                {**BIND_ORDER, "status": "accepted", "limit_price": "2"},
                {**BIND_ORDER, "status": "accepted", "side": "sell"}):
            with self.assertRaises(ConfigError, msg=str(receipt)):
                validate_bind_record(self._record(receipt))
        bad_order = {**BIND_ORDER, "leverage": "20"}
        with self.assertRaises(ConfigError):
            validate_bind_record({"handle": "kiwkiw-perps-pro",
                                  "order": bad_order,
                                  "receipt": {**BIND_ORDER,
                                              "status": "accepted"}})

    def test_normalisasi_angka_venue_lulus(self):
        # Normalisasi angka berlaku di order venue (bind_venue_problems),
        # receipt signed synthetic lulus validate_bind_record.
        from bot.config import bind_venue_problems
        self.assertEqual(bind_venue_problems(
            {**BIND_ORDER, "qty": "0.0001000", "limit_price": "1.0",
             "filled_qty": 0, "status": "open"},
            BIND_ORDER["client_order_id"]), [])
        validate_bind_record(self._record(dict(BIND_RECEIPT)))


class TestPreflightBindIsi(Base):
    def test_isi_venue_beda_bukan_ok(self):
        cid = BIND_ORDER["client_order_id"]
        for mutate in ({"qty": "0.001"}, {"limit_price": "50000"},
                       {"symbol": "ETH-USD"}, {"side": "sell"},
                       {"filled_qty": "0.0001"}, {"type": "market"}):
            self.setUp()
            self.transport.orders_list = [
                {**BIND_ORDER, "status": "accepted", **mutate}]
            report = preflight_all(self.transport, MockFeed(),
                                   bind_cid=cid)
            self.assertFalse(report["ok"], mutate)
            self.assertTrue(any("isi bind venue" in p
                                for p in report["problems"]), mutate)
            self.tearDown()

    def test_bind_lain_dan_isi_persis(self):
        cid = BIND_ORDER["client_order_id"]
        self.transport.orders_list = [
            {**BIND_ORDER, "status": "accepted", "filled_qty": "0"}]
        report = preflight_all(self.transport, MockFeed(), bind_cid=cid)
        self.assertTrue(report["ok"], report)
        self.transport.orders_list.append(
            {**BIND_ORDER, "client_order_id": "mf1:" + "b" * 40,
             "status": "accepted"})
        report = preflight_all(self.transport, MockFeed(), bind_cid=cid)
        self.assertFalse(report["ok"])
        self.assertTrue(any("bind mf1: lain" in p
                            for p in report["problems"]))


class TestBindScriptHostile(unittest.TestCase):
    def _run_bind(self, root, transport):
        import scripts.bind as bind
        if not hasattr(transport, "account"):
            transport.account = lambda: {
                "agent_id": SYNTH_AGENT_ID, "equity": "100000"}
        cfg = SimpleNamespace(live=True, repo_root=root)
        argv = ["bind.py", "--makefun-account-id", "11111111-2222-4333-8444-555555555555",
                "--agent-id", SYNTH_AGENT_ID, "--live"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("bot.config.load_config", return_value=cfg), \
                mock.patch("bot.venue.HelperTransport",
                           return_value=transport):
            return bind.main()

    def _root(self, td):
        root = Path(td)
        (root / "PREDICTED.json").write_text(json.dumps(
            {"handle": "kiwkiw-perps-pro", "order": BIND_ORDER,
             "receipt": {}}))
        return root

    def test_existing_filled_cancelled_asing_lain_dobel_stop(self):
        from scripts.bind import bind_payload
        payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)
        variants = [
            [{**payload, "status": "filled"}],
            [{**payload, "status": "cancelled"}],
            [{**payload, "status": "mystery"}],
            [{**payload, "client_order_id": "mf1:" + "c" * 40,
              "status": "accepted"}],
            [{**payload, "status": "accepted"},
             {**payload, "status": "accepted"}],
            [{**payload, "status": "accepted", "qty": "0.001"}],
        ]
        for orders in variants:
            with tempfile.TemporaryDirectory() as td:
                root = self._root(td)

                saved = list(orders)

                class T:
                    def orders(self):
                        return list(saved)

                    def place_order(self, p):
                        raise AssertionError("order baru dilarang")
                self.assertIn(self._run_bind(root, T()), (3, 4), orders)
                record = json.loads((root / "PREDICTED.json").read_text())
                self.assertEqual(record["receipt"], {})

    def test_ack_receipt_bagus_order_beda_stop(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)

            class T:
                def orders(self):
                    return []

                def place_order(self, p):
                    ack = bind_ack(p)
                    ack["order"]["qty"] = "0.001"
                    return ack
            self.assertEqual(self._run_bind(root, T()), 4)
            record = json.loads((root / "PREDICTED.json").read_text())
            self.assertEqual(record["receipt"], {})


class TestEchoDanJendela(Base):
    def test_reconcile_filled_echo_beda_pending_utuh(self):
        payload = self.seed("open")
        self.transport.orders_list = [
            {**payload, "qty": "0.002", "status": "filled",
             "filled_qty": "0.002", "fees": "0"}]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn(payload["client_order_id"], state["pending"])
        self.assertIn("isi beda", state["halted"] or "")
        self.assertEqual(state["intents_done"], [])

    def test_ack_filled_qty_inkonsisten_halt(self):
        orig = self.transport.place_order

        def bad(payload):
            ack = orig(payload)
            ack["order"].update({"status": "filled",
                                 "filled_qty": "0"})
            return ack
        self.transport.place_order = bad
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("filled_qty", state["halted"] or "")

    def test_close_antar_jendela_tidak_manufaktur(self):
        def plan(state):
            state["positions_plan"] = {BTC: {
                "entry_price": 90000, "window": 2,
                "opened_at": W2_T.isoformat()}}
            state["fills"] = 4
            state["tagged_accepted"] = 4
        self.seed("open", symbol=ETH, qty="0.03",
                  intent=f"w2-{ETH}-open", extra_state=plan)
        # Buang pending ETH: fokus posisi BTC jendela 2 di tick jendela 2.
        state = load_state(self.cfg.state_file, COMMIT8)
        state["pending"] = {}
        save_state(self.cfg.state_file, state)
        self.transport.positions_list = [good_position()]
        self.engine.tick(W2_T)  # intent w1-close belum done, tetap tahan
        self.assertEqual(self.closes(), [])

    def test_feed_crossed_open_baru_ditolak(self):
        class CrossedFeed:
            def quote(self, symbol):
                px = 90000.0 if symbol.startswith("BTC") else 3000.0
                return Quote(symbol, px * 1.01, px, px, 0.00001,
                             time.time())
        self.engine.feed = CrossedFeed()
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])


if __name__ == "__main__":
    unittest.main()
