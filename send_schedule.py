"""How many emails may go out right now: daily cap, warm-up, and sending hours.

A brand-new sending address that suddenly sends 200 emails looks exactly like
spam. Warm-up starts small and grows each week until it reaches the daily
limit, and sending only happens during business hours on the days chosen::

    plan = SendPlan(daily_limit=100, warmup=True, warmup_start=15,
                    warmup_step=10, window_start=9, window_end=17,
                    weekdays=(0, 1, 2, 3, 4))
    plan.cap_for(today, first_send=date_of_first_email)   # 25 in week 2
    plan.in_window(now)                                   # False on Saturday
    plan.allowance(now, sent_today=7, first_send=...)     # 18

Everything counts against the cap: first emails and follow-ups alike.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional, Tuple

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass
class SendPlan:
    daily_limit: int = 50
    warmup: bool = True
    warmup_start: int = 15
    warmup_step: int = 10
    window_start: int = 9      # hour, 24h clock, inclusive
    window_end: int = 17       # hour, exclusive
    weekdays: Tuple[int, ...] = field(default=(0, 1, 2, 3, 4))

    @classmethod
    def from_settings(cls, settings: dict) -> "SendPlan":
        days = settings.get("send_days")
        if isinstance(days, str):
            days = [int(d) for d in days.split(",") if d.strip().isdigit()]
        return cls(
            daily_limit=max(1, int(settings.get("daily_limit") or 50)),
            warmup=bool(settings.get("warmup_enabled", True)),
            warmup_start=max(1, int(settings.get("warmup_start") or 15)),
            warmup_step=max(0, int(settings.get("warmup_step", 10) or 0)),
            window_start=int(settings.get("send_window_start", 9)),
            window_end=int(settings.get("send_window_end", 17)),
            weekdays=tuple(days) if days else (0, 1, 2, 3, 4),
        )

    def cap_for(self, day: datetime, first_send: Optional[datetime] = None) -> int:
        """The most emails allowed on ``day``."""
        if not self.warmup:
            return self.daily_limit
        if first_send is None:
            return min(self.daily_limit, self.warmup_start)
        weeks = max(0, (day.date() - first_send.date()).days // 7)
        return min(self.daily_limit, self.warmup_start + weeks * self.warmup_step)

    def in_window(self, now: datetime) -> bool:
        if now.weekday() not in self.weekdays:
            return False
        start, end = self.window_start, self.window_end
        if start == end:
            return True
        if start < end:
            return start <= now.hour < end
        return now.hour >= start or now.hour < end  # window across midnight

    def allowance(self, now: datetime, *, sent_today: int,
                  first_send: Optional[datetime] = None,
                  ignore_window: bool = False) -> int:
        """How many more may go out right now (0 outside the window)."""
        if not ignore_window and not self.in_window(now):
            return 0
        return max(0, self.cap_for(now, first_send) - sent_today)

    def next_window(self, now: datetime) -> datetime:
        """When sending may next begin (``now`` if it already may)."""
        if self.in_window(now):
            return now
        probe = now.replace(minute=0, second=0, microsecond=0)
        for _ in range(24 * 8):
            probe += timedelta(hours=1)
            if self.in_window(probe):
                return probe
        return now

    def describe(self, now: datetime, first_send: Optional[datetime] = None) -> str:
        days = ", ".join(DAY_NAMES[d] for d in sorted(self.weekdays)) or "no days"
        cap = self.cap_for(now, first_send)
        warm = (f" (warming up: {cap} today, +{self.warmup_step}/week up to "
                f"{self.daily_limit})" if self.warmup and cap < self.daily_limit else "")
        return (f"Up to {cap}/day{warm}, {self.window_start:02d}:00–"
                f"{self.window_end:02d}:00 on {days}")
