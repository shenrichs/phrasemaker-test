from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Note:
    onset_tick: int
    pitch: int
    velocity: int
    track: int
    channel: int


@dataclass(frozen=True)
class Tempo:
    tick: int
    bpm: float


@dataclass(frozen=True)
class TimeSignature:
    tick: int
    numerator: int
    denominator: int


@dataclass(frozen=True)
class Score:
    format: int
    ticks_per_quarter: int | None
    notes: tuple[Note, ...]
    end_tick: int
    tempos: tuple[Tempo, ...] = ()
    time_signatures: tuple[TimeSignature, ...] = ()


class MidiReader(Protocol):
    def read(self, path: Path) -> Score: ...


@dataclass(frozen=True)
class ContourPoint:
    tick: int
    mean_pitch: float
    onset_density: float
    pitch_slope: float
    density_slope: float


@dataclass(frozen=True)
class SectionChange:
    tick: int
    measure: int
    indicators: tuple[str, ...]


# Natural minor plus the raised sixth and seventh used in melodic and harmonic minor.
_SCALE_INTERVALS = ((0, 2, 4, 5, 7, 9, 11), (0, 2, 3, 5, 7, 8, 9, 10, 11))
_KEY_SETS = tuple(
    frozenset((tonic + interval) % 12 for interval in intervals)
    for intervals in _SCALE_INTERVALS
    for tonic in range(12)
)


@dataclass(frozen=True)
class SectionPerformance:
    start_tick: int
    velocity_gain: float
    velocities: tuple[tuple[int, int], ...]
    tempos: tuple[Tempo, ...]


@dataclass(frozen=True)
class Adjustment:
    contour: ContourPoint
    velocity_delta: float
    tempo_delta_bpm: float

    def velocity_for(self, original_velocity: int) -> int:
        return min(127, max(1, round(original_velocity + self.velocity_delta)))


class PhrasingAnalysis:
    def __init__(self, score: Score):
        if score.format != 1:
            raise ValueError("Expected a Format 1 MIDI file.")
        if score.ticks_per_quarter is None or score.ticks_per_quarter <= 0:
            raise ValueError("Expected ticks-per-quarter MIDI timing.")
        self.score = score
        self.ticks_per_quarter = score.ticks_per_quarter

    @classmethod
    def from_midi(cls, path: Path, reader: MidiReader) -> "PhrasingAnalysis":
        return cls(reader.read(path))

    def _onset_pitches(self, notes: tuple[Note, ...] | None) -> dict[int, int]:
        pitches = {}
        for note in self.score.notes if notes is None else notes:
            pitches[note.onset_tick] = max(
                note.pitch, pitches.get(note.onset_tick, note.pitch)
            )
        return pitches

    def analyze(
        self, notes: tuple[Note, ...] | None = None, *,
        start_tick: int = 0, end_tick: int | None = None,
    ) -> tuple[ContourPoint, ...]:
        pitches = self._onset_pitches(notes)
        ticks = sorted(pitches)
        prefix = [0]
        for tick in ticks:
            prefix.append(prefix[-1] + pitches[tick])

        end_tick = self.score.end_tick if end_tick is None else end_tick
        radius = 6 * self.ticks_per_quarter
        means = []
        densities = []
        for tick in ticks:
            start = max(start_tick, tick - radius)
            end = min(end_tick, tick + radius)
            left = bisect_left(ticks, start)
            right = bisect_right(ticks, end)
            count = right - left
            means.append((prefix[right] - prefix[left]) / count)
            width = (end - start) / self.ticks_per_quarter
            densities.append(count / width if width > 0 else 0.0)

        def slope(values: list[float], index: int) -> float:
            left = max(0, index - 1)
            right = min(len(ticks) - 1, index + 1)
            beats = (ticks[right] - ticks[left]) / self.ticks_per_quarter
            return (values[right] - values[left]) / beats if beats else 0.0

        return tuple(
            ContourPoint(tick, means[index], densities[index],
                         slope(means, index), slope(densities, index))
            for index, tick in enumerate(ticks)
        )

    def _measure_starts(self) -> list[int]:
        signatures = {0: TimeSignature(0, 4, 4)}
        signatures.update((signature.tick, signature) for signature in self.score.time_signatures)
        signature_ticks = sorted(signatures)

        measures = []
        for index, start in enumerate(signature_ticks):
            signature = signatures[start]
            if signature.numerator <= 0 or signature.denominator <= 0:
                raise ValueError("Expected a positive time signature.")
            stop = self.score.end_tick
            if index + 1 < len(signature_ticks):
                stop = min(stop, signature_ticks[index + 1])
            measure_length = Fraction(
                4 * self.ticks_per_quarter * signature.numerator, signature.denominator
            )
            measure_start = Fraction(start)
            while measure_start < stop:
                end = min(measure_start + measure_length, stop)
                measures.append(ceil(measure_start))
                measure_start = end
        return measures

    def detect_sections(
        self, notes: tuple[Note, ...] | None = None
    ) -> tuple[SectionChange, ...]:
        """Start a section when no key matches all its classified segments."""
        ordered = sorted(self.score.notes if notes is None else notes,
                         key=lambda note: note.onset_tick)
        ticks = [note.onset_tick for note in ordered]
        measure_starts = self._measure_starts()
        changes = []
        compatible = set(_KEY_SETS)
        for index, start in enumerate(measure_starts[:max(1, len(measure_starts) - 3)]):
            end = (measure_starts[index + 4] if index + 4 < len(measure_starts)
                   else self.score.end_tick + 1)
            left, right = bisect_left(ticks, start), bisect_left(ticks, end)
            counts = [0] * 12
            for note in ordered[left:right]:
                counts[note.pitch % 12] += 1
            matches = {
                key for key in _KEY_SETS
                if right > left and 4 * sum(counts[pitch] for pitch in key) >= 3 * (right - left)
            }
            if matches:
                shared = compatible & matches
                if not shared:
                    changes.append(SectionChange(start, index + 1, ("key",)))
                compatible = shared or matches
        return tuple(changes)


