"""Carry the demo's existing JSON messages as single-value Dora Arrow arrays."""

import json

import pyarrow as pa


def publish(node, output, value):
    payload = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    node.send_output(output, pa.array([payload], type=pa.binary()))


def read(event):
    return json.loads(event["value"][0].as_py())
