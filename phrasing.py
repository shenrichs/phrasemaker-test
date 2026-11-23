from bisect import bisect_left, bisect_right
from dataclasses import dataclass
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
class Score:
    format: int
    ticks_per_quarter: int | None
    notes: tuple[Note, ...]
    end_tick: int
    tempos: tuple[Tempo, ...] = ()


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

    def analyze(self, notes: tuple[Note, ...] | None = None) -> tuple[ContourPoint, ...]:
        pitches = {}
        for note in self.score.notes if notes is None else notes:
            pitches[note.onset_tick] = max(
                note.pitch, pitches.get(note.onset_tick, note.pitch)
            )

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
