"""Review completed physical-arm recordings. No motion, torque or travel settings.

Use local session directories or explicitly request one bounded read-only
capture via record_arm. Reports contain observations, never control inputs.
"""
import argparse
import asyncio
import base64
from bisect import bisect_left
import csv
import hashlib
from html import escape
import json
import math
import os
from pathlib import Path
import re
from statistics import median

# In recorder order. These are bus identifiers, independent of dashboard labels.
AXES = ('CAN 1', 'STS 1', 'STS 2', 'STS 3')
IDENTITIES = ((1, 'GIM6010-8'), (1, 'STS3095'), (2, 'STS3095'), (3, 'STS3250'))
SCALE = (45., 360/4096, 360/4096, 360/4096)
GAP, SKEW = .75, .125
# Analysis thresholds in degrees and seconds. None are actuator limits.
ACTIVITY, QUIET, REVERSAL, COMPANION = .5, 1.5, 12., 2.


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def table(path):
    with path.open(newline='') as src:
        rows = list(csv.DictReader(src))
    times = [float(r['elapsed_s']) for r in rows]
    require(len(rows) >= 2 and 0 <= times[0] < math.inf and
            all(0 < b-a <= GAP for a, b in zip(times, times[1:])),
            f'{path.name} incomplete or discontinuous')
    return rows, times


def recordings(folder):
    events = (folder/'events.txt').read_text().splitlines()
    require(len(events) >= 2 and ' started ' in events[0], 'Missing capture identity')
    if any('interrupted Motor reported a fault' in e for e in events):
        raise ValueError('Capture interrupted by a motor fault')
    require(not any(' interrupted ' in e or ' gap ' in e for e in events),
            'Interrupted capture or recorder gap')
    end = re.fullmatch(r'[0-9.]+ ended frames=(\d+)(?: samples=(\d+))?', events[-1])
    require(end, 'Capture has not finished')
    boot = events[0].split()[2]
    enc, times = table(folder/'encoders.csv')
    frames, ft = table(folder/'frames.csv')
    require(int(end[1]) == len(frames) and (not end[2] or int(end[2]) == len(enc)),
            'Capture counts disagree')
    require(max(abs(ft[0]-times[0]), abs(ft[-1]-times[-1])) <= GAP,
            'Camera and feedback coverage differ')
    raw, powered = [], set()
    counts = {'shadow_count': [], 'count_in_cpr': []}
    unavailable = 0
    stamp = None
    with (folder/'arm.jsonl').open() as log:
        for row, line in zip(enc, log, strict=True):
            state = json.loads(line)
            a = state['arm']
            require(state['boot'] == boot and a['demo'] is False and
                    all(a[b]['connected'] is True for b in ('can', 'sts')),
                    'Workload identity or physical connection changed')
            require(state['task'] is False and a.get('following') is None and
                    not (a.get('mirror') or {}).get('running'), 'Active task or mirror')
            ms = a['feedback_ms']
            require(type(ms) is int and ms >= 0 and int(row['feedback_ms']) == ms and
                    state['elapsed_s'] == float(row['elapsed_s']) and
                    (stamp is None or 0 < ms-stamp <= GAP*1000), 'Discontinuous feedback')
            stamp = ms
            units = a['can']['units'] + sorted(a['sts']['units'], key=lambda u: u['id'])
            require(len(a['can']['units']) == 1 and
                    tuple((u['id'], u['model']) for u in units) == IDENTITIES,
                    'Motor identity changed')
            require(row['fault'] == '0' and all(u['issue'] is None and u['target'] is None
                                                for u in units), 'Motor fault or pending goal')
            values = [units[0]['turns'], *(u['position'] for u in units[1:])]
            require(type(values[0]) in (int, float) and math.isfinite(values[0]) and
                    all(type(x) is int and 0 <= x < 4096 for x in values[1:]) and
                    values == [float(row[k]) for k in ('j1_turns','sts1','sts2','sts3')],
                    'Invalid or conflicting encoder readings')
            # Older recordings lack these columns. Never fill a missing sample
            # from a previous count or treat the two counters as angles.
            flag = units[0].get('estimate_unavailable')
            require((flag is None or type(flag) is bool) and
                    row.get('j1_estimate_unavailable', '') == ('' if flag is None else str(int(flag))),
                    'Conflicting J1 estimate status')
            unavailable += int(flag is True)
            for key, samples in counts.items():
                value = units[0].get(key)
                require((value is None or type(value) is int) and
                        row.get('j1_'+key, '') == ('' if value is None else str(value)),
                        'Invalid or conflicting J1 counts')
                if value is not None:
                    samples.append(value)
            for axis, key, unit in zip(AXES, ('j1','sts1','sts2','sts3'), units):
                require(type(unit['torque']) is bool and
                        str(int(unit['torque'])) == row[key+'_torque'], 'Unverified torque status')
                if unit['torque']:
                    powered.add(axis)
            raw.append(values)
    with (folder/'scene.mjpg').open('rb') as video:
        prior = None
        for i, f in enumerate(frames):
            size = int(f['size'])
            require(int(f['frame']) == i and int(f['byte_start']) == video.tell() and
                    4 <= size <= 2*1024**2, 'Invalid frame index')
            image = video.read(size)
            require(len(image) == size and image.startswith(b'\xff\xd8') and
                    image.endswith(b'\xff\xd9') and f['digest'] != prior and
                    hashlib.sha256(image).hexdigest()[:16] == f['digest'], 'Corrupt or repeated frame')
            prior = f['digest']
        require(not video.read(1), 'Unindexed camera data')
    diagnostics = dict(unavailable_reports=unavailable)
    for key, samples in counts.items():
        if samples:
            diagnostics[key] = dict(samples=len(samples), min=min(samples), max=max(samples),
                                    span_counts=span(samples))
    return raw, times, frames, ft, sorted(powered), diagnostics


