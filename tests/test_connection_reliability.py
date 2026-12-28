"""Offline regression tests for hub polling and safe command retries."""
import ast
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, AsyncMock
import logging
import requests
from time import monotonic
ROOT=Path(__file__).parents[1] / "custom_components" / "light_manager_air"
def extract(path,name,cls=None,scope=None):
    tree=ast.parse((ROOT/path).read_text())
    body=next(n.body for n in tree.body if isinstance(n,ast.ClassDef) and n.name==cls) if cls else tree.body
    f=next(n for n in body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name==name)
    scope=dict(scope or {})
    exec(compile(ast.Module(body=[f],type_ignores=[]),path,"exec"),scope)
    return scope[name]
recent=extract("coordinator.py","recent_poll_success",scope={"datetime":datetime})
NOW=datetime(2026,12,27,0,0,tzinfo=timezone.utc)
def handler(age=100,ok=True,enabled=True):
    return SimpleNamespace(_unsubscribe=object() if enabled else None,last_outcome=ok,
            last_success=(NOW-timedelta(seconds=age)).isoformat(),_interval_seconds=180,
            _updating=False,last_completed_attempt=1,_handle_update=AsyncMock())
class PollTests(unittest.TestCase):
    def test_exact_timestamp_and_timeout(self):
        for age in (0,180,240):
            self.assertEqual(recent(handler(age),NOW),NOW-timedelta(seconds=age))
        for age in (241,-1):
            self.assertIsNone(recent(handler(age),NOW))
        self.assertIsNone(recent(handler(ok=False),NOW))
        self.assertIsNone(recent(handler(enabled=False),NOW))

class FakeCoordinator:
    def __init__(self,weather):
        self._update_handlers={"markers":handler(enabled=False),"weather":weather}
        self._force_marker_refresh=False
        self._health_has_success=True
        self._health_failures=0
        self.health_error_count=0
        self._last_marker_poll_attempt=0
        self.health_last_success=None
        self.device_id="test"
        self.entry=SimpleNamespace(options={"markers":False})
        self.light_manager=SimpleNamespace(load_markers=Mock(),load_health=Mock())
        self.hass=SimpleNamespace(bus=SimpleNamespace(async_fire=Mock()))
        self.async_fetch=AsyncMock()
class UpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.update=extract("coordinator.py","_async_update_data","LightManagerAirCoordinator",
            {"datetime":datetime,"timezone":timezone,"monotonic":monotonic,"recent_poll_success":recent,
             "CONF_ENABLE_MARKER_UPDATES":"markers","DATA_UPDATE_EVENT":"event","UpdateFailed":RuntimeError,
             "_LOGGER":logging.getLogger(__name__)})
    async def test_weather_reuse_skips_request(self):
        h=handler()
        h.last_success=(datetime.now(timezone.utc)-timedelta(seconds=30)).isoformat()
        c=FakeCoordinator(h)
        await self.update(c)
        c.async_fetch.assert_not_awaited()
        self.assertEqual(c.health_last_success,datetime.fromisoformat(h.last_success))
    async def test_failed_weather_uses_lightweight_probe_not_markers(self):
        c=FakeCoordinator(handler(ok=False))
        await self.update(c)
        c.async_fetch.assert_awaited_once_with("health",c.light_manager.load_health)
    async def test_initial_discovery_and_explicit_command_feedback_preserved(self):
        c=FakeCoordinator(handler())
        c._health_has_success=False
        await self.update(c)
        c.async_fetch.assert_awaited_once_with("markers",c.light_manager.load_markers)
        c._update_handlers["weather"]._handle_update.assert_awaited_once()
        c.async_fetch.reset_mock()
        c._force_marker_refresh=True
        await self.update(c)
        c.async_fetch.assert_awaited_once_with("markers",c.light_manager.load_markers)

class SendTests(unittest.TestCase):
    def setUp(self):
        self.calls=[]
        self.http=SimpleNamespace(exceptions=requests.exceptions,get=Mock(),post=Mock())
        self.send=extract("lmair.py","send","_LMConnector",
            {"requests":self.http,"Response":object})
        self.connector=SimpleNamespace(_username=None,_password=None,_lm_url="http://test",
            DEFAULT_TIMEOUT=1000,CONTROL_TIMEOUT=3000,_request_slot=self.slot)
        self.response=SimpleNamespace(status_code=200)
    @contextmanager
    def slot(self,command):
        self.calls.append(("enter",command))
        try:yield
        finally:self.calls.append(("exit",command))
    def test_read_retry_releases_slot(self):
        self.http.get.side_effect=[requests.exceptions.ReadTimeout(),self.response]
        self.assertIs(self.send(self.connector,"/weather.json",retry=True,timeout=2000),self.response)
        self.assertEqual(self.calls,[("enter",False),("exit",False),("enter",False),("exit",False)])
    def test_control_read_timeout_is_never_replayed(self):
        self.http.post.side_effect=requests.exceptions.ReadTimeout()
        with self.assertRaises(ConnectionError):
            self.send(self.connector,"/control",cmd={"a":"b"},retry=True)
        self.assertEqual(self.http.post.call_count,1)
    def test_control_connect_retry_stays_in_order(self):
        self.http.post.side_effect=[requests.exceptions.ConnectTimeout(),self.response]
        self.assertIs(self.send(self.connector,"/control",cmd={"a":"b"},retry=True),self.response)
        self.assertEqual(self.calls,[("enter",True),("exit",True)])
class CompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_post_command_default_preserves_marker_refresh(self):
        refresh=extract("coordinator.py","async_refresh_after_command","LightManagerAirCoordinator",
            {"CONF_REDUCE_AIR_TRAFFIC":"reduce","CONF_ENABLE_MARKER_UPDATES":"markers"})
        for options, expected in (({"markers":False},True),({"reduce":False,"markers":False},True),
                                  ({"reduce":True,"markers":True},True),({"reduce":True,"markers":False},False)):
            c=SimpleNamespace(entry=SimpleNamespace(options=options),_force_marker_refresh=False,async_refresh=AsyncMock())
            await refresh(c)
            self.assertEqual(c._force_marker_refresh,expected)
            self.assertEqual(c.async_refresh.await_count,int(expected))

    async def test_default_and_reduced_reads(self):
        for name,path in (("load_params","/params.json"),("load_weather","/weather.json")):
            method=extract("lmair.py",name,"_LMConnector",{"json":__import__("json")})
            for reduced in (False,True):
                c=SimpleNamespace(reduce_air_traffic=reduced,send=Mock(return_value=SimpleNamespace(content=b"{}")))
                method(c)
                self.assertEqual(c.send.call_args.args[0],path)
                self.assertEqual(c.send.call_args.kwargs["retry"],not reduced)

if __name__=="__main__":unittest.main()
