"""Two isolated LIV1 machines; only the owner relay moves guest frames."""
from pathlib import Path
import re
import secrets
import sys
from federation_guest import link,machine

bundle=Path(sys.argv[1])
out=Path(sys.argv[2])
out.mkdir()


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


with machine(bundle,out,'issuer') as origin, machine(bundle,out,'executor') as target:
    n=2+secrets.randbelow(3)
    job=16+n
    receipt=0x90+n*(n+1)//2
    with link() as send:
        frame=origin(83,job)
        check(frame==job and target(97,frame)==242 and target(83,0x25)==240,
              'same peer has a bounded route; unknown principal and excessive operand refused')
        check(target(83,1)==242 and target(96,0)==0,
              'peer cannot advance provider clock and refusals do not consume effects')
        answer=target(83,send(frame))
        check(answer==receipt and target(96,0)==1,'destination charges one execution before reply loss')
        check(target(83,send(0x24))==245 and target(96,2)==4-n,
              'over-budget delegation refused without consuming units')
    # The reply was never forwarded. No inter-guest channel exists here.
    check(origin(83,receipt^1)==243 and origin(83,job)==job,
          'issuer rejects an inconsistent receipt and retains pending identity')
    check(target(96,1)==1 and target(96,1)==0 and target(96,1)==0,
          'local lease expires during disconnect and cannot wrap')
    with link() as send:
        check(target(83,send(0x21))==241 and target(83,send(0x11))==244,
              'new work after expiry and conflicting reuse of an ID are refused')
        recovered=target(83,send(origin(83,job)))
        check(recovered==receipt and origin(83,send(recovered,True))==receipt and
              origin(83,job)==receipt and target(96,0)==1 and target(96,2)==4-n,
              'reconnect reconciles the saved result without repeating the effect')

for role in ('issuer','executor'):
    events=re.findall(rb'v=81 .*cpl=3 .*SP=001b:0000000000022... .*\nRAX=([0-9a-f]{16})',
                      (out/(role+'.trace')).read_bytes())
    if not any((int(w,16)>>40)&255==83 and int(w,16)>>60==9 and int(w,16)&255==receipt for w in events):
        raise SystemExit('missing guest receipt: '+role)
check(bool(events),'both protected providers address the matching receipt to identity 83')