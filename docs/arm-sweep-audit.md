# Review arm movement automatically

Run this on the laptop in the workload checkout. The staging Orin needs no rebuild or restart. Use the existing Admiral staging profile, device ID and connected physical buses. The command uses the GET-only recorder, then analyzes the completed recording locally.

```sh
.venv/bin/python -B scripts/audit_arm.py --device "$ORIN_DEVICE" --seconds 90 --output "$SESSION"
```

Choose a new private directory for each report. Camera frames include the surrounding room. The recorder prints when camera and encoder feeds are both live. Capturing can end early by creating an empty file named STOP in the capture subdirectory. An interrupted or invalid capture cannot be used for analysis.

The unresolved measurements on this arm are J1 encoder response after power loss and a separate STS ID 2 elbow bend. Small supported changes and returns in separate intervals, with a stationary pause between them, are enough to check response. Keep other joints still where possible. Only use known clear space under direct supervision with the arm supported and power isolation available. Do not seek a mechanical stop. Absolute references, cable routing and clearance through the combined range need independent verification.

Existing recordings work offline with Python 3.11 or later.

```sh
python3 -B scripts/audit_arm.py "$CAPTURE_A" "$CAPTURE_B" --output "$REPORT"
```

Open report.html for the selected camera frames and report.json for all episodes and reversals. An excluded session gives a nonzero exit status and a reason. Each recording is independent. A session with any torque enabled is labelled as historical context. No result enables motor commands, teaches travel or certifies a collision-free interval.

## Interpretation

- The tool checks capture completion, image indexes and checksums, monotonic times, raw motor identity, feedback and torque consistency. It excludes interrupted, faulted and discontinuous recordings. It pairs by receipt time within 125 ms. Exposure and encoder polling are asynchronous.
- A 0.5° change starts an activity interval. A pause longer than 1.5 seconds separates intervals. Small changes are reported even when the servo moving bit stays false. The HTML shows the largest short interval per dominant encoder. JSON retains every interval.
- The dominant axis has the widest span in an interval. A companion span above 2° is flagged. A constant zero CAN reading leaves the reference unverified. This review cannot see motion that is absent from the reports.
- A counted reversal needs at least 12° of travel on each side. A stationary endpoint or a plateau cannot count by itself. Reversal spread includes partial passes, so counts can differ from hand-selected sweeps. The report selects three consecutive reversals with the smallest sum of return difference and maximum other axis span. For a short change it selects the beginning, largest displacement and end where distinct.
- CAN readings are rotor turns at 45° per turn. The STS scale is 4096 ticks per revolution. The routine assumes less than half a turn between reports and rejects exactly half a turn as ambiguous. Full turns between samples cannot be recovered. Continuous tick counts can be negative or exceed 4095. They are never servo targets.
- The program selects images for visual review. It cannot identify contact, torque magnitude, direction in three dimensions or mechanical limits from stalled motion.
