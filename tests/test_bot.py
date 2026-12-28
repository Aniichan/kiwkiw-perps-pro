"""Unit + hostile tests probe perps. Mock semua, nol jaringan/helper."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.client import PayloadError, build_order, fmt_decimal, tag, validate_payload
from bot.config import Config, caps
from bot.engine import Engine, TransportAmbiguous, TransportReject
from bot.feed import FeedError, Quote, parse_hyperliquid, validate_quote
from bot.state import StateError, load_state, save_state, default_state
from scripts.bind import bind_nonce, bind_payload

COMMIT8 = "abcd1234"
OPEN_T = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)   # jendela 1
CLOSE_T = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)


SYNTH_AGENT = "agt_" + "a1" * 13
ORDER_METADATA = {
    "accepted_at": "2026-12-28T00:00:00.000000Z",
    "agent_id": SYNTH_AGENT, "event_seq": 424242,
    "extended_hours": False, "fees": "0",
    "id": "ord_" + "b2" * 13, "order_class": "simple", "seq": 1,
    "updated_at": "2026-12-28T00:00:00.000000Z"}


def make_cfg(root: Path) -> Config:
    # Record bound synthetic: identitas trading engine terikat
    # receipt ini (ronde7), bukan sekadar cfg.agent_id.
    (root / "PREDICTED.json").write_text(json.dumps({
        "handle": "kiwkiw-perps-pro",
        "order": {"client_order_id": "mf1:" + "a" * 40,
                  "symbol": "BTC-USD", "asset_class": "crypto",
                  "side": "buy", "type": "limit",
                  "time_in_force": "gtc", "qty": "0.0001",
                  "limit_price": "1"},
        "receipt": {
            "agent_id": SYNTH_AGENT, "body_hash": "c" * 64,
            "client_order_id": "mf1:" + "a" * 40,
            "commitment": "d" * 64, "event_seq": 424242,
            "key_id": "receipt-" + "e" * 12,
            "log_origin": "predicted.gg/log",
            "order_id": "ord_" + "b2" * 13, "seq": 1,
            "server_time": "2026-12-28T00:00:00.000000Z",
            "signature": __import__("base64").b64encode(
                bytes(range(64))).decode(), "version": 1}}))
    return Config(live=True, commit8=COMMIT8,
                  handle="kiwkiw-perps-pro", repo_root=root,
                  state_file=root / "state.json", kill_file=root / "KILL",
                  lock_file=root / "bot.lock", helper=root / "helper.py",
                  python="python3", agent_id=SYNTH_AGENT)


def receipt_bind_row(**over):
    """Bind receipt resting persis (ronde11: live bound tanpa
    baris ini di orders venue = halt entry)."""
    row = {"client_order_id": "mf1:" + "a" * 40, "symbol": "BTC-USD",
           "asset_class": "crypto", "side": "buy", "type": "limit",
           "time_in_force": "gtc", "qty": "0.0001",
           "limit_price": "1", "status": "accepted",
           "filled_qty": "0", **ORDER_METADATA}
    row.update(over)
    return row


class MockTransport:
    def __init__(self, equity="100000"):
        self.equity = equity
        self.orders_list = [receipt_bind_row()]
        self.positions_list = []
        self.sent = []
        self.fail_mode = None
        self.gates = {"pre_window_fills": 0, "out_of_class_fills": 0,
                      "liquidations": 0}

    def account(self):
        return {"agent_id": SYNTH_AGENT, "handle": "kiwkiw-perps-pro",
                "equity": self.equity}

    def positions(self):
        return list(self.positions_list)

    def orders(self):
        return list(self.orders_list)

    def window(self):
        return dict(self.gates)

    def instruments(self):
        return [{"symbol": sym, "instrument_type": "perp",
                 "asset_class": "crypto", "tradable": True,
                 "min_qty": "0.00001", "qty_increment": "0.00001",
                 "max_leverage": "20"}
                for sym in ("BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID")]

    def place_order(self, payload):
        self.sent.append(dict(payload))
        if self.fail_mode == "reject":
            raise TransportReject("nope", "size_cap")
        if self.fail_mode == "ambiguous":
            raise TransportAmbiguous("timeout")
        if self.fail_mode == "bad_ack":
            return {"order": {"client_order_id": "mf1:xxxx"}}
        self.orders_list.append({**payload, "status": "accepted",
                                 "filled_qty": "0", **ORDER_METADATA})
        return {"order": {**payload, "status": "accepted",
                          "filled_qty": "0", **ORDER_METADATA}}


class MockFeed:
    def __init__(self, funding=0.00001, stale=False):
        self.funding = funding
        self.stale = stale

    def quote(self, symbol):
        import time
        px = 90000.0 if symbol.startswith("BTC") else 3000.0
        ts = time.time() - (60 if self.stale else 0)
        return validate_quote(Quote(symbol, px, px * 1.0005, px,
                                    self.funding, ts))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_cfg(self.root)
        self.transport = MockTransport()
        self.feed = MockFeed()
        self.engine = Engine(self.cfg, self.transport, self.feed)

    def tearDown(self):
        self.tmp.cleanup()


class TestPayload(unittest.TestCase):
    def test_tag_format(self):
        self.assertEqual(tag(COMMIT8, 3), "mf1.abcd1234.3")
        with self.assertRaises(PayloadError):
            tag("00000000", 1)

    def test_short_dilarang(self):
        with self.assertRaises(PayloadError):
            build_order(commit8=COMMIT8, n=1, symbol="BTC-PERP.HYPERLIQUID",
                        side="sell", position_effect="open", qty=0.001)

    def test_simbol_asing_ditolak(self):
        with self.assertRaises(PayloadError):
            build_order(commit8=COMMIT8, n=1, symbol="BTC-USD", side="buy",
                        position_effect="open", qty=0.001)

    def test_field_leverage_asing_ditolak(self):
        p = build_order(commit8=COMMIT8, n=1, symbol="BTC-PERP.HYPERLIQUID",
                        side="buy", position_effect="open", qty=0.001)
        p["leverage"] = "1"
        with self.assertRaises(PayloadError):
            validate_payload(p, COMMIT8)

    def test_rounding_nol_ditolak(self):
        for bad in (0, -1, float("nan"), float("inf"), 1e-12):
            with self.assertRaises(PayloadError):
                fmt_decimal(bad)

    def test_caps(self):
        gross, per = caps(100000)
        self.assertEqual((gross, per), (200.0, 100.0))
        gross, per = caps(1_000_000)
        self.assertEqual(gross, 200.0)  # cap absolut beku
        with self.assertRaises(Exception):
            caps(float("nan"))


class TestFeed(unittest.TestCase):
    def test_crossed_ditolak(self):
        import time
        with self.assertRaises(FeedError):
            validate_quote(Quote("BTC-PERP.HYPERLIQUID", 101, 100, 100,
                                 0.0, time.time()))

    def test_stale_ditolak(self):
        import time
        with self.assertRaises(FeedError):
            validate_quote(Quote("BTC-PERP.HYPERLIQUID", 100, 100.1, 100,
                                 0.0, time.time() - 60))

    def test_parse_hyperliquid(self):
        import time
        book = {"levels": [[{"px": "90000", "sz": "1"}],
                           [{"px": "90010", "sz": "1"}]]}
        ctxs = ({"universe": [{"name": "BTC"}, {"name": "ETH"}]},
                [{"markPx": "90005", "funding": "0.00001"},
                 {"markPx": "3000", "funding": "0"}])
        q = parse_hyperliquid("BTC-PERP.HYPERLIQUID", book, ctxs, time.time())
        self.assertEqual(q.bid, 90000.0)

    def test_parse_bentuk_asing_fail_closed(self):
        import time
        with self.assertRaises(FeedError):
            parse_hyperliquid("BTC-PERP.HYPERLIQUID", {}, {}, time.time())


class TestBind(unittest.TestCase):
    def test_nonce_deterministik_44(self):
        n1 = bind_nonce("11111111-2222-4333-8444-555555555555",
                        "agt_example")
        self.assertEqual(len(n1), 44)
        self.assertTrue(n1.startswith("mf1:"))
        p = bind_payload("a", "b")
        self.assertEqual(p["limit_price"], "1")
        self.assertEqual(p["qty"], "0.0001")


class TestEngine(Base):
    def test_open_jendela1_dua_simbol_cap(self):
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.transport.sent), 2)
        for p in self.transport.sent:
            self.assertTrue(p["client_order_id"].startswith(f"mf1.{COMMIT8}."))
            self.assertEqual(p["position_effect"], "open")
            notional = float(p["qty"]) * (90045 if "BTC" in p["symbol"] else 3001.5)
            self.assertLessEqual(notional, 101)

    def test_tick_berulang_tidak_dobel(self):
        self.engine.tick(OPEN_T)
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.transport.sent), 2)

    def test_blackout_stocks(self):
        t = datetime(2026, 12, 28, 15, 0, tzinfo=timezone.utc)
        result = self.engine.tick(t)
        self.assertEqual(len(self.transport.sent), 0)
        self.assertIn("blackout", result.blocked or "")

    def test_feed_stale_nol_order(self):
        self.engine.feed = MockFeed(stale=True)
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.transport.sent), 0)

    def test_funding_mahal_blokir(self):
        self.engine.feed = MockFeed(funding=0.001)  # 12bp/12jam > 10bp
        self.engine.tick(OPEN_T)
        self.assertEqual(len(self.transport.sent), 0)

    def test_ambiguous_pending_bertahan(self):
        self.transport.fail_mode = "ambiguous"
        result = self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(len(state["pending"]), 1)  # berhenti di order pertama? dua simbol: keduanya coba
        self.assertIsNotNone(result.blocked)

    def test_reject_breaker(self):
        self.transport.fail_mode = "reject"
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertGreaterEqual(state["reject_streak"], 2)
        self.transport.fail_mode = None
        self.engine.tick(OPEN_T)
        # breaker: tidak ada kiriman sukses baru sesudah streak>=2 di tick sama?
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertEqual(state["fills"], 0)

    def test_ack_mismatch_halt(self):
        self.transport.fail_mode = "bad_ack"
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIsNotNone(state["halted"])

    def test_posisi_asing_fatal(self):
        self.transport.positions_list = [
            {"symbol": "SOL-PERP.HYPERLIQUID", "qty": "1",
             "market_value": "100", "mark_price": "100",
             "liquidation_price": "10", "leverage": "0.001"}]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("asing", state["halted"] or "")

    def test_leverage_terbaca_lebih1_halt(self):
        self.transport.positions_list = [
            {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.001",
             "market_value": "90", "mark_price": "90000",
             "liquidation_price": "1000", "leverage": "5"}]
        self.engine.tick(OPEN_T)
        state = load_state(self.cfg.state_file, COMMIT8)
        self.assertIn("leverage", state["halted"] or "")

    def test_close_qty_exact_tanpa_feed(self):
        self.transport.positions_list = [
            {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.00111111",
             "market_value": "100", "mark_price": "90000",
             "liquidation_price": "1000", "leverage": "0.001"}]
        self.engine.feed = MockFeed(stale=True)
        self.engine.tick(CLOSE_T)
        closes = [p for p in self.transport.sent
                  if p["position_effect"] == "close"]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["qty"], "0.00111111")

    def test_kill_entry_mati_flatten_jalan(self):
        (self.root / "KILL").write_text("1")
        self.transport.positions_list = [
            {"symbol": "BTC-PERP.HYPERLIQUID", "qty": "0.001",
             "market_value": "90", "mark_price": "90000",
             "liquidation_price": "1000", "leverage": "0.001"}]
        self.engine.tick(OPEN_T)
        opens = [p for p in self.transport.sent
                 if p["position_effect"] == "open"]
        self.assertEqual(opens, [])
        (self.root / "FLATTEN").write_text("1")
        self.engine.tick(OPEN_T)
        closes = [p for p in self.transport.sent
                  if p["position_effect"] == "close"]
        self.assertEqual(len(closes), 1)

    def test_purity_rusak_halt(self):
        self.transport.gates["out_of_class_fills"] = 1
        result = self.engine.tick(OPEN_T)
        self.assertEqual(len(self.transport.sent), 0)
        self.assertIn("purity", result.blocked or "")

    def test_seed_next_n_dari_venue(self):
        self.transport.orders_list = [
            receipt_bind_row(),
            {"client_order_id": f"mf1.{COMMIT8}.7", "status": "filled",
             "symbol": "BTC-PERP.HYPERLIQUID", "asset_class": "crypto",
             "side": "buy", "type": "market", "time_in_force": "gtc",
             "qty": "0.001", "filled_qty": "0.001",
             "position_effect": "open",
             **ORDER_METADATA, "fees": "0.01"}]
        self.engine.tick(OPEN_T)
        ns = [int(p["client_order_id"].rsplit(".", 1)[1])
              for p in self.transport.sent]
        self.assertTrue(ns)
        self.assertTrue(all(n > 7 for n in ns))

    def test_state_corrupt_tombstone(self):
        self.cfg.state_file.write_text("{rusak")
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8)
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8)

    def test_state_stamp_mismatch(self):
        state = default_state(COMMIT8)
        state["handle"] = "kiwkiw-stocks-professional"
        save_state(self.cfg.state_file, state)
        with self.assertRaises(StateError):
            load_state(self.cfg.state_file, COMMIT8)

    def test_forced_flat_sebelum_deadline(self):
        self.transport.positions_list = [
            {"symbol": "ETH-PERP.HYPERLIQUID", "qty": "0.03",
             "market_value": "90", "mark_price": "3000",
             "liquidation_price": "100", "leverage": "0.001"}]
        t = datetime(2027, 1, 2, 20, 0, tzinfo=timezone.utc)
        self.engine.tick(t)
        closes = [p for p in self.transport.sent
                  if p["position_effect"] == "close"]
        self.assertEqual(len(closes), 1)


if __name__ == "__main__":
    unittest.main()
