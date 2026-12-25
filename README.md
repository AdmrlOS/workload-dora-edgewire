# GEM arm demo with Dora and EdgeWire

Use the [GEM follower](https://joeclinton.me/gem/) and [PincOpen gripper](https://pollen-robotics.github.io/PincOpen/) over EdgeWire. The staging Orin opens directly into physical control. Drag either USB view or the measured 3D arm to steer the physical arm. The model follows encoder feedback. A separate offline simulator supports the packing and ball examples.

## Teleoperate the Orin

1. Have an operator at the bench check the arm, cabling, clearance and power cutoff. Open the [staging dashboard](#open-the-staging-orin-nano-dashboard). On the configured Orin, your signed-in Admiral session gives access without a second motor password. Only one viewer can drive at a time.
2. Check the USB scene and PincOpen wrist views. Opening the app sends no motor commands. The first deliberate camera drag or held movement control engages at the measured position. The 3D view waits for all seven encoder angles and the jaw gap, then hides again whenever feedback expires.
3. In the 3D view, drag the gripper to steer in the screen plane or drag a joint along the indicated axis to rotate it. A click or a drag starting on the background does nothing. Drag either live USB view to steer the gripper in that camera's plane. Check directions in **Fine** sensitivity with an observer before a demo. The controller estimates camera mounting angles and takes short steps from the measured pose. It cannot detect obstacles or infer depth from an image.
4. Hold **− / +** for a single joint or the gripper. W/A/S/D steer, Q/E lower or raise, F/R close or open. Release to brake and hold. **Stop & hold** or Escape interrupts physical motion with torque on. The [power controls](#stop-park-or-release-torque) let the operator park or release torque separately.
5. With the arm holding still, open **VLA preview** to review one real USB pair and the measured pose. Confirm to run ACT or X-VLA on the Jetson. The prediction stays separate from the arm projection and cannot issue motor commands.

**Normal** follows the pace of your drag. The viewer samples the latest pointer position at 50 Hz and limits the requested lead over the measured position to 5° for a joint or 35 mm for the tool. If **Tracking limit** appears, slow your drag. The viewer discards excess distance so you can reverse without dragging back across the screen. **Fine** halves the pixel sensitivity and limits the lead to 1° or 13 mm. Both settings keep the same gripper opening and closing speeds as before.

The 100 Hz motor loop blends each new manual target over 160 ms. Repeated packets do not restart the blend. A single-axis jog preserves the holding commands for the other motors. Release, Stop and loss of control discard pending motion and start braking. Allow more room for braking at higher speeds. Manual targets expire within 250 ms without new commands. Losing focus, ownership, a required camera or fresh feedback ends the gesture. Reloading never resumes it. The managed controller rejects simulator targets, mirroring, task execution and replay. Refresh the dashboard after a client upgrade. Policy files stay on the persistent volume. The managed workload skips the simulator's Qwen, Whisper and Kokoro services to leave RAM for control and vision.

**Motor controller idle** is expected before the first gesture. The Orin sends motor status and encoder readings in one datagram, separately from the larger dashboard snapshot. If **Waiting for encoders** appears, the last measured pose has expired. Check the arm locally before resuming. A fresh position can still be displayed while the control session reconnects. Always check the control status before moving.

## Run an order offline

Run `make simulate` on [your workstation](#run-directly-on-a-mac-or-linux-workstation). **Fulfilment** starts with two cubes each of red, blue, yellow and green. **Tray view** shows slots 1–4 from left to right.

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

The strip under the order field shows the latest request moving through each stage: **Listen** (Whisper), **Plan** (local rules or Qwen), **Reply** (Qwen), **Speak** (Kokoro), **Look** (block detector) and **Move** (inverse kinematics). A running stage pulses, and a failed one turns red. Look and Move add up over the order, so “3 in 120 ms” means three scans. Speaking overlaps with motion.

Open **Stats** for a table of every model: Whisper, Qwen, Kokoro, the block detector, ACT and X-VLA. It lists where each one runs, calls since startup, the last time, the median of the last 32 calls speed and memory. Memory is the resident size of the model's own process on Linux. Jetson GPU buffers are not part of it. ACT and X-VLA report their GPU peak instead. Speech speed is audio seconds per processing second. ACT and X-VLA run only from the ball demo and policy comparison.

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

### Ball demo and policy comparison in simulation

On a separate simulator choose **Ball demo**, then **Random ball** or **Reset ball**. **Scripted demo** works locally. On a provisioned Jetson, choose **Run ACT pickup** and keep the viewer connected through the camera upload. **Stop pickup** interrupts a run. **Fulfilment** returns to the blocks.

A simulator with two virtual cameras offers **Test ACT** and **Test X-VLA**. On the physical Orin, choose **VLA preview → Preview real pair**. Check the measured pose, gripper calibration and both crops. Confirm to send one sample for a read-only prediction on the verified Jetson. The [policy guide](docs/gem-policies.md) covers provisioning and the ACT ball adapter.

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

On the staging Orin, **PincOpen wrist** uses the USB DECXIN1 module and **Scene camera** uses the EMEET SmartCam C950. Each camera has its own on-demand V4L2 MJPEG capture and a dedicated reliable connection to the existing EdgeWire `arm` service. Two local viewers signed into the same gateway share each camera connection. Expired images disappear while the viewer retries. Manual control requires the live scene feed. A wrist drag also requires the live wrist feed.

Automatic discovery uses unique `/dev/v4l/by-id/*-video-index0` links for the C950 and DECXIN1 or OV5693. Set `GEM_SCENE_CAMERA` and `GEM_WRIST_CAMERA` independently to `auto`, `off` or a stable capture path. They must resolve to different devices. Check device mappings and the video group if no images appear. Capture expects 64-bit Linux and single-plane MJPEG.

The simulator supplies both virtual cameras on a workstation. The managed console always selects the device USB feeds, including when opened from an old `?scene=virtual` bookmark.

| View | Virtual image | Mount |
| --- | --- | --- |
| PincOpen wrist | 1280 × 720 | Moves with joint 7 and looks down between the fingers |
| Bench camera | 1920 × 1080 | Fixed stand facing the arm, stock and tray or ball pad |

Use the expand button on either view for a closer look. Escape restores the layout and requests a physical stop when the console is present. For simulator-only steering drag the model or virtual wrist. The virtual bench is for observation. The host renders its own pair for packing and can continue scanning when the viewer disconnects.

### Optional external streams in the simulator

Outside managed mode each panel can show an MJPEG stream. Explicit `head` and `wrist` parameters take priority for their respective panels. Forward other camera services separately with EdgeWire. With two local forwards running on ports 18082 and 18083, open the [dual-feed example](http://127.0.0.1:18088/?wrist=http://127.0.0.1:18082/stream.mjpg&head=http://127.0.0.1:18083/stream.mjpg). For the Go client, use the same query on the local dashboard URL it prints.

- Use `?scene=virtual` with a wrist URL to leave the bench virtual.
- Use loopback HTTP or same-origin paths ending in `.mjpg` or `.mjpeg`. Keep credentials out of URLs.
- MJPEG labels show the decoded size. External streams run independently of replay. A failed connection stays unavailable. An open connection with frozen frames may still show the last image.
- Only the built-in live scene feed enables the physical motion controls. External streams are for observation.

### Model and hardware boundary

[model.py](dora_arm/model.py) defines the [GEM joint origins and axes](https://joeclinton.me/gem/assets/urdf/GEM/urdf/GEM.urdf) in a bench frame with forward along +X. The dashboard and both virtual cameras draw the same reduced GEM assembly, including articulated PincOpen jaws. Foxglove keeps its lightweight schematic for telemetry. [Mesh sources and licence terms](www/gem-credits.txt) include noncommercial terms for the GEM structure. [The build script](scripts/build_gem_mesh.py) reproduces the asset and can check dimensions against the STL pack. The optional shoulder camera mount is omitted because this scene uses a separate bench post. The wrist lens and finger contact are approximate until calibrated.

The simulator uses a **315 mm post** with the same printed mounts and arm links. In the [reach sweep](scripts/gem_reach.py), shortening the post from 395 mm increased the sampled usable area from 743 to 1,225 cm². At Y = 100 mm, maximum forward reach rose from 225 to 328 mm. Run `python3.13 scripts/gem_reach.py 395 315` to compare the three tool heights. These simulated endpoint checks exclude path collisions, cables and loads.

See [policy runner](docs/policy.md) for paired virtual camera inference in shadow mode and [Jetson and cloud plan](docs/gem-inference.md) for the hardware adapter and performance tests.

The seven angles in radians are shoulder pitch, shoulder roll, upper arm twist, elbow, forearm twist, wrist pitch and wrist roll. The final value is the simulated PincOpen aperture in metres. Cartesian steering uses a neutral upper arm and forearm twist. The joint sliders expose all seven angles.

The camera entries in `GEOMETRY` contain estimated optical centres in metres, forward and up vectors, resolution and a nominal 102° horizontal field of view. Adjust them to match the built mounts. The bench camera is offset to keep the shoulder clear of the pickup area. The wrist offset is relative to joint 7.

The measured Orin uses the [physical joint map](#physical-joint-map). In manual mode, a damped least-squares step converts drag displacement into joint targets from measured pose, including the current wrist rotation. The device separately enforces travel and modelled clearance. The managed arm rejects simulator replay at all times. Legacy six-value recordings are incompatible with the GEM pose and are skipped.

## Control the physical motors

The measured arm has **Park**, **Release torque** and **Stop & hold** in the toolbar. Standalone installations retain the password and diagnostic motor controls described below.

| Bus | USB adapter | Motors |
| --- | --- | --- |
| CAN, 500 kbit/s | CANable 2 with SLCAN firmware `b158aa7` | SteadyWin GIM6010-8 (GDS68-DE), shoulder pitch |
| Feetech STS, 1,000,000 baud | Waveshare Bus Servo Adapter (A) | STS3095 ID 1 shoulder and ID 2 elbow, STS3250 ID 3 arm twist, STS3215 IDs 4–6 forearm and wrist, ID 7 gripper |

Motor control is off by default. On the specific measured Orin keep `GEM_ARM_ADMIRAL=1` and `GEM_ARM_RECORDED=orin-hanging-v1`. The automatic console needs matching gateway and device code. Using an individual bus slider under **Motor setup** still needs two taught marks per joint.

**Admiral deployments.** Set `GEM_ARM_ADMIRAL=1` only on a private, single-service bridge with unpublished ports and Admiral forwarding to workload loopback. This enables serial access and delegates motor access to operators permitted to use both the `arm` and `arm-realtime` services. The workload relies on the isolated network namespace as its trust boundary. Do not enable this mode on host networking or shared namespaces. Processes with access to both internal loopback sockets share that trust. A dashboard opened through the Admiral HTTP proxy works too: the proxy signs visitors in, and its live WebSocket session stands in for the realtime peer. **Keep proxies to this device private.** The workload cannot tell a public proxy from a private one, so anyone with a public link could move the arm.

The managed gateway obtains the device grants and verifies the device identity. Each motor request must match a live session, and for the gateway its client. A bus operation also requires that session's current challenge. Reconnecting invalidates pending gestures and starts a new session. The existing device-side diagnostic secret, when configured, remains usable by authorized tools. No such secret is needed by the signed-in viewer.

**Standalone deployments.** To enable the existing password mode without Admiral session access:

1. Create a token of at least 32 characters, for example with `openssl rand -hex 24`.
2. Upload it as a secret file at `/admrl/secrets/gem-arm-token`, then restart the workload. This also gives the service access to serial ports.
3. Plug in the USB adapters, now or later. The panel shows when each one is found. Many ESP32 boards use the same USB chip as the servo adapter, so keep them off this device. Motor power is separate: USB carries only data.
4. Support the arm, keep the power cutoff in reach, enter the token and connect one bus at a time. Connecting only reads.

### Diagnose a zero J1 reading after power-up

The GDS68 can keep sending valid idle heartbeats and report exactly zero position and velocity in every CAN estimate (0x029) even when the shoulder rotates. Treat that reading as unknown. The worker drops taught J1 limits and blocks teaching and Hold. Reconnecting the adapter does not restore the drive's reference.

When the single CAN node is ID 1 and idle, **Read J1 counts** requests the separate encoder counters with a standard remote frame (0x02A). This is an explicit diagnostic on the physical bus. It sends no position, mode or calibration commands. The display and recording keep the signed multi-turn count and single-turn count separate from the broadcast turns. Counts are in ticks. The recorded zero remains the broadcast value. No tick value is used to hold the arm or set a travel limit.

Disconnect CAN to stop reading. The reader also stops if the drive leaves idle, a nonzero estimate returns, a fault appears, the first or two consecutive replies time out, or telemetry is interrupted. In an established stream one missed reply clears the displayed counts. A fresh idle heartbeat and zero estimate must both arrive before the next read. Check the drive's own firmware, counts per rotor turn and reference before using a count to interpret a pose. See the [SteadyWin GIM6010-8 manual, CAN Simple messages](https://14180476.s21i.faiusr.com/61/ABUIABA9GAAgzpi6wQYoh9D9CQ.pdf#page=48).

### Live arm and encoder capture

The managed console displays the full measured pose. The four-joint encoder preview and range capture below are standalone diagnostic tools. If CAN is idle with a zero estimate and direct counts have stopped, choose **Read J1 counts**.

- The hanging pose is displayed as four relative zeros. The initial map comes from a single manual sweep on the staging arm. In J1–J4 order the references are 1136, 2190, 3921 and 3101 ticks. The visual model adds approximate joint angles of 180°, 180°, 90° and 0° to align the printed housings. **Set rest here** redefines the reference on all joints.
- J1 uses 16,384 ticks per motor revolution and 8 motor turns per output turn. Positive J1 counts appeared clockwise in the recorded camera view. The STS servos use 4096 ticks per turn. Between reports the viewer chooses the shorter rotation across zero. On initial connection it chooses the turn closest to the preview range midpoint. Counts after a gap do not establish the number of whole rotations.
- **Capture ranges** starts a new in-memory recording of the available encoders. Move by hand, then **Finish capture** updates axes that moved at least 1°. **Save CSV** exports the latest capture including device feedback times, raw readings and relative angles. Save before reloading or starting again. Missing readings are blank. Keep the tab visible. A feedback gap ends capture.
- Edit **Min °**, **Max °** or **Reverse** to tune the preview. A drag on the model or a slider previews the corresponding encoder value. **Back to live** resumes mirroring. The map is stored per browser, device and workload boot. **Reset map** restores the measured example. After a power cycle check the reference and use **Set rest here** in the hanging pose.
- These are observed ranges for visual comparison. They never drive a motor or change taught travel. The powered controls below have their own settings.

### Stop, park or release torque

| Teleoperate action | What happens |
| --- | --- |
| **Stop & hold** / Esc | Brakes manual motion or a park in progress. Torque stays on. |
| **Park** | After confirmation the device reads the current pose, closes the jaws, folds the arm and releases torque except at the elbow. This is a moving procedure. Check the whole path, remove any load and keep the cutoff in reach. |
| **Release torque** | After physical support and empty jaws are confirmed, the device requests torque off on all seven STS servos, including the elbow and gripper, and idle on the shoulder. It works from a stationary hold, after parking or before a first drag. It does not move to a preset pose or cut electrical power. |
| **Return to controls** | Acknowledges the release in this session without energising a motor. A fresh drag, held movement control or separately confirmed motion is required to engage again. |

Keep the entire arm supported throughout release and afterwards. A folded elbow can unfold. **Torque off** reports successful readback from all seven servos and fresh shoulder idle heartbeats at the time of release. **Check torque** indicates that the device could not confirm every motor. Keep the mechanism supported and have the local operator inspect it. The release interlock survives a viewer reload during the same workload boot. After a workload restart, check the physical condition again. An idle worker alone tells you nothing about torque.

The straight-down reference used during calibration is not an automatic parking target. On this bench the all-zero joint pose intersects the modelled table. Do not command that pose as a substitute for Park.

### Physical joint map

The measured arm uses `GEM_ARM_RECORDED=orin-hanging-v1`. This profile supplies the kinematics and travel checks for physical manual control and Park. Simulator mirroring is disabled. The historical tracking measurements below describe the source of the speed and clearance limits.

| Joint | Motor | Zero | Simulated range used |
|---|---|---|---|
| J1 shoulder pitch | CAN node 1 | −0.623 rotor turns | −5° to 150° |
| J2 shoulder roll | STS ID 1 | 1034 ticks | −90° to 27° |
| J3 arm twist | STS ID 3 | 2048 ticks | −90° to 90° |
| J4 elbow | STS ID 2 | 2048 ticks | −85° to 115° |
| J5 forearm twist | STS ID 4 | 2048 ticks | −90° to 90° |
| J6 wrist pitch | STS ID 5 | 2048 ticks | −50° to 75° |
| J7 wrist roll | STS ID 6 | 2048 ticks | −60° to 60° |
| PincOpen gripper | STS ID 7 | 4080 ticks, closed | 0 to 60 mm |

The zeros hold only with the position offsets saved in the servos (`OFFSET`). The controller refuses to start if one has changed. J6 binds near −58°. Near −70°, J7 pinched its own cable against the hand bracket.

The gripper motor turns a crank, so its angle is not proportional to the opening: the first 5 mm take 14° of the motor and the last 5 mm take 8°. `to_jaws` computes it from the dimensions in the PincOpen CAD files. Photographs from the gripper camera agree with it within 2.5 mm. The jaws move with 70% of their torque. When they stop short of their goal they are holding something, and squeeze it with 30%. That never ends the session. A full opening takes about a second, so the simulated jaws slow to 60 mm/s while mirroring. They have not yet gripped a block.

[`body.py`](dora_arm/body.py) holds this map, the limits and a capsule model of the links. [`mirror.py`](dora_arm/mirror.py) runs both buses in one 100 Hz loop. Every step keeps 12 mm between the links and the post, foot, motor housing, clamp, table and each other, including the distance needed to brake. The model does not know about cables, or about anything else placed near the arm.

- While mirroring, the simulated arm keeps to a pace the printed arm can take (`BENCH_PACE`), because at about twice the speed the frame bounced and the arm came apart on 24 December 2026. At the present pace, with the gripper, a three-block order took 24 s and tracked within 0.3–1.0° RMS per joint, 2.9° at worst, with the arm servos peaking at 30% load. The faster runs before that: on 23 December a pick-and-place path tracked within 0.7–2.2° RMS per joint, 5.3° at worst, with a peak servo load of 80%. With the wrist fitted, on 24 December, two orders tracked within 0.5–3.2° RMS, 10.7° at worst, with the elbow peaking at 84%. Both runs were without the gripper. With it, and slowed slightly, two orders and a fist bump tracked within 0.4–2.8° RMS on 24 December, with J3 peaking at 70%. J1 was up to 11° from the simulator where the clearance check held the arm off the clamp. Without the pacing the elbow saturated and fell 30° behind.
- The session ends, with the arm holding, if a joint stays 14° from its command (10° at the wrist), a servo stays above 85% load (45% at the wrist, which gets half its torque), or a servo reports a fault, 60 °C or less than 6 V three times in a row.
- After a power cycle the shoulder drive reports exactly zero until its control loop has closed once. The worker closes it briefly on the present position to obtain the reading. One encoder turn is 45° at the joint, so start with the arm hanging straight down after a power cycle. Its parking pose will not do: unfold the elbow by hand first.

### Teach travel on the supported arm

**Keep motor commands locked until a person at the bench can verify the entire working range.** The arm can hit the support post. A camera image and a pair of joint limits cannot certify clearance, especially when several joints move together. Use appropriate physical safeguards and independent power isolation. Do not force a joint or use the post as a stop.

1. Check the motor identity and the mapping below. If a joint is uncertain or cannot be positioned by hand safely, leave it locked. Support the mechanism before releasing any torque. A joint can drop immediately.
2. With torque off and the joint stationary, choose **Mark negative** at a conservative endpoint toward the lower simulated angle. Use **Mark positive** at the other endpoint. These actions read the encoder. The labels describe the simulated direction, so negative can have a higher raw reading. The worker rejects identical, very close or wraparound readings.
3. Verify the supported pose is inside the marked interval. Check the full combination of allowed poses against the post, wiring, bench and neighbouring links. **Clear limits** discards both marks. A bus reconnect, worker restart or invalid reading can invalidate limits. Recheck the setup before each use.
4. The shoulder requires **Hold here** to engage torque. The hold establishes 0° for its slider while the marked limits remain fixed in rotor turns. An STS servo can enable torque on the first move. Use the slider handle or arrow keys. The worker checks fresh measurements, taught limits and a 5°/s command cap on hardware. Observe the actual joint after every command.

- The dashboard echoes a recent feedback timestamp for movement and marking. Commands older than 500 ms are rejected. The worker also checks its own 180 ms send deadline. A failed move is never retried.
- One operator holds motor access for five seconds after the last command. Serial workers are not connected automatically on restart.
- **An individual setup command already sent can finish after disconnect.** Manual gestures and physical task tracking brake and hold on loss of the controlling viewer. Neither disconnect nor Stop releases torque. **Park** follows a folding route and leaves the elbow powered. The software controls do not replace a hardware emergency stop.
- Joint readings stay out of the rolling telemetry log and simulator recordings. Servo IDs cannot be changed here.

`scripts/simulate.py` uses simulated motors. To exercise the console without hardware, run the local tests below with Playwright and Chromium installed. The browser fixture uses synthetic camera frames, a loopback server and simulated motors only.

```sh
node tests/test_teleop.cjs
PYTHON=.venv/bin/python NODE_PATH=build/gem-camera/node_modules node tests/teleop.playwright.js
PYTHON=.venv/bin/python NODE_PATH=build/gem-camera/node_modules node tests/handoff.playwright.js
```

## Run the container locally

The [ARM64 build](Dockerfile) downloads and verifies Qwen3 4B Q4_K_M, Whisper base.en and the Kokoro voice. It builds `llama-server` and `whisper-server` from pinned source and includes everything in the image. The assistant runs on a provisioned Jetson GPU, or on CPU elsewhere, over a private Unix socket. The running container needs no model download for packing.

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

### Fast application-only build

If the system packages, Python requirements, models and binaries are unchanged, set `BASE` to the current trusted ARM64 workload image pinned by digest. BuildKit skips the model and compiler stages, replaces the application directories and reruns the Python tests. Omit `DORA_RUNTIME` for a full build after dependency changes.

```sh
docker buildx build --platform linux/arm64 --load --build-arg DORA_RUNTIME="${BASE:?set the deployed image digest}" \
  --build-arg IMAGE_REVISION="$(git rev-parse HEAD)" -t dora-arm:local .
```

Keep the current Orin service, GPU settings, device access, secrets and data volume when changing the image. Check that the arm is supported, no task or movement is active and a local operator can isolate power before restarting. Rebuild the local gateway with `make client` after viewer changes.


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
| `arm` | TCP 8080 | Dashboard, `/healthz`, `/api/state`, `/camera/scene.mjpg`, `/camera/wrist.mjpg`, orders and policy requests at `/api/gem` |
| `foxglove` | TCP 8765 | Foxglove WebSocket stream |

Verify a deployment using a signed-in CLI and Python 3 with `aiohttp` installed. The script checks that HTTP and Foxglove show advancing feedback from the same Dora workload. It opens temporary EdgeWire forwards and sends no motion commands. Add `--scene-camera --wrist-camera` to check both streams for changing JPEGs without saving images.

```sh
python3 scripts/check_edgewire.py --device "$DEVICE" --org "$ADMRL_ORG"
```
