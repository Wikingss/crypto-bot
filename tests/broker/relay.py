"""The terminal's end of the pipe on which the real `MetaTrader5` package asks its questions. Windows only.

    python relay.py PIPE

The package stops the whole process that has asked, so the answers have to come from another one: this. It
knows nothing about trading. Its parent writes to its standard input what it shall answer, and reads from
its standard output what it has heard. Every message there has its length in front and a letter first, and
every one is answered, so that the parent never asks the package before the answer lies ready:

    A  command, status, data    the answer to every question with this command from now on
    H                           which questions have come since the last time?
    X                           die when the next question has come, like a terminal that breaks down

The package writes `length, command, data` and expects `length, command, status, data`; a status below zero
is the number of an error.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
from typing import Any, BinaryIO

_DUPLEX, _BYTES, _WAIT, _ONE, _ROOM = 3, 0, 0, 1, 1 << 20
_ALREADY_CONNECTED = 535


def frame(data: bytes) -> bytes:
    return struct.pack("<I", len(data)) + data


def frames(data: bytes) -> list[bytes]:
    found = []
    while data:
        size = struct.unpack_from("<I", data)[0]
        found.append(data[4 : 4 + size])
        data = data[4 + size :]
    return found


def receive(stream: BinaryIO) -> bytes:
    size = stream.read(4)
    return stream.read(struct.unpack("<I", size)[0]) if len(size) == 4 else b""


def say(data: bytes) -> None:
    sys.stdout.buffer.write(frame(data))
    sys.stdout.buffer.flush()


class Relay:
    def __init__(self, name: str) -> None:
        self._kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
        self._kernel.CreateNamedPipeW.restype = ctypes.c_void_p
        self._answers: dict[int, bytes] = {}
        self._heard: list[bytes] = []
        self._dies = False
        handle = self._kernel.CreateNamedPipeW(name, _DUPLEX, _BYTES | _WAIT, _ONE, _ROOM, _ROOM, 0, None)
        if handle == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_last_error(), name)  # type: ignore[attr-defined,unused-ignore]
        self._pipe = ctypes.c_void_p(handle)

    def serve(self) -> None:
        while True:
            connected = self._kernel.ConnectNamedPipe(self._pipe, None)
            if connected or ctypes.get_last_error() == _ALREADY_CONNECTED:  # type: ignore[attr-defined,unused-ignore]
                while (size := self._read(4)) and (question := self._read(struct.unpack("<I", size)[0])):
                    self._hear(question)
            self._kernel.DisconnectNamedPipe(self._pipe)

    def _hear(self, question: bytes) -> None:
        if self._dies:
            os._exit(1)
        self._heard.append(question)
        command = question[:4]
        answer = self._answers.get(struct.unpack("<I", command)[0], struct.pack("<i", -1))
        self._write(frame(command + answer))

    def obey(self, order: bytes) -> None:
        kind, rest = order[:1], order[1:]
        reply = b""
        if kind == b"A":
            self._answers[struct.unpack_from("<I", rest)[0]] = rest[4:]
        elif kind == b"H":
            heard, self._heard = self._heard, []
            reply = b"".join(map(frame, heard))
        elif kind == b"X":
            self._dies = True
        say(reply)

    def _read(self, size: int) -> bytes:
        found = b""
        while len(found) < size:
            part, got = ctypes.create_string_buffer(size - len(found)), ctypes.c_ulong()
            if (
                not self._kernel.ReadFile(self._pipe, part, len(part), ctypes.byref(got), None)
                or not got.value
            ):
                return b""
            found += part.raw[: got.value]
        return found

    def _write(self, data: bytes) -> None:
        self._kernel.WriteFile(self._pipe, data, len(data), ctypes.byref(ctypes.c_ulong()), None)


if __name__ == "__main__":
    relay = Relay(sys.argv[1])
    threading.Thread(target=relay.serve, daemon=True).start()
    say(b"ready")
    while order := receive(sys.stdin.buffer):
        relay.obey(order)
    os._exit(0)
