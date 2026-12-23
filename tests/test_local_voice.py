"""The voice process: replies match requests, and a bad one is replaced."""
import asyncio
import base64
from contextlib import suppress
import sys
import unittest
from unittest.mock import patch

from dora_arm import local_voice
from dora_arm.local_voice import LocalVoice
from dora_arm.runtime_stats import Trace

# Answers each request with a WAV that carries its text. 'slow' never answers, 'huge' is over the limit.
FAKE = """
import base64, json, sys, time
for line in sys.stdin:
    text = json.loads(line)['text']
    if text == 'slow': time.sleep(60)
    print(base64.b64encode(b'RIFF'+b'.'*60+text.encode()*(1_000_000 if text == 'huge' else 1)).decode(), flush=True)
"""


class VoiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        command = patch.object(local_voice, 'voice_command', lambda *files: [sys.executable, '-c', FAKE])
        command.start()
        self.addCleanup(command.stop)
        state = {}
        self.voice = LocalVoice(state, Trace(state))
        self.task = asyncio.create_task(self.voice._supervise_voice())
        await self.ready()

    async def asyncTearDown(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task

    async def ready(self):
        async with asyncio.timeout(15):
            while not self.voice.state['tts_available']:
                await asyncio.sleep(.02)

    async def say(self, text):
        return base64.b64decode((await self.voice.speak(text))['wav'])[64:].decode()

    async def test_each_reply_belongs_to_its_request(self):
        self.assertEqual(await asyncio.gather(self.say('one'), self.say('two')), ['one', 'two'])

    async def test_a_late_or_oversized_clip_never_answers_the_next_request(self):
        for bad in ('slow', 'huge'):
            with self.subTest(bad=bad), patch.object(local_voice, 'SPEAK_TIMEOUT', .5):
                with self.assertRaises(ValueError):
                    await self.say(bad)
                with self.assertRaises(ValueError):  # no worker until the supervisor starts one
                    await self.say('next')
            await asyncio.sleep(.1)
            await self.ready()
            self.assertEqual(await self.say('next'), 'next')

    async def test_a_cancelled_request_never_answers_the_next(self):
        request = asyncio.create_task(self.say('slow'))
        await asyncio.sleep(.1)
        request.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await request
        await asyncio.sleep(.1)
        await self.ready()
        self.assertEqual(await self.say('next'), 'next')


if __name__ == '__main__':
    unittest.main()
