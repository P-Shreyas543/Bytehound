"""Tests for `app.protocol.packet_parser.PacketParser`."""

from __future__ import annotations

import pytest

from app.protocol.packet_parser import (
    create_parser,
    FramedParser,
    _MAX_BUFFER_BYTES,
)
from tests.conftest import (
    CANONICAL_FRAME_HEX,
    CANONICAL_FRAME_ID,
    CANONICAL_PAYLOAD_HEX,
    dummy_protocol_config,
    hex_to_bytes,
)


def test_parses_canonical_frame(config):
    parser = create_parser(config.protocol)
    parser.feed(hex_to_bytes(CANONICAL_FRAME_HEX))
    packets = parser.extract_all()
    assert len(packets) == 1
    p = packets[0]
    assert p.ok and p.error is None
    assert p.frame_id == CANONICAL_FRAME_ID
    assert p.payload == hex_to_bytes(CANONICAL_PAYLOAD_HEX)
    assert parser.buffered_bytes == 0


def test_recovers_from_leading_garbage(config):
    parser = create_parser(config.protocol)
    parser.feed(b"\xFF\x01\x02" + hex_to_bytes(CANONICAL_FRAME_HEX))
    packets = parser.extract_all()
    assert len(packets) == 1
    assert packets[0].ok
    assert packets[0].frame_id == CANONICAL_FRAME_ID


def test_handles_partial_feed(config):
    parser = create_parser(config.protocol)
    full = hex_to_bytes(CANONICAL_FRAME_HEX)
    parser.feed(full[:5])
    assert parser.extract_all() == []
    parser.feed(full[5:])
    packets = parser.extract_all()
    assert len(packets) == 1 and packets[0].ok


def test_bad_crc_emits_error_and_resyncs(config):
    parser = create_parser(config.protocol)
    # Same frame layout but with a deliberately wrong CRC, followed
    # by a valid frame. The parser should report an error for the
    # first frame and recover the second.
    bad = hex_to_bytes("AA55 0010 04 0FA00BB8 0000")
    good = hex_to_bytes(CANONICAL_FRAME_HEX)
    parser.feed(bad + good)

    packets = parser.extract_all()
    assert len(packets) >= 1
    assert any(not p.ok and "CRC" in (p.error or "") for p in packets)
    assert any(p.ok and p.frame_id == CANONICAL_FRAME_ID for p in packets)


def test_back_to_back_frames(config):
    parser = create_parser(config.protocol)
    frame = hex_to_bytes(CANONICAL_FRAME_HEX)
    parser.feed(frame * 3)
    packets = parser.extract_all()
    assert len(packets) == 3
    assert all(p.ok for p in packets)


# ─── Hardening: unbounded-buffer protection ─────────────────────────────────


def test_framed_parser_buffer_does_not_grow_unbounded(config):
    """Stream that never matches the framing pattern must not exhaust memory.

    Without the cap in feed(), a flood of 0xFF would grow _buf without limit.
    With the cap, the buffer should stay bounded near _MAX_BUFFER_BYTES.
    """
    parser = create_parser(config.protocol)
    chunk = b"\xFF" * 100_000  # 100 KB of garbage that can never form a frame
    for _ in range(50):  # 5 MB total fed in
        parser.feed(chunk)
        # extract_all() advances past any unmatched leading bytes too, but the
        # cap in feed() is the real safety net: even if the user never calls
        # extract_all(), memory stays bounded.
        parser.extract_all()
    assert parser.buffered_bytes <= _MAX_BUFFER_BYTES


def test_parser_buffer_overflow_trim(config):
    parser = create_parser(config.protocol)
    # Feed slightly more than max buffer to trigger overflow protection
    garbage = b"\x00" * (_MAX_BUFFER_BYTES + 10)
    parser.feed(garbage)

    # Buffer should be trimmed
    assert parser.buffered_bytes <= _MAX_BUFFER_BYTES

    # It should still be able to parse a valid frame after a trim
    good = hex_to_bytes(CANONICAL_FRAME_HEX)
    parser.feed(good)
    packets = parser.extract_all()
    assert len(packets) == 1
    assert packets[0].ok
    assert packets[0].frame_id == CANONICAL_FRAME_ID
    assert packets[0].payload == hex_to_bytes(CANONICAL_PAYLOAD_HEX)