def unwrap(raw):
    # The underlying single-turn reading never establishes an absolute turn
    # count. Infer the shortest signed step only inside this one checked log.
    values = [raw[0].copy()]
    for prev, cur in zip(raw, raw[1:]):
        row = [cur[0]]
        for j in range(1, 4):
            step = (cur[j]-prev[j]+2048) % 4096 - 2048
            require(abs(step) < 2048, 'Ambiguous half-turn step')
            row.append(values[-1][j]+step)
        values.append(row)
    return values


def intervals(times, angles):
    # Compare to a stationary anchor too, so gradual sub-threshold increments
    # can accumulate. A real passive sweep may never assert the moving bit.
    start = last = None
    anchor = 0
    for i in range(1, len(times)):
        k = max(i-3, 0)
        if all(abs(a-b) <= ACTIVITY and abs(a-c) <= ACTIVITY
               for a, b, c in zip(angles[i], angles[k], angles[anchor])):
            continue
        if last is None or times[i]-times[last] > QUIET:
            if last is not None:
                yield start, last
            start = k
        last = anchor = i
    if last is not None:
        yield start, last


def reversals(values):
    """Require displacement on *both* sides. Pauses and boundaries are not turns."""
    lo = hi = 0
    trend = 0
    for i, v in enumerate(values):
        if v <= values[lo]:
            lo = i
        if v >= values[hi]:
            hi = i
        if trend <= 0 and v-values[lo] >= REVERSAL:
            if trend < 0:
                yield 'low', lo
            trend, hi = 1, i
        elif trend >= 0 and values[hi]-v >= REVERSAL:
            if trend > 0:
                yield 'high', hi
            trend, lo = -1, i


def span(xs):
    return max(xs)-min(xs)


def nearest(ft, t):
    n = bisect_left(ft, t)
    k = min(range(max(n-1, 0), min(n+1, len(ft))), key=lambda i: abs(ft[i]-t))
    return k if abs(ft[k]-t) <= SKEW else None


