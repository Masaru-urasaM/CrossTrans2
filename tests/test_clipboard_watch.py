"""Auto-copied selections, terminals that never get Ctrl+C, and the failed capture's way out (Decision 118)."""
import logging
import queue
import re
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import src.core  # noqa: F401  (must precede `config`: see project CLAUDE.md)
from src.app import TranslatorApp
from src.core import selection_capture
from src.core.clipboard_watch import AUTO_COPY_SECONDS, MAX_AGE_SECONDS, ClipboardWatcher
from src.core.result_status import FailureText
from src.core.selection_capture import (
    KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, VK_C, VK_CONTROL, VK_INSERT, capture_selected_text, terminal_copy_key,
)
from src.core.translation import TranslationService
from tests.test_selection_capture import _FakeClock, _FakeUser32

TERMINAL, POPUP, OTHER = 1001, 2002, 3003
OWN_PID = 77
VK_LBUTTON, VK_RBUTTON = 1, 2


class _Desktop(_FakeUser32):
    """A user32 with a mouse, several windows and window classes."""

    def __init__(self, window_class='CASCADIA_HOSTING_WINDOW_CLASS'):
        super().__init__()
        self.pids = {TERMINAL: 11, POPUP: OWN_PID, OTHER: 33}
        self.under = TERMINAL
        self.point = (100, 100)
        self.window_class = window_class
        self.tapped = set()
        self.swapped = 0

    def GetAsyncKeyState(self, vk):
        state = super().GetAsyncKeyState(vk)
        if vk in self.tapped:
            self.tapped.discard(vk)
            state |= 1
        return state

    def GetSystemMetrics(self, _index):
        return self.swapped

    def GetCursorPos(self, pointer):
        pointer._obj.x, pointer._obj.y = self.point
        return 1

    def WindowFromPoint(self, _point):
        return self.under

    def GetAncestor(self, hwnd, _flag):
        return hwnd

    def GetClassNameW(self, _hwnd, buffer, _size):
        buffer.value = self.window_class
        return len(self.window_class)


class _Session:
    """Drives a watcher the way a user would, one sample at a time."""

    def __init__(self, **options):
        self.desktop = _Desktop(**options)
        self.clock = _FakeClock()
        self.watcher = ClipboardWatcher(self.desktop, self.clock.monotonic, own_pid=OWN_PID)
        self.button = VK_LBUTTON
        self.tick()

    def tick(self, seconds=0.015):
        self.clock.now += seconds
        self.watcher.poll()

    def wait(self, seconds):
        for _ in range(int(seconds / 0.1)):
            self.tick(0.1)

    def drag(self, window=TERMINAL, start=(100, 100), end=(300, 100)):
        self.desktop.under, self.desktop.point = window, start
        self.desktop.down_vks.add(self.button)
        self.tick()
        self.desktop.point = end
        self.tick()
        self.desktop.down_vks.discard(self.button)
        self.tick()

    def click(self, window=TERMINAL, point=(100, 100)):
        self.drag(window, point, point)

    def write(self):
        self.desktop.seq += 1
        self.tick()

    def matched(self, window=TERMINAL):
        return self.watcher.auto_copied(window, self.desktop.seq)


