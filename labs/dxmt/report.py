#!/usr/bin/env python3
"""Read a single-queue DXMT lab transcript, never add overlapping intervals."""
from pathlib import Path
from statistics import median
import math, re, sys

def require(ok, message):
    if not ok:
        raise ValueError(message)

def parse(path):
    text = Path(path).read_text(errors="replace")
    rows = []
    for m in re.finditer(r"LABGPU (\d+) (\w+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)", text):
        seq,kind,r,c,b,cl,t0,t1,err = m.groups()
        require(int(seq) == len(rows)+1 and err == '0' and 0 < int(t0) <= int(t1),m.group())
        rows.append((kind,*map(int,(r,c,b,cl,t0,t1))))
    require(re.findall(r"LABEND (\d+) (\d+)",text)==[(str(len(rows)),str(len(rows)))],"incomplete queue report")
    return rows,text

def stats(label, data):
    us = sorted(t/1000. for t in data)
    print(f"{label:12s} n={len(us):3d} median={median(us):8.2f} us p95={us[math.ceil(len(us)*.95)-1]:8.2f} us")

def passes(path):
    names=['single','clear8','rebind8','strips8']
    rows,text = parse(path)
    require(len(rows)==334 and 'RESULT: PASS: 64 rounds x 4 variants' in text and
            re.findall(r'PASS (\w+) image 5133232 guard=4320', text) == names + ['rebind8'],
            'missing complete image, guard, replay or timing verification')
    for i in range(4):
        require(rows[i*3][0] == 'execute' and rows[i*3+1][3] == 1 and rows[i*3+2][0]=='signal',
                'missing calibration copy')
    cmds=rows[12:-2]
    require(rows[-2][3]==1 and rows[-1][0]=='signal','missing final replay')
    result=[[] for _ in range(4)]
    elapsed=[]
    for j in range(64):
        batch=cmds[5*j:5*j+5]
        require(batch[-1][0]=='signal','signal expected')
        for k,cmd in enumerate(batch[:4]):
            index=(k+j)%4
            require(cmd[0]=='execute' and cmd[1:5]==rows[3*index][1:5] and cmd[1]>0 and
                    cmd[2]==cmd[3]==0 and cmd[6]>cmd[5],'unexpected encoder sequence')
            if j>=12:
                result[index].append(cmd[6]-cmd[5])
        if j>=12:
            elapsed.append(max(c[6] for c in batch[:4])-min(c[5] for c in batch[:4]))
    print(Path(path).stem, 'render encoders',*(rows[3*i][1] for i in range(4)))
    for name,times in zip(names,result):
        stats(name,times)
    stats('whole batch',elapsed)


def compute(path):
    rows,text = parse(path)
    require(len(rows) == 158 and "PASS compute" in text and
            text.count("RGBA16F channels=20532928 wrong=0 guard_changes=0")==3,"missing compute proof")
    require(all(r[0]=="signal" for r in rows[1::2]),"missing signal")
    work=rows[::2]
    require(work[0][1:5]==(0,0,1,0),"missing upload")
    for i,name in enumerate(['8x8','16x8','32x4']):
        chunk = work[1+i*26:1+(i+1)*26]
        require(chunk[0][1:5]==chunk[-1][1:5]==(0,0,1,0),"unexpected copy")
        require(all(r[0]=="execute" and r[1:5]==(0,1,0,0) and r[6]>r[5]
                    for r in chunk[1:-1]),"unexpected compute schedule")
        stats(name,[r[6]-r[5] for r in chunk[5:-1]])

if __name__=='__main__':
    for p in sys.argv[1:]:
        if 'PASS compute' in Path(p).read_text(errors="replace"):
            compute(p)
        else:
            passes(p)