# ─── Hardening: oversized length field cannot stall the parser ──────────────


def test_framed_parser_skips_impossible_length():
    """A spurious header followed by a payload_len > _MAX_BUFFER_BYTES must
    not wedge the parser.

    Before the fix, a stream of garbage that happened to contain ``AA 55``
    plus a length field decoding to e.g. 0xFFFFFFFF made _try_parse_one
    return ``(None, 0)`` ("wait for more bytes") forever. Recovery only
    happened once _trim_if_overflow rotated past the false header, which
    requires ~1 MB of subsequent traffic — at low data rates that's a
    multi-minute outage. The fix drops the spurious header byte the moment
    we see an impossible length, so the next real frame parses on time.
    """
    # length_size=4 so a single field can encode 0xFFFFFFFF (>> 1 MB cap).
    proto = dummy_protocol_config(header=b"\xAA\x55", length_size=4)
    parser = FramedParser(proto)
    # Header + frame_id (2 bytes per dummy config) + length=0xFFFFFFFF + tail.
    parser.feed(b"\xAA\x55\x00\x10\xFF\xFF\xFF\xFF" + b"\x00" * 20)
    parser.extract_all()
    # Parser must have made progress past the spurious header. Without the
    # fix the full 28 bytes would still be buffered waiting for ~4 GB more.
    assert parser.buffered_bytes < 4


def test_framed_parser_recovers_real_frame_after_impossible_length(config):
    """After the spurious-header byte is dropped, the next valid frame parses."""
    # Use the canonical 1-byte-length config; spike the length to a value
    # that still exceeds the buffer cap by feeding a header where the
    # length byte alone is fine (max 255), so this scenario only triggers
    # on the 4-byte-length protocol. Reuse the dummy config for that.
    proto = dummy_protocol_config(header=b"\xAA\x55", length_size=4)
    parser = FramedParser(proto)
    parser.feed(b"\xAA\x55\x00\x10\xFF\xFF\xFF\xFF")
    parser.extract_all()  # consumes the spurious header byte
    # Build a real frame for this 4-byte-length protocol:
    #   header AA 55 | frame_id 00 10 | length 00 00 00 04 | payload 0F A0 0B B8 | CRC
    from app.protocol import crc as crc_mod
    body = b"\xAA\x55\x00\x10\x00\x00\x00\x04\x0F\xA0\x0B\xB8"
    real_crc = crc_mod.compute("crc16_modbus", body)
    parser.feed(body + real_crc.to_bytes(2, "little"))
    packets = parser.extract_all()
    assert any(p.ok and p.frame_id == 0x0010 for p in packets), \
        "Real frame must parse after the parser resyncs past the bogus length"


# ─── Hardening: CRC-mismatch resync consumes the whole frame ────────────────


def test_framed_crc_mismatch_emits_one_error_per_frame(config):
    """N back-to-back CRC-failed frames must yield exactly N error packets.

    Before the fix, a CRC mismatch consumed only 1 byte to "resync". That
    let the parser re-latch on overlapping bytes and (especially for
    Modbus, but also for framed when the noise contained multiple AA 55
    sequences) emit many error packets per real corrupted frame, flooding
    the Qt event loop. The fix consumes the full frame, so one bad frame
    produces exactly one error event.
    """
    # Canonical layout with a deliberately wrong CRC. Same 10-byte length as
    # the real frame, so consuming total_size on failure cleanly aligns the
    # next frame.
    bad = hex_to_bytes("AA55 0010 04 0FA00BB8 0000")
    parser = create_parser(config.protocol)
    parser.feed(bad * 5)
    packets = parser.extract_all()
    error_packets = [p for p in packets if not p.ok]
    assert len(error_packets) == 5, (
        f"Expected exactly 5 CRC errors for 5 bad frames, got {len(error_packets)}"
    )
    assert all("CRC" in (p.error or "") for p in error_packets)


