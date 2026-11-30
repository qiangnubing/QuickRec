from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import tkinter as tk
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import short_video_capture
from short_video_capture import app as app_module
from short_video_capture.audio import AudioDevices
from short_video_capture.config import AppSettings, SettingsStore
from short_video_capture.i18n import set_language
from short_video_capture.tray import (
    WM_CONTEXTMENU,
    WM_LBUTTONUP,
    WM_RBUTTONUP,
    WM_TRAY_CALLBACK,
    TrayError,
    TrayIcon,
)


class TrayIconMessageTests(unittest.TestCase):
    def test_left_click_emits_left_click_command_without_opening_menu(self) -> None:
        commands: list[str] = []
        tray = TrayIcon(
            "QuickRec",
            Path("app.ico"),
            commands.append,
            left_click_command="show",
        )
        tray._hwnd = 1234

        with mock.patch.object(tray, "_show_menu") as show_menu:
            result = tray._handle_message(1234, WM_TRAY_CALLBACK, 0, WM_LBUTTONUP)

        self.assertEqual(result, 0)
        self.assertEqual(commands, ["show"])
        show_menu.assert_not_called()

    def test_right_click_and_context_menu_open_menu_without_emitting_left_click(
        self,
    ) -> None:
        commands: list[str] = []
        tray = TrayIcon(
            "QuickRec",
            Path("app.ico"),
            commands.append,
            left_click_command="show",
        )

        with mock.patch.object(tray, "_show_menu") as show_menu:
            tray._handle_message(0, WM_TRAY_CALLBACK, 0, WM_RBUTTONUP)
            tray._handle_message(0, WM_TRAY_CALLBACK, 0, WM_CONTEXTMENU)

        self.assertEqual(show_menu.call_count, 2)
        self.assertEqual(commands, [])

    def test_left_click_with_no_left_click_command_does_nothing_while_right_click_opens_menu(
        self,
    ) -> None:
        commands: list[str] = []
        tray = TrayIcon(
            "QuickRec",
            Path("app.ico"),
            commands.append,
            left_click_command=None,
        )

        with mock.patch.object(tray, "_show_menu") as show_menu:
            tray._handle_message(0, WM_TRAY_CALLBACK, 0, WM_LBUTTONUP)
            self.assertEqual(commands, [])
            show_menu.assert_not_called()

            tray._handle_message(0, WM_TRAY_CALLBACK, 0, WM_RBUTTONUP)
            show_menu.assert_called_once()

    def test_left_click_ignored_while_menu_is_open(self) -> None:
        commands: list[str] = []
        tray = TrayIcon(
            "QuickRec",
            Path("app.ico"),
            commands.append,
            left_click_command="show",
        )
        tray._menu_open = True

        with mock.patch.object(tray, "_show_menu") as show_menu:
            tray._handle_message(0, WM_TRAY_CALLBACK, 0, WM_LBUTTONUP)

        self.assertEqual(commands, [])
        show_menu.assert_not_called()


class _FakeTrayIcon:
    instances: list[_FakeTrayIcon] = []
    fail_on_start: bool = False

    def __init__(
        self,
        tooltip: str,
        icon_path: Path,
        on_command: object,
        menu_items: object = None,
        *,
        left_click_command: str | None = None,
    ) -> None:
        self.tooltip = tooltip
        self.icon_path = icon_path
        self.on_command = on_command
        self.menu_items = menu_items
        self.left_click_command = left_click_command
        self.started = False
        self.stopped = False
        _FakeTrayIcon.instances.append(self)

    def start(self, timeout: float = 4.0) -> None:
        if _FakeTrayIcon.fail_on_start:
            raise TrayError("tray unavailable")
        self.started = True

    def stop(self, timeout: float = 2.0) -> None:
        self.stopped = True