def episode(start, last, times, raw, continuous, angles, ft, powered):
    columns = list(zip(*angles[start:last+1]))
    spreads = [span(c) for c in columns]
    j = max(range(4), key=spreads.__getitem__)
    counts = [row[j] for row in continuous[start:last+1]]
    turns = []
    for side, local in reversals(columns[j]):
        i = start+local
        frame = nearest(ft, times[i])
        turns.append(dict(side=side, sample=i, seconds=times[i], frame=frame,
                          offset_ms=None if frame is None else round(1000*(ft[frame]-times[i]), 2),
                          raw=raw[i][j], continuous=counts[local]))
    stats = {}
    for side in ('low', 'high'):
        xs = [p['continuous'] for p in turns if p['side'] == side]
        stats[side] = dict(n=len(xs), median_reading=median(xs) if xs else None,
                           spread_deg=round(span(xs)*SCALE[j], 3) if len(xs) >= 2 else None)
    cycles = []
    for k, (a, b, c) in enumerate(zip(turns, turns[1:], turns[2:])):
        # These overlapping windows are for choosing frames to review. Do
        # not sum them as independent cycles or infer a hard stop.
        if any(z['frame'] is None for z in (a,b,c)):
            continue
        cols = list(zip(*angles[a['sample']:c['sample']+1]))
        drift = max(span(col) for axis, col in enumerate(cols) if axis != j)
        error = abs(c['continuous']-a['continuous'])*SCALE[j]
        cycles.append(dict(first_reversal=k, other_span_deg=round(drift, 3),
                           return_error_deg=round(error, 3)))
    best = min(cycles, key=lambda z: (z['other_span_deg']+z['return_error_deg'],
                                      z['return_error_deg']), default=None)
    wraps = sum(abs(raw[i][j]-raw[i-1][j]) > 2048
                for i in range(start+1, last+1)) if j else 0
    flags = []
    if powered:
        flags.append('Torque present in this recording')
    if any(x > COMPANION for k, x in enumerate(spreads) if k != j):
        flags.append('Other joints moved')
    if len(turns) < 3:
        flags.append('No repeated reversal sequence')
    if wraps:
        flags.append('Crossed encoder zero')
    if spreads[j] >= 360:
        flags.append('Spans a full turn or more')
    if any(p['frame'] is None for p in turns):
        flags.append('Camera pairing incomplete')
    if any(abs(a-b) > 45 for a,b in zip(columns[j], columns[j][1:])):
        flags.append('More than 45 degrees between reports')
    # A short direction check needs no large displacement or repeated cycles.
    far = start+max(range(len(columns[j])), key=lambda i: abs(columns[j][i]-columns[j][0]))
    samples = [start, far, last]
    if best:
        k = best['first_reversal']
        samples = [p['sample'] for p in turns[k:k+3]]
    review = [dict(sample=i, seconds=times[i], frame=nearest(ft, times[i]),
                   raw=raw[i][j], from_start_deg=round(angles[i][j]-angles[start][j], 3))
              for i in dict.fromkeys(samples)]
    return dict(dominant=AXES[j], start_s=times[start], end_s=times[last],
                spans_deg=dict(zip(AXES, (round(s, 3) for s in spreads))),
                observed_span_deg=round(spreads[j], 3), wrap_count=wraps, flags=flags,
                reversals=turns, repeatability=stats, review_window=best, review_frames=review)