class TestEvidence:
    def test_copy_right_after_a_drag_is_the_selection(self):
        s = _Session()
        s.drag()
        s.wait(0.7)
        s.write()
        assert s.matched()
        assert not s.matched(OTHER)

    def test_a_program_that_writes_twice_is_followed(self):
        s = _Session()
        s.drag()
        s.write()
        s.wait(0.3)
        s.write()
        assert s.matched()

    def test_double_click_selects_but_a_plain_click_does_not(self):
        s = _Session()
        s.click()
        s.write()
        assert not s.matched()
        s.wait(2)
        s.click()
        s.click()
        s.write()
        assert s.matched()

    def test_an_old_copy_is_not_the_new_selection(self):
        s = _Session()
        s.drag()
        s.write()
        s.drag(start=(50, 50))            # selected, but the program copied nothing this time
        assert not s.matched()

    @pytest.mark.parametrize('quick', [False, True])
    def test_a_later_click_ends_the_selection(self, quick):
        s = _Session()
        s.drag()
        s.write()
        if quick:
            s.desktop.tapped.add(VK_LBUTTON)
            s.tick()
        else:
            s.click(point=(400, 400))
        assert not s.matched()

    def test_the_users_own_ctrl_c_is_not_an_auto_copy(self):
        s = _Session()
        s.drag()
        s.desktop.down_vks.add(VK_CONTROL)
        s.tick()
        s.write()
        assert not s.matched()

    def test_a_copy_long_after_the_selection_does_not_count(self):
        s = _Session()
        s.drag()
        s.wait(AUTO_COPY_SECONDS + 0.5)
        s.write()
        assert not s.matched()

    def test_evidence_expires(self):
        s = _Session()
        s.drag()
        s.write()
        s.clock.now += MAX_AGE_SECONDS + 1
        assert not s.matched()

    def test_another_window_in_front_does_not_count(self):
        s = _Session()
        s.drag()
        s.desktop.fg_hwnd = OTHER
        s.write()
        s.desktop.fg_hwnd = TERMINAL
        s.tick()
        assert not s.matched()

    def test_anything_written_later_replaces_the_evidence(self):
        s = _Session()
        s.drag()
        s.write()
        s.wait(AUTO_COPY_SECONDS + 1)
        s.write()
        assert not s.matched()

    def test_closing_our_popup_keeps_the_selection_but_its_copy_button_does_not_count(self):
        s = _Session()
        s.drag()
        s.write()
        s.click(window=POPUP)
        assert s.matched()
        s.write()                          # the popup's Copy button, with the terminal still in front
        assert not s.matched()

    def test_our_restored_clipboard_is_not_a_selection(self):
        s = _Session()
        s.drag()
        s.write()
        s.watcher.note_own_write(s.desktop.seq)
        assert not s.matched()

    def test_a_stall_makes_the_order_unknown(self):
        s = _Session()
        s.drag()
        s.desktop.seq += 1
        s.tick(1.0)
        assert not s.matched()

    def test_swapped_mouse_buttons(self):
        s = _Session()
        s.desktop.swapped, s.button = 1, VK_RBUTTON
        s.drag()
        s.write()
        assert s.matched()

    def test_a_failing_sample_drops_the_evidence_and_does_not_end_the_thread(self):
        s = _Session()
        s.drag()
        s.write()
        watcher, calls = s.watcher, []

        class _Stop:
            def wait(self, _seconds):
                calls.append(1)
                return len(calls) > 3
        watcher._stop = _Stop()
        s.desktop.GetForegroundWindow = Mock(side_effect=OSError('gone'))
        watcher._run()
        assert len(calls) > 3
        assert not s.matched()


class _Clipboard:
    def __init__(self, desktop, text='', private=False):
        self.desktop, self.text, self.private = desktop, text, private
        self.restored = []
        self.on_read = None

    def get_sequence_number(self, user32=None):
        return self.desktop.seq

    def is_private(self):
        return self.private

    def save_clipboard(self):
        return {13: 'PRIOR'}

    def restore_clipboard(self, saved):
        self.restored.append(saved)
        self.desktop.seq += 1

    def get_text(self):
        if self.on_read:
            self.on_read()
        return self.text


def _capture(session, clipboard, report=None, clock=None):
    clock = clock or _FakeClock()
    return capture_selected_text(clipboard=clipboard, user32=session.desktop, check=None, watcher=session.watcher,
                                 monotonic=clock.monotonic, sleep=clock.sleep, report=report)


def _keys(desktop):
    return {vk for batch in desktop.sent for vk, _flags in batch}


@pytest.fixture(autouse=True)
def no_process_lookup(monkeypatch):
    monkeypatch.setattr(selection_capture, 'describe_window',
                        lambda hwnd, user32=None: ('app.exe', getattr(user32, 'window_class', '')))


