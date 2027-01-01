"""Networkless boot and trace checks for the four-process service directory."""
import argparse
from pathlib import Path
import re
import secrets
import subprocess
import time

from worker import expect, probe

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('image', type=Path)
parser.add_argument('provider', type=Path)
parser.add_argument('consumer', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--pressure', action='store_true')
parser.add_argument('--live', action='store_true')
parser.add_argument('--system', type=Path, metavar='AGENT_ELF')
parser.add_argument('--store', type=Path, metavar='NEW_VOLUME')
parser.add_argument('--cut', type=Path, metavar='CUT_ISO')
parser.add_argument('--objects', action='store_true')
args = parser.parse_args()
if args.objects:
    if not args.store or not args.cut:
        parser.error('--objects requires --store and --cut')
    args.system = args.consumer
if args.store and (not args.system or not args.cut):
    parser.error('--store requires --system and --cut; only use a fresh test path')
if args.system:
    args.live = True
args.output.mkdir()
image = str(args.image.resolve()).replace(',', ',,')
cmd = ['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '128M',
       '-icount', 'shift=5,sleep=off', '-smp', '1', '-nodefaults', '-no-user-config', '-no-reboot',
       '-display', 'none', '-monitor', 'none', '-nic', 'none', '-serial', 'stdio',
       '-boot', 'order=d,strict=on', '-drive',
       f'file={image},format=raw,media=cdrom,if=ide,readonly=on']


# id, tick budget, visible provider mask, reserved, service name (zero for clients)
records = [bytes([41, 8, 0, 0]) + b'PLUS', bytes([72, 8, 0, 0]) + b'TIM3',
           bytes([83, 8, 1, 0]) + bytes(4), bytes([96, 8, 2, 0]) + bytes(4)]
apps = [args.provider, args.provider, args.consumer, args.consumer]


def boot(name, rows, images, requests, valid=True, profile='Launch'):
    path = args.output / (name + '.directory')
    magic = b'OBJ1' if args.objects else b'STO1' if args.store else b'LIV1' if args.live else b'DIR1'
    path.write_bytes(magic + b''.join(rows))
    trace = args.output / (name + '.trace')
    argv = cmd.copy()
    if args.store:
        argv[-1] += ',index=2'
        drive = str(args.store.resolve()).replace(',', ',,')
        if name != 'absent-store':
            argv += ['-drive', f'file={drive},format=raw,if=ide,index=0,cache=writethrough']
        if name.startswith('interrupted'):
            argv[argv.index('-drive')+1] = argv[argv.index('-drive')+1].replace(image, str(args.cut.resolve()).replace(',', ',,'), 1)
    if args.live:
        # Interactive UART bursts need real-time delivery, not virtual fast-forward.
        del argv[argv.index('-icount'):argv.index('-icount')+2]
    for key, file in zip(['directory', 'app0', 'app1', 'app2', 'app3'], [path, *images]):
        argv += ['-fw_cfg', f'name=opt/raos/{key},file=' + str(file.resolve()).replace(',', ',,')]
    if profile == 'INVALID':
        probe(argv, profile, trace)
        return trace.read_bytes()
    argv += ['-d', 'int', '-D', str(trace)]
    if profile:
        argv += ['-fw_cfg', f'name=opt/raos/profile,string={profile}']
    if not valid:
        magic = b'DIR1'
    ids = bytes(row[0] for row in rows) if valid else bytes(4)
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            expect(proc, b'raos: rust64 memory ok\n' + magic + b' ' + ids)
            for command, reply in requests:
                if command is None:
                    time.sleep(reply)
                    continue
                proc.stdin.write(command)
                expect(proc, reply)
        finally:
            proc.kill()
    return trace.read_bytes()


def events(trace):
    result = []
    for record in re.split(rb'(?m)^\s*\d+: v=', trace):
        hit = re.match(rb'(..) .*cpl=3 .*SP=001b:000000000002([2-5])... .*\nRAX=([0-9a-f]+)', record)
        if hit:
            slot = int(hit[2]) - 2
            root = int(re.search(rb'CR3=([0-9a-f]+)', record)[1], 16)
            if root != [0x2c000, 0x30000, 0x70000, 0x74000][slot]:
                raise SystemExit(f'wrong address space for {slot}: {root:x}')
            result.append((slot, int(hit[1], 16), int(hit[3], 16)))
    return result


def change(index, offset, value):
    copy = list(records)
    row = bytearray(copy[index])
    row[offset:offset+len(value)] = value
    copy[index] = bytes(row)
    return copy


if args.objects:
    from objects import exercise
    exercise(args, boot, events)
    raise SystemExit(0)

if args.system:
    # LOGS reader and CONF writer are independent owner-selected identities.
    table = [bytes([41, 8, 0, 0])+b'LOGS', bytes([72, 8, 0, 0])+b'CONF',
             bytes([83, 8, 3, 0])+bytes(4), bytes([96, 8, 3, 0])+bytes(4)]
    images = [args.provider, args.consumer, args.system, args.system]
    pause = (None, 0.12)
    start = (b'N)SNHS', b'H\1H\2')
    x = 1 + secrets.randbelow(199)

    def job(slot, seed, generation, result):
        ident = table[slot][0]
        return [(bytes([78, ident, seed]), bytes([72, generation])), pause,
                (bytes([83, ident, generation]), bytes([69, result]))]

    def replies(log, slot):
        return [((word >> 32) & 65535, (word >> 48) & 255, word & 0xffffffff)
                for s, v, word in events(log) if s == slot and v == 129 and word >> 60 == 9]

    if args.store:
        import sys
        subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'tools/make-store.py'),
                        str(args.store)], check=True)
        table[0] = bytes([41, 8, 0, 1]) + b'LOGS'
        table[1] = bytes([72, 8, 0, 2]) + b'CONF'
        empty = args.store.read_bytes()
        first = boot('write', table, images, [start] + job(2, x, 3, x))
        initial = args.store.read_bytes()
        second = boot('reboot', table, images, [start] + job(3, 201, 3, x) + job(2, 202, 4, 2))
        if replies(second, 1) != [(0x6003, 1, x)] or replies(second, 0)[-2:] != [
                (0x5304, 2, 0x53030100 | x), (0x5304, 3, 0x60030200 | x)]:
            raise SystemExit('configuration or attributed log lost at reboot')
        print('PASS: fresh QEMU process recovers setting and original attributed log')

        import struct
        import zlib

        def sector(data, i):
            return data[i*512:(i+1)*512]

        def changed(before, after):
            return [i for i in range(16) if sector(before, i) != sector(after, i)]

        def valid_sector(data, i, sequence, value):
            block = sector(data, i)
            kind = b'DAT1' if i % 2 else b'END1'
            area = 1 if i <= 4 else 2
            if (struct.unpack_from('<4sII4I', block) != (kind, area, sequence, *value)
                    or any(block[28:508]) or zlib.crc32(block[:508]) != struct.unpack_from('<I', block, 508)[0]):
                raise SystemExit(f'unexpected on-disk record at sector {i}')

        if changed(empty, initial) != [3, 4, 7, 8]:
            raise SystemExit('write outside inactive pairs')
        for i in (7, 8):
            valid_sector(initial, i, 2, [0, 65536+x, 0, 0])
        for i in (3, 4):
            valid_sector(initial, i, 2, [0, 0, 0, 0x53030100 | x])
        for slot, op in [(0, (14 << 60) | 0x53030100 | x), (1, (13 << 60) | (1 << 32) | 65536 | x)]:
            seq = events(first)
            if seq.index((slot, 129, op)) >= next(i for i, (s,v,w) in enumerate(seq) if s == slot and v == 129 and w >> 60 == 9):
                raise SystemExit('acknowledgement preceded storage trap')
        print('PASS: independent sector layout, CRC and pre-reply storage trap checks')

        y = x % 199 + 1
        for name, caller, seed, target in [('interrupted-config', 83, y, 5), ('interrupted-log', 96, 201, 1)]:
            args.store.write_bytes(initial)
            log = boot(name, table, images, [start, (bytes([78, caller, seed]), b'H\3CUT AFTER DATA\n')])
            torn = args.store.read_bytes()
            if changed(initial, torn) != [target] or replies(log, 1 if target == 5 else 0):
                raise SystemExit('unexpected reply or writes at cut')
            valid_sector(torn, target, 3, [0, 65536+y, 0, 0] if target == 5 else
                         [0, 0, 0x53030100 | x, 0x60030200 | x])
            check = boot('recover-'+name, table, images, [start] + job(2, 202, 3, 1) + job(3, 201, 4, x))
            if replies(check, 0)[1][-1] != 0x53030100 | x or replies(check, 1)[0][-1] != x:
                raise SystemExit('uncommitted state visible')
            print('PASS:', name, 'flushed payload but no commit; prior state recovered')

        args.store.write_bytes(initial)
        boot('next-version', table, images, [start] + job(2, y, 3, y))
        latest = args.store.read_bytes()
        if changed(initial, latest) != [1, 2, 5, 6]:
            raise SystemExit('did not alternate data and commit pairs')
        for i in (1, 2, 5, 6):
            broken = bytearray(latest)
            broken[512*i+16] ^= 64
            args.store.write_bytes(broken)
            check = boot(f'corrupt-{i}', table, images, [start] + job(2, 202, 3, 1 if i < 5 else 2)
                         + job(3, 201, 4, y if i < 5 else x))
            if replies(check, 1)[0][-1] != (y if i < 5 else x):
                raise SystemExit('incorrect recovered value')
            print('PASS: isolated rollback for damaged sector', i)

        for name, positions in [('bad-header', [0]), ('no-settings', [5, 7]), ('no-log', [2, 4])]:
            broken = bytearray(latest)
            for i in positions:
                broken[512*i] ^= 1
            args.store.write_bytes(broken)
            log = boot(name, table, images, [(bytes(4), b'DENIED\n')], False)
            if events(log) or args.store.read_bytes() != broken:
                raise SystemExit('invalid mount ran applications or modified disk')
            print('PASS: fail closed without formatting', name)
        args.store.write_bytes(latest)

        log = boot('direct-denied', table, images, job(2, 206, 1, 211))
        if [word for slot, v, word in events(log) if v == 129 and slot == 2 and word >> 60 >= 12] != [
                12 << 60, (13 << 60) | 65537, (14 << 60) | 0x53030001] or args.store.read_bytes() != latest:
            raise SystemExit('client storage bypass')
        print('PASS: direct client reads and both mutation traps denied')

        log = boot('unauthorized', table, images, [start] + job(3, 11, 3, 2) + job(3, 203, 4, 2))
        if args.store.read_bytes() != latest or any(w >> 60 in (13,14) for _,v,w in events(log) if v==129):
            raise SystemExit('unauthorized RPC issued storage write')
        print('PASS: denied configuration write and log read leave entire disk unchanged')

        for name, index, rights in [('forged-consumer', 2, 2), ('wrong-area', 0, 2), ('missing-area', 1, 0)]:
            rows = table.copy()
            rows[index] = rows[index][:3] + bytes([rights]) + rows[index][4:]
            log = boot(name, rows, images, [(bytes(4), b'DENIED\n')], False)
            if events(log) or args.store.read_bytes() != latest:
                raise SystemExit('invalid grant accepted')
            print('PASS: invalid storage grant denied', name)
        log = boot('disk-recovery', table, images, [], False, 'INVALID')
        if events(log) or args.store.read_bytes() != latest:
            raise SystemExit('Recovery executed an app or changed disk')
        print('PASS: Recovery with attached writable disk leaves it untouched')

        boot('delete', table, images, [start] + job(2, 204, 3, 17))
        log = boot('read-delete', table, images, [start] + job(3, 207, 3, 17))
        if [r for _,_,r in replies(log,1)] != [3 << 24, 17]:
            raise SystemExit('deletion or adjacent key did not persist')
        print('PASS: deletion and unrelated keys survive reboot')

        for name, content in [('absent-store', latest), ('wrong-size', latest + bytes(512))]:
            args.store.write_bytes(content)
            log = boot(name, table, images, [(bytes(4), b'DENIED\n')], False)
            if events(log) or args.store.read_bytes() != content:
                raise SystemExit('unexpected fallback or write')
            print('PASS: no volatile fallback on', name)

        # Even internally consistent CRCs cannot turn a malformed slot into a value.
        broken = bytearray(latest)
        for i in (5, 6):
            struct.pack_into('<I', broken, 512*i+16, 0x20009)
            struct.pack_into('<I', broken, 512*i+508, zlib.crc32(sector(broken, i)[:508]))
        args.store.write_bytes(broken)
        check = boot('invalid-value', table, images, [start] + job(3, 201, 3, x))
        if replies(check, 1)[0][-1] != x:
            raise SystemExit('accepted invalid setting representation')
        print('PASS: invalid setting encoding rejected even with matching checksums')
        args.store.write_bytes(latest)

        # Reopen while the kernel stays up; each replacement must reload its snapshot.
        check = boot('relaunch-store', table, images, [start] + job(2, x, 3, x)
                     + [(b'CH\2C)\1', b'C\0C\0'), (b'N)SNHS', b'H\4H\5')]
                     + job(3, 201, 6, x) + job(2, 202, 7, 4))
        if replies(check, 0)[-2:] != [(0x5307, 4, 0x53030100 | x), (0x5307, 5, 0x60060200 | x)]:
            raise SystemExit('provider relaunch lost committed events')
        boot('wrap-store', table, images, [start] + job(2, y, 3, y))
        log = boot('reopen-ring', table, images, [start] + job(2, 202, 3, 4))
        if [r for _,_,r in replies(log, 0)] != [4, 0x53030100 | y, 0x53030100 | x,
                                                  0x60060200 | x, 0x53030100 | y]:
            raise SystemExit('reopened log order or capacity incorrect')
        print('PASS: live replacement and reboot retain latest four attributed records')
        raise SystemExit(0)

    log = boot('system', table, images, [start] + job(2, x, 3, x) + job(3, 201, 4, x)
               + job(2, 202, 5, 2) + [(b'A)\0AH\0', b'W\1W\2')])
    if replies(log, 1) != [(0x5303, 1, 0), (0x6004, 1, x)]:
        raise SystemExit('unexpected config acknowledgement or readback')
    if replies(log, 0) != [(0x5303, 2, 1), (0x6004, 2, 2), (0x5305, 1, 2),
                           (0x5305, 2, 0x53030100 | x), (0x5305, 3, 0x60040200 | x)]:
        raise SystemExit('audit mismatch: caller ID, generation, event type or value')
    print('PASS: configuration shared across processes and two attributed events retrieved')

    log = boot('policy', table, images, [start] + job(2, 51, 3, 51) + job(3, 52, 4, 2)
               + job(3, 203, 5, 2) + job(3, 201, 6, 51))
    if replies(log, 1) != [(0x5303, 1, 0), (0x6004, 1, 2 << 24), (0x6006, 1, 51)] or (
            0x6005, 1, 0x102) not in replies(log, 0):
        raise SystemExit('reader wrote configuration or inspected restricted events')
    print('PASS: read-only process cannot change settings or inspect events')

    log = boot('separate', table, images, [(b'N)`NHS', b'H\1H\2')] + job(2, 47, 3, 47)
               + job(2, 203, 4, 2) + job(3, 202, 5, 1))
    if replies(log, 0)[-1] != (0x6005, 2, 0x5303012f):
        raise SystemExit('log reader and config writer must be independently selectable')
    print('PASS: log reader and configuration writer are independent grants')

    actions = [start]
    for n in range(6):
        actions += job(2, 20+n, 3+n, 20+n)
    log = boot('wrap', table, images, actions + job(2, 202, 9, 4))
    if replies(log, 0)[-5:] != [(0x5309, 1, 4)] + [
            (0x5309, 2+i, ((0x5305+i) << 16) | (0x100+22+i)) for i in range(4)]:
        raise SystemExit('log retention or sender attribution mismatch')
    print('PASS: ring retains the newest four events in order across six client generations')

    log = boot('config-bounds', table, images, [start] + job(2, 204, 3, 17))
    if [r for _, _, r in replies(log, 1)] != [0, 0, 65535, 1 << 24, 1 << 24, 0, 3 << 24, 17]:
        raise SystemExit('key isolation, bounds, reserved arguments or deletion failed')
    print('PASS: independent 16-bit values, malformed operation refusal and explicit deletion')

    log = boot('restart-state', table, images, [start] + job(2, 71, 3, 71)
               + [(b'CH\2NHS', b'C\0H\4')] + job(3, 201, 5, 3) + job(2, 202, 6, 1)
               + [(b'C)\1N)S', b'C\0H\7')] + job(2, 202, 8, 0))
    if replies(log, 0)[-2:] != [(0x5306, 2, 0x53030147), (0x5308, 1, 0)]:
        raise SystemExit('state leaked across provider replacement or sibling state lost')
    print('PASS: replacing CONF preserves LOGS; replacing LOGS clears its history')

    limited = table[:3] + [bytes([96, 8, 1, 0])+bytes(4)]
    log = boot('masked', limited, images, [start] + job(3, 201, 3, 254))
    if replies(log, 1) or any(w >> 60 == 7 for _, v, w in events(log) if v == 129):
        raise SystemExit('hidden configuration received a request')
    print('PASS: directory mask blocks even read-only configuration discovery')

    log = boot('spoof', table, images, [start] + job(3, 205, 3, 1) + job(2, 202, 4, 1))
    if replies(log, 0) != [(0x6003, 1, 0x101), (0x6003, 2, 1), (0x5304, 1, 1),
                           (0x5304, 2, 0x60035303)]:
        raise SystemExit('forged event header accepted or identity taken from payload')
    print('PASS: forged header refused and identity-like data cannot change sender')
    raise SystemExit(0)


