from __future__ import annotations

import pytest
from app.decoder.types import ProtocolConfig
from app.protocol.packet_parser import create_parser
from app.protocol.packet_builder import build_packet


def make_waveshare_protocol(frame_id_size: int = 2) -> ProtocolConfig:
    return ProtocolConfig(
        profile_name="waveshare_test",
        header=b"\xAA",
        frame_id_size=frame_id_size,
        frame_id_byte_order="little",
        length_size=1,
        length_meaning="payload_only",
        crc_type="none",
        crc_size=0,
        crc_byte_order="little",
        crc_coverage="header_to_payload",
        footer=b"\x55",
        escape_mode="none",
        enabled=True,
        parser_type="waveshare_can"
    )


def test_waveshare_can_parse_standard_happy():
    protocol = make_waveshare_protocol(frame_id_size=2)
    parser = create_parser(protocol)

    # Standard data frame, ID 0x0123, payload 11 22, footer 55
    # AA + C2 (standard, dlc=2) + 23 01 + 11 22 + 55
    raw_packet = b"\xAA\xC2\x23\x01\x11\x22\x55"
    parser.feed(raw_packet)
    packets = parser.extract_all()

    assert len(packets) == 1
    p = packets[0]
    assert p.ok
    assert p.frame_id == 0x0123
    assert p.payload == b"\x11\x22"
    assert p.raw == raw_packet


def test_waveshare_can_parse_extended_happy():
    protocol = make_waveshare_protocol(frame_id_size=4)
    parser = create_parser(protocol)

    # Extended data frame, ID 0x07654321, payload 99, footer 55
    # AA + E1 (extended, dlc=1) + 21 43 65 07 + 99 + 55
    # Wait, 0x07654321 in 4 bytes little endian: 21 43 65 07
    # Let's use 0x12345678: 78 56 34 12
    raw_packet_correct = b"\xAA\xE1\x78\x56\x34\x12\x99\x55"
    parser.feed(raw_packet_correct)
    packets = parser.extract_all()

    assert len(packets) == 1
    p = packets[0]
    assert p.ok
    assert p.frame_id == 0x12345678
    assert p.payload == b"\x99"
    assert p.raw == raw_packet_correct


def test_waveshare_can_parse_unaligned_garbage():
    protocol = make_waveshare_protocol(frame_id_size=2)
    parser = create_parser(protocol)

    # Garbage bytes before and between valid frames
    garbage = b"\x11\x22\xAA\x00\xFF"  # includes dummy AA with invalid type byte 0x00
    valid1 = b"\xAA\xC0\x10\x00\x55"  # Standard DLC 0, ID 0x10
    valid2 = b"\xAA\xC1\x20\x00\x99\x55"  # Standard DLC 1, ID 0x20

    parser.feed(garbage + valid1 + b"\xBB\xCC" + valid2)
    packets = parser.extract_all()

    assert len(packets) == 2
    assert packets[0].frame_id == 0x10
    assert packets[0].payload == b""
    assert packets[1].frame_id == 0x20
    assert packets[1].payload == b"\x99"


def test_waveshare_can_parse_invalid_type_and_footer():
    protocol = make_waveshare_protocol(frame_id_size=2)
    parser = create_parser(protocol)

    # 1. Invalid type byte (doesn't start with 0xC0)
    # AA + 80 + 10 00 + 55
    parser.feed(b"\xAA\x80\x10\x00\x55")
    assert len(parser.extract_all()) == 0

    # 2. DLC > 8
    # AA + C9 + 10 00 + 9 bytes + 55
    parser.feed(b"\xAA\xC9\x10\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x55")
    assert len(parser.extract_all()) == 0

    # 3. Invalid footer (ends with 99 instead of 55)
    # AA + C1 + 10 00 + FF + 99
    parser.feed(b"\xAA\xC1\x10\x00\xFF\x99")
    assert len(parser.extract_all()) == 0

    # Should recover on subsequent valid frame
    parser.feed(b"\xAA\xC0\x10\x00\x55")
    packets = parser.extract_all()
    assert len(packets) == 1
    assert packets[0].frame_id == 0x10


