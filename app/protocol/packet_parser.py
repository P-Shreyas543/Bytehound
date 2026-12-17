"""Generic framed-packet and Modbus RTU parsers."""

from __future__ import annotations

import abc
import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import crc as crc_mod
from ..decoder.types import ProtocolConfig

_LOG = logging.getLogger("bytehound.protocol.parser")

# Hard cap on per-parser receive buffer growth. A stream that never matches the
# expected framing pattern (wrong baud rate, disconnected garbage, malicious
# input) would otherwise grow the buffer without bound. When the cap is hit we
# drop the oldest bytes and keep the most-recent tail, which preserves any
# partial frame that may be in flight at the trim boundary.
_MAX_BUFFER_BYTES = 1_000_000
_BUFFER_TAIL_BYTES = 4096  # how many recent bytes to keep when trimming


LENGTH_MEANINGS = ("payload_only", "frame_total", "header_to_crc", "payload_plus_crc")
CRC_COVERAGES = ("header_to_payload", "frame_id_to_payload", "payload_only", "full_frame")
ESCAPE_MODES = ("none", "slip", "hdlc", "cobs")


# ---------------------------------------------------------------------------
# Outer escape / unescape layer.
#
# An "escape mode" is applied AFTER the inner Bytehound frame is built and
# BEFORE inner parsing on RX. The inner frame is the normal
# header+fid+length+payload+CRC+footer byte sequence; the outer layer wraps
# that with delimiter bytes and escapes any special bytes that would
# otherwise be mistaken for delimiters.
#
# We support three industry-standard schemes:
#   * SLIP (RFC 1055): END=0xC0 delimits frames; ESC=0xDB; 0xC0 inside a
#     frame is encoded as DB DC, 0xDB as DB DD.
#   * HDLC byte-stuffing: flag=0x7E delimits frames; ESC=0x7D; 0x7E in
#     payload becomes 7D 5E, 0x7D becomes 7D 5D.
#   * COBS (Cheshire/Baker 1999): every 0x00 in the encoded frame is
#     stripped; a code byte prefixes each chunk pointing to the next zero;
#     a final 0x00 byte delimits frames.
# ---------------------------------------------------------------------------

_SLIP_END = 0xC0
_SLIP_ESC = 0xDB
_SLIP_ESC_END = 0xDC
_SLIP_ESC_ESC = 0xDD

_HDLC_FLAG = 0x7E
_HDLC_ESC = 0x7D
_HDLC_XOR = 0x20  # XOR mask applied to the escaped byte


def escape_frame(inner: bytes, mode: str) -> bytes:
    """Return the on-wire byte sequence for ``inner`` under ``mode``.

    Empty input is allowed (some schemes produce a keepalive on empty input);
    callers that don't want keepalives must check before calling.
    """
    if mode == "none":
        return inner
    if mode == "slip":
        out = bytearray([_SLIP_END])
        for b in inner:
            if b == _SLIP_END:
                out.extend((_SLIP_ESC, _SLIP_ESC_END))
            elif b == _SLIP_ESC:
                out.extend((_SLIP_ESC, _SLIP_ESC_ESC))
            else:
                out.append(b)
        out.append(_SLIP_END)
        return bytes(out)
    if mode == "hdlc":
        out = bytearray([_HDLC_FLAG])
        for b in inner:
            if b == _HDLC_FLAG or b == _HDLC_ESC:
                out.append(_HDLC_ESC)
                out.append(b ^ _HDLC_XOR)
            else:
                out.append(b)
        out.append(_HDLC_FLAG)
        return bytes(out)
    if mode == "cobs":
        return _cobs_encode(inner) + b"\x00"
    raise ValueError(f"Unsupported escape_mode: {mode!r}")


def _cobs_encode(data: bytes) -> bytes:
    """Standard COBS encode (no trailing delimiter — the caller appends 0x00)."""
    out = bytearray()
    chunk = bytearray()
    for b in data:
        if b == 0:
            out.append(len(chunk) + 1)
            out.extend(chunk)
            chunk.clear()
        else:
            chunk.append(b)
            if len(chunk) == 0xFE:
                out.append(0xFF)
                out.extend(chunk)
                chunk.clear()
    out.append(len(chunk) + 1)
    out.extend(chunk)
    return bytes(out)