if args.live:
    pause = (None, 0.18)
    providers = (b'N)\x0aNH\x0b', b'H\x01H\x02')
    clients = (b'NS\x0cN`\x0d', b'H\x03H\x04')
    if args.pressure:
        three = [*records[:2], bytes([83, 8, 0, 0]) + b'WAIT', records[3]]
        boot('live-pressure', three, [args.provider]*3 + [args.consumer], [providers,
             (b'NS\x0aN`\x0d', b'H\x03D\0'), (b'SS\3CS\3', b'W\0C\0'),
             (b'N`\x0d', b'H\4'), pause, (b'S`\4', b'E\x27'), (b'C)\1CH\2', b'C\0C\0')])
        print('PASS: failed fourth admission preserves generation and sibling state')
        raise SystemExit(0)
    # S returns charged ticks, not an identity: IRQ0 can arrive between
    # receiving and replying. A verifies both the wait and its generation.
    waiting = (b'A)\0AH\0', b'W\1W\2')
    log = boot('live', records, apps, [providers, pause, waiting, clients,
        pause, (b'SS\3S`\4', b'E\x13E\x27'), waiting,
        (b'C)\1CH\2', b'C\0C\0')])
    seen = events(log)
    for i in range(2):
        park = seen.index((i, 129, 10 << 60))
        req = seen.index((i+2, 129, (7 << 60) | (1 << 48) | ((41, 72)[i] << 40) | ((1+i) << 32) | (12+i)))
        reply = seen.index((i, 129, (9 << 60) | (1 << 48) | ((83, 96)[i] << 40) | ((3+i) << 32) | (19, 39)[i]))
        if not park < req < reply or any(s == i for s, _, _ in seen[park+1:req]):
            raise SystemExit('parked provider ran before request')
        again = seen.index((i, 129, 10 << 60), reply+1)
        if any(s == i for s, _, _ in seen[again+1:]):
            raise SystemExit('provider ran after returning to idle wait')
    print('PASS: independent starts, blocked providers, two replies, idle cancellation')

    log = boot('recovery-live', records, apps, [(b'V)\x0cNH\x0b', b'H\1H\2'),
        (b'NS\x0c', b'H\3'), pause, (b'G)\0SS\3', b'H\4E\xd1'),
        (b'C)\1S)\1', b'D\0D\0'), (b'S)\4SH\2', b'W\0W\0'),
        (b'N`\x0dNS\x05', b'H\5H\6'), pause, (b'S`\5SS\6', b'E\x27E\x0c'),
        (b'C)\4CH\2', b'C\0C\0')])
    seen = events(log)
    if [word for s, v, word in seen if s == 2 and v == 129 and word >> 60 == 7] != [
            0x700129010000000c, 0x7001290400000005] or sum(v == 6 for _, v, _ in seen) != 1:
        raise SystemExit('fault recovery replayed work or failed to rebind')
    print('PASS: crashed provider replaced without replay, stale cancel denied, sibling retained')

    log = boot('deadline-live', records, apps, [(b'N)\x0dNH\x0b', b'H\1H\2'), (b'NS\xf0N`\x0d', b'H\3H\4'), pause,
        (b'SS\3S`\4', b'E\x09E\x27'), (b'C)\1CH\2', b'C\0C\0')])
    seen = events(log)
    parked = seen.index((2, 129, (10 << 60) | 2))
    replay = seen.index((2, 129, 0x700129010000000c), parked+1)
    retry = seen.index((2, 129, 0x7002290100000002), replay+1)
    gap = seen[parked+1:replay]
    if sum(s == 0 and v == 32 for s, v, _ in gap) != 2 or any(s == 2 for s, _, _ in gap):
        raise SystemExit('deadline not measured in target ticks')
    if (0, 129, 0x9001530300000013) not in seen[retry:]:
        raise SystemExit('late reply not attempted')
    print('PASS: client parked for two target ticks, late reply denied, new tag succeeds')

    log = boot('revoke-live', records, apps, [(b'V)\x0aNH\x0b', b'H\1H\2'),
        (b'R)\2N)\x0a', b'D\0D\0'), (b'R)\1V)\x0a', b'R\0D\0'), clients,
        pause, (b'SS\3S`\4', b'E\xd0E\x27'), (b'S)\1CH\2', b'R\0C\0')])
    if sum(s == 0 and v == 129 for s, v, _ in events(log)) != 1:
        raise SystemExit('revocation allowed execution')
    print('PASS: generation-checked revocation persists, unrelated service still works')

    log = boot('bounded-live', records, apps, [(b'V)\x0e', b'H\1'), pause,
        (b'G)\0S)\2', b'H\2F\0'), (b'VH\x02', b'H\3'), pause,
        (b'GH\0SH\3', b'H\3T\0')])
    if sum(v == 6 for _, v, _ in events(log)) != 2:
        raise SystemExit('unexpected restart count')
    print('PASS: second fault and CPU timeout stay stopped')

    log = boot('cancel-live', records, apps, [(b'N)\x0fNS\x0cKS\2NH\x0b', b'H\1H\2C\0H\3'),
        pause, (b'S)\1NS\x05', b'W\6H\4'), pause, (b'SS\4CS\2', b'E\x0cD\0'),
        (b'C)\1CH\3', b'C\0C\0')])
    traps = [(int(s), int(w, 16)) for s, w in re.findall(
        rb'v=81 .*cpl=3 .*SP=001b:000000000002(.)... .*\nRAX=([0-9a-f]+)', log)]
    if not traps.index((4, (10 << 60) | 5)) < traps.index((0, 0x2602)) < traps.index((2, 10 << 60)):
        raise SystemExit('not cancelled between client wait and service dequeue')
    if [w for s, v, w in events(log) if s == 0 and v == 129 and w >> 60 == 9] != [0x900153040000000c]:
        raise SystemExit('cancelled request leaked into replacement')
    print('PASS: cancel parked caller, withdraw queued request, replace in place')

    log = boot('fan-live', change(3, 2, b'\1'), apps, [providers, clients, pause,
        (b'SS\3S`\4', b'E\x13E\x14'), (b'C)\1CH\2', b'C\0C\0')])
    if [w for s, v, w in events(log) if s == 0 and v == 129 and w >> 60 == 9] != [
            0x9001530300000013, 0x9001600400000014]:
        raise SystemExit('reply mix-up in shared provider')
    print('PASS: shared provider routes two clients by generation')

    upper = [bytes([83, 8, 4, 0]) + bytes(4), bytes([96, 8, 8, 0]) + bytes(4), *records[:2]]
    log = boot('upper-live', upper, apps[::-1], [providers, clients, pause,
        (b'SS\3S`\4', b'E\x13E\x27'), (b'C)\1CH\2', b'C\0C\0')])
    if {s for s, v, w in events(log) if v == 129 and w >> 60 == 9} != {2, 3}:
        raise SystemExit('upper service frames did not resume')
    print('PASS: upper provider frames and lower client frames resume')

    log = boot('partial-live', records, apps, [providers, (b'NS\x0cS', b'H\3'), pause,
        (b'S\3', b'E\x13'), (b'C)\1CH\2', b'C\0C\0')])
    print('PASS: incomplete serial command does not stall live calls')

    # All jobs sleep immediately. Admission never recycles a boot generation.
    commands = [(b'N)\x0aC)' + bytes([i]), bytes([72, i, 67, 0])) for i in range(1, 256)]
    log = boot('live-limit', records, apps, commands + [(b'N)\x0aG)\0', b'D\0H\xff')])
    # Cancellation can follow the first timer slice before the provider parks.
    # Require actual CPL3 activity in each matching start/cancel window.
    active = False
    count = slices = 0
    for v, s, w in re.findall(rb'v=(..) .*cpl=3 .*SP=001b:000000000002(.)... .*\nRAX=([0-9a-f]+)', log):
        op = int(w, 16)
        if s == b'0' and v == b'81' and op == 0x200a:
            if active:
                raise SystemExit('start before cancellation')
            active = True
            slices = 0
        elif s == b'2':
            if not active or not (v == b'20' or (v == b'81' and op == 10 << 60)):
                raise SystemExit('unexpected execution after cancellation')
            slices += 1
        elif s == b'0' and v == b'81' and op >> 8 == 0x24:
            count += 1
            if not active or not slices or op != 0x2400 + count:
                raise SystemExit('missing slice or generation mismatch')
            active = False
    # The final start trap is rejected; it must not enter the guest.
    if count != 255 or not active or slices or not events(log):
        raise SystemExit('generation count mismatch')
    print('PASS: 255 live starts, no generation wrap')

    log = boot('client-policy', records, apps, [providers, (b'VS\x0cGS\0', b'D\0D\0'),
        (b'NS\x0c', b'H\3'), pause, (b'SS\3', b'E\x13'), (b'C)\1CH\2', b'C\0C\0')])
    print('PASS: consumer cannot be automatically restarted and replay its entry point')

    log = boot('health', records, apps, [(b'A)\0F)\0J)\0', b'I\0F\0J\0'),
        (b'V)\x0e', b'H\1'), pause, (b'NH\x02', b'H\3'), pause,
        (b'A)\0F)\0J)\0T)\0', b'F\2F\2J\1T\0'),
        (b'AH\0FH\0JH\0TH\0', b'T\3F\0J\0T\1'),
        (b'N)\x0a', b'H\4'), pause,
        (b'A)\0F)\0J)\0R)\4A)\0', b'W\4F\2J\1R\0R\4')])
    seen = events(log)
    if sum(s == 0 and v == 6 for s, v, _ in seen) != 2 or sum(s == 1 and v == 32 for s, v, _ in seen) != 8:
        raise SystemExit('health counters disagree with guest faults or IRQ budget')
    print('PASS: health, fault, restart and timeout history survives manual replacement')
    raise SystemExit(0)


