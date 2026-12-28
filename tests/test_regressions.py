"""Регрессионные тесты на баги, найденные аудитом v2.3.7.

Каждый тест здесь — воспроизводимый дефект, который раньше приводил
к падению, молчаливому отказу запустить игру или повреждению данных.
"""
import io
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from contextlib import ExitStack, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import launch  # noqa: E402
import prepare_usb  # noqa: E402


class ImportScanning(unittest.TestCase):
    def test_comma_imports_find_every_module(self):
        # Раньше regex брал только первый модуль: «import json, pygame»
        # терял pygame, а «import os, flask» не считался веб-приложением.
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "main.py").write_text("import json, pygame\nimport os, flask\n", encoding="utf-8")
            self.assertEqual(launch.detect_imports(d), ["flask", "pygame"])
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "main.py").write_text("import os, flask\n", encoding="utf-8")
            self.assertEqual(launch.detect_web(d), "Flask")

    def test_namespace_package_is_local_not_a_pip_dependency(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "helpers").mkdir()
            (d / "helpers" / "utils.py").write_text("x = 1\n", encoding="utf-8")
            (d / "main.py").write_text("import helpers.utils\nimport pygame\n", encoding="utf-8")
            self.assertEqual(launch.detect_imports(d), ["pygame"])


class NumberParsing(unittest.TestCase):
    def test_unicode_digit_does_not_crash(self):
        # «²».isdigit() — True, а int("²") бросает ValueError.
        self.assertIsNone(launch.parse_selection("²", 5))
        self.assertIsNone(launch.parse_selection("1 ²", 5))
        self.assertIsNone(launch._ascii_number("²"))
        self.assertEqual(launch._ascii_number("42"), 42)


