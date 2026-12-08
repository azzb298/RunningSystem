"""Generate small transparent native PNG icons, with no third-party dependencies."""
from pathlib import Path
import math
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1] / 'src/assets/icons'
ROOT.mkdir(parents=True, exist_ok=True)
# Strokes are authored on a 24-unit grid. Four samples per pixel keep edges smooth.
ICONS = {
    'run': [[(15, 7), (11, 11), (7, 9), (4, 12)], [(11, 11), (14, 15), (12, 21)], [(13, 9), (17, 12), (21, 11)], [(11, 13), (8, 17), (3, 17)]],
    'person': [[(4, 21), (4, 18), (5, 16), (8, 14), (16, 14), (19, 16), (20, 18), (20, 21)]],
    'spark': [[(12, 2), (14.5, 9.5), (22, 12), (14.5, 14.5), (12, 22), (9.5, 14.5), (2, 12), (9.5, 9.5), (12, 2)]],
    'plan': [[(8, 4), (5, 4), (5, 21), (20, 21), (20, 4), (16, 4)], [(9, 3), (16, 3), (16, 7), (9, 7), (9, 3)], [(9, 12), (16, 12)], [(9, 16), (14, 16)]],
    'history': [[(3, 4), (3, 9), (8, 9)], [(12, 7), (12, 12), (16, 14)]],
    'settings': [[(3, 6), (21, 6)], [(3, 12), (21, 12)], [(3, 18), (21, 18)]],
    'chevron': [[(9, 5), (16, 12), (9, 19)]],
    'pin': [[(12, 22), (5, 12), (4, 8), (6, 4), (9, 2), (15, 2), (18, 4), (20, 8), (19, 12), (12, 22)]],
    'heart': [[(12, 21), (3, 12), (2, 7), (5, 3), (9, 3), (12, 6), (15, 3), (19, 3), (22, 7), (21, 12), (12, 21)]],
    'lock': [[(5, 10), (19, 10), (19, 21), (5, 21), (5, 10)], [(8, 10), (8, 6), (9, 3), (15, 3), (16, 6), (16, 10)], [(12, 14), (12, 17)]],
}
CIRCLES = {'run': [(17, 3.5, 2)], 'person': [(12, 7, 4)], 'pin': [(12, 8, 2.5)], 'history': [(12, 12, 9)], 'settings': [(8, 6, 2), (16, 12, 2), (10, 18, 2)]}

def distance(x, y, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((x-a[0])*dx + (y-a[1])*dy)/(dx*dx+dy*dy)))
    return math.hypot(x-a[0]-t*dx, y-a[1]-t*dy)

def png(name, color):
    width = 72
    rgb = bytes.fromhex(color)
    rows = bytearray()
    segments = [(a, b) for path in ICONS[name] for a, b in zip(path, path[1:])]
    for iy in range(width):
        rows.append(0)
        for ix in range(width):
            hits = 0
            for sy in (.125, .375, .625, .875):
                for sx in (.125, .375, .625, .875):
                    x, y = (ix+sx)/3, (iy+sy)/3
                    line = any(distance(x,y,a,b) <= .85 for a,b in segments)
                    circle = any(abs(math.hypot(x-cx,y-cy)-r) <= .85 for cx,cy,r in CIRCLES.get(name, []))
                    hits += line or circle
            rows.extend(rgb + bytes([round(255*hits/16)]))
    def chunk(kind, data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',width,width,8,6,0,0,0))+chunk(b'IDAT',zlib.compress(rows))+chunk(b'IEND',b'')

for name in ICONS:
    for tone, color in {'gray':'767680','green':'167d3e'}.items():
        (ROOT/f'{name}-{tone}.png').write_bytes(png(name,color))
print(f'Generated {len(ICONS)*2} PNG icons in {ROOT.name}/')
