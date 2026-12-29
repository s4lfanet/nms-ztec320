"""Pemantau yang diambil alih backend Rust (s4lfanet/nms_rust) lewat NMS_RUST_POLLERS."""
import os


def handled(name):
    names = os.environ.get('NMS_RUST_POLLERS', '').split(',')
    return name in (n.strip() for n in names)