def test_waveshare_can_build_standard():
    protocol = make_waveshare_protocol(frame_id_size=2)

    # Standard DLC 2, ID 0x123
    built = build_packet(protocol, 0x123, b"\x11\x22")
    assert built == b"\xAA\xC2\x23\x01\x11\x22\x55"


def test_waveshare_can_build_extended():
    protocol = make_waveshare_protocol(frame_id_size=4)

    # Extended DLC 1, ID 0x12345678
    built = build_packet(protocol, 0x12345678, b"\x99")
    assert built == b"\xAA\xE1\x78\x56\x34\x12\x99\x55"


def test_waveshare_can_build_invalid():
    protocol = make_waveshare_protocol(frame_id_size=2)

    # Payload > 8 bytes should raise ValueError
    with pytest.raises(ValueError, match="payload must be <= 8 bytes"):
        build_packet(protocol, 0x123, b"\x01\x02\x03\x04\x05\x06\x07\x08\x09")


def test_waveshare_can_parse_payload_with_aa_55():
    protocol = make_waveshare_protocol(frame_id_size=2)
    parser = create_parser(protocol)

    # Standard data frame with payload containing AA 55: ID 0x01F0, payload AA 55 12
    # AA + C3 + F0 01 + AA 55 12 + 55
    raw_packet = b"\xAA\xC3\xF0\x01\xAA\x55\x12\x55"
    parser.feed(raw_packet)
    packets = parser.extract_all()

    assert len(packets) == 1
    p = packets[0]
    assert p.ok
    assert p.frame_id == 0x01F0
    assert p.payload == b"\xAA\x55\x12"
    assert p.raw == raw_packet


def test_waveshare_can_parse_fixed_happy():
    protocol = make_waveshare_protocol()
    import dataclasses
    fixed_protocol = dataclasses.replace(protocol, parser_type="waveshare_can_20_bytes", waveshare_fixed_20_bytes=True)
    parser = create_parser(fixed_protocol)

    # Happy path for fixed 20-byte frame:
    # AA 55 01 01 01 F0 02 00 00 04 7B BA 90 01 FF FF FF F8 00 B4
    raw_packet = b"\xAA\x55\x01\x01\x01\xF0\x02\x00\x00\x04\x7B\xBA\x90\x01\xFF\xFF\xFF\xF8\x00\xB4"
    parser.feed(raw_packet)
    packets = parser.extract_all()

    assert len(packets) == 1
    p = packets[0]
    assert p.ok
    assert p.frame_id == 0x2F0
    assert p.payload == b"\x7B\xBA\x90\x01"
    assert p.raw == raw_packet


def test_waveshare_can_parse_fixed_bad_checksum():
    protocol = make_waveshare_protocol()
    import dataclasses
    fixed_protocol = dataclasses.replace(protocol, parser_type="waveshare_can_20_bytes", waveshare_fixed_20_bytes=True)
    parser = create_parser(fixed_protocol)

    # Bad checksum at the end (B5 instead of B4)
    raw_packet = b"\xAA\x55\x01\x01\x01\xF0\x02\x00\x00\x04\x7B\xBA\x90\x01\xFF\xFF\xFF\xF8\x00\xB5"
    parser.feed(raw_packet)
    packets = parser.extract_all()
    assert len(packets) == 1
    assert packets[0].ok is False
    assert "checksum mismatch" in packets[0].error

    # Recover with subsequent valid fixed frame
    valid_packet = b"\xAA\x55\x01\x01\x01\xF0\x02\x00\x00\x04\x7B\xBA\x90\x01\xFF\xFF\xFF\xF8\x00\xB4"
    parser.feed(valid_packet)
    packets = parser.extract_all()
    assert len(packets) == 1
    assert packets[0].frame_id == 0x2F0
    assert packets[0].ok is True


