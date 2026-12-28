"""State atomik + journal pending + tombstone corrupt (pola 2 race)."""
from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

from .config import HANDLE, SLUG


class StateError(RuntimeError):
    pass


def default_state(commit8: str, mode: str = "live") -> dict:
    if mode not in ("live", "dry"):
        raise StateError(f"mode state invalid: {mode!r}")
    return {
        "version": 1, "slug": SLUG, "handle": HANDLE, "commit8": commit8,
        "mode": mode,
        "next_n": 1, "pending": {}, "quarantined_pending": {},
        "intents_done": [], "fills": 0,
        "tagged_accepted": 0, "untagged_accepted": 0,
        "cum_loss_usd": 0.0, "cum_fees_usd": 0.0, "reject_streak": 0,
        "halted": None, "positions_plan": {}, "sisa_flatten": {},
    }


def _validate(state: object, commit8: str, mode: str | None = None) -> dict:
    if not isinstance(state, dict):
        raise StateError("state bukan objek")
    if state.get("slug") != SLUG or state.get("handle") != HANDLE:
        raise StateError("stamp slug/handle mismatch (kontaminasi race)")
    if mode is not None:
        stamped = state.get("mode")
        # State lama tanpa stamp hanya boleh dibaca live (state dry lama
        # yang campur file live tidak boleh menyamar jadi live/dry baru).
        if stamped != mode and not (stamped is None and mode == "live"):
            raise StateError(
                f"stamp mode state {stamped!r} != {mode!r} "
                "(dry-run/live campur ditolak)")
    if commit8 != "00000000" and state.get("commit8") not in (commit8, "00000000"):
        raise StateError("stamp commit8 mismatch")
    if isinstance(state.get("next_n"), bool) \
            or not isinstance(state.get("next_n"), int) or state["next_n"] < 1:
        raise StateError("next_n rusak")
    if not isinstance(state.get("pending"), dict):
        raise StateError("pending rusak")
    for cid, entry in state["pending"].items():
        if not isinstance(cid, str) or not isinstance(entry, dict) \
                or not isinstance(entry.get("payload"), dict) \
                or entry["payload"].get("client_order_id") != cid \
                or not isinstance(entry.get("intent"), str) \
                or not entry.get("intent"):
            raise StateError(f"pending {cid!r} rusak/tamper")
    # quarantined_pending rusak (list/str/entry tamper) wajib StateError
    # di load — bukan crash TypeError saat karantina berikutnya dan
    # bukan lolos tersimpan ulang. State lama tanpa field ini boleh
    # (diisi {} di bawah); field ada tapi bentuk salah = tamper.
    quarantined = state.get("quarantined_pending", {})
    if not isinstance(quarantined, dict):
        raise StateError("quarantined_pending rusak/tamper")
    for cid, entry in quarantined.items():
        if not isinstance(cid, str) or not isinstance(entry, dict) \
                or not isinstance(entry.get("payload"), dict) \
                or entry["payload"].get("client_order_id") != cid \
                or not isinstance(entry.get("intent"), str) \
                or not entry.get("intent"):
            raise StateError(
                f"quarantined_pending {cid!r} rusak/tamper")
    state["quarantined_pending"] = quarantined
    if not isinstance(state.get("intents_done"), list) \
            or not all(isinstance(x, str) for x in state["intents_done"]):
        raise StateError("intents_done rusak")
    if not isinstance(state.get("positions_plan"), dict):
        raise StateError("positions_plan rusak")
    # sisa_flatten: cancelled/expired partial menyisakan posisi yang
    # wajib di-flatten qty-exact venue; persist supaya positions error
    # satu tick tidak melupakan sisa. State lama tanpa field = {}.
    sisa = state.get("sisa_flatten", {})
    if not isinstance(sisa, dict):
        raise StateError("sisa_flatten rusak/tamper")
    for symbol, entry in sisa.items():
        qty = entry.get("qty") if isinstance(entry, dict) else None
        try:
            from decimal import Decimal
            qty_ok = not isinstance(qty, bool) and qty is not None \
                and Decimal(str(qty).strip()).is_finite() \
                and Decimal(str(qty).strip()) > 0
        except Exception:
            qty_ok = False
        if not isinstance(symbol, str) or not symbol or not qty_ok \
                or not isinstance(entry.get("intent"), str) \
                or not entry.get("intent"):
            raise StateError(f"sisa_flatten {symbol!r} rusak/tamper")
    state["sisa_flatten"] = sisa
    if state.get("halted") is not None \
            and not isinstance(state.get("halted"), str):
        raise StateError("halted rusak")
    for key in ("fills", "tagged_accepted", "untagged_accepted",
                "reject_streak"):
        if isinstance(state.get(key), bool) \
                or not isinstance(state.get(key), int) or state[key] < 0:
            raise StateError(f"{key} rusak")
    for key in ("cum_loss_usd", "cum_fees_usd"):
        v = state.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not math.isfinite(v):
            raise StateError(f"{key} rusak")
    return state


def load_state(path: Path, commit8: str, mode: str | None = None) -> dict:
    tomb = path.with_suffix(path.suffix + ".tombstone")
    if tomb.exists():
        raise StateError("tombstone corrupt: live ditolak sampai operator reset")
    if not path.exists():
        return default_state(commit8, mode or "live")
    try:
        raw = path.read_text()
        state = json.loads(raw)
    except Exception as exc:
        backup = path.with_suffix(path.suffix + ".corrupt")
        try:
            backup.write_text(path.read_text())
        finally:
            tomb.write_text(f"corrupt: {exc}\n")
        raise StateError(f"state corrupt, tombstone ditulis: {exc}") from exc
    return _validate(state, commit8, mode)


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".state-")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(state, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(str(path.parent), os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
