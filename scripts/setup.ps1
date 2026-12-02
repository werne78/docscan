<#
.SYNOPSIS
    Downloads and assembles a 100% self-contained, portable local DocScan
    environment in the current project folder — no admin rights, no system
    Python, and no system Tesseract installation required.

.PARAMETER Force
    Re-download and rebuild runtime\, vendor\tesseract\, and tessdata\ even if
    they already exist. Never overwrites an existing config.json or data\.
#>

[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# ---------------------------------------------------------------------------
# Pinned upstream downloads & verified SHA-256 checksums
# ---------------------------------------------------------------------------
$PythonVersion   = "3.12.10"
$PythonUrl       = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
$PythonSha256    = "4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3"

$UvVersion       = "0.13.12"
$UvUrl           = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
$UvSha256        = "12C4AA5774D2924CBC8B9B7A6B351951F9DFC5D7F11995742ED558434114BD1D"

$SevenZipUrl     = "https://www.7-zip.org/a/7z2409-x64.msi"
$SevenZipSha256  = "EC6AF1EA0367D16DDE6639A89A080A524CEBC4D4BEDFE00ED0CAC4B865A918D8"

$TesseractUrl    = "https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe"
$TesseractSha256 = "C885FFF6998E0608BA4BB8AB51436E1C6775C2BAFC2559A19B423E18678B60C9"

$TessdataFiles = @(
    @{
        Name   = "deu.traineddata"
        Url    = "https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/deu.traineddata"
        Sha256 = "19D219BBB6672C869D20A9636C6816A81EB9A71796CB93EBE0CB1530E2CDB22D"
    },
    @{
        Name   = "eng.traineddata"
        Url    = "https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/eng.traineddata"
        Sha256 = "7D4322BD2A7749724879683FC3912CB542F19906C83BCC1A52132556427170B2"
    },
    @{
        Name   = "osd.traineddata"
        Url    = "https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/osd.traineddata"
        Sha256 = "9CF5D576FCC47564F11265841E5CA839001E7E6F38FF7F7AACF46D15A96B00FF"
    }
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
function Get-VerifiedDownload {
    param(
        [Parameter(Mandatory)][string]$Url,
        [Parameter(Mandatory)][string]$DestPath,
        [Parameter(Mandatory)][string]$ExpectedSha256,
        [Parameter(Mandatory)][string]$Label
    )
    Write-Host "  Downloading $Label ..."
    Invoke-WebRequest -Uri $Url -OutFile $DestPath -UseBasicParsing
    $actual = (Get-FileHash -Path $DestPath -Algorithm SHA256).Hash.ToUpperInvariant()
    $expected = $ExpectedSha256.ToUpperInvariant()
    if ($actual -ne $expected) {
        Remove-Item -Force $DestPath -ErrorAction SilentlyContinue
        throw "SHA-256 mismatch for $Label!`n  Expected: $expected`n  Actual:   $actual"
    }
    Write-Host "  Verified SHA-256 for $Label"
}

$ProjectRoot   = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RuntimeDir    = Join-Path $ProjectRoot "runtime"
$SitePackages  = Join-Path $RuntimeDir "Lib\site-packages"
$VendorTessDir = Join-Path $ProjectRoot "vendor\tesseract"
$TessdataDir   = Join-Path $ProjectRoot "tessdata"
$ReqFile       = Join-Path $ProjectRoot "requirements.txt"
$WorkTmp       = Join-Path $env:TEMP ("docscan-setup-" + [guid]::NewGuid().ToString("N"))

if (-not (Test-Path $ReqFile)) {
    throw "requirements.txt not found in $ProjectRoot"
}

New-Item -ItemType Directory -Force -Path $WorkTmp | Out-Null

try {
    # -----------------------------------------------------------------------
    # Step 1: Standalone Embeddable Python 3.12 runtime
    # -----------------------------------------------------------------------
    $PythonExe = Join-Path $RuntimeDir "python.exe"
    if ($Force -or -not (Test-Path $PythonExe)) {
        Write-Host "[1/5] Installing standalone Python $PythonVersion runtime ..."
        if (Test-Path $RuntimeDir) { Remove-Item -Recurse -Force $RuntimeDir }
        New-Item -ItemType Directory -Force -Path $RuntimeDir, $SitePackages | Out-Null

        $PyZip = Join-Path $WorkTmp "python-embed.zip"
        Get-VerifiedDownload -Url $PythonUrl -DestPath $PyZip -ExpectedSha256 $PythonSha256 -Label "Python $PythonVersion embeddable"
        Expand-Archive -Path $PyZip -DestinationPath $RuntimeDir -Force

        $PyMajorMinor = ($PythonVersion -split '\.')[0..1] -join ''
        $PthFile = Join-Path $RuntimeDir "python$PyMajorMinor._pth"
        @(
            "python$PyMajorMinor.zip"
            "."
            ".."
            "Lib\site-packages"
            "import site"
        ) | Set-Content -Path $PthFile -Encoding Ascii
    } else {
        Write-Host "[1/5] Standalone Python runtime already present (use -Force to rebuild)."
    }

    # -----------------------------------------------------------------------
    # Step 2: Install Python dependencies via temporary standalone uv
    # -----------------------------------------------------------------------
    $FastApiMarker = Join-Path $SitePackages "fastapi"
    if ($Force -or -not (Test-Path $FastApiMarker)) {
        Write-Host "[2/5] Installing Python packages into runtime\Lib\site-packages ..."
        New-Item -ItemType Directory -Force -Path $SitePackages | Out-Null

        $UvZip = Join-Path $WorkTmp "uv.zip"
        $UvDir = Join-Path $WorkTmp "uv"
        Get-VerifiedDownload -Url $UvUrl -DestPath $UvZip -ExpectedSha256 $UvSha256 -Label "uv $UvVersion"
        Expand-Archive -Path $UvZip -DestinationPath $UvDir -Force

        $UvExe = (Get-ChildItem -Path $UvDir -Recurse -Filter "uv.exe" | Select-Object -First 1).FullName
        if (-not $UvExe) { throw "uv.exe not found inside downloaded uv archive." }

        & $UvExe pip install `
            --python $PythonExe `
            --target $SitePackages `
            --only-binary :all: `
            --link-mode copy `
            --no-cache `
            -r $ReqFile
        if ($LASTEXITCODE -ne 0) {
            throw "uv pip install failed with exit code $LASTEXITCODE"
        }

        $BinDir = Join-Path $SitePackages "bin"
        if (Test-Path $BinDir) { Remove-Item -Recurse -Force $BinDir }
    } else {
        Write-Host "[2/5] Python packages already installed (use -Force to reinstall)."
    }

    # -----------------------------------------------------------------------
    # Step 3: Extract UB-Mannheim Tesseract binaries without admin/UAC
    # -----------------------------------------------------------------------
    $BundledTess = Join-Path $VendorTessDir "tesseract.exe"
    $ConfigsDir  = Join-Path $TessdataDir "configs"
    if ($Force -or -not (Test-Path $BundledTess) -or -not (Test-Path $ConfigsDir)) {
        Write-Host "[3/5] Extracting portable Tesseract OCR binaries (no admin required) ..."
        if (Test-Path $VendorTessDir) { Remove-Item -Recurse -Force $VendorTessDir }
        New-Item -ItemType Directory -Force -Path $VendorTessDir, $TessdataDir | Out-Null

        # Obtain 7z.exe cleanly without admin via msiexec administrative unpack
        $SevenMsi = Join-Path $WorkTmp "7z.msi"
        $SevenDir = Join-Path $WorkTmp "7z"
        Get-VerifiedDownload -Url $SevenZipUrl -DestPath $SevenMsi -ExpectedSha256 $SevenZipSha256 -Label "7-Zip unpacker"
        $msiProc = Start-Process -FilePath "msiexec.exe" -ArgumentList "/a `"$SevenMsi`" /qn TARGETDIR=`"$SevenDir`"" -Wait -PassThru
        if ($msiProc.ExitCode -ne 0) {
            throw "msiexec administrative unpack of 7-Zip failed with exit code $($msiProc.ExitCode)"
        }
        $SevenExe = (Get-ChildItem -Path $SevenDir -Recurse -Filter "7z.exe" | Select-Object -First 1).FullName
        if (-not $SevenExe) { throw "7z.exe not found after unpacking 7-Zip MSI." }

        # Download & extract UB-Mannheim Tesseract NSIS archive
        $TessExeInstaller = Join-Path $WorkTmp "tesseract-setup.exe"
        $TessExtract      = Join-Path $WorkTmp "tesseract-extracted"
        Get-VerifiedDownload -Url $TesseractUrl -DestPath $TessExeInstaller -ExpectedSha256 $TesseractSha256 -Label "Tesseract OCR 5.4.0"

        & $SevenExe x $TessExeInstaller "-o$TessExtract" -y | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "7-Zip failed to extract Tesseract archive (exit code $LASTEXITCODE)"
        }

        $FoundTess = Get-ChildItem -Path $TessExtract -Recurse -Filter "tesseract.exe" | Select-Object -First 1
        if (-not $FoundTess) { throw "tesseract.exe not found inside extracted archive." }
        $TessRoot = $FoundTess.DirectoryName

        Copy-Item (Join-Path $TessRoot "tesseract.exe") $VendorTessDir -Force
        Copy-Item (Join-Path $TessRoot "*.dll") $VendorTessDir -Force

        # Copy Tesseract config files & pdf.ttf (needed by OCRmyPDF hOCR/PDF rendering)
        $ExtractedTessdata = Join-Path $TessRoot "tessdata"
        if (Test-Path $ExtractedTessdata) {
            foreach ($sub in @("configs", "tessconfigs")) {
                $srcSub = Join-Path $ExtractedTessdata $sub
                if (Test-Path $srcSub) {
                    Copy-Item $srcSub $TessdataDir -Recurse -Force
                }
            }
            $pdfFont = Join-Path $ExtractedTessdata "pdf.ttf"
            if (Test-Path $pdfFont) {
                Copy-Item $pdfFont $TessdataDir -Force
            }
        }
    } else {
        Write-Host "[3/5] Portable Tesseract binaries already present (use -Force to rebuild)."
    }

    # -----------------------------------------------------------------------
    # Step 4: Download German + English + OSD traineddata (tessdata_fast 4.1.0)
    # -----------------------------------------------------------------------
    Write-Host "[4/5] Verifying Tesseract language models (deu, eng, osd) ..."
    New-Item -ItemType Directory -Force -Path $TessdataDir | Out-Null
    foreach ($item in $TessdataFiles) {
        $dest = Join-Path $TessdataDir $item.Name
        if ($Force -or -not (Test-Path $dest)) {
            Get-VerifiedDownload -Url $item.Url -DestPath $dest -ExpectedSha256 $item.Sha256 -Label $item.Name
        } else {
            Write-Host "  Already present: $($item.Name)"
        }
    }

    # -----------------------------------------------------------------------
    # Step 5: Initialize folders, default config.json (if absent), and self-test
    # -----------------------------------------------------------------------
    Write-Host "[5/5] Initializing folders and running self-check ..."
    New-Item -ItemType Directory -Force -Path (Join-Path $ProjectRoot "data\inbox"), (Join-Path $ProjectRoot "data\filed") | Out-Null

    $env:PYTHONNOUSERSITE = "1"
    $env:TESSDATA_PREFIX  = $TessdataDir

    $SelfCheck = @"
from pathlib import Path
from docscan.config import AppConfig, load_config, find_tesseract_exe
from docscan.ocr import check_ocr_environment

cfg = load_config()
env = check_ocr_environment(cfg)
print('  Tesseract:', env['tesseract_path'])
print('  Languages:', ', '.join(env['installed_languages']))
print('  OCR ready:', env['ready'])
assert env['ready'], f'OCR environment check failed: {env}'
assert 'vendor' in (env['tesseract_path'] or '').lower(), 'Expected bundled vendor tesseract'
"@

    & $PythonExe -c $SelfCheck
    if ($LASTEXITCODE -ne 0) {
        throw "DocScan self-check failed."
    }

    $TotalMB = [math]::Round(((Get-ChildItem $ProjectRoot -Recurse -File -Exclude "*.pyc" | Where-Object {
        $rel = $_.FullName.Substring($ProjectRoot.Length)
        $rel -notmatch '^\\(\.venv|\.git|build|dist|\.pytest_cache)\\'
    } | Measure-Object -Property Length -Sum).Sum / 1MB), 1)
    Write-Host ""
    Write-Host "DocScan portable environment is ready in: $ProjectRoot (~$TotalMB MB)" -ForegroundColor Green
}
finally {
    if (Test-Path $WorkTmp) {
        Remove-Item -Recurse -Force $WorkTmp -ErrorAction SilentlyContinue
    }
}
