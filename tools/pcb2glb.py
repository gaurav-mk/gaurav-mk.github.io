"""Prepare a KiCad 3D export for the site's 3D viewer.

    pip install trimesh scipy networkx        (and cascadio for STEP input)
    python tools/pcb2glb.py "board.glb" "projects/<slug>/<name>.glb"     # KiCad File -> Export -> GLB
    python tools/pcb2glb.py "board.step" "projects/<slug>/<name>.glb"    # or a STEP export

Then embed it with  ![[<name>.glb|label]]  or list it as "model" in projects.json.

What it does to the export:
  * STEP input is meshed with OpenCascade (cascadio) and turned Z-up -> Y-up. KiCad's own GLB is already Y-up.
  * Solder: KiCad exports a bare board, so every plated hole is an open ring. Holes with a pin get
    a solder plug and a fillet on the side the pin sticks out of. Empty vias are filled flush with copper.
    Holes wider than 2.5 mm are taken as mounting holes and left open.
  * Materials: parts that leave metallicFactor unset default to fully metallic in glTF and render
    dark. Light grey / gold finishes stay metallic and everything else becomes non-metal.
  * Size: the per-CAD-face primitives are merged into one per part and colour (the JSON shrinks from
    megabytes to kilobytes and the browser makes ~100 draw calls instead of thousands), then positions
    become 16-bit, normals 8-bit and indices 16-bit where they fit (KHR_mesh_quantization, read
    natively by three.js). Same triangles, sub-micron position error.
"""
import json
import os
import struct
import sys
import tempfile

import numpy as np
import trimesh
from scipy.spatial import ConvexHull

LAYER_TAGS = ('_PCB', '_copper', '_soldermask', '_silkscreen', '_paste')
MOUNTING_HOLE = 2.5e-3   # holes wider than this stay open
PAD_SCALE = 1.5          # solder fillet footprint relative to the drill hole
FILLET_HEIGHT = 0.45e-3


# ----------------------------------------------------------------- GLB I/O
def read_glb(path):
    data = open(path, 'rb').read()
    jlen = struct.unpack('<I', data[12:16])[0]
    gltf = json.loads(data[20:20 + jlen])
    blen = struct.unpack('<I', data[20 + jlen:24 + jlen])[0]
    return gltf, bytearray(data[28 + jlen:28 + jlen + blen])


def write_glb(path, gltf, bin_data):
    bin_data = bytes(bin_data) + b'\0' * (-len(bin_data) % 4)
    gltf['buffers'][0]['byteLength'] = len(bin_data)
    js = json.dumps(gltf, separators=(',', ':')).encode('utf-8')
    js += b' ' * (-len(js) % 4)
    with open(path, 'wb') as f:
        f.write(struct.pack('<4sII', b'glTF', 2, 12 + 8 + len(js) + 8 + len(bin_data)))
        f.write(struct.pack('<I4s', len(js), b'JSON') + js)
        f.write(struct.pack('<I4s', len(bin_data), b'BIN\0') + bin_data)


def add_primitive(gltf, bin_data, pos, nrm, idx, material):
    """Append one indexed triangle primitive to the BIN chunk; returns the primitive dict."""
    def view(arr, target):
        while len(bin_data) % 4:
            bin_data.append(0)
        off = len(bin_data)
        bin_data.extend(arr.tobytes())
        gltf['bufferViews'].append({'buffer': 0, 'byteOffset': off, 'byteLength': arr.nbytes, 'target': target})
        return len(gltf['bufferViews']) - 1

    def accessor(arr, ctype, typ, target, minmax=False):
        acc = {'bufferView': view(arr, target), 'componentType': ctype, 'count': len(arr), 'type': typ}
        if minmax:
            acc['min'], acc['max'] = arr.min(0).tolist(), arr.max(0).tolist()
        gltf['accessors'].append(acc)
        return len(gltf['accessors']) - 1

    return {
        'attributes': {
            'POSITION': accessor(pos.astype(np.float32), 5126, 'VEC3', 34962, True),
            'NORMAL': accessor(nrm.astype(np.float32), 5126, 'VEC3', 34962),
        },
        'indices': accessor(idx.astype(np.uint32).ravel(), 5125, 'SCALAR', 34963),
        'material': material,
    }