def _cobs_decode(data: bytes) -> bytes:
    """COBS decode of a complete frame (excluding the trailing 0x00 delimiter).

    Returns the decoded bytes, or raises ValueError if ``data`` is malformed.
    """
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        code = data[i]
        if code == 0:
            raise ValueError("unexpected zero byte inside COBS-encoded frame")
        block_len = code - 1
        if i + 1 + block_len > n:
            raise ValueError("COBS code byte points past end of frame")
        out.extend(data[i + 1 : i + 1 + block_len])
        i += 1 + block_len
        if code != 0xFF and i < n:
            out.append(0)
    return bytes(out)


@dataclass
class ParserStats:
    """Where every received byte went (Plane.md F3).

    For parsers without an escape layer the counters satisfy::

        bytes_in == frame_bytes_ok + frame_bytes_rejected
                    + discarded_bytes + overflow_bytes + buffered_bytes

    so nothing can disappear unaccounted. With SLIP / HDLC / COBS the escape
    and delimiter bytes vanish by design; the unframer's own losses (invalid
    escapes, undecodable COBS blocks, overflow) are counted separately in
    ``unframer_dropped_frames`` / ``unframer_dropped_bytes``.
    """

    bytes_in: int = 0
    frames_ok: int = 0
    frame_bytes_ok: int = 0
    frames_rejected: int = 0
    frame_bytes_rejected: int = 0
    discarded_bytes: int = 0     # skipped while resynchronising (noise)
    overflow_bytes: int = 0      # dropped because no frame fit in the buffer cap
    unframer_dropped_frames: int = 0
    unframer_dropped_bytes: int = 0

    def snapshot(self) -> "ParserStats":
        return ParserStats(**vars(self))


class _Unframer:
    """Streaming outer-layer unframer.

    Feed raw on-wire bytes via :meth:`feed`; complete inner-frame byte blobs
    are queued and returned by :meth:`extract_frames`. The unframer maintains
    just enough state to span chunk boundaries (escape pending across feeds,
    half-built frame, etc).
    """

    def __init__(self, mode: str, stats: Optional[ParserStats] = None) -> None:
        if mode not in ESCAPE_MODES:
            raise ValueError(f"Unsupported escape_mode: {mode!r}")
        self._mode = mode
        self._stats = stats if stats is not None else ParserStats()
        self._cur = bytearray()
        self._ready: list[bytes] = []
        # SLIP / HDLC: tracks whether the previous byte was the ESC marker.
        self._esc_pending = False

    def feed(self, data: bytes) -> None:
        if self._mode == "slip":
            self._feed_slip(data)
        elif self._mode == "hdlc":
            self._feed_hdlc(data)
        elif self._mode == "cobs":
            self._feed_cobs(data)
        else:
            raise ValueError(f"unframer must not be used with escape_mode={self._mode!r}")

    def extract_frames(self) -> list[bytes]:
        out = self._ready
        self._ready = []
        return out

    def _emit_current(self) -> None:
        if self._cur:
            self._ready.append(bytes(self._cur))
            self._cur.clear()

    def _drop_current(self) -> None:
        if self._cur:
            self._stats.unframer_dropped_frames += 1
            self._stats.unframer_dropped_bytes += len(self._cur)
            self._cur.clear()

    def _trim(self) -> None:
        self._stats.unframer_dropped_bytes += _trim_if_overflow(self._cur, "Unframer")

    def _feed_slip(self, data: bytes) -> None:
        for b in data:
            if b == _SLIP_END:
                self._esc_pending = False
                self._emit_current()
            elif self._esc_pending:
                if b == _SLIP_ESC_END:
                    self._cur.append(_SLIP_END)
                elif b == _SLIP_ESC_ESC:
                    self._cur.append(_SLIP_ESC)
                else:
                    # Invalid escape sequence — drop the current frame
                    self._drop_current()
                self._esc_pending = False
            elif b == _SLIP_ESC:
                self._esc_pending = True
            else:
                self._cur.append(b)
        self._trim()

    def _feed_hdlc(self, data: bytes) -> None:
        for b in data:
            if b == _HDLC_FLAG:
                if self._esc_pending:
                    self._drop_current()
                    self._esc_pending = False
                self._emit_current()
            elif self._esc_pending:
                self._cur.append(b ^ _HDLC_XOR)
                self._esc_pending = False
            elif b == _HDLC_ESC:
                self._esc_pending = True
            else:
                self._cur.append(b)
        self._trim()

    def _feed_cobs(self, data: bytes) -> None:
        for b in data:
            if b == 0:
                if self._cur:
                    try:
                        decoded = _cobs_decode(bytes(self._cur))
                    except ValueError:
                        decoded = b""
                    if decoded:
                        self._ready.append(decoded)
                        self._cur.clear()
                    else:
                        self._drop_current()
            else:
                self._cur.append(b)
        self._trim()


