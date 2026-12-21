"""Save and loop the simulated driver's measured frames."""

from bisect import bisect_right
import json
import logging
import os
from tempfile import NamedTemporaryFile

from .model import PERIOD, validate_positions

MAX_SAMPLES = 12_000
MAX_SECONDS = 60


class Takes:
    def __init__(self, path):
        self.path = path
        self.saved = []
        self.offsets = []
        self.recording = None
        self.started = None
        self.request_id = ""
        self.error = None
        self.tick = 0
        try:
            with path.open() as stream:
                self._load([json.loads(line) for _, line in zip(range(MAX_SAMPLES), stream)])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as error:
            logging.warning("Could not load the last recording: %s", error)
            self.error = "Could not load the last recording"

    def _load(self, frames):
        # Legacy six-value recordings cannot be reinterpreted as GEM data.
        for frame in frames:
            validate_positions(frame["feedback"]["positions"])
        first = frames[0]["monotonic_s"] if frames else 0
        offsets = [frame["monotonic_s"] - first for frame in frames]
        if any(a >= b for a, b in zip(offsets, offsets[1:])):
            raise ValueError("Recording timestamps must advance")
        self.saved, self.offsets = frames, offsets

    def _finish(self):
        frames, self.recording = self.recording, None
        if frames is None:
            return
        if not frames:
            self.error = "No frames captured"
            return
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as stream:
                temporary = stream.name
                for frame in frames:
                    stream.write(json.dumps(frame, allow_nan=False, separators=(",", ":")) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
            self._load(frames)
        except OSError as error:
            logging.warning("Could not save arm recording: %s", error)
            self.error = "Could not save the recording"
        finally:
            if temporary:
                os.unlink(temporary)

    def request(self, action, now):
        self.request_id = action["request_id"]
        self.error = None
        match action["capture"]:
            case "record":
                if self.started is not None:
                    self.error = "Stop replay before recording"
                elif self.recording is None:
                    self.recording = []
            case "stop":
                self.started = None
                self._finish()
            case "replay":
                self._finish()
                if self.saved:
                    if self.started is None:
                        self.started = now
                else:
                    self.error = "Record an action first"

    def observe(self, measurement):
        now = measurement["monotonic_s"]
        if self.recording is not None:
            self.recording.append(measurement)
            if len(self.recording) >= MAX_SAMPLES or now - self.recording[0]["monotonic_s"] >= MAX_SECONDS:
                self._finish()

        frame = measurement
        loop = position = 0
        mode = "idle"
        samples = len(self.saved)
        duration = self.offsets[-1] + PERIOD if self.saved else 0
        if self.recording is not None:
            mode = "recording"
            samples = len(self.recording)
            position = duration = now - self.recording[0]["monotonic_s"] + PERIOD
        elif self.started is not None:
            mode = "replaying"
            completed, position = divmod(max(0, now - self.started), duration)
            loop = int(completed) + 1
            frame = self.saved[bisect_right(self.offsets, position) - 1]

        self.tick += 1
        feedback = dict(frame["feedback"], tick=self.tick)
        status = frame["controller_status"]
        if mode == "replaying":
            feedback.update(session_id="", applied_sequence=0, pipeline=None)
            status = dict(status, session_id="", sequence=0)
        return dict(
            frame,
            feedback=feedback,
            controller_status=status,
            monotonic_s=now,
            source_tick=frame["feedback"]["tick"],
            recording=dict(
                mode=mode, samples=samples, duration_ms=round(duration * 1000),
                loop=loop, position_ms=round(position * 1000), error=self.error,
                request_id=self.request_id,
            ),
        )
