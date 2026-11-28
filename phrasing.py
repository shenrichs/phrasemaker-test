from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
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


DEFAULT_SCAN_WINDOW_WIDTH = 6
TIME_SIGNATURES = {
    "3/4": (3, 4),
    "6/8": (6, 8),
    "3/8": (3, 8),
    "2/4": (2, 4),
    "4/4": (4, 4),
    "2/2": (2, 2),
}


class PhrasingAnalysis:
    def __init__(
        self, score: Score, *, scan_window_width: int = DEFAULT_SCAN_WINDOW_WIDTH,
        time_signature: str | None = None,
    ):
        if type(scan_window_width) is not int or not 1 <= scan_window_width <= 6:
            raise ValueError("Scan window width must be a whole number from 1 to 6.")
        self.scan_window_width = scan_window_width
        if score.format != 1:
            raise ValueError("Expected a Format 1 MIDI file.")
        if score.ticks_per_quarter is None or score.ticks_per_quarter <= 0:
            raise ValueError("Expected ticks-per-quarter MIDI timing.")
        if time_signature is not None:
            if time_signature not in TIME_SIGNATURES:
                raise ValueError(f"Choose a time signature: {', '.join(TIME_SIGNATURES)}.")
            numerator, denominator = TIME_SIGNATURES[time_signature]
            score = replace(score, time_signatures=(TimeSignature(0, numerator, denominator),))
        else:
            denominator = 4
        self.score = score
        self.ticks_per_quarter = score.ticks_per_quarter
        self.ticks_per_beat = self.ticks_per_quarter * 4 / denominator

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
        radius = self.scan_window_width * self.ticks_per_beat
        means = []
        densities = []
        for tick in ticks:
            start = max(start_tick, tick - radius)
            end = min(end_tick, tick + radius)
            left = bisect_left(ticks, start)
            right = bisect_right(ticks, end)
            count = right - left
            means.append((prefix[right] - prefix[left]) / count)
            width = (end - start) / self.ticks_per_beat
            densities.append(count / width if width > 0 else 0.0)

        def slope(values: list[float], index: int) -> float:
            left = max(0, index - 1)
            right = min(len(ticks) - 1, index + 1)
            beats = (ticks[right] - ticks[left]) / self.ticks_per_beat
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

    def section_starts(self, section_breaks: tuple[int, ...]) -> tuple[int, ...]:
        """Map one-based section-start measures to ticks in score order."""
        measures = self._measure_starts()
        if any(type(measure) is not int or not 2 <= measure <= len(measures)
               for measure in section_breaks):
            raise ValueError(f"Section breaks must be whole measure numbers from 2 to {len(measures)}.")
        return (0, *(measures[measure - 1] for measure in sorted(set(section_breaks))))

    def prompt_section_breaks(self) -> tuple[int, ...]:
        """Ask the user for section starts identified by reviewing the score."""
        while True:
            response = input(
                "Enter the measure numbers where new sections start, "
                "separated by commas (blank for one section): "
            ).strip()
            try:
                breaks = tuple(int(value) for value in response.split(",")) if response else ()
            except ValueError:
                print("Enter whole measure numbers separated by commas.")
                continue
            try:
                self.section_starts(breaks)
            except ValueError as error:
                print(error)
                continue
            return tuple(sorted(set(breaks)))


@dataclass(frozen=True)
class PerformanceShaper:
    velocity_gain: float
    tempo_gain: int

    def __post_init__(self):
        if type(self.tempo_gain) is not int or self.tempo_gain < 0:
            raise ValueError("Tempo gain must be a whole number of zero or greater.")

    def shape(self, contour: tuple[ContourPoint, ...]) -> tuple[Adjustment, ...]:
        return tuple(
            Adjustment(point, self.velocity_gain * point.pitch_slope,
                       self.tempo_gain * point.density_slope)
            for point in contour
        )


    def shape_score(
        self, analysis: PhrasingAnalysis, notes: tuple[Note, ...] | None = None,
        *, section_breaks: tuple[int, ...] = (),
        initial_velocity: int | None = None, initial_tempo: float | None = None,
    ) -> tuple[SectionPerformance, ...]:
        """Calculate velocity gain for each section and use the supplied tempo gain."""
        starts = analysis.section_starts(section_breaks)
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
        velocity_floor = 20
        velocity = max(velocity_floor, velocity)

        ticks = [note.onset_tick for note in ordered]
        sections = []
        for start, end in zip(starts, [*starts[1:], analysis.score.end_tick + 1]):
            left, right = bisect_left(ticks, start), bisect_left(ticks, end)
            contour = analysis.analyze(tuple(ordered[left:right]), start_tick=start,
                                       end_tick=min(end, analysis.score.end_tick))
            if not contour:
                continue
            pitch = [point.pitch_slope - contour[0].pitch_slope for point in contour]
            limits = [(127 - velocity) / delta if delta > 0 else (velocity_floor - velocity) / delta
                      for delta in pitch if delta]
            velocity_gain = min(limits, default=0.0)
            velocities = tuple((point.tick, round(velocity + velocity_gain * delta))
                               for point, delta in zip(contour, pitch))
            tempos = tuple(
                Tempo(point.tick, max(min(1.0, tempo), tempo + self.tempo_gain *
                                      (point.density_slope - contour[0].density_slope)))
                for point in contour
            )
            sections.append(SectionPerformance(start, velocity_gain, velocities, tempos))
            velocity = velocities[-1][1]
            tempo = tempos[-1].bpm
        return tuple(sections)
