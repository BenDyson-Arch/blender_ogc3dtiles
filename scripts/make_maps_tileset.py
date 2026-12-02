# python scripts/make_maps_tileset.py <out dir>
#
# A small 3D Tiles tileset whose tiles have a base colour, a normal map, a metallic-roughness map and an emissive
# map (one tile in five only a normal map), with factors that change from tile to tile: no tileset of the library
# has such maps, and the tile pool handles them (Performance, "Tiles with normal, metallic-roughness and emissive
# maps"). 1 root tile, 16 children, 256 leaves, REPLACE, placed over Rome (41.9022 N, 12.4539 E, 60 m); each tile
# is a GLB with a 17 x 17 grid and 256 px textures of its own. Serve the folder (python -m http.server) and add
# http://127.0.0.1:<port>/tileset.json as a tileset. Needs numpy and Pillow.
import io, json, math, os, struct, sys
import numpy as np
from PIL import Image

OUT = sys.argv[1]; os.makedirs(OUT, exist_ok=True)
SIZE = 800.0; LAT, LON, H = 41.9022, 12.4539, 60.0
rng = np.random.default_rng(7)


def enu_to_ecef(lat, lon, h):
    a, f = 6378137.0, 1 / 298.257223563; e2 = f * (2 - f)
    la, lo = math.radians(lat), math.radians(lon)
    n = a / math.sqrt(1 - e2 * math.sin(la) ** 2)
    x, y, z = (n + h) * math.cos(la) * math.cos(lo), (n + h) * math.cos(la) * math.sin(lo), (n * (1 - e2) + h) * math.sin(la)
    east = (-math.sin(lo), math.cos(lo), 0.0); north = (-math.sin(la) * math.cos(lo), -math.sin(la) * math.sin(lo), math.cos(la))
    up = (math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la))
    return [*east, 0.0, *north, 0.0, *up, 0.0, x, y, z, 1.0]          # column-major


def height(e, n):
    return 12.0 * np.sin(e / 90.0) * np.cos(n / 70.0) + 4.0 * np.sin((e + n) / 23.0)


def img_bytes(arr, fmt):
    b = io.BytesIO(); Image.fromarray(arr).save(b, fmt, **({"quality": 85} if fmt == "JPEG" else {})); return b.getvalue()


def textures(i, px=256):
    y, x = np.mgrid[0:px, 0:px].astype(np.float32) / px
    hue = (i * 0.137) % 1.0
    base = np.stack([0.5 + 0.4 * np.sin(6.28 * (x * 3 + hue)), 0.5 + 0.4 * np.sin(6.28 * (y * 3 + hue * 2)), 0.6 + 0.3 * np.cos(6.28 * (x + y) * 2)], -1)
    base = (np.clip(base + rng.normal(0, 0.03, base.shape), 0, 1) * 255).astype(np.uint8)
    bump = np.sin(6.28 * x * 8) * np.sin(6.28 * y * 8)
    gx, gy = np.gradient(bump)
    nrm = np.stack([-gx * 6, -gy * 6, np.ones_like(bump)], -1); nrm /= np.linalg.norm(nrm, axis=-1, keepdims=True)
    nrm = ((nrm * 0.5 + 0.5) * 255).astype(np.uint8)
    mr = np.stack([np.zeros_like(x), 0.3 + 0.6 * (np.sin(6.28 * x * 4) > 0), (np.sin(6.28 * y * 4) > 0.5) * 1.0], -1)
    mr = (mr * 255).astype(np.uint8)
    em = np.zeros((px, px, 3), np.float32); em[(np.abs(x - 0.5) < 0.04) | (np.abs(y - 0.5) < 0.04)] = (1.0, 0.6, 0.1)
    return img_bytes(base, "JPEG"), img_bytes(nrm, "PNG"), img_bytes(mr, "PNG"), img_bytes((em * 255).astype(np.uint8), "JPEG")


