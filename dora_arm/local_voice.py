"""On-device speech-to-text (Whisper CUDA/CPU) and text-to-speech (Kokoro)."""
import asyncio
import base64
from contextlib import suppress
from io import BytesIO
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import time
import wave

import aiohttp

from .local_llm import gpu_available, server_env

MAX_WAV_BYTES = 512 * 1024
MAX_WAV_B64 = 720 * 1024
MAX_TTS_WAV_BYTES = 720 * 1024
MAX_SPEAK_CHARS = 200
SPEAK_TIMEOUT = 20
STT_MODEL_NAME = 'Whisper base.en'
TTS_VOICE = 'af_heart'
TTS_VOICE_NAME = 'Kokoro Heart'
WHISPER_DOMAIN_PROMPT = (
    'Pack, add, set, swap, replace, remove, undo, empty, observe, restore, '
    'chaos, fist bump, clean up, shuffle, tray, package, bench, slot, red, blue, green, yellow, block, blocks.'
)

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]+')
_ARTIFACT_RE = re.compile(r'(?:\[[^\]]{1,24}\]|\((?:music|applause|silence|inaudible|laughter|blank audio)\))', re.I)


def validate_wav_b64(wav_b64):
    """Decode and validate a bounded RIFF/WAVE payload from untrusted input."""
    if not isinstance(wav_b64, str) or not wav_b64 or len(wav_b64) > MAX_WAV_B64:
        raise ValueError('Audio clip is missing or too long (max 15 s).')
    try:
        raw = base64.b64decode(wav_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError('Invalid base64 audio payload.') from exc
    if len(raw) < 44 or len(raw) > MAX_WAV_BYTES:
        raise ValueError('Audio clip must be between 44 B and 512 KiB.')
    if raw[:4] != b'RIFF' or raw[8:12] != b'WAVE':
        raise ValueError('Audio clip must be a PCM WAV recording.')
    return raw


def realtime_factor(raw, ms):
    """Seconds of audio handled per second of work. None if the header is malformed."""
    try:
        with wave.open(BytesIO(raw)) as clip:
            return clip.getnframes() / clip.getframerate() * 1000 / ms
    except (wave.Error, EOFError, ZeroDivisionError):
        return None


def clean_transcript(text):
    """Normalize Whisper output and strip non-speech markers."""
    if not isinstance(text, str):
        return ''
    cleaned = _ARTIFACT_RE.sub(' ', text)
    cleaned = _CONTROL_RE.sub(' ', cleaned)
    return ' '.join(cleaned.split())


def sanitize_speak_text(text):
    """Validate and bound text sent to the local voice."""
    if not isinstance(text, str):
        raise ValueError('Speech text must be a string.')
    cleaned = ' '.join(_CONTROL_RE.sub(' ', text).split())
    if not cleaned:
        raise ValueError('Nothing to speak.')
    return cleaned[:MAX_SPEAK_CHARS]


def _pick_loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def whisper_command(server, weights, port, use_gpu):
    args = [
        str(server),
        '-m', str(weights),
        '--host', '127.0.0.1',
        '--port', str(port),
        '-t', '3',
        '-l', 'en',
        '--no-timestamps',
        '-nf',
        '--prompt', WHISPER_DOMAIN_PROMPT,
        '--carry-initial-prompt',
    ]
    if use_gpu:
        args.append('-fa')
    else:
        args.append('--no-gpu')
    return args


def voice_command(model, voices):
    worker = Path(__file__).with_name('voice_worker.py')
    return [sys.executable, '-I', str(worker), str(model), str(voices), TTS_VOICE]


class LocalVoice:
    def __init__(self, state, trace):
        self.trace = trace
        self.whisper_server = Path(os.getenv('GEM_WHISPER_SERVER', '/usr/local/bin/whisper-server')).resolve()
        self.whisper_weights = Path(os.getenv('GEM_WHISPER_MODEL', '/opt/llm/whisper-base.en-q5_1.bin')).resolve()
        root = Path(os.getenv('GEM_VOICE_ROOT', '/opt/llm/kokoro')).resolve()
        self.voice_files = root / 'kokoro-v1.0.int8.onnx', root / 'voices-v1.0.bin'
        self.client = None
        self.port = None
        self.use_gpu = False
        self.voice_proc = None
        self.stt_lock = asyncio.Lock()
        self.tts_lock = asyncio.Lock()
        disabled = os.getenv('GEM_LLM_MODEL') == '/nonexistent'
        self._stt_installed = (not disabled) and self.whisper_server.is_file() and self.whisper_weights.is_file()
        self._tts_installed = (not disabled) and all(f.is_file() for f in self.voice_files)
        self.state = state['voice'] = dict(
            stt_available=False,
            tts_available=False,
            stt_model=STT_MODEL_NAME,
            tts_voice=TTS_VOICE_NAME,
            stt_runtime='starting' if self._stt_installed else 'unavailable',
        )

    @property
    def stt_installed(self):
        return self._stt_installed

    async def supervise(self):
        tasks = []
        if self.stt_installed:
            tasks.append(asyncio.create_task(self._supervise_whisper()))
        if self._tts_installed:
            tasks.append(asyncio.create_task(self._supervise_voice()))
        if not tasks:
            return
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _supervise_whisper(self):
        while True:
            try:
                await self.serve_whisper()
            except (OSError, TimeoutError, aiohttp.ClientError):
                pass
            finally:
                self.client = None
                self.port = None
                self.state.update(stt_available=False, stt_runtime='restarting')
            await asyncio.sleep(5)

    async def _supervise_voice(self):
        while True:
            with suppress(OSError, TimeoutError):
                await self.serve_voice()
            await asyncio.sleep(2)

    async def serve_voice(self):
        with tempfile.TemporaryDirectory(prefix='gem-voice-', dir='/tmp') as home:
            proc = await asyncio.create_subprocess_exec(
                *voice_command(*self.voice_files),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env={'HOME': home, 'PATH': '/usr/local/bin:/usr/bin:/bin'},
                limit=MAX_TTS_WAV_BYTES * 4 // 3 + 16,
            )
            self.trace.pids['kokoro'] = proc.pid
            try:
                # The first clip also builds the graph and the phoneme tables.
                await self._synthesize(proc, 'Ready.', 30)
                self.voice_proc = proc
                self.state['tts_available'] = True
                await proc.wait()
            finally:
                self.voice_proc = None
                self.state['tts_available'] = False
                del self.trace.pids['kokoro']
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()

    @staticmethod
    async def _synthesize(proc, text, timeout):
        proc.stdin.write((json.dumps({'text': text})+'\n').encode())
        await proc.stdin.drain()
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), timeout)
            raw = base64.b64decode(line, validate=False)
        except ValueError as exc:  # over the size limit
            raise OSError('Unexpected voice output') from exc
        if not line.endswith(b'\n') or not 44 < len(raw) <= MAX_TTS_WAV_BYTES:
            raise OSError('Unexpected voice output')
        return raw

    async def serve_whisper(self):
        use_gpu = gpu_available()
        port = _pick_loopback_port()
        with tempfile.TemporaryDirectory(prefix='gem-whisper-', dir='/tmp') as home:
            args = whisper_command(self.whisper_server, self.whisper_weights, port, use_gpu)
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                env=server_env(home, use_gpu),
            )
            self.trace.pids['whisper'] = proc.pid
            try:
                base_url = f'http://127.0.0.1:{port}'
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as client:
                    async with asyncio.timeout(60):
                        while proc.returncode is None:
                            with suppress(aiohttp.ClientError, OSError):
                                async with client.get(base_url + '/health') as resp:
                                    if resp.status == 200:
                                        break
                            await asyncio.sleep(0.25)
                        else:
                            return
                    self.client = client
                    self.port = port
                    self.use_gpu = use_gpu
                    self.state.update(
                        stt_available=True,
                        stt_runtime='local GPU' if use_gpu else 'local CPU',
                    )
                    await proc.wait()
            finally:
                del self.trace.pids['whisper']
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 3)
                    except TimeoutError:
                        with suppress(ProcessLookupError):
                            proc.kill()
                        await proc.wait()

    async def transcribe(self, wav_b64):
        raw = validate_wav_b64(wav_b64)
        if not self.state['stt_available'] or self.client is None or self.port is None:
            raise ValueError('Local voice recognition is unavailable on this device.')
        async with self.stt_lock:
            self.trace.begin()
            with self.trace.stage('listen', STT_MODEL_NAME):
                return await self._transcribe(raw)

    async def _transcribe(self, raw):
        form = aiohttp.FormData()
        form.add_field('file', raw, filename='clip.wav', content_type='audio/wav')
        form.add_field('response_format', 'json')
        form.add_field('temperature', '0.0')
        start = time.monotonic()
        try:
            async with self.client.post(f'http://127.0.0.1:{self.port}/inference', data=form) as resp:
                resp.raise_for_status()
                payload = await resp.json()
        except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
            raise ValueError('Local voice transcription failed. Please try again.') from exc
        ms = round((time.monotonic() - start) * 1000, 1)
        text = clean_transcript(payload.get('text', ''))
        self.trace.record('whisper', ms, realtime_factor(raw, ms))
        if not text:
            raise ValueError('No speech detected. Try speaking closer to the mic.')
        return dict(text=text, ms=ms, runtime=self.state['stt_runtime'], model=STT_MODEL_NAME)

    async def speak(self, text):
        cleaned = sanitize_speak_text(text)
        async with self.tts_lock:
            if self.voice_proc is None:
                raise ValueError('Local voice synthesis is unavailable on this device.')
            with self.trace.stage('speak', TTS_VOICE_NAME):
                return await self._speak(cleaned, self.voice_proc)

    async def _speak(self, cleaned, proc):
        start = time.monotonic()
        raw = None
        try:
            raw = await self._synthesize(proc, cleaned, SPEAK_TIMEOUT)
        except (TimeoutError, OSError) as exc:
            raise ValueError('Local speech synthesis failed. Please retry.') from exc
        finally:
            if raw is None:  # A late clip would answer the next request. Start a new worker.
                self.voice_proc = None
                with suppress(ProcessLookupError):
                    proc.kill()
        ms = round((time.monotonic() - start) * 1000, 1)
        self.trace.record('kokoro', ms, realtime_factor(raw, ms))
        return dict(
            text=cleaned,
            wav=base64.b64encode(raw).decode('ascii'),
            ms=ms,
            voice=TTS_VOICE_NAME,
        )
