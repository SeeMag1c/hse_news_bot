from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


def local_to_utc(local: datetime, zone: ZoneInfo) -> datetime:
    # fold=0 picks the first instant at a repeated time. Walk to the first
    # valid wall time if the clock jumps over the requested time.
    while True:
        instant = local.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == local:
            return instant
        local = local.replace(second=0, microsecond=0) + timedelta(minutes=1)


def due_slots(
    start: datetime, end: datetime, wall_time: time, weekdays: int, zone: ZoneInfo
) -> Iterator[datetime]:
    day = start.astimezone(zone).date() - timedelta(days=1)
    last = end.astimezone(zone).date()
    while day <= last:
        if weekdays & (1 << day.weekday()):
            instant = local_to_utc(datetime.combine(day, wall_time), zone)
            if start <= instant <= end:
                yield instant
        day += timedelta(days=1)