def glb(e0, n0, size, i, all_maps, n=17):
    u, v = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n))
    e, no = e0 + u * size, n0 + v * size
    up = height(e, no)
    pos = np.stack([e, up, -no], -1).reshape(-1, 3).astype(np.float32)            # glTF is Y up: (east, up, -north)
    d = 0.5
    he = (height(e + d, no) - height(e - d, no)) / (2 * d); hn = (height(e, no + d) - height(e, no - d)) / (2 * d)
    nor = np.stack([-he, np.ones_like(he), hn], -1); nor /= np.linalg.norm(nor, axis=-1, keepdims=True)
    nor = nor.reshape(-1, 3).astype(np.float32)
    uv = np.stack([u, 1 - v], -1).reshape(-1, 2).astype(np.float32)
    idx = []
    for r in range(n - 1):
        for c in range(n - 1):
            a = r * n + c; idx += [a, a + 1, a + n + 1, a, a + n + 1, a + n]
    idx = np.array(idx, np.uint16)
    base, nrm, mr, em = textures(i)
    chunks = [pos.tobytes(), nor.tobytes(), uv.tobytes(), idx.tobytes(), base, nrm] + ([mr, em] if all_maps else [])
    views, blob = [], b""
    for c in chunks:
        pad = (-len(blob)) % 4; blob += b"\0" * pad; views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(c)}); blob += c
    blob += b"\0" * ((-len(blob)) % 4)
    mat = {"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "roughnessFactor": [1.0, 0.6, 0.85][i % 3], "metallicFactor": [1.0, 0.5][i % 2]},
           "normalTexture": {"index": 1, "scale": [1.0, 0.5][(i // 2) % 2]}, "doubleSided": True}
    images = [{"bufferView": 4, "mimeType": "image/jpeg"}, {"bufferView": 5, "mimeType": "image/png"}]
    if all_maps:
        mat["pbrMetallicRoughness"]["metallicRoughnessTexture"] = {"index": 2}
        mat["emissiveTexture"] = {"index": 3}; mat["emissiveFactor"] = [[1, 1, 1], [0.5, 0.2, 0.0]][(i // 4) % 2]
        images += [{"bufferView": 6, "mimeType": "image/png"}, {"bufferView": 7, "mimeType": "image/jpeg"}]
    g = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
         "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2}, "indices": 3, "material": 0}]}],
         "materials": [mat], "textures": [{"source": k, "sampler": 0} for k in range(len(images))], "images": images,
         "samplers": [{"magFilter": 9729, "minFilter": 9987}],
         "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(pos), "type": "VEC3", "min": pos.min(0).tolist(), "max": pos.max(0).tolist()},
                       {"bufferView": 1, "componentType": 5126, "count": len(nor), "type": "VEC3"},
                       {"bufferView": 2, "componentType": 5126, "count": len(uv), "type": "VEC2"},
                       {"bufferView": 3, "componentType": 5123, "count": len(idx), "type": "SCALAR"}],
         "bufferViews": views, "buffers": [{"byteLength": len(blob)}]}
    js = json.dumps(g, separators=(",", ":")).encode(); js += b" " * ((-len(js)) % 4)
    return struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(js) + 8 + len(blob)) + struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(blob), b"BIN\0") + blob


count = [0]


def tile(e0, n0, size, level):
    i = count[0]; count[0] += 1
    name = f"t{level}_{i}.glb"
    open(os.path.join(OUT, name), "wb").write(glb(e0, n0, size, i, all_maps=(i % 5 != 0)))
    t = {"boundingVolume": {"box": [e0 + size / 2, n0 + size / 2, 0, size / 2, 0, 0, 0, size / 2, 0, 0, 0, 20]},
         "geometricError": {0: 32.0, 1: 8.0, 2: 0.0}[level], "refine": "REPLACE", "content": {"uri": name}}
    if level < 2:
        t["children"] = [tile(e0 + a * size / 4, n0 + b * size / 4, size / 4, level + 1) for b in range(4) for a in range(4)]
    return t


root = tile(-SIZE / 2, -SIZE / 2, SIZE, 0)
root["transform"] = enu_to_ecef(LAT, LON, H)
json.dump({"asset": {"version": "1.1"}, "geometricError": 64.0, "root": root}, open(os.path.join(OUT, "tileset.json"), "w"))
print(count[0], "tiles,", sum(os.path.getsize(os.path.join(OUT, f)) for f in os.listdir(OUT)) // 1024, "KB in", OUT)
