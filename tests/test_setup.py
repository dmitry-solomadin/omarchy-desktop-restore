import importlib.util
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REAL_RUN = subprocess.run
spec = importlib.util.spec_from_file_location('setup', ROOT / 'lib/setup.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        env = patch.dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.home / '.codex'),
                         CLAUDE_CONFIG_DIR=str(self.home / '.claude'), XDG_CONFIG_HOME=str(self.home / '.config'),
                         XDG_STATE_HOME=str(self.home / '.local/state'), WAYLAND_DISPLAY='wayland-test')
        env.start()
        self.addCleanup(env.stop)
        self.commands = []
        self.launched = []

        def run(args):
            self.commands.append(args)
            return '[]' if args == ['hyprctl', '-j', 'binds'] else ''

        for mocking in (patch.object(setup, 'run', side_effect=run),
                        patch.object(setup, 'launch', side_effect=lambda *args: self.launched.append(args)),
                        patch.object(setup.shutil, 'which', return_value='/usr/bin/python3'),
                        patch.object(setup.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', ''))):
            mocking.start()
            self.addCleanup(mocking.stop)
        self.integration = setup.Setup(self.home / 'plugin with spaces')
        self.integration.bindings.parent.mkdir(parents=True)
        self.integration.bindings.write_text('-- My keybindings\n')
        self.integration.menu.parent.mkdir(parents=True)
        self.original_menu = '{\n // Keep my comments\n "personal": {"action": "open https://example.com/a,b"}\n}\n'
        self.integration.menu.write_text(self.original_menu)
        # Test preservation of an explicit mode, independently of the runner's umask.
        self.integration.menu.chmod(0o644)

    def choose(self, **choices):
        self.integration.choices.parent.mkdir(parents=True, exist_ok=True)
        self.integration.choices.write_text(json.dumps(choices))

    def answer(self, code):
        """Run the question as its terminal would, with gum returning code."""
        result = subprocess.CompletedProcess([], code, '', '')
        with patch.object(setup.subprocess, 'run', return_value=result), patch('builtins.print'):
            return self.integration.agent_hooks('ask', ['claude', 'codex'])

    def hooked(self):
        return self.integration.hooked_agents(json.loads(self.integration.receipt.read_text()))

    def test_install_and_uninstall_round_trip_with_spaces_in_path(self):
        self.integration.install()
        menu = setup.parse_jsonc(self.integration.menu.read_text())
        self.assertIn("'", menu['system.reboot']['action'])
        self.assertIn('exec omarchy-system reboot', menu['system.reboot']['action'])
        self.assertIn('personal', menu)
        self.assertEqual(self.integration.menu.stat().st_mode & 0o777, 0o644)
        unit = (self.home / '.config/systemd/user' / setup.UNIT).read_text()
        self.assertIn('0.7s', unit)
        self.assertIn('TimeoutStopSec=1s', unit)
        self.integration.install()  # idempotent, no repeated blocks
        self.assertEqual(self.integration.menu.read_text().count(setup.BEGIN), 1)
        self.integration.uninstall()
        self.assertEqual(self.integration.menu.read_text(), self.original_menu)
        self.assertEqual(self.integration.bindings.read_text(), '-- My keybindings\n')
        self.assertFalse((self.home / '.local/bin/desktop-restore').exists())
        self.assertFalse(self.integration.state.exists())
        self.assertEqual(list(self.home.rglob('*.bak.desktop-restore-*')), [])

    def test_install_on_foot_only_desktop_does_not_require_ghostty(self):
        with patch.object(setup.shutil, 'which', side_effect=lambda command:
                          None if command == 'ghostty' else '/usr/bin/' + command):
            self.integration.install()
        self.assertTrue(self.integration.receipt.exists())

    def test_upgrade_adds_shortcut_source_tag_and_preserves_user_bindings(self):
        self.integration.install()
        receipt = json.loads(self.integration.receipt.read_text())
        binding = next(item for item in receipt['files'] if item['path'] == str(self.integration.bindings))
        new = binding['block']
        old = new.replace(' --source shortcut', '').replace('hl.unbind("SUPER + SHIFT + R")\n', '')
        text = self.integration.bindings.read_text().replace(new, old) + '\n-- Added by user\n'
        self.integration.bindings.write_text(text)
        binding.update(block=old, after=binding['after'].replace(new, old))
        self.integration.receipt.write_text(json.dumps(receipt))
        self.commands.clear()
        self.integration.upgrade()
        self.assertIn('--source shortcut', self.integration.bindings.read_text())
        self.assertIn('-- Added by user', self.integration.bindings.read_text())
        self.assertIn(['hyprctl', 'reload'], self.commands)
        self.assertIn(['hyprctl', 'configerrors'], self.commands)
        self.integration.uninstall()
        self.assertEqual(self.integration.bindings.read_text(), '-- My keybindings\n\n-- Added by user\n')

    def test_watcher_and_lifecycle_use_the_same_xdg_directories(self):
        self.integration.install()
        for unit in (setup.UNIT, setup.LIFECYCLE_UNIT):
            text = (self.home / '.config/systemd/user' / unit).read_text()
            self.assertIn('XDG_CONFIG_HOME=' + str(self.integration.config), text)
            self.assertIn('XDG_STATE_HOME=' + str(self.integration.state.parent), text)

    def test_failed_upgrade_rolls_back_new_files_receipt_and_user_edits(self):
        self.choose(claude=True, codex=True)
        with patch.object(setup.shutil, 'which', side_effect=lambda command:
                          None if command == 'codex' else '/usr/bin/python3'):
            self.integration.install()
        settings = self.home / '.claude/settings.json'
        value = json.loads(settings.read_text())
        value['theme'] = 'changed-since-install'
        settings.write_text(json.dumps(value))
        receipt = json.loads(self.integration.receipt.read_text())
        paths = [Path(item['path']) for item in receipt['files']] + [self.integration.receipt]
        before = {path: (path.read_bytes(), path.stat().st_mode) for path in paths}
        original_write = setup.write
        failed = False

        def fail_receipt(path, *args):
            nonlocal failed
            if path == self.integration.receipt and not failed:
                failed = True
                raise OSError('simulated write failure')
            original_write(path, *args)

        with patch.object(setup, 'write', side_effect=fail_receipt):
            with self.assertRaisesRegex(OSError, 'simulated'):
                self.integration.install()
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mode) for path in paths})
        self.assertFalse((self.home / '.codex/hooks.json').exists())

    def test_uninstall_refuses_a_managed_path_replaced_by_a_symlink(self):
        self.integration.install()
        path = self.home / '.local/bin/desktop-restore'
        original = path.with_name('user-launcher')
        path.rename(original)
        path.symlink_to(original)
        with self.assertRaisesRegex(RuntimeError, 'symlink'):
            self.integration.uninstall()
        self.assertTrue(path.is_symlink())
        self.assertTrue(self.integration.receipt.exists())

    def test_failed_service_restart_rolls_back_upgrade_receipt_and_files(self):
        self.integration.root.mkdir()
        self.integration.install()
        (self.integration.root / 'manifest.json').write_text('{"version":"new"}')
        receipt = json.loads(self.integration.receipt.read_text())
        paths = [Path(item['path']) for item in receipt['files']] + [self.integration.receipt]
        before = {path: path.read_bytes() for path in paths}

        def fail_restart(args):
            if 'restart' in args:
                raise RuntimeError('Service restart failed')
            return ''

        with patch.object(setup, 'run', side_effect=fail_restart):
            with self.assertRaisesRegex(RuntimeError, 'restart failed'):
                self.integration.start()
        self.assertEqual(before, {path: path.read_bytes() for path in paths})
        self.assertNotEqual(json.loads(self.integration.receipt.read_text())['revision'], self.integration.revision())

    def test_uninstall_preserves_unrelated_later_config_changes(self):
        self.integration.install()
        with self.integration.bindings.open('a') as stream:
            stream.write('-- Later customization\n')
        menu = self.integration.menu.read_text()
        last = menu.rfind('}')
        self.integration.menu.write_text(menu[:last] + ' "another": {"label": "Keep me"}\n' + menu[last:])
        self.integration.uninstall()
        self.assertIn('Later customization', self.integration.bindings.read_text())
        parsed = setup.parse_jsonc(self.integration.menu.read_text())
        self.assertEqual(parsed['another']['label'], 'Keep me')
        self.assertNotIn('system.reboot', parsed)

    def test_upgrade_and_uninstall_preserve_sibling_agent_hooks(self):
        self.choose(claude=True)
        self.integration.install()
        settings = self.home / '.claude/settings.json'
        config = json.loads(settings.read_text())
        extra = {'type': 'command', 'command': 'my-custom-hook'}
        for event in ('SessionStart', 'UserPromptSubmit'):
            config['hooks'][event][0]['hooks'].append(extra)
        settings.write_text(json.dumps(config))
        self.integration.upgrade()
        self.assertEqual(json.loads(settings.read_text()), config)
        self.integration.uninstall()
        remaining = json.loads(settings.read_text())
        for event in ('SessionStart', 'UserPromptSubmit'):
            self.assertEqual(remaining['hooks'][event], [{'hooks': [extra]}])

    def test_upgrade_leaves_agent_settings_untouched_and_keeps_non_ascii_text(self):
        self.choose(claude=True)
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('{"note": "scope — local"}\n')
        self.integration.install()
        self.assertIn('scope — local', settings.read_text())
        # The agent rewrites its file in its own style after our hooks went in.
        text = json.dumps(json.loads(settings.read_text()), ensure_ascii=False) + '\n'
        settings.write_text(text)
        self.integration.upgrade()
        self.assertEqual(settings.read_text(), text)

    def test_changed_agent_hook_matcher_is_not_claimed_as_our_hook(self):
        group = {'hooks': [{'type': 'command', 'command': 'record'}]}
        self.assertIsNone(setup.Setup.agent_hook_group([{**group, 'matcher': 'different'}], group))

    def test_shell_entry_point_installs_once_without_restarting_on_reload(self):
        self.integration.root.mkdir()
        self.integration.execute('start')
        self.assertTrue(self.integration.receipt.exists())
        before = self.integration.receipt.read_bytes()
        self.commands.clear()
        self.integration.execute('start')
        self.assertEqual(self.commands, [['systemctl', '--user', 'start', setup.UNIT, setup.LIFECYCLE_UNIT]])
        self.assertEqual(self.integration.receipt.read_bytes(), before)
        self.assertEqual(self.integration.menu.read_text().count(setup.BEGIN), 1)

    def test_shell_start_refreshes_code_updates_once_and_keeps_user_settings(self):
        self.integration.root.mkdir()
        self.integration.execute('start')
        self.integration.bindings.write_text(self.integration.bindings.read_text() + '-- user setting\n')
        (self.integration.root / 'manifest.json').write_text('{"version":"updated"}')
        self.commands.clear()
        self.integration.execute('start')
        self.assertIn(['systemctl', '--user', 'restart', setup.UNIT, setup.LIFECYCLE_UNIT], self.commands)
        self.assertIn('-- user setting', self.integration.bindings.read_text())
        self.commands.clear()
        self.integration.execute('start')
        self.assertEqual(self.commands, [['systemctl', '--user', 'start', setup.UNIT, setup.LIFECYCLE_UNIT]])

    def test_linked_checkout_keeps_installed_paths_and_refreshes_edits(self):
        checkout = self.home / 'checkout'
        checkout.mkdir()
        self.integration.root.symlink_to(checkout, target_is_directory=True)
        self.integration.install()
        linked = setup.Setup(checkout)
        self.assertEqual(linked.root, self.integration.root)
        before = linked.receipt.read_bytes()
        self.commands.clear()
        linked.execute('start')
        self.assertEqual(linked.receipt.read_bytes(), before)
        self.assertEqual(self.commands, [['systemctl', '--user', 'start', setup.UNIT, setup.LIFECYCLE_UNIT]])
        (checkout / 'manifest.json').write_text('{"version":"edited"}')
        self.commands.clear()
        linked.execute('start')
        self.assertIn(['systemctl', '--user', 'restart', setup.UNIT, setup.LIFECYCLE_UNIT], self.commands)
        self.assertEqual(json.loads(linked.receipt.read_text())['root'], str(self.integration.root))
        unit = (self.home / '.config/systemd/user' / setup.UNIT).read_text()
        self.assertIn(str(self.integration.root), unit)

    def test_different_checkout_cannot_take_over_installed_integration(self):
        self.integration.root.mkdir()
        self.integration.install()
        other = self.home / 'other-checkout'
        other.mkdir()
        with self.assertRaisesRegex(RuntimeError, 'different plugin location'):
            setup.Setup(other).execute('start')

    def test_shell_start_upgrades_receipts_without_a_revision(self):
        self.integration.root.mkdir()
        self.integration.install()
        receipt = json.loads(self.integration.receipt.read_text())
        receipt.pop('revision')
        self.integration.receipt.write_text(json.dumps(receipt))
        self.integration.execute('start')
        self.assertEqual(json.loads(self.integration.receipt.read_text())['revision'], self.integration.revision())

    def test_shell_start_picks_up_an_agent_installed_after_saying_yes(self):
        self.integration.root.mkdir()
        self.choose(claude=True, codex=True)
        with patch.object(setup.shutil, 'which', side_effect=lambda command:
                          None if command == 'codex' else '/usr/bin/python3'):
            self.integration.execute('start')
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.integration.execute('start')
        self.assertTrue((self.home / '.codex/hooks.json').exists())
        self.assertEqual(self.launched, [])

    def test_first_start_adds_no_agent_hooks_and_asks_once(self):
        self.integration.root.mkdir()
        self.integration.execute('start')
        self.assertFalse((self.home / '.claude/settings.json').exists())
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertEqual(self.hooked(), set())
        self.assertEqual(len(self.launched), 1)
        launcher, command = self.launched[0]
        self.assertEqual(launcher, '/usr/bin/python3')  # which() is mocked for every command
        words = shlex.split(command)
        self.assertEqual(words[-4:], ['agent-hooks', 'ask', 'claude', 'codex'])
        self.assertEqual(words[-5], str(self.integration.root / 'lib/setup.py'))
        # The terminal does not inherit this process's environment.
        for name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
            self.assertIn(f'{name}={os.environ[name]}', words)
        self.integration.execute('start')
        self.assertEqual(len(self.launched), 1)

    def test_closed_question_records_nothing_and_returns_at_a_later_start(self):
        self.integration.root.mkdir()
        self.integration.execute('start')
        self.assertEqual(self.answer(130), setup.DISMISSED)
        self.assertFalse(self.integration.choices.exists())
        self.assertEqual(self.hooked(), set())
        old = time.time() - setup.ASK_AGAIN_AFTER - 1
        os.utime(self.integration.asked, (old, old))
        self.integration.execute('start')
        self.assertEqual(len(self.launched), 2)

    def test_answering_yes_adds_hooks_with_no_further_setup(self):
        self.integration.root.mkdir()
        self.integration.execute('start')
        self.assertEqual(self.answer(0), 0)
        self.assertEqual(self.hooked(), {'claude', 'codex'})
        self.assertEqual(self.integration.agent_choices(), {'claude': True, 'codex': True})
        settings = json.loads((self.home / '.claude/settings.json').read_text())
        command = settings['hooks']['SessionStart'][0]['hooks'][0]['command']
        self.assertIn('lib/agents.py', command)
        self.assertIn('record claude', command)
        old = time.time() - setup.ASK_AGAIN_AFTER - 1
        os.utime(self.integration.asked, (old, old))
        (self.integration.root / 'manifest.json').write_text('{"version":"updated"}')
        self.integration.execute('start')
        self.assertEqual(self.hooked(), {'claude', 'codex'})
        self.assertEqual(len(self.launched), 1)

    def test_answering_no_is_remembered(self):
        self.integration.root.mkdir()
        self.integration.execute('start')
        self.assertEqual(self.answer(1), 0)
        self.assertEqual(self.integration.agent_choices(), {'claude': False, 'codex': False})
        self.assertFalse((self.home / '.claude/settings.json').exists())
        old = time.time() - setup.ASK_AGAIN_AFTER - 1
        os.utime(self.integration.asked, (old, old))
        self.integration.execute('start')
        self.assertEqual(len(self.launched), 1)

    def test_question_answered_elsewhere_closes_without_asking(self):
        self.choose(claude=True, codex=False)
        with patch.object(setup.subprocess, 'run') as gum:
            self.assertEqual(self.integration.agent_hooks('ask', ['claude', 'codex']), setup.DISMISSED)
        gum.assert_not_called()

    def test_disable_restores_original_agent_settings_exactly(self):
        path = self.home / '.claude/settings.json'
        path.parent.mkdir()
        original = '{\n    "model": "custom"\n}\n'
        path.write_text(original)
        self.integration.install()
        with patch('builtins.print'):
            self.integration.agent_hooks('enable', [])
            self.assertEqual(self.hooked(), {'claude', 'codex'})
            self.assertNotEqual(path.read_text(), original)
            self.integration.agent_hooks('disable', ['claude'])
            self.assertEqual(path.read_text(), original)
            self.assertEqual(self.hooked(), {'codex'})
            self.integration.agent_hooks('disable', [])
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertEqual(self.hooked(), set())
        self.assertEqual(self.integration.agent_choices(), {'claude': False, 'codex': False})
        self.integration.uninstall()
        self.assertEqual(path.read_text(), original)

    def install_from_before_the_question(self, settings=None):
        """Leave hooks and a receipt in place with no recorded answer, as 0.6.4 did."""
        self.integration.root.mkdir()
        if settings is not None:
            path = self.home / '.claude/settings.json'
            path.parent.mkdir()
            path.write_text(settings)
        self.choose(claude=True, codex=True)
        self.integration.execute('start')
        self.integration.choices.unlink()
        self.assertEqual(self.hooked(), {'claude', 'codex'})
        (self.integration.root / 'manifest.json').write_text('{"version":"updated"}')

    def test_update_removes_hooks_added_before_the_question_and_asks(self):
        original = '{\n    "model": "custom"\n}\n'
        self.install_from_before_the_question(original)
        self.integration.execute('start')
        self.assertEqual(self.hooked(), set())
        self.assertEqual((self.home / '.claude/settings.json').read_text(), original)
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertFalse(self.integration.choices.exists())
        self.assertEqual(shlex.split(self.launched[0][1])[-3:], ['ask', 'claude', 'codex'])
        with patch('builtins.print') as output:
            self.integration.agent_hooks('status', [])
        self.assertEqual(output.call_args_list[0].args[0], 'Claude Code: off (not asked yet)')

    def test_update_keeps_other_hooks_in_the_same_agent_settings(self):
        self.install_from_before_the_question()
        path = self.home / '.claude/settings.json'
        config = json.loads(path.read_text())
        mine = {'hooks': [{'type': 'command', 'command': 'my-own-hook'}]}
        config['hooks']['SessionStart'].append(mine)
        path.write_text(json.dumps(config))
        self.integration.execute('start')
        self.assertEqual(json.loads(path.read_text()), {'hooks': {'SessionStart': [mine]}})

    def test_update_removes_our_commands_however_their_entries_were_edited(self):
        self.install_from_before_the_question()
        path = self.home / '.claude/settings.json'
        config = json.loads(path.read_text())
        ours = config['hooks']['UserPromptSubmit'][0]['hooks'][0]
        mine = {'type': 'command', 'command': 'my-own-hook'}
        config['hooks']['SessionStart'][0]['hooks'] = [{**ours, 'timeout': 30, 'async': True}, mine]
        config['hooks']['UserPromptSubmit'][0]['matcher'] = 'added later'
        config['hooks']['Stop'] = [{'hooks': [{'command': ours['command']}]}]
        path.write_text(json.dumps(config))
        self.integration.execute('start')
        self.assertEqual(json.loads(path.read_text()), {'hooks': {'SessionStart': [{'hooks': [mine]}]}})
        self.assertNotIn(ours['command'], path.read_text())
        self.assertEqual(self.hooked(), set())
        self.assertEqual(shlex.split(self.launched[0][1])[-3:], ['ask', 'claude', 'codex'])

    def test_receipt_is_kept_while_our_command_runs_inside_a_longer_one(self):
        self.install_from_before_the_question()
        path = self.home / '.claude/settings.json'
        config = json.loads(path.read_text())
        ours = config['hooks']['SessionStart'][0]['hooks'][0]
        longer = {**ours, 'command': ours['command'] + ' && my-own-hook'}
        config['hooks']['SessionStart'][0]['hooks'] = [longer]
        path.write_text(json.dumps(config))
        with patch('sys.stderr') as stderr:
            self.integration.execute('start')
        self.assertIn('still runs the Claude Code session hook',
                      ''.join(call.args[0] for call in stderr.write.call_args_list))
        # Only the command that could not be told apart from the user's own stays, on record.
        self.assertEqual(json.loads(path.read_text()), {'hooks': {'SessionStart': [{'hooks': [longer]}]}})
        self.assertEqual(self.hooked(), {'claude'})
        self.assertEqual(shlex.split(self.launched[0][1])[-3:], ['ask', 'claude', 'codex'])
        # Once the user takes it out, the next update forgets the file.
        path.write_text('{"model": "custom"}')
        (self.integration.root / 'manifest.json').write_text('{"version":"later"}')
        self.integration.execute('start')
        self.assertEqual(self.hooked(), set())
        self.assertEqual(path.read_text(), '{"model": "custom"}')

    def test_update_survives_agent_settings_with_no_usable_hooks(self):
        self.install_from_before_the_question()
        path = self.home / '.claude/settings.json'
        for text in ('{"hooks": {"SessionStart": "broken"}}', '{"hooks": []}', '{"model": "custom"}'):
            path.write_text(text)
            receipt = self.integration.receipt.read_text()
            self.integration.execute('start')
            self.assertEqual(json.loads(path.read_text()), json.loads(text))
            self.assertEqual(self.hooked(), set())
            self.integration.receipt.write_text(receipt)
            (self.integration.root / 'manifest.json').write_text(text)

    def test_uninstall_removes_our_commands_from_an_edited_group(self):
        self.choose(claude=True)
        self.integration.install()
        path = self.home / '.claude/settings.json'
        config = json.loads(path.read_text())
        config['hooks']['SessionStart'][0]['matcher'] = 'added later'
        config['hooks']['SessionStart'][0]['hooks'].append({'type': 'command', 'command': 'mine'})
        path.write_text(json.dumps(config))
        self.integration.uninstall()
        self.assertEqual(json.loads(path.read_text()), {'hooks': {'SessionStart': [
            {'matcher': 'added later', 'hooks': [{'type': 'command', 'command': 'mine'}]}]}})

    def test_hooks_come_back_after_a_yes_following_an_update(self):
        self.install_from_before_the_question()
        self.integration.execute('start')
        self.assertEqual(self.answer(0), 0)
        self.assertEqual(self.hooked(), {'claude', 'codex'})
        self.assertEqual(self.integration.agent_choices(), {'claude': True, 'codex': True})

    def test_newly_installed_agent_is_asked_about_instead_of_hooked(self):
        self.integration.root.mkdir()
        self.choose(claude=True)
        with patch.object(setup.shutil, 'which', side_effect=lambda command:
                          None if command == 'codex' else '/usr/bin/python3'):
            self.integration.execute('start')
        self.assertEqual(self.launched, [])
        self.integration.execute('start')
        self.assertEqual(self.hooked(), {'claude'})
        self.assertFalse((self.home / '.codex/hooks.json').exists())
        self.assertEqual(shlex.split(self.launched[0][1])[-3:], ['agent-hooks', 'ask', 'codex'])

    def test_enable_before_setup_is_applied_by_the_first_install(self):
        with patch('builtins.print'):
            self.integration.agent_hooks('enable', ['claude'])
        self.assertFalse((self.home / '.claude/settings.json').exists())
        self.integration.install()
        self.assertEqual(self.hooked(), {'claude'})

    def test_enable_names_agents_when_none_is_installed(self):
        with patch.object(setup.shutil, 'which', side_effect=lambda command:
                          None if command in setup.AGENTS else '/usr/bin/python3'):
            with self.assertRaisesRegex(RuntimeError, 'Neither Claude Code nor Codex'):
                self.integration.agent_hooks('enable', [])
        self.assertFalse(self.integration.choices.exists())

    def test_failed_enable_keeps_the_previous_answer(self):
        self.integration.install()
        self.choose(claude=False)
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir()
        settings.write_text('["not an object"]')
        with self.assertRaisesRegex(RuntimeError, 'Invalid hooks object'):
            self.integration.agent_hooks('enable', ['claude'])
        self.assertEqual(self.integration.agent_choices(), {'claude': False})

    def test_agent_hooks_command_line(self):
        environment = {**os.environ, 'PATH': '/usr/bin:/bin'}
        result = REAL_RUN([sys.executable, '-B', str(ROOT / 'lib/setup.py'), 'agent-hooks', 'status'],
                          env=environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'Claude Code: off (not asked yet)\nCodex: off (not asked yet)\n')
        for wrong in (['agent-hooks'], ['agent-hooks', 'enable', 'cursor'], ['start', 'claude']):
            result = REAL_RUN([sys.executable, '-B', str(ROOT / 'lib/setup.py'), *wrong],
                              env=environment, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2, wrong)
        result = REAL_RUN([sys.executable, '-B', str(ROOT / 'lib/setup.py'), 'agent-hooks', 'enable', 'codex'],
                          env=environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Codex: on, hooks are added when Desktop Restore finishes setup', result.stdout)
        self.assertFalse((self.home / '.codex/hooks.json').exists())

    def test_shell_start_does_not_recreate_a_removed_plugin(self):
        self.integration.execute('start')
        self.assertFalse(self.integration.state.exists())
        self.assertEqual(self.commands, [])

    def test_auto_setup_conflict_preserves_user_configuration(self):
        self.integration.root.mkdir()
        self.integration.menu.write_text('{"system.reboot":{"action":"my-own-reboot"}}')
        with self.assertRaisesRegex(RuntimeError, 'already customized'):
            self.integration.execute('start')
        self.assertFalse(self.integration.receipt.exists())
        self.assertEqual(self.integration.bindings.read_text(), '-- My keybindings\n')

    def test_concurrent_shell_startups_install_only_once(self):
        fakebin = self.home / 'fakebin'
        fakebin.mkdir()
        log = self.home / 'commands.log'
        for command in ('hyprctl', 'systemctl', 'uwsm-app', 'gio', 'timeout', 'busctl',
                        'claude', 'codex', setup.PROMPT_LAUNCHER):
            path = fakebin / command
            text = f'#!/bin/sh\nprintf "%s\\n" "{command} $*" >> {shlex.quote(str(log))}\n'
            if command == 'hyprctl':
                text += 'if [ "$1" = "-j" ]; then /usr/bin/sleep 0.1; printf "[]\\n"; fi\n'
            path.write_text(text + 'exit 0\n')
            path.chmod(0o700)
        # Never reach a real terminal launcher or agent, even outside CI.
        env = {**os.environ, 'PATH': str(fakebin) + ':/usr/bin:/bin', 'WAYLAND_DISPLAY': 'wayland-test'}
        workers = [subprocess.Popen([sys.executable, '-B', str(ROOT / 'lib/setup.py'), 'start'],
                                   env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for _ in range(2)]
        try:
            for worker in workers:
                _, stderr = worker.communicate(timeout=15)
                self.assertEqual(worker.returncode, 0, stderr)
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.communicate()
        commands = log.read_text().splitlines()
        self.assertEqual(commands.count('hyprctl -j binds'), 1)
        self.assertFalse(any('restart' in command for command in commands))
        questions = [command for command in commands if command.startswith(setup.PROMPT_LAUNCHER)]
        self.assertEqual(len(questions), 1)
        self.assertTrue(questions[0].endswith('agent-hooks ask claude codex'))
        self.assertFalse((self.home / '.claude/settings.json').exists())
        self.assertEqual(self.integration.menu.read_text().count(setup.BEGIN), 1)

    def test_agent_hooks_keep_user_settings_across_update_and_uninstall(self):
        self.choose(claude=True, codex=True)
        path = self.home / '.claude/settings.json'
        path.parent.mkdir()
        original = {'model': 'custom', 'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'my-hook'}]}]}}
        path.write_text(json.dumps(original))
        self.integration.install()
        current = json.loads(path.read_text())
        self.assertEqual(len(current['hooks']['SessionStart']), 2)
        current['theme'] = 'user-change-after-install'
        path.write_text(json.dumps(current))
        self.integration.install()
        self.assertEqual(len(json.loads(path.read_text())['hooks']['SessionStart']), 2)
        self.integration.uninstall()
        self.assertEqual(json.loads(path.read_text()), {**original, 'theme': 'user-change-after-install'})
        self.assertFalse((self.home / '.codex/hooks.json').exists())

    def test_custom_power_actions_are_not_overwritten(self):
        self.integration.menu.write_text('{"system.reboot":{"action":"my-own-reboot"}}')
        with self.assertRaisesRegex(RuntimeError, 'already customized'):
            self.integration.install()
        self.assertEqual(self.integration.bindings.read_text(), '-- My keybindings\n')
        self.assertFalse(self.integration.receipt.exists())

    def test_existing_shortcut_is_not_overridden(self):
        with patch.object(setup, 'run', return_value=json.dumps([{'modmask': 65, 'key': 'R'}])):
            with self.assertRaisesRegex(RuntimeError, 'already bound'):
                self.integration.install()

    def test_failed_hyprland_validation_rolls_back_all_files(self):
        def run(args):
            if args == ['hyprctl', '-j', 'binds']:
                return '[]'
            if args == ['hyprctl', 'configerrors']:
                return 'Invalid configuration'
            return ''
        with patch.object(setup, 'run', side_effect=run):
            with self.assertRaisesRegex(RuntimeError, 'Invalid configuration'):
                self.integration.install()
        self.assertEqual(self.integration.menu.read_text(), self.original_menu)
        self.assertEqual(self.integration.bindings.read_text(), '-- My keybindings\n')
        self.assertFalse((self.home / '.local/bin/desktop-restore').exists())
        self.assertFalse(self.integration.receipt.exists())
        self.assertEqual(list(self.home.rglob('*.bak.desktop-restore-*')), [])

    def test_jsonc_handles_urls_escaped_quotes_comments_and_trailing_commas(self):
        text = r'''{
            /* a comment */ "url": "https://example.com/a//b",
            "quoted": "say \"hello\"", // another comment
            "literal": ",}",
        }'''
        self.assertEqual(setup.parse_jsonc(text)['literal'], ',}')
        for source in ('{}', '{"x":1,}', '{"x":1}', text):
            after, block = setup.menu_block(source, Path('/a path/power-action'))
            self.assertIn('system.shutdown', setup.parse_jsonc(after))
            self.assertEqual(after.replace(block, ''), source)

    def test_systemd_paths_escape_specifiers_and_environment_expansion(self):
        quoted = setup.systemd_arg('/a path/50%/$something/file')
        self.assertEqual(quoted, '"/a path/50%%/$$something/file"')

    def test_edited_managed_content_is_retained_on_uninstall(self):
        self.integration.install()
        launcher = self.home / '.local/bin/desktop-restore'
        launcher.write_text('#!/bin/sh\necho custom\n')
        with self.assertRaisesRegex(RuntimeError, 'Managed content was edited'):
            self.integration.uninstall()
        self.assertIn('custom', launcher.read_text())
        self.assertTrue(self.integration.receipt.exists())

    def test_plugin_folder_removal_cleans_up_using_surviving_helper(self):
        self.integration.root.mkdir()
        self.integration.install()
        saved = self.integration.state / 'restore.json'
        saved.write_text('{"windows": ["delete this checkpoint"]}')
        helper = self.integration.state / 'cleanup.py'
        fakebin = self.home / 'fakebin'
        fakebin.mkdir()
        for command in ('hyprctl', 'systemctl'):
            path = fakebin / command
            path.write_text('#!/bin/sh\nexit 0\n')
            path.chmod(0o700)
        # The remover and its source folder are gone before the monitor starts.
        # Only the installed cleanup copy and receipt remain available.
        shutil.rmtree(self.integration.root)
        result = REAL_RUN([sys.executable, '-B', str(helper), 'watch-removal'],
                          env={**os.environ, 'PATH': str(fakebin) + ':' + os.environ['PATH']},
                          capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(helper.exists())
        self.assertFalse(self.integration.receipt.exists())
        self.assertFalse((self.home / '.config/systemd/user' / setup.UNIT).exists())
        self.assertFalse((self.home / '.config/systemd/user' / setup.LIFECYCLE_UNIT).exists())
        self.assertFalse((self.home / '.local/bin/desktop-restore').exists())
        self.assertFalse((self.home / '.config/omarchy/hooks/post-boot.d/desktop-restore').exists())
        self.assertEqual(self.integration.menu.read_text(), self.original_menu)
        self.assertEqual(self.integration.bindings.read_text(), '-- My keybindings\n')
        self.assertFalse(self.integration.state.exists())
        self.assertEqual(list(self.home.rglob('*.bak.desktop-restore-*')), [])
        self.integration.execute('start')
        self.assertFalse(self.integration.state.exists())

    def test_uninstall_removes_all_private_data_and_legacy_backups(self):
        self.integration.execute('install')
        for name in ('latest.json', 'restore.json', 'shutdown.json', 'sessions-cache.json',
                     'sessions-v1-test.json', 'last-result.json', 'instance.json',
                     'restored-windows.json', 'setup.lock', 'watch.lock', 'restore.lock', 'state.lock'):
            (self.integration.state / name).write_text('private data')
        agents = self.integration.state / 'agents'
        agents.mkdir()
        (agents / 'claude-123.json').write_text('session identity')
        backups = self.integration.state.with_name('desktop-restore-backups')
        backups.mkdir()
        (backups / 'old-migration.tar.gz').write_bytes(b'backup')
        legacy = self.integration.bindings.with_name('bindings.lua.bak.desktop-restore-20260918')
        legacy.write_text('old installer backup')
        unrelated = legacy.with_name('bindings.lua.bak.personal')
        unrelated.write_text('personal backup')
        other_state = self.integration.state.parent / 'other-app.json'
        other_state.write_text('other app')
        self.integration.execute('uninstall')
        self.assertFalse(self.integration.state.exists())
        self.assertFalse(backups.exists())
        self.assertFalse(legacy.exists())
        self.assertEqual(list(self.home.rglob('*.bak.desktop-restore-*')), [])
        self.assertEqual(unrelated.read_text(), 'personal backup')
        self.assertEqual(other_state.read_text(), 'other app')
        self.integration.execute('uninstall')  # Repeated cleanup leaves no lock file.
        self.assertFalse(self.integration.state.exists())

    def test_data_cleanup_does_not_follow_symlinks(self):
        self.integration.execute('install')
        external = self.home / 'external'
        external.mkdir()
        sentinel = external / 'keep.json'
        sentinel.write_text('unrelated data')
        (self.integration.state / 'linked').symlink_to(external, target_is_directory=True)
        backups = self.integration.state.with_name('desktop-restore-backups')
        backups.symlink_to(external, target_is_directory=True)
        self.integration.execute('uninstall')
        self.assertFalse(self.integration.state.exists())
        self.assertFalse(backups.is_symlink())
        self.assertEqual(sentinel.read_text(), 'unrelated data')

    def test_cleanup_without_receipt_removes_leftover_saved_data(self):
        self.integration.state.mkdir(parents=True)
        (self.integration.state / 'restore.json').write_text('old checkpoint')
        self.integration.execute('uninstall')
        self.assertFalse(self.integration.state.exists())

    def test_uninstall_conflict_keeps_data_for_retry(self):
        self.integration.execute('install')
        saved = self.integration.state / 'restore.json'
        saved.write_text('checkpoint')
        launcher = self.home / '.local/bin/desktop-restore'
        launcher.write_text('#!/bin/sh\necho edited\n')
        with self.assertRaisesRegex(RuntimeError, 'Managed content was edited'):
            self.integration.execute('uninstall')
        self.assertEqual(saved.read_text(), 'checkpoint')
        self.assertTrue(self.integration.receipt.exists())

    def test_failed_uninstall_validation_restores_integration_for_retry(self):
        self.integration.execute('install')
        saved = self.integration.state / 'restore.json'
        saved.write_text('checkpoint')
        before = self.integration.receipt.read_bytes()
        with patch.object(setup, 'run', side_effect=lambda args:
                          'Invalid configuration' if args == ['hyprctl', 'configerrors'] else ''):
            with self.assertRaisesRegex(RuntimeError, 'Invalid configuration'):
                self.integration.execute('uninstall')
        self.assertEqual(saved.read_text(), 'checkpoint')
        self.assertEqual(self.integration.receipt.read_bytes(), before)
        self.assertTrue((self.integration.state / 'cleanup.py').exists())
        self.integration.execute('uninstall')
        self.assertFalse(self.integration.state.exists())

    def test_monitor_ignores_shell_disable_and_brief_folder_replacement(self):
        self.integration.root.mkdir()
        self.integration.install()
        calls = 0

        def step(_):
            nonlocal calls
            calls += 1
            if calls == 1:
                self.integration.root.rmdir()
            elif calls == 2:
                self.integration.root.mkdir()
            elif calls == 3:
                raise InterruptedError('end test')

        with patch.object(setup.time, 'sleep', side_effect=step), patch.object(self.integration, 'uninstall') as uninstall:
            with self.assertRaises(InterruptedError):
                self.integration.watch_removal()
        uninstall.assert_not_called()
        self.assertTrue(self.integration.receipt.exists())

    def test_existing_installation_gets_lifecycle_upgrade_without_rewriting_bindings(self):
        self.integration.install()
        receipt = json.loads(self.integration.receipt.read_text())
        for path, _, _ in self.integration.lifecycle_files():
            if path.name != 'desktop-restore':
                path.unlink()
                receipt['files'] = [entry for entry in receipt['files'] if entry['path'] != str(path)]
        self.integration.receipt.write_text(json.dumps(receipt))
        bindings = self.integration.bindings.read_text() + '-- new user setting\n'
        self.integration.bindings.write_text(bindings)
        self.integration.install()
        self.assertEqual(self.integration.bindings.read_text(), bindings)
        self.assertTrue((self.integration.state / 'cleanup.py').exists())
        self.assertTrue((self.home / '.config/systemd/user' / setup.LIFECYCLE_UNIT).exists())
        self.integration.uninstall()
        self.assertIn('new user setting', self.integration.bindings.read_text())


if __name__ == '__main__':
    unittest.main()
