"""Parameter Editor dock: write single signals back to the device."""

from __future__ import annotations
import struct
import time
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from PySide6.QtWidgets import QMessageBox, QWidget, QHBoxLayout, QSpinBox, QDoubleSpinBox, QTableWidgetItem, QPushButton, QSizePolicy
from PySide6.QtCore import Qt

from ..decoder.frame_decoder import encode_raw_into

# How long a written value is assumed to be on its way back from the device.
# After that the received payload is the truth, also if the device refused it.
_READBACK_TIME_S = 3.0


class ParameterEditorMixin:
    """Mixin for MainWindow."""

    def _populate_editor_table(self) -> None:
        self._editor_table.setRowCount(0)
        # Index: (frame_id, signal_name) -> list of value-cell QTableWidgetItem refs.
        # _apply_decoded looks rows up by name on every decoded signal of
        # every packet; a linear scan over rowCount() was O(rows * packets *
        # signals_per_packet) per UI flush. A dict turns that into O(1).
        self._editor_value_items: Dict[Tuple[int, str], List[QTableWidgetItem]] = {}
        if not self._config:
            return
        # Filter out signals on rx-only frames — direction='rx' means we are
        # never supposed to TX to that frame, so the Parameter Editor must
        # not even surface those signals as writable. Unknown frames default
        # to rxtx (auto-created entries) so they stay visible.
        frames = self._config.frames
        rw_signals = [
            s for s in self._config.all_signals
            if s.read_write in ("W", "RW")
            and (frames.get(s.frame_id) is None or frames[s.frame_id].is_tx_capable)
        ]
        if not rw_signals:
            # Nothing writable — insert a single informational row
            self._editor_table.insertRow(0)
            lbl = QTableWidgetItem("No writable signals defined in this config (all are read-only).")
            lbl.setFlags(Qt.ItemFlag.NoItemFlags)
            self._editor_table.setItem(0, 0, lbl)
            self._editor_table.setSpan(0, 0, 1, 4)
            return
        for s in rw_signals:
            row = self._editor_table.rowCount()
            self._editor_table.insertRow(row)
            self._editor_table.setItem(row, 0, QTableWidgetItem(f"0x{s.frame_id:04X}"))
            self._editor_table.setItem(row, 1, QTableWidgetItem(s.signal_name))

            curr_val = QTableWidgetItem("-")
            curr_val.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._editor_table.setItem(row, 2, curr_val)
            self._editor_value_items.setdefault((s.frame_id, s.signal_name), []).append(curr_val)

            widget = QWidget()
            layout = QHBoxLayout(widget)
            layout.setContentsMargins(2, 1, 2, 1)

            if s.is_boolean:
                inp = QSpinBox()
                inp.setRange(0, 1)
                inp.setToolTip("Boolean flag [0 or 1]")
            else:
                # A double spin box also for integer signals: the user enters
                # the scaled value (12.5 A at scale 0.1), and QSpinBox cannot
                # hold more than 31 bits.
                lo, hi = _value_range(s)
                inp = QDoubleSpinBox()
                inp.setDecimals(_decimals(s))
                inp.setRange(lo, hi)
                inp.setSingleStep(abs(s.scale) if _is_integer(s) and s.scale else 1.0)
                inp.setMaximumWidth(160)
                inp.setToolTip(f"{'Integer' if _is_integer(s) else 'Float'}  [{lo:.15g} … {hi:.15g}]")

            inp.setAccessibleName(f"Write {s.signal_name}")

            btn = QPushButton("Write")
            btn.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _, inp=inp, s=s: self._on_editor_write(s, str(inp.value())))
            # Allow pressing Enter in the input to trigger write
            inp.lineEdit().returnPressed.connect(lambda inp=inp, s=s: self._on_editor_write(s, str(inp.value())))
            layout.addWidget(inp)
            layout.addWidget(btn)
            self._editor_table.setCellWidget(row, 3, widget)

    def _on_editor_write(self, signal, text: str) -> None:
        if not self._serial or not self._serial.is_open:
            if hasattr(self, "_toast"):
                self._toast("Cannot write: Not connected")
            return
        try:
            val = float(text)
            if signal.min_value is not None and val < signal.min_value:
                raise ValueError(f"Min value is {signal.min_value}")
            if signal.max_value is not None and val > signal.max_value:
                raise ValueError(f"Max value is {signal.max_value}")
        except ValueError as e:
            if hasattr(self, "_toast"):
                self._toast(f"Invalid input: {e}")
            return

        from ..protocol.packet_builder import build_packet

        try:
            # Step 1: reverse scale/offset → raw = (user_value - offset) / scale
            if signal.scale == 0:
                raise ValueError(
                    f"Signal '{signal.signal_name}' has scale=0 in config — cannot compute raw value."
                )
            raw = (val - signal.offset) / signal.scale

            # Step 2: place it into the frame, leaving every other bit alone
            payload = self._payload_to_write(signal)
            if payload is None:
                return
            if signal.is_boolean:
                raw = 1 if round(raw) != 0 else 0
            elif _is_integer(signal):
                raw = round(raw)
            encode_raw_into(payload, signal, raw)
            self._editor_recent_writes.setdefault(signal.frame_id, {})[signal.signal_name] = (
                signal, raw, time.monotonic())

            # Step 3: wrap in the full packet envelope (header + CRC + footer)
            pkt = build_packet(self._config.protocol, signal.frame_id, bytes(payload))

        except (OverflowError, struct.error, ValueError) as exc:
            if hasattr(self, "_toast"):
                self._toast(f"Write Error: {exc}")
            return

        self._serial.enqueue_priority_tx(pkt)
        self._log_activity(
            f"Write: {signal.signal_name} = {val} {signal.unit}  "
            f"(raw=0x{pkt.hex().upper()})"
        )

    def _payload_to_write(self, signal) -> Optional[bytearray]:
        """The payload of ``signal``'s frame as the device holds it now, or
        None if the user decides not to send it.

        That is the last payload received, plus writes too recent to have been
        reported back. If nothing was received the other signals are unknown,
        and sending the frame would set them to 0: ask first.
        """
        if not hasattr(self, "_editor_recent_writes"):
            self._editor_recent_writes = {}
        fid = signal.frame_id
        writes = self._editor_recent_writes.setdefault(fid, {})
        latest = getattr(self, "_latest_payload_by_frame", {}).get(fid)
        now = time.monotonic()
        if latest is not None:
            for name in [n for n, (_, _, t) in writes.items() if now - t > _READBACK_TIME_S]:
                del writes[name]
        else:
            unknown = [
                s for s in self._config.signals_by_frame.get(fid, [])
                if s.signal_name != signal.signal_name and s.signal_name not in writes
            ]
            if unknown:
                names = ", ".join(s.signal_name for s in unknown[:12]) + (" …" if len(unknown) > 12 else "")
                answer = QMessageBox.question(
                    self if isinstance(self, QWidget) else None, "Write parameter",
                    f"No data has been received for frame 0x{fid:X} yet, so the current values of its "
                    f"other signals are unknown.\n\nWriting {signal.signal_name} now also sends 0 for: "
                    f"{names}.\n\nSend anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return None
                writes.update({s.signal_name: (s, 0, now) for s in unknown})

        frame_def = self._config.frames.get(fid)
        length = max(
            [signal.end_byte, (frame_def.payload_length or 0) if frame_def else 0, len(latest or b"")]
            + [s.end_byte for s, _, _ in writes.values()])
        payload = bytearray(latest or b"")
        payload.extend(bytes(length - len(payload)))
        for spec, raw, _ in writes.values():
            encode_raw_into(payload, spec, raw)
        return payload


def _is_integer(signal) -> bool:
    return not signal.data_type.startswith("float")


def _value_range(signal) -> Tuple[float, float]:
    """Engineering values the signal can carry, narrowed by its min / max."""
    if _is_integer(signal):
        width = signal.bit_length or 8 * signal.byte_length
        raw = (-(1 << (width - 1)), (1 << (width - 1)) - 1) if signal.is_signed else (0, (1 << width) - 1)
        lo, hi = sorted(r * signal.scale + signal.offset for r in raw)
    else:
        lo, hi = -1e18, 1e18
    return (lo if signal.min_value is None else signal.min_value,
            hi if signal.max_value is None else signal.max_value)


def _decimals(signal) -> int:
    """Decimals needed to enter every value the signal can carry."""
    steps = [signal.scale, signal.offset] if _is_integer(signal) else [1e-6]
    steps += [v for v in (signal.min_value, signal.max_value) if v is not None]
    return min(12, max(0, *(-Decimal(repr(float(v))).normalize().as_tuple().exponent for v in steps)))
