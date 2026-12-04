import contextlib
import importlib.util
import io
import os
import pathlib
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


SOURCE = pathlib.Path(__file__).resolve().parents[1] / "AzurOptMod/mod_tool.py"
spec = importlib.util.spec_from_file_location("mod_tool", SOURCE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def stock_ggm(offset):
    """Small synthetic SerializedFile with the hand-checked CN/JP layout."""
    data = bytearray(offset + 432)
    struct.pack_into(">IIII", data, 0, 0, 0, 22, 0)
    struct.pack_into(">IQQQ", data, 20, 256, len(data), offset, 0)
    meta = bytearray(b"2022.3.62f3\0" + struct.pack("<iBi", 19, 0, 1))
    meta += struct.pack("<iBh", 47, 0, -1) + bytes(16)
    meta += struct.pack("<i", 1)
    meta += bytes(-(48 + len(meta)) % 4)
    meta += struct.pack("<qQIi", 12, 0, 432, 0)
    data[48:48 + len(meta)] = meta
    struct.pack_into("<iiI", data, offset, 0, 2, 5)
    data[offset + 12:offset + 17] = b"Ultra"
    struct.pack_into("<I", data, offset + 208, 6)
    data[offset + 212:offset + 218] = b"Medium"
    for rel, fmt, ultra, medium in (
        (68, "<i", 1, 1), (92, "<f", 1.0, 1.0),
        (102, "<B", 0, 1), (104, "<f", 3500.0, 2048.0),
        (108, "<i", 3000, 100), (112, "<i", 1, 3),
        (116, "<i", 400, 600), (124, "<i", 2, 2),
        (128, "<i", 16, 16), (152, "<i", 0, 0),
        (168, "<f", 80.0, 80.0), (176, "<f", 50.0, 50.0),
        (180, "<f", 5.0, 5.0),
    ):
        struct.pack_into(fmt, data, offset + 20 + rel, ultra)
        struct.pack_into(fmt, data, offset + 220 + rel, medium)
    return bytes(data)


class ClientSupportTests(unittest.TestCase):
    def test_patches_quality_at_cn_and_jp_offsets_without_touching_other_bytes(self):
        for offset in (941776, 948344):
            with self.subTest(offset=offset):
                original = stock_ggm(offset)
                profile = mod.PROFILES["balanced"]
                result = mod.patch_ggm(original, profile["ultra"], profile["medium"])
                self.assertEqual(len(result), len(original))
                self.assertEqual(result[:offset], original[:offset])
                self.assertEqual(result[offset + 432:], original[offset + 432:])
                self.assertEqual(struct.unpack_from("<f", result, offset + 124)[0], 8192.0)
                self.assertEqual(struct.unpack_from("<f", result, offset + 324)[0], 6144.0)
                self.assertTrue(mod.diff_within_qs_only(original, result))
                corrupted = bytearray(result)
                corrupted[300] ^= 1
                self.assertFalse(mod.diff_within_qs_only(original, bytes(corrupted)))

    def test_rejects_changed_quality_layout_and_unknown_original_values(self):
        for change in ("name", "size", "value", "truncated"):
            with self.subTest(change=change):
                data = bytearray(stock_ggm(948344))
                if change == "name":
                    data[948356] = ord("X")
                elif change == "size":
                    # Object record follows version/platform/type metadata.
                    ver_end = data.index(0, 48)
                    record = (ver_end + 1 + 4 + 1 + 4 + 23 + 4 + 3) & ~3
                    struct.pack_into("<I", data, record + 16, 428)
                elif change == "value":
                    struct.pack_into("<f", data, 948344 + 124, 1234.0)
                else:
                    del data[-1:]
                with self.assertRaises(RuntimeError):
                    mod.verify_original_values(bytes(data))

    def make_game(self, root, stem, offset):
        mod.TOOL_DIR = root / "AzurOptMod"
        mod.MOD_DIR = mod.TOOL_DIR
        for name, leaf in [("BACKUP_DIR", "backup"), ("STATE_FILE", "state.json"), ("LOCK_FILE", ".operation.lock"), ("TXN_FILE", ".txn.json"), ("TXN_ROLLBACK_DIR", ".txn_rollback")]:
            setattr(mod, name, mod.MOD_DIR / leaf)
        (root / (stem + ".exe")).touch()
        data = root / (stem + "_Data")
        data.mkdir()
        boot = b"build-guid=test-build\r\nd3d11-runtime-async-shader=0\r\ngc-max-time-slice=3\r\n"
        ggm = stock_ggm(offset)
        (data / "boot.config").write_bytes(boot)
        (data / "globalgamemanagers").write_bytes(ggm)
        return data, boot, ggm

    def test_auto_selects_client_and_log_from_game_files(self):
        for stem, company in (("AzurPromilia", "manjuu"), ("AzurPromiliaJP", "YostarJP")):
            with tempfile.TemporaryDirectory() as temp:
                root = pathlib.Path(temp)
                self.make_game(root, stem, 948344)
                mod.configure_game_root(root)
                self.assertEqual(mod.GAME_EXE_NAME, stem + ".exe")
                self.assertEqual(mod.BOOT_CONFIG_REL, pathlib.Path(stem + "_Data/boot.config"))
                self.assertEqual(mod.PLAYER_LOG, pathlib.Path.home() / "AppData/LocalLow" / company / stem / "Player.log")

    def test_ambiguous_client_requires_explicit_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            self.make_game(root, "AzurPromilia", 941776)
            self.make_game(root, "AzurPromiliaJP", 948344)
            with self.assertRaises(RuntimeError):
                mod.configure_game_root(root)
            mod.configure_game_root(root, client="jp")
            self.assertEqual(mod.GAME_EXE_NAME, "AzurPromiliaJP.exe")

    def test_all_profiles_apply_and_restore_exact_bytes_for_both_clients(self):
        for stem, offset in (("AzurPromilia", 941776), ("AzurPromiliaJP", 948344)):
            for profile in mod.PROFILES:
                with self.subTest(stem=stem, profile=profile), tempfile.TemporaryDirectory() as temp:
                    root = pathlib.Path(temp)
                    data, boot, ggm = self.make_game(root, stem, offset)
                    mod.configure_game_root(root)
                    with mock.patch.object(mod, "find_running_game_processes", return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                        mod.cmd_apply(profile)
                        self.assertNotEqual((data / "boot.config").read_bytes(), boot)
                        self.assertNotEqual((data / "globalgamemanagers").read_bytes(), ggm)
                        state, error = mod.safe_load_json(mod.STATE_FILE)
                        self.assertIsNone(error)
                        self.assertEqual(state["profile"], profile)
                        mod.cmd_restore()
                    self.assertEqual((data / "boot.config").read_bytes(), boot)
                    self.assertEqual((data / "globalgamemanagers").read_bytes(), ggm)

    def test_updated_client_and_running_game_still_block_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            data, boot, ggm = self.make_game(root, "AzurPromiliaJP", 948344)
            mod.configure_game_root(root)
            with mock.patch.object(mod, "find_running_game_processes", return_value=["JP PID=123"]):
                with self.assertRaises(SystemExit):
                    mod.cmd_apply("balanced")
            self.assertEqual((data / "boot.config").read_bytes(), boot)
            self.assertFalse(mod.BACKUP_DIR.exists())
            with mock.patch.object(mod, "find_running_game_processes", return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                mod.cmd_apply("balanced")
                updated = boot.replace(b"test-build", b"new-build")
                (data / "boot.config").write_bytes(updated)
                (data / "globalgamemanagers").write_bytes(ggm)
                with self.assertRaises(SystemExit):
                    mod.cmd_restore()
                with self.assertRaises(SystemExit):
                    mod.cmd_apply("balanced")
            self.assertEqual((data / "boot.config").read_bytes(), updated)

    def test_jp_cache_autodetects_temp_namespace_and_only_cleans_shader_subtree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            self.make_game(root, "AzurPromiliaJP", 948344)
            mod.configure_game_root(root)
            temp_root = root / "user temp"
            cn_file = temp_root / "manjuu/AzurPromilia/ShaderProgramCodeCache/keep.spcb"
            jp_file = temp_root / "YostarJP/AzurPromiliaJP/ShaderProgramCodeCache/remove.spcb"
            for path in (cn_file, jp_file):
                path.parent.mkdir(parents=True)
                path.write_bytes(b"shader")
            (jp_file.parent / "keep.txt").write_bytes(b"keep")
            with mock.patch.dict(os.environ, {"TEMP": str(temp_root)}):
                self.assertEqual(mod.resolve_temp_manjuu_dir()[0], jp_file.parent.parent)
                with mock.patch.object(mod, "find_running_game_processes", return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                    mod.cmd_cache_clean()
            self.assertTrue(cn_file.exists())
            self.assertFalse(jp_file.exists())
            self.assertTrue((jp_file.parent / "keep.txt").exists())

    def test_cache_auto_paths_follow_client_and_explicit_temp_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            temp_root = root / "user temp"
            override = root / "custom temp"
            for stem, client, relative in (
                ("AzurPromilia", "cn", "manjuu"),
                ("AzurPromiliaJP", "jp", "YostarJP/AzurPromiliaJP"),
            ):
                with self.subTest(client=client):
                    self.make_game(root, stem, 948344)
                    mod.configure_game_root(root, client=client)
                    with mock.patch.dict(os.environ, {"TEMP": str(temp_root)}):
                        self.assertEqual(mod.resolve_temp_manjuu_dir()[0], temp_root / relative)
                        self.assertEqual(mod.resolve_temp_manjuu_dir(str(override))[0], override / relative)

    def test_toolbox_cache_status_needs_no_manual_cache_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            self.make_game(root, "AzurPromiliaJP", 948344)
            cache_root = root / "user temp/YostarJP/AzurPromiliaJP"
            (cache_root / "ShaderProgramCodeCache").mkdir(parents=True)
            result = subprocess.run(
                [sys.executable, str(SOURCE), "--game-dir", str(root), "menu", "--client", "jp"],
                input="5\n1\n\n0\n", capture_output=True, text=True, encoding="utf-8",
                env={**os.environ, "TEMP": str(root / "user temp"), "PYTHONIOENCODING": "utf-8"},
                cwd=temp, timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(str(cache_root), result.stdout)
            self.assertIn("0 个 .spcb", result.stdout)

    def test_running_game_prevents_transaction_recovery_writes(self):
        for command in (mod.cmd_restore, lambda: mod.cmd_apply("balanced")):
            with tempfile.TemporaryDirectory() as temp:
                root = pathlib.Path(temp)
                data, boot, ggm = self.make_game(root, "AzurPromiliaJP", 948344)
                mod.configure_game_root(root)
                pre_boot = boot.replace(b"test-build", b"pre-build")
                mod.TXN_ROLLBACK_DIR.mkdir(parents=True)
                (mod.TXN_ROLLBACK_DIR / "boot.config.pre").write_bytes(pre_boot)
                (mod.TXN_ROLLBACK_DIR / "globalgamemanagers.pre").write_bytes(ggm)
                mod.atomic_write_json(mod.TXN_FILE, {
                    "client": "jp", "pre_boot_sha256": mod.sha256_bytes(pre_boot),
                    "pre_ggm_sha256": mod.sha256_bytes(ggm),
                })
                with mock.patch.object(mod, "find_running_game_processes", return_value=["JP PID=123"]), contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        command()
                self.assertEqual((data / "boot.config").read_bytes(), boot)
                self.assertTrue(mod.TXN_FILE.exists())

    def test_jp_cache_rejects_missing_and_overlapping_source_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            self.make_game(root, "AzurPromiliaJP", 948344)
            mod.configure_game_root(root)
            mod.JP_CACHE_ROOT = root / "missing"
            with self.assertRaises(RuntimeError):
                mod.resolve_temp_manjuu_dir()
            for source in (mod.MIGRATED_CACHE_DIR, mod.MOD_DIR, mod.MIGRATED_CACHE_DIR / "nested"):
                mod.JP_CACHE_ROOT = source
                with self.assertRaises(RuntimeError):
                    mod.resolve_temp_manjuu_dir()

    def test_jp_cache_junction_can_be_migrated_cleaned_and_restored_via_cli(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit), tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, {"TEMP": str(pathlib.Path(temp) / "user temp")}):
                self._check_jp_cache_cli_lifecycle(pathlib.Path(temp), explicit)

    def _check_jp_cache_cli_lifecycle(self, root, explicit):
        self.make_game(root, "AzurPromiliaJP", 948344)
        cache_root = root / ("jp-cache" if explicit else "user temp/YostarJP/AzurPromiliaJP")
        shader = cache_root / "ShaderProgramCodeCache"
        shader.mkdir(parents=True)
        (shader / "old.spcb").write_bytes(b"old")
        (shader / "keep.txt").write_bytes(b"keep")
        try:
            for command in ("cache-migrate", "cache-migrate", "cache-clean", "cache-restore"):
                # Exercise the CLI parser and real junctions on disposable files.
                # A real game on this machine must not affect this sandbox test.
                argv = [str(SOURCE), "--game-dir", str(root), command]
                if explicit:
                    argv += ["--cache-root", str(cache_root)]
                with mock.patch.object(sys, "argv", argv), mock.patch.object(mod, "find_running_game_processes", return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                    mod.main()
                if command == "cache-migrate":
                    self.assertTrue(mod.get_reparse_info(cache_root)["is_junction"])
                    (shader / "new.spcb").write_bytes(b"new")
            self.assertFalse(mod.get_reparse_info(cache_root)["is_reparse"])
            self.assertEqual((shader / "keep.txt").read_bytes(), b"keep")
            self.assertFalse((shader / "new.spcb").exists())
            self.assertFalse((shader / "old.spcb").exists())
        finally:
            if mod.get_reparse_info(cache_root)["is_junction"]:
                cache_root.rmdir()

    def test_cn_legacy_backups_remain_readable_and_cross_client_data_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            cn_data, _, _ = self.make_game(root, "AzurPromilia", 941776)
            self.make_game(root, "AzurPromiliaJP", 948344)
            mod.configure_game_root(root, client="cn")
            with contextlib.redirect_stdout(io.StringIO()):
                meta, _, _ = mod.create_backup_atomic(cn_data / "boot.config", cn_data / "globalgamemanagers")
            del meta["client"]
            mod.atomic_write_json(mod.BACKUP_DIR / "backup_meta.json", meta)
            self.assertIsNotNone(mod.load_and_verify_backup())
            cn_backup = mod.BACKUP_DIR
            mod.configure_game_root(root, client="jp")
            mod.BACKUP_DIR = cn_backup
            with self.assertRaises(RuntimeError):
                mod.load_and_verify_backup()
            mod.atomic_write_json(mod.TXN_FILE, {"client": "cn"})
            with mock.patch.object(mod, "find_running_game_processes", return_value=[]), self.assertRaises(RuntimeError):
                mod.recover_unfinished_txn()

    def test_cli_status_accepts_external_game_directory_without_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            data, boot, ggm = self.make_game(root, "AzurPromiliaJP", 948344)
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SOURCE), "--game-dir", str(root), "status"],
                capture_output=True, encoding="utf-8",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("AzurPromiliaJP.exe", result.stdout)
            self.assertIn("3500.00", result.stdout)
            self.assertFalse((root / "AzurOptMod").exists())
            self.assertEqual((data / "boot.config").read_bytes(), boot)
            self.assertEqual((data / "globalgamemanagers").read_bytes(), ggm)


if __name__ == "__main__":
    unittest.main()
