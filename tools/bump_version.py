"""Change the release version everywhere it is written, in one step (docs/RELEASING.md, step 1).

    python tools/bump_version.py 2.0.2            # change the files
    python tools/bump_version.py 2.0.2 --dry-run  # only show what would change

The installed app finds an update by comparing `VERSION` with the tag of the latest GitHub release and then
downloads the asset `CrossTrans2Setup_v<version>.exe` (`src/utils/updates.py`), so the app, the installer,
the workflow that builds it and the download instructions must all name the same version.
`tests/test_v2_installer_updates.py` checks the build files agree; this tool changes all of them.

Each place is a literal pattern with the number of times it must occur. When any count differs nothing is
written, so a renamed or a new mention is noticed instead of being left behind; update SPOTS to match.
`## [Unreleased]` in CHANGELOG.md becomes `## [<version>] - <today>`.
"""
import argparse
import datetime
import re
import sys
from pathlib import Path
from typing import List, NamedTuple, Tuple

REPO = Path(__file__).resolve().parents[1]
VERSION_FILE = 'src/constants.py'
VERSION_LINE = re.compile(r'^VERSION = "(\d+\.\d+\.\d+)"\r?$', re.MULTILINE)
CHANGELOG = 'CHANGELOG.md'
UNRELEASED = '## [Unreleased]'


class Spot(NamedTuple):
    path: str
    pattern: str        # {v} = "2.0.1", {t} = "2, 0, 1"
    count: int


SPOTS = [
    Spot('src/constants.py', 'VERSION = "{v}"', 1),
    Spot('installer/CrossTrans2.iss', '#define AppVersion "{v}"', 1),
    Spot('installer/version_info.txt', 'filevers=({t}, 0), prodvers=({t}, 0)', 1),
    Spot('installer/version_info.txt', "StringStruct('FileVersion', '{v}.0')", 1),
    Spot('installer/version_info.txt', "StringStruct('ProductVersion', '{v}')", 1),
    Spot('tools/build_installer.ps1', '$AppVersion = "{v}"', 1),
    Spot('.github/workflows/installer.yml', 'CrossTrans2Setup_v{v}.exe', 3),
    Spot('.github/workflows/installer.yml', "'candidate-{v}-'", 1),
    Spot('.github/workflows/installer.yml', "'CrossTrans {v} review '", 1),
    Spot('README.md', 'Windows%20Installer%20v{v}-', 1),
    Spot('README.md', 'CrossTrans2Setup_v{v}.exe', 1),
    Spot('docs/USER_GUIDE.md', 'CrossTrans2Setup_v{v}.exe', 3),
    Spot('docs/USER_GUIDE_VI.md', 'CrossTrans2Setup_v{v}.exe', 3),
]


def read(path: Path) -> str:
    with open(path, encoding='utf-8', newline='') as file:      # keep each file's line endings
        return file.read()


def write(path: Path, text: str) -> None:
    with open(path, 'w', encoding='utf-8', newline='') as file:
        file.write(text)


def parse(version: str) -> Tuple[int, int, int]:
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError(f'{version!r} is not a version like 2.0.2')
    major, minor, patch = (int(part) for part in version.split('.'))
    return major, minor, patch


def render(pattern: str, version: str) -> str:
    return pattern.format(v=version, t=', '.join(str(part) for part in parse(version)))


def current_version(root: Path) -> str:
    match = VERSION_LINE.search(read(root / VERSION_FILE))
    if not match:
        raise ValueError(f'no VERSION = "x.y.z" line in {VERSION_FILE}')
    return match.group(1)


def plan(root: Path, old: str, new: str, today: str) -> Tuple[dict, List[str]]:
    """({path: new text}, problems) for moving every spot from `old` to `new`; nothing is written."""
    texts, problems = {}, []
    for spot in SPOTS:
        text = texts.get(spot.path)
        if text is None:
            text = read(root / spot.path)
        before, after = render(spot.pattern, old), render(spot.pattern, new)
        found = text.count(before)
        if found != spot.count:
            problems.append(f'{spot.path}: expected {spot.count} x {before!r}, found {found}')
            continue
        texts[spot.path] = text.replace(before, after)
    changelog = read(root / CHANGELOG)
    if changelog.count(UNRELEASED) == 1:
        texts[CHANGELOG] = changelog.replace(UNRELEASED, f'## [{new}] - {today}')
    elif f'## [{new}]' not in changelog:
        problems.append(f'{CHANGELOG}: no "{UNRELEASED}" section to turn into the {new} release notes')
    return texts, problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('version', help='the new version, e.g. 2.0.2')
    parser.add_argument('--dry-run', action='store_true', help='show the changes without writing them')
    parser.add_argument('--root', type=Path, default=REPO, help=argparse.SUPPRESS)
    parser.add_argument('--today', default=datetime.date.today().isoformat(), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        old = current_version(args.root)
        if parse(args.version) <= parse(old):
            raise ValueError(f'{args.version} is not newer than the current {old}; '
                             'the app only offers a release whose tag is newer than itself')
    except ValueError as error:
        print(f'error: {error}', file=sys.stderr)
        return 2

    texts, problems = plan(args.root, old, args.version, args.today)
    if problems:
        print(f'Nothing was changed. These places do not match {old}:', file=sys.stderr)
        for problem in problems:
            print(f'  {problem}', file=sys.stderr)
        print('Fix them, or update SPOTS in tools/bump_version.py.', file=sys.stderr)
        return 1

    verb = 'Would change' if args.dry_run else 'Changed'
    for path, text in texts.items():
        if not args.dry_run:
            write(args.root / path, text)
        print(f'{verb} {path}')
    print(f'{old} -> {args.version}. Next: docs/RELEASING.md, step 2.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
