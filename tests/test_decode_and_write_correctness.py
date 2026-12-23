"""Values must decode, and be written back, exactly as configured — or the
configuration must be refused with a message. Never a silent wrong number."""

from __future__ import annotations

import math
import struct

import pytest

from app.commands.tx_command_builder import CommandBuildError, build_payload
from app.decoder.config_loader import ConfigError, load_config
from app.decoder.expressions import compile_expression
from app.decoder.frame_decoder import decode_frame, encode_raw_into
from app.decoder.types import TxCommandFieldSpec, TxCommandSpec
from app.decoder.validation import validate

PROTOCOL = dict(profile_name="P", header_hex="AA55", frame_id_size="2", length_size="1",
                crc_type="crc16_modbus", enabled="TRUE")
PAYLOAD = bytes([1, 0, 2, 0, 3, 0, 4, 0])


def var(name, data_type, **columns):
    return dict(id_or_address="0x10", signal_name=name, data_type=data_type, **columns)


def tables(*variables, protocol=None, frames=None, **extra):
    return dict(protocol=[{**PROTOCOL, **(protocol or {})}],
                frames=frames or [dict(frame_id="0x10", frame_name="F", payload_length="8")],
                variables=list(variables), **extra)


def decoded(source, payload=PAYLOAD):
    frame = decode_frame(load_config(source), 0x10, payload, {})
    return {s.signal_name: s.scaled_value for s in frame.signals + frame.calculations}


# ─── start_byte ─────────────────────────────────────────────────────────────


def test_start_byte_zero_on_a_later_row_is_honoured():
    assert decoded(tables(var("B", "uint16", start_byte="2"), var("A", "uint16", start_byte="0"))) == {"B": 2, "A": 1}


def test_start_byte_column_filled_with_zeros_still_means_auto_packing():
    assert decoded(tables(var("A", "uint16", start_byte="0"), var("B", "uint16", start_byte="0"))) == {"A": 1, "B": 2}


def test_negative_start_byte_is_refused():
    with pytest.raises(ConfigError, match="row 2.*start_byte"):
        load_config(tables(var("A", "uint16", start_byte="-3")))


# ─── bit fields inside integers ─────────────────────────────────────────────


@pytest.mark.parametrize("byte_order, payload", [("little", b"\x00\x02"), ("big", b"\x02\x00")])
def test_single_bit_above_bit_seven(byte_order, payload):
    source = tables(var("X", "uint16", bit_index="9", bit_length="1", byte_order=byte_order))
    assert decoded(source, payload + bytes(6)) == {"X": 1}


def test_packed_fields_may_share_a_byte():
    source = tables(var("Lo", "uint8", start_byte="1", bit_index="0", bit_length="4"),
                    var("Hi", "uint8", start_byte="1", bit_index="4", bit_length="4"))
    assert decoded(source, bytes([0, 0x5A]) + bytes(6)) == {"Lo": 0xA, "Hi": 0x5}


def test_packed_fields_that_share_a_bit_are_refused():
    with pytest.raises(ConfigError, match="overlaps"):
        load_config(tables(var("Lo", "uint8", start_byte="1", bit_index="0", bit_length="5"),
                           var("Hi", "uint8", start_byte="1", bit_index="4", bit_length="4")))


@pytest.mark.parametrize("bit_index, bit_length", [("6", "4"), ("-1", "2"), ("0", "0"), ("8", "1")])
def test_bit_field_outside_its_integer_is_refused(bit_index, bit_length):
    with pytest.raises(ConfigError, match="row 2.*bit"):
        load_config(tables(var("X", "uint8", bit_index=bit_index, bit_length=bit_length)))


def test_negative_bitfield_label_index_is_refused():
    with pytest.raises(ConfigError, match="row 2.*bit_index"):
        load_config(tables(var("S", "uint8"), bitfields=[
            dict(id_or_address="0x10", signal_name="S", bit_index="-1", label="x")]))


# ─── one bad float must not take the frame down ─────────────────────────────


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_float_in_a_calc_group_keeps_the_frame(bad):
    source = tables(var("T1", "float32", group="g"), var("T2", "float32", group="g"),
                    calc_groups=[dict(group_name="g", operations="avg")])
    values = decoded(source, struct.pack("<ff", bad, 25.0))
    assert values["T2"] == 25.0
    assert math.isnan(values["g avg"]), "an average over a missing reading is not a number either"


# ─── integers and enums typed by hand ───────────────────────────────────────


def test_leading_zero_is_decimal_not_hex():
    cfg = load_config(tables(var("S", "uint8"),
                             frames=[dict(frame_id="0x10", frame_name="F", payload_length="010")]))
    assert cfg.frames[0x10].payload_length == 10


def test_unknown_parser_type_is_reported_not_raised():
    report = validate(tables(var("S", "uint8"), protocol=dict(parser_type="modbus_rtu")))
    assert "modbus_rtu" in report.errors[0].message


def test_unknown_read_write_is_reported_with_its_row():
    report = validate(tables(var("S", "uint8", read_write="maybe")))
    assert "row 2" in report.errors[0].message


# ─── formulas ───────────────────────────────────────────────────────────────


def test_huge_power_is_infinite_not_a_hang():
    assert compile_expression("9**9**9").evaluate({}) == math.inf


# ─── TX ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("fmt, value", [("uint16", math.nan), ("uint16", math.inf), ("float32", math.nan),
                                        ("float32", 1e300), ("bool", math.nan)])
def test_tx_value_that_cannot_be_sent_is_a_build_error(fmt, value):
    field = TxCommandFieldSpec(command_name="C", field_name="Limit", fmt=fmt)
    command = TxCommandSpec(command_name="C", frame_id=1, payload_hex="", fields=[field])
    with pytest.raises(CommandBuildError, match="Limit"):
        build_payload(command, {"Limit": value})


@pytest.mark.parametrize("columns, raw, before, after", [
    (dict(bit_index="4", bit_length="4"), 0x5, b"\xFF\xFF", b"\x5F\xFF"),
    (dict(bit_index="4", bit_length="8"), 0x00, b"\xFF\xFF", b"\x0F\xF0"),
    (dict(bit_index="4", bit_length="8", byte_order="big"), 0x00, b"\xFF\xFF", b"\xF0\x0F"),
    (dict(), 0x1234, b"\xFF\xFF", b"\x34\x12"),
])
def test_encode_raw_changes_only_the_signals_own_bits(columns, raw, before, after):
    spec = load_config(tables(var("X", "uint16", **columns))).all_signals[0]
    payload = bytearray(before)
    encode_raw_into(payload, spec, raw)
    assert bytes(payload) == after


def test_encode_raw_refuses_a_value_wider_than_the_field():
    spec = load_config(tables(var("X", "uint8", bit_index="0", bit_length="4"))).all_signals[0]
    with pytest.raises(OverflowError):
        encode_raw_into(bytearray(1), spec, 16)
