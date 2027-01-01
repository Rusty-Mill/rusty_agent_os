"""Create a new, empty M1 test volume. Never open an existing path for writing."""
import argparse
from pathlib import Path
import struct
import zlib

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('image', type=Path)
kinds=parser.add_mutually_exclusive_group()
kinds.add_argument('--objects', action='store_true')
kinds.add_argument('--files', action='store_true')
kinds.add_argument('--workspace', action='store_true')
kinds.add_argument('--snapshots', action='store_true')
args = parser.parse_args()
if args.snapshots:
    args.workspace = True
volume = bytearray((32 if args.files or args.workspace else 16) * 512)
volume[:8] = b'RAOSWSP1' if args.workspace else b'RAOSFIL1' if args.files else b'RAOSOBJ1' if args.objects else b'RAOSVOL1'
if args.snapshots:
    volume = bytearray(128 * 512)
    volume[:8] = b'RAOSWSP2'
for area, lba in enumerate((1,) if args.objects or args.files or args.workspace else (1, 5), 1):
    for offset, magic in enumerate((b'DAT1', b'END1')):
        block = (lba + offset) * 512
        struct.pack_into('<4sII', volume, block, magic, area, 1)
        struct.pack_into('<I', volume, block+508, zlib.crc32(volume[block:block+508]))
if args.workspace:
    pos = 21 * 512
    volume[pos:pos+4] = b'GEN1'
    struct.pack_into('<I', volume, pos+508, zlib.crc32(volume[pos:pos+508]))
with args.image.open('xb') as stream:
    stream.write(volume)
