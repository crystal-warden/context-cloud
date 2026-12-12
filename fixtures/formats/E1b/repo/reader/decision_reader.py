"""Runs the frame decision program and reads what it prints.

`batch` decides a list of frames at once and `Stream` keeps one process open and decides frames one at a time.
"""
from __future__ import annotations

import hashlib
import struct
import subprocess
from pathlib import Path
from typing import Iterable, List, NamedTuple, Optional, Tuple

from . import frames as fr

HERE = Path(__file__).resolve().parent
DEVICE = HERE.parent / "device"
SOURCES = (DEVICE / "frame_batch.c", DEVICE / "frame_types.h")


class FrameDecision(NamedTuple):
    outcome: int
    reason: int
    edge: int
    cause: int
    emitted: int
    request_id: int
    cmd: int
    hclass: int
    arg0: int
    arg1: int
    name_len: int
    data_len: int
    handle: int
    image_index: int
    src_port: int
    src_ip: int

    def reading(self):
        """The decided fields a receipt is rebuilt from."""
        return {"version": 1, "cmd": self.cmd, "hclass": self.hclass, "arg0": self.arg0, "arg1": self.arg1}


def build(out_dir: Path) -> Path:
    """Compile frame_batch into `out_dir`, named by a digest of its sources so a stale binary is never used."""
    digest = hashlib.sha256(b"".join(path.read_bytes() for path in SOURCES)).hexdigest()[:16]
    binary = Path(out_dir) / f"frame_batch-{digest}"
    if not binary.exists():
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        subprocess.run(["cc", "-O2", "-std=gnu11", "-Wall", "-I", str(DEVICE), "-o", str(binary), str(SOURCES[0])],
                       check=True)
    return binary


def _frames(frames: Iterable[bytes]) -> bytes:
    return b"".join(struct.pack("<I", len(frame)) + frame for frame in frames)


def _parse(line: str) -> FrameDecision:
    return FrameDecision(*(int(part) for part in line.split()))


def _args(binary, image_index):
    return [str(binary), "--image-index", str(image_index)]


def parse_counters(stderr: str) -> Optional[Tuple[int, int, int, int]]:
    """The `counters <other> <allow> <drop> <unused>` line frame_batch prints at the end, or None."""
    for line in reversed(stderr.splitlines()):
        if line.startswith("counters "):
            parts = line.split()[1:]
            if len(parts) == 4:
                return tuple(int(part) for part in parts)
    return None


def batch(binary: Path, frames: List[bytes], *, image_index: int = 1, counters: list = None) -> List[FrameDecision]:
    done = subprocess.run(_args(binary, image_index), input=_frames(frames), capture_output=True, check=True)
    rows = [_parse(line) for line in done.stdout.decode().splitlines()]
    if len(rows) != len(frames):
        raise RuntimeError(f"frame_batch decided {len(rows)} of {len(frames)} frames: {done.stderr.decode()[-500:]}")
    if counters is not None:
        counters.append(parse_counters(done.stderr.decode()))
    return rows


class Stream:
    def __init__(self, binary: Path, image_index: int = 1):
        self.proc = subprocess.Popen(_args(binary, image_index), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     bufsize=0)

    def decide(self, frame: bytes) -> FrameDecision:
        self.proc.stdin.write(_frames([frame]))
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("frame_batch stream ended")
        return _parse(line.decode())