@unittest.skipUnless(os.name == "nt", "仅 Windows")
class RecorderAppTrayAndWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeTrayIcon.instances = []
        _FakeTrayIcon.fail_on_start = False
        self._temp_dir = tempfile.TemporaryDirectory()
        temp_root = Path(self._temp_dir.name)
        settings_file = temp_root / "settings.json"
        output_dir = temp_root / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        store = SettingsStore(path=settings_file)
        store.save(AppSettings(output_dir=str(output_dir), language="zh"))

        self._patches = [
            mock.patch.object(app_module, "SettingsStore", return_value=store),
            mock.patch.object(
                app_module,
                "list_audio_devices",
                return_value=AudioDevices((), (), None, None),
            ),
            mock.patch.object(app_module, "TrayIcon", _FakeTrayIcon),
        ]
        for patcher in self._patches:
            patcher.start()

        self.root = tk.Tk()
        self.app = app_module.RecorderApp(self.root)
        self.root.update()

    def tearDown(self) -> None:
        try:
            if not self.app._destroyed:
                self.app._destroy()
            else:
                try:
                    self.root.destroy()
                except tk.TclError:
                    pass
        finally:
            for patcher in reversed(self._patches):
                patcher.stop()
            set_language("zh")
            self._temp_dir.cleanup()

    def test_minimize_stays_in_taskbar_and_does_not_start_tray(self) -> None:
        self.root.iconify()
        deadline = time.monotonic() + 0.15
        while time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.02)

        self.assertIsNone(self.app._tray)
        self.assertEqual(_FakeTrayIcon.instances, [])
        self.assertEqual(self.root.state(), "iconic")
        self.assertFalse(self.app._destroyed)

    def test_close_when_idle_hides_to_tray_with_left_click_show(self) -> None:
        self.app._on_close()

        self.assertFalse(self.app._destroyed)
        self.assertEqual(self.app._tray_mode, "idle")
        self.assertEqual(self.root.state(), "withdrawn")
        self.assertEqual(len(_FakeTrayIcon.instances), 1)
        tray = _FakeTrayIcon.instances[0]
        self.assertTrue(tray.started)
        self.assertEqual(tray.left_click_command, "show")

    def test_left_click_tray_restores_main_window_and_ignores_duplicate_show(
        self,
    ) -> None:
        self.app._on_close()
        tray = _FakeTrayIcon.instances[0]

        with mock.patch.object(
            self.app, "_restore_main", wraps=self.app._restore_main
        ) as restore_spy:
            if self.app._poll_job is not None:
                self.root.after_cancel(self.app._poll_job)
                self.app._poll_job = None
            self.app._on_tray_command("show")
            self.app._poll_events()
            self.assertEqual(restore_spy.call_count, 1)
            self.assertIsNone(self.app._tray)
            self.assertTrue(tray.stopped)
            self.assertEqual(self.root.state(), "normal")

            self.app._handle_tray_command("show")
            self.assertEqual(restore_spy.call_count, 1)

    def test_tray_exit_command_destroys_app(self) -> None:
        self.app._on_close()
        tray = _FakeTrayIcon.instances[0]

        self.app._handle_tray_command("exit")

        self.assertTrue(self.app._destroyed)
        self.assertTrue(tray.stopped)

    def test_close_when_tray_unavailable_exits_cleanly(self) -> None:
        _FakeTrayIcon.fail_on_start = True

        self.app._on_close()

        self.assertTrue(self.app._destroyed)
        self.assertIsNone(self.app._tray)

    def test_recording_tray_disables_left_click_command(self) -> None:
        ok = self.app._start_tray("recording")

        self.assertTrue(ok)
        self.assertEqual(self.app._tray_mode, "recording")
        self.assertEqual(len(_FakeTrayIcon.instances), 1)
        self.assertIsNone(_FakeTrayIcon.instances[0].left_click_command)


class VersionConsistencyTests(unittest.TestCase):
    def test_version_is_1_4_3_across_package_and_metadata(self) -> None:
        self.assertEqual(short_video_capture.__version__, "1.4.3")

        pyproject = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(pyproject["project"]["version"], "1.4.3")

        version_info = (ROOT / "packaging" / "version_info.txt").read_text(
            encoding="utf-8"
        )
        self.assertIn("filevers=(1, 4, 3, 0)", version_info)
        self.assertIn("prodvers=(1, 4, 3, 0)", version_info)
        self.assertIsNotNone(
            re.search(r"StringStruct\('FileVersion',\s*'1\.4\.3'\)", version_info)
        )
        self.assertIsNotNone(
            re.search(r"StringStruct\('ProductVersion',\s*'1\.4\.3'\)", version_info)
        )


if __name__ == "__main__":
    unittest.main()
