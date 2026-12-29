"""Exercise the optional alias setup against synthetic Rhino settings only."""

import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, main, mock

SCRIPT = Path(__file__).resolve().parents[1] / "Install.py"


class SetupChecks(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "设备 工具"
        self.folder.mkdir()
        self.location = self.folder / "Install.py"
        self.location.touch()
        self.target = self.folder / "Rhino7_Station_Facade.py"
        self.target.touch()
        self.data = {"Other": "! _Line"}
        self.aliases = NS(
            GetNames=lambda: list(self.data),
            IsAlias=lambda key: key in self.data,
            GetMacro=self.data.get,
            Add=self.add,
            Delete=lambda key: bool(self.data.pop(key)),
        )
        self.commands = NS(IsCommand=lambda alias: False)
        self.answer = 6
        self.dialogs = []
        modules = {
            "Rhino": NS(
                Commands=NS(Command=self.commands),
                ApplicationSettings=NS(CommandAliasList=self.aliases),
            ),
            "rhinoscriptsyntax": NS(MessageBox=self.message),
            "System.IO": NS(
                File=NS(Exists=os.path.isfile),
                Path=NS(
                    GetFullPath=os.path.abspath,
                    GetDirectoryName=os.path.dirname,
                    Combine=os.path.join,
                ),
            ),
        }
        with mock.patch.dict(sys.modules, modules):
            script = runpy.run_path(str(SCRIPT))
            self.install = script["setup"]
            self.setup_main = script["main"]

    def message(self, prompt, flags, title):
        self.dialogs.append(prompt)
        return self.answer if flags else 1

    def add(self, key, macro):
        self.assertNotIn(key, self.data)
        self.data[key] = macro
        return True

    def run_setup(self):
        self.install(str(self.location))

    def test_unicode_absolute_path_then_uninstall(self):
        self.run_setup()
        self.assertEqual(
            self.data["FacadeKit"], '! _-RunPythonScript "' + str(self.target) + '"'
        )
        self.answer = 7
        self.run_setup()
        self.assertIn("FacadeKit", self.data)
        self.answer = 6
        self.run_setup()
        self.assertEqual(self.data, {"Other": "! _Line"})
        self.assertEqual(set(self.folder.iterdir()), {self.target, self.location})

    def test_preserve_other_alias_case_and_path(self):
        for key, macro in [
            ("facadekit", "! _Line"),
            ("FacadeKit", '! _-RunPythonScript "/another/Rhino7_Station_Facade.py"'),
        ]:
            self.data[key] = macro
            before = self.data.copy()
            self.run_setup()
            self.assertEqual(self.data, before)
            del self.data[key]

    def test_cancel_existing_command_missing_file_no_changes(self):
        self.answer = 7
        self.run_setup()
        self.answer = 6
        self.commands.IsCommand = lambda alias: True
        self.run_setup()
        self.commands.IsCommand = lambda alias: False
        self.target.unlink()
        self.run_setup()
        self.install(None)
        self.assertEqual(self.data, {"Other": "! _Line"})

    def test_remove_after_main_script_is_missing(self):
        self.run_setup()
        self.target.unlink()
        self.run_setup()
        self.assertEqual(self.data, {"Other": "! _Line"})

    def test_user_selected_fallback_path(self):
        scope = self.setup_main.__globals__
        scope["__file__"] = None
        scope["Path"].GetFileName = os.path.basename
        scope["rs"].OpenFileName = lambda *args: str(self.target)
        self.setup_main()
        self.assertNotIn("FacadeKit", self.data)
        scope["rs"].OpenFileName = lambda *args: str(self.location)
        self.setup_main()
        self.assertIn("FacadeKit", self.data)

    def test_bad_path_no_alias(self):
        with mock.patch("os.path.abspath", return_value='/tmp/a"b/Install.py'):
            # Use direct injection here because the host adapter stores its own callable.
            path = self.install.__globals__["Path"]
            path.GetFullPath = os.path.abspath
            self.run_setup()
        self.assertEqual(self.data, {"Other": "! _Line"})


if __name__ == "__main__":
    main()
