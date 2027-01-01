"""Offline checks for M1 fixed-address static executables."""
import struct


def validate(data):
    if not 176<=len(data)<=12288:
        raise SystemExit("bad executable size")
    if (data[:16]!=b'\x7fELF\2\1\1'+bytes(9) or struct.unpack_from('<HHIQQ',data,16)!=(2,62,1,0xd000,64)
            or struct.unpack_from('<IHHH',data,48)!=(0,64,56,2)):
        raise SystemExit('unsupported ELF header')
    for j,(flags,offset,va) in enumerate(((5,4096,0xd000),(6,8192,0x35000))):
        seg=struct.unpack_from('<IIQQQQQQ',data,64+56*j)
        if (seg[:5]!=(1,flags,offset,va,va) or seg[7]!=4096 or not 0<seg[5]<=seg[6]<=4096
                or offset+seg[5]>len(data)):
            raise SystemExit('invalid fixed segment')
