"""Three kernel-stamped identities, one provider and a non-renewable budget."""
from pathlib import Path
import re
import sys
from federation_guest import machine

bundle=Path(sys.argv[1])
out=Path(sys.argv[2])
out.mkdir()


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


def session(name):
    directory=out/name
    directory.mkdir()
    return machine(bundle,directory,'collective',service=b'POOL',client='member')


with session('chain') as call:
    check(call(96,1)==242 and call(97,1)==242 and call(83,0)==10,
          'discovery gives neither child automatic spending rights')
    check(call(83,0x16)==200 and call(96,0x27)==241 and call(96,0x24)==200,
          'parent can delegate only within its remaining ceiling')
    check(call(97,0x11)==242 and call(96,0x11)==242 and call(83,0x21)==242,
          'depth, self-grants and second parents rejected')
    check(call(97,3)==6 and [call(i,0) for i in (83,96,97)]==[7,3,1],
          'one grandchild operation debits every ancestor exactly once')
    check(call(96,3)==6 and call(97,1)==241 and call(97,0)==0 and call(83,0)==4,
          'exhausted intermediate cap blocks a grandchild despite unused root units')
    check(call(83,4)==10 and call(83,1)==241,'root cannot spend beyond the collective ceiling')

with session('siblings') as call:
    check(call(83,0x18)==200 and call(83,0x28)==200 and call(96,5)==240,
          'overlapping sublimits do not expand tool scope')
    check(call(96,4)==10 and call(97,4)==10 and call(96,3)==241 and call(97,0)==2,
          'sibling requests share a ceiling and refused work does not consume it')
    check(call(96,2)==3 and call(97,1)==241 and call(83,0)==0,
          'client replacement cannot reset the shared budget')

with session('indirect') as call:
    check(call(83,0x16)==200 and call(96,0x24)==200 and call(83,0x32)==242 and call(97,2)==3,
          'root cannot retire a grandchild directly')

with session('revoke') as call:
    check(call(83,0x16)==200 and call(96,0x24)==200 and call(97,2)==3 and
          call(97,0x31)==242 and call(83,0x31)==200,'only a parent can retire its branch')
    check(call(96,1)==242 and call(97,1)==242 and call(83,0x16)==242 and call(83,0)==8,
          'revocation cuts off descendants without refunds or ID reuse')

trace=(out/'chain/collective.trace').read_bytes()
words=[int(w,16) for w in re.findall(rb'v=81 .*cpl=3 .*SP=001b:0000000000022... .*\nRAX=([0-9a-f]{16})',trace)]
check({(w>>40)&255 for w in words if w>>60==9}=={83,96,97},
      'protected provider replies to three distinct caller identities')
check(len({(w>>32)&255 for w in words if w>>60==9 and (w>>40)&255==97})>=3,
      'provider trace distinguishes successive generations of the same grandchild')

lost=out/'lost'
lost.mkdir()
with machine(bundle,lost,'collective-drop',service=b'POOL',client='member-drop') as call:
    check(call(83,0x16)==200 and call(96,4)==249 and call(83,0)==6 and call(96,0)==2,
          'timing out after the provider debits the request does not refund either balance')
