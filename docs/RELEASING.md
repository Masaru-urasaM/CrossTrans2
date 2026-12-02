# Releasing CrossTrans 2

The steps that turn the commits on `main` into a release that installed copies update to. Each command runs
from the repository root in PowerShell, with the GitHub CLI (`gh`) signed in to an account that can publish
releases of `Masaru-urasaM/CrossTrans2`.

## How installed copies find a release

Read this first: every step below exists to satisfy it (`src/utils/updates.py`, `src/core/update_ui_manager.py`).

- The app asks GitHub for `releases/latest` 3 seconds after it starts, then every 24 hours while it runs
  (**Settings > About > Check for updates** checks at once). No token is needed: the repository is public.
- It offers the release when the tag without its `v` (`v2.0.2` -> `2.0.2`) is a newer version than its own
  `VERSION`.
- It downloads the asset named exactly `CrossTrans2Setup_v<version>.exe`, checks its SHA-256 against the
  digest GitHub computes for every uploaded asset (or a `SHA256: <hex>` line in the notes), and refuses to
  install without a match. The user is asked first (Update / Later / Skip); the installer then runs silently
  after the Windows UAC prompt.
- A copy started from the portable `CrossTrans2.exe` updates by running that installer, so afterwards the
  installed copy is the one that is current.

A release is therefore invisible to the app when:

| Mistake | What the user sees |
| --- | --- |
| The release is a **Draft** or marked **Pre-release** (`releases/latest` skips both) | Nothing: "up to date" |
| The installer asset has another name | "No CrossTrans 2 installer found in the release" |
| The tag is not newer than the installed version, or is not `vX.Y.Z` | Nothing, or "Version parsing error" |
| An asset of a published release is replaced | Downloads in progress fail the checksum; never re-upload, publish a new version |

## Steps

### 1. Change the version

```powershell
python tools/bump_version.py 2.0.2 --dry-run   # shows the 9 files it will change
python tools/bump_version.py 2.0.2
```

It changes `src/constants.py`, `installer/CrossTrans2.iss`, `installer/version_info.txt`,
`tools/build_installer.ps1`, `.github/workflows/installer.yml`, `README.md`, `docs/USER_GUIDE.md`,
`docs/USER_GUIDE_VI.md`, and turns `## [Unreleased]` in `CHANGELOG.md` into `## [2.0.2] - <today>`. It changes
nothing when a version mention is missing or doubled; fix the file or the table in the tool. Then read the
new CHANGELOG section: it becomes the release notes and is written for users.

### 2. Test and push

```powershell
python -m ruff check src tools tests
python -m pytest tests/test_v2_installer_updates.py tests/test_bump_version.py -q
git commit -am "Release CrossTrans 2.0.2: <what changed for users>"
git push origin main
gh run list --workflow tests.yml --branch main --limit 1   # wait for "completed success"
```

The full suite takes about 25 minutes on CI. Do not continue on a red run.

### 3. Build the candidate

```powershell
gh workflow run installer.yml --ref main
gh run list --workflow installer.yml --limit 1             # wait for "completed success"
gh release list --limit 3                                  # shows the draft candidate-2.0.2-<sha8>
```

The `installer acceptance` workflow builds the EXE and the installer, installs, upgrades and uninstalls on a
clean runner, and attaches `CrossTrans2.exe`, `CrossTrans2Setup_v2.0.2.exe`, `SHA256SUMS.txt` and
`installer-validation.zip` to a **private draft** release named `candidate-2.0.2-<first 8 characters of the
commit>`. Drafts are visible only to the repository's collaborators.

### 4. Try the candidate

```powershell
gh release download candidate-2.0.2-<sha8> --dir dist-candidate
Get-FileHash dist-candidate\CrossTrans2Setup_v2.0.2.exe -Algorithm SHA256   # compare with SHA256SUMS.txt
dist-candidate\CrossTrans2.exe --self-check logs\self-check.json             # exit code 0, "errors": []
```

Install it over the current version and use it for a while: the features of this release, a translation,
the Settings window. When the release changes language packs, also install one (Chinese installs in
seconds) from a PowerShell window whose `PATH` hides every Python (keep `C:\Windows\System32`; drop
`C:\Windows`, where `py.exe` lives, the Python folders and `%LOCALAPPDATA%\Microsoft\WindowsApps`) and with
`APPDATA` / `LOCALAPPDATA` pointing at a scratch folder: the log must show `runtime.ready`.

### 5. Publish

Write the notes in `release-notes.md` (not committed): the CHANGELOG section, then the downloads block with
the two SHA-256 values from `SHA256SUMS.txt`:

```markdown
### Downloads & Verification
- **Windows Installer (recommended):** `CrossTrans2Setup_v2.0.2.exe`
  - SHA256: <installer sha256>
- **Portable Executable:** `CrossTrans2.exe`
  - Portable SHA-256: `<portable sha256>`
- **Checksums:** `SHA256SUMS.txt`
```

```powershell
# The commit the candidate was built from, not HEAD: a docs commit may have landed since
$sha = gh release view candidate-2.0.2-<sha8> --json targetCommitish --jq .targetCommitish
gh release create v2.0.2 dist-candidate\CrossTrans2Setup_v2.0.2.exe dist-candidate\CrossTrans2.exe `
    dist-candidate\SHA256SUMS.txt --target $sha --title "CrossTrans 2.0.2" --notes-file release-notes.md --latest
```

No `--draft`, no `--prerelease`. The candidate's `installer-validation.zip` is evidence, not a download.

### 6. Check what installed copies will see

```powershell
gh api repos/Masaru-urasaM/CrossTrans2/releases/latest --jq '.tag_name, .draft, .prerelease, (.assets[] | .name + "  " + .digest)'
```

Expect `v2.0.2`, `false`, `false` and `CrossTrans2Setup_v2.0.2.exe  sha256:<the installer's SHA-256>`. On a PC
with the previous version, **Settings > About > Check for updates** offers 2.0.2.

### 7. Clean up

```powershell
gh release delete candidate-2.0.2-<sha8> --yes --cleanup-tag
Remove-Item -Recurse dist-candidate, release-notes.md
```

Keep the previous releases: their assets are the downloads that older links point to.

## Building locally

`tools/build_release.ps1 -Compiler <path to ISCC.exe of Inno Setup 7.1>` builds and checks the EXE and the
installer on this PC (icons, furigana and UI bundle checks, `--self-check`, `--audio-self-check`). It is for
trying a build; publish the CI candidate, which was also installed and upgraded on a clean runner.
