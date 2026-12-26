import datetime

from quiet_hours import JST, last_quiet_window, now_jst


def test_now_is_in_japan_time():
    assert now_jst().utcoffset() == datetime.timedelta(hours=9)


def test_window_is_the_one_that_ended_last():
    night = (datetime.datetime(2026, 12, 31, 23, tzinfo=JST), datetime.datetime(2027, 1, 1, 11, tzinfo=JST))
    assert last_quiet_window(datetime.datetime(2027, 1, 1, 11, 0, 30, tzinfo=JST)) == night
    assert last_quiet_window(datetime.datetime(2027, 1, 2, 10, 59, tzinfo=JST)) == night