def test_waveshare_can_parse_fixed_dropped_bytes_chunked_recovery():
    import dataclasses
    protocol = make_waveshare_protocol()
    fixed_protocol = dataclasses.replace(protocol, parser_type="waveshare_can_20_bytes", waveshare_fixed_20_bytes=True)
    valid_packet = b"\xAA\x55\x01\x01\x01\xF0\x02\x00\x00\x04\x7B\xBA\x90\x01\xFF\xFF\xFF\xF8\x00\xB4"

    # Test drops of 1..19 bytes from a packet delivered in 20-byte chunks
    for drop in (1, 5, 13, 19):
        stream = valid_packet[:drop] + valid_packet * 3
        parser = create_parser(fixed_protocol)
        pkts = []
        for i in range(0, len(stream), 20):
            parser.feed(stream[i:i+20])
            pkts.extend(parser.extract_all())
        valid_pkts = [p for p in pkts if p.ok]
        assert len(valid_pkts) >= 2, f"Failed recovery for drop={drop}"
        assert all(p.frame_id == 0x2F0 for p in valid_pkts)


def test_waveshare_can_build_fixed_standard():
    import dataclasses
    protocol = make_waveshare_protocol()
    fixed_protocol = dataclasses.replace(protocol, parser_type="waveshare_can_20_bytes", waveshare_fixed_20_bytes=True)

    built = build_packet(fixed_protocol, 0x2F0, b"\x7B\xBA\x90\x01")
    assert built == b"\xAA\x55\x01\x01\x01\xF0\x02\x00\x00\x04\x7B\xBA\x90\x01\x00\x00\x00\x00\x00\xBF"


def test_waveshare_can_build_fixed_extended():
    import dataclasses
    protocol = make_waveshare_protocol(frame_id_size=4)
    fixed_protocol = dataclasses.replace(protocol, parser_type="waveshare_can_20_bytes", waveshare_fixed_20_bytes=True)

    built = build_packet(fixed_protocol, 0x12345678, b"\x99")
    assert built == b"\xAA\x55\x01\x02\x01\x78\x56\x34\x12\x01\x99\x00\x00\x00\x00\x00\x00\x00\x00\xB2"


def test_waveshare_can_variable_length_alias():
    import dataclasses
    protocol = make_waveshare_protocol(frame_id_size=2)
    var_protocol = dataclasses.replace(protocol, parser_type="waveshare_can_variable_length")

    parser = create_parser(var_protocol)
    parser.feed(b"\xAA\xC4\xF0\x02\x7B\xBA\x90\x01\x55")
    packets = parser.extract_all()
    assert len(packets) == 1
    assert packets[0].frame_id == 0x2F0
    assert packets[0].payload == b"\x7B\xBA\x90\x01"

    built = build_packet(var_protocol, 0x2F0, b"\x7B\xBA\x90\x01")
    assert built == b"\xAA\xC4\xF0\x02\x7B\xBA\x90\x01\x55"


def test_waveshare_fixed_rejects_dropped_zero_19_byte_packet_and_recovers():
    """Real P3 / P1 lab bug: a 20-byte frame that drops a 0x00 byte on the UART
    still satisfies the 8-bit sum over 19 bytes. Accepting it shifted payload
    bytes and produced 67,157 V / 3,489,715 V Pack_Voltage readings."""
    import dataclasses
    fixed_protocol = dataclasses.replace(
        make_waveshare_protocol(),
        parser_type="waveshare_can_20_bytes",
        waveshare_fixed_20_bytes=True,
    )
    # Exact corrupted 19-byte packets captured in P3 seg 1 and P1 seg 4:
    p3_bad = bytes.fromhex("AA 55 01 01 01 F0 02 00 00 08 8F BC 00 04 00 00 00 00 4C")
    p1_bad = bytes.fromhex("AA 55 01 01 01 F0 02 00 00 08 25 D4 00 D0 5E 00 00 00 24")
    valid_next = build_packet(fixed_protocol, 0x2F1, b"\xC2\x0C\xC7\x0C\xCF\x0C\xD1\x0C")

    parser = create_parser(fixed_protocol)
    parser.feed(p3_bad + p1_bad + valid_next)
    pkts = parser.extract_all()

    ok = [p for p in pkts if p.ok]
    bad = [p for p in pkts if not p.ok]
    assert len(ok) == 1
    assert ok[0].frame_id == 0x2F1
    assert ok[0].payload == b"\xC2\x0C\xC7\x0C\xCF\x0C\xD1\x0C"
    assert len(bad) == 2
    assert all("framing slip" in (p.error or "") for p in bad)
    assert all(p.frame_id == 0x2F0 for p in bad)
    st = parser.stats
    assert st.bytes_in == st.frame_bytes_ok + st.frame_bytes_rejected + st.discarded_bytes + st.overflow_bytes + parser.buffered_bytes