def analyze(folder):
    raw, times, frames, ft, powered, diagnostics = recordings(folder)
    continuous = unwrap(raw)
    warnings = []
    all_zero = all(p[0] == 0 for p in raw)
    if diagnostics['unavailable_reports']:
        warnings.append('CAN 1 estimate unavailable. Angular travel excluded for the entire recording.')
    elif all_zero:
        warnings.append('CAN 1 stayed at zero. Reference unverified.')
    # Do not bridge an unavailable interval with an apparent jump to zero.
    exclude_can = all_zero or diagnostics['unavailable_reports'] > 0
    scales = (0., *SCALE[1:]) if exclude_can else SCALE
    angles = [[(x-v)*s for x,v,s in zip(row, continuous[0], scales)] for row in continuous]
    segments, brief = [], []
    for start, end in intervals(times, angles):
        item = episode(start, end, times, raw, continuous, angles, ft, powered)
        if exclude_can:
            item['spans_deg']['CAN 1'] = None
        if item['observed_span_deg'] >= REVERSAL:
            segments.append(item)
        else:
            brief.append(item)
    if powered:
        warnings.append('Torque reported on '+', '.join(powered)+'. Historical observations only.')
    return dict(session=folder.name, samples=len(times), frames=len(ft),
                unpaired=sum(nearest(ft, t) is None for t in times),
                last_raw=dict(zip(AXES, raw[-1])), torque_seen=powered, warnings=warnings,
                j1_diagnostics=diagnostics, episodes=segments, small_changes=brief), frames


def review_html(folder, frames, item):
    axis = item['dominant']
    title = f"{axis} · {item['observed_span_deg']:.2f}° observed"
    timing = f"{item['start_s']:.2f}–{item['end_s']:.2f} s"
    info = ' · '.join(f"{name} {v:.2f}°" if v is not None else f"{name} unknown"
                      for name, v in item['spans_deg'].items())
    count = len(item['reversals'])
    result = [f'<article><div><h3>{title}</h3><small>{timing}</small></div>',
              f'<p>{count} reversals · {item["wrap_count"]} encoder wraps</p>',
              f'<p>Motion across all reports in this interval<br>{info}</p>']
    unit = 'turns' if axis == 'CAN 1' else 'ticks'
    if count:
        for side, group in item['repeatability'].items():
            if group['n'] >= 2:
                result.append(f'<p>{side.title()} reversals · {group["n"]} observations · '
                              f'median {group["median_reading"]:g} {unit} · '
                              f'{group["spread_deg"]:.2f}° spread</p>')
    if item['flags']:
        result.append('<p class="flag">'+' · '.join(item['flags'])+'</p>')
    best = item['review_window']
    if best:
        result.append(f'<p><b>Selected return</b> · {best["return_error_deg"]:.2f}° difference '
                      f'· largest other reported span {best["other_span_deg"]:.2f}°</p>')
    result.append('<section>')
    with (folder/'scene.mjpg').open('rb') as video:
        for mark in item['review_frames']:
            if mark['frame'] is None:
                result.append('<p>No frame within 125 ms</p>')
                continue
            f = frames[mark['frame']]
            video.seek(int(f['byte_start']))
            image = video.read(int(f['size']))
            require(hashlib.sha256(image).hexdigest()[:16] == f['digest'], 'Frame changed during review')
            jpeg = base64.b64encode(image).decode()
            offset = (float(f['elapsed_s'])-mark['seconds'])*1000
            result.append(f'<figure><img src="data:image/jpeg;base64,{jpeg}" alt="Camera frame '
                          f'{mark["frame"]}"><figcaption>{mark["seconds"]:.2f} s · '
                          f'{mark["raw"]} {unit} · {mark["from_start_deg"]:+.1f}°'
                          f'<br>Frame {mark["frame"]} · {offset:+.0f} ms</figcaption></figure>')
    return ''.join(result)+'</section></article>'


