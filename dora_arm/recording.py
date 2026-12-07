"""Forward one recording transition at a time to the Dora recorder and player."""
import asyncio
from collections import OrderedDict


class CaptureControls:
    def __init__(self):
        self.requests = asyncio.Queue(maxsize=1)
        self.pending = None
        self.status = {}
        self.accepted = OrderedDict()

    @property
    def blocks_motion(self):
        return self.status.get("mode") == "replaying" or (
            self.pending is not None and self.pending[1] == "replay"
        )

    def submit(self, request_id, action):
        previous = self.accepted.get(request_id)
        if previous is not None:
            if action != previous:
                raise ValueError("This request was already used for a different action")
            return
        if self.pending:
            raise ValueError("Another recording action is starting")
        mode = self.status.get("mode")
        if mode is None:
            raise ValueError("Waiting for the Dora recorder")
        if action == "replay" and not self.status.get("samples"):
            raise ValueError("Record an action before starting replay")
        if action == "record" and mode == "replaying":
            raise ValueError("Stop replay before recording")
        self.requests.put_nowait({"capture": action, "request_id": request_id})
        self.pending = (request_id, action)
        self.accepted[request_id] = action
        if len(self.accepted) > 256:
            self.accepted.popitem(last=False)

    def observe(self, status):
        self.status = status
        if self.pending and status.get("request_id") == self.pending[0]:
            self.pending = None
