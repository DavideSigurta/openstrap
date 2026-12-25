"""Compact NumPy raw stream views and bounded-memory sliding window buffer.

Eliminates multi-day Python dict/dataclass RAM blowup (~163 MiB/day -> ~4 MiB/day)
while preserving exact 1 Hz semantics and backwards compatibility with mapping inputs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence
import numpy as np


@dataclass(frozen=True)
class CompactRawChunk:
    """Immutable compact NumPy arrays for one raw time range `[start_ts, end_ts)`."""

    start_ts: int
    end_ts: int
    hr_ts: np.ndarray    # int64, sorted ascending
    hr_bpm: np.ndarray   # float32
    grav_ts: np.ndarray  # int64, sorted ascending
    grav_x: np.ndarray   # float32
    grav_y: np.ndarray   # float32
    grav_z: np.ndarray   # float32
    rr_ts: np.ndarray    # int64, sorted by (ts, seq)
    rr_seq: np.ndarray   # int16
    rr_ms: np.ndarray    # int32
    skin_temp_ts: np.ndarray = field(
        default_factory=lambda: np.empty(0, dtype=np.int64)
    )
    skin_temp_raw: np.ndarray = field(
        default_factory=lambda: np.empty(0, dtype=np.int32)
    )
    spo2_u86_ts: np.ndarray = field(
        default_factory=lambda: np.empty(0, dtype=np.int64)
    )
    spo2_u86_val: np.ndarray = field(
        default_factory=lambda: np.empty(0, dtype=np.int16)
    )

    @classmethod
    def empty(cls, start_ts: int, end_ts: int) -> "CompactRawChunk":
        return cls(
            start_ts=start_ts,
            end_ts=end_ts,
            hr_ts=np.empty(0, dtype=np.int64),
            hr_bpm=np.empty(0, dtype=np.float32),
            grav_ts=np.empty(0, dtype=np.int64),
            grav_x=np.empty(0, dtype=np.float32),
            grav_y=np.empty(0, dtype=np.float32),
            grav_z=np.empty(0, dtype=np.float32),
            rr_ts=np.empty(0, dtype=np.int64),
            rr_seq=np.empty(0, dtype=np.int16),
            rr_ms=np.empty(0, dtype=np.int32),
            skin_temp_ts=np.empty(0, dtype=np.int64),
            skin_temp_raw=np.empty(0, dtype=np.int32),
            spo2_u86_ts=np.empty(0, dtype=np.int64),
            spo2_u86_val=np.empty(0, dtype=np.int16),
        )


class DenseHRStream:
    """Dense 1 Hz HR view backed by a single float32 NumPy array (`NaN` = missing)."""

    __slots__ = ("start_ts", "values")

    def __init__(self, start_ts: int, values: np.ndarray) -> None:
        self.start_ts = int(start_ts)
        self.values = values

    @property
    def end_ts(self) -> int:
        return self.start_ts + int(self.values.shape[0])

    def __bool__(self) -> bool:
        return bool(self.values.size > 0 and np.any(~np.isnan(self.values)))

    def __contains__(self, ts: object) -> bool:
        if not isinstance(ts, (int, np.integer)):
            return False
        idx = int(ts) - self.start_ts
        if idx < 0 or idx >= self.values.shape[0]:
            return False
        return not bool(np.isnan(self.values[idx]))

    def __getitem__(self, ts: int) -> float:
        idx = int(ts) - self.start_ts
        if idx < 0 or idx >= self.values.shape[0]:
            raise KeyError(ts)
        val = float(self.values[idx])
        if np.isnan(val):
            raise KeyError(ts)
        return val

    def slice_array(self, lo_ts: int, hi_ts: int) -> np.ndarray:
        """Return a 1D float32 array for `[lo_ts, hi_ts)` (`NaN` outside coverage)."""
        length = max(0, int(hi_ts) - int(lo_ts))
        if length == 0:
            return np.empty(0, dtype=np.float32)
        if lo_ts >= self.start_ts and hi_ts <= self.end_ts:
            return self.values[lo_ts - self.start_ts : hi_ts - self.start_ts]
        out = np.full(length, np.nan, dtype=np.float32)
        ov_lo = max(int(lo_ts), self.start_ts)
        ov_hi = min(int(hi_ts), self.end_ts)
        if ov_hi > ov_lo:
            out[ov_lo - lo_ts : ov_hi - lo_ts] = self.values[
                ov_lo - self.start_ts : ov_hi - self.start_ts
            ]
        return out

    def masked_worn(self, unworn_mask_epochs: np.ndarray, epoch_start_ts: int, epoch_sec: int = 30) -> "DenseHRStream":
        """Return a new DenseHRStream with unworn epochs masked to NaN (or self if all worn)."""
        if unworn_mask_epochs.size == 0 or not bool(np.any(unworn_mask_epochs)):
            return self
        out = self.values.copy()
        n_len = out.shape[0]
        unworn_indices = np.flatnonzero(unworn_mask_epochs)
        for ep_idx in unworn_indices:
            ep_lo = epoch_start_ts + int(ep_idx) * epoch_sec - self.start_ts
            ep_hi = ep_lo + epoch_sec
            if ep_hi <= 0 or ep_lo >= n_len:
                continue
            out[max(0, ep_lo) : min(n_len, ep_hi)] = np.nan
        return DenseHRStream(self.start_ts, out)

    @classmethod
    def from_mapping(cls, hr_by_sec: Mapping[int, float], start_ts: int, end_ts: int) -> "DenseHRStream":
        if isinstance(hr_by_sec, cls):
            if hr_by_sec.start_ts <= start_ts and hr_by_sec.end_ts >= end_ts:
                return cls(start_ts, hr_by_sec.slice_array(start_ts, end_ts))
            return cls(start_ts, hr_by_sec.slice_array(start_ts, end_ts))
        length = max(0, int(end_ts) - int(start_ts))
        arr = np.full(length, np.nan, dtype=np.float32)
        if length == 0 or not hr_by_sec:
            return cls(start_ts, arr)
        lo = int(start_ts)
        hi = int(end_ts)
        for ts, val in hr_by_sec.items():
            if lo <= ts < hi:
                arr[ts - lo] = float(val)
        return cls(lo, arr)

    @classmethod
    def from_chunks(cls, chunks: Sequence[CompactRawChunk], start_ts: int, end_ts: int) -> "DenseHRStream":
        lo = int(start_ts)
        hi = int(end_ts)
        length = max(0, hi - lo)
        arr = np.full(length, np.nan, dtype=np.float32)
        if length == 0:
            return cls(lo, arr)
        for ch in chunks:
            if ch.hr_ts.size == 0 or ch.end_ts <= lo or ch.start_ts >= hi:
                continue
            i0 = int(np.searchsorted(ch.hr_ts, lo, side="left"))
            i1 = int(np.searchsorted(ch.hr_ts, hi, side="left"))
            if i1 > i0:
                idx = ch.hr_ts[i0:i1] - lo
                arr[idx] = ch.hr_bpm[i0:i1]
        return cls(lo, arr)


class DenseGravStream:
    """Dense 1 Hz gravity view backed by a single float32 `(N, 3)` array (`NaN` = missing)."""

    __slots__ = ("start_ts", "xyz")

    def __init__(self, start_ts: int, xyz: np.ndarray) -> None:
        self.start_ts = int(start_ts)
        self.xyz = xyz

    @property
    def end_ts(self) -> int:
        return self.start_ts + int(self.xyz.shape[0])

    def __bool__(self) -> bool:
        return bool(self.xyz.shape[0] > 0 and np.any(~np.isnan(self.xyz[:, 0])))

    def __contains__(self, ts: object) -> bool:
        if not isinstance(ts, (int, np.integer)):
            return False
        idx = int(ts) - self.start_ts
        if idx < 0 or idx >= self.xyz.shape[0]:
            return False
        return not bool(np.isnan(self.xyz[idx, 0]))

    def __getitem__(self, ts: int) -> tuple[float, float, float]:
        idx = int(ts) - self.start_ts
        if idx < 0 or idx >= self.xyz.shape[0]:
            raise KeyError(ts)
        row = self.xyz[idx]
        if np.isnan(row[0]):
            raise KeyError(ts)
        return (float(row[0]), float(row[1]), float(row[2]))

    def slice_array(self, lo_ts: int, hi_ts: int) -> np.ndarray:
        """Return a float32 `(hi_ts - lo_ts, 3)` array (`NaN` outside coverage)."""
        length = max(0, int(hi_ts) - int(lo_ts))
        if length == 0:
            return np.empty((0, 3), dtype=np.float32)
        if lo_ts >= self.start_ts and hi_ts <= self.end_ts:
            return self.xyz[lo_ts - self.start_ts : hi_ts - self.start_ts]
        out = np.full((length, 3), np.nan, dtype=np.float32)
        ov_lo = max(int(lo_ts), self.start_ts)
        ov_hi = min(int(hi_ts), self.end_ts)
        if ov_hi > ov_lo:
            out[ov_lo - lo_ts : ov_hi - lo_ts] = self.xyz[
                ov_lo - self.start_ts : ov_hi - self.start_ts
            ]
        return out

    @classmethod
    def from_mapping(
        cls,
        grav_by_sec: Mapping[int, tuple[float, float, float]],
        start_ts: int,
        end_ts: int,
    ) -> "DenseGravStream":
        if isinstance(grav_by_sec, cls):
            return cls(start_ts, grav_by_sec.slice_array(start_ts, end_ts))
        lo = int(start_ts)
        hi = int(end_ts)
        length = max(0, hi - lo)
        arr = np.full((length, 3), np.nan, dtype=np.float32)
        if length == 0 or not grav_by_sec:
            return cls(lo, arr)
        for ts, (x, y, z) in grav_by_sec.items():
            if lo <= ts < hi:
                i = ts - lo
                arr[i, 0] = float(x)
                arr[i, 1] = float(y)
                arr[i, 2] = float(z)
        return cls(lo, arr)

    @classmethod
    def from_chunks(cls, chunks: Sequence[CompactRawChunk], start_ts: int, end_ts: int) -> "DenseGravStream":
        lo = int(start_ts)
        hi = int(end_ts)
        length = max(0, hi - lo)
        arr = np.full((length, 3), np.nan, dtype=np.float32)
        if length == 0:
            return cls(lo, arr)
        for ch in chunks:
            if ch.grav_ts.size == 0 or ch.end_ts <= lo or ch.start_ts >= hi:
                continue
            i0 = int(np.searchsorted(ch.grav_ts, lo, side="left"))
            i1 = int(np.searchsorted(ch.grav_ts, hi, side="left"))
            if i1 > i0:
                idx = ch.grav_ts[i0:i1] - lo
                arr[idx, 0] = ch.grav_x[i0:i1]
                arr[idx, 1] = ch.grav_y[i0:i1]
                arr[idx, 2] = ch.grav_z[i0:i1]
        return cls(lo, arr)


class CompactRRStream:
    """Compact sorted NumPy view of RR intervals (`ts`, `seq`, `rr_ms`)."""

    __slots__ = ("ts", "seq", "rr_ms")

    def __init__(self, ts: np.ndarray, seq: np.ndarray, rr_ms: np.ndarray) -> None:
        self.ts = ts
        self.seq = seq
        self.rr_ms = rr_ms

    def __len__(self) -> int:
        return int(self.ts.shape[0])

    def __bool__(self) -> bool:
        return int(self.ts.shape[0]) > 0

    def slice_bounds(self, lo_ts: int, hi_ts_exclusive: int) -> tuple[int, int]:
        if self.ts.size == 0 or hi_ts_exclusive <= lo_ts:
            return 0, 0
        i0 = int(np.searchsorted(self.ts, lo_ts, side="left"))
        i1 = int(np.searchsorted(self.ts, hi_ts_exclusive, side="left"))
        return i0, i1

    def count_inclusive(self, lo_ts: int, hi_ts: int) -> int:
        i0, i1 = self.slice_bounds(lo_ts, hi_ts + 1)
        return max(0, i1 - i0)

    def slice_arrays(self, lo_ts: int, hi_ts_exclusive: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        i0, i1 = self.slice_bounds(lo_ts, hi_ts_exclusive)
        return self.ts[i0:i1], self.seq[i0:i1], self.rr_ms[i0:i1]

    @classmethod
    def empty(cls) -> "CompactRRStream":
        return cls(
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int16),
            np.empty(0, dtype=np.int32),
        )

    @classmethod
    def from_chunks(cls, chunks: Sequence[CompactRawChunk], lo_ts: int, hi_ts: int) -> "CompactRRStream":
        ts_parts: list[np.ndarray] = []
        seq_parts: list[np.ndarray] = []
        ms_parts: list[np.ndarray] = []
        for ch in chunks:
            if ch.rr_ts.size == 0 or ch.end_ts <= lo_ts or ch.start_ts >= hi_ts:
                continue
            i0 = int(np.searchsorted(ch.rr_ts, lo_ts, side="left"))
            i1 = int(np.searchsorted(ch.rr_ts, hi_ts, side="left"))
            if i1 > i0:
                ts_parts.append(ch.rr_ts[i0:i1])
                seq_parts.append(ch.rr_seq[i0:i1])
                ms_parts.append(ch.rr_ms[i0:i1])
        if not ts_parts:
            return cls.empty()
        if len(ts_parts) == 1:
            return cls(ts_parts[0], seq_parts[0], ms_parts[0])
        return cls(
            np.concatenate(ts_parts),
            np.concatenate(seq_parts),
            np.concatenate(ms_parts),
        )


class RawChunkLoader(Protocol):
    """Read-only raw stream chunk provider for `[lo_ts, hi_ts)` UTC epoch seconds."""

    def load_chunk(self, lo_ts: int, hi_ts: int) -> CompactRawChunk: ...


class SlidingRawBuffer:
    """Bounded-memory sliding cache holding at most a few UTC days of CompactRawChunks.

    Evicts stale UTC days before fetching new ones so each UTC day is loaded from the
    database at most once while peak raw-stream memory stays O(1 chunk) (~12-16 MiB).
    """

    def __init__(self, loader: RawChunkLoader, chunk_sec: int = 86400) -> None:
        self._loader = loader
        self._chunk_sec = int(chunk_sec)
        self._chunks: dict[int, CompactRawChunk] = {}

    def _window_chunks(self, lo_ts: int, hi_ts: int) -> list[CompactRawChunk]:
        lo_slot = int(lo_ts) // self._chunk_sec
        hi_slot = (int(hi_ts) - 1) // self._chunk_sec

        # Evict slots strictly before lo_slot BEFORE allocating new ones
        stale_slots = [slot for slot in self._chunks if slot < lo_slot]
        for slot in stale_slots:
            del self._chunks[slot]

        window_chunks: list[CompactRawChunk] = []
        for slot in range(lo_slot, hi_slot + 1):
            ch = self._chunks.get(slot)
            if ch is None:
                c_lo = slot * self._chunk_sec
                c_hi = c_lo + self._chunk_sec
                ch = self._loader.load_chunk(c_lo, c_hi)
                self._chunks[slot] = ch
            window_chunks.append(ch)
        return window_chunks

    def get_window(
        self,
        lo_ts: int,
        hi_ts: int,
    ) -> tuple[DenseHRStream, DenseGravStream, CompactRRStream]:
        if hi_ts <= lo_ts:
            return (
                DenseHRStream(lo_ts, np.empty(0, dtype=np.float32)),
                DenseGravStream(lo_ts, np.empty((0, 3), dtype=np.float32)),
                CompactRRStream.empty(),
            )
        window_chunks = self._window_chunks(lo_ts, hi_ts)

        return (
            DenseHRStream.from_chunks(window_chunks, lo_ts, hi_ts),
            DenseGravStream.from_chunks(window_chunks, lo_ts, hi_ts),
            CompactRRStream.from_chunks(window_chunks, lo_ts, hi_ts),
        )

    def get_wave_b_window(
        self,
        lo_ts: int,
        hi_ts: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Return `(skin_temp_ts, skin_temp_raw, spo2_u86_ts, spo2_u86_val)` for `[lo_ts, hi_ts)`."""
        empty = (
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int32),
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int16),
        )
        if hi_ts <= lo_ts:
            return empty
        window_chunks = self._window_chunks(lo_ts, hi_ts)

        def _collect(
            ts_attr: str,
            val_attr: str,
            val_dtype: Any,
        ) -> tuple[np.ndarray, np.ndarray]:
            ts_parts: list[np.ndarray] = []
            val_parts: list[np.ndarray] = []
            for ch in window_chunks:
                ts_arr = getattr(ch, ts_attr)
                if ts_arr.size == 0:
                    continue
                i0 = int(np.searchsorted(ts_arr, lo_ts, side="left"))
                i1 = int(np.searchsorted(ts_arr, hi_ts, side="left"))
                if i1 > i0:
                    ts_parts.append(ts_arr[i0:i1])
                    val_parts.append(getattr(ch, val_attr)[i0:i1])
            if not ts_parts:
                return (
                    np.empty(0, dtype=np.int64),
                    np.empty(0, dtype=val_dtype),
                )
            if len(ts_parts) == 1:
                return ts_parts[0], val_parts[0].astype(val_dtype, copy=False)
            return (
                np.concatenate(ts_parts).astype(np.int64, copy=False),
                np.concatenate(val_parts).astype(val_dtype, copy=False),
            )

        skin_ts, skin_raw = _collect("skin_temp_ts", "skin_temp_raw", np.int32)
        spo2_ts, spo2_val = _collect("spo2_u86_ts", "spo2_u86_val", np.int16)
        return skin_ts, skin_raw, spo2_ts, spo2_val

    def clear(self) -> None:
        self._chunks.clear()