HEADER = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>Arm sweep review</title><style>
body{background:#f1f6f5;color:#153733;font:16px/1.45 -apple-system,Arial,sans-serif;margin:0 auto;
max-width:1160px;padding:22px}h1{letter-spacing:-.04em;margin:8px 0}h2{margin:24px 0 6px}
h3,p,figure{margin:6px 0}h3{font-size:21px}small,figcaption{color:#35655f;font-size:14px}
article{border:1px solid #d4e3df;background:white;margin:16px 0;border-radius:15px;padding:18px}
div{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap}
section{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}img{width:100%;border-radius:9px}
.flag{padding:8px 12px;border-left:4px solid #b87222;color:#653e10;background:#fff5df}
summary{cursor:pointer;font-weight:600}details{margin:12px 0}
@media(max-width:780px){body{padding:14px}section{grid-template-columns:1fr}}
</style><small>PHYSICAL ARM / READ ONLY</small><h1>Recorded motion and reversals</h1>
<p>Each interval names the encoder with the largest reported change. The other joints may move too.
A reversal records a change of direction. Neither a reversal nor a pause identifies a mechanical stop.</p>
<p>Frames pair by receipt time. Angles in captions start at the beginning of each interval.
Raw readings repeat every turn on STS. Medians use continuous readings inside one recording.</p>"""


def report(folders, output):
    result = {'purpose': 'Observation only. No stops, travel settings or command targets.',
              'sessions': [], 'rejected': []}
    parts = [HEADER]
    for folder in folders:
        parts.append(f'<h2>{escape(folder.name)}</h2>')
        try:
            data, frames = analyze(folder)
            body = [f'<p>{data["samples"]:,} reports · {data["frames"]:,} camera frames · '
                    f'{data["unpaired"]} reports without a frame within 125 ms</p>']
            body.extend(f'<p class="flag">{escape(w)}</p>' for w in data['warnings'])
            for key in ('shadow_count', 'count_in_cpr'):
                stats = data['j1_diagnostics'].get(key)
                if stats:
                    body.append(f'<p>CAN 1 · {key} · {stats["samples"]} raw readings · '
                                f'{stats["min"]} to {stats["max"]} · span {stats["span_counts"]} counts</p>')
            if not data['episodes'] and not data['small_changes']:
                body.append('<p>No change above 0.5° on channels with usable angle estimates.</p>')
            body.extend(review_html(folder, frames, e) for e in data['episodes'])
            brief = data['small_changes']
            if brief:
                body.append(f'<details open><summary>Smaller changes · {len(brief)}</summary>')
                # Keep the largest short check per encoder in the compact report.
                for axis in AXES:
                    candidates = [e for e in brief if e['dominant'] == axis]
                    if candidates:
                        body.append(review_html(folder, frames,
                                                max(candidates, key=lambda e: e['observed_span_deg'])))
                body.append('</details>')
            parts.extend(body)
            result['sessions'].append(data)
        except (ValueError, KeyError, TypeError, IndexError, OSError, csv.Error) as exc:
            result['rejected'].append(dict(session=folder.name, reason=str(exc)))
            parts.append(f'<p class="flag">Excluded · {escape(str(exc))}</p>')
    with (output/'report.json').open('x') as f:
        json.dump(result, f, allow_nan=False, indent=2)
    with (output/'report.html').open('x') as f:
        f.write(''.join(parts)+'</html>')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sessions', type=Path, nargs='*', help='Completed recorder directories')
    parser.add_argument('--device', help='Instead, capture via the existing read-only recorder')
    parser.add_argument('--org', default=os.getenv('ADMRL_ORG'))
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--output', type=Path, required=True, help='New private report directory')
    args = parser.parse_args()
    if bool(args.device) == bool(args.sessions) or not 1 <= args.seconds <= 900:
        parser.error('Choose existing sessions or one device. Capture duration is 1 to 900 seconds.')
    os.umask(0o077)
    dest = args.output
    dest.mkdir(mode=0o700)
    if args.device:
        if __package__:
            from . import record_arm
        else:
            import record_arm
        # This is the only live path. The recorder only reads physical status
        # and the scene stream. No hardware client is imported by offline mode.
        args.output = dest/'capture'
        try:
            asyncio.run(record_arm.main(args))
        except (record_arm.ClientError, RuntimeError, EOFError, OSError, ValueError) as exc:
            raise SystemExit(f'Capture failed. No audit produced. {exc}') from None
        args.sessions = [args.output]
    data = report(args.sessions, dest)
    for r in data['sessions']:
        print(r['session'], r['samples'], 'samples,', len(r['episodes']), 'large intervals,',
              len(r['small_changes']), 'smaller intervals')
    for r in data['rejected']:
        print('Excluded', r['session'], r['reason'])
    print('Review', dest/'report.html')
    return 1 if data['rejected'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
