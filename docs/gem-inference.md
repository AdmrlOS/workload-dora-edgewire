# Choosing a policy for GEM

Start with [GEM ACT and the two-camera ball adapter](gem-policies.md) on the Orin Nano. Compare raw GEM ACT and X-VLA in shadow mode. Compare a GEM-adapted GR00T N1.7 or π0.5 on a nearby GPU. Choose by **unassisted placements per minute** across unfamiliar scenes and network conditions.

The [policy runner](policy.md) supports shadow predictions and explicit simulated execution. Its built-in wrist motion tests integration. The dashboard uses the dedicated GEM worker. Physical actuation is outside the demo.

## Match the follower before training

Isolate the [GEM fork at `c83c25a`](https://github.com/Joeclinton1/lerobot/tree/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/gem_follower) and its [LeRobot 0.5.2 dependencies](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/pyproject.toml). Wrap [upstream LeRobot](https://huggingface.co/docs/lerobot/main/remote_inference) or [openpi](https://github.com/Physical-Intelligence/openpi/blob/main/docs/remote_inference.md) in a separate worker that translates `gem-policy/v1` to the model's native protocol.

| [Dora pose](../dora_arm/model.py), in order | [GEM features](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/gem_follower/gem_follower.py#L43-L121) | Default hardware |
| --- | --- | --- |
| Shoulder pitch | `joint_1.pos` | GIM6010-8, ODrive axis 0 |
| Shoulder roll, upper arm twist, elbow | `joint_2.pos` to `joint_4.pos` | STS3095, STS3250, STS3095, IDs 2–4 |
| Forearm twist, wrist pitch, wrist roll | `joint_5.pos` to `joint_7.pos` | STS3215, IDs 5–7 |
| PincOpen gap | `gripper.pos` | STS3215, ID 8 |

Select features **by name**. The [follower appends joint 1 last](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/gem_follower/gem_follower.py#L359-L397). State and action are absolute positions. Convert Dora radians and metres to [follower degrees and calibrated gripper units](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/gem_follower/config_gem_follower.py#L28-L67) (0–100). Verify signs and zeroes. Measure the PincOpen gap curve in both directions before replacing the simulated 60 mm span.

The [calibration JSON](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/robot.py#L48-L60) defaults to `$HF_LEROBOT_CALIBRATION/robots/gem/<id>.json`. Each motor key omits `.pos` and stores `id`, `drive_mode`, `homing_offset`, `range_min` and `range_max`. [Calibration](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/gem_follower/gem_follower.py#L224-L328) already accounts for J4 at −20° and J6 at +70° in the capture pose and sets gripper drive mode 1. Keep physical travel limits separate from encoder ranges.

## Build one observation pipeline

1. Pair virtual RGB views in [shadow mode](policy.md). Match the checkpoint's camera names, crop, resize, normalization and action decoder. Round-trip a known pose. Reject mismatched rates, missing images or incompatible units.
2. Bind physical `head` and `wrist` cameras explicitly. The fork defaults to no cameras and polls J1 at 30 Hz with cached reads. Timestamp exposures and encoders independently of the 200 Hz simulation tick. Use one Jetson capture pipeline for recording, inference and preview.
3. Record [LeRobotDataset v3](https://huggingface.co/docs/lerobot/main/lerobot-dataset-v3) episodes with `observation.images.head`, `observation.images.wrist`, `observation.state`, task and accepted target `action`. Motion replay lacks images and action labels. Retain interventions, timing, calibration hashes and outcomes. Split by session and scene. Start with [roughly 50 varied demonstrations](https://huggingface.co/docs/lerobot/main/smolvla) for one task.

## Budget for the next prediction

The default [scheduler](../dora_arm/policy.py) has one prediction in flight, a 10 Hz request ceiling and up to eight 20 Hz actions. The 400 ms window starts at observation time. **Measure when the next valid reply arrives relative to the previous capture.** For full chunks, aim for p99 below 350 ms, leaving one action interval. Each omitted action cuts coverage by 50 ms.

For example, consecutive 215 ms predictions produce a second reply 430 ms after the first capture, even without overhead. Each reply can be fresh individually while the queue runs dry. A negative `min_refill_margin_ms` reveals this gap. If cloud turnaround misses this budget, use the server for offline comparisons or task selection between local skills.

Keep workers warm. If JPEG decoding dominates, prototype shared image buffers for local inference. For opt-in cloud calls, test resizing to checkpoint dimensions before upload. Check that wrist detail survives compression.

| Candidate | Published ms per chunk | Experiment |
| --- | ---: | --- |
| [ACT](https://huggingface.co/docs/lerobot/act) | 26 | Establish a single-task imitation baseline |
| [SmolVLA](https://huggingface.co/docs/lerobot/main/smolvla) | 120 | Fine-tune for both views and language on GEM |
| [GR00T N1.7](https://github.com/NVIDIA/Isaac-GR00T) | 215 | Test a larger model on a nearby GPU |
| [π0.5](https://github.com/Physical-Intelligence/openpi) | 467 | Compare generalization and recovery on the server |

These are [NVIDIA and Meta's warmed ExecuTorch–TensorRT medians](https://pytorch.org/blog/executorch-tensorrt-pytorch-robot-policies-at-nvidia-tensorrt-speed/) on an 8 GB Orin Nano Super with locked GPU clock at maximum power. GEM camera preprocessing, transport and control need their own measurements. Verify [board memory](https://www.nvidia.com/en-us/autonomous-machines/embedded-systems/), JetPack and power mode first. Benchmark batch-one fixed shapes against the original checkpoint before reducing precision.

## Decide what advances

- **Offline comparison.** Save a fixed set of paired observations and feed them directly to each worker. The runner rejects simulator playback. Measure cold start separately, then run 1,000 warmed predictions per configuration in live shadow mode. Add p99 capture-to-reply time, peak memory, temperature and bytes per request to the runner's latency and expiry counters. Time preprocessing, network, queue and GPU work separately.
- **Simulation.** Run 100 paired trials per candidate with the same starts. Vary pickup position, occlusion and camera skew. Inject delay, loss and disconnects. Count interventions and resets in elapsed time. Report placement success with confidence intervals, recovery time after a miss and empty action slots. Compare against head-only and wrist-only variants.
- **Improve recovery.** Collect [human corrections](https://huggingface.co/docs/lerobot/main/hil_data_collection) after slips and failed grips. Test [real-time chunking](https://huggingface.co/docs/lerobot/rtc) if replanning produces discontinuities. It needs a compatible policy and a protocol extension carrying the committed action prefix and delay. The current scheduler replaces future actions independently.
- **Hardware boundary.** Keep one local arbiter responsible for ownership, freshness, travel and speed checks, manual takeover and stop behavior. Test these independently before any physical rollout. A normal [GEM connection can enable torque](https://github.com/Joeclinton1/lerobot/blob/c83c25af8ab58a453635192957935a7d8707a36a/src/lerobot/robots/gem_follower/gem_follower.py#L331-L349). Keep the shadow process isolated from motor buses. A model or route change must invalidate buffered actions and start from a fresh observation.