# ----------------------------------------------------------------- solder geometry
class Builder:
    def __init__(self):
        self.pos, self.nrm, self.idx, self.n = [], [], [], 0

    def _add(self, p, nn, tris):
        self.pos.append(p); self.nrm.append(nn); self.idx.append(np.asarray(tris) + self.n); self.n += len(p)

    def cap(self, poly, c, y, up):
        """Flat polygon at height y facing +y (up) or -y."""
        k = len(poly)
        p = np.vstack([[c[0], y, c[1]], np.column_stack([poly[:, 0], np.full(k, y), poly[:, 1]])])
        nn = np.tile([0, 1 if up else -1, 0], (k + 1, 1))
        self._add(p, nn, [[0, 1 + i, 1 + (i + 1) % k] for i in range(k)])

    def band(self, poly, c, s0, y0, s1, y1):
        """Side wall between the outline scaled by s0 at y0 and by s1 at y1 (smooth around)."""
        k = len(poly)
        rad = poly - c
        r0, r1 = c + rad * s0, c + rad * s1
        p = np.vstack([np.column_stack([r0[:, 0], np.full(k, y0), r0[:, 1]]),
                       np.column_stack([r1[:, 0], np.full(k, y1), r1[:, 1]])])
        dirs = rad / np.maximum(np.linalg.norm(rad, axis=1, keepdims=True), 1e-12)
        dr = np.linalg.norm(rad, axis=1) * (s1 - s0)
        n2 = np.column_stack([dirs[:, 0] * (y1 - y0), -dr * np.sign(y1 - y0), dirs[:, 1] * (y1 - y0)])
        n2 *= np.sign(y1 - y0)
        n2 /= np.maximum(np.linalg.norm(n2, axis=1, keepdims=True), 1e-12)
        tris = []
        for i in range(k):
            j = (i + 1) % k
            tris += [[i, j, k + j], [i, k + j, k + i]]
        self._add(p, np.vstack([n2, n2]), tris)

    def arrays(self):
        return np.vstack(self.pos), np.vstack(self.nrm), np.vstack(self.idx)


def in_hull(points, poly):
    """Points (N,2) inside a convex CCW polygon (K,2)."""
    inside = np.ones(len(points), bool)
    for a, b in zip(poly, np.roll(poly, -1, 0)):
        inside &= (b[0] - a[0]) * (points[:, 1] - a[1]) - (b[1] - a[1]) * (points[:, 0] - a[0]) >= 0
    return inside


