# Run a policy against the GEM simulator

The policy runs beside the operator or on the Jetson. It reads the existing Dora WebSocket. The model receives observations and returns predictions. Only the local scheduler can send a motion request. The simulator controller, joint limits, single-operator lease and driver watchdog remain in the loop.

## First checks

Start `make simulate` in one terminal. From the repository root, use the same Python environment for the client.

```sh
.venv/bin/python scripts/policy_demo.py --seconds 5
.venv/bin/python scripts/policy_demo.py --seconds 5 --execute-sim
```

The first command runs a deterministic wrist-roll example in **shadow mode**. Expect predictions and usable action slots, with zero commands sent. The second explicitly requests **simulation control**. Close any controlling dashboard first. The client will refuse to take an existing lease. The example varies the wrist-roll target only and ignores language and pixels. It tests plumbing without model weights.

Use `--base http://127.0.0.1:8080` inside the workload or `--base http://127.0.0.1:18080` for a local container or forwarded `arm` service. The default is the native preview on port 18088. This client speaks the workload's `/ws` protocol. The browser WebTransport gateway has its own endpoint.

## Add vision and a model

The optional virtual frame producer runs on the host alongside the simulator or its local forward. With Node 20+ and Playwright Chromium, launch it in another terminal.

```sh
npm install --no-save --no-package-lock playwright
npx playwright install chromium
node scripts/camera_pair.cjs --base http://127.0.0.1:18088
```

The producer discards one warmup frame, then fetches one fresh state per request for both 320 × 180 JPEGs using the dashboard’s actual GEM geometry, virtual mounts and WebGL renderer in an offline page. It never claims control. It binds only to IPv4 loopback. Set `GEM_CHROMIUM_PATH` to select an existing Chromium executable or `GEM_SWIFTSHADER=1` for software rendering on a host without accelerated WebGL. Both the producer and the policy client must point at the same simulator. For a forwarded arm use `--base http://127.0.0.1:18080` on both commands.

Pass `--camera-pair http://127.0.0.1:18154/pair` when the paired frame producer is running. Without this option, `images` is empty. With it, missing or stale paired data stops the run. The local GET response must include `boot_id`, integer `tick`, integer Unix `captured_at_ms`, matching `positions` and two raw base64-encoded JPEG strings under `wrist` and `head`. Use one measured pose for both renders. Timestamp capture on the same host clock as the client. A future capture service can implement this interface with calibrated, synchronised images.

Choose **one** model interface.

- **Local Python** — use `--plugin my_model:predict`. Place the trusted Python module on the import path, load weights once and implement a synchronous `predict(observation: dict) -> dict`. The client runs it on a worker thread. Warm up before the first call. An independent worker process is preferable for blocking runtimes.
- **Jetson worker** — use `--endpoint http://127.0.0.1:9000/predict`. The client POSTs the same object as JSON over a persistent HTTP session. The worker owns image decoding, preprocessing, model state, de-normalisation and conversion to simulator units.
- **Remote worker** — use `--endpoint https://your-worker.example/predict --allow-cloud --token-env GEM_INFERENCE_TOKEN`. Supply a dedicated token in that environment variable if required. No token is read by default. Remote HTTP is refused and the HTTP adapter follows no redirects. Explicit remote inference sends the instruction, positions, boot/tick metadata and configured images even in shadow mode. It never includes the control challenge or Admiral credentials. A trusted Python plug-in runs with the caller's own permissions.

Example with a local HTTP worker and paired images:

```sh
.venv/bin/python scripts/policy_demo.py \
  --base http://127.0.0.1:18088 --camera-pair http://127.0.0.1:18154/pair \
  --endpoint http://127.0.0.1:9000/predict --instruction 'Pick up the orange ball' \
  --infer-hz 10 --action-hz 20 --seconds 30
```

### Request and response

An example request without camera input follows. The camera option changes `images` to an object with `wrist` and `head` base64 JPEG strings.

```json
{
  "version": "gem-policy/v1",
  "instruction": "Roll the wrist gently",
  "boot_id": "example",
  "tick": 842,
  "captured_at_ms": 1800000000000,
  "joint_names": ["shoulder_pitch", "shoulder_roll", "upper_arm_roll", "elbow_pitch", "forearm_roll", "wrist_pitch", "wrist_roll", "gripper"],
  "positions": [1.066, 0.27, 0, 1.446, 0, 0.504, -0.161, 0.06],
  "images": {},
  "action_hz": 20,
  "max_actions": 8
}
```

Return HTTP 200 JSON or the equivalent Python dictionary. Echo the request identity and action rate. Each step is an **absolute** target in the same order, with seven angles in radians followed by the PincOpen gap in metres. Map the checkpoint's output by joint name and convert units before responding.

```json
{
  "boot_id": "example",
  "tick": 842,
  "action_hz": 20,
  "actions": [
    [1.066, 0.27, 0, 1.446, 0, 0.504, -0.15, 0.06],
    [1.066, 0.27, 0, 1.446, 0, 0.504, -0.14, 0.06]
  ]
}
```

### Timing and failure behaviour

- One inference runs at a time. Each request samples the latest pose or camera pair. A newer valid plan replaces the previous plan. No inference backlog accumulates.
- Slot `i` starts at capture time plus `i / action_hz` seconds. At 20 Hz an 80 ms response begins in slot 1. Expired slots are skipped. If the whole plan is stale, the client drops it. Plan for enough slots to cover inference, network and replanning delays within the 400 ms horizon. A two-slot example lasts only 100 ms.
- The scheduler runs independently of prediction and holds on plan exhaustion. It accepts 10–50 action Hz and 1 to the action rate for inference Hz. Inference has a one-second timeout. A failed or invalid reply, workspace limit, stop, replay, lost lease, boot change or 250 ms telemetry outage ends execution and releases the lease. This client cannot reset a stop or enable a physical arm.
- Compare `observation_to_reply_p50_ms`, `observation_to_reply_p95_ms`, `stale`, `slots`, `holds` and `paired` across the same task and network. After two usable replies, `min_refill_margin_ms` gives the smallest time remaining in the previous plan when its replacement arrived. A negative value identifies a gap in prediction coverage. These are local scheduling and inference measurements. `sent` counts target messages, including disabled holds. Use measured Dora feedback or Foxglove to assess task success. Keep physical motor calibration, safety interlocks and hardware authorization separate.
