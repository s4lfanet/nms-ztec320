"""Indeks ONU unik per OLT: frame/slot/port/onu_id -> integer.

Rumus lama `frame*100000 + slot*10000 + port*100 + onu_id` BENTROK bila onu_id >= 100
(port GPON bisa 128 ONU): 1/2/15:112 dan 1/2/16:12 sama-sama 121612, sehingga dua ONU
berbeda berebut satu baris dan statusnya berganti tiap sync.

Untuk onu_id < 100 rumus lama dipertahankan (baris yang ada tidak berubah). Untuk
onu_id >= 100 dipakai rentang terpisah (>= 1_000_000_000, muat di Integer 32-bit) yang tidak
mungkin bentrok dengan rumus lama.
"""

_BIG = 1_000_000_000


def compute_onu_index(frame, slot, port, onu_id):
    frame, slot, port, onu_id = int(frame), int(slot), int(port), int(onu_id)
    if 0 <= onu_id < 100 and 0 <= port < 100:
        return frame * 100000 + slot * 10000 + port * 100 + onu_id
    return _BIG + frame * 10_000_000 + slot * 100_000 + port * 1000 + onu_id