def encode_length_field(payload_size: int, protocol: "ProtocolConfig") -> int:
    """Return the integer to write into the length field, given a payload of
    ``payload_size`` bytes and the protocol's ``length_meaning``.

    The four supported meanings count different regions of the on-wire frame:

    * ``payload_only`` — just the payload bytes (legacy default).
    * ``frame_total`` — every byte in the frame (header through footer).
    * ``header_to_crc`` — header through CRC inclusive, footer excluded.
    * ``payload_plus_crc`` — payload bytes plus CRC bytes.
    """
    h = len(protocol.header)
    f = protocol.frame_id_size
    l = protocol.length_size
    c = protocol.crc_size if protocol.crc_type != "none" else 0
    z = len(protocol.footer)
    p = payload_size
    meaning = protocol.length_meaning
    if meaning == "payload_only":
        return p
    if meaning == "frame_total":
        return h + f + l + p + c + z
    if meaning == "header_to_crc":
        return h + f + l + p + c
    if meaning == "payload_plus_crc":
        return p + c
    raise ValueError(f"Unsupported length_meaning: {meaning!r}")


def decode_length_field(length_value: int, protocol: "ProtocolConfig") -> int:
    """Inverse of :func:`encode_length_field`. Returns the payload size that
    a frame with this length-field value would carry. A negative return means
    the on-wire length value is too small to be a valid frame of this shape —
    the parser should treat the byte as garbage and resync.
    """
    h = len(protocol.header)
    f = protocol.frame_id_size
    l = protocol.length_size
    c = protocol.crc_size if protocol.crc_type != "none" else 0
    z = len(protocol.footer)
    meaning = protocol.length_meaning
    if meaning == "payload_only":
        return length_value
    if meaning == "frame_total":
        return length_value - (h + f + l + c + z)
    if meaning == "header_to_crc":
        return length_value - (h + f + l + c)
    if meaning == "payload_plus_crc":
        return length_value - c
    raise ValueError(f"Unsupported length_meaning: {meaning!r}")


def crc_coverage_bytes(
    header: bytes,
    fid_bytes: bytes,
    length_bytes: bytes,
    payload: bytes,
    footer: bytes,
    protocol: "ProtocolConfig",
) -> bytes:
    """Return the byte range over which the CRC is computed, per
    ``protocol.crc_coverage``.

    * ``header_to_payload`` — header + frame_id + length + payload.
    * ``frame_id_to_payload`` — frame_id + length + payload (header excluded).
    * ``payload_only`` — payload bytes only.
    * ``full_frame`` — everything except the CRC field itself (header +
      frame_id + length + payload + footer).
    """
    coverage = protocol.crc_coverage
    if coverage == "header_to_payload":
        return header + fid_bytes + length_bytes + payload
    if coverage == "frame_id_to_payload":
        return fid_bytes + length_bytes + payload
    if coverage == "payload_only":
        return bytes(payload)
    if coverage == "full_frame":
        return header + fid_bytes + length_bytes + payload + footer
    raise ValueError(f"Unsupported crc_coverage: {coverage!r}")


@dataclass(frozen=True)
class ParsedPacket:
    raw: bytes
    frame_id: Optional[int]
    payload: bytes
    ok: bool
    error: Optional[str] = None


def _trim_if_overflow(buf: bytearray, parser_name: str) -> int:
    """Trim ``buf`` to the most-recent tail if it has grown past the cap.

    Returns the number of bytes dropped (0 when no trim happened) so the
    caller can account for them.
    """
    if len(buf) <= _MAX_BUFFER_BYTES:
        return 0
    dropped = len(buf) - _BUFFER_TAIL_BYTES
    del buf[:dropped]
    _LOG.warning(
        "%s buffer overflow: dropped %d unmatched bytes (kept last %d)",
        parser_name, dropped, len(buf),
    )
    return dropped