def add_solder(glb_path, gltf, bin_data):
    mesh_mat = {m['name']: m['primitives'][0].get('material') for m in gltf['meshes'] if m.get('name')}
    board_mats = {v for k, v in mesh_mat.items() if k.endswith('_PCB')}
    copper_mats = {v for k, v in mesh_mat.items() if k.endswith('_copper')}
    layer_mats = {v for k, v in mesh_mat.items() if k.endswith(LAYER_TAGS)}
    if not board_mats:
        print('no *_PCB board mesh found, skipping solder')
        return
    names = [m.get('name') for m in gltf['materials']]

    scene = trimesh.load(glb_path, process=False)
    parts = scene.dump(concatenate=False)

    def mat_index(m):
        name = getattr(m.visual.material, 'name', None)
        return names.index(name) if name in names else None

    board = trimesh.util.concatenate([m for m in parts if mat_index(m) in board_mats])
    board.merge_vertices()
    copper = [m for m in parts if mat_index(m) in copper_mats]
    y_lo, y_hi = board.bounds[:, 1]
    if copper:
        cb = trimesh.util.concatenate(copper).bounds[:, 1]
        y_lo, y_hi = min(y_lo, cb[0]), max(y_hi, cb[1])
    y_lo, y_hi = y_lo - 2e-6, y_hi + 2e-6  # just proud of the pads, so no z-fighting
    comp = np.vstack([m.vertices for m in parts if mat_index(m) not in layer_mats] or [np.zeros((0, 3))])

    walls = board.submesh([np.where(np.abs(board.face_normals[:, 1]) < 0.2)[0]], append=True)
    walls.merge_vertices()
    solder, vias = Builder(), Builder()
    counts = {'pin': 0, 'via': 0, 'open': 0}
    for ring in walls.split(only_watertight=False):
        pts = ring.vertices[:, [0, 2]]
        size = pts.max(0) - pts.min(0)
        if size.max() > MOUNTING_HOLE:
            if size.max() < 0.02:  # not the board outline
                counts['open'] += 1
            continue
        poly = pts[ConvexHull(pts).vertices]
        c = poly.mean(0)
        near = comp[in_hull(comp[:, [0, 2]], c + (poly - c) * 0.98)]
        below, above = near[near[:, 1] < y_lo], near[near[:, 1] > y_hi]
        if len(below) or len(above):
            counts['pin'] += 1
            solder.band(poly, c, 0.96, y_lo, 0.96, y_hi)  # plug, just inside the barrel to avoid z-fighting
            # full fillet on the side the pin sticks out of, a thin meniscus on the part side
            out_bottom = len(below) > 0
            for y0, sgn in ((y_lo, -1), (y_hi, 1)):
                h = FILLET_HEIGHT if (sgn < 0) == out_bottom else FILLET_HEIGHT * 0.3
                ym = y0 + sgn * h * 0.35
                yt = y0 + sgn * h
                solder.cap(c + (poly - c) * PAD_SCALE, c, y0, sgn > 0)
                solder.band(poly, c, PAD_SCALE, y0, 0.95, ym)
                solder.band(poly, c, 0.95, ym, 0.62, yt)
                solder.cap(c + (poly - c) * 0.62, c, yt, sgn > 0)
        else:
            counts['via'] += 1
            vias.cap(poly, c, y_hi, True)
            vias.cap(poly, c, y_lo, False)
            vias.band(poly, c, 0.96, y_lo, 0.96, y_hi)

    gltf['materials'].append({'name': 'solder', 'doubleSided': True, 'pbrMetallicRoughness': {
        'baseColorFactor': [0.78, 0.78, 0.8, 1.0], 'metallicFactor': 0.9, 'roughnessFactor': 0.28}})
    prims = []
    if solder.n:
        prims.append(add_primitive(gltf, bin_data, *solder.arrays(), len(gltf['materials']) - 1))
    if vias.n:
        prims.append(add_primitive(gltf, bin_data, *vias.arrays(), sorted(copper_mats)[0] if copper_mats else len(gltf['materials']) - 1))
    if prims:
        gltf['meshes'].append({'name': 'solder', 'primitives': prims})
        gltf['nodes'].append({'name': 'solder', 'mesh': len(gltf['meshes']) - 1})
        gltf['scenes'][gltf.get('scene', 0)]['nodes'].append(len(gltf['nodes']) - 1)
    print(f"solder: {counts['pin']} pin holes soldered, {counts['via']} vias filled, {counts['open']} mounting holes left open")


# ----------------------------------------------------------------- materials
def fix_materials(gltf):
    for mat in gltf.get('materials', []):
        pbr = mat.setdefault('pbrMetallicRoughness', {})
        if 'metallicFactor' in pbr:
            continue
        r, g, b = pbr.get('baseColorFactor', [1, 1, 1, 1])[:3]  # linear
        if max(r, g, b) > 0.35 and b <= max(r, g) and mat.get('alphaMode') != 'BLEND':
            pbr['metallicFactor'], pbr['roughnessFactor'] = 0.85, 0.35   # tin, gold, copper finishes
        else:
            pbr['metallicFactor'], pbr['roughnessFactor'] = 0.0, 0.55    # plastic, mask, silkscreen


# ----------------------------------------------------------------- size: KHR_mesh_quantization
COMPONENTS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
DTYPES = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}


def read_accessor(gltf, bin_data, idx):
    acc = gltf['accessors'][idx]
    view = gltf['bufferViews'][acc['bufferView']]
    dtype = np.dtype(DTYPES[acc['componentType']])
    n = COMPONENTS[acc['type']]
    start = view.get('byteOffset', 0) + acc.get('byteOffset', 0)
    stride = view.get('byteStride', 0) or dtype.itemsize * n
    raw = np.frombuffer(bytes(bin_data), dtype=np.uint8, count=stride * (acc['count'] - 1) + dtype.itemsize * n, offset=start)
    rows = np.lib.stride_tricks.as_strided(raw, shape=(acc['count'], dtype.itemsize * n), strides=(stride, 1))
    return np.ascontiguousarray(rows).view(dtype).reshape(acc['count'], n)


