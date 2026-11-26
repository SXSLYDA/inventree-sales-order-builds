# build-and-bump.ps1 - release the Sales Order Builds plugin
#
#   .\build-and-bump.ps1                  # 0.1.0 -> 0.1.1 (patch)
#   .\build-and-bump.ps1 -Bump minor      # 0.1.0 -> 0.2.0
#   .\build-and-bump.ps1 -Bump major      # 0.1.0 -> 1.0.0
#   .\build-and-bump.ps1 -Version 0.2.0   # set an exact version
#   .\build-and-bump.ps1 -SkipTests       # only if you really must
#   .\build-and-bump.ps1 -Yes             # don't ask (e.g. empty changelog)
#
# What it does, in order (it stops at the first problem, before changing anything
# you'd have to undo):
#   1. Checks: git is available, the new tag doesn't already exist here or on GitHub.
#   2. Build: builds the package and runs PyPI's metadata check (twine check).
#   3. Tests: ruff lint and format check. The InvenTree test suite needs an InvenTree
#      checkout, so it runs in CI on GitHub. Needs your venv: pip install -e .[dev]
#   4. Bumps inventree_sales_order_builds/version.py (the only place the version lives) and turns
#      "## Unreleased" in CHANGELOG.md into "## X.Y.Z - date".
#   5. Commits ALL current changes as "Release vX.Y.Z" and tags vX.Y.Z.
# It does NOT push. Push the commit AND the tag (PyCharm: tick "Push tags").
# CI then runs every test on the tag, publishes it to PyPI and makes the GitHub
# release - only releases you tagged are ever published, never a half-finished push.
#
# Works in Windows PowerShell 5.1 (PyCharm's terminal) and PowerShell 7.
# Keep this file plain ASCII: 5.1 reads BOM-less scripts as ANSI.

param(
    [ValidateSet('patch', 'minor', 'major')]
    [string]$Bump = 'patch',
    [string]$Version,
    [switch]$SkipTests,
    [switch]$Yes
)

# Native commands (git, python) report through exit codes; 'Stop' would turn their
# stderr chatter into exceptions in Windows PowerShell 5.1.
$ErrorActionPreference = 'Continue'
$package = 'inventree-sales-order-builds'
$utf8 = New-Object System.Text.UTF8Encoding $false
$emDash = [string][char]0x2014

function Fail([string]$message) {
    Write-Host ""
    Write-Host "STOPPED: $message" -ForegroundColor Red
    Write-Host "Nothing was committed or tagged." -ForegroundColor Red
    Pop-Location
    exit 1
}

function Step([string]$title) {
    Write-Host ""
    Write-Host "=== $title ===" -ForegroundColor Cyan
}

function Read-Text([string]$path) {
    return [System.IO.File]::ReadAllText($path, $utf8)
}

function Write-Text([string]$path, [string]$text) {
    [System.IO.File]::WriteAllText($path, $text, $utf8)
}

function Find-Python {
    foreach ($candidate in @('python', 'python3')) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd) {
            & $cmd.Source -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $cmd.Source }
        }
    }
    return $null
}

$root = $PSScriptRoot
Push-Location $root

# ------------------------------------------------------------------ 1. checks
Step "Checking"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "git isn't on PATH in this window." }
git rev-parse --is-inside-work-tree 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "this folder isn't a git repository." }

$versionPath = Join-Path $root 'inventree_sales_order_builds\version.py'
$changelogPath = Join-Path $root 'CHANGELOG.md'
if (-not (Test-Path $versionPath)) { Fail "inventree_sales_order_builds\version.py not found - run this from the inventree-sales-order-builds repo root." }
if (-not (Test-Path $changelogPath)) { Fail "CHANGELOG.md not found." }