class ParserProtocol(abc.ABC):
    stats: ParserStats

    @abc.abstractmethod
    def feed(self, data: bytes) -> None:
        pass

    def _account(self, pkt: Optional[ParsedPacket], consumed: int) -> None:
        """Book ``consumed`` bytes as a good frame, a rejected frame or noise."""
        st = self.stats
        if pkt is None:
            st.discarded_bytes += consumed
        elif pkt.ok:
            st.frames_ok += 1
            st.frame_bytes_ok += consumed
        else:
            st.frames_rejected += 1
            st.frame_bytes_rejected += consumed

    @abc.abstractmethod
    def extract_all(self) -> List[ParsedPacket]:
        pass

    @property
    @abc.abstractmethod
    def buffered_bytes(self) -> int:
        pass


class FramedParser(ParserProtocol):
    def __init__(self, protocol: ProtocolConfig) -> None:
        self.protocol = protocol
        self.stats = ParserStats()
        self._buf = bytearray()
        self._offset = 0
        # When escape_mode != "none" an outer unframer extracts complete
        # inner-frame blobs from the on-wire stream; those blobs are then
        # appended to ``_buf`` and the existing header-search logic processes
        # them as if no escaping had ever happened.
        self._unframer = (
            _Unframer(protocol.escape_mode, self.stats)
            if protocol.escape_mode != "none"
            else None
        )

    def _compact_if_needed(self) -> None:
        if self._offset > 0:
            if self._offset >= len(self._buf):
                self._buf.clear()
                self._offset = 0
            elif self._offset >= 8192:
                del self._buf[:self._offset]
                self._offset = 0

    def feed(self, data: bytes) -> None:
        self._compact_if_needed()
        self.stats.bytes_in += len(data)
        if self._unframer is None:
            self._buf.extend(data)
        else:
            self._unframer.feed(data)
            for inner in self._unframer.extract_frames():
                self._buf.extend(inner)
        if len(self._buf) - self._offset > _MAX_BUFFER_BYTES:
            if self._offset > 0:
                del self._buf[:self._offset]
                self._offset = 0
            self.stats.overflow_bytes += _trim_if_overflow(self._buf, "FramedParser")

    def extract_all(self) -> List[ParsedPacket]:
        out: List[ParsedPacket] = []
        while True:
            pkt, consumed = self._try_parse_one()
            if pkt is None and consumed == 0:
                break
            self._offset += consumed
            self._account(pkt, consumed)
            if pkt is not None:
                out.append(pkt)
        self._compact_if_needed()
        return out

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf) - self._offset

    def _try_parse_one(self) -> Tuple[Optional[ParsedPacket], int]:
        pc = self.protocol
        header = pc.header
        if len(header) == 0:
            raise ValueError("Protocol header must not be empty")

        avail = len(self._buf) - self._offset
        if avail < len(header):
            return None, 0

        idx = self._buf.find(header, self._offset)
        if idx == -1:
            skip = max(0, avail - (len(header) - 1))
            return None, skip
        if idx > self._offset:
            return None, idx - self._offset

        fixed_size = (
            len(header) + pc.frame_id_size + pc.length_size
            + pc.crc_size + len(pc.footer)
        )
        if avail < fixed_size:
            return None, 0

        # Every view of the live buffer is released before returning: a view
        # that outlives the call (e.g. kept alive by a retained frame) leaves
        # the bytearray exported, and every later feed() then fails with
        # BufferError — the worker drops what it read (task.md Phase 1).
        buf_mv = memoryview(self._buf)[self._offset:]
        try:
            return self._parse_frame(buf_mv, header, fixed_size, avail)
        finally:
            buf_mv.release()

    def _parse_frame(self, buf_mv: memoryview, header: bytes, fixed_size: int,
                     avail: int) -> Tuple[Optional[ParsedPacket], int]:
        pc = self.protocol

        length_off = len(header) + pc.frame_id_size
        length_bytes = bytes(buf_mv[length_off : length_off + pc.length_size])
        # length_byte_order falls back to frame_id_byte_order when not
        # explicitly configured. Backward-compatible with existing configs.
        length_endian = pc.length_byte_order or pc.frame_id_byte_order
        length_value = int.from_bytes(length_bytes, length_endian)

        # Translate the on-wire length value into the payload size per the
        # protocol's length_meaning. A negative result means the value is
        # too small to be a real frame of this shape (e.g. frame_total < fixed
        # bytes) — the bytes after the header marker are garbage; drop the
        # header byte to resync.
        payload_len = decode_length_field(length_value, pc)
        if payload_len < 0:
            return None, 1

        total_size = fixed_size + payload_len
        # Ensure we don't wait for a frame so large that it would be truncated by
        # _trim_if_overflow before it can be parsed.
        if total_size > _MAX_BUFFER_BYTES - 65536:
            return None, 1

        if avail < total_size:
            return None, 0

        raw = bytes(buf_mv[:total_size])
        fid_bytes = bytes(buf_mv[len(header) : len(header) + pc.frame_id_size])
        frame_id = int.from_bytes(buf_mv[len(header) : len(header) + pc.frame_id_size], pc.frame_id_byte_order)

        payload_off = length_off + pc.length_size
        payload = bytes(buf_mv[payload_off : payload_off + payload_len])

        crc_off = payload_off + payload_len
        received_crc = (
            int.from_bytes(buf_mv[crc_off : crc_off + pc.crc_size], pc.crc_byte_order)
            if pc.crc_size > 0 else 0
        )

        footer_off = crc_off + pc.crc_size
        footer_bytes = bytes(buf_mv[footer_off : footer_off + len(pc.footer)])

        coverage = crc_coverage_bytes(
            header, fid_bytes, length_bytes, payload, footer_bytes, pc,
        )

        if pc.crc_type != "none":
            expected = crc_mod.compute(pc.crc_type, coverage)
            if expected != received_crc:
                return (
                    ParsedPacket(
                        raw=raw, frame_id=frame_id, payload=b"",
                        ok=False,
                        error=f"CRC mismatch on frame 0x{frame_id:X}: got 0x{received_crc:X}, expected 0x{expected:X}"
                    ),
                    total_size,
                )

        if pc.footer and footer_bytes != pc.footer:
            return (
                ParsedPacket(
                    raw=raw, frame_id=frame_id, payload=b"",
                    ok=False,
                    error=f"Footer mismatch on frame 0x{frame_id:X}",
                ),
                total_size,
            )

        return (
            ParsedPacket(
                raw=raw, frame_id=frame_id, payload=payload, ok=True, error=None
            ),
            total_size,
        )



