[CmdletBinding()]
param(
    [string]$Python = 'python',
    [string]$OutputDirectory = '',
    [switch]$PrepareOnly
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $repo 'artifacts/windows-installer'
}
$outputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
$cache = Join-Path $outputDirectory 'cache'
$build = Join-Path $outputDirectory ('build-' + [guid]::NewGuid().ToString('N'))
$bundle = Join-Path $build 'bundle'
$distribution = Join-Path $outputDirectory 'dist'
New-Item -ItemType Directory -Force -Path $cache, $bundle, $distribution | Out-Null

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$(Split-Path -Leaf $Executable) exited with code $LASTEXITCODE."
    }
}

function Get-VerifiedAsset {
    param([string]$Name, [string]$Url, [string]$Sha256)
    $target = Join-Path $cache $Name
    if (Test-Path -LiteralPath $target -PathType Leaf) {
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -eq $Sha256) {
            return $target
        }
        throw "Cached $Name does not match the expected SHA-256."
    }

    Write-Host "Downloading $Name."
    $partial = "$target.$PID.partial"
    try {
        Invoke-Checked 'curl.exe' @(
            '--fail', '--location', '--silent', '--show-error', '--retry', '2',
            '--connect-timeout', '20', '--max-time', '1800', '--output', $partial, $Url
        )
        if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $Sha256) {
            throw "Downloaded $Name does not match the expected SHA-256."
        }
        Move-Item -LiteralPath $partial -Destination $target
    } finally {
        if (Test-Path -LiteralPath $partial -PathType Leaf) {
            Remove-Item -LiteralPath $partial
        }
    }
    return $target
}

function Copy-BundleFile {
    param([string]$RelativePath)
    $target = Join-Path $bundle $RelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
    Copy-Item -LiteralPath (Join-Path $repo $RelativePath) -Destination $target
}

function Test-X64PortableExecutable {
    param([string]$Path)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -lt 64 -or [System.BitConverter]::ToUInt16($bytes, 0) -ne 0x5A4D) { return $false }
    $peOffset = [System.BitConverter]::ToInt32($bytes, 0x3C)
    if ($peOffset -lt 0 -or $peOffset + 6 -gt $bytes.Length) { return $false }
    return ([System.BitConverter]::ToUInt32($bytes, $peOffset) -eq 0x00004550 -and
        [System.BitConverter]::ToUInt16($bytes, $peOffset + 4) -eq 0x8664)
}

$pythonCheck = 'import struct, sys; assert sys.version_info[:2] == (3, 13) and struct.calcsize("P") == 8 and sys.platform == "win32", "Build requires Python 3.13 x64 on Windows."'
Invoke-Checked $Python @('-c', $pythonCheck)

$pythonArchive = Get-VerifiedAsset 'python-3.13.17-embed-amd64.zip' `
    'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip' `
    '9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38'
$llamaArchive = Get-VerifiedAsset 'llama-b12651-bin-win-cpu-x64.zip' `
    'https://github.com/ggml-org/llama.cpp/releases/download/b12651/llama-b12651-bin-win-cpu-x64.zip' `
    'b2d794fa7587aba29f654d717ff9b73e31caeabf50a7766692903008bbe0855d'
$model = Get-VerifiedAsset 'Qwen3.5-2B-Q4_K_M.gguf' `
    'https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/resolve/f6d5376be1edb4d416d56da11e5397a961aca8ae/Qwen3.5-2B-Q4_K_M.gguf?download=true' `
    'aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223'
$llamaLicense = Get-VerifiedAsset 'llama.cpp-LICENSE.txt' `
    'https://raw.githubusercontent.com/ggml-org/llama.cpp/b12651/LICENSE' `
    '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d'
$qwenLicense = Get-VerifiedAsset 'Qwen3.5-2B-LICENSE.txt' `
    'https://huggingface.co/Qwen/Qwen3.5-2B/resolve/15852e8c16360a2fea060d615a32b45270f8a8fc/LICENSE' `
    'bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a'

