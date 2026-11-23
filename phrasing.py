from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from pathlib import Path
from statistics import median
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


@dataclass(frozen=True)
class MeasureFeatures:
    tick: int
    onset_density: float
    average_pitch: float | None
    register: float | None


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

    def analyze(self, notes: tuple[Note, ...] | None = None) -> tuple[ContourPoint, ...]:
        pitches = self._onset_pitches(notes)
        ticks = sorted(pitches)
        prefix = [0]
        for tick in ticks:
            prefix.append(prefix[-1] + pitches[tick])

        radius = 6 * self.ticks_per_quarter
        means = []
        densities = []
        for tick in ticks:
            start = max(0, tick - radius)
            end = min(self.score.end_tick, tick + radius)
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

    def detect_sections(
        self, notes: tuple[Note, ...] | None = None
    ) -> tuple[SectionChange, ...]:
        """Compare adjacent measures and report boundaries supported by two indicators."""
        pitches = self._onset_pitches(notes)
        ticks = sorted(pitches)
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
                left = bisect_left(ticks, measure_start)
                right = bisect_left(ticks, end)
                measure_pitches = [pitches[tick] for tick in ticks[left:right]]
                measures.append(MeasureFeatures(
                    tick=ceil(measure_start),
                    onset_density=len(measure_pitches) * self.ticks_per_quarter / float(end - measure_start),
                    average_pitch=sum(measure_pitches) / len(measure_pitches) if measure_pitches else None,
                    register=median(measure_pitches) if measure_pitches else None,
                ))
                measure_start = end

        changes = []
        recent = {}
        for index, (previous, current) in enumerate(zip(measures, measures[1:]), start=1):
            recent = {name: at for name, at in recent.items() if index - at <= 2}
            density_difference = abs(current.onset_density - previous.onset_density)
            if density_difference > 0 and density_difference >= 0.50 * previous.onset_density:
                recent["onset_density"] = index
            if previous.average_pitch is not None and current.average_pitch is not None:
                difference = abs(current.average_pitch - previous.average_pitch)
                if difference > 0 and difference >= 0.50 * previous.average_pitch:
                    recent["average_pitch"] = index
            if previous.register is not None and current.register is not None:
                if abs(current.register - previous.register) >= 9:
                    recent["register"] = index
            if len(recent) >= 2:
                boundary = min(recent.values())
                changes.append(SectionChange(measures[boundary].tick, boundary + 1, tuple(recent)))
                recent.clear()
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
