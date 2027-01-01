"""Print how many seconds the chain should wait before the next run:
8-14 minutes (random) while any sending window is open on a weekday, otherwise until the next window opens
(capped at 5 h so a single job never hits GitHub's 6 h limit)."""
import random
from datetime import datetime, timedelta, timezone

from .run import WINDOWS

now = datetime.now(timezone.utc)


def open_at(t):
    return t.weekday() < 5 and any(lo <= t.hour < hi for lo, hi in WINDOWS.values())


if open_at(now):
    wait = random.randint(420, 600)   # 7-10 min: room for ~50 e-mails in the 8-hour US window
else:
    t = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while not open_at(t):
        t += timedelta(hours=1)
    wait = int((t - now).total_seconds()) + random.randint(60, 600)
print(min(wait, 5 * 3600))
