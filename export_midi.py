"""Apply phrasing and timing adjustments to a Format 1 MIDI file."""

import argparse
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from random import Random
from struct import pack, unpack


from phrasing import (
    DEFAULT_SCAN_WINDOW_WIDTH, TIME_SIGNATURES, Note, PhrasingAnalysis, PerformanceShaper,
    Score, Tempo, TimeSignature,
)


def read_vlq(stream):
    value = 0
    while True:
        byte = stream.read(1)[0]
        value = (value << 7) | (byte & 127)
        if byte < 128:
            return value


def vlq(value):
    parts = [value & 127]
    while value >= 128:
        value >>= 7
        parts.append((value & 127) | 128)
    return bytes(reversed(parts))


def read_chunk(stream, expected):
    assert stream.read(4) == expected
    size, = unpack('>I', stream.read(4))
    data = stream.read(size)
    assert len(data) == size
    return data


def read_midi(data):
    stream = BytesIO(data)
    header = read_chunk(stream, b'MThd')
    fmt, count, ppq = unpack('>HHH', header[:6])
    tracks, notes, tempos, meters = [], [], [], []
    for index in range(count):
        track = BytesIO(read_chunk(stream, b'MTrk'))
        tick, running, events = 0, None, []
        while True:
            tick += read_vlq(track)
            status = track.read(1)[0]
            if status < 128:
                track.seek(-1, 1)
                status = running
                assert status is not None
            if status == 255:
                kind = track.read(1)[0]
                size = read_vlq(track)
                payload = track.read(size)
                event = bytes((status, kind)) + vlq(size) + payload
                if kind == 81:
                    tempos.append(Tempo(tick, 60_000_000 / int.from_bytes(payload, 'big')))
                if kind == 88:
                    meters.append(TimeSignature(tick, payload[0], 2 ** payload[1]))
            elif status in (240, 247):
                size = read_vlq(track)
                event = bytes((status,)) + vlq(size) + track.read(size)
            else:
                running = status
                kind = status >> 4
                payload = track.read(1 if kind in (12, 13) else 2)
                event = bytes((status,)) + payload
                if kind == 9 and payload[1]:
                    notes.append(Note(tick, payload[0], payload[1], index, status & 15))
            events.append((tick, event))
            if event.startswith(b'\xff\x2f'):
                break
        tracks.append(events)
    return header, tracks, Score(fmt, ppq, tuple(notes), max(t[-1][0] for t in tracks),
                                 tuple(tempos), tuple(meters))


def chunk(tag, payload):
    return tag + pack('>I', len(payload)) + payload


def encode_track(events):
    payload = bytearray()
    previous_tick = 0
    for tick, event in events:
        payload.extend(vlq(tick - previous_tick))
        payload.extend(event)
        previous_tick = tick
    return chunk(b'MTrk', payload)


