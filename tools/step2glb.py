"""Convert a KiCad / CAD STEP file into a web-ready .glb for the site's 3D viewer.

    pip install cascadio
    python tools/step2glb.py "projects/USB2Optical-Converter/v3.21_test.step" "projects/USB2Optical-Converter/U2O board.glb"

Then embed it in the project note with  ![[U2O board.glb|caption]]

What it fixes on top of the raw OpenCascade export:
  * Orientation: STEP is Z-up, glTF is Y-up. A rotation on the root node lays the board flat.
  * Materials: the export leaves metallicFactor unset, and glTF defaults that to 1.0, so every
    part renders as dark metal. Light grey / gold parts (pins, pads, copper) stay metallic and
    everything else (plastic bodies, solder mask, silkscreen) becomes non-metal.
"""
import json
import struct
import sys
import tempfile
import os

import cascadio


def read_glb(path):
    data = open(path, 'rb').read()
    json_len = struct.unpack('<I', data[12:16])[0]
    gltf = json.loads(data[20:20 + json_len])
    rest = data[20 + json_len:]  # BIN chunk header + payload, kept as-is
    return gltf, rest


def write_glb(path, gltf, rest):
    js = json.dumps(gltf, separators=(',', ':')).encode('utf-8')
    js += b' ' * (-len(js) % 4)  # JSON chunk must be 4-byte aligned, padded with spaces
    total = 12 + 8 + len(js) + len(rest)
    with open(path, 'wb') as f:
        f.write(struct.pack('<4sII', b'glTF', 2, total))
        f.write(struct.pack('<I4s', len(js), b'JSON'))
        f.write(js)
        f.write(rest)


def is_metal(rgb):
    # baseColorFactor is linear. Bright, low-blue colours are tin, gold or copper finishes.
    r, g, b = rgb
    return max(r, g, b) > 0.35 and b <= max(r, g)


def main(step_path, glb_path, tol=0.01):
    with tempfile.TemporaryDirectory() as tmp:
        raw = os.path.join(tmp, 'raw.glb')
        cascadio.step_to_glb(step_path, raw, tol_linear=tol, tol_angular=0.5)
        gltf, rest = read_glb(raw)

    # Z-up -> Y-up: rotate -90 degrees about X on every scene root.
    for scene in gltf['scenes']:
        for idx in scene['nodes']:
            node = gltf['nodes'][idx]
            if 'matrix' in node:
                raise SystemExit('root node has a matrix; add the rotation by hand')
            node['rotation'] = [-0.7071068, 0.0, 0.0, 0.7071068]

    for mat in gltf.get('materials', []):
        pbr = mat.setdefault('pbrMetallicRoughness', {})
        rgb = pbr.get('baseColorFactor', [1, 1, 1, 1])[:3]
        translucent = mat.get('alphaMode') == 'BLEND'
        if is_metal(rgb) and not translucent:
            pbr['metallicFactor'], pbr['roughnessFactor'] = 0.85, 0.35
        else:
            pbr['metallicFactor'], pbr['roughnessFactor'] = 0.0, 0.55

    write_glb(glb_path, gltf, rest)
    print(f'wrote {glb_path}  ({os.path.getsize(glb_path) / 1e6:.2f} MB, '
          f'{len(gltf.get("meshes", []))} meshes, {len(gltf.get("materials", []))} materials)')


if __name__ == '__main__':
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 0.01)