$desktopProject = Join-Path $repo 'desktop/XunHub.Desktop/XunHub.Desktop.csproj'
Write-Host 'Publishing the self-contained Windows desktop host.'
Invoke-Checked 'dotnet' @(
    'publish', $desktopProject, '-c', 'Release', '-r', 'win-x64', '--self-contained', 'true',
    '-p:DebugType=None', '-p:DebugSymbols=false', '-o', $bundle, '--nologo'
)

Push-Location -LiteralPath $repo
try {
    $sourceFiles = @(git ls-files --cached --others --exclude-standard -- xunhub)
    if ($LASTEXITCODE -ne 0 -or $sourceFiles.Count -eq 0) {
        throw 'Unable to enumerate public XunHub runtime source files.'
    }
    foreach ($path in ($sourceFiles | Sort-Object -Unique)) {
        if ($path -match '^xunhub/[a-zA-Z0-9_./-]+\.(py|ps1|css|html|ico|js|svg)$' -and (Test-Path -LiteralPath $path -PathType Leaf)) {
            Copy-BundleFile $path
        }
    }
} finally {
    Pop-Location
}
Copy-BundleFile 'LICENSE'
Copy-BundleFile 'THIRD_PARTY_NOTICES.md'
Copy-BundleFile 'config/example.json'

$pythonDirectory = Join-Path $bundle 'runtime/python'
$llamaDirectory = Join-Path $bundle 'runtime/llama'
$modelsDirectory = Join-Path $bundle 'models'
$licenses = Join-Path $bundle 'licenses'
New-Item -ItemType Directory -Force -Path $pythonDirectory, $llamaDirectory, $modelsDirectory, $licenses | Out-Null
Expand-Archive -LiteralPath $pythonArchive -DestinationPath $pythonDirectory
Expand-Archive -LiteralPath $llamaArchive -DestinationPath $llamaDirectory

# The official llama.cpp Windows build links the MSVC runtime dynamically, but
# stock Windows only ships the UCRT. Without these files llama-server.exe exits
# with 0xC0000135 on a clean machine. Copy the Microsoft-signed x64 binaries
# installed by the Visual C++ Redistributable (the build machine already needs
# it to run the llama-server smoke test below) next to llama-server.exe.
$msvcRuntimeDlls = @('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll')
$vcRuntimeDirectory = Join-Path $env:SystemRoot 'System32'
if ($env:VCToolsRedistDir) {
    $crtDirectory = Get-ChildItem -LiteralPath (Join-Path $env:VCToolsRedistDir 'x64') -Directory -Filter 'Microsoft.VC*.CRT' -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($crtDirectory) { $vcRuntimeDirectory = $crtDirectory.FullName }
}
foreach ($name in $msvcRuntimeDlls) {
    $source = Join-Path $vcRuntimeDirectory $name
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "$name is missing from $vcRuntimeDirectory. Install the Microsoft Visual C++ 2015-2022 Redistributable (x64) before building."
    }
    if (-not (Test-X64PortableExecutable $source)) {
        throw "$source is not an x64 Windows binary."
    }
    $signature = Get-AuthenticodeSignature -LiteralPath $source
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '\bO=Microsoft Corporation\b') {
        throw "$source must have a valid Microsoft signature."
    }
    Copy-Item -LiteralPath $source -Destination $llamaDirectory -Force
}

Copy-Item -LiteralPath $model -Destination $modelsDirectory
Copy-Item -LiteralPath $llamaLicense, $qwenLicense -Destination $licenses
Copy-Item -LiteralPath (Join-Path $repo 'deployment/windows/BUNDLED_RESOURCES.md') -Destination $licenses

# The embedded interpreter ignores system and user Python paths. Resolve the app relative to it.
@('python313.zip', '.', '..\..', 'Lib\site-packages', 'import site') |
    Set-Content -LiteralPath (Join-Path $pythonDirectory 'python313._pth') -Encoding ascii
