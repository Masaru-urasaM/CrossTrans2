"""
Tests for tools/bump_version.py: one command moves the release version in every file that names it, so the
installed app's update check (tag `vX.Y.Z`, asset `CrossTrans2Setup_vX.Y.Z.exe`) keeps finding releases.
Every test works on a copy of the repository's files in tmp_path.
"""
import re
import shutil
from pathlib import Path

import pytest

from tools import bump_version as bump

REPO = Path(__file__).resolve().parents[1]
CURRENT = bump.current_version(REPO)
MAJOR, MINOR, PATCH = bump.parse(CURRENT)
NEXT = f'{MAJOR}.{MINOR}.{PATCH + 1}'
FILES = sorted({spot.path for spot in bump.SPOTS} | {bump.CHANGELOG})


@pytest.fixture
def root(tmp_path):
    """A copy of every file the tool reads, with an `## [Unreleased]` section like before a release."""
    for name in FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, target)
    changelog = tmp_path / bump.CHANGELOG
    text = bump.read(changelog)
    if bump.UNRELEASED not in text:
        text = re.sub(r'^## \[', f'{bump.UNRELEASED}\n\n- A change.\n\n## [', text, count=1, flags=re.MULTILINE)
        bump.write(changelog, text)
    return tmp_path


def snapshot(root):
    return {name: (root / name).read_bytes() for name in FILES}


def run(root, *args):
    return bump.main([*args, '--root', str(root), '--today', '2026-12-24'])


def assert_consistent(root, version):
    """The checks of test_release_version_is_consistent_across_app_installer_and_workflow, on `root`."""
    major, minor, patch = bump.parse(version)
    assert bump.current_version(root) == version
    iss = bump.read(root / 'installer' / 'CrossTrans2.iss')
    ver_info = bump.read(root / 'installer' / 'version_info.txt')
    build_ps1 = bump.read(root / 'tools' / 'build_installer.ps1')
    workflow = bump.read(root / '.github' / 'workflows' / 'installer.yml')
    assert f'#define AppVersion "{version}"' in iss
    assert f'filevers=({major}, {minor}, {patch}, 0), prodvers=({major}, {minor}, {patch}, 0)' in ver_info
    assert f"StringStruct('FileVersion', '{version}.0')" in ver_info
    assert f"StringStruct('ProductVersion', '{version}')" in ver_info
    assert f'$AppVersion = "{version}"' in build_ps1
    assert f'CrossTrans2Setup_v{version}.exe' in workflow
    assert f"'candidate-{version}-'" in workflow


class TestBump:
    def test_the_repository_matches_the_table(self, root, capsys):
        assert run(root, NEXT, '--dry-run') == 0, capsys.readouterr().err

    def test_a_bump_keeps_every_build_file_in_step(self, root):
        assert run(root, NEXT) == 0
        assert_consistent(root, NEXT)
        workflow = bump.read(root / '.github' / 'workflows' / 'installer.yml')
        assert f"'CrossTrans {NEXT} review '" in workflow and CURRENT not in workflow

    def test_the_download_instructions_name_the_new_installer(self, root):
        run(root, NEXT)
        readme = bump.read(root / 'README.md')
        assert f'Windows%20Installer%20v{NEXT}-' in readme
        for name in ('README.md', 'docs/USER_GUIDE.md', 'docs/USER_GUIDE_VI.md'):
            text = bump.read(root / name)
            assert f'CrossTrans2Setup_v{NEXT}.exe' in text
            assert f'CrossTrans2Setup_v{CURRENT}.exe' not in text

    def test_unreleased_notes_become_the_release_notes(self, root):
        run(root, NEXT)
        changelog = bump.read(root / bump.CHANGELOG)
        assert f'## [{NEXT}] - 2026-12-24' in changelog and bump.UNRELEASED not in changelog

    def test_line_endings_are_kept(self, root):
        path = root / 'installer' / 'CrossTrans2.iss'
        bump.write(path, bump.read(path).replace('\r\n', '\n').replace('\n', '\r\n'))
        run(root, NEXT)
        text = path.read_bytes()
        assert f'#define AppVersion "{NEXT}"'.encode() in text
        assert b'\r\n' in text and text.count(b'\n') == text.count(b'\r\n')

    def test_a_dry_run_writes_nothing(self, root):
        before = snapshot(root)
        assert run(root, NEXT, '--dry-run') == 0
        assert snapshot(root) == before

    @pytest.mark.parametrize('version', [CURRENT, f'{MAJOR}.{MINOR}.{max(PATCH - 1, 0)}', '2.1', 'v2.0.9', '2.0.x'])
    def test_a_version_that_is_not_newer_or_malformed_is_refused(self, root, version, capsys):
        before = snapshot(root)
        assert run(root, version) == 2
        assert 'error:' in capsys.readouterr().err
        assert snapshot(root) == before

    def test_a_missing_mention_changes_nothing(self, root, capsys):
        guide = root / 'docs' / 'USER_GUIDE.md'
        bump.write(guide, bump.read(guide).replace(f'CrossTrans2Setup_v{CURRENT}.exe', 'the installer', 1))
        before = snapshot(root)
        assert run(root, NEXT) == 1
        assert 'docs/USER_GUIDE.md: expected 3' in capsys.readouterr().err
        assert snapshot(root) == before

    def test_release_notes_are_required(self, root, capsys):
        changelog = root / bump.CHANGELOG
        bump.write(changelog, bump.read(changelog).replace(bump.UNRELEASED, '## Notes'))
        assert run(root, NEXT) == 1
        assert 'Unreleased' in capsys.readouterr().err