if args.pressure:
    log = boot('rollback', records, apps, [(bytes(4), b'DENIED\n')] * 2)
    if re.search(rb'cpl=3 .*SP=001b:000000000002[2-5]...', log):
        raise SystemExit('partial admission ran')
    print('PASS: eleven-frame rollback, two attempts, no partial launch')
    raise SystemExit(0)

x, y = secrets.SystemRandom().sample(range(1, 75), 2)
log = boot('four', records, apps, [(bytes([1, 2, x, y]), bytes([69, 1, 69, 1, 69, x+7, 69, y*3]))])
print('PASS: four processes, two services and concurrent clients')

seen = events(log)
if [slot for slot, vector, _ in seen if vector == 32][:4] != list(range(4)):
    raise SystemExit('missing four-way preemption')
traffic = [(slot, word) for slot, v, word in seen if v == 129 and word >> 60 in (7, 9)]
if traffic != [(2, 0x7000290100000000 | x), (3, 0x7000480100000000 | y),
               (0, 0x9000530100000000 | (x+7)), (1, 0x9000600100000000 | (y*3))]:
    raise SystemExit(f'wrong request order or identity: {traffic}')
print('PASS: four private roots, both clients pending before either response')


for name, rows in [('duplicate-id', change(3, 0, b')')), ('duplicate-name', change(1, 4, b'PLUS')),
                   ('invalid-budget', change(2, 1, b'\x09')), ('no-id', change(1, 0, b'\0')),
                   ('bad-mask', change(3, 2, b'\x80')), ('non-service', change(2, 2, b'\x08')),
                   ('reserved', change(0, 3, b'\x01')), ('provider-grant', change(0, 2, b'\x02')),
                   ('bad-name', change(1, 4, b'a\0b\0'))]:
    denied = boot(name, rows, apps, [(bytes(4), b'DENIED\n')], False)
    if events(denied):
        raise SystemExit('malformed directory ran jobs')
    print('PASS:', name)