$sitePackages = Join-Path $pythonDirectory 'Lib/site-packages'
$wheelInstall = Join-Path $build 'wheel-install'
Invoke-Checked $Python @(
    '-m', 'pip', 'install', '--disable-pip-version-check', '--only-binary=:all:', '--no-compile',
    '--target', $wheelInstall, '-r', (Join-Path $repo 'requirements-windows.txt')
)
# pip's CLI launchers embed the build machine's interpreter path. The app uses Python modules directly.
New-Item -ItemType Directory -Force -Path $sitePackages | Out-Null
Get-ChildItem -LiteralPath $wheelInstall | Where-Object { $_.Name -notin @('bin', 'Scripts') } |
    Copy-Item -Destination $sitePackages -Recurse

$pythonExe = Join-Path $pythonDirectory 'python.exe'
Invoke-Checked $pythonExe @('-B', '-c', 'import xunhub.runtime, fastapi, uvicorn, win32gui, win32com, pywinauto, zstandard; print("Bundled runtime import check passed.")')
Invoke-Checked (Join-Path $llamaDirectory 'llama-server.exe') @('--version')
& $pythonExe -B -c 'from importlib.metadata import distributions; print("\n".join(sorted(d.metadata["Name"] + "==" + d.version for d in distributions())))' |
    Set-Content -LiteralPath (Join-Path $licenses 'PYTHON_DEPENDENCIES.txt') -Encoding ascii
if ($LASTEXITCODE -ne 0) { throw 'Could not record the bundled Python dependencies.' }

$nugetRoot = (& dotnet msbuild $desktopProject '-getProperty:NuGetPackageRoot' --nologo | Select-Object -Last 1).Trim()
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $nugetRoot -PathType Container)) {
    throw 'Could not locate the NuGet package license files.'
}
$publishedLibraries = (Get-Content -LiteralPath (Join-Path $bundle 'XunHub.deps.json') -Raw | ConvertFrom-Json).libraries
foreach ($library in $publishedLibraries.PSObject.Properties.Name) {
    $name, $version = $library.Split('/', 2)
    $name = $name.ToLowerInvariant() -replace '^runtimepack\.', ''
    if ($name -notin @('microsoft.netcore.app.runtime.win-x64', 'microsoft.windowsdesktop.app.runtime.win-x64', 'microsoft.web.webview2')) {
        continue
    }
    $package = Join-Path $nugetRoot "$name/$version"
    Get-ChildItem -LiteralPath $package -File |
        Where-Object { $_.Name -match 'license|notices' } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $licenses "$name-$($_.Name)") }
}

'XunHub' | Set-Content -LiteralPath (Join-Path $bundle 'XunHub.install') -Encoding ascii
Write-Host "Prepared bundle: $bundle"
if ($PrepareOnly) { return }

$nsis = Get-VerifiedAsset 'nsis-3.11.zip' `
    'https://downloads.sourceforge.net/project/nsis/NSIS%203/3.11/nsis-3.11.zip' `
    'c7d27f780ddb6cffb4730138cd1591e841f4b7edb155856901cdf5f214394fa1'
$webViewSetup = Get-VerifiedAsset 'MicrosoftEdgeWebview2Setup.exe' `
    'https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/7f8d8b9e-ec50-49d5-8c71-dd24b007cb3e/MicrosoftEdgeWebview2Setup.exe' `
    '10fd2720374297d03886c70bb3ef26dcdf985d55b30ef885da05233037fa0375'
$signature = Get-AuthenticodeSignature -LiteralPath $webViewSetup
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '\bO=Microsoft Corporation\b') {
    throw 'The WebView2 bootstrapper must have a valid Microsoft signature.'
}
$tools = Join-Path $build 'tools'
Expand-Archive -LiteralPath $nsis -DestinationPath $tools
$compiler = Join-Path $tools 'nsis-3.11/makensis.exe'

