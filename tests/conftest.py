import os
import time

import pytest

from plexlm import fs
from plexlm.planner import PlanOptions

OLD = time.time() - 10 * 86400


def make_tree(root, files):
    """files: {relative path: size in bytes}. Files are filled with distinct bytes and dated 10 days ago."""
    for i, (rel, size) in enumerate(files.items()):
        p = os.path.join(root, *rel.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as fh:
            fh.write(bytes([i % 251]) * size)
        os.utime(p, (OLD, OLD))


def snapshot(root):
    """{relative path: file bytes} for every file under root."""
    out = {}
    for e in fs.inventory(str(root)):
        with open(os.path.join(root, *e.rel.split('/')), 'rb') as fh:
            out[e.rel] = fh.read()
    return out


@pytest.fixture
def opts():
    # sizes in tests are bytes, so "samples" are anything under 50 bytes
    return PlanOptions(sample_max_bytes=50, min_age_seconds=3600)
