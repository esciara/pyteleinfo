"""Tests for teleinfo.serial_reader."""

from unittest.mock import MagicMock

import pytest
import serialx
from hamcrest import assert_that, equal_to

from teleinfo.serial_reader import read_frame
from teleinfo.settings import TeleinfoSettings


# ── fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def mock_serial(mocker):
    """Patch serialx.serial_for_url and return (mock_factory, mock_ser_instance)."""
    mock_factory = mocker.patch("teleinfo.serial_reader.serialx.serial_for_url")
    mock_ser = MagicMock()
    mock_factory.return_value.__enter__.return_value = mock_ser
    mock_factory.return_value.__exit__.return_value = False
    return mock_factory, mock_ser


@pytest.fixture
def frozen_time(mocker):
    """Return a controllable monotonic clock."""
    return mocker.patch("teleinfo.serial_reader.time.monotonic")


# ── helpers ─────────────────────────────────────────────────────────────────


def _bytes_to_reads(data: bytes) -> list[bytes]:
    """Convert a bytes object to a list of single-byte read results."""
    return [bytes([b]) for b in data]


MINIMAL_FRAME = b"\x02\nADCO 050022120078 2\r\x03"


# ── happy path ──────────────────────────────────────────────────────────────


def test_read_frame_returns_complete_frame(mock_serial):
    _, mock_ser = mock_serial
    # Two junk bytes before STX, then the frame
    mock_ser.read.side_effect = [b"\x01", b"\xff"] + _bytes_to_reads(MINIMAL_FRAME)

    result = read_frame("/dev/ttyUSB0")

    assert_that(result, equal_to(MINIMAL_FRAME))


def test_read_frame_uses_default_settings(mock_serial):
    mock_factory, mock_ser = mock_serial
    mock_ser.read.side_effect = _bytes_to_reads(MINIMAL_FRAME)

    read_frame("/dev/ttyUSB0")

    mock_factory.assert_called_once_with(
        "/dev/ttyUSB0",
        baudrate=1200,
        byte_size=serialx.SEVENBITS,
        parity=serialx.PARITY_EVEN,
        stopbits=serialx.STOPBITS_ONE,
        rtscts=True,
        read_timeout=5.0,
    )


def test_read_frame_uses_custom_settings(mock_serial):
    mock_factory, mock_ser = mock_serial
    mock_ser.read.side_effect = _bytes_to_reads(MINIMAL_FRAME)
    settings = TeleinfoSettings(timeout=10.0)

    read_frame("/dev/ttyUSB0", settings=settings)

    _, kwargs = mock_factory.call_args
    assert_that(kwargs["read_timeout"], equal_to(10.0))


# ── corrupt frames ──────────────────────────────────────────────────────────


# Start of one frame joined to the middle of another
TRUNCATED_FRAME = b"\x02\nADCO 0500PP 02830 .\r\x03"
NON_ASCII_FRAME = b"\x02\nADCO 05002212\xff078 2\r\x03"
# Checksum character lost, but the separator in its place happens to be a valid checksum
MISSING_CHECKSUM_FRAME = b"\x02\nHCHC 0123D4 \r\x03"


@pytest.mark.parametrize(
    "corrupt_frame",
    [TRUNCATED_FRAME, NON_ASCII_FRAME, MISSING_CHECKSUM_FRAME],
    ids=["truncated", "non_ascii", "missing_checksum"],
)
def test_read_frame_reads_another_frame_when_first_is_corrupt(mock_serial, corrupt_frame):
    mock_factory, mock_ser = mock_serial
    mock_ser.read.side_effect = _bytes_to_reads(corrupt_frame + MINIMAL_FRAME)

    result = read_frame("/dev/ttyUSB0")

    assert_that(result, equal_to(MINIMAL_FRAME))
    mock_factory.assert_called_once()


def test_read_frame_returns_second_frame_when_both_are_corrupt(mock_serial):
    _, mock_ser = mock_serial
    # The third frame must not be read
    mock_ser.read.side_effect = _bytes_to_reads(TRUNCATED_FRAME + NON_ASCII_FRAME + MINIMAL_FRAME)

    result = read_frame("/dev/ttyUSB0")

    assert_that(result, equal_to(NON_ASCII_FRAME))