@dataclass(frozen=True)
class PerformanceShaper:
    velocity_gain: float
    tempo_gain: float

    def shape(self, contour: tuple[ContourPoint, ...]) -> tuple[Adjustment, ...]:
        return tuple(
            Adjustment(point, self.velocity_gain * point.pitch_slope,
                       self.tempo_gain * point.density_slope)
            for point in contour
        )


    def shape_score(
        self, analysis: PhrasingAnalysis, notes: tuple[Note, ...] | None = None,
        *, initial_velocity: int | None = None, initial_tempo: float | None = None,
    ) -> tuple[SectionPerformance, ...]:
        """Generate an onset-level performance with an unclipped velocity gain per section."""
        ordered = sorted(analysis.score.notes if notes is None else notes,
                         key=lambda note: note.onset_tick)
        if not ordered:
            return ()
        velocity = ordered[0].velocity if initial_velocity is None else initial_velocity
        tempo = initial_tempo
        if tempo is None:
            opening_tempos = [event for event in analysis.score.tempos
                              if event.tick <= ordered[0].onset_tick]
            tempo = max(opening_tempos, key=lambda event: event.tick).bpm if opening_tempos else 120.0
        if not 1 <= velocity <= 127 or tempo <= 0:
            raise ValueError("Expected a MIDI velocity from 1 to 127 and a positive tempo.")

        ticks = [note.onset_tick for note in ordered]
        starts = [0, *(change.tick for change in analysis.detect_sections(tuple(ordered)))]
        sections = []
        for start, end in zip(starts, [*starts[1:], analysis.score.end_tick + 1]):
            left, right = bisect_left(ticks, start), bisect_left(ticks, end)
            contour = analysis.analyze(tuple(ordered[left:right]), start_tick=start,
                                       end_tick=min(end, analysis.score.end_tick))
            if not contour:
                continue
            pitch = [point.pitch_slope - contour[0].pitch_slope for point in contour]
            limits = [(127 - velocity) / delta if delta > 0 else (1 - velocity) / delta
                      for delta in pitch if delta]
            gain = min(limits, default=0.0)
            velocities = tuple((point.tick, round(velocity + gain * delta))
                               for point, delta in zip(contour, pitch))
            tempos = tuple(
                Tempo(point.tick, max(min(1.0, tempo), tempo + self.tempo_gain *
                                      (point.density_slope - contour[0].density_slope)))
                for point in contour
            )
            sections.append(SectionPerformance(start, gain, velocities, tempos))
            velocity = velocities[-1][1]
            tempo = tempos[-1].bpm
        return tuple(sections)
