"""Тесты v2.4.0: источник с флешки в приоритете, выбор стрелками,
обновление игр с флешки при отличающихся репозиториях, новые игры."""
import io
import os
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


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True, timeout=30)


def make_repo(path, files, message="c1"):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    git(path, "config", "commit.gpgsign", "false")
    commit_more(path, files, message)
    return launch._head_sha(path)


def commit_more(path, files, message):
    for name, content in files.items():
        (path / name).write_text(content, encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", message)
    return launch._head_sha(path)


class NewGames(unittest.TestCase):
    def test_new_games_are_in_default_list(self):
        for name in ("botyaratrain", "botyaraplane", "massacre-rush", "monobotyara"):
            self.assertIn(name, launch.REPO_LIST)
        self.assertEqual(len(launch.REPO_LIST), 20)


class SelectorStep(unittest.TestCase):
    def test_arrows_wrap_around(self):
        self.assertEqual(launch._selector_step(0, "down", 3), ("move", 1))
        self.assertEqual(launch._selector_step(2, "down", 3), ("move", 0))
        self.assertEqual(launch._selector_step(0, "up", 3), ("move", 2))
        self.assertEqual(launch._selector_step(1, "up", 3), ("move", 0))

    def test_select_and_cancel(self):
        self.assertEqual(launch._selector_step(1, "select", 3), ("select", 1))
        self.assertEqual(launch._selector_step(1, "cancel", 3), ("cancel", None))
        self.assertEqual(launch._selector_step(1, "whatever", 3), ("noop", 1))


class FakeScreen:
    def __init__(self, keys):
        self._keys = iter(keys)

    def getmaxyx(self):
        return 24, 80

    def erase(self):
        pass

    def addnstr(self, *args):
        pass

    def refresh(self):
        pass

    def get_wch(self):
        return next(self._keys)


class TimeoutFakeScreen(FakeScreen):
    """Экран с timeout(): как настоящий curses, ESC может прийти отдельно."""

    def timeout(self, ms):
        pass


@unittest.skipUnless(launch.curses is not None, "нужен curses")
class CursesSelect(unittest.TestCase):
    def test_arrows_enter_and_cancel(self):
        c = launch.curses
        opts = ["one", "two", "three"]
        self.assertEqual(launch._curses_select(FakeScreen([c.KEY_DOWN, "\n"]), "t", opts), 1)
        self.assertEqual(launch._curses_select(FakeScreen([c.KEY_UP, "\r"]), "t", opts), 2)
        self.assertEqual(launch._curses_select(FakeScreen(["j", "\n"]), "t", opts), 1)
        self.assertEqual(launch._curses_select(FakeScreen([c.KEY_DOWN, c.KEY_DOWN, "\n"]), "t", opts), 2)
        self.assertIsNone(launch._curses_select(FakeScreen(["q"]), "t", opts))
        self.assertIsNone(launch._curses_select(FakeScreen(["\x1b"]), "t", opts))
        self.assertEqual(launch._curses_select(FakeScreen(["\n"]), "t", opts, default_idx=2), 2)
        # Стрелки строками (CSI/SS3 целиком) и по байтам через ESC —
        # разные терминалы шлют по-разному, выбор не должен отменяться.
        self.assertEqual(launch._curses_select(FakeScreen(["\x1b[B", "\n"]), "t", opts), 1)
        self.assertEqual(launch._curses_select(FakeScreen(["\x1bOA", "\n"]), "t", opts), 2)
        self.assertEqual(
            launch._curses_select(TimeoutFakeScreen(["\x1b", "[", "B", "\n"]), "t", opts), 1)
        self.assertEqual(
            launch._curses_select(TimeoutFakeScreen(["\x1b", "O", "A", "\n"]), "t", opts), 2)
        self.assertIsNone(
            launch._curses_select(TimeoutFakeScreen(["\x1b", "x"]), "t", opts))


class TextSelect(unittest.TestCase):
    def test_number_enter_cancel_and_retry(self):
        with unittest.mock.patch("builtins.input", return_value=""):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(launch._text_select("t", ["a", "b", "c"], default_idx=1), 1)
        with unittest.mock.patch("builtins.input", return_value="3"):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(launch._text_select("t", ["a", "b", "c"]), 2)
        with unittest.mock.patch("builtins.input", return_value="q"):
            with redirect_stdout(io.StringIO()):
                self.assertIsNone(launch._text_select("t", ["a", "b", "c"]))
        with unittest.mock.patch("builtins.input", side_effect=["x", "1"]):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(launch._text_select("t", ["a", "b", "c"]), 0)


class ChooseSource(unittest.TestCase):
    def test_defaults_without_terminal(self):
        self.assertEqual(launch.choose_source(True, True, interactive=False), "usb")
        self.assertEqual(launch.choose_source(True, False, interactive=False), "github")
        self.assertEqual(launch.choose_source(False, True, interactive=False), "usb")
        self.assertEqual(launch.choose_source(False, False, interactive=False), "auto")

    def test_env_override_skips_question(self):
        for env, expected in (("usb", "usb"), ("github", "github"), ("auto", "auto")):
            with self.subTest(env=env), \
                 unittest.mock.patch.dict(os.environ, {"BOTYARA_SOURCE": env}):
                self.assertEqual(launch.choose_source(True, True, interactive=True), expected)

    def test_arrow_choice_mapping_and_order(self):
        class FakeStream(io.StringIO):
            def isatty(self):
                return True

        for picked, expected in ((0, "usb"), (1, "github"), (2, None), (None, None)):
            with self.subTest(picked=picked), \
                 unittest.mock.patch.object(launch.sys, "stdin", FakeStream()), \
                 unittest.mock.patch.object(launch.sys, "stdout", FakeStream()), \
                 unittest.mock.patch.object(launch, "choose_from_list",
                                            return_value=picked) as chooser:
                self.assertEqual(launch.choose_source(True, True), expected)
            labels = chooser.call_args.args[1]
            self.assertIn("флешки", labels[0])
            self.assertIn("GitHub", labels[1])
            self.assertEqual(chooser.call_args.args[2], 0)   # флешка выбрана по умолчанию


class SyncFromFlash(unittest.TestCase):
    def _clone_pair(self, root):
        src = root / "src"
        make_repo(src, {"run.py": "v1\n", "data.txt": "old\n"})
        dest = root / "dest"
        git(root, "clone", "-q", str(src), str(dest))
        return src, dest

    def test_updates_and_preserves_venv_and_untracked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, dest = self._clone_pair(root)
            venv_py = dest / ".venv" / "bin" / "python"
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("venv-python", encoding="utf-8")
            (dest / "save.txt").write_text("my save", encoding="utf-8")
            commit_more(src, {"run.py": "v2\n", "data.txt": "new\n", "new.txt": "brand\n"}, "c2")
            good, msg, changed = launch.sync_from_flash(dest, src)
            self.assertTrue(good, msg)
            self.assertTrue(changed)
            self.assertEqual((dest / "data.txt").read_text(), "new\n")
            self.assertEqual((dest / "new.txt").read_text(), "brand\n")
            self.assertEqual(venv_py.read_text(), "venv-python")
            self.assertEqual((dest / "save.txt").read_text(), "my save")
            self.assertEqual(launch._head_sha(dest), launch._head_sha(src))

    def test_same_sha_is_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, dest = self._clone_pair(root)
            good, msg, changed = launch.sync_from_flash(dest, src)
            self.assertTrue(good, msg)
            self.assertFalse(changed)

    def test_dirty_tracked_files_are_not_clobbered(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, dest = self._clone_pair(root)
            (dest / "run.py").write_text("local edit\n", encoding="utf-8")
            commit_more(src, {"run.py": "v2\n"}, "c2")
            good, msg, changed = launch.sync_from_flash(dest, src)
            self.assertFalse(good)
            self.assertIn("локальные изменения", msg)
            self.assertEqual((dest / "run.py").read_text(), "local edit\n")

    def test_plain_folder_copy_updates_git_dest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, dest = self._clone_pair(root)
            plain = root / "plain"
            plain.mkdir()
            (plain / "run.py").write_text("v2\n", encoding="utf-8")
            (plain / "data.txt").write_text("new\n", encoding="utf-8")
            good, msg, changed = launch.sync_from_flash(dest, plain)
            self.assertTrue(good, msg)
            self.assertTrue(changed)
            self.assertEqual((dest / "data.txt").read_text(), "new\n")
            self.assertTrue((dest / ".git").is_dir())

    def test_flash_differences_detects_even_one_repo(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src, dest = self._clone_pair(root)
            projects = root / "projects"
            projects.mkdir()
            installed = projects / "game"
            git(root, "clone", "-q", str(src), str(installed))
            with unittest.mock.patch.object(launch, "PROJECTS_DIR", projects), \
                 unittest.mock.patch.object(launch, "REPO_LIST", ["game"]):
                self.assertEqual(launch.flash_differences({"game": src}), [])
                commit_more(src, {"data.txt": "new\n"}, "c2")
                self.assertEqual(launch.flash_differences({"game": src}), ["game"])
                launch.sync_from_flash(installed, src)
                self.assertEqual(launch.flash_differences({"game": src}), [])


class InstallGamesSource(unittest.TestCase):
    def _scenario(self, root, advance=True, dirty=False, install=True):
        """src (флешка, может быть новее) + установленная копия в projects/."""
        src = root / "src"
        make_repo(src, {"run.py": "v1\n", "data.txt": "old\n"})
        projects = root / "projects"
        projects.mkdir()
        dest = projects / "game"
        if install:
            git(root, "clone", "-q", str(src), str(dest))
        if advance:
            commit_more(src, {"run.py": "v2\n", "data.txt": "new\n"}, "c2")
        if dirty:
            (dest / "run.py").write_text("local edit\n", encoding="utf-8")
        flash_root = root / "flash"
        flash_root.mkdir()
        git(flash_root, "clone", "-q", str(src), str(flash_root / "game"))
        return projects, dest, flash_root

    def _run_install(self, root, advance=True, dirty=False, install=True,
                     online=True, source=None):
        projects, dest, flash_root = self._scenario(root, advance, dirty, install)
        patches = ExitStack()
        mocks = {}
        patches.enter_context(unittest.mock.patch.object(launch, "PROJECTS_DIR", projects))
        patches.enter_context(unittest.mock.patch.object(
            launch, "REGISTRY_FILE", projects / ".registry.json"))
        patches.enter_context(unittest.mock.patch.object(
            launch, "FLASH_REPOS_DIR", flash_root))
        patches.enter_context(unittest.mock.patch.object(
            launch, "FLASH_WHEELS_DIR", root / "wheels"))
        patches.enter_context(unittest.mock.patch.object(launch, "REPO_LIST", ["game"]))
        for name, value in (("setup_project", unittest.mock.Mock(return_value=True)),
                            ("git_pull", unittest.mock.Mock(return_value=(True, "обновлён", True))),
                            ("git_clone", unittest.mock.Mock(return_value=(True, "")))):
            mocks[name] = value
            patches.enter_context(unittest.mock.patch.object(launch, name, value))
        with patches, redirect_stdout(io.StringIO()):
            stats = launch.install_games(online, {}, interactive=False, source=source)
        return stats, dest, mocks

    def test_explicit_usb_updates_existing_game_without_github(self):
        with tempfile.TemporaryDirectory() as td:
            stats, dest, mocks = self._run_install(Path(td), source="usb")
            self.assertIn("game", stats["updated"])
            mocks["git_pull"].assert_not_called()
            self.assertEqual((dest / "data.txt").read_text(), "new\n")

    def test_default_prefers_usb_for_existing_game(self):
        with tempfile.TemporaryDirectory() as td:
            stats, dest, mocks = self._run_install(Path(td), source=None)
            self.assertIn("game", stats["updated"])
            mocks["git_pull"].assert_not_called()
            self.assertEqual((dest / "data.txt").read_text(), "new\n")

    def test_explicit_github_uses_pull_not_flash(self):
        with tempfile.TemporaryDirectory() as td:
            stats, dest, mocks = self._run_install(Path(td), source="github")
            mocks["git_pull"].assert_called_once()
            self.assertEqual((dest / "data.txt").read_text(), "old\n")  # pull замокирован

    def test_explicit_usb_dirty_game_fails_without_github_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            stats, dest, mocks = self._run_install(Path(td), dirty=True, source="usb")
            self.assertEqual(stats["failed"], ["game"])
            mocks["git_pull"].assert_not_called()
            self.assertEqual((dest / "run.py").read_text(), "local edit\n")

    def test_missing_game_copied_from_flash_even_online(self):
        with tempfile.TemporaryDirectory() as td:
            stats, dest, mocks = self._run_install(Path(td), install=False, source=None)
            self.assertIn("game", stats["new"])
            mocks["git_clone"].assert_not_called()
            self.assertEqual((dest / "data.txt").read_text(), "new\n")


class StartupDifferingOffer(unittest.TestCase):
    def _run_main(self, root, advance):
        src = root / "src"
        make_repo(src, {"run.py": "v1\n", "data.txt": "old\n"})
        projects = root / "projects"
        projects.mkdir()
        git(root, "clone", "-q", str(src), str(projects / "game"))
        if advance:
            commit_more(src, {"data.txt": "new\n"}, "c2")
        flash_root = root / "flash"
        flash_root.mkdir()
        git(flash_root, "clone", "-q", str(src), str(flash_root / "game"))
        mocks = {name: unittest.mock.Mock(return_value=retval) for name, retval in (
            ("require_password", True), ("startup_flow", True),
            ("sync_registry", {}), ("install_summary", None), ("menu_loop", None))}
        mocks["install_games"] = unittest.mock.Mock(
            return_value={"new": [], "updated": [], "fresh": [], "ok": [], "failed": []})
        mocks["choose_source"] = unittest.mock.Mock(return_value="usb")
        with ExitStack() as stack:
            stack.enter_context(unittest.mock.patch.object(launch, "PROJECTS_DIR", projects))
            stack.enter_context(unittest.mock.patch.object(
                launch, "FLASH_REPOS_DIR", flash_root))
            stack.enter_context(unittest.mock.patch.object(launch, "REPO_LIST", ["game"]))
            for name, mock in mocks.items():
                stack.enter_context(unittest.mock.patch.object(launch, name, mock))
            with redirect_stdout(io.StringIO()):
                rc = launch.main([])
        return rc, mocks

    def test_offers_update_when_flash_differs(self):
        with tempfile.TemporaryDirectory() as td:
            rc, mocks = self._run_main(Path(td), advance=True)
            self.assertEqual(rc, 0)
            mocks["install_games"].assert_called_once()
            self.assertEqual(mocks["install_games"].call_args.kwargs.get("source"), "usb")

    def test_no_offer_when_flash_matches_installed(self):
        with tempfile.TemporaryDirectory() as td:
            rc, mocks = self._run_main(Path(td), advance=False)
            self.assertEqual(rc, 0)
            mocks["install_games"].assert_not_called()
            mocks["choose_source"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
