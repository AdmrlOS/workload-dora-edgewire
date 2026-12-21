#!/usr/bin/env python3
"""Pack the official GEM viewer meshes in each URDF joint's local frame.

Build-time only. Install numpy==2.4.3 and fast-simplification==0.1.13.
Run python scripts/build_gem_mesh.py --arm-stls /path/to/gem-arm-stls
to also check the source shells against the corresponding printable parts.
Use --sources to supply a local cache containing GEM.urdf, the ten OBJ/MTL
pairs and gem-mount-stls.zip. Missing files are fetched only when rebuilding.

GEM by Joseph Clinton (CC BY-NC-SA 4.0). PincOpen by Pollen Robotics
(CC BY-SA 4.0). See NOTICE for the mesh sources and modifications.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import struct
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

import fast_simplification
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
GEM = 'https://joeclinton.me/gem/assets/urdf/GEM/'
MOUNT = 'https://github.com/Joeclinton1/gem/releases/latest/download/gem-mount-stls.zip'
NAMES = ['base_link', *(f'link{i}' for i in range(1, 8)), 'gripper_camera', 'gripper_pincopen']
# Autodesk OBJ groups include bearings, actuators, screws and the printable
# shells. Check the release before using the numeric component IDs below.
DIGEST = '4786de24713cee44120a481bf05e825aa7d95f9511147ef0441767610326b06b'
MOUNT_DIGEST = 'd321aded5858909efea198976d91a745c65274ee652e96b87a0ea6f1ea221875'
MOUNT_FILES = ('mount_base', 'motor0_mount', 'u20 camera head mount')
SHELLS = {
    'base_link': {'motor1_bearing_mount': [0]},
    'link1': {'link1_body': [15, 16, 17], 'link1_cap': [0]},
    'link2': {'link2_body': [13], 'link2_cap': [14]},
    'link3': {'link3_body': [0, 16]},
    # The forearm reuses the upper arm print rotated through 90 degrees.
    'link4': {'link2_body': [13], 'link2_cap': [14]},
    'link5': {'link5_rot90': [1]},
    'link6': {'link6': [1, 2]},
    'link7': {'link7_rot90': [0, 1]},
    'gripper_camera': {'Camera pincopen u20cam': [0, 1]},
}
PLATES = {
    'pincopen/Top_Plate': [6],
    'pincopen/Bottom_Plate': [7],
    'pincopen/Tip_Support': [13],
}


def sources(cache):
    cache.mkdir(parents=True, exist_ok=True)
    urls = {'GEM.urdf': GEM+'urdf/GEM.urdf', 'gem-mount-stls.zip': MOUNT}
    for name in NAMES:
        for ext in ['.obj', '.mtl']:
            urls[name+ext] = GEM+'meshes/'+name+ext
    sha = hashlib.sha256()
    for file, url in sorted(urls.items()):
        path = cache / file
        if not path.exists():
            with urllib.request.urlopen(url, timeout=60) as response:
                path.write_bytes(response.read())
        if file != 'gem-mount-stls.zip':
            sha.update(path.read_bytes())
    if sha.hexdigest() != DIGEST:
        raise ValueError('GEM sources changed. Check component IDs and dimensions before rebuilding.')
    with zipfile.ZipFile(cache/'gem-mount-stls.zip') as mount:
        digest = hashlib.sha256()
        for file in MOUNT_FILES:
            digest.update(mount.read(file+'.stl'))
        if digest.hexdigest() != MOUNT_DIGEST:
            raise ValueError('GEM mount files changed. Verify shoulder and camera offsets.')
    return ET.parse(cache/'GEM.urdf')


def obj(path):
    materials = {}
    for line in path.with_suffix('.mtl').read_text().splitlines():
        if line.startswith('newmtl '):
            name = line.split()[1]
        if line.startswith('Kd '):
            materials[name] = tuple(map(float, line.split()[1:]))
    vertices, faces = [], defaultdict(list)
    component = -1
    for line in path.read_text().splitlines():
        if line.startswith('g '):
            component += 1
        elif line.startswith('v '):
            vertices.append(list(map(float, line.split()[1:])))
        elif line.startswith('usemtl '):
            color = materials[line.split()[1]]
        elif line.startswith('f '):
            faces[component, color].append([int(i.split('/')[0])-1 for i in line.split()[1:]])
    return np.array(vertices), {k: np.array(f, dtype=np.int32) for k, f in faces.items()}


def stl(data):
    dtype = [('normal', '<3f'), ('vertices', '<(3,3)f'), ('attribute', '<u2')]
    return np.frombuffer(data, dtype=dtype, offset=84)['vertices'].reshape(-1, 3).astype(float)


def check_prints(directory, name, vertices, faces):
    expected = PLATES if name == 'gripper_pincopen' else SHELLS[name]
    for file, parts in expected.items():
        print_points = stl((directory/(file+'.stl')).read_bytes())
        ids = np.concatenate([f for (i, _), f in faces.items() if i in parts])
        pts = vertices[ids.ravel()]
        if name == 'gripper_pincopen':
            # Individual PincOpen prints are exported in their own coordinate
            # systems. Check dimensions, independent of pose and axis order.
            error = np.max(abs(np.sort(np.ptp(pts, axis=0)) - np.sort(np.ptp(print_points, axis=0))))
        elif name == 'link4':
            error = np.max(abs(np.ptp(pts, axis=0) - np.ptp(print_points, axis=0)[[1, 0, 2]]))
        else:
            def bounds(p):
                return np.array([p.min(0), p.max(0)])
            error = np.max(abs(bounds(pts)-bounds(print_points)))
        print(f'{file} → {name} envelope difference {error:.4f} mm')
        if error > .05:
            raise ValueError(f'{file} does not match this GEM release')


def gripper(component, points):
    # Four-bar linkage. Normalize the asymmetric open assembly to straight
    # 40 mm rods and 40 mm jaw gap. Rotate each arm about its own bearing.
    for side, jaw, inner, outer, distance in [
        (-1, {2, *range(13, 19), 33, 34, 39, 58}, 48, 11, 12.945),
        (1, {3, 9, *range(19, 25), 45, 55, 62}, 8, 50, 14.565),
    ]:
        if component in jaw:
            return 'jaw', side, 0, points+[0, -side*distance, np.sqrt(40**2-distance**2)-40]
        if component in (inner, outer):
            pivot = side * (32.5 if component == inner else 44)
            z = -68.6
            s = -side*distance/40
            c = np.sqrt(1-s*s)
            offset = [0, pivot, z]
            rotated = (points-offset) @ np.array([[1, 0, 0], [0, c, s], [0, -s, c]])
            return 'rod', side, pivot/1000, rotated+offset
    return 'palm', 0, 0, points


def compact(points, faces, ratio):
    """Reduce each solid separately, avoiding loss of thin rods and hardware."""
    used, ids = np.unique(faces.ravel(), return_inverse=True)
    v, f = points[used], ids.reshape(-1, 3).astype(np.int32)
    target = max(120, round(len(f)*ratio))
    if len(f) > target:
        v, f = fast_simplification.simplify(v, f, target_count=target)
    return v[f]


def meshes(cache, prints, urdf):
    chunks = defaultdict(list)
    for name in NAMES:
        v, faces = obj(cache/(name+'.obj'))
        if prints:
            check_prints(prints, name, v, faces)
        # URDF visuals are in millimetres. The gripper has an extra fixed
        # +90 degree pitch joint. Use exact right-angle permutations.
        if name.startswith('gripper'):
            if name == 'gripper_camera':
                v = v[:, [2, 0, 1]] + [-14.983, 11.181, 10.174]
            v = v[:, [2, 1, 0]] * [1, 1, -1]
            link = 7
        else:
            link = 0 if name == 'base_link' else int(name[-1])
            origin = urdf.find(f'link[@name="{name}"]/visual/origin')
            v += np.fromstring(origin.get('xyz'), sep=' ')*1000
        for (i, color), f in faces.items():
            part, side, pivot, points = 'body', 0, 0, v
            if name == 'gripper_camera':
                part = 'camera'
            if name == 'gripper_pincopen':
                part, side, pivot, points = gripper(i, v)
            # Keep most of the print detail. Spend fewer triangles on the
            # actuator internals and threaded fasteners inside the housing.
            printed = any(i in ids for ids in SHELLS.get(name, {}).values())
            ratio = .72 if printed or part in ('rod', 'jaw') else .16
            chunks[link, part, side, pivot, color].append(compact(points, f, ratio))
    with zipfile.ZipFile(cache/'gem-mount-stls.zip') as mount:
        for file in MOUNT_FILES:
            pts = stl(mount.read(file+'.stl'))
            # The stand's X axis is vertical. Centre the shoulder at 555.685
            # mm and place the mounting face at the base link's Y origin.
            pts = pts[:, [2, 1, 0]] * [1, -1, 1]
            pts += [0, 5.965, -300 if file == 'mount_base' else -194.315]
            v, f = np.unique(pts, axis=0, return_inverse=True)
            part = 'headMount' if file.startswith('u20') else 'stand'
            chunks[0, part, 0, 0, (.96, .96, .95)].append(compact(v, f.reshape(-1, 3), .36))
    # 30 mm square aluminium tube between the two printed sockets.
    tube = []
    for i in range(4):
        a, b = [(-15, -15), (15, -15), (15, 15), (-15, 15), (-15, -15)][i:i+2]
        tube.extend([(*a, -222), (*b, -222), (*b, 173), (*a, -222), (*b, 173), (*a, 173)])
    chunks[0, 'stand', 0, 0, (.65, .69, .73)].append(np.array(tube).reshape(-1, 3, 3)+[0, 5.965, 0])
    return chunks


def pack(tris):
    """Recompute normals, keeping creases over 35 degrees sharp."""
    xyz = np.rint(tris*100)
    if np.max(abs(xyz)) > 32767:
        raise ValueError('vertex exceeds fixed-point range')
    a, b, c = xyz.transpose(1, 0, 2)
    normals = np.cross(b-a, c-a)
    length = np.linalg.norm(normals, axis=1)
    valid = length > 0
    pos = xyz[valid].reshape(-1, 3).astype('<i2')
    normals = np.repeat(normals[valid]/length[valid, None], 3, axis=0)
    _, ids, counts = np.unique(pos, axis=0, return_inverse=True, return_counts=True)
    order = np.argsort(ids)
    start = np.cumsum(counts)-counts
    smooth = np.zeros_like(normals)
    for i in range(max(counts)):
        rows = np.flatnonzero(counts[ids] > i)
        nearby = normals[order[start[ids[rows]] + i]]
        use = np.sum(normals[rows] * nearby, axis=1) > .819152
        smooth[rows[use]] += nearby[use]
    smooth /= np.linalg.norm(smooth, axis=1)[:, None]
    words = np.column_stack((pos, np.rint(smooth*32767))).astype('<i2')
    data, indices = np.unique(words, axis=0, return_inverse=True)
    if len(data) > 65535:
        raise ValueError('Group exceeds WebGL 16-bit index range')
    return data, indices.astype('<u2')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arm-stls', type=Path)
    parser.add_argument('--sources', type=Path, default=ROOT/'build/gem-sources')
    parser.add_argument('--output', type=Path, default=ROOT/'www/gem.bin')
    args = parser.parse_args()
    urdf = sources(args.sources)
    groups, payload = [], bytearray()
    # LE uint32 padded JSON length, JSON, then each group in order:
    # int16[vertices,6] (XYZ in 10 µm units, signed normalized XYZ normals),
    # followed by uint16[indices] triangles local to this group.
    for key, solids in meshes(args.sources, args.arm_stls, urdf).items():
        link, part, side, pivot, color = key
        data, indices = pack(np.concatenate(solids))
        groups.append(dict(link=link, part=part, side=side, pivot=pivot, color=color,
                           vertices=len(data), indices=len(indices)))
        payload.extend(data.tobytes())
        payload.extend(indices.tobytes())
    header = json.dumps(dict(version=1, scale=1e-5, groups=groups), separators=(',', ':')).encode()
    header += b' ' * (-len(header) % 4)
    size = args.output.write_bytes(struct.pack('<I', len(header))+header+payload)
    print(f'{len(groups)} groups, {sum(g["indices"] for g in groups)//3} triangles, {size} bytes')


if __name__ == '__main__':
    main()
