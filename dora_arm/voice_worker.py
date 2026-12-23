"""Kokoro speech in its own process: one JSON line of text in, one line of base64 WAV out."""
import base64
from io import BytesIO
import json
import sys
import wave

THREADS = 3  # as the other CPU models: the control loop keeps the rest


def wav(samples, rate):
    """Encode float samples as 16-bit mono."""
    import numpy as np
    out = BytesIO()
    with wave.open(out, 'wb') as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes((np.clip(samples, -1, 1)*32767).astype('<i2').tobytes())
    return out.getvalue()


def main(model, voices, voice):
    import onnxruntime
    from kokoro_onnx import Kokoro
    # The replies own stdout. Libraries print to stderr.
    replies, sys.stdout = sys.stdout, sys.stderr
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    kokoro = Kokoro.from_session(
        onnxruntime.InferenceSession(model, options, providers=['CPUExecutionProvider']), voices)
    for line in sys.stdin:
        clip = wav(*kokoro.create(json.loads(line)['text'], voice=voice))
        replies.write(base64.b64encode(clip).decode('ascii')+'\n')
        replies.flush()


if __name__ == '__main__':
    main(*sys.argv[1:])
