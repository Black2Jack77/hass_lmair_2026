"""DataUpdateCoordinator for Light Manager Air."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from time import monotonic

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_USERNAME, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    DEFAULT_RADIO_POLLING_INTERVAL,
    CONF_MARKER_UPDATE_INTERVAL,
    DEFAULT_MARKER_UPDATE_INTERVAL,
    CONF_ENABLE_RADIO_BUS,
    CONF_RADIO_POLLING_INTERVAL,
    CONF_ENABLE_MARKER_UPDATES,
    CONF_REDUCE_AIR_TRAFFIC,
    CONF_ENABLE_WEATHER_UPDATES,
    CONF_WEATHER_UPDATE_INTERVAL,
    DEFAULT_WEATHER_UPDATE_INTERVAL,
)
from .lmair import LMAir

_LOGGER = logging.getLogger(__name__)


RADIO_SIGNAL_EVENT = f"radio_signal"
DATA_UPDATE_EVENT = f"{DOMAIN}_data_update"


def recent_poll_success(handler, now):
    """Reuse a completed successful poll only within its actual freshness window."""
    if handler._unsubscribe is None or handler.last_outcome is not True:
        return None
    try:
        stamp=datetime.fromisoformat(handler.last_success)
        age=(now-stamp).total_seconds()
    except (TypeError,ValueError,AttributeError,OverflowError):
        return None
    if 0<=age<=min(300,max(60,handler._interval_seconds+60)):
        return stamp
    return None


class UpdateHandler:
    """Handles periodic updates for a specific feature."""

    def __init__(self, hass, coordinator, update_type, default_interval):
        """Initialize the update handler."""
        self._hass = hass
        self._coordinator = coordinator
        self._update_type = update_type
        self._default_interval = default_interval
        self._unsubscribe = None
        self._updating = False
        self._failed = False
        self.attempts = 0
        self.successes = 0
        self.failures = 0
        self.last_success = None
        self.last_failure = None
        self.last_failure_type = None
        self.last_result_count = None
        self.skipped_overlaps = 0
        self.skipped_backoff = 0
        self.discarded_updates = 0
        self.consecutive_failures = 0
        self.last_completed_attempt = 0
        self.last_outcome = None
        self.last_completed_at = None
        self._interval_seconds = default_interval / 1000
        self._next_retry_at = 0.0
        self._generation = 0

    def _record_success(self, result):
        """Track a successful poll and its actual reception time."""
        self.successes += 1
        self.consecutive_failures = 0
        self._next_retry_at = 0.0
        self.last_completed_attempt = self.attempts
        self.last_completed_at = monotonic()
        self.last_outcome = True
        self.last_success = datetime.now(timezone.utc).isoformat()
        self.last_result_count = len(result)
        if self._failed:
            _LOGGER.debug("Light Manager Air %s polling recovered", self._update_type)
            self._failed = False

    def _publish_result(self, result):
        """Publish radio events or the fresh feature data."""
        # Special handling for Radio Bus signals
        if self._update_type == "radio_signals":
            for signal in result:
                self._hass.bus.async_fire(RADIO_SIGNAL_EVENT, {
                    "code": signal.get("signal_type") + "_" + signal.get("signal_code")
                })
        else:
            setattr(self._coordinator, self._update_type, result)
            self._hass.bus.async_fire(DATA_UPDATE_EVENT, {
                "device_id": self._coordinator.device_id
            })

    def _record_failure(self, err):
        """Update diagnostics without republishing stale feature data."""
        self.failures += 1
        self.consecutive_failures += 1
        self.last_completed_attempt = self.attempts
        self.last_completed_at = monotonic()
        self.last_outcome = False
        # A three-minute weather schedule already provides backoff;
        # do not accidentally skip another whole interval on failure.
        if self.consecutive_failures >= 2 and self._interval_seconds < 120:
            limit = 30 if self._update_type == "radio_signals" else 120
            delay = max(self._interval_seconds, min(
                limit, self._interval_seconds * 2 ** min(self.consecutive_failures - 1, 7)
            ))
            self._next_retry_at = self.last_completed_at + delay
        self.last_failure = datetime.now(timezone.utc).isoformat()
        self.last_failure_type = type(err.__cause__ or err).__name__
        self._failed = True
        if self.consecutive_failures == 3:
            _LOGGER.warning("Light Manager Air %s polling repeatedly failed: %s", self._update_type, err)
        else:
            _LOGGER.debug("Light Manager Air %s polling failed: %s", self._update_type, err)
        # Publish diagnostic counters immediately, without republishing
        # stale weather entities as fresh data.
        self._coordinator.async_update_listeners()

    async def _handle_update(self, _now=None, generation=None):
        """Handle the update."""
        if generation is not None and generation != self._generation:
            return
        if self._updating:
            self.skipped_overlaps += 1
            return
        if self._next_retry_at and monotonic() < self._next_retry_at:
            self.skipped_backoff += 1
            return
        if self._coordinator.light_manager:
            self._updating = True
            self.attempts += 1
            generation = self._generation
            try:
                # Dynamically call the corresponding method
                update_method = getattr(self._coordinator.light_manager, f"load_{self._update_type}")
                result = await self._coordinator.async_fetch(self._update_type, update_method)
                if generation != self._generation:
                    self.discarded_updates += 1
                    return
                self._record_success(result)
                self._publish_result(result)

            except ConnectionError as err:
                if generation != self._generation:
                    self.discarded_updates += 1
                    return
                self._record_failure(err)
            finally:
                self._updating = False

    def start(self, update_interval=None, *, immediate=True):
        """Start periodic updates."""
        if self._unsubscribe:
            return

        if not isinstance(update_interval, int) or update_interval <= 0:
            update_interval = self._default_interval

        self._interval_seconds = update_interval / 1000
        generation = self._generation

        async def update(now=None):
            await self._handle_update(now, generation)

        self._unsubscribe = async_track_time_interval(
            self._hass,
            update,
            timedelta(milliseconds=update_interval)
        )

        if immediate:
            self._hass.async_create_task(update())

    def stop(self):
        """Stop periodic updates."""
        self._generation += 1
        self._next_retry_at = 0.0
        self.consecutive_failures = 0
        self.last_outcome = None
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None


class LightManagerAirCoordinator(DataUpdateCoordinator):
    """Class to manage fetching Light Manager Air data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=60),
        )
        self.entry = entry
        self.device_id = None
        self.light_manager = None
        self.zones = []
        self.scenes = []
        self.markers = []
        self.weather_channels = []
        self._device_info = None
        self._fetch_tasks = {}
        self._health_failures = 0
        self._health_has_success = False
        self.health_last_success = None
        self.health_error_count = 0
        self._last_marker_poll_attempt = 0
        self._force_marker_refresh = False

        self._update_handlers = {
            "radio": UpdateHandler(hass, self, "radio_signals", DEFAULT_RADIO_POLLING_INTERVAL),
            "markers": UpdateHandler(hass, self, "markers", DEFAULT_MARKER_UPDATE_INTERVAL),
            "weather": UpdateHandler(hass, self, "weather_channels", DEFAULT_WEATHER_UPDATE_INTERVAL)
        }

    def _start_enabled_update_handler(self, *, initial=False):
        """Start all enabled features."""
        if self.entry.options.get(CONF_ENABLE_RADIO_BUS, True):
            self._update_handlers["radio"].start(
                self.entry.options.get(CONF_RADIO_POLLING_INTERVAL)
            )

        if self.entry.options.get(CONF_ENABLE_MARKER_UPDATES, True):
            self._update_handlers["markers"].start(
                self.entry.options.get(CONF_MARKER_UPDATE_INTERVAL),
                immediate=not initial,
            )

        if self.entry.options.get(CONF_ENABLE_WEATHER_UPDATES, True):
            self._update_handlers["weather"].start(
                self.entry.options.get(CONF_WEATHER_UPDATE_INTERVAL),
                immediate=not initial or self._update_handlers["weather"]._failed,
            )

    async def _handle_options_update(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Handle options update."""
        for handler in self._update_handlers.values():
            handler.stop()

        self.light_manager.set_reduce_air_traffic(entry.options.get(CONF_REDUCE_AIR_TRAFFIC, False))
        self._start_enabled_update_handler()

    async def async_setup(self):
        """Set up the coordinator."""
        url = self.entry.data[CONF_HOST]
        username = self.entry.data[CONF_USERNAME]
        password = self.entry.data[CONF_PASSWORD]

        try:
            self.light_manager = await self.hass.async_add_executor_job(
                LMAir, url, username, password
            )
            self.light_manager.set_reduce_air_traffic(self.entry.options.get(CONF_REDUCE_AIR_TRAFFIC, False))
            self.zones, self.scenes = await self.hass.async_add_executor_job(
                self.light_manager.load_fixtures, True
            )
        except ConnectionError as err:
            raise ConfigEntryNotReady(err) from err

        device_registry = dr.async_get(self.hass)
        self._device_info = {
            "identifiers": {(DOMAIN, self.light_manager.mac_address)},
            "name": f"Light Manager Air",
            "manufacturer": "jbmedia",
            "model": "Light Manager Air",
            "sw_version": self.light_manager.fw_version,
        }
        device = device_registry.async_get_or_create(config_entry_id=self.entry.entry_id, **self.device_info)

        self.device_id = device.id

        for handler in self._update_handlers.values():
            self.entry.async_on_unload(handler.stop)

        # Listen for options updates
        self.entry.async_on_unload(
            self.entry.add_update_listener(self._handle_options_update)
        )

    @property
    def device_info(self):
        """Return device info."""
        return self._device_info

    async def async_fetch(self, update_type, update_method):
        """Share an in-flight request between periodic and requested updates."""
        task = self._fetch_tasks.get(update_type)
        if task is None:
            async def fetch():
                try:
                    return await self.hass.async_add_executor_job(update_method)
                finally:
                    self._fetch_tasks.pop(update_type, None)

            task = self.hass.async_create_task(fetch())
            self._fetch_tasks[update_type] = task
        return await asyncio.shield(task)

    async def async_stop(self):
        """Stop timers and drain outstanding polling before unloading."""
        for handler in self._update_handlers.values():
            handler.stop()
        if self._fetch_tasks:
            await asyncio.gather(*tuple(self._fetch_tasks.values()), return_exceptions=True)

    async def async_refresh_after_command(self):
        """Request fresh marker data after an explicitly acknowledged command."""
        if (self.entry.options.get(CONF_REDUCE_AIR_TRAFFIC, False)
                and not self.entry.options.get(CONF_ENABLE_MARKER_UPDATES, True)):
            return
        self._force_marker_refresh = True
        await self.async_refresh()

    async def _async_update_data(self):
        """Refresh hub health using real successful polls, not cached state writes."""
        marker_handler = self._update_handlers["markers"]
        weather_handler = self._update_handlers["weather"]
        force = self._force_marker_refresh
        self._force_marker_refresh = False
        marker_enabled = self.entry.options.get(CONF_ENABLE_MARKER_UPDATES, True)
        first_success = not self._health_has_success
        reuse_poll = (
            not first_success and not force and marker_enabled
            and marker_handler._unsubscribe is not None
            and not marker_handler._updating
            and marker_handler.last_outcome is not None
            and marker_handler.last_completed_attempt > self._last_marker_poll_attempt
            and monotonic() - marker_handler.last_completed_at <= 60
        )
        self._last_marker_poll_attempt = marker_handler.last_completed_attempt
        stamp = None
        try:
            if reuse_poll:
                if not marker_handler.last_outcome:
                    raise ConnectionError("Recent marker polling failed")
                stamp = datetime.fromisoformat(marker_handler.last_success)
            elif first_success or force or marker_enabled:
                # Retain initial discovery and explicit post-command feedback.
                self.markers = await self.async_fetch("markers", self.light_manager.load_markers)
                stamp = datetime.now(timezone.utc)
            else:
                # With marker polling disabled, a recent successful weather
                # request is sufficient proof that the hub is reachable.
                stamp = recent_poll_success(weather_handler,datetime.now(timezone.utc))
                if stamp is None:
                    await self.async_fetch("health", self.light_manager.load_health)
                    stamp = datetime.now(timezone.utc)
        except ConnectionError as err:
            self._health_failures += 1
            self.health_error_count += 1
            if first_success or self._health_failures >= 3:
                raise UpdateFailed(err) from err
            _LOGGER.debug("Light Manager Air health probe failed: %s",err)
            return

        self._health_has_success = True
        self._health_failures = 0
        # A re-used poll keeps its original reception time.
        self.health_last_success = max(stamp,self.health_last_success or stamp)
        if first_success:
            # Route initial weather through the regular handler so its
            # successful reception is recorded from the very first packet.
            await weather_handler._handle_update()

        self.hass.bus.async_fire(DATA_UPDATE_EVENT, {"device_id": self.device_id})
