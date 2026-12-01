"""Bounded level adjustment for 16 kHz assistant output. Input and output lengths match."""

from array import array
import math
import sys


RATE = 16000
FRAME = 320
FULL = 32768
PEAK_LIMIT = round(FULL * 10 ** (-1 / 20))
TARGET_RMS = FULL * 10 ** (-16 / 20)
QUIET_RMS = FULL * 10 ** (-50 / 20)
DEFAULT_BOOST_DB = 12
PROFILE_VERSION = 1


def _db(value):
    return round(20 * math.log10(value / FULL), 1) if value > 0 else None


class VoiceLevel:
    def __init__(self, max_boost_db=DEFAULT_BOOST_DB):
        self.max_gain = 10 ** (max_boost_db / 20)
        self.gain = 1.0
        self.envelope = 0.0
        self.active_samples = 0
        self.input_energy = self.output_energy = 0
        self.input_peak = self.output_peak = 0

    def process(self, pcm):
        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        for start in range(0, len(samples), FRAME):
            frame = samples[start:start + FRAME]
            count = len(frame)
            seconds = count / RATE
            energy = sum(s * s for s in frame)
            rms = math.sqrt(energy / count)
            peak = max(map(abs, frame))
            self.input_peak = max(self.input_peak, peak)
            self.envelope = max(rms, self.envelope * math.exp(-seconds / 0.35))
            if rms <= QUIET_RMS:
                # Leave background and digital silence intact. The next voiced frame ramps from unity.
                self.gain = 1.0
                self.output_peak = max(self.output_peak, peak)
                continue
            self.active_samples += count
            self.input_energy += energy
            if self.max_gain == 1.0:
                self.output_energy += energy
                self.output_peak = max(self.output_peak, peak)
                continue
            # Use only samples already available. A transient sets the headroom for this
            # frame immediately; adjacent quiet syllables approach their gain gradually.
            ceiling = PEAK_LIMIT / peak
            initial = min(self.gain, ceiling)
            target = min(ceiling, self.max_gain, max(1.0, TARGET_RMS / self.envelope))
            tau = 0.09 if target > initial else 0.04
            self.gain = target + (initial - target) * math.exp(-seconds / tau)
            increment = (self.gain - initial) / count
            for offset, sample in enumerate(frame, 1):
                value = round(sample * (initial + increment * offset))
                samples[start + offset - 1] = value
                self.output_energy += value * value
                self.output_peak = max(self.output_peak, abs(value))
        if sys.byteorder != "little":
            samples.byteswap()
        return samples.tobytes()

    def levels(self):
        count = self.active_samples or 1
        return {"input_peak_dbfs": _db(self.input_peak), "output_peak_dbfs": _db(self.output_peak),
                "input_active_rms_dbfs": _db(math.sqrt(self.input_energy / count)),
                "output_active_rms_dbfs": _db(math.sqrt(self.output_energy / count))}
