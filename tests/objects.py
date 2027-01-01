"""End-to-end object exercises on a disposable, exclusively created disk."""
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import zlib


def exercise(args, boot, events):
    subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'tools/make-store.py'),
                    str(args.store), '--objects'], check=True)
    table = [bytes([41, 8, 0, 3])+b'OBJS'] + [bytes([i, 8, 1, 0])+bytes(4) for i in (83, 96, 97)]
    client = args.consumer.read_bytes()
    header = b'RAOSOPS1'
    base = client.index(header, 8192) + len(header)
    start = (b'N)\0', b'H\1')

    def request(op, name=b'\0\0', arg=0):
        return (op << 24) | (int.from_bytes(name, 'big') << 8) | arg

    def put(name, data, version, update=False):
        script = [(request(2 if update else 1, name, len(data)), 0)]
        for i in range(0, len(data), 3):
            script.append((int.from_bytes(b'\x03' + data[i:i+3].ljust(3, b'\0'), 'big'), 0))
        return script + [(request(4), version)]

    def get(name, data, version, previous=False):
        script = [(request(11 if previous else 10, name), version << 8 | len(data))]
        return script + [(request(7 if previous else 6, name, i), v) for i, v in enumerate(data)]

    def program(name, script):
        assert 0 < len(script) <= 48
        path = args.output / (name+'.elf')
        data = bytearray(client)
        struct.pack_into('<I', data, base, len(script))
        for i, pair in enumerate(script):
            struct.pack_into('<II', data, base+4+8*i, *pair)
        path.write_bytes(data)
        return path

    def run(name, script, slot=1, rows=table):
        path = program(name, script)
        images = [args.provider, path, path, path]
        commands = [start, (bytes([78, rows[slot][0], 0]), b'H\2'), (None, 0.15),
                    (bytes([83, rows[slot][0], 2]), bytes([69, len(script)]))]
        log = boot(name, rows, images, commands)
        seen = events(log)
        calls = [w for s,v,w in seen if s == slot and v == 129 and w >> 60 == 7]
        replies = [w for s,v,w in seen if s == 0 and v == 129 and w >> 60 == 9]
        if calls != [0x7000290100000000 | (i << 48) | op for i,(op,_) in enumerate(script,1)] or replies != [
                0x9000000200000000 | (rows[slot][0] << 40) | (i << 48) | result
                for i,(_,result) in enumerate(script,1)]:
            raise SystemExit('object traffic mismatch: '+name)
        print('PASS:', name)

    payload = secrets.token_bytes(7)
    run('create', put(b'NT', payload, 1))
    run('reboot-read', get(b'NT', payload, 1))

    bad, denied, missing, exists, quota, full, conflict = range(0xfffffff1, 0xfffffff8)
    original = args.store.read_bytes()
    run('private', [(request(op, b'NT'), denied) for op in (1, 2, 6, 8, 9, 10)], 2)
    run('invalid', [(request(1, b'NT'), exists), (request(2, b'XX'), missing),
        (request(1, b'xx'), bad), (request(1, b'XX', 17), bad),
        (request(6, b'NT', 7), bad), (request(1, b'XX', 2), 0),
        (0x03414243, bad), (request(4), conflict)])
    if args.store.read_bytes() != original:
        raise SystemExit('invalid or unauthorized request changed volume')
    longer = bytes([0, 255])+secrets.token_bytes(14)
    run('update', put(b'NT', longer, 2, True))
    updated = args.store.read_bytes()
    run('versions', get(b'NT', longer, 2)+get(b'NT', payload, 1, True))
    run('share', [(request(8, b'NT', 96), 0)])
    run('reader', get(b'NT', longer, 2)+[(request(op, b'NT'), denied)
                                       for op in (2, 7, 8, 9, 11)], 2)
    run('unrelated', [(request(10, b'NT'), denied)], 3)
    run('revoke', [(request(8, b'NT'), 0)])
    revoked = args.store.read_bytes()
    run('revoked-after-reboot', [(request(6, b'NT'), denied)], 2)
    run('empty', put(b'AA', b'', 3)+get(b'AA', b'', 3))
    run('quota', [(request(5), 0x200), (request(1,b'AB', 1), quota)])
    run('second-owner', put(b'BB', b'b', 4)+put(b'CC', b'c', 5), 2)
    run('capacity', [(request(5), 2), (request(1,b'DD',1), full)], 3)
    run('delete', [(request(9,b'NT'),0),(request(5),0x101)])
    run('deleted-after-reboot', [(request(10,b'NT'),missing),(request(11,b'NT'),missing)])
    run('reclaim', put(b'NT', b'new', 6)+[(request(11,b'NT'),missing)], 3)
    run('former-owner', [(request(6,b'NT'),denied)])

    def sector(blob, lba):
        return blob[lba*512:lba*512+512]

    def check_volume(blob, seq):
        lba = 1 if seq % 2 else 3
        pair = [sector(blob, n) for n in (lba, lba+1)]
        for magic, block in zip((b'DAT1', b'END1'), pair):
            if (struct.unpack_from('<4sII', block) != (magic, 1, seq) or any(block[192:508])
                    or zlib.crc32(block[:508]) != struct.unpack_from('<I', block, 508)[0]):
                raise SystemExit('invalid checkpoint')
        if pair[0][4:508] != pair[1][4:508] or any(blob[5*512:]):
            raise SystemExit('different snapshots or out-of-range writes')
        return pair[0]

    block = check_volume(updated, 3)
    if (struct.unpack_from('<III', block, 12) != (2, (83<<16)|0x4e54, 0x210)
            or block[24:40] != longer or struct.unpack_from('<I', block, 40)[0] != 0x107
            or block[44:60] != payload.ljust(16, b'\0')):
        raise SystemExit('object layout, owner, content or version mismatch')
    print('PASS: independent decoding of current and previous versions')

    args.store.write_bytes(original)
    writer = program('cut', put(b'NT', longer, 2, True))
    log = boot('interrupted-object', table, [args.provider]+[writer]*3,
               [start, (b'NS\0', b'H\2CUT AFTER DATA\n')])
    torn = args.store.read_bytes()
    if (sector(torn, 1) != sector(updated, 1) or torn[1024:] != original[1024:]
            or any(s == 0 and v == 129 and w >> 60 == 9 and (w>>48)&255 == 8
                   for s,v,w in events(log))):
        raise SystemExit('unexpected commit or success reply on cut')
    run('recover-before-commit', get(b'NT', payload, 1))
    run('resume-writing', put(b'NT', longer, 2, True))
    if args.store.read_bytes() != updated:
        raise SystemExit('fresh commit did not repair interrupted pair')

    for lba in (1, 2):
        broken = bytearray(updated)
        broken[512*lba+25] ^= 1
        args.store.write_bytes(broken)
        run('recover-sector-'+str(lba), get(b'NT', payload, 1))

    def rejected(name, blob, rows=table):
        args.store.write_bytes(blob)
        log = boot(name, rows, [args.provider]+[args.consumer]*3, [(bytes(4), b'DENIED\n')], False)
        if events(log) or args.store.read_bytes() != blob:
            raise SystemExit('bad volume or grant modified disk')
        print('PASS:', name)

    broken[3*512] ^= 1
    rejected('both-invalid', broken)
    rejected('legacy-label', b'RAOSVOL1'+original[8:])
    rejected('wrong-grant', original, [bytes([41,8,0,1])+b'OBJS']+table[1:])
    rejected('client-grant', original, table[:1]+[bytes([83,8,1,3])+bytes(4)]+table[2:])

    # Corrupt the newest (revoked) copy. Recovery must not revive a stale grant.
    damaged = bytearray(revoked)
    damaged[512+19] ^= 1
    args.store.write_bytes(damaged)
    run('rollback-no-resurrection', [(request(6, b'NT'), denied)], 2)
    run('rollback-owner-read', get(b'NT', longer, 2))

    forged = bytearray(updated)
    for n in (1, 2):
        # Duplicate key with internally consistent checksums and pair.
        at = 512*n
        forged[at+60:at+104] = forged[at+16:at+60]
        struct.pack_into('<I', forged, at+508, zlib.crc32(sector(forged,n)[:508]))
    args.store.write_bytes(forged)
    run('duplicate-metadata-rollback', get(b'NT', payload, 1))

    args.store.write_bytes(original)
    probe = program('restart-draft', [(request(1, b'AB', 3),0), (0x03414243,conflict),
                                    (request(4), conflict), (request(10,b'AB'), missing)])
    pause = (None, 0.15)
    log = boot('restart-draft',table,[args.provider]+[probe]*3,[start, (b'NS\1',b'H\2'),pause,
               (b'SS\2NS\2', b'E\1H\3'), pause, (b'SS\3', b'E\3')])
    if args.store.read_bytes()!=original or any(v==129 and w>>60==14 for s,v,w in events(log)):
        raise SystemExit('incomplete draft persisted')
    print('PASS: replacement cannot complete an earlier generation draft')

    log = boot('raw-denied',table,[args.provider]+[probe]*3,[start, (b'NS\3', b'H\2'),pause,
               (b'SS\2', b'E\x03')])
    if [w for s,v,w in events(log) if s==1 and v==129 and w>>60>=12] != [12<<60,13<<60,14<<60] or args.store.read_bytes()!=original:
        raise SystemExit('raw checkpoint access not confined to service')
    print('PASS: direct checkpoint access denied to client')
