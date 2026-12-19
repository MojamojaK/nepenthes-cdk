import datetime
import os

# Japan has no daylight saving time, so a fixed offset is enough.
JST = datetime.timezone(datetime.timedelta(hours=9))

QUIET_START_HOUR = int(os.environ["QUIET_START_HOUR"])
QUIET_END_HOUR = int(os.environ["QUIET_END_HOUR"])


def now_jst():
    return datetime.datetime.now(JST)


def is_quiet(now):
    """Whether now is in the quiet time, which runs past midnight."""
    return now.hour >= QUIET_START_HOUR or now.hour < QUIET_END_HOUR


def last_quiet_window(now):
    """Start and end of the quiet time that ended most recently."""
    end = now.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
    if end > now:
        end -= datetime.timedelta(days=1)
    start = end.replace(hour=QUIET_START_HOUR) - datetime.timedelta(days=1)
    return start, end
