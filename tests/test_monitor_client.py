import contextlib
import importlib.util
import io
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

from .test_mod_tool import mod


@unittest.skipUnless(importlib.util.find_spec("psutil"), "监控模块需安装上游依赖 psutil")
class MonitorClientTests(unittest.TestCase):
    def setUp(self):
        source = pathlib.Path(mod.__file__).with_name("perf_monitor.py")
        spec = importlib.util.spec_from_file_location("monitor_client_test", source)
        self.monitor = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"mod_tool": mod}), mock.patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(self.monitor)

    def test_monitor_selects_jp_and_ignores_other_install_even_if_it_is_the_only_process(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            selected = types.SimpleNamespace(info={"name": "AzurPromiliaJP.exe", "exe": str(root / "AzurPromiliaJP.exe")})
            foreign = types.SimpleNamespace(info={"name": "AzurPromiliaJP.exe", "exe": str(root / "other/AzurPromiliaJP.exe")})
            cn = types.SimpleNamespace(info={"name": "AzurPromilia.exe", "exe": str(root / "AzurPromilia.exe")})
            with mock.patch.object(mod,"GAME_EXE_NAME","AzurPromiliaJP.exe"), mock.patch.object(self.monitor.psutil,"process_iter",return_value=[cn,selected]):
                self.assertIs(self.monitor.find_game_process(root),selected)
            with mock.patch.object(mod,"GAME_EXE_NAME","AzurPromiliaJP.exe"), mock.patch.object(self.monitor.psutil,"process_iter",return_value=[foreign]):
                self.assertIsNone(self.monitor.find_game_process(root / "target"))

    def test_monitor_record_accepts_client_on_either_side_of_command(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "AzurPromiliaJP.exe").touch()
            (root / "AzurPromiliaJP_Data").mkdir()
            for args in (["--client","jp","--game-dir",str(root),"record"], ["record","--game-dir",str(root),"--client","jp"]):
                with mock.patch.object(sys,"argv",["perf_monitor.py",*args]), mock.patch.object(self.monitor,"cmd_record",return_value=0), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.monitor.main(),0)
                self.assertEqual(mod.GAME_EXE_NAME,"AzurPromiliaJP.exe")
