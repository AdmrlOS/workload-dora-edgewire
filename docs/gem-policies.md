# Run the GEM demo

For offline packing, [set up Python](../README.md#run-directly-on-a-mac-or-linux-workstation), run `make simulate` and open [the local viewer](http://127.0.0.1:18088/). For a provisioned Jetson, use `make run` and the dashboard URL printed by the gateway, normally [127.0.0.1:18150](http://127.0.0.1:18150/).

The gateway uses the Admiral CLI login or prompts for sign-in. Live control uses a scoped `arm-realtime` grant. For each policy request the gateway obtains a separate reliable `arm` grant, verifies device identity and revokes the grant afterwards. A single UDP token does not confer camera upload access.

The measured Orin opens in physical control. Choose **VLA preview** for a [single real-camera prediction](#physical-gem-setup) after a manual gesture has ended and the arm is holding. The preview cannot drive the motors. The packing, ball and virtual comparison examples below require a separate simulator.

The managed workload keeps the planner and voice processes off. Switching checkpoints evicts the previous policy. A cold X-VLA load on CUDA checks for an estimated 2,304 MiB of available memory, including the workload limit. A low-memory result leaves ACT available for a separate request.

## Pack an order offline

1. In **Fulfilment**, **Shuffle blocks** resets the scene to an empty four-slot tray and two cubes of each colour. Enter “Pack two red blocks and one blue block”, or select **Try a sample**.
2. Optionally choose **Miss first grasp** or **Move first block** under **Recovery test**. Press **Enter** or select **Run** to start automatically. Keep the dashboard connected until the task starts. Common requests use local rules. For other wording the image includes [Qwen3](../dora_arm/local_llm.py), running on the device CPU. **Always use LLM** sends even recognised requests to the local model, subject to the same [checks](../dora_arm/goals.py). Questions like “What can you see?” leave the arm still.
3. For unfamiliar wording, enable **Preview first** before submitting. Select **Plan** to check the slots and **Execute plan** within five minutes in the same operator session. The [controller](../dora_arm/fulfilment.py) rechecks the scene and works locally through viewer disconnects. Use **Pause** to finish the current transfer and then **Continue** or plan a replacement. **Stop** cancels immediately. Shuffle if a block is left in the gripper.
4. After **Order verified**, try “Swap the blue for a green”, “Empty the package” and **Undo**. **History** is visible to connected viewers and clears with the scene. Local model paths for a workstation are in the [README](../README.md).

The workload renders a fresh 640 × 360 RGB pair at the survey pose. The [detector](../dora_arm/block_vision.py) projects the bench and wrist images onto the cube-top plane and scores 30 mm squares of each colour. It receives images and joint measurements. It uses NumPy on the CPU, which is faster on an Orin Nano than sending the images to its GPU. The browser can close without interrupting these exposures.

The controller checks the requested slot and grip with simulator feedback, then rescans the tray after every placement. A missing detection or empty grasp allows two retries per cube. A lost or incorrect block, failed placement check, timeout or exhausted retries stops the order. This task uses local colour detection and inverse kinematics. ACT and X-VLA serve separate experiments below.

## Move a random ball

1. Select **Ball demo** on a Jetson with ACT provisioned. Click **Random ball** or **Reset ball**. The driver confirms the new position. For a CPU-only preview, use **Scripted demo**.
2. Click **Run ACT pickup**. Wait for the survey pose and paired image transfer. Keep the dashboard connected until the stage changes to locating the ball.
3. Observe **Grasp**, **Lift**, **Release** and **Placed**. The simulator can finish after the viewer disconnects. **Stop pickup** interrupts the task over the realtime channel. Select **Fulfilment** to return to the packing scene.

The camera renderers use the same joint measurement, optics and printed assembly as the dashboard. They render an additional 640 × 480 exposure for inference. Only JPEGs and the observed pose enter the isolated GPU process. A ridge readout on both spatial feature maps of [GEM ACT](https://huggingface.co/jclinton1/act-gem-stack-blocks-three-200k-val) estimates XY. The known ball radius and fixed blue pad geometry complete the plan. The GPU worker never receives the simulated ball position. The task manager uses measured ball state to detect scene changes and score the outcome.

This is a single visual observation at a fixed survey pose followed by local feedback control. The 30 Hz supervisor commands a limited set of inverse-kinematics waypoints through the same ownership and freshness gate as manual control. The 200 Hz Dora driver enforces velocity and position bounds. Motion stops on stale feedback, a missed grasp, replay, a lease change, or a timeout. It does not track a moving target. **Scripted demo** separately uses simulator coordinates.

## Compare checkpoints

**Test ACT** and **Test X-VLA** evaluate a camera pair in shadow mode. Each displays the first predicted pose, chunk length, GPU inference time and revision. Memory is peak PyTorch allocation for the most recent prediction. GPU load is sampled from Jetson sysfs where available. Switching checkpoints evicts the old model. The first call includes cold initialization and may take several seconds. Inference timing excludes checkpoint loading and network transfer. Total task time includes the survey, camera exchange, warmup, inference and manipulation after device acceptance. X-VLA leaves memory after a minute without use, because it would otherwise push the voice model out to swap. Its next test reloads it, which takes 7 to 12 seconds.

| Policy | Pinned revision | Native prediction |
| --- | --- | --- |
| [ACT](https://huggingface.co/jclinton1/act-gem-stack-blocks-three-200k-val) | `286b0390b673612e427bf9d45168b1bbea20d31b` | 100 × 8, FP32 |
| [X-VLA](https://huggingface.co/jclinton1/xvla-gem-stack-blocks-three-2cam-full-bnb-100k) | `6129cf5aeaede83a69531d654e76b7511ae55ae8` | 30 × 8, BF16, two denoising steps, seed 42 |

Both use [three-block demonstrations](https://huggingface.co/datasets/jclinton1/gem_stack_blocks_three_20260502_194746) at 30 Hz, external RGB then wrist RGB. X-VLA uses the training prompt “stack blocks three”. Pose order is J1 through J7 in degrees, then calibrated gripper 0–100. Linear gap conversion is a simulation approximation. The raw block policies never supply motion to the simulator or a physical arm. Model files have no license listed in the pinned configs. Keep them on the provisioned volume and review terms before redistribution.

## Physical GEM setup

1. In the signed-in EdgeWire gateway, open **Test ACT or X-VLA with real cameras**. Choose ACT or X-VLA and keep the arm still.
2. Click **Preview real pair**. The browser checks two successive physical reports and fills in the seven measured joint angles. The PincOpen linkage converts the gripper encoder to pad separation. The preview maps 0–60 mm to 0–100%. Each live view is centre-cropped to 4:3 and resized to 640 × 480. The browser cannot verify hardware exposure times.
3. Check both images, the pose, joint signs, offsets and gripper endpoints. The simulator elbow at home has a different sign from the ACT training observations. See [follower calibration](gem-inference.md).
4. Confirm this observation and choose **Predict once on Jetson**. The verified Jetson returns a prediction without sending motor commands. Reconnecting requires a fresh USB preview. Profile exports exclude the images and measured readings.

On a standalone simulator only, you can choose **USB cameras and typed pose** and paste eight measured values or a named LeRobot observation. **Forwarded MJPEG URLs and typed pose** supports separate 640 × 480, 30 fps forwards. Cross-origin forwards require anonymous CORS for the dashboard origin. Choose **Restore virtual** to return from forwarded feeds to the simulator.

## Optional cloud planning

Set `GEM_GEMINI_API_KEY` in the local gateway environment and restart `make run`. Keep the key outside the image and source tree. **Ask Gemini** sends only your instruction, up to 512 characters, to [Gemini 4 Hydrogen](https://developers.googleblog.com/gemini-hydrogen-for-robotics/) using the [Interactions API](https://aistudio.google.com/docs/interactions-overview) with `store: false`. The gateway accepts a versioned model override in `GEM_GEMINI_MODEL`. Camera images, poses, live inventory and motor commands stay out of the request.

In **Fulfilment**, the planner can propose one to four cubes, up to two per colour, or decline. Select **Run** to validate and start the suggested order locally. Enable **Preview first** to inspect the slots before execution. In **Ball demo**, the only available proposal is ball to pad. Choose **Run ACT pickup** separately. The planner cannot start either task. Tests use mocked responses. All local skills work without a Gemini key.

## Provision another matching Jetson

The ARM64 image includes the dashboard, inference implementations, checksum verifiers, ball adapter and task manager. Preserve the `arm-data` volume across rollouts to retain model weights and the shared PyTorch runtime. For a fresh Python 3.13, CUDA 13.2 ARM64 device with the same access profile, run the following from its workload shell. Allow several GB for downloads and temporary storage.

```sh
D=/data/dora-arm
setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs env HOME="$D" /opt/venv/bin/python /opt/demo/scripts/gem_setup.py "$D/gem-act" --runtime "$D/smolvla/gpu"
setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs env HOME="$D" /opt/venv/bin/python /opt/demo/scripts/gem_xvla_setup.py "$D/gem-xvla"
```

Restart the workload after provisioning. When `/dev/nvmap` and the runtime are available, the entrypoint launches a separate unprivileged worker with the GPU group. The Dora graph clears supplemental groups. The setup also compiles ACT with TensorRT for that GPU and refuses the result if it differs from PyTorch by more than 0.2°. On an Orin Nano, ACT ran in 48 ms per camera pair with PyTorch and 18 ms with TensorRT. Compiling needs about 3 GB of free memory, so stop the planner first by setting `GEM_LLM_SERVER` to a missing path. Startup requires no downloads and initiates no motion. Check which additional device nodes your CUDA configuration exposes. An unprovisioned image supports offline fulfilment, manual control and scripted simulation.

## Reproduce the ACT ball adapter

Use Node 20+ and activate a separate Python 3.13 environment containing PyTorch, NumPy, Pillow and safetensors. From the project root, generate 640 paired observations at the fixed survey pose for the 315 mm post. The [training script](../scripts/gem_train.py) fits a spatial readout on the first 512 pairs, reserves the final 128 and writes a new adapter under `build/`. The ACT backbone stays frozen.

```sh
make smolvla-setup
python scripts/gem_setup.py build/gem-act
NODE_PATH="$PWD/build/gem-camera/node_modules" GEM_SWIFTSHADER=1 \
  node scripts/gem_dataset.cjs --survey --trials 640 --out build/survey
python scripts/gem_train.py build/gem-act build/survey build/ball.npz
```

On the 128 held-out pairs, ball-centre XY error was **0.806 mm median**, **2.221 mm at the 95th percentile** and **8.867 mm maximum**. These are localization errors at new ball positions in the same virtual scene. Pickup success and transfer to physical cameras require separate tests.