# ─── A corrupted length byte costs one frame, not every frame it claims ─────


def _numbered_frames(proto, count, payload_size=8):
    from app.protocol.packet_builder import build_packet
    return [bytearray(build_packet(proto, 0x1000, i.to_bytes(4, "big") + bytes(payload_size - 4)))
            for i in range(count)]


def _numbers(packets):
    return [int.from_bytes(p.payload[:4], "big") for p in packets if p.ok]


def _assert_every_byte_accounted_for(parser):
    st = parser.stats
    assert st.bytes_in == (st.frame_bytes_ok + st.frame_bytes_rejected + st.discarded_bytes
                           + st.overflow_bytes + parser.buffered_bytes)


@pytest.mark.parametrize("length_size, bad_length", [(1, 0x70), (1, 9), (1, 3), (2, 0x7008), (2, 0x0108)])
@pytest.mark.parametrize("chunk", [1, 7, 64, 100_000])
def test_corrupted_length_loses_only_that_frame(length_size, bad_length, chunk):
    proto = dummy_protocol_config(length_size=length_size, header=b"\xAA\x55")
    frames = _numbered_frames(proto, 200)
    frames[10][4:4 + length_size] = bad_length.to_bytes(length_size, "big")
    stream = b"".join(frames)

    parser, packets = FramedParser(proto), []
    for i in range(0, len(stream), chunk):
        parser.feed(stream[i:i + chunk])
        packets += parser.extract_all()

    assert _numbers(packets) == [n for n in range(200) if n != 10]
    assert sum(not p.ok for p in packets) == 1
    _assert_every_byte_accounted_for(parser)


def test_corrupted_length_recovers_within_two_frames():
    """The live view must not go silent while the parser waits for bytes that
    a damaged length field promised."""
    proto = dummy_protocol_config(length_size=2, header=b"\xAA\x55")
    bad, *good = _numbered_frames(proto, 3)
    bad[4:6] = b"\x70\x08"
    parser = FramedParser(proto)
    parser.feed(bytes(bad) + b"".join(good))
    assert _numbers(parser.extract_all()) == [1, 2]


def test_long_frame_carrying_another_frame_is_not_split():
    """A gateway may tunnel a complete frame as payload: while the outer frame
    is still arriving, the inner one must not be mistaken for the stream."""
    from app.protocol.packet_builder import build_packet
    proto = dummy_protocol_config(length_size=2, header=b"\xAA\x55")
    inner = bytes(_numbered_frames(proto, 1)[0])
    outer = build_packet(proto, 0x2000, inner + bytes(60))
    parser = FramedParser(proto)
    packets = []
    for i in range(0, len(outer), 5):
        parser.feed(outer[i:i + 5])
        packets += parser.extract_all()
    assert [(p.ok, p.frame_id) for p in packets] == [(True, 0x2000)]


@pytest.mark.parametrize("mode", ["slip", "hdlc", "cobs"])
def test_delimited_modes_confine_damage_to_one_delimited_frame(mode):
    from app.protocol.packet_builder import build_packet
    from app.protocol.packet_parser import escape_frame
    proto = dummy_protocol_config(length_size=2, header=b"\xAA\x55", escape_mode=mode)
    inner_proto = dummy_protocol_config(length_size=2, header=b"\xAA\x55")
    damaged = bytearray(build_packet(inner_proto, 0x1000, bytes(8)))
    damaged[4] = 0x70
    good = [bytes(f) for f in _numbered_frames(proto, 3)]
    parser = FramedParser(proto)
    parser.feed(escape_frame(bytes(damaged), mode) + good[0])
    packets = parser.extract_all()
    assert _numbers(packets) == [0], "the very next frame must decode, without waiting for more"
    assert sum(not p.ok for p in packets) == 1
