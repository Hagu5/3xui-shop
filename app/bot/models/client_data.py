import time

from aiogram.utils.i18n import gettext as _

from app.bot.utils.constants import UNLIMITED
from app.bot.utils.formatting import format_remaining_time, format_size


class ClientData:
    def __init__(
        self,
        max_devices: int,
        traffic_total: int,
        traffic_remaining: int,
        traffic_used: int,
        traffic_up: int,
        traffic_down: int,
        expiry_time: str,
        devices_online: int = 0,
        last_online: int = 0,
    ) -> None:
        self._max_devices = max_devices
        self._traffic_total = traffic_total
        self._traffic_remaining = traffic_remaining
        self._traffic_used = traffic_used
        self._traffic_up = traffic_up
        self._traffic_down = traffic_down
        self._expiry_time = expiry_time
        self._devices_online = devices_online
        self._last_online = last_online

    def __str__(self) -> str:
        return (
            f"ClientData(max_devices={self._max_devices}, traffic_total={self._traffic_total}, "
            f"traffic_remaining={self._traffic_remaining}, traffic_used={self._traffic_used}, "
            f"traffic_up={self._traffic_up}, traffic_down={self._traffic_down}, "
            f"expiry_time={self._expiry_time}, devices_online={self._devices_online}, "
            f"last_online={self._last_online})"
        )

    @property
    def devices_online(self) -> int:
        return self._devices_online

    @property
    def last_online(self) -> int:
        return self._last_online

    @property
    def last_online_human(self) -> str:
        if self._last_online <= 0:
            return "-"
        delta_ms = time.time() * 1000 - self._last_online
        if delta_ms < 5 * 60_000:
            return "онлайн"
        minutes = int(delta_ms // 60_000)
        if minutes < 60:
            return f"{minutes} мин назад"
        hours = int(minutes // 60)
        if hours < 24:
            return f"{hours} ч назад"
        days = int(hours // 24)
        return f"{days} дн назад"

    @property
    def max_devices(self) -> str:
        devices = self._max_devices
        if devices == -1:
            return UNLIMITED
        return devices

    @property
    def traffic_total(self) -> str:
        return format_size(self._traffic_total)

    @property
    def raw_traffic_total(self) -> int:
        return self._traffic_total

    @property
    def raw_traffic_used(self) -> int:
        return self._traffic_used

    @property
    def traffic_remaining(self) -> str:
        return format_size(self._traffic_remaining)

    @property
    def traffic_used(self) -> str:
        return format_size(self._traffic_used)

    @property
    def traffic_up(self) -> str:
        return format_size(self._traffic_up)

    @property
    def traffic_down(self) -> str:
        return format_size(self._traffic_down)

    @property
    def expiry_time(self) -> str:
        return format_remaining_time(self._expiry_time)

    @property
    def has_subscription_expired(self) -> bool:
        current_time = time.time() * 1000
        expired = self._expiry_time != -1 and current_time > self._expiry_time
        return expired