both = [*records[:2], bytes([83, 8, 3, 0]) + bytes(4), bytes([96, 8, 3, 0]) + bytes(4)]
shared = boot('shared', both, apps, [(bytes([3, 2, x, y]), bytes([69, 2, 84, 0, 69, x+7, 69, y+7]))])
if [word for slot, v, word in events(shared) if slot == 0 and v == 129 and word >> 60 == 9] != [
        0x9000530100000000 | (x+7), 0x9000600100000000 | (y+7)]:
    raise SystemExit('clients did not receive distinct replies from one provider')
print('PASS: concurrent fan-in and isolated idle service timeout')

# Reorder service images and change their registry IDs. Address by name, not slot.
swapped = [bytes([33]) + records[1][1:], bytes([42]) + records[0][1:], *both[2:]]
log = boot('swapped', swapped, apps, [(bytes([2, 1, x, 128+y]), bytes([69, 1, 69, 1, 69, x+7, 69, y*3]))])
if [(s, w) for s, v, w in events(log) if v == 129 and w >> 60 == 7] != [
        (2, 0x70002a0100000000 | x), (3, 0x7000210100000000 | y)]:
    raise SystemExit('directory binding followed slot instead of name')
print('PASS: moved service names resolve to new identities')

log = boot('no-access', change(2, 2, b'\0'), apps, [(bytes([1, 2, 250, y]), bytes([84, 0, 69, 1, 69, 208, 69, y*3]))])
if (2, 129, 0x7000290100000001) not in events(log):
    raise SystemExit('direct ID attempt missing')
