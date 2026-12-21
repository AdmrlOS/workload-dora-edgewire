"""On-device speech-to-text (Whisper CUDA/CPU) and persistent neural text-to-speech (Piper)."""
import asyncio
import base64
from contextlib import suppress
from io import BytesIO
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import time
import wave

import aiohttp

from .local_llm import gpu_available, server_env

MAX_WAV_BYTES = 512 * 1024
MAX_WAV_B64 = 720 * 1024
MAX_TTS_WAV_BYTES = 720 * 1024
MAX_SPEAK_CHARS = 200
STT_MODEL_NAME = 'Whisper base.en'
TTS_VOICE_NAME = 'Piper lessac'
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
    """Validate and bound text sent to local Piper TTS."""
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


def piper_command(binary, model):
    return [str(binary), '--model', str(model), '--json-input']


class LocalVoice:
    def __init__(self, state, trace):
        self.trace = trace
        self.whisper_server = Path(os.getenv('GEM_WHISPER_SERVER', '/usr/local/bin/whisper-server')).resolve()
        self.whisper_weights = Path(os.getenv('GEM_WHISPER_MODEL', '/opt/llm/whisper-base.en-q5_1.bin')).resolve()
        self.piper_bin = Path(os.getenv('GEM_PIPER_BIN', '/usr/local/bin/piper')).resolve()
        self.piper_model = Path(os.getenv('GEM_PIPER_MODEL', '/opt/llm/piper/en_US-lessac-medium.onnx')).resolve()
        self.client = None
        self.port = None
        self.use_gpu = False
        self.piper_proc = None
        self.piper_dir = None
        self.tts_seq = 0
        self.stt_lock = asyncio.Lock()
        self.tts_lock = asyncio.Lock()
        disabled = os.getenv('GEM_LLM_MODEL') == '/nonexistent'
        self._stt_installed = (not disabled) and self.whisper_server.is_file() and self.whisper_weights.is_file()
        self._tts_installed = (not disabled) and self.piper_bin.is_file() and self.piper_model.is_file()
        self.state = state['voice'] = dict(
            stt_available=False,
            tts_available=self._tts_installed,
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
            tasks.append(asyncio.create_task(self._supervise_piper()))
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

    async def _supervise_piper(self):
        while True:
            try:
                await self.serve_piper()
            except (OSError, TimeoutError):
                pass
            finally:
                del self.trace.pids['piper']
                self.piper_proc = None
                self.piper_dir = None
            await asyncio.sleep(2)

    async def serve_piper(self):
        piper_lib = str(self.piper_bin.resolve().parent)
        with tempfile.TemporaryDirectory(prefix='gem-piper-', dir='/tmp') as workdir:
            env = {
                'HOME': workdir,
                'PATH': '/usr/local/bin:/usr/bin:/bin',
                'LD_LIBRARY_PATH': piper_lib,
            }
            proc = await asyncio.create_subprocess_exec(
                *piper_command(self.piper_bin, self.piper_model),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
            self.trace.pids['piper'] = proc.pid
            try:
                # Warm up the ONNX graph and espeak tables once so live replies are instant.
                warm_wav = Path(workdir) / 'warmup.wav'
                req = json.dumps({'text': 'Ready.', 'output_file': str(warm_wav)}) + '\n'
                proc.stdin.write(req.encode('utf-8'))
                await proc.stdin.drain()
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=15)
                with suppress(OSError):
                    warm_wav.unlink()
                if not line or proc.returncode is not None:
                    return
                self.piper_proc = proc
                self.piper_dir = Path(workdir)
                await proc.wait()
            finally:
                self.piper_proc = None
                self.piper_dir = None
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 2)
                    except TimeoutError:
                        with suppress(ProcessLookupError):
                            proc.kill()
                        await proc.wait()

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
        if not self._tts_installed:
            raise ValueError('Local voice synthesis is unavailable on this device.')
        async with self.tts_lock:
            with self.trace.stage('speak', TTS_VOICE_NAME):
                return await self._speak(cleaned)

    async def _speak(self, cleaned):
        start = time.monotonic()
        proc = self.piper_proc
        workdir = self.piper_dir
        if proc is not None and proc.returncode is None and workdir is not None:
            self.tts_seq += 1
            out_path = workdir / f'tts-{self.tts_seq}.wav'
            try:
                req = json.dumps({'text': cleaned, 'output_file': str(out_path)}) + '\n'
                proc.stdin.write(req.encode('utf-8'))
                await proc.stdin.drain()
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=10)
                if not line or line.decode('utf-8', errors='replace').strip() != str(out_path):
                    raise OSError('Piper worker returned unexpected output')
                raw = out_path.read_bytes()
            except (TimeoutError, OSError) as exc:
                with suppress(ProcessLookupError):
                    proc.kill()
                self.piper_proc = None
                raise ValueError('Local speech synthesis failed. Please retry.') from exc
            finally:
                with suppress(OSError):
                    out_path.unlink()
        else:
            raw = await self._speak_oneshot(cleaned)
        if len(raw) < 44 or len(raw) > MAX_TTS_WAV_BYTES:
            raise ValueError('Local speech synthesis failed.')
        ms = round((time.monotonic() - start) * 1000, 1)
        self.trace.record('piper', ms, realtime_factor(raw, ms))
        return dict(
            text=cleaned,
            wav=base64.b64encode(raw).decode('ascii'),
            ms=ms,
            voice=TTS_VOICE_NAME,
        )

    async def _speak_oneshot(self, cleaned):
        piper_lib = str(self.piper_bin.resolve().parent)
        env = {
            'HOME': '/tmp',
            'PATH': '/usr/local/bin:/usr/bin:/bin',
            'LD_LIBRARY_PATH': piper_lib,
        }
        proc = await asyncio.create_subprocess_exec(
            str(self.piper_bin),
            '--model', str(self.piper_model),
            '--output_file', '-',
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        try:
            stdout, _ = await asyncio.wait_for(
                proc.communicate((cleaned + '\n').encode('utf-8')),
                timeout=10,
            )
        except TimeoutError as exc:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise ValueError('Local speech synthesis timed out.') from exc
        if proc.returncode != 0:
            raise ValueError('Local speech synthesis failed.')
        return stdout