$versionText = Read-Text $versionPath
$match = [regex]::Match($versionText, 'PLUGIN_VERSION\s*=\s*[''"](\d+)\.(\d+)\.(\d+)[''"]')
if (-not $match.Success) { Fail "couldn't find PLUGIN_VERSION = `"X.Y.Z`" in version.py." }
$major = [int]$match.Groups[1].Value
$minor = [int]$match.Groups[2].Value
$patch = [int]$match.Groups[3].Value
$oldVersion = "$major.$minor.$patch"

if ($Version) {
    if ($Version -notmatch '^\d+\.\d+\.\d+$') { Fail "-Version must look like 1.2.3" }
    $newVersion = $Version
} elseif ($Bump -eq 'major') {
    $newVersion = "$($major + 1).0.0"
} elseif ($Bump -eq 'minor') {
    $newVersion = "$major.$($minor + 1).0"
} else {
    $newVersion = "$major.$minor.$($patch + 1)"
}
$newParts = $newVersion.Split('.') | ForEach-Object { [int]$_ }
$isNewer = ($newParts[0] -gt $major) -or ($newParts[0] -eq $major -and $newParts[1] -gt $minor) -or
           ($newParts[0] -eq $major -and $newParts[1] -eq $minor -and $newParts[2] -gt $patch)
if (-not $isNewer) { Fail "$newVersion isn't newer than the current $oldVersion." }
$tag = "v$newVersion"

$branch = (git rev-parse --abbrev-ref HEAD 2>$null)
Write-Host "Branch: $branch    Version: $oldVersion -> $newVersion    Tag: $tag"

if (git tag --list $tag) { Fail "tag $tag already exists here. Pick another version with -Version." }
$remoteTag = git ls-remote --tags origin "refs/tags/$tag" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Couldn't reach GitHub to check tags (offline?) - carrying on." -ForegroundColor Yellow
} elseif ($remoteTag) {
    Fail "tag $tag already exists on GitHub. Pull first, or pick another version with -Version."
}

# ------------------------------------------------------------------ 2. build
Step "Building"
$python = Find-Python
if (-not $python) {
    if ($SkipTests) {
        Write-Host "No Python 3.11+ found - skipping the package build check." -ForegroundColor Yellow
    } else {
        Fail "no Python 3.11+ found. Activate your venv (PyCharm does this in its terminal), or use -SkipTests."
    }
} else {
    & $python -c "import build, twine" 2>$null
    if ($LASTEXITCODE -ne 0) {
        if ($SkipTests) {
            Write-Host "build/twine not installed - skipping the package build check." -ForegroundColor Yellow
        } else {
            Fail "the build tools aren't installed in this venv. Run once:  pip install -e .[dev]"
        }
    } else {
        $dist = Join-Path $root 'dist'
        if (Test-Path $dist) { Remove-Item $dist -Recurse -Force }
        & $python -m build --outdir $dist
        if ($LASTEXITCODE -ne 0) { Fail "the package didn't build (above)." }
        & $python -m twine check --strict (Get-ChildItem $dist | ForEach-Object { $_.FullName })
        if ($LASTEXITCODE -ne 0) { Fail "PyPI's metadata check failed (above) - usually README.md or pyproject.toml." }
        Remove-Item $dist -Recurse -Force
        Write-Host "Package builds and passes PyPI's checks." -ForegroundColor Green
    }
}

# ------------------------------------------------------------------ 3. tests
Step "Testing"
if ($SkipTests) {
    Write-Host "Skipped (-SkipTests). CI on GitHub will still run every test on the tag." -ForegroundColor Yellow
} else {
    & $python -m ruff --version 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Fail "ruff isn't installed in this venv. Run once:  pip install -e .[dev]"
    }
    & $python -m ruff check .
    if ($LASTEXITCODE -ne 0) { Fail "lint found problems (above). 'ruff check --fix .' fixes most." }
    & $python -m ruff format --check .
    if ($LASTEXITCODE -ne 0) { Fail "files need formatting (above). Run:  ruff format ." }
    Write-Host "All local checks passed. (The InvenTree test suite runs in CI on GitHub.)" -ForegroundColor Green
}

# ------------------------------------------------------------------ 4. bump
Step "Bumping"
$changelog = Read-Text $changelogPath
$nl = if ($changelog.Contains("`r`n")) { "`r`n" } else { "`n" }
$heading = [regex]::Match($changelog, '(?m)^## Unreleased[ \t]*\r?$')
if (-not $heading.Success) {
    Fail "CHANGELOG.md has no '## Unreleased' heading. Add one at the top with this release's notes under it."
}
$bodyStart = $heading.Index + $heading.Length
$next = [regex]::Match($changelog.Substring($bodyStart), '(?m)^## ')
$bodyEnd = if ($next.Success) { $bodyStart + $next.Index } else { $changelog.Length }
$body = $changelog.Substring($bodyStart, $bodyEnd - $bodyStart).Trim()
if (-not $body) {
    Write-Host "There's nothing under '## Unreleased' in CHANGELOG.md." -ForegroundColor Yellow
    if (-not $Yes) {
        $answer = Read-Host "Release $tag without changelog notes? (y/N)"
        if ($answer -notmatch '^[Yy]') { Fail "add this release's notes under '## Unreleased' in CHANGELOG.md, then run again." }
    }
    $body = "- No notes."
}
$date = Get-Date -Format 'yyyy-MM-dd'
$released = "## Unreleased$nl$nl## $newVersion $emDash $date$nl$nl$body$nl$nl"
$changelog = $changelog.Substring(0, $heading.Index) + $released + $changelog.Substring($bodyEnd)
Write-Text $changelogPath $changelog

$versionText = [regex]::Replace($versionText, 'PLUGIN_VERSION\s*=\s*[''"]\d+\.\d+\.\d+[''"]', "PLUGIN_VERSION = '$newVersion'")
Write-Text $versionPath $versionText
Write-Host "Version bumped: $oldVersion -> $newVersion; CHANGELOG.md stamped '$newVersion $emDash $date'."

# ------------------------------------------------------------------ 5. commit and tag
Step "Committing"
git add -A
git status --short | Out-Host
git commit -q -m "Release $tag"
if ($LASTEXITCODE -ne 0) { Fail "git commit failed (above). Is your git user.name / user.email set?" }
git tag -a $tag -m "Release $tag"
if ($LASTEXITCODE -ne 0) { Fail "couldn't create tag $tag." }

Write-Host ""
Write-Host "Released $tag (committed and tagged, NOT pushed)." -ForegroundColor Green
Write-Host ""
Write-Host "1. Push the commit AND the tag:"
Write-Host "     PyCharm:  Git -> Push (Ctrl+Shift+K), tick 'Push tags' (bottom-left), then Push"
Write-Host "     Terminal: git push --follow-tags"
Write-Host "   Check the tag reached GitHub (prints a line ending in refs/tags/$tag):"
Write-Host "     git ls-remote --tags origin $tag"
Write-Host ""
Write-Host "2. CI runs every test on the tag, then publishes $package $newVersion to PyPI"
Write-Host "   and creates the GitHub release (approve it if the pypi environment asks)."
Write-Host "   Install or update in InvenTree:  $package==$newVersion  in plugins.txt,"
Write-Host "   then 'invoke update' (package installer: inventree run invoke update) and restart."
Write-Host ""
Write-Host "To undo before pushing:  git tag -d $tag; git reset --soft HEAD~1"
Pop-Location
