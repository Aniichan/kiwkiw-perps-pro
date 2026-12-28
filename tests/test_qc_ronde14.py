"""Ronde14: leverage_factor venue live (preflight 28 Des 2026)."""
import unittest

from bot.client import instrument_limits, validate_instrument

BASE = {"symbol": "BTC-PERP.HYPERLIQUID", "instrument_type": "perp",
        "asset_class": "crypto", "tradable": True,
        "min_qty": "0.00001", "qty_increment": "0.00001"}


class LeverageFactorTest(unittest.TestCase):
    def test_factor_1_live_shape_passes(self):
        inst = {**BASE, "leverage_factor": "1", "multiplier": "1"}
        self.assertEqual(validate_instrument(inst, BASE["symbol"]), [])
        limits = instrument_limits(inst)
        self.assertEqual(limits["max_leverage"], 1.0)
        self.assertEqual(limits["default_leverage"], 1.0)

    def test_factor_above_1_stops(self):
        inst = {**BASE, "leverage_factor": "5"}
        problems = validate_instrument(inst, BASE["symbol"])
        self.assertTrue(any("default_leverage" in p for p in problems))

    def test_factor_conflict_with_max_stops(self):
        inst = {**BASE, "leverage_factor": "1", "max_leverage": "20"}
        problems = validate_instrument(inst, BASE["symbol"])
        self.assertTrue(any("leverage cap" in p for p in problems))

    def test_factor_garbage_stops(self):
        inst = {**BASE, "leverage_factor": "x"}
        self.assertTrue(validate_instrument(inst, BASE["symbol"]))


class AvatarB64Test(unittest.TestCase):
    def test_avatar_b64_decodes_to_png(self):
        import base64
        import hashlib
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        raw = base64.b64decode((root / "avatar.png.b64").read_text())
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            "6a774d793d080e1b5bb0e55f050407846a452b8bb1c6b842aab3298cbe1505d1")


if __name__ == "__main__":
    unittest.main()
