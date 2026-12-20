"""Per-process rate limits for credential checks."""

import time
from collections import OrderedDict, deque

windows = OrderedDict()


def throttle(key, maximum, seconds):
    now = time.monotonic()
    hits = windows.setdefault(key, deque())
    windows.move_to_end(key)
    if len(windows) > 4096:
        windows.popitem(last=False)
    while hits and hits[0] <= now - seconds:
        hits.popleft()
    if len(hits) >= maximum:
        return False
    hits.append(now)
    return True
