# SmolVLA on the staging GEM simulator

The Jetson runs the simulation and the learned policy. The operator workstation renders two virtual images from one measurement and sends the pair to the Jetson over Admiral. Camera and control connections are temporary. Model weights stay on the Jetson.

## Run a placement

Start `make run` in one terminal to watch the staging Orin. In a second terminal at the repository root, use one command.

```sh
make smolvla
```

This resets the simulated ball and returns to HOME before starting. It can claim an idle dashboard lease. Active control blocks the trial. Watch the arm in [the dashboard](http://127.0.0.1:18150/) and keep your hands off the controls while it runs. **Scripted demo** in the browser launches the separate scripted demonstration. Press Ctrl+C in the trial terminal to disconnect. The driver expires outstanding targets if the lease or commands stop.

- `make smolvla-shadow` predicts once from the current pair without claiming control, moving or resetting.
- `make smolvla GEM_RUNTIME=cpu` uses the separate CPU environment.
- Inspect `build/smolvla-cuda.json` or `build/smolvla-cpu.json` for predicted targets, actual measured poses, timing, boot ID and event ticks. A successful run needs measured grasp, a lift of at least 40 mm, release and a settled ball on the pad, in order. Reaching the step limit without success returns a nonzero exit code.

The trial depends on an active Admiral staging CLI session, workload exec and EdgeWire access. A fresh machine needs the Python environment in the [README](../README.md), Node 20+ and `make smolvla-setup`. The setup target installs Playwright and Chromium for the camera renderer. Sign in again if needed.

```sh
export ADMRL_CONFIG_DIR="$HOME/.config/admrl-staging"
export ADMRL_API=https://api-stg.admrl.co
export ADMRL_ORG=2ba57f70-7a57-4a77-8427-1c394bc156cb
export ADMRL_EDGEWIRE_TRUST="$ADMRL_CONFIG_DIR/edgewire-trust.json"
admrl login --api "$ADMRL_API" --org "$ADMRL_ORG"
```

## What the policy learns

The frozen [SmolVLA base](https://huggingface.co/lerobot/smolvla_base/tree/5e8d12a6e2975b0e5e5fce7c8caf47c371d257b6) has a six-dimensional native action specification. GEM has seven rotational joints and a gripper gap. The [adapter](../models/smolvla/gem.npz) learns to map the pretrained model's features to eight absolute values in radians and metres. This experiment covers one fixed task, the orange ball, the blue pad and a small range of simulated poses.

1. The trial waits for the arm to stop, then captures 320 × 180 JPEGs for the bench and wrist from the same simulator tick. The [worker](../scripts/smolvla_worker.py) receives only those images and the measured joint vector for prediction. The instruction is fixed to “Pick up the orange ball and put it on the blue pad.”
2. The [model](../scripts/smolvla_model.py) pads and rescales both images to 256 × 256, uses the checkpoint's vision encoder, connector, 16 multimodal layers and 16 expert layers, and runs ten Euler denoising steps with a fixed noise seed. The first causal action token is independent of later slots. Computing that token alone saves work. Training and inference use the same GEM state normalization. The [SmolVLM2 tokenizer](https://huggingface.co/HuggingFaceTB/SmolVLM2-500M-Video-Instruct/tree/4cde9d208e19519c36917aa170fffc7e381aa0ad) supplies the language tokens.
3. A regularized linear classifier uses pooled features from each view, the expert's hidden state and the denoised token. It predicts weights over seven demonstrated subgoals. A weighted average of fitted poses gives the next eight-dimensional target. The confidence threshold is a heuristic. Predictions use no step counter, scripted waypoint index, simulator ball coordinates, held flag or placement flag.
4. The controller applies the target at its existing speed limits and stops before the next observation. The [trial harness](../scripts/smolvla_trial.py) checks the scene did not move while inference was running. It uses ball telemetry for stationary checks and independent scoring. The 400 ms continuous-action runner is separate.

The adapter was fitted on 56 examples from eight procedurally generated trajectories. The nominal trial was held out. Seven poses per trajectory cover approach, grasp, lift, transport, lowering, release and rest. The demonstration generator uses simulator inverse kinematics and ball physics for labels. At inference time each new prediction depends on current observations. Repeated success on the nominal reset is a smoke test. It establishes neither reliable generalization to novel objects or scenes nor a physical control policy.

## Reproduce the adapter

Use Python 3.13 and the same Chromium version. The base checkpoint and tokenizer are downloaded with pinned SHA-256 checks. Model files and generated observations stay in ignored build paths.

```sh
make smolvla-setup
python3.13 scripts/smolvla_setup.py --directory build/smolvla --runtime cpu
NODE_PATH="$PWD/build/gem-camera/node_modules" GEM_SWIFTSHADER=1 node scripts/gem_dataset.cjs --out build/gemdata --trials 9
build/smolvla/venv/bin/python scripts/smolvla_train.py --data build/gemdata --directory build/smolvla --output build/smolvla/gem.npz
```

For a workstation-only check, run `make simulate`, then run `NODE_PATH="$PWD/build/gem-camera/node_modules" GEM_SWIFTSHADER=1 node scripts/camera_pair.cjs` in another terminal. Use `.venv/bin/python scripts/smolvla_demo.py --execute-sim --reset` from a third terminal. Omit both motion flags for a single shadow prediction.

## Restore a cleared staging model volume

The worker is launched on demand from `/data/dora-arm/smolvla` in the existing `arm-data` volume. The app image has no PyTorch dependency. The worker runs as UID/GID 10001 with no new privileges. CUDA mode uses supplemental group 28, the owner group of this Orin's GPU nodes. The Admiral Devices option on this staging configuration exposes other hardware under `/dev`, including USB and serial. Privileged mode stays off. The simulator checks reject a physical driver. No motor driver is installed by this workflow.

On this device the driver reports CUDA 13.2, Linux ARM64 and SM 8.7. The GPU wheel in the setup script targets that profile and Python 3.13. Check the device profile before using it elsewhere. Provision only on the intended simulator. With the staging environment above, run the following if the volume has been cleared.

```sh
DEVICE=d7e0210a-8629-4b54-b9b9-320e283aa6e4
DIR=/data/dora-arm/smolvla
admrl exec "$DEVICE" --service app -- setpriv --reuid=10001 --regid=10001 --clear-groups --no-new-privs mkdir -p "$DIR"
admrl cp scripts/smolvla_setup.py scripts/smolvla_model.py scripts/smolvla_worker.py models/smolvla/gem.npz "$DEVICE:arm-data/dora-arm/smolvla"
admrl exec "$DEVICE" --service app -- setpriv --reuid=10001 --regid=10001 --groups 28 --no-new-privs env HOME="$DIR" /opt/venv/bin/python "$DIR/smolvla_setup.py" --directory "$DIR" --runtime cuda
```

Install CPU mode separately with `--runtime cpu` if desired. Weight downloads and CUDA libraries need several GB of free storage. No startup script takes control automatically. The GPU setting is persistent on the staging configuration. Regenerating a configuration with the generic single-service compatibility template enables device isolation, so check settings before replacing it.
