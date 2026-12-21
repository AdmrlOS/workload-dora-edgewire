#!/usr/bin/env python3
"""Run a policy against the GEM simulator. Defaults to local, read-only inference."""
import argparse
import asyncio
import importlib
import json
import os
from pathlib import Path
import sys

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dora_arm.policy import HttpPolicy, demo_policy, run_policy


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://127.0.0.1:18088', help='Loopback Dora server or arm forward')
    parser.add_argument('--instruction', default='Roll the wrist gently')
    parser.add_argument('--camera-pair', help='Loopback URL returning synchronised head and wrist JPEGs')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--action-hz', type=int, default=20)
    parser.add_argument('--infer-hz', type=int, default=10)
    parser.add_argument('--execute-sim', action='store_true', help='Request exclusive control of the simulated GEM')
    model = parser.add_mutually_exclusive_group()
    model.add_argument('--plugin', help='Trusted local Python module:function, called on a worker thread')
    model.add_argument('--endpoint', help='JSON prediction endpoint, loopback HTTP or opt-in cloud HTTPS')
    parser.add_argument('--allow-cloud', action='store_true', help='Allow transmitting observations to a remote HTTPS endpoint')
    parser.add_argument('--token-env', help='Read the inference bearer token from this environment variable')
    args = vars(parser.parse_args())
    plugin, endpoint = args.pop('plugin'), args.pop('endpoint')
    allow_cloud, token_env = args.pop('allow_cloud'), args.pop('token_env')
    if (allow_cloud or token_env) and not endpoint:
        parser.error('--allow-cloud and --token-env require --endpoint')
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
        if endpoint:
            policy = HttpPolicy(client, endpoint, allow_cloud=allow_cloud,
                                token=os.environ[token_env] if token_env else None)
        else:
            predict = demo_policy
            if plugin:
                module, name = plugin.split(':', 1)
                predict = getattr(importlib.import_module(module), name)

            async def policy(observation):
                return await asyncio.to_thread(predict, observation)

        print(json.dumps(await run_policy(client, policy, **args), indent=2))


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (ValueError, KeyError, RuntimeError, OSError, aiohttp.ClientError) as exc:
        sys.exit('Policy stopped: ' + (str(exc) or type(exc).__name__))