print('PASS: invisible service also denies a guessed live handle')

log = boot('renew', records, apps, [(bytes([1, 2, x, y]), bytes([69, 1, 69, 1, 69, x+7, 69, y*3])),
                                  (bytes([1, 2, 251, y]), bytes([69, 1, 69, 1, 69, 12, 69, y*3]))])
if [w for s, v, w in events(log) if s == 2 and v == 129 and w >> 60 == 7][-2:] != [
        0x7000290100000005, 0x7000290200000005]:
    raise SystemExit('missing stale rejection or retry with fresh handle')
print('PASS: stale handle refused after batch replacement')

log = boot('fault', records, apps, [(bytes([1, 2, x, 252]), bytes([69, 1, 84, 0, 69, x+7, 70, 0]))])
if not re.search(rb'v=0e e=0005 i=0 cpl=3 .*SP=001b:0000000000025... .*CR2=0000000000024000', log):
    raise SystemExit('fourth slot did not fault on third stack')
print('PASS: fourth slot stack isolation with healthy sibling delivery')

log = boot('lost', records, apps, [(bytes([4, 2, x, y]), bytes([70, 0, 69, 1, 69, 209, 69, y*3]))])
if not re.search(rb'v=06 .*cpl=3 .*SP=001b:0000000000022...', log):
    raise SystemExit('missing service fault')
print('PASS: lost provider closes only its outstanding request')

for name, profile, images in [('missing-profile', None, apps), ('worker', 'Worker', apps),
                              ('missing-fourth', 'Launch', apps[:3]), ('recovery', 'INVALID', apps)]:
    if events(boot(name, records, images, [(bytes(4), b'DENIED\n')], False, profile)):
        raise SystemExit(f'{name}: unexpected app execution')
    print('PASS:', name)

# Providers need no privileged slot positions. Move both to the upper roots.
upper = [bytes([83, 8, 4, 0]) + bytes(4), bytes([96, 8, 8, 0]) + bytes(4), *records[:2]]
trace = boot('upper', upper, apps[::-1], [(bytes([x, y, 1, 2]), bytes([69, x+7, 69, y*3, 69, 1, 69, 1]))])
if [s for s, v, w in events(trace) if v == 129 and w >> 60 == 9] != [2, 3]:
    raise SystemExit('expected both providers in upper slots')
print('PASS: services and consumers exchange slot positions')