def merge_primitives(gltf, bin_data):
    """One primitive per (mesh, material) instead of one per CAD face.

    The OpenCascade exporter writes every B-rep face as its own primitive, so a board has thousands
    of them: the JSON gets bigger than the geometry and the browser makes one draw call per face.
    Meshes that pointed at the same faces (repeated footprints) keep sharing the merged result.
    Returns a fresh BIN holding only the merged float geometry.
    """
    prims = [p for m in gltf['meshes'] for p in m['primitives']]
    if any(p.get('mode', 4) != 4 or 'indices' not in p or set(p['attributes']) - {'POSITION', 'NORMAL'}
           for p in prims) or len({'NORMAL' in p['attributes'] for p in prims}) > 1:
        print('merge: skipped (non-triangle or textured primitives)')
        return bin_data
    out, views, accessors, cache = bytearray(), [], [], {}

    def put(arr, typ, ctype, target, minmax=False):
        while len(out) % 4:
            out.append(0)
        views.append({'buffer': 0, 'byteOffset': len(out), 'byteLength': arr.nbytes, 'target': target})
        out.extend(arr.tobytes())
        acc = {'bufferView': len(views) - 1, 'componentType': ctype, 'count': len(arr), 'type': typ}
        if minmax:
            acc['min'], acc['max'] = arr.min(0).tolist(), arr.max(0).tolist()
        accessors.append(acc)
        return len(accessors) - 1

    before = len(prims)
    for mesh in gltf['meshes']:
        by_mat = {}
        for p in mesh['primitives']:
            by_mat.setdefault(p.get('material'), []).append(p)
        merged = []
        for mat, group in by_mat.items():
            key = (mat, tuple((p['attributes']['POSITION'], p['attributes'].get('NORMAL'), p['indices']) for p in group))
            if key not in cache:
                pos, nrm, idx, base = [], [], [], 0
                for p in group:
                    v = read_accessor(gltf, bin_data, p['attributes']['POSITION']).astype(np.float32)
                    pos.append(v)
                    if 'NORMAL' in p['attributes']:
                        nrm.append(read_accessor(gltf, bin_data, p['attributes']['NORMAL']).astype(np.float32))
                    idx.append(read_accessor(gltf, bin_data, p['indices']).ravel().astype(np.uint32) + base)
                    base += len(v)
                attrs = {'POSITION': put(np.vstack(pos), 'VEC3', 5126, 34962, True)}
                if nrm:
                    attrs['NORMAL'] = put(np.vstack(nrm), 'VEC3', 5126, 34962)
                prim = {'attributes': attrs, 'indices': put(np.concatenate(idx), 'SCALAR', 5125, 34963)}
                if mat is not None:
                    prim['material'] = mat
                cache[key] = prim
            merged.append(dict(cache[key]))
        mesh['primitives'] = merged
    gltf['accessors'], gltf['bufferViews'] = accessors, views
    print(f'merge: {before} primitives -> {sum(len(m["primitives"]) for m in gltf["meshes"])}')
    return out