class WaveshareCanParser(ParserProtocol):
    def __init__(self, protocol: ProtocolConfig) -> None:
        self.protocol = protocol
        self.stats = ParserStats()
        self._buf = bytearray()
        self._offset = 0

    def _compact_if_needed(self) -> None:
        if self._offset > 0:
            if self._offset >= len(self._buf):
                self._buf.clear()
                self._offset = 0
            elif self._offset >= 8192:
                del self._buf[:self._offset]
                self._offset = 0

    def feed(self, data: bytes) -> None:
        self._compact_if_needed()
        self.stats.bytes_in += len(data)
        self._buf.extend(data)
        if len(self._buf) - self._offset > _MAX_BUFFER_BYTES:
            if self._offset > 0:
                del self._buf[:self._offset]
                self._offset = 0
            self.stats.overflow_bytes += _trim_if_overflow(self._buf, "WaveshareCanParser")

    def extract_all(self) -> List[ParsedPacket]:
        out: List[ParsedPacket] = []
        while True:
            pkt, consumed = self._try_parse_one()
            if pkt is None and consumed == 0:
                break
            self._offset += consumed
            self._account(pkt, consumed)
            if pkt is not None:
                out.append(pkt)
        self._compact_if_needed()
        return out

    @property
    def buffered_bytes(self) -> int:
        return len(self._buf) - self._offset

    def _try_parse_one(self) -> Tuple[Optional[ParsedPacket], int]:
        avail = len(self._buf) - self._offset
        if avail < 1:
            return None, 0

        is_fixed = (
            self.protocol.waveshare_fixed_20_bytes
            or self.protocol.parser_type == "waveshare_can_20_bytes"
        )

        if is_fixed:
            # Fixed 20-byte Protocol: Frame header must be AA 55
            idx = self._offset
            while idx < len(self._buf):
                pos = self._buf.find(0xAA, idx)
                if pos == -1:
                    return None, avail
                if pos + 1 < len(self._buf):
                    if self._buf[pos + 1] == 0x55:
                        if pos > self._offset:
                            return None, pos - self._offset
                        break
                    else:
                        idx = pos + 1
                else:
                    if pos > self._offset:
                        return None, pos - self._offset
                    return None, 0

            if avail < 20:
                return None, 0

            buf_mv = memoryview(self._buf)[self._offset:]
            try:
                return self._parse_fixed(buf_mv, avail)
            finally:
                buf_mv.release()

        # Variable-Length Protocol (waveshare_can):
        idx = self._buf.find(0xAA, self._offset)
        if idx == -1:
            return None, avail
        if idx > self._offset:
            return None, idx - self._offset

        # Header AA is at index 0 relative to offset. We need type byte at index 1.
        if avail < 2:
            return None, 0

        # Views of the live buffer are released before returning (see
        # FramedParser._try_parse_one).
        buf_mv = memoryview(self._buf)[self._offset:]
        try:
            return self._parse_variable(buf_mv, avail)
        finally:
            buf_mv.release()

    @staticmethod
    def _candidate_fixed_frame_id(buf_mv: memoryview, length: int) -> int:
        """Best-effort CAN ID for rejected-frame logs when the header is intact."""
        if length >= 9 and buf_mv[2] == 0x01 and buf_mv[3] in (0x01, 0x02) and buf_mv[4] in (0x01, 0x02):
            fid = int.from_bytes(buf_mv[5:9], byteorder="little")
            max_id = 0x7FF if buf_mv[3] == 0x01 else 0x1FFFFFFF
            if fid <= max_id:
                return fid
        return 0

    def _parse_fixed(self, buf_mv: memoryview, avail: int) -> Tuple[Optional[ParsedPacket], int]:
        # Fixed 20-byte Waveshare USB-CAN-A packet layout:
        #   [0..1]  0xAA 0x55  packet header
        #   [2]     0x01       type (CAN data packet)
        #   [3]     0x01/0x02  standard (11-bit) / extended (29-bit)
        #   [4]     0x01/0x02  data / remote frame
        #   [5..8]  uint32 LE  CAN ID (<= 0x7FF std, <= 0x1FFFFFFF ext)
        #   [9]     0..8       DLC
        #   [10..17]           8-byte data field (first DLC bytes used)
        #   [18]    0x00       reserved byte (always 0x00)
        #   [19]               checksum = sum(bytes[2:19]) & 0xFF == (sum(bytes[:19]) + 1) & 0xFF
        #
        # Earlier code accepted 19-byte packets whose 8-bit sum matched. In
        # practice a 19-byte packet between AA 55 headers is a 20-byte frame
        # that lost a byte on the UART: whenever the lost byte was 0x00, the
        # 8-bit sum still matched and shifted payload bytes decoded as wildly
        # corrupted values (e.g. 67 kV / 3.49 MV Pack_Voltage in real logs).
        # Structural header/reserved checks also catch truncated+merged frames
        # whose 8-bit sum collides by chance (1 in 256).

        # If the next packet's AA 55 01 header starts at index 19, 1 byte was
        # dropped from this 20-byte packet (framing slip).
        if (
            avail >= 21
            and buf_mv[19] == 0xAA
            and buf_mv[20] == 0x55
            and (avail < 22 or buf_mv[21] == 0x01)
        ):
            pkt = ParsedPacket(
                raw=bytes(buf_mv[:19]),
                frame_id=self._candidate_fixed_frame_id(buf_mv, 19),
                payload=b"",
                ok=False,
                error="Waveshare CAN framing slip: 19 bytes before next packet header",
            )
            return pkt, 19

        # Structural validation of fixed protocol fields + 8-bit checksum.
        pkt_type = buf_mv[2]
        frame_type = buf_mv[3]
        frame_fmt = buf_mv[4]
        frame_id = int.from_bytes(buf_mv[5:9], byteorder="little")
        dlc = buf_mv[9]
        reserved = buf_mv[18]
        expected_chk = (sum(buf_mv[:19]) + 1) & 0xFF
        received_chk = buf_mv[19]

        struct_err: Optional[str] = None
        if pkt_type != 0x01:
            struct_err = f"Waveshare CAN invalid packet type: 0x{pkt_type:02X}"
        elif frame_type not in (0x01, 0x02):
            struct_err = f"Waveshare CAN invalid frame type: 0x{frame_type:02X}"
        elif frame_fmt not in (0x01, 0x02):
            struct_err = f"Waveshare CAN invalid frame format: 0x{frame_fmt:02X}"
        elif dlc > 8:
            struct_err = f"Waveshare CAN invalid DLC: {dlc}"
        elif reserved != 0x00:
            struct_err = f"Waveshare CAN invalid reserved byte: 0x{reserved:02X}"
        elif frame_type == 0x01 and frame_id > 0x7FF:
            struct_err = f"Waveshare CAN standard ID out of range: 0x{frame_id:X}"
        elif frame_type == 0x02 and frame_id > 0x1FFFFFFF:
            struct_err = f"Waveshare CAN extended ID out of range: 0x{frame_id:X}"

        if struct_err is None and expected_chk == received_chk:
            raw = bytes(buf_mv[:20])
            payload = bytes(buf_mv[10 : 10 + dlc])
            pkt = ParsedPacket(
                raw=raw,
                frame_id=frame_id,
                payload=payload,
                ok=True,
                error=None,
            )
            return pkt, 20

        # If exactly 20 bytes are buffered and byte 19 is 0xAA, wait for byte 20
        # so a 19-byte framing slip followed by AA 55 is classified cleanly.
        if avail == 20 and buf_mv[19] == 0xAA:
            return None, 0

        # Resynchronize to the next AA 55 header (if already in the buffer) so a
        # truncated frame does not swallow the start of the following packet.
        next_header = -1
        for k in range(1, avail - 1):
            if buf_mv[k] == 0xAA and buf_mv[k + 1] == 0x55:
                next_header = k
                break
        advance_bytes = next_header if next_header != -1 else 1
        raw_len = advance_bytes if next_header != -1 else 20
        err_msg = (
            struct_err
            if struct_err is not None
            else f"Waveshare CAN checksum mismatch: expected 0x{expected_chk:02X}, got 0x{received_chk:02X}"
        )
        pkt = ParsedPacket(
            raw=bytes(buf_mv[:raw_len]),
            frame_id=self._candidate_fixed_frame_id(buf_mv, raw_len),
            payload=b"",
            ok=False,
            error=err_msg,
        )
        return pkt, advance_bytes

    def _parse_variable(self, buf_mv: memoryview, avail: int) -> Tuple[Optional[ParsedPacket], int]:
        type_byte = buf_mv[1]
        # Check if type_byte is valid for Variable-Length Protocol (starts with 0xC0 or 0xE0)
        if (type_byte & 0xC0) != 0xC0:
            # Not a valid frame start. Drop the 0xAA byte to resync.
            return None, 1

        is_extended = bool(type_byte & 0x20)
        dlc = type_byte & 0x0F

        if dlc > 8:
            return None, 1

        id_size = 4 if is_extended else 2
        total_size = 1 + 1 + id_size + dlc + 1  # header + type + id + data + footer

        if avail < total_size:
            return None, 0

        footer_byte = buf_mv[total_size - 1]
        if footer_byte != 0x55:
            return None, 1

        raw = bytes(buf_mv[:total_size])
        id_offset = 2
        fid_bytes = bytes(buf_mv[id_offset : id_offset + id_size])
        frame_id = int.from_bytes(fid_bytes, byteorder='little')
        payload_offset = id_offset + id_size
        payload = bytes(buf_mv[payload_offset : payload_offset + dlc])

        pkt = ParsedPacket(
            raw=raw,
            frame_id=frame_id,
            payload=payload,
            ok=True,
            error=None,
        )
        return pkt, total_size


def create_parser(protocol: ProtocolConfig) -> ParserProtocol:
    if protocol.parser_type in ("waveshare_can", "waveshare_can_variable_length", "waveshare_can_20_bytes"):
        return WaveshareCanParser(protocol)
    return FramedParser(protocol)
