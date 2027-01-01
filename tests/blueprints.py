"""Rebuild and boot independent disposable AGT1 templates."""
import json
from pathlib import Path
import subprocess
import sys

root=Path(__file__).resolve().parents[1]
out=Path(sys.argv[1])
out.mkdir()
cli=[sys.executable,'-B',str(root/'tools/blueprint.py')]


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


def run(*args,error=None):
    p=subprocess.run(args,capture_output=True,text=True,timeout=45)
    if error:
        if not p.returncode or error not in p.stderr or 'Traceback' in p.stderr:
            raise SystemExit(f'expected {error}: {p.stderr}')
        return p.returncode
    if p.returncode:
        raise SystemExit(p.stderr)
    return json.loads(p.stdout)


def fragment(name,components):
    path=out/name
    path.write_text(json.dumps({'schema':'native/v1','components':components}))
    return path


base=fragment('base.json',{'kernel':'m1-agents@1','storage':'workspace@1'})
jobs=fragment('jobs.json',{'queue':'dispatch@1','sum':'sum@1','primes':'primes@1'})
wrong=fragment('conflict.json',{'kernel':'m1-runtime@1'})
refused=out/'refused'
run(*cli,'build',refused,base,jobs,wrong,error='conflict')
check(not refused.exists(),'conflicting kernel rejected before publication')
run(*cli,'build',refused,base,error='incomplete')
run(*cli,'build',refused,base,jobs,fragment('scope.json',{'allow':'both'}),error='unknown')
run(*cli,'build',refused,base,jobs,fragment('bad.json',{'extra':'../sum'}),error='unknown')
check(not refused.exists(),'incomplete compositions, embedded grants and unknown roles rejected')
duplicate=out/'duplicate.json'
duplicate.write_text('{"schema":"native/v1","components":{"kernel":"bad","kernel":"m1-agents@1"}}')
run(*cli,'build',refused,duplicate,jobs,error='duplicate key')
wrong_version=fragment('old.json',{'kernel':'m1-agents@2','storage':'workspace@1'})
run(*cli,'build',refused,wrong_version,jobs,error='unsupported version')
check(not refused.exists(),'duplicate declarations and unsupported component versions fail closed')
a,b=out/'a',out/'b'
first=run(*cli,'build',a,base,jobs)
second=run(*cli,'build',b,jobs,base)
check(first==second and set(first['sha256'])=={'agents.iso','workspace.elf','dispatch.elf','sum.elf','primes.elf','agents.raw'} and
      all((a/p).read_bytes()==(b/p).read_bytes() for p in first['sha256']),
      'component order does not alter rebuilt native bundle bytes')
run(*cli,'build',a,base,jobs,error='exists')
module=out/'isolated.elf'
module.write_bytes((a/'sum.elf').read_bytes())
check(run(*cli,'verify','sum',module)['sha256']==first['sha256']['sum.elf'],
      'independent module rebuild matches the standalone ELF')
module.write_bytes((a/'primes.elf').read_bytes())
swap=run(*cli,'verify','sum',module,error='mismatch')
changed=bytearray((a/'sum.elf').read_bytes())
changed[4096]^=1
module.write_bytes(changed)
altered=run(*cli,'verify','sum',module,error='mismatch')
check(swap and altered,'a swapped role and changed executable are rejected without trusting a manifest')


def guest(folder,*args,error=None):
    return run(sys.executable,'-B',root/'tools/agents.py','--iso',folder/'agents.iso',
               '--disk',folder/'agents.raw',*args,error=error)


check(guest(a,'agents')==[],'default bundle boots without worker permissions')
c=out/'sum-only'
run(*cli,'build',c,base,jobs,'--allow','sum')
check(guest(c,'agents')==['sum'],'explicit owner selection enables only the requested worker')
guest(c,'submit','primes','6',error='agent unavailable')
guest(c,'submit','sum','6')
guest(c,'next')
check(guest(c,'replay','1')['execution']['result']==21 and (a/'agents.raw').read_bytes()==(b/'agents.raw').read_bytes(),
      'one instance records work across boots without changing the other volumes')