def vary_note_timing(tracks, ticks_per_quarter, opening_tick):
    """Shift note-ons and note-offs while preserving same-pitch event order."""
    rng = Random(42)
    attack_limit = round(ticks_per_quarter * 0.016)
    release_limit = round(ticks_per_quarter * 0.024)
    groups = defaultdict(lambda: defaultdict(list))

    for track_index, track in enumerate(tracks):
        for event_index, (tick, event) in enumerate(track):
            kind = event[0] >> 4
            if kind in (8, 9):
                channel_pitch = event[0] & 15, event[1]
                limit = attack_limit if kind == 9 and event[2] else release_limit
                groups[channel_pitch][tick].append((track_index, event_index, limit))

    new_ticks = {}
    for by_tick in groups.values():
        ticks = sorted(by_tick)
        for index, tick in enumerate(ticks):
            events = by_tick[tick]
            limit = min(limit for _, _, limit in events)
            earliest_tick = opening_tick if tick >= opening_tick else 0
            low = max(-limit, earliest_tick - tick)
            high = limit
            # Leave at least one tick between originally distinct same-pitch events.
            if index:
                low = max(low, -((tick - ticks[index - 1] - 1) // 2))
            if index + 1 < len(ticks):
                high = min(high, (ticks[index + 1] - tick - 1) // 2)
            delta = 0 if tick == opening_tick else rng.randint(low, high)
            for track_index, event_index, _ in events:
                new_ticks[track_index, event_index] = tick + delta

    adjusted = []
    for track_index, track in enumerate(tracks):
        events = [
            (new_ticks.get((track_index, event_index), tick), event)
            for event_index, (tick, event) in enumerate(track[:-1])
        ]
        events.sort(key=lambda pair: pair[0])
        end_tick, end_event = track[-1]
        if events:
            end_tick = max(end_tick, events[-1][0])
        adjusted.append([*events, (end_tick, end_event)])
    return adjusted


def shape_midi(data, *, tempo_gain, section_breaks=(), initial_tempo=None, initial_velocity=None,
               scan_window_width=DEFAULT_SCAN_WINDOW_WIDTH, time_signature=None):
    header, tracks, score = read_midi(data)
    analysis = PhrasingAnalysis(score, scan_window_width=scan_window_width,
                                time_signature=time_signature)
    sections = PerformanceShaper(velocity_gain=1, tempo_gain=tempo_gain).shape_score(
        analysis, section_breaks=section_breaks,
        initial_tempo=initial_tempo, initial_velocity=initial_velocity,
    )
    if not sections and time_signature is None:
        return data

    velocities = dict(pair for section in sections for pair in section.velocities)
    tempo_events = []
    for section in sections:
        for point in section.tempos:
            microseconds = round(60_000_000 / point.bpm)
            if not 1 <= microseconds <= 0xFFFFFF:
                raise ValueError(
                    f"Tempo at tick {point.tick} is outside the MIDI range. "
                    "Adjust the initial tempo or tempo gain."
                )
            tempo_events.append((point.tick, b'\xff\x51\x03' + microseconds.to_bytes(3, 'big')))
    if tempo_events and tempo_events[0][0] > 0:
        tempo_events.insert(0, (0, tempo_events[0][1]))

    shaped_tracks = []
    for index, track in enumerate(tracks):
        events = []
        if index == 0 and time_signature is not None:
            numerator, denominator = TIME_SIGNATURES[time_signature]
            event = b'\xff\x58\x04' + bytes((numerator, denominator.bit_length() - 1,
                                              96 // denominator, 8))
            events.append((0, event))
        for tick, event in track[:-1]:
            if tempo_events and event.startswith(b'\xff\x51'):
                continue
            if time_signature is not None and event.startswith(b'\xff\x58'):
                continue
            if event[0] >> 4 == 9 and event[2]:
                event = event[:2] + bytes((velocities[tick],))
            events.append((tick, event))
        if index == 0:
            events.extend(tempo_events)
            events.sort(key=lambda pair: pair[0])
        shaped_tracks.append([*events, track[-1]])

    adjusted = (vary_note_timing(shaped_tracks, analysis.ticks_per_quarter, min(velocities))
                if velocities else shaped_tracks)
    return chunk(b'MThd', header) + b''.join(encode_track(track) for track in adjusted)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='Input MIDI file')
    parser.add_argument('destination', type=Path, help='New output MIDI file')
    parser.add_argument('--section-breaks', nargs='*', type=int, default=(),
                        help='One-based measures where new sections start')
    parser.add_argument('--initial-tempo', type=float, help='Opening tempo in BPM')
    parser.add_argument('--tempo-gain', type=float, required=True,
                        help='Scale of tempo variation (0 keeps the opening tempo)')
    parser.add_argument('--initial-velocity', type=int, help='Opening MIDI velocity')
    parser.add_argument('--scan-window-width', type=int, choices=range(1, 7),
                        default=DEFAULT_SCAN_WINDOW_WIDTH,
                        help='Beats on each side of an onset (default: %(default)s)')
    parser.add_argument('--time-signature', choices=TIME_SIGNATURES,
                        help='Meter used for analysis, section numbering, and MIDI output')
    args = parser.parse_args()

    try:
        data = shape_midi(
            args.source.read_bytes(), tempo_gain=args.tempo_gain,
            section_breaks=tuple(args.section_breaks),
            initial_tempo=args.initial_tempo, initial_velocity=args.initial_velocity,
            scan_window_width=args.scan_window_width,
            time_signature=args.time_signature,
        )
        with args.destination.open('xb') as output:
            output.write(data)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{parser.prog}: {error}\n')


if __name__ == '__main__':
    main()