def test_read_frame_raises_timeout_when_no_frame_follows_a_corrupt_one(mock_serial):
    _, mock_ser = mock_serial
    mock_ser.read.side_effect = _bytes_to_reads(TRUNCATED_FRAME) + [b""]

    with pytest.raises(TimeoutError, match="No data received from serial port"):
        read_frame("/dev/ttyUSB0")


def test_read_frame_gives_the_second_frame_its_own_deadline(mock_serial, mocker):
    _, mock_ser = mock_serial
    now = 0.0
    reads = iter(_bytes_to_reads(TRUNCATED_FRAME + MINIMAL_FRAME))

    def read(_size):
        # 0.15 s per byte: each frame fits in the 5 s timeout, both together do not
        nonlocal now
        now += 0.15
        return next(reads)

    mocker.patch("teleinfo.serial_reader.time.monotonic", side_effect=lambda: now)
    mock_ser.read.side_effect = read

    assert_that(read_frame("/dev/ttyUSB0"), equal_to(MINIMAL_FRAME))


# ── timeout cases ───────────────────────────────────────────────────────────


def test_read_frame_raises_timeout_waiting_for_stx(mock_serial, frozen_time):
    _, mock_ser = mock_serial
    # monotonic: t0=0 (for deadline calc), then t0+6 (past 5s deadline)
    frozen_time.side_effect = [0.0, 6.0]
    mock_ser.read.side_effect = [b"\x01"]

    with pytest.raises(TimeoutError, match="Overall timeout waiting for STX"):
        read_frame("/dev/ttyUSB0")


def test_read_frame_raises_timeout_waiting_for_etx(mock_serial, frozen_time):
    _, mock_ser = mock_serial
    # t0=0 (deadline=5), t0+0.1 (STX check passes), t0+6 (past deadline)
    frozen_time.side_effect = [0.0, 0.1, 6.0]
    mock_ser.read.side_effect = [b"\x02", b"\n"]

    with pytest.raises(TimeoutError, match="Overall timeout waiting for ETX"):
        read_frame("/dev/ttyUSB0")


# ── no-data cases ──────────────────────────────────────────────────────────


def test_read_frame_raises_timeout_on_empty_read_before_stx(mock_serial):
    _, mock_ser = mock_serial
    mock_ser.read.return_value = b""

    with pytest.raises(TimeoutError, match="No data received from serial port"):
        read_frame("/dev/ttyUSB0")


def test_read_frame_raises_timeout_on_empty_read_after_stx(mock_serial):
    _, mock_ser = mock_serial
    mock_ser.read.side_effect = [b"\x02", b""]

    with pytest.raises(TimeoutError, match="Incomplete frame: no ETX received"):
        read_frame("/dev/ttyUSB0")


# ── port-open error propagation ────────────────────────────────────────────


def test_read_frame_propagates_missing_device_error(mocker):
    mocker.patch(
        "teleinfo.serial_reader.serialx.serial_for_url",
        side_effect=FileNotFoundError(2, "No such file or directory", "/dev/ttyUSB0"),
    )

    with pytest.raises(OSError):
        read_frame("/dev/ttyUSB0")


# ── recorded frame round-trip ──────────────────────────────────────────────


RECORDED_FRAME = (
    b"\x02\nADCO 021861348497 L\r\nOPTARIF BBR( S\r\nISOUSC 30 9\r"
    b"\nBBRHCJB 018328702 <\r\nBBRHPJB 023739545 P\r\nBBRHCJW 001466099 U\r"
    b"\nBBRHPJW 002132883 Z\r\nBBRHCJR 000860118 E\r\nBBRHPJR 000844115 Q\r"
    b"\nPTEC HCJB C\r\nDEMAIN ROUG +\r\nIINST 012 Z\r\nIMAX 090 H\r"
    b"\nPAPP 02830 .\r\nHHPHC A ,\r\nMOTDETAT 000000 B\r\x03"
)


def test_read_frame_with_recorded_frame(mock_serial):
    _, mock_ser = mock_serial
    mock_ser.read.side_effect = _bytes_to_reads(RECORDED_FRAME)

    result = read_frame("/dev/ttyUSB0")

    assert_that(result, equal_to(RECORDED_FRAME))
