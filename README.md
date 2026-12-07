# Dora × EdgeWire arm demo

Drive a simulated six-axis arm on an Admiral device. Drag the gripper in either view or select **Run pick-and-place** to move the orange ball onto the blue pad. The dashboard shows measurements from the simulator running in a Dora dataflow. Foxglove can watch the same motion live or replay a saved take.

## Try it locally

```sh
docker buildx build --platform linux/arm64 --load -t dora-arm:local .
docker run --rm --name dora-arm-local \
  -v dora-arm-data:/data \
  -p 127.0.0.1:18080:8080 -p 127.0.0.1:18081:8081/udp \
  -p 127.0.0.1:18765:8765 dora-arm:local
```

Open the [local dashboard](http://127.0.0.1:18080/). This preview uses a direct WebSocket and requires only the running container and a browser.

1. Select **Run pick-and-place** and watch for **Ball delivered to the blue pad**. For manual control, drag in either view or use the keys shown below the gripper view.
2. To save a take, select **Record**, drive the arm, and select **Stop**.
3. Select **Replay** to loop the measured motion, then **Stop** to return to live controls. In Foxglove, import the [arm layout](foxglove/arm-observability.json) to view `/arm/scene` and `/joint_states`.

The latest completed take is kept in `/data/dora-arm/take.jsonl`. A take ends at 60 seconds or 12,000 samples. The workload runs playback even after the initiating tab closes.

## Connect to an Admiral device

Once you have deployed the image, sign in with the Admiral CLI and forward the arm and Foxglove services in two terminals. Set `DEVICE` to your device name or ID.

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
| [Simulator](dora_arm/simulator_node.py) | Advances joints and ball physics, then publishes measured state to the controller and bridge. |

The graph carries Arrow messages. The driver checks servo deadlines independently of the browser, and commands expire if the connection stalls. Record and replay use the driver's observations. The local Go client routes browser WebTransport traffic over the native EdgeWire datagram service.

## Verify a local build

The Docker build runs the Python unit tests. To verify the live graph through the same API used by the viewer:

```sh
docker exec dora-arm-local python tests/exercise_pick_place.py
docker exec dora-arm-local python tests/exercise_record_replay.py
```

Use a disposable volume for the replay test. It replaces the saved take.

## Deploy on Admiral

The GitHub Actions workflow **Build and publish the ARM64 image** tests the graph and publishes a commit-tagged image to GHCR. You can also publish a local build to a registry the device can pull from. Set `IMAGE_REF` to its `registry/repository@sha256:…` reference and `REGISTRY_CREDENTIAL_ID` to the Admiral credential ID, if needed. The staging Orin uses the single-service compatibility profile. This profile isolates devices and grants the service access to attached secret files. The demo needs no secret files.

```sh
python3 scripts/configuration.py --compose --single-service-compat \
  --image "$IMAGE_REF" --registry-credential "$REGISTRY_CREDENTIAL_ID" > configuration.json
admrl apply --compose -f configuration.json --name 'Dora Arm - EdgeWire Replay' --dry-run
```

With the CLI signed in to the intended organisation, review the preview and save the configuration by repeating the command without `--dry-run`. Roll out the saved version to the demo device's fleet.

| EdgeWire service | Port | Purpose |
| --- | --- | --- |
| `arm-realtime` | UDP 8081 | Operator commands and measured feedback |
| `arm` | TCP 8080 | Dashboard, `/healthz`, and `/api/state` |
| `foxglove` | TCP 8765 | Foxglove WebSocket stream |

Verify a deployment using a signed-in CLI and Python 3 with `aiohttp` installed. The script checks that HTTP and Foxglove show advancing feedback from the same Dora workload. It opens temporary EdgeWire forwards and sends no motion commands.

```sh
python3 scripts/check_edgewire.py --device "$DEVICE" --org "$ADMRL_ORG"
```
