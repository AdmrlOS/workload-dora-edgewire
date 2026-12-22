# GEM arm demo with Dora and EdgeWire

Give a simulated [GEM follower](https://joeclinton.me/gem/) a tray layout in plain English. Press Enter and watch the arm use two virtual cameras and a [PincOpen gripper](https://pollen-robotics.github.io/PincOpen/) to move and verify each cube. **All motion stays in the simulator.** The ARM64 image includes a local Qwen3 4B assistant, Whisper speech recognition and a Piper voice. Packing works offline without a cloud key.

## Run an order

Open the [staging dashboard](#open-the-staging-orin-nano-dashboard) or [run on your workstation](#run-directly-on-a-mac-or-linux-workstation). **Fulfilment** starts with two cubes each of red, blue, yellow and green. **Tray view** shows slots 1–4 from left to right.

1. Start with an empty tray. Type “Pack two red and one blue” and press **Enter** or click **Run**. The simulator checks the request and starts automatically. Leave the dashboard connected until the task starts.
2. Wait for **Order verified**. The arm checks the tray and remaining stock after each transfer.
3. Try “Swap slots 1 and 3”, then “Replace slot 2 with green”. Specify a slot when more than one cube matches a colour.

Enable **Preview first** before submitting to see the proposed slots and wait for **Execute plan**. Switching modes never starts a pending proposal. **Observe** reports inventory without moving the arm. **Empty tray** and **Undo** follow the selected mode. Undo can restore up to eight saved tray and stock layouts. “Put everything back” requests the starting layout. **Shuffle blocks** immediately resets the tray and randomises stock.

### Pause, recover and reconnect

- **Pause** finishes and verifies the current transfer, then releases control. Use **Continue** on the unchanged layout or plan a different task. **Stop** requests immediate cancellation. If a cube is still held, use **Shuffle blocks** before starting again.
- Under **Recovery test**, choose **Miss first grasp** or **Move first block** before execution. Watch the arm retreat, rescan and retry. Only unpacked stock can be nudged. A persistent miss or failed placement check stops the task.
- **Disconnect viewer** leaves an accepted task running on the Dora host. Choose **Reconnect** to see progress. Use **Take control** if the other viewer is idle. An unexecuted proposal expires after five minutes and requires the same operator session and layout. Plan again after reconnecting or changing the bench.

### Voice

Select **Mic** and speak. Recording ends about a second after you stop talking, and the command runs. “Shuffle the blocks” and “start over” restock the bench at any time.

### Fist bump

Say “fist bump” or “pound it”. The arm holds out its fist, bumps, and backs away with its fingers wiggling. It stays clear of the blocks.

### Chaos

Type or say “chaos” (or “go nuts”, “smash everything”). The simulated arm flails and shatters all eight blocks. **Stop** interrupts it. Say “clean up” or select **Shuffle blocks** to restock the bench. Only these exact phrases start it. The language model has no command for it, and **Preview first** still asks before anything breaks.

### Spoken replies

Enable **Speak replies** to hear an answer. Qwen words each reply from facts the planner has already checked. The [assistant](dora_arm/assistant.py) rejects a reply whose colours or counts do not match the tray, bench or plan, and falls back to fixed wording. Chaos always uses fixed lines. The reply shares the planner's cached prompt prefix, so it needs no second model or context. Motion starts without waiting for it. When the run ends, the arm announces the result that the cameras verified, or says that it had to stop. Only the viewer that started the run speaks.

### How planning works

The dashboard sends up to 512 characters to the simulator host. [Local rules](dora_arm/goals.py) handle familiar wording. For other phrasing, the [local language model](dora_arm/local_llm.py) can propose a restricted tray command. Select **Always use LLM** to try Qwen on familiar requests too. The [assistant](dora_arm/assistant.py) checks the result against the four slots, available colours and quantities. Exact rules can correct a conflicting model answer. For unfamiliar phrasing, **Preview first** lets you check for a valid but unintended interpretation. The gateway sends only the fresh proposal ID and recovery option for execution in the same live simulator session.

### Read the performance stats

The strip under the order field shows the latest request moving through each stage: **Listen** (Whisper), **Plan** (local rules or Qwen), **Reply** (Qwen), **Speak** (Piper), **Look** (block detector) and **Move** (inverse kinematics). A running stage pulses, and a failed one turns red. Look and Move add up over the order, so “3 in 120 ms” means three scans. Speaking overlaps with motion.

Open **Stats** for a table of every model: Whisper, Qwen, Piper, the block detector, ACT and X-VLA. It lists where each one runs, calls since startup, the last time, the median of the last 32 calls speed and memory. Memory is the resident size of the model's own process on Linux. Jetson GPU buffers are not part of it. ACT and X-VLA report their GPU peak instead. Speech speed is audio seconds per processing second. ACT and X-VLA run only from the ball demo and policy comparison.

To measure Qwen on a familiar request, enable **Always use LLM** and ask “What can you see?”. That checks inventory without moving the arm. Shuffling clears the last Qwen call but keeps the table.

- **Qwen** measures tokens per second between the first and last generated tokens. Very short replies give noisy results. A dash means the runtime did not supply enough data for a measurement.
- **Prompt speed** measures new input tokens per second and lists cached tokens separately. **Total time** includes the complete local model request. **Planning time** covers the latest plan, including validation.
- **Vision** measures detection on the latest camera pair. **Feedback** measures the arm feedback topic on the host. **GPU** shows sampled host utilisation, which can miss brief detection work.
- CPU use is expressed in busy cores. Memory includes cache charged to the workload. Both use Linux cgroup v2 counters when available.

### What moves the arm?

Fulfilment uses a programmed pick-and-place controller. The [detector](dora_arm/block_vision.py) locates cubes by colour and geometry in both virtual camera views. The [packing task](dora_arm/fulfilment.py) checks the detections against simulator inventory, chooses a sequence of transfers and calculates eight waypoints per transfer. Swaps can use a temporary stock site. [Inverse kinematics](dora_arm/model.py) converts each waypoint to joint targets. The 200 Hz servo moves the simulated arm, which flows through each waypoint and stops only for the cameras. Feedback confirms each grasp and placement, and the cameras rescan the tray.

Qwen sees the instruction and tray context. It cannot issue joint commands. The separate ACT and X-VLA experiments do not drive fulfilment.

**History** shows up to four recent exchanges, shared with other viewers of this simulator. History and undo snapshots live in memory and clear on shuffle, scene change or restart. Keep sensitive text out of shared requests.

**Ask Gemini** is optional in the local operator gateway. To enable it, set `GEM_GEMINI_API_KEY` in the gateway environment before `make run`. The packing dashboard sends your instruction to Google only when you click **Ask Gemini**. Camera frames, inventory and conversation history stay out of that request. Gemini only fills the input. Select **Run** to submit that wording locally, or enable **Preview first** to inspect the result.

## Open the staging Orin Nano dashboard

With the [operator client prerequisites](edgewire-client/README.md) installed, run `make run` from this repository. The default target is the [staging Orin Nano](https://staging.admrl.co/devices/d7e0210a-8629-4b54-b9b9-320e283aa6e4). Keep the terminal open and use the printed dashboard URL, normally [127.0.0.1:18150](http://127.0.0.1:18150/). Approve staging sign-in if prompted. To skip Foxglove Desktop, use `make run ARGS="-open-foxglove=false"`.

The gateway bundles the dashboard and 3D arm mesh. The language model runs on the simulator host. After a viewer update, stop the old gateway with Ctrl+C, run `make run` again and reload the page.

If the gateway reports `service_not_configured` with **409**, the device could not open the requested service. The signed-in dashboard retries automatically. Check the Orin’s workload health and recent logs in Admiral for startup failures or restarts. For **404**, check the selected device and service mapping. The dashboard uses `arm-realtime` (UDP 8081), the HTTP API uses `arm` (TCP 8080) and Foxglove uses `foxglove` (TCP 8765).

### Ball demo and policy comparison

Choose **Ball demo**, then **Random ball** or **Reset ball**. **Scripted demo** works locally. On a provisioned Jetson, choose **Run ACT pickup** and keep the viewer connected through the camera upload. **Stop pickup** interrupts a run. **Fulfilment** returns to the blocks.

**Test ACT** and **Test X-VLA** preview a three-block stacking prediction without motion. **Physical GEM** sends a manually confirmed camera pair and eight measured values to the verified Jetson for one read-only prediction. The [policy guide](docs/gem-policies.md) explains provisioning and how to reproduce the ball adapter with 640 paired observations using `--survey`.

### Previous SmolVLA baseline

The earlier [SmolVLA baseline](docs/smolvla.md) used the original bench geometry. Its results do not establish performance on the shorter stand. Use **Ball demo** and `make smolvla-shadow` after setup for a prediction without motion.

## Run directly on a Mac or Linux workstation

Set up a Python 3.13 environment once, then use `make simulate` for subsequent runs.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make simulate
```

Open the [GEM simulator](http://127.0.0.1:18088/) and optionally connect Foxglove to `ws://127.0.0.1:18768`. The native preview runs the same three-node dataflow locally. It binds HTTP, UDP (18089) and Foxglove to loopback and keeps recordings under `build/gem-preview/`. Stop with Ctrl+C.

The native preview can run standard commands with **Local rules** alone. To enable Qwen on a Mac or Linux workstation, point the launcher at a compatible `llama-server` executable with Unix socket support and the Q4_K_M GGUF file. Use absolute paths. The [Dockerfile](Dockerfile) pins the server source, model revision and checksums.

```sh
GEM_LLM_SERVER=/absolute/path/to/llama-server \
GEM_LLM_MODEL=/absolute/path/to/Qwen3-4B-Instruct-2507-Q4_K_M.gguf \
make simulate
```

## Two camera views

| View | Virtual image | Mount |
| --- | --- | --- |
| PincOpen wrist | 1280 × 720 | Moves with joint 7 and looks down between the fingers |
| Bench camera | 1920 × 1080 | Fixed stand facing the arm, stock and tray or ball pad |

Use the expand button on either view for a closer look. Escape restores the layout. For manual control, drag in the 3D workspace or virtual wrist view. Use W/A/S/D to move, Q/E to lower or raise, and F/R to grip or release. The bench view is observation only. The browser draws both views from feedback and hides them when it expires. The packing task renders its own camera pair on the Dora host, so it can keep scanning after the viewer disconnects.

### Connecting video later

Each panel can instead show an MJPEG stream. A camera service on the device must capture the physical camera and serve a multipart MJPEG response. Forward it separately with EdgeWire. With two local forwards running on ports 18082 and 18083, open the [dual-feed example](http://127.0.0.1:18088/?wrist=http://127.0.0.1:18082/stream.mjpg&head=http://127.0.0.1:18083/stream.mjpg). For the Go client, use the same query on the local dashboard URL it prints.

- Set only `wrist` or `head` to keep the other view virtual. Omit both to restore simulation.
- Use loopback HTTP or same-origin paths ending in `.mjpg` or `.mjpeg`. Keep credentials out of URLs.
- MJPEG labels show the decoded size. External streams run independently of replay. A failed connection stays unavailable. An open connection with frozen frames may still show the last image.
- Selecting a video source leaves motor control in simulation. This image has no camera capture service.

### Model and hardware boundary

[model.py](dora_arm/model.py) defines the [GEM joint origins and axes](https://joeclinton.me/gem/assets/urdf/GEM/urdf/GEM.urdf) in a bench frame with forward along +X. The dashboard and both virtual cameras draw the same reduced GEM assembly, including articulated PincOpen jaws. Foxglove keeps its lightweight schematic for telemetry. [Mesh sources and licence terms](www/gem-credits.txt) include noncommercial terms for the GEM structure. [The build script](scripts/build_gem_mesh.py) reproduces the asset and can check dimensions against the STL pack. The optional shoulder camera mount is omitted because this scene uses a separate bench post. The wrist lens and finger contact are approximate until calibrated.

The simulator uses a **315 mm post** with the same printed mounts and arm links. In the [reach sweep](scripts/gem_reach.py), shortening the post from 395 mm increased the sampled usable area from 743 to 1,225 cm². At Y = 100 mm, maximum forward reach rose from 225 to 328 mm. Run `python3.13 scripts/gem_reach.py 395 315` to compare the three tool heights. These simulated endpoint checks exclude path collisions, cables and loads.

See [policy runner](docs/policy.md) for paired virtual camera inference in shadow mode and [Jetson and cloud plan](docs/gem-inference.md) for the hardware adapter and performance tests.

The seven angles in radians are shoulder pitch, shoulder roll, upper arm twist, elbow, forearm twist, wrist pitch and wrist roll. The final value is the simulated PincOpen aperture in metres. Cartesian steering uses a neutral upper arm and forearm twist. The joint sliders expose all seven angles.

The camera entries in `GEOMETRY` contain estimated optical centres in metres, forward and up vectors, resolution and a nominal 102° horizontal field of view. Adjust them to match the built mounts. The bench camera is offset to keep the shoulder clear of the pickup area. The wrist offset is relative to joint 7.

[Manual motor control](#control-the-physical-motors) covers four motors and is separate from the simulator. The next hardware step is a calibrated driver for the whole arm in place of the simulator node. It needs encoder feedback, motor directions and offsets, a measured gripper conversion, independent travel and speed limits, and stop handling. Verify those on the assembled arm before enabling actuation. Keep simulated trajectories and recordings separate from physical commands. Legacy six-value recordings are incompatible with the GEM pose and are skipped.

## Control the physical motors

The dashboard's **Physical arm** panel moves four motors by hand, or lets them [follow the simulator](#follow-the-simulator). No camera is needed. The simulated GEM and these motors share no calibration.

| Bus | USB adapter | Motors |
| --- | --- | --- |
| CAN, 500 kbit/s | CANable 2 with SLCAN firmware `b158aa7` | SteadyWin GIM6010-8 (GDS68-DE), shoulder pitch |
| Feetech STS, 1,000,000 baud | Waveshare Bus Servo Adapter (A) | STS3095 ID 1 shoulder, STS3095 ID 2 forearm, STS3250 ID 3 forearm rotation |

It is off by default. To enable it on a device:

1. Create a token of at least 32 characters, for example with `openssl rand -hex 24`.
2. Upload it as a secret file at `/admrl/secrets/gem-arm-token`, then restart the workload. This also gives the service access to serial ports.
3. Plug in the USB adapters, now or later. The panel shows when each one is found. Many ESP32 boards use the same USB chip as the servo adapter, so keep them off this device. Motor power is separate: USB carries only data.
4. Support the arm, keep the power cutoff in reach, enter the token and connect one bus at a time. Connecting only reads.

The shoulder needs **Hold here** before it moves, and that pose becomes 0°. A servo switches torque on with its first move. Drag a handle or use the arrow keys. A click elsewhere on the track does nothing.

- A command that is not sent within 180 ms is dropped. A failed command is never repeated.
- One operator holds the motors at a time, for five seconds after their last command.
- **Disconnecting, closing the page or losing the link does not stop a move or release torque.** Use **Release torque** or cut the power.
- Joint readings stay out of the telemetry log and recordings.
- Servo IDs cannot be changed here. Assign them on the bench first.

`scripts/simulate.py` shows the same panel with simulated motors.

### Follow the simulator

Test real motors against the virtual bench before the arm is finished. The simulator keeps drawing its own cameras and blocks. Connected motors copy the simulated arm's motion, whether it comes from an order, a voice request or manual driving.

1. Leave the motors off the arm, or support the arm with nothing in reach.
2. Connect the servos. For the shoulder, connect CAN and choose **Hold here**.
3. Choose a travel limit, starting at ±5°, then **Follow the simulator**.

Motion is relative to where each motor was at that moment and never leaves the travel limit or the servo's own limits. Motors move at up to 30°/s, so they lag behind fast moves. This limits each motor only. It does not detect collisions between links or anything else in reach.

| Motor | Simulated joint |
| --- | --- |
| Shoulder pitch (CAN) | 1, shoulder pitch |
| Shoulder (ID 1) | 2, shoulder roll |
| Forearm (ID 2) | 4, elbow |
| Forearm rotation (ID 3) | 5, forearm twist |

The three servo rows are inferred from the bench names. Check each one, and use **Reverse a motor** if it turns the wrong way.

Following ends if a motor faults, the simulator's feedback stops or the dashboard disconnects. Motors then finish the last small move and hold, with torque on.

## Run the container locally

The [ARM64 build](Dockerfile) downloads and verifies Qwen3 4B Q4_K_M, Whisper base.en and the Piper voice. It builds `llama-server` and `whisper-server` from pinned source and includes everything in the image. The assistant runs on a provisioned Jetson GPU, or on CPU elsewhere, over a private Unix socket. The running container needs no model download for packing.

```sh
docker buildx build --platform linux/arm64 --load -t dora-arm:local .
docker run --rm --name dora-arm-local \
  -v dora-arm-data:/data \
  -p 127.0.0.1:18080:8080 -p 127.0.0.1:18081:8081/udp \
  -p 127.0.0.1:18765:8765 dora-arm:local
```

Open the [local dashboard](http://127.0.0.1:18080/). This preview uses a direct WebSocket and requires only the running container and a browser.

1. [Run a packing order](#run-an-order) or choose **Ball demo** and **Scripted demo**.
2. To save a take, select **Record**, drive the arm, and select **Stop**.
3. Select **Replay** to loop the measured motion, then **Stop** to return to live controls. In Foxglove, import the [arm layout](foxglove/arm-observability.json) to view `/arm/scene` and `/joint_states`.

In the container, the latest completed take is kept in `/data/dora-arm/take.jsonl`. A take ends at 60 seconds or 12,000 samples. The workload runs playback even after the initiating tab closes.

## Connect to an Admiral device

Deploy the GEM image and rebuild the operator client together. The dashboard identifies an older five-joint device as a legacy simulator. To use the CLI, sign in with the Admiral CLI and forward the arm and Foxglove services in two terminals. Set `DEVICE` to your device name or ID.

```sh
admrl edgewire forward "$DEVICE" arm 127.0.0.1:18080
admrl edgewire forward "$DEVICE" foxglove 127.0.0.1:18765
```

Open [the dashboard](http://127.0.0.1:18080/) and connect Foxglove Desktop to `ws://127.0.0.1:18765`. With these forwards the dashboard uses its WebSocket preview mode.

For WebTransport control over native EdgeWire datagrams, use the included [operator client](edgewire-client/README.md). It requires an EdgeWire SDK checkout from Admiral with its vendored dependencies, Go, Python 3, and a Chromium browser.

```sh
make run ADMRL_API=https://api.admrl.co ORG="$ADMRL_ORG" DEVICE="$DEVICE"
```

Keep the terminal open. The launcher opens the dashboard and Foxglove Desktop. See [local.mk.example](local.mk.example) for SDK paths and saved Foxglove layouts.

## How it works

[Dora](https://github.com/dora-rs/dora) starts three nodes declared in [dataflow.yml](dataflow.yml). The daemon ticks the controller every 5 ms. The dashboard reports the observed rate.

| Node | Responsibility |
| --- | --- |
| [EdgeWire bridge](dora_arm/bridge.py) | Validates time-limited commands, sends them into the graph, and publishes measurements to the dashboard and Foxglove. |
| [Controller](dora_arm/controller_node.py) | Uses the measured pose and operator target to compute bounded servo velocities. |
| [Simulator](dora_arm/simulator_node.py) | Advances the joints and active block or ball physics, then publishes measured state to the controller and bridge. |

The graph carries Arrow messages. The driver checks servo deadlines independently of the browser. Manual commands expire if the connection stalls. An accepted packing order has its own local control session. Record and replay use the driver's observations. The Go client routes browser WebTransport traffic over the native EdgeWire datagram service.

## Verify a local build

The Docker build runs the Python unit tests. To check the offline packing loop with the workstation environment, run `.venv/bin/python -m unittest discover -s tests -p 'test_fulfilment.py'`.

These container checks exercise the ball scene and replay through the viewer API. Use a disposable volume because the replay check replaces the saved take.

```sh
docker exec dora-arm-local python tests/exercise_pick_place.py
docker exec dora-arm-local python tests/exercise_record_replay.py
```

## Deploy on Admiral

The GitHub Actions workflow **Build and publish the ARM64 image** tests the graph and publishes a commit-tagged image to GHCR. You can also publish a local build to a registry the device can pull from. Set `IMAGE_REF` to its `registry/repository@sha256:…` reference and `REGISTRY_CREDENTIAL_ID` to the Admiral credential ID, if needed. The compatibility template below isolates devices and grants access to all attached secret files. Check device access before replacing a CUDA configuration. Offline fulfilment needs no secret files.

```sh
python3 scripts/configuration.py --compose --single-service-compat \
  --image "$IMAGE_REF" --registry-credential "$REGISTRY_CREDENTIAL_ID" > configuration.json
admrl apply --compose -f configuration.json --name 'Dora Arm - EdgeWire Replay' --dry-run
```

With the CLI signed in to the intended organisation, review the preview and save the configuration by repeating the command without `--dry-run`. Roll out the saved version to the demo device's fleet.

| EdgeWire service | Port | Purpose |
| --- | --- | --- |
| `arm-realtime` | UDP 8081 | Operator commands and measured feedback |
| `arm` | TCP 8080 | Dashboard, `/healthz`, `/api/state`, orders and policy requests at `/api/gem` |
| `foxglove` | TCP 8765 | Foxglove WebSocket stream |

Verify a deployment using a signed-in CLI and Python 3 with `aiohttp` installed. The script checks that HTTP and Foxglove show advancing feedback from the same Dora workload. It opens temporary EdgeWire forwards and sends no motion commands.

```sh
python3 scripts/check_edgewire.py --device "$DEVICE" --org "$ADMRL_ORG"
```