# Emit exact uninstall targets. Never recursively erase an install directory chosen by the user.
$files = @(Get-ChildItem -LiteralPath $bundle -Recurse -File -Force)
$directories = @(Get-ChildItem -LiteralPath $bundle -Recurse -Directory -Force | Sort-Object { $_.FullName.Length } -Descending)
$uninstall = @(
    foreach ($entry in $files) {
        $relative = [System.IO.Path]::GetRelativePath($bundle, $entry.FullName)
        '  Delete "$INSTDIR\{0}"' -f $relative.Replace('$', '$$')
    }
    foreach ($entry in $directories) {
        $relative = [System.IO.Path]::GetRelativePath($bundle, $entry.FullName)
        '  RMDir "$INSTDIR\{0}"' -f $relative.Replace('$', '$$')
    }
)
$manifest = Join-Path $build 'uninstall-files.nsh'
$uninstall | Set-Content -LiteralPath $manifest -Encoding utf8BOM

# Bytecode caches appear only after installation, so the exact file list above
# cannot name them. Emit one reusable macro that clears only __pycache__ below
# the enumerated directories. It never recurses over $INSTDIR as a whole and
# never touches the user data directory outside the install directory.
$bytecodeCleanup = @(
    '!macro CleanupBytecodeCaches'
    '  Delete "$INSTDIR\__pycache__\*.pyc"'
    '  Delete "$INSTDIR\__pycache__\*.pyo"'
    '  RMDir "$INSTDIR\__pycache__"'
    foreach ($entry in $directories) {
        $relative = [System.IO.Path]::GetRelativePath($bundle, $entry.FullName)
        $relative = $relative.Replace('$', '$$')
        '  Delete "$INSTDIR\{0}\__pycache__\*.pyc"' -f $relative
        '  Delete "$INSTDIR\{0}\__pycache__\*.pyo"' -f $relative
        '  RMDir "$INSTDIR\{0}\__pycache__"' -f $relative
    }
    '!macroend'
)
$bytecodeManifest = Join-Path $build 'cleanup-bytecode.nsh'
[System.IO.File]::WriteAllText($bytecodeManifest, (($bytecodeCleanup -join "`n") + "`n"),
    [System.Text.UTF8Encoding]::new($false))

# A directory left behind by a finished uninstall has no XunHub.install marker.
# Generate an exhaustive allow-list from the same directory enumeration so the
# installer accepts it only when every existing entry is a bundle directory or
# a bytecode cache; the guard aborts before any write or delete otherwise.
$legacyGuard = Join-Path $build 'verify-legacy-cache.nsh'
& (Join-Path $repo 'deployment/windows/generate-install-guard.ps1') -Bundle $bundle -OutputPath $legacyGuard
if (-not (Test-Path -LiteralPath $legacyGuard -PathType Leaf)) {
    throw 'Could not generate the legacy install-directory guard.'
}
$sizeKiB = [math]::Ceiling(($files | Measure-Object -Property Length -Sum).Sum / 1KB)
$version = [regex]::Match((Get-Content -LiteralPath (Join-Path $bundle 'xunhub/__init__.py') -Raw), '\b\d+\.\d+\.\d+\b').Value
if (-not $version) { throw 'Unable to read XunHub version.' }
$installerName = 'XunHub-Setup-win-x64.exe'
$installer = Join-Path $build $installerName
$nsi = Join-Path $repo 'deployment/windows/XunHub.nsi'
$icon = Join-Path $repo 'xunhub/web/favicon-light.ico'
Invoke-Checked $compiler @(
    '/V3', '/INPUTCHARSET', 'UTF8', "/DAPP_VERSION=$version", "/DBUNDLE_DIR=$bundle",
    "/DAPP_ICON=$icon", "/DSETUP_FILE=$installer", "/DUNINSTALL_MANIFEST=$manifest",
    "/DBYTECODE_CLEANUP=$bytecodeManifest", "/DINSTALL_GUARD=$legacyGuard",
    "/DINSTALLED_SIZE_KIB=$sizeKiB", "/DWEBVIEW2_SETUP=$webViewSetup", $nsi
)

$target = Join-Path $distribution $installerName
Move-Item -LiteralPath $installer -Destination $target -Force
$hash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $installerName" | Set-Content -LiteralPath "$target.sha256" -Encoding ascii
Write-Host "Windows installer: $target"
