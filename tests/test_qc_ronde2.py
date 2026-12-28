"""Regresi QC independen ronde2 (17 TP). Mock, nol jaringan/order asli."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.client import apply_instrument_limits, fmt_decimal, validate_instrument
from bot.config import ConfigError, load_config, validate_bind_record
from bot.engine import Engine
from bot.lock import FileLock, LockBusy
from bot.state import StateError, default_state, load_state, save_state
from bot.venue import preflight_all
from tests.test_hostile_qc import (BTC, COMMIT8, ETH, MAKEUP_T, OPEN_T,
                                   MockFeed, MockTransport, good_instruments,
                                   good_position, make_cfg,
                                   receipt_bind_row)

BIND_ORDER = {"client_order_id": "mf1:" + "a" * 40, "symbol": "BTC-USD",
              "asset_class": "crypto", "side": "buy", "type": "limit",
              "time_in_force": "gtc", "qty": "0.0001", "limit_price": "1"}

# Fixture bentuk asli sibling SYNTHETIC (bukan nilai venue asli):
# receipt signed tepat 12 field, order ack echo + metadata tepat 9
# field (fees 0, extended_hours False, order_class simple).
SYNTH_AGENT_ID = "agt_" + "a1" * 13
SYNTH_ORDER_ID = "ord_" + "b2" * 13
SYNTH_TIME = "2026-12-28T00:00:00.000000Z"
BIND_RECEIPT = {
    "agent_id": SYNTH_AGENT_ID, "body_hash": "c" * 64,
    "client_order_id": BIND_ORDER["client_order_id"],
    "commitment": "d" * 64, "event_seq": 424242,
    "key_id": "receipt-" + "e" * 12, "log_origin": "predicted.gg/log",
    "order_id": SYNTH_ORDER_ID, "seq": 1, "server_time": SYNTH_TIME,
    "signature": __import__("base64").b64encode(bytes(range(64))).decode(),
    "version": 1}
ORDER_METADATA = {
    "accepted_at": SYNTH_TIME, "agent_id": SYNTH_AGENT_ID,
    "event_seq": 424242, "extended_hours": False, "fees": "0",
    "id": SYNTH_ORDER_ID, "order_class": "simple", "seq": 1,
    "updated_at": SYNTH_TIME}


def bind_ack(payload):
    """Ack bind synthetic bentuk asli: {order echo+metadata9,
    receipt signed12}, silang agent/order/seq/event_seq konsisten."""
    return {"order": {**payload, "status": "accepted",
                      "filled_qty": "0", **ORDER_METADATA},
            "receipt": {**BIND_RECEIPT,
                        "client_order_id": payload["client_order_id"]}}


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

    def seed_pending_open(self, intent=f"w1-{BTC}-open"):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1", "symbol": BTC,
                   "asset_class": "crypto", "side": "buy", "type": "market",
                   "time_in_force": "gtc", "qty": "0.001",
                   "position_effect": "open"}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload, "intent": intent,
                             "sent": False}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)


class TestReceiptPalsu(unittest.TestCase):
    def test_receipt_palsu_ditolak_asli_lulus(self):
        good = {"handle": "kiwkiw-perps-pro", "order": dict(BIND_ORDER),
                "receipt": dict(BIND_RECEIPT)}
        validate_bind_record(good)
        for receipt in ({"id": "x"}, {"client_order_id": "mf1:" + "b" * 40,
                                      "symbol": "BTC-USD",
                                      "status": "accepted"},
                        {**BIND_ORDER, "status": "filled"},
                        {**BIND_ORDER, "qty": "999", "status": "accepted"}):
            with self.assertRaises(ConfigError, msg=str(receipt)):
                validate_bind_record({**good, "receipt": receipt})
        bad_order = {**BIND_ORDER, "symbol": "ETH-PERP.HYPERLIQUID",
                     "side": "sell", "qty": "999"}
        with self.assertRaises(ConfigError):
            validate_bind_record({**good, "order": bad_order})


class TestPosisi(Base):
    def test_liq_long_di_atas_mark_flatten(self):
        self.transport.positions_list = [
            good_position(liquidation_price="180000")]  # di atas mark 90k
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertEqual(len(self.closes()), 1)

    def test_qty_notasi_ilmiah_flatten(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position(qty="1e-3")]
        self.engine.tick(OPEN_T)
        self.assertEqual([p["qty"] for p in self.closes()], ["0.001"])

    def test_posisi_dobel_flatten_qty_total_bukan_ditimpa(self):
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [
            good_position(qty="0.001"), good_position(qty="2e-3")]
        self.engine.tick(OPEN_T)
        self.assertEqual([p["qty"] for p in self.closes()], ["0.003"])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("dobel", state["halted"] or "")


class TestRetryOpenGerbangRonde2(Base):
    def test_retry_open_ditahan_flatten(self):
        (self.root / "FLATTEN").write_text("1")
        self.seed_pending_open()
        self.engine.tick(OPEN_T)
        self.assertEqual(self.transport.sent, [])

    def test_retry_open_ditahan_no_open_12j_dan_forced(self):
        self.seed_pending_open(intent=f"w4-{BTC}-open")
        late = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        self.engine.tick(late)  # <12j sebelum deadline + forced-flat dekat
        self.assertEqual(self.opens(), [])

    def test_retry_open_jendela_lewat_ditahan(self):
        self.seed_pending_open(intent=f"w1-{BTC}-open")
        self.engine.tick(datetime(2026, 12, 30, 3, 0,
                                  tzinfo=timezone.utc))
        self.assertEqual([p for p in self.opens()
                          if p["symbol"] == BTC], [])


class TestFlattenMacet(Base):
    def test_state_corrupt_flatten_jalan_entry_halt(self):
        self.cfg.state_file.write_text("{rusak total")
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [good_position()]
        result = self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(self.opens(), [])
        self.assertIn("karantina", result.blocked or "")
        self.assertTrue(list(self.root.glob("state.json.karantina-*")))
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("corrupt", state["halted"] or "")

    def test_error_transport_asing_simbol_lain_tetap_flatten(self):
        class Boom(MockTransport):
            def place_order(self, payload):
                if payload["symbol"] == BTC:
                    self.sent.append(dict(payload))
                    raise RuntimeError("helper meledak")
                return super().place_order(payload)
        self.transport = Boom()
        self.engine = Engine(self.cfg, self.transport, MockFeed())
        (self.root / "FLATTEN").write_text("1")
        self.transport.positions_list = [
            good_position(), good_position(
                symbol=ETH, qty="0.03", mark_price="3000",
                liquidation_price="100")]
        self.engine.tick(OPEN_T)
        self.assertEqual({p["symbol"] for p in self.closes()}, {BTC, ETH})

    def test_lock_flatten_menunggu_bukan_langsung_macat(self):
        lock_path = self.root / "bot.lock"
        with FileLock(lock_path):
            start = time.monotonic()
            with self.assertRaises(LockBusy):
                with FileLock(lock_path, timeout=0.4):
                    pass
            self.assertGreaterEqual(time.monotonic() - start, 0.35)


class TestPace(Base):
    def test_open_menit_terakhir_close_tidak_menit_berikutnya(self):
        late_open = datetime(2026, 12, 29, 13, 59, tzinfo=timezone.utc)
        self.engine.tick(late_open)
        self.assertEqual(len(self.opens()), 2)
        for order in self.transport.orders_list:
            if str(order["client_order_id"]).startswith("mf1:"):
                continue  # bind receipt tetap resting (ronde11)
            order["status"] = "filled"
            order["filled_qty"] = order["qty"]  # filled penuh terbukti
        self.transport.positions_list = [
            good_position(), good_position(
                symbol=ETH, qty="0.03", mark_price="3000",
                liquidation_price="100")]
        self.engine.tick(datetime(2026, 12, 29, 14, 0,
                                  tzinfo=timezone.utc))
        self.assertEqual(self.closes(), [])  # holding belum 12 jam
        self.engine.tick(late_open + timedelta(hours=12))
        self.assertEqual(len(self.closes()), 2)

    def test_overshoot_13_ditolak(self):
        state = default_state(COMMIT8)
        state["fills"] = 10
        state["tagged_accepted"] = 10
        save_state(self.cfg.state_file, state)
        self.transport.positions_list = [good_position()]  # close = 11
        self.engine.tick(OPEN_T)  # open ETH pair -> 13, wajib tahan
        self.assertEqual(self.opens(), [])

    def test_pace_max_cutoff_makeup(self):
        state = default_state(COMMIT8)
        state["fills"] = 8
        self.assertEqual(
            self.engine._pace_max(state, {}, set(), MAKEUP_T), 12)
        too_late = datetime(2027, 1, 2, 13, 0, tzinfo=timezone.utc)
        self.assertEqual(
            self.engine._pace_max(state, {}, set(), too_late), 8)


class TestInstrumentsRonde2(Base):
    def test_instruments_dobel_entry_stop(self):
        inst = good_instruments()
        self.transport.instruments_list = inst + [dict(inst[0])]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])

    def test_alias_null_dan_konflik_dan_increment_hilang(self):
        inst = good_instruments()[0]
        inst["min_qty"] = None
        inst["min_quantity"] = "0.00001"
        self.assertEqual(validate_instrument(inst, BTC), [])
        inst["min_quantity"] = "0.001"
        inst["minimum_qty"] = "0.002"  # alias konflik
        self.assertTrue(validate_instrument(inst, BTC))
        inst2 = good_instruments()[0]
        del inst2["qty_increment"]
        self.assertTrue(any("qty_increment" in p
                            for p in validate_instrument(inst2, BTC)))
        self.transport.instruments_list = [
            {k: v for k, v in x.items() if k != "qty_increment"}
            for x in good_instruments()]
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])


class TestGrossRounding(Base):
    def test_rounding_tidak_naik(self):
        self.assertEqual(fmt_decimal(0.001111115), "0.00111111")
        qty = apply_instrument_limits(100 / 90045, 90045,
                                      good_instruments()[0])
        self.assertLessEqual(float(qty) * 90045, 100)

    def test_gross_tidak_undercount_mv_kecil_dan_pending(self):
        # Posisi BTC mv venue $1 tapi qty*mark $90; pending open BTC
        # reserve $100 -> gross $190, ETH hanya boleh <= $10.
        self.seed_pending_open()
        self.transport.orders_list = []  # pending belum terlihat venue
        # Retry pending BTC akan jalan; tahan dengan KILL? KILL memblokir
        # semua entry. Pakai pending terlihat venue agar tidak retry.
        state = load_state(self.cfg.state_file, COMMIT8)
        payload = list(state["pending"].values())[0]["payload"]
        self.transport.orders_list = [receipt_bind_row(),
                                      {**payload, "status": "accepted",
                                       "filled_qty": "0",
                                       **ORDER_METADATA}]
        self.transport.positions_list = [
            good_position(market_value="1")]
        self.engine.tick(OPEN_T)
        eth = [p for p in self.opens() if p["symbol"] == ETH]
        self.assertEqual(len(eth), 1)
        self.assertLessEqual(float(eth[0]["qty"]) * 3001.5, 10.01)


class TestTaggingStatusAck(Base):
    def test_untagged3_gate10_diblokir(self):
        self.transport.orders_list = [receipt_bind_row()] + [
            {"client_order_id": f"asing-{i}", "status": "accepted"}
            for i in range(3)]  # +bind untagged: gate tak terkejar
        result = self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        self.assertIn("untagged", result.blocked or "")

    def test_status_case_insensitive(self):
        self.seed_pending_open()
        state = load_state(self.cfg.state_file, COMMIT8)
        payload = list(state["pending"].values())[0]["payload"]
        self.transport.orders_list = [{**payload, "status": "FILLED",
                                       "filled_qty": payload["qty"],
                                       **ORDER_METADATA}]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertNotIn(payload["client_order_id"], state["pending"])
        self.assertGreaterEqual(state["fills"], 1)

    def test_ack_mismatch_symbol_qty_side_halt(self):
        for mutate in ({"symbol": ETH}, {"qty": "999"}, {"side": "sell"}):
            self.setUp()
            orig = self.transport.place_order

            def bad_ack(payload, mutate=mutate, orig=orig):
                ack = orig(payload)
                ack["order"].update(mutate)
                return ack
            self.transport.place_order = bad_ack
            self.engine.tick(OPEN_T)
            state = load_state(self.cfg.state_file, COMMIT8)
            self.assertIn("ack mismatch", state["halted"] or "", mutate)
            self.assertEqual(len(state["pending"]), 1, mutate)
            self.tearDown()


class TestPreflight(Base):
    def test_purity_dan_feed_menentukan_ok(self):
        self.transport.orders_list = []  # pra-bind venue kosong
        report = preflight_all(self.transport, MockFeed())
        self.assertTrue(report["ok"], report)
        self.transport.gates["out_of_class_fills"] = 1
        report = preflight_all(self.transport, MockFeed())
        self.assertFalse(report["ok"])
        self.assertTrue(any("purity" in p for p in report["problems"]))
        self.transport.gates["out_of_class_fills"] = 0

        class DeadFeed:
            def quote(self, symbol):
                raise RuntimeError("feed mati")
        report = preflight_all(self.transport, DeadFeed())
        self.assertFalse(report["ok"])
        self.assertTrue(any("feed" in p for p in report["problems"]))


class TestBindDeadlock(unittest.TestCase):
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

    def test_existing_venue_tanpa_receipt_stop_nol_order_kedua(self):
        # Ronde5: existing mf1: tanpa receipt = STOP (receipt signed
        # hanya di ack pertama, tidak bisa direkonstruksi dari orders).
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "PREDICTED.json").write_text(json.dumps(
                {"handle": "kiwkiw-perps-pro", "order": BIND_ORDER,
                 "receipt": {}}))
            from scripts.bind import bind_payload
            payload = bind_payload("11111111-2222-4333-8444-555555555555", SYNTH_AGENT_ID)

            class T:
                def orders(self):
                    return [{**payload, "status": "accepted",
                             "filled_qty": "0", **ORDER_METADATA}]

                def place_order(self, p):
                    raise AssertionError("order kedua dilarang")
            self.assertEqual(self._run_bind(root, T()), 3)
            record = json.loads((root / "PREDICTED.json").read_text())
            self.assertEqual(record["receipt"], {})

    def test_ack_bentuk_asli_tercatat_receipt_dari_ack_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "PREDICTED.json").write_text(json.dumps(
                {"handle": "kiwkiw-perps-pro", "order": BIND_ORDER,
                 "receipt": {}}))

            class T:
                def orders(self):
                    return []

                def place_order(self, p):
                    return bind_ack(p)
            self.assertEqual(self._run_bind(root, T()), 0)
            record = json.loads((root / "PREDICTED.json").read_text())
            validate_bind_record(record,
                                 expected_agent_id=SYNTH_AGENT_ID)
            self.assertEqual(set(record["receipt"]), set(BIND_RECEIPT))
            journal = json.loads(
                (root / "bind-journal.json").read_text())
            self.assertEqual(journal["raw_ack"]["receipt"],
                             record["receipt"])

    def test_ack_order_saja_tanpa_receipt_stop_journal_terjaga(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "PREDICTED.json").write_text(json.dumps(
                {"handle": "kiwkiw-perps-pro", "order": BIND_ORDER,
                 "receipt": {}}))

            class T:
                def orders(self):
                    return []

                def place_order(self, p):
                    return {"order": {**p, "status": "accepted",
                                      "filled_qty": "0",
                                      **ORDER_METADATA}}
            self.assertEqual(self._run_bind(root, T()), 4)
            record = json.loads((root / "PREDICTED.json").read_text())
            self.assertEqual(record["receipt"], {})
            journal = json.loads(
                (root / "bind-journal.json").read_text())
            self.assertIn("raw_ack", journal)

class TestDryLiveState(Base):
    def test_default_state_file_terpisah(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {"PATH": os.environ.get("PATH", ""),
                   "HOME": str(Path.home())}
            with mock.patch.dict(os.environ, env, clear=True):
                dry = load_config(root)
            self.assertEqual(dry.state_file.name, "state.dry.json")
            with mock.patch.dict(os.environ,
                                 {**env, "BOT_LIVE": "1",
                                  "BOT_COMMIT8": "abcd1234"}, clear=True), \
                    mock.patch("bot.config.head_commit8",
                               return_value="abcd1234"), \
                    mock.patch("bot.config.predicted_handle",
                               return_value="kiwkiw-perps-pro"):
                live = load_config(root, allow_unbound=True)
            self.assertEqual(live.state_file.name, "state.json")

    def test_stamp_mode_campur_ditolak(self):
        state = default_state(COMMIT8, "dry")
        save_state(self.cfg.state_file, state)
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8, "live")
        # Engine live mengarantina+halt, tidak memakai pending dry.
        self.transport.positions_list = [good_position()]
        (self.root / "FLATTEN").write_text("1")
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(self.opens(), [])


if __name__ == "__main__":
    unittest.main()


class TestPendingTamperRonde2(Base):
    def test_pending_open_qty_raksasa_dikarantina(self):
        state = default_state(COMMIT8)
        payload = {"client_order_id": f"mf1.{COMMIT8}.1", "symbol": BTC,
                   "asset_class": "crypto", "side": "buy", "type": "market",
                   "time_in_force": "gtc", "qty": "999",
                   "position_effect": "open"}
        state["pending"] = {payload["client_order_id"]:
                            {"payload": payload,
                             "intent": f"w1-{BTC}-open", "sent": False}}
        state["next_n"] = 2
        save_state(self.cfg.state_file, state)
        self.engine.tick(OPEN_T)
        self.assertEqual(self.opens(), [])
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("karantina", state["halted"] or "")

    def test_preflight_bind_cid_wajib_di_venue(self):
        self.transport.orders_list = []  # bind absen dari venue
        report = preflight_all(self.transport, MockFeed(),
                               bind_cid="mf1:" + "a" * 40)
        self.assertFalse(report["ok"])
        self.assertTrue(any("receipt bind" in p
                            for p in report["problems"]))
