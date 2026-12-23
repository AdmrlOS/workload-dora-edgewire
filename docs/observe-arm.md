# Record the physical arm

The laptop reads the scene camera and physical CAN and STS feedback through an Admiral forward. This runs without a device rebuild. It has no motor command path. Use the same Admiral CLI profile and organization as the dashboard. Both physical buses must already be connected.

Run from the repository root with its Python environment. Choose a private directory outside the repository. The recording includes the entire camera view.

```sh
.venv/bin/python scripts/record_arm.py --device "$DEVICE" --seconds 120 --output "$SESSION"
```

Use a new directory for each run. Ctrl+C closes the files early. The maximum duration is 900 seconds. A disconnected motor bus, identity change, reported motor fault or sustained feed loss interrupts capture. Check `events.txt` before interpreting a partial recording.

- `scene.mjpg` holds the original JPEG frames. `frames.csv` indexes byte offsets, timestamps and checksums.
- `encoders.csv` holds the CAN rotor turns, STS 1–3 ticks, reported speeds, torque and fault flags. `arm.jsonl` retains the full physical feedback at each publication.
- Both timelines use local receipt times. Network delay and independent hardware polling affect alignment. The workload publishes about ten readings per second, so brief movements can go unobserved.

## Compare the fixed bench view

The offline analyzer requires NumPy and the `djpeg` executable from libjpeg-turbo. Use the original 1280 × 720 reference photograph from this bench. The camera and housing must have stayed in place. The patch coordinates in `scripts/arm_landmarks.py` are specific to this view.

```sh
.venv/bin/python scripts/map_arm.py "$SESSION" --reference "$REFERENCE_JPEG" --output "$SESSION/measurements.csv"
```

The analyzer retains the first and last sample, a sample about every five seconds and changes of at least 0.25° from the last selected sample. The raw CSV retains smaller changes. It pairs each selected measurement with the nearest frame received within 125 ms. The skew column is frame receipt time minus feedback receipt time.

The angle columns measure change from the first encoder sample, using 45° per CAN rotor turn and 360° per 4096 STS ticks. Pixel shifts are relative to the reference photograph after accounting for post translation. Right and down are positive. Missing or ambiguous matches stay blank. If fixed points differ by more than two pixels the visual match is rejected. Review the original frames for occlusion or view changes.

These measurements cannot determine absolute zero, collision clearance, or safe endpoints. The physical driver accepts travel marks only from a supported stationary joint with torque off. See [Teach travel](../README.md#teach-travel-on-the-supported-arm) for the hardware controls. A recording cannot be imported as taught travel.