def encode_sri_grid_rle(grid: Sequence[int | None]) -> str:
    """Losslessly run-length-encode a 24h 30s binary sleep/wake/unknown grid."""
    if not grid:
        return ""
    parts: list[str] = []
    cur_sym = "1" if grid[0] == 1 else ("0" if grid[0] == 0 else "?")
    cur_cnt = 1
    for val in grid[1:]:
        sym = "1" if val == 1 else ("0" if val == 0 else "?")
        if sym == cur_sym:
            cur_cnt += 1
        else:
            parts.append(f"{cur_sym}{cur_cnt}")
            cur_sym = sym
            cur_cnt = 1
    parts.append(f"{cur_sym}{cur_cnt}")
    return ",".join(parts)


def decode_sri_grid_rle(rle: str | None, expected_len: int = 2880) -> list[int | None] | None:
    """Decode an RLE string produced by `encode_sri_grid_rle`, returning None if invalid."""
    if not rle or not isinstance(rle, str):
        return None
    out: list[int | None] = []
    for token in rle.split(","):
        if len(token) < 2:
            return None
        sym = token[0]
        try:
            cnt = int(token[1:])
        except ValueError:
            return None
        if cnt < 0:
            return None
        if sym == "1":
            val: int | None = 1
        elif sym == "0":
            val = 0
        elif sym == "?":
            val = None
        else:
            return None
        out.extend([val] * cnt)
        if len(out) > expected_len:
            return None
    if len(out) != expected_len:
        return None
    return out