class Versioning(unittest.TestCase):
    def test_vtuple_pads_and_keeps_all_components(self):
        self.assertEqual(launch.vtuple("2.3"), launch.vtuple("2.3.0"))
        self.assertGreater(launch.vtuple("2.3.7.1"), launch.vtuple("2.3.7"))
        self.assertEqual(launch.vtuple(""), (0, 0, 0))

    def test_read_version_single_quotes(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "x.py"
            f.write_text("__version__ = '9.9.9'\n", encoding="utf-8")
            self.assertEqual(launch.read_version(f), "9.9.9")


class RegistryHardening(unittest.TestCase):
    def setUp(self):
        self._old_dir, self._old_file = launch.PROJECTS_DIR, launch.REGISTRY_FILE
        self.tmp = tempfile.mkdtemp()
        launch.PROJECTS_DIR = Path(self.tmp)
        launch.REGISTRY_FILE = Path(self.tmp) / ".registry.json"

    def tearDown(self):
        launch.PROJECTS_DIR, launch.REGISTRY_FILE = self._old_dir, self._old_file

    def test_load_registry_drops_non_dict_entries(self):
        launch.REGISTRY_FILE.write_text(
            json.dumps({"game": "just-a-string",
                        "ok": {"path": "/tmp/ok", "entry": "run.py"}}), encoding="utf-8")
        loaded = launch.load_registry()
        self.assertNotIn("game", loaded)
        self.assertIn("ok", loaded)

    def test_sync_survives_poisoned_entry(self):
        # Раньше: AttributeError 'str' object has no attribute 'get' на старте.
        with redirect_stdout(io.StringIO()):
            reg = launch.sync_registry({"game": "строка вместо словаря"})
        self.assertEqual(reg, {})

    def test_save_registry_leaves_no_temp_files(self):
        launch.save_registry({"g": {"path": "/tmp/g"}})
        self.assertEqual(launch.load_registry(), {"g": {"path": "/tmp/g"}})
        leftovers = [p for p in Path(self.tmp).iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class RepoListValidation(unittest.TestCase):
    def test_ordered_repos_filters_junk_and_duplicates(self):
        with unittest.mock.patch.object(
                launch, "REPO_LIST",
                ["game", "game", "../evil", "/absolute", launch.GEARWORKS]), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(launch.ordered_repos(), ["game", launch.GEARWORKS])

    def test_valid_repo_name_rules(self):
        self.assertTrue(launch.valid_repo_name("botyaraTD"))
        self.assertFalse(launch.valid_repo_name("../evil"))
        self.assertFalse(launch.valid_repo_name("/tmp/x"))
        self.assertFalse(launch.valid_repo_name(".."))
        self.assertFalse(launch.valid_repo_name(".hidden"))
        self.assertFalse(launch.valid_repo_name("-rf"))


class FindGameByName(unittest.TestCase):
    reg = {"Game": {}, "game": {}, "botyaraTD": {}}

    def test_exact_match_wins(self):
        self.assertEqual(launch.find_game(self.reg, "Game"), "Game")
        self.assertEqual(launch.find_game(self.reg, "game"), "game")

    def test_case_insensitive_unique_match(self):
        self.assertEqual(launch.find_game(self.reg, "botyaratd"), "botyaraTD")

    def test_ambiguous_casefold_match_is_none(self):
        self.assertIsNone(launch.find_game(self.reg, "GAME"))

    def test_menu_name_launch_works_for_mixed_case_games(self):
        # Меню приводит ввод к lower() — «botyaraTD» там не находилось.
        with tempfile.TemporaryDirectory() as td:
            game = Path(td) / "botyaraTD"
            game.mkdir()
            (game / "run.py").write_text("print('hi')\n", encoding="utf-8")
            reg = {"botyaraTD": {"path": str(game), "entry": "run.py", "python": sys.executable}}
            with unittest.mock.patch.object(launch, "ask", return_value="botyaraTD"), \
                 unittest.mock.patch.object(launch, "launch_detached", return_value=True) as launch_mock, \
                 redirect_stdout(io.StringIO()):
                launch.menu_loop(reg)
            self.assertEqual(launch_mock.call_args.args[0], "botyaraTD")


class CliArguments(unittest.TestCase):
    def _main(self, argv, **patches):
        with ExitStack() as ctx:
            for target, replacement in patches.items():
                ctx.enter_context(unittest.mock.patch.object(launch, target, replacement))
            with redirect_stdout(io.StringIO()) as out:
                rc = launch.main(argv)
        return rc, out.getvalue()

    def test_unknown_option_is_error_before_password(self):
        rc, out = self._main(["--bogus"], require_password=unittest.mock.Mock(return_value=True))
        self.assertEqual(rc, 2)
        self.assertIn("неизвестная опция", out)

    def test_two_positional_arguments_is_error(self):
        rc, _ = self._main(["game1", "game2"])
        self.assertEqual(rc, 2)

    def test_conflicting_action_flags_is_error(self):
        rc, _ = self._main(["--install", "--sync"])
        self.assertEqual(rc, 2)

    def test_failed_direct_launch_returns_nonzero(self):
        rc, _ = self._main(
            ["g"], require_password=unittest.mock.Mock(return_value=True),
            startup_flow=unittest.mock.Mock(return_value=False),
            sync_registry=unittest.mock.Mock(return_value={"g": {"path": "/tmp", "entry": "m.py"}}),
            launch_detached=unittest.mock.Mock(return_value=False))
        self.assertEqual(rc, 1)

    def test_direct_launch_name_is_case_insensitive(self):
        launch_mock = unittest.mock.Mock(return_value=True)
        rc, _ = self._main(
            ["botyaratd"], require_password=unittest.mock.Mock(return_value=True),
            startup_flow=unittest.mock.Mock(return_value=False),
            sync_registry=unittest.mock.Mock(
                return_value={"botyaraTD": {"path": "/tmp", "entry": "m.py"}}),
            launch_detached=launch_mock)
        self.assertEqual(rc, 0)
        self.assertEqual(launch_mock.call_args.args[0], "botyaraTD")

    def test_specs_cli_does_not_pause(self):
        specs_mock = unittest.mock.Mock()
        rc, _ = self._main(["--specs"], show_specs=specs_mock)
        self.assertEqual(rc, 0)
        specs_mock.assert_called_once_with(pause_at_end=False)


class InstallGamesCopyFailure(unittest.TestCase):
    def test_copytree_failure_skips_only_that_game(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("game", "game2"):
                repo = root / "repos" / name
                repo.mkdir(parents=True)
                (repo / "run.py").write_text("x = 1\n", encoding="utf-8")
            projects = root / "installed"
            with unittest.mock.patch.object(launch, "PROJECTS_DIR", projects), \
                 unittest.mock.patch.object(launch, "REGISTRY_FILE", projects / ".registry.json"), \
                 unittest.mock.patch.object(launch, "FLASH_REPOS_DIR", root / "repos"), \
                 unittest.mock.patch.object(launch, "FLASH_WHEELS_DIR", root / "wheels"), \
                 unittest.mock.patch.object(launch, "REPO_LIST", ["game", "game2"]), \
                 unittest.mock.patch.object(launch.shutil, "copytree",
                                            side_effect=OSError("disk full")), \
                 redirect_stdout(io.StringIO()):
                stats = launch.install_games(False, {}, interactive=False)
            self.assertEqual(stats["failed"], ["game", "game2"])


class DeleteGameSafety(unittest.TestCase):
    def test_refuses_to_delete_outside_projects_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            victim = root / "victim"
            victim.mkdir()
            (victim / "keep.txt").write_text("precious", encoding="utf-8")
            projects = root / "proj"
            projects.mkdir()
            reg = {"evil": {"path": str(victim), "entry": "main.py"}}
            answers = iter(["1", "1"])
            with unittest.mock.patch.object(launch, "PROJECTS_DIR", projects), \
                 unittest.mock.patch.object(launch, "REGISTRY_FILE", projects / ".registry.json"), \
                 unittest.mock.patch.object(launch, "ask",
                                            side_effect=lambda *a, **k: next(answers)), \
                 unittest.mock.patch.object(launch, "confirm", return_value=True) as confirm, \
                 unittest.mock.patch.object(launch, "pause"), \
                 unittest.mock.patch.object(launch, "clear"), \
                 unittest.mock.patch.object(launch, "show_banner"), \
                 redirect_stdout(io.StringIO()):
                launch.delete_game(reg)
            self.assertTrue((victim / "keep.txt").exists())
            self.assertNotIn("evil", reg)
            confirm.assert_not_called()


class SelfUpdateSafety(unittest.TestCase):
    def test_broken_download_does_not_replace_working_launcher(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            target = d / "launch.py"
            target.write_text('__version__ = "1.0.0"\nprint("old working")\n', encoding="utf-8")
            broken = '__version__ = "9.9.9"\ndef broken(\n'
            with unittest.mock.patch.object(launch, "INSTALLED_SCRIPT", target), \
                 unittest.mock.patch.object(launch, "SCRIPT_DIR", d / "elsewhere"), \
                 unittest.mock.patch.object(launch, "check_update", return_value="9.9.9"), \
                 unittest.mock.patch.object(launch, "_fetch_remote",
                                            return_value=("9.9.9", broken)), \
                 redirect_stdout(io.StringIO()):
                changed = launch.self_update()
            self.assertFalse(changed)
            self.assertIn("old working", target.read_text(encoding="utf-8"))


class AliasInstallDetection(unittest.TestCase):
    def test_comment_mentioning_alias_does_not_block_install(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / ".bashrc").write_text("# alias dimasbotyara упомянут в комментарии\n",
                                          encoding="utf-8")
            with unittest.mock.patch.object(Path, "home", return_value=home):
                launch.install_alias()
            self.assertIn(launch.ALIAS_LINE, (home / ".bashrc").read_text(encoding="utf-8"))


class SpecsHardening(unittest.TestCase):
    def test_malformed_cpuinfo_gives_dash_not_crash(self):
        orig_read = launch._read

        def fake_read(path, default=None):
            if str(path).endswith("cpuinfo"):
                return "model name\t: BrokenCPU\ncpu MHz\t\t: notanumber\n"
            return orig_read(path, default)

        with unittest.mock.patch.object(launch, "_read", side_effect=fake_read):
            specs = launch.collect_specs()
        self.assertEqual(specs["freq"], "—")
        self.assertEqual(specs["cpu"], "BrokenCPU")


class PrepareUsbRegressions(unittest.TestCase):
    def test_choose_drive_unicode_digit_does_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            prompt = unittest.mock.Mock(side_effect=["²", td])
            with unittest.mock.patch.object(prepare_usb, "removable_drives",
                                            return_value=[Path(td)]):
                self.assertEqual(prepare_usb.choose_drive(prompt), Path(td).resolve())

    def test_wizard_accepts_uppercase_arch(self):
        with tempfile.TemporaryDirectory() as td:
            prompt = unittest.mock.Mock(
                side_effect=[td, "да", "нет", "", "3.11", "X86_64", "2.28"])
            with unittest.mock.patch.object(prepare_usb, "removable_drives", return_value=[]):
                options = prepare_usb.collect_options(prompt)
            self.assertEqual(options[4], "x86_64")

    def test_lsblk_singular_mountpoint_fallback(self):
        data = {"blockdevices": [{"name": "sdb", "rm": "1", "tran": "usb",
                                  "mountpoint": "/media/usb"}]}
        with unittest.mock.patch.object(prepare_usb.sys, "platform", "linux"), \
             unittest.mock.patch.object(prepare_usb.os, "name", "posix"), \
             unittest.mock.patch.object(
                 prepare_usb.subprocess, "run",
                 side_effect=[subprocess.CalledProcessError(1, ["lsblk"]),
                              unittest.mock.Mock(stdout=json.dumps(data))]), \
             unittest.mock.patch.object(Path, "is_dir", return_value=True):
            self.assertEqual(prepare_usb.removable_drives(), [Path("/media/usb")])


class DocsVersion(unittest.TestCase):
    def test_docs_version_matches_code(self):
        html = (REPO_ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        self.assertIn("v%s" % launch.__version__, html)


if __name__ == "__main__":
    unittest.main()