class TestCapture:
    @pytest.mark.parametrize('window_class', ['CASCADIA_HOSTING_WINDOW_CLASS', 'Chrome_WidgetWin_1'])
    def test_auto_copied_text_is_used_without_any_key(self, window_class, caplog):
        s = _Session(window_class=window_class)
        s.drag()
        s.write()
        clipboard, report = _Clipboard(s.desktop, 'SELECTED_SECRET'), {}
        with caplog.at_level(logging.INFO):
            assert _capture(s, clipboard, report) == ('SELECTED_SECRET', False)
        assert s.desktop.sent == [] and clipboard.restored == []
        assert report['source'] == 'auto_copy'
        assert 'SELECTED_SECRET' not in caplog.text

    def test_private_or_changing_clipboard_is_not_taken_as_auto_copied(self):
        for private in (True, False):
            s = _Session()
            s.drag()
            s.write()
            clipboard = _Clipboard(s.desktop, 'x', private=private)
            if not private:
                clipboard.on_read = lambda s=s: setattr(s.desktop, 'seq', s.desktop.seq + 1)
            assert selection_capture.read_auto_copied(TERMINAL, clipboard, s.desktop, s.watcher) is None

    def test_terminal_gets_one_ctrl_insert_and_never_ctrl_c(self, caplog):
        s = _Session()
        report = {}
        with caplog.at_level(logging.INFO):
            assert _capture(s, _Clipboard(s.desktop, 'STALE'), report) == (None, False)
        assert s.desktop.sent == [[(VK_CONTROL, 0), (VK_INSERT, KEYEVENTF_EXTENDEDKEY),
                                   (VK_INSERT, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP),
                                   (VK_CONTROL, KEYEVENTF_KEYUP)]]
        assert report == {'source': '', 'terminal': True}
        data = [r.data for r in caplog.records if getattr(r, 'event', '') == 'selection'][-1]
        assert data['process'] == 'app.exe' and data['window_class'] == 'CASCADIA_HOSTING_WINDOW_CLASS'
        assert 'STALE' not in caplog.text

    def test_native_terminal_selection_is_read_and_the_clipboard_put_back(self):
        s = _Session()
        s.desktop.on_send = lambda batch: setattr(s.desktop, 'seq', s.desktop.seq + 1) or len(batch)
        clipboard, report = _Clipboard(s.desktop, 'NATIVE'), {}
        assert _capture(s, clipboard, report) == ('NATIVE', False)
        assert report['source'] == 'copy_key' and clipboard.restored == [{13: 'PRIOR'}]
        assert s.watcher._own_sequence == s.desktop.seq

    def test_a_copy_that_lands_late_is_still_read(self):
        s = _Session()
        clock = _FakeClock(on_sleep=lambda now: setattr(s.desktop, 'seq', 11) if now > 1.0 else None)
        assert _capture(s, _Clipboard(s.desktop, 'LATE'), clock=clock)[0] == 'LATE'

    @pytest.mark.parametrize('window_class', ['PuTTY', 'org.wezfurlong.wezterm'])
    def test_terminals_without_a_harmless_key_get_none(self, window_class):
        s = _Session(window_class=window_class)
        assert _capture(s, _Clipboard(s.desktop, 'STALE'))[0] is None
        assert s.desktop.sent == []

    def test_ordinary_apps_still_get_ctrl_c(self):
        s = _Session(window_class='Notepad')
        assert _capture(s, _Clipboard(s.desktop, 'STALE'))[0] is None
        assert len(s.desktop.sent) == 3 and VK_C in _keys(s.desktop)

    def test_newer_clipboard_content_is_not_overwritten(self):
        s = _Session(window_class='Notepad')
        s.desktop.on_send = lambda batch: setattr(s.desktop, 'seq', s.desktop.seq + 1) or len(batch)
        clipboard = _Clipboard(s.desktop, 'TEXT')
        original = selection_capture.log_event

        def newer(*args, **kwargs):
            s.desktop.seq += 1
            return original(*args, **kwargs)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(selection_capture, 'log_event', newer)
            assert _capture(s, clipboard)[0] == 'TEXT'
        assert clipboard.restored == []

    def test_known_terminals(self):
        assert terminal_copy_key('WindowsTerminal.exe', '') == (True, VK_INSERT)
        assert terminal_copy_key('alacritty.exe', 'Window Class') == (True, None)
        assert terminal_copy_key('Code.exe', 'Chrome_WidgetWin_1') == (False, None)


