"""
Audit support: freeze "today" for every date/datetime lookup the app makes,
without adding a dependency (freezegun is not in requirements-dev.txt).

app.py reads the clock ~57 times, many through function-local
`from datetime import date as _date` imports, so patching a single module
global isn't enough. This swaps datetime.date / datetime.datetime on the
`datetime` module itself (picked up by every later local import) and in the
globals of each app module that imported them at load time. A metaclass makes
isinstance() treat real date objects as instances of the fakes, the same
trick freezegun uses.

Bank holidays are pinned too (England & Wales 2026-27), so income_engine never
fetches gov.uk and results don't depend on the network.
"""
import contextlib
import datetime as _dt
import sqlite3
from unittest import mock

_RealDate = _dt.date
_RealDatetime = _dt.datetime

BANK_HOLIDAYS = {
    _RealDate(2026, 12, 25), _RealDate(2026, 12, 28),
    _RealDate(2027, 1, 1), _RealDate(2027, 3, 26), _RealDate(2027, 3, 29),
}


class _DateMeta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _RealDate)


class _DatetimeMeta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _RealDatetime)


def _make_fakes(today):
    class FakeDate(_RealDate, metaclass=_DateMeta):
        @classmethod
        def today(cls):
            return _RealDate(today.year, today.month, today.day)

    noon = _RealDatetime(today.year, today.month, today.day, 12, 0, 0)

    class FakeDatetime(_RealDatetime, metaclass=_DatetimeMeta):
        @classmethod
        def now(cls, tz=None):
            return noon.replace(tzinfo=tz) if tz else noon

        @classmethod
        def today(cls):
            return noon

        @classmethod
        def utcnow(cls):
            return noon

    return FakeDate, FakeDatetime


@contextlib.contextmanager
def frozen_today(today):
    """Freeze the app's notion of today (a datetime.date) at 12:00 local/UTC."""
    import app as app_mod
    import bill_engine
    import cycle_engine
    import income_engine
    import models

    FakeDate, FakeDatetime = _make_fakes(today)
    sqlite3.register_adapter(FakeDate, lambda d: d.isoformat())
    sqlite3.register_adapter(FakeDatetime, lambda d: d.isoformat(" "))

    patches = [mock.patch.object(_dt, "date", FakeDate), mock.patch.object(_dt, "datetime", FakeDatetime),
               mock.patch.object(income_engine, "get_bank_holidays", return_value=set(BANK_HOLIDAYS))]
    for mod in (app_mod, cycle_engine, income_engine, bill_engine, models):
        for name, val in list(vars(mod).items()):
            if val is _RealDate:
                patches.append(mock.patch.object(mod, name, FakeDate))
            elif val is _RealDatetime:
                patches.append(mock.patch.object(mod, name, FakeDatetime))
    for p in patches:
        p.start()
    # Forecast results are cached per user/day; never reuse across frozen days.
    app_mod.forecast_cache.clear()
    try:
        yield
    finally:
        for p in reversed(patches):
            p.stop()