def quantize(gltf, bin_data):
    """Rewrite the buffer with 16-bit positions, 8-bit normals and 16-bit indices where they fit.

    Positions are stored relative to each mesh's own bounding box (centre + uniform scale, so normals stay
    correct), and the node that draws the mesh gets a child carrying that dequantization transform.
    About half the size, with sub-micron position error on a board-sized model.
    """
    if gltf.get('images') or any('sparse' in a for a in gltf['accessors']):
        print('quantize: skipped (textures or sparse accessors)')
        return bin_data
    # Meshes that share a POSITION accessor (repeated footprints) must share one transform,
    # so group them first and fit the box over the whole group.
    parent = list(range(len(gltf['meshes'])))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    owner = {}
    for mi, mesh in enumerate(gltf['meshes']):
        for prim in mesh['primitives']:
            a = prim['attributes']['POSITION']
            if a in owner:
                parent[find(mi)] = find(owner[a])
            owner.setdefault(a, mi)
    groups = {}
    for mi in range(len(gltf['meshes'])):
        groups.setdefault(find(mi), []).append(mi)

    roles, mesh_q = {}, {}
    for members in groups.values():
        pos = sorted({p['attributes']['POSITION'] for mi in members for p in gltf['meshes'][mi]['primitives']})
        pts = np.vstack([read_accessor(gltf, bin_data, a) for a in pos]).astype(np.float64)
        lo, hi = pts.min(0), pts.max(0)
        box = ((lo + hi) / 2, max((hi - lo).max() / 2, 1e-9))
        for mi in members:
            mesh_q[mi] = box
    for mi, mesh in enumerate(gltf['meshes']):
        for p in mesh['primitives']:
            roles[p['attributes']['POSITION']] = ('pos', mi)
            if 'NORMAL' in p['attributes']:
                roles[p['attributes']['NORMAL']] = ('nrm', mi)
            if 'indices' in p:
                roles[p['indices']] = ('idx', mi)

    out, views = bytearray(), []

    def put(arr, stride=None, target=None):
        while len(out) % 4:
            out.append(0)
        view = {'buffer': 0, 'byteOffset': len(out), 'byteLength': arr.nbytes}
        if stride:
            view['byteStride'] = stride
        if target:
            view['target'] = target
        out.extend(arr.tobytes())
        views.append(view)
        return len(views) - 1

    for ai, acc in enumerate(gltf['accessors']):
        data = read_accessor(gltf, bin_data, ai)
        role, mi = roles.get(ai, (None, None))
        for k in ('byteOffset', 'normalized'):
            acc.pop(k, None)
        if role == 'pos':
            c, s = mesh_q[mi]
            q = np.clip(np.round((data - c) / s * 32767), -32767, 32767).astype(np.int16)
            acc.update(bufferView=put(np.hstack([q, np.zeros((len(q), 1), np.int16)]), 8, 34962),
                       componentType=5122, normalized=True,
                       min=q.min(0).tolist(), max=q.max(0).tolist())  # raw ints, as three.js expects
        elif role == 'nrm':
            n = data / np.maximum(np.linalg.norm(data, axis=1, keepdims=True), 1e-12)
            q = np.round(n * 127).astype(np.int8)
            acc.update(bufferView=put(np.hstack([q, np.zeros((len(q), 1), np.int8)]), 4, 34962),
                       componentType=5120, normalized=True)
        elif role == 'idx' and data.max() < 65536:
            acc.update(bufferView=put(data.astype(np.uint16).ravel(), None, 34963), componentType=5123)
        else:
            target = 34963 if acc['type'] == 'SCALAR' else 34962
            acc['bufferView'] = put(data, None, target)

    gltf['bufferViews'] = views
    # each node that drew a quantized mesh now holds a child with the dequantization transform
    for ni in range(len(gltf['nodes'])):  # range is fixed up front, so the new children aren't revisited
        node = gltf['nodes'][ni]
        mi = node.get('mesh')
        if mi in mesh_q:
            c, s = mesh_q[mi]
            del node['mesh']
            gltf['nodes'].append({'mesh': mi, 'translation': c.tolist(), 'scale': [s, s, s]})
            node.setdefault('children', []).append(len(gltf['nodes']) - 1)
    for key in ('extensionsUsed', 'extensionsRequired'):
        gltf[key] = sorted(set(gltf.get(key, [])) | {'KHR_mesh_quantization'})
    print(f'quantize: {len(mesh_q)} of {len(gltf["meshes"])} meshes packed')
    return out


# ----------------------------------------------------------------- main
def main(src, dst):
    with tempfile.TemporaryDirectory() as tmp:
        work = os.path.join(tmp, 'work.glb')
        if src.lower().endswith(('.step', '.stp')):
            import cascadio
            cascadio.step_to_glb(src, work, tol_linear=0.01, tol_angular=0.5)
            gltf, bin_data = read_glb(work)
            for idx in gltf['scenes'][gltf.get('scene', 0)]['nodes']:  # STEP is Z-up, glTF is Y-up
                gltf['nodes'][idx]['rotation'] = [-0.7071068, 0.0, 0.0, 0.7071068]
        else:
            gltf, bin_data = read_glb(src)
        extras = gltf.setdefault('asset', {}).setdefault('extras', {})
        if extras.get('prepared_for_site'):
            raise SystemExit(f'{src} was already prepared by this tool; run it on the original export')
        write_glb(work, gltf, bin_data)  # oriented copy for the hole search

        add_solder(work, gltf, bin_data)
        fix_materials(gltf)
        bin_data = merge_primitives(gltf, bin_data)
        bin_data = quantize(gltf, bin_data)
        extras['prepared_for_site'] = True
        write_glb(dst, gltf, bin_data)
    print(f'wrote {dst} ({os.path.getsize(dst) / 1e6:.2f} MB)')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