class TestService:
    def _service(self, monkeypatch, clipboard_text='COPIED', private=False, terminal=True):
        service = TranslationService.__new__(TranslationService)
        monkeypatch.setattr(selection_capture, 'capture_selected_text',
                            lambda clipboard, report: report.update(source='', terminal=terminal) or (None, False))
        monkeypatch.setattr('src.core.translation.ClipboardManager',
                            SimpleNamespace(is_private=lambda: private, get_text=lambda: clipboard_text))
        return service

    def test_failure_offers_the_clipboard_and_explains_terminals(self, monkeypatch):
        service = self._service(monkeypatch)
        assert service._capture_selected_text() is None
        notice = service._selection_failure_notice()
        assert notice.clipboard_text == 'COPIED' and notice.is_error
        assert 'terminal' in notice and 'COPIED' not in notice

    @pytest.mark.parametrize('text,private', [('secret', True), ('  \n', False), ('', False)])
    def test_private_or_empty_clipboard_is_not_offered(self, monkeypatch, text, private):
        service = self._service(monkeypatch, text, private, terminal=False)
        service._capture_selected_text()
        notice = service._selection_failure_notice()
        assert notice.clipboard_text == '' and 'three Ctrl+C' in notice

    @pytest.mark.parametrize('method,worker', [('do_translate_or_fix', 'translate_or_fix'),
                                               ('do_grammar_fix', 'fix_grammar')])
    def test_given_text_skips_capture_and_cooldown(self, method, worker):
        service = TranslationService.__new__(TranslationService)
        service.last_translation_time = service.last_grammar_fix_time = float('inf')
        service.config = SimpleNamespace(get_furigana_enabled=lambda: False)
        service.translation_queue = queue.Queue()
        service._configure_api = lambda: True
        service.get_trial_info = lambda: None
        service.get_selected_text = Mock(side_effect=AssertionError('must not capture'))
        setattr(service, worker, Mock(return_value='done'))
        arguments = ('English',) if method == 'do_translate_or_fix' else ()
        getattr(service, method)(*arguments, text='given')
        assert service.translation_queue.get_nowait()[:2] == ('given', 'done')


class TestApp:
    def _app(self, terminal=False, source='copy_key'):
        app = TranslatorApp.__new__(TranslatorApp)
        app._source_hwnd = TERMINAL
        app._replace_blocked = False
        app.current_target_lang = 'English'
        app.translation_service = MagicMock(selection_source=source)
        app.quick_translate_manager = MagicMock(_is_grammar=False)
        app._start_translation_task = lambda operation, target: operation()
        return app

    @pytest.mark.parametrize('terminal,source,allowed', [
        (False, 'copy_key', True), (True, 'copy_key', False), (False, 'auto_copy', False)])
    def test_replace_never_pastes_into_a_terminal(self, monkeypatch, terminal, source, allowed):
        monkeypatch.setattr(selection_capture, 'is_terminal_window', lambda _hwnd: terminal)
        assert self._app(source=source)._replace_allowed() is allowed

    def test_clipboard_button_translates_the_previewed_text(self):
        app = self._app()
        app._on_quick_translate_clipboard('previewed')
        app.translation_service.do_translate_or_fix.assert_called_once_with('English', text='previewed')
        assert app._replace_allowed() is False

    def test_clipboard_button_after_a_grammar_hotkey_fixes_grammar(self):
        app = self._app()
        app.quick_translate_manager._is_grammar = True
        app._on_quick_translate_clipboard('previewed')
        app.translation_service.do_grammar_fix.assert_called_once_with(text='previewed')

    def test_empty_offer_does_nothing(self):
        app = self._app()
        app._on_quick_translate_clipboard(' ')
        app.translation_service.do_translate_or_fix.assert_not_called()


class TestPopup:
    def _names(self, manager):
        found = []

        def walk(widget):
            for child in widget.winfo_children():
                try:
                    found.append(str(child.cget('text')))
                except Exception:
                    pass
                walk(child)
        walk(manager._btn_frame)
        return ' | '.join(found)

    @pytest.fixture
    def manager(self, tk_root):
        from src.ui.quick_translate import QuickTranslateManager
        manager = QuickTranslateManager(tk_root)
        yield manager
        manager.close()

    def test_failed_capture_offers_the_clipboard_with_a_preview(self, manager):
        clicked = []
        manager.configure_callbacks(on_translate_clipboard=clicked.append)
        text = 'word ' * 300
        manager.show(FailureText('No text received after three Ctrl+C attempts.', clipboard_text=text), 'English')
        assert 'Translate clipboard text' in self._names(manager)
        assert 'Screenshot Translate' in self._names(manager)
        shown = manager.popup_text.get_plain()
        assert re.search(r'1,500', shown) and len(shown) < 300
        manager._handle_translate_clipboard()
        assert clicked == [text]

    def test_no_offer_without_clipboard_text_or_for_other_failures(self, manager):
        manager.show(FailureText('No text received after three Ctrl+C attempts.'), 'English')
        assert 'Translate clipboard text' not in self._names(manager)
        manager.show(FailureText('Error: HTTP 429: rate_limit_exceeded'), 'English')
        assert 'Screenshot Translate' not in self._names(manager)

    def test_replace_is_left_out_when_not_allowed(self, manager):
        manager.show('Hello', 'English', original='Bonjour', allow_replace=False)
        assert not manager.popup_replace_btn.winfo_manager()
        manager.show('Hello', 'English', original='Bonjour')
        assert manager.popup_replace_btn.winfo_manager()
