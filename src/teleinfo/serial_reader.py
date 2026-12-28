"""Synchronous Teleinfo serial frame reader."""

from __future__ import annotations

import time

import serialx

from .codec import decode
from .const import ENCODING, ETX_TOKEN, STX_TOKEN
from .exceptions import TeleinfoDecodingError
from .settings import TeleinfoSettings


def read_frame(port: str, settings: TeleinfoSettings | None = None) -> bytes:
    """Open *port* and read one complete Teleinfo frame synchronously.

    Bytes before STX are silently discarded. If the frame cannot be decoded,
    one more frame is read from the same open port and returned without being
    checked, so :func:`~teleinfo.codec.decode` can still raise on it.

    Each frame read has its own deadline of ``settings.timeout`` seconds, so
    the call can take up to twice that long.

    Args:
        port: Serial device path (e.g. ``"/dev/ttyUSB0"``) or any URL
            understood by :func:`serialx.serial_for_url`.
        settings: Serial and timeout configuration. Defaults to
            :class:`~teleinfo.settings.TeleinfoSettings` when ``None``.

    Returns:
        Raw frame bytes from STX through ETX (inclusive).

    Raises:
        TimeoutError: Deadline exceeded waiting for STX/ETX, or no data received.
        OSError: Port-open or I/O failures (propagated directly). A missing
            device raises :class:`FileNotFoundError`.
    """
    if settings is None:
        settings = TeleinfoSettings()

    with serialx.serial_for_url(
        port,
        baudrate=settings.baudrate,
        byte_size=settings.bytesize,
        parity=settings.parity,
        stopbits=settings.stopbits,
        rtscts=settings.rtscts,
        read_timeout=settings.timeout,
    ) as ser:
        frame = _read_raw_frame(ser, settings.timeout)
        try:
            decode(frame)
        except (TeleinfoDecodingError, UnicodeDecodeError):
            # The first frame after opening the port can be truncated.
            frame = _read_raw_frame(ser, settings.timeout)

    return frame


def _read_raw_frame(ser: serialx.BaseSerial, timeout: float) -> bytes:
    """Read from STX through ETX, without validating the content."""
    stx = STX_TOKEN.encode(ENCODING)
    etx = ETX_TOKEN.encode(ENCODING)
    deadline = time.monotonic() + timeout

    # Read until we find STX (start of frame)
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("Overall timeout waiting for STX")
        byte = ser.read(1)
        if not byte:
            raise TimeoutError("No data received from serial port")
        if byte == stx:
            break

    # Read until ETX (end of frame)
    frame = bytearray(stx)
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("Overall timeout waiting for ETX")
        byte = ser.read(1)
        if not byte:
            raise TimeoutError("Incomplete frame: no ETX received")
        frame.append(byte[0])
        if byte == etx:
            break

    return bytes(frame)
