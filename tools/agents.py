"""Owner console: issue commands to the disk-installed queue dispatcher."""
import argparse
import json
from pathlib import Path
import subprocess
import time
from runtime import command,hold_volume,exchange

NAMES=['sum','primes']
STATES=['absent','queued','interrupted','done','cancelled','skipped','rejected']
CONDITIONS=['always','even','odd']
ERRORS={240:'missing task',241:'agent unavailable',242:'queue full',243:'invalid transition',244:'workspace failure',245:'nothing queued',246:'outcome uncertain'}


def describe(task,ask):
    start=144+8*(task-1)
    spec=ask(start)
    state,attempts,lo,hi,a,b,c=[ask(start+i) for i in range(1,8)]
    settings=dict(priority='high' if state&64 else 'normal',paused=bool(state&128),
                  after=(state>>3)&7 or None,order=(attempts>>2)&15 or None)
    if spec&128:
        settings['when']=CONDITIONS[attempts>>6]
    state&=7
    attempts&=3
    hist=a|(b<<8)|(c<<16)
    names=[]
    while hist:
        names.append('running' if hist&7==2 else STATES[hist&7])
        hist>>=3
    if spec&128:
        settings['source']=settings['after']
    return dict(task=task,agent=NAMES[spec>>6&1],input=(spec&63) or None,state=STATES[state],attempts=attempts,
                result=(lo|(hi<<8)) if state==3 else None,history=names[::-1],**settings)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--disk',required=True,type=Path)
    p.add_argument('--iso',type=Path,default=Path('agents.iso'))
    sub=p.add_subparsers(dest='action',required=True)
    pipe=sub.add_parser('pipe')
    pipe.add_argument('--when',choices=CONDITIONS,default='always')
    pipe.add_argument('agent',choices=NAMES)
    pipe.add_argument('source',type=int,choices=range(1,8))
    sub.add_parser('agents')
    sub.add_parser('next')
    sub.add_parser('run').add_argument('budget',type=int,choices=range(1,5))
    for control in ('pause','resume','priority','after'):
        item=sub.add_parser(control)
        item.add_argument('task',type=int,choices=range(1,9))
        if control=='priority':
            item.add_argument('level',choices=('normal','high'))
        if control=='after':
            item.add_argument('parent',type=int,choices=range(1,8))
    send=sub.add_parser('submit')
    send.add_argument('agent',choices=NAMES)
    send.add_argument('value',type=int,choices=range(1,64))
    for op in ('show','replay','cancel','retry'):
        sub.add_parser(op).add_argument('task',type=int,choices=range(1,9))
    a=p.parse_args()
    cmd=command(a.iso,a.disk)+['-fw_cfg','name=opt/raos/profile,string=Launch']
    with hold_volume(a.disk),subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            banner=b'raos: rust64 memory ok\nAGT1 '+bytes([41,83,96,97])
            if exchange(proc,len(banner))!=banner:
                raise SystemExit('agent runtime refused installation')
            def control(op,job,arg):
                proc.stdin.write(bytes([ord(op),job,arg]))
                return exchange(proc,2)
            def start(job,seed):
                receipt=control('X' if seed>=256 else 'N',job,seed&255)
                if receipt[0]!=72:
                    raise SystemExit('launch denied')
                return receipt[1]
            def ask(seed):
                gen=start(83,seed)
                reading=144<=seed<208
                for _ in range(100):
                    status,value=control('Q' if reading else 'S',83,gen)
                    if reading and status==ord('Y'):
                        return value
                    if reading and status in b'ED':
                        if status==ord('E') and value in (240,244):
                            raise SystemExit(ERRORS[value])
                        raise SystemExit('record reads require matching agents ISO and dispatcher')
                    if status==ord('E'):
                        return value
                    if status not in b'BW':
                        raise SystemExit('dispatcher stopped; inspect task before retry')
                    time.sleep(0.01)
                raise SystemExit('dispatcher timeout')
            if a.action=='replay':
                # No worker launch, registration probe, retry or queue mutation.
                start(41,0)
                receipt=ask(256+48+a.task-1)
                if receipt in ERRORS:
                    raise SystemExit(ERRORS[receipt])
                if receipt!=a.task:
                    raise SystemExit('bad replay receipt')
                try:
                    record=describe(a.task,ask)
                except IndexError:
                    raise SystemExit('malformed replay record')
                if record['state']!='done':
                    raise SystemExit('inconsistent replay record')
                return dict(mode='recorded',execution=record)
            for job in (41,96,97):
                start(job,0)
            if a.action=='agents':
                mask=ask(0)
                if mask>3:
                    raise SystemExit('discovery failed')
                return [name for i,name in enumerate(NAMES) if mask&(1<<i)]
            if a.action=='show':
                return describe(a.task,ask)
            if a.action=='run':
                result=ask(251+a.budget)
                if result in ERRORS:
                    raise SystemExit(ERRORS[result])
                if result//8+result%8>a.budget:
                    raise SystemExit('invalid batch receipt')
                return dict(completed=result%8,interrupted=result//8)
            if a.action in ('pause','resume','priority'):
                first=144+8*(a.task-1)
                ask(first)
                state=ask(first+1)
                if state&7!=1:
                    raise SystemExit('invalid transition')
                if a.action=='priority':
                    seed=64 if a.task==1 else 127+a.task
                    unchanged=bool(state&64)==(a.level=='high')
                else:
                    seed=215+a.task
                    unchanged=bool(state&128)==(a.action=='pause')
                if unchanged:
                    return {'task':a.task}
            elif a.action=='after':
                if a.parent>=a.task:
                    raise SystemExit('dependency must refer to an earlier task')
                seed=224+(a.task-1)*(a.task-2)//2+a.parent-1
            elif a.action=='pipe':
                seed=256+16*CONDITIONS.index(a.when)+8*NAMES.index(a.agent)+a.source
            elif a.action=='submit':
                seed=NAMES.index(a.agent)*64+a.value
            elif a.action=='next':
                seed=128
            else:
                seed=(136 if a.action=='cancel' else 208)+a.task-1
            result=ask(seed)
            if result in ERRORS:
                raise SystemExit(ERRORS[result])
            if not 1<=result<=8:
                raise SystemExit('bad receipt')
            return {'task':result}
        finally:
            proc.kill()


if __name__=='__main__':
    print(json.dumps(main()))
