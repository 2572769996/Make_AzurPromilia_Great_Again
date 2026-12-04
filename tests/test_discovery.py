import contextlib
import io
import os
import pathlib
import sys
import tempfile
import unittest
import winreg
from unittest import mock

from .test_mod_tool import mod, stock_ggm


@contextlib.contextmanager
def registry(entries):
    # Only replace the OS registry boundary; directories and discovery are real.
    def open_key(parent, subkey, *_):
        hive, prefix = parent if isinstance(parent, tuple) else (parent, "")
        key = (hive, prefix + "\\" + subkey if prefix else subkey)
        if key not in entries:
            raise FileNotFoundError(key)
        return contextlib.nullcontext(key)

    def enum_key(key, index):
        children = [p[len(key[1]) + 1:] for h, p in entries
                    if h == key[0] and p.startswith(key[1] + "\\")
                    and "\\" not in p[len(key[1]) + 1:]]
        try:
            return children[index]
        except IndexError:
            raise OSError("end")

    def enum_value(key, index):
        try:
            name, value = list(entries[key].items())[index]
            return name, value, winreg.REG_SZ
        except IndexError:
            raise OSError("end")

    def query(key, name):
        try:
            return entries[key][name], winreg.REG_SZ
        except KeyError:
            raise FileNotFoundError(name)

    with mock.patch.multiple(winreg, OpenKey=open_key, EnumKey=enum_key,
                             EnumValue=enum_value, QueryValueEx=query):
        yield


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        tool = self.root / "tool"
        patch = mock.patch.multiple(mod, TOOL_DIR=tool, MOD_DIR=tool,
                                    STATE_FILE=tool / "state.json", create=True)
        patch.start()
        self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ, {"AZUR_GAME_DIR": ""})
        env.start()
        self.addCleanup(env.stop)

    def game(self, name, client="jp"):
        root = self.root / name
        root.mkdir()
        stem = "AzurPromiliaJP" if client == "jp" else "AzurPromilia"
        (root / (stem + ".exe")).touch()
        data = root / (stem + "_Data")
        data.mkdir()
        (data / "boot.config").write_bytes(b"build-guid=test\ngc-max-time-slice=3\n")
        (data / "globalgamemanagers").write_bytes(stock_ggm(948344 if client == "jp" else 941776))
        return root

    def test_japanese_launcher_uninstall_finds_sibling_game_and_deduplicates_views(self):
        game = self.game("AZUPRO_JP")
        launcher = self.root / "AZUPRO_JP_Gamelauncher" / "AZUPRO_JP_Gamelauncher.exe"
        base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        entries = {(winreg.HKEY_LOCAL_MACHINE, base): {},
                   (winreg.HKEY_LOCAL_MACHINE, base + r"\product-guid"): {
                       "DisplayName": "アズールプロミリア",
                       "DisplayIcon": f'"{launcher}",0'}}
        with registry(entries):
            hits = mod.discover_game_roots_from_registry()
        self.assertEqual([p for p, _ in hits], [game])

    def test_jp_execution_trace_and_environment_path_are_recognized(self):
        game = self.game("custom game")
        trace = r"Software\Classes\Local Settings\Software\Microsoft\Windows\Shell\MuiCache"
        entries = {(winreg.HKEY_CURRENT_USER, trace): {
            str(game / "AzurPromiliaJP.exe") + ".FriendlyAppName": "アズールプロミリア"}}
        with registry(entries):
            self.assertEqual([p for p, _ in mod.discover_game_roots_from_registry()], [game])
        with mock.patch.dict(os.environ, {"AZUR_TEST_GAME": str(game)}):
            self.assertIn(game, mod._expand_game_root_candidates('"%AZUR_TEST_GAME%\\AzurPromiliaJP.exe",0'))

    def test_explicit_invalid_directory_cannot_fall_back_to_another_install(self):
        game = self.game("existing", "cn")
        with self.assertRaises(SystemExit):
            mod.resolve_game_root(explicit_dir=str(game / "missing"))

    def test_client_filter_and_multiple_install_selection(self):
        cn = self.game("cn", "cn")
        jp1 = self.game("jp one")
        jp2 = self.game("jp two")
        with mock.patch.object(mod, "discover_game_roots_from_registry", return_value=[(cn,"registry"),(jp1,"registry"),(jp2,"registry")]):
            with self.assertRaises(SystemExit):
                mod.resolve_game_root(client="jp")
            with mock.patch.object(sys.stdin,"isatty",return_value=True), mock.patch("builtins.input", side_effect=["bad","2"]), contextlib.redirect_stdout(io.StringIO()):
                selected, _ = mod.resolve_game_root(client="jp",allow_interactive=True)
            self.assertEqual(selected,jp2)

    def test_multiple_install_can_be_cancelled_without_writing(self):
        jp1, jp2 = self.game("jp1"), self.game("jp2")
        with mock.patch.object(mod,"discover_game_roots_from_registry",return_value=[(jp1,"r"),(jp2,"r")]), mock.patch.object(sys.stdin,"isatty",return_value=True), mock.patch("builtins.input",side_effect=["0", EOFError()]), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                mod.resolve_game_root(allow_interactive=True)
        self.assertFalse((mod.TOOL_DIR / "backup").exists())

    def test_cli_accepts_client_and_game_directory_before_or_after_command(self):
        jp = self.game("jp")
        for args in (["--game-dir",str(jp),"--client","jp","status"],
                     ["status","--client","jp","--game-dir",str(jp)]):
            output = io.StringIO()
            with mock.patch.object(sys,"argv",[str(mod.__file__),*args]), contextlib.redirect_stdout(output):
                mod.main()
            self.assertIn("AzurPromiliaJP.exe",output.getvalue())
            self.assertIn("3500.00",output.getvalue())
        self.assertFalse((jp / "AzurOptMod").exists())

    def test_nolog_launch_and_monitor_use_selected_client_from_tool_directory(self):
        jp = self.game("jp")
        (mod.TOOL_DIR).mkdir()
        (mod.TOOL_DIR / "perf_monitor.py").touch()
        with mock.patch.object(sys,"argv",[str(mod.__file__),"launch-nolog","--game-dir",str(jp)]), mock.patch.object(mod.subprocess,"Popen") as launch, contextlib.redirect_stdout(io.StringIO()):
            mod.main()
        launch.assert_called_once_with([str(jp / "AzurPromiliaJP.exe"),"-nolog"],cwd=str(jp))
        with mock.patch.object(mod.subprocess,"run") as run:
            mod._run_perf_monitor_subcommand(["record"])
        command = run.call_args.args[0]
        self.assertEqual(pathlib.Path(command[1]),mod.TOOL_DIR / "perf_monitor.py")
        self.assertIn(str(jp),command)


if __name__ == "__main__":
    unittest.main()