def test_waveshare_fixed_rejects_truncated_merged_checksum_collision_and_saves_next():
    """Real P3 lab bug: a truncated 0x2F5 frame merged with the next 0x2F6 header
    collided with the 8-bit sum (0x00) at byte 19. Checking the reserved byte
    (byte 18 == 0x00) rejects it and resyncs to byte 12 so 0x2F6 is not lost."""
    import dataclasses
    fixed_protocol = dataclasses.replace(
        make_waveshare_protocol(),
        parser_type="waveshare_can_20_bytes",
        waveshare_fixed_20_bytes=True,
    )
    truncated_2f5 = bytes.fromhex("AA 55 01 01 01 F5 02 00 00 08 02 02")
    valid_2f6 = build_packet(fixed_protocol, 0x2F6, b"\x31\x01\x2F\x01\x31\x01\x33\x01")
    # Confirm the exact collision condition that fooled the old parser:
    merged20 = (truncated_2f5 + valid_2f6)[:20]
    assert ((sum(merged20[:19]) + 1) & 0xFF) == merged20[19]

    parser = create_parser(fixed_protocol)
    parser.feed(truncated_2f5 + valid_2f6)
    pkts = parser.extract_all()

    bad = [p for p in pkts if not p.ok]
    ok = [p for p in pkts if p.ok]
    assert len(bad) == 1
    assert "reserved byte" in (bad[0].error or "")
    assert bad[0].frame_id == 0x2F5
    assert len(ok) == 1
    assert ok[0].frame_id == 0x2F6
    assert ok[0].payload == b"\x31\x01\x2F\x01\x31\x01\x33\x01"
    st = parser.stats
    assert st.bytes_in == st.frame_bytes_ok + st.frame_bytes_rejected + st.discarded_bytes + st.overflow_bytes + parser.buffered_bytes


def test_waveshare_fixed_rejects_structural_violations_and_accepts_aa55_in_payload():
    import dataclasses
    fixed_protocol = dataclasses.replace(
        make_waveshare_protocol(),
        parser_type="waveshare_can_20_bytes",
        waveshare_fixed_20_bytes=True,
    )
    # 1. Valid packet whose payload contains AA 55 must still be accepted cleanly.
    with_aa55 = build_packet(fixed_protocol, 0x2F0, b"\xAA\x55\x12\x34\x56\x78\x9A\xBC")
    parser = create_parser(fixed_protocol)
    parser.feed(with_aa55)
    pkts = parser.extract_all()
    assert len(pkts) == 1 and pkts[0].ok and pkts[0].payload == b"\xAA\x55\x12\x34\x56\x78\x9A\xBC"

    # 2. Bad DLC (9) with valid checksum must be rejected.
    bad_dlc = bytearray(build_packet(fixed_protocol, 0x2F0, b"\x01\x02\x03\x04\x05\x06\x07\x08"))
    bad_dlc[9] = 9
    bad_dlc[19] = (sum(bad_dlc[:19]) + 1) & 0xFF
    # 3. Standard frame with ID > 0x7FF and valid checksum must be rejected.
    bad_id = bytearray(build_packet(fixed_protocol, 0x2F0, b"\x01\x02"))
    bad_id[5:9] = (0x080002F2).to_bytes(4, "little")
    bad_id[19] = (sum(bad_id[:19]) + 1) & 0xFF

    for frame, substr in ((bytes(bad_dlc), "DLC"), (bytes(bad_id), "standard ID")):
        p = create_parser(fixed_protocol)
        p.feed(frame + with_aa55)
        out = p.extract_all()
        assert any(not x.ok and substr in (x.error or "") for x in out)
        ok = [x for x in out if x.ok]
        assert len(ok) == 1 and ok[0].frame_id == 0x2F0



