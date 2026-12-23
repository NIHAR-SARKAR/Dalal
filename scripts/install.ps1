# Installs the dalal program for Windows into %LOCALAPPDATA%\Programs\dalal.
#
#   DALAL_VERSION       a tag such as v0.1.0 (default: the latest release)
#   DALAL_INSTALL_DIR   where to put it
#   DALAL_INSTALL_URL   folder to download from, instead of GitHub

function Install-Dalal {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $repo = 'NIHAR-SARKAR/Dalal'
    $name = 'dalal-windows-x64.exe' # also runs on Windows 11 for ARM

    if ($env:DALAL_INSTALL_URL) {
        $url = $env:DALAL_INSTALL_URL
    } elseif ($env:DALAL_VERSION) {
        $url = "https://github.com/$repo/releases/download/$($env:DALAL_VERSION)"
    } else {
        $url = "https://github.com/$repo/releases/latest/download"
    }
    $folder = $env:DALAL_INSTALL_DIR
    if (-not $folder) { $folder = Join-Path $env:LOCALAPPDATA 'Programs\dalal' }

    [Net.ServicePointManager]::SecurityProtocol =
        [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $work = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid())
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        Write-Host "Downloading $name"
        # The error itself can hold a whole web page, or hide that the file is missing.
        try {
            Invoke-WebRequest -UseBasicParsing "$url/$name" -OutFile (Join-Path $work $name)
        } catch {
            throw "install: could not download $url/$name. " +
                'Check your network, and that the release lists this file.'
        }
        $sums = Join-Path $work 'sums'
        try {
            Invoke-WebRequest -UseBasicParsing "$url/$name.sha256" -OutFile $sums
        } catch {
            # Releases up to 0.3.0 have one list of checksums instead.
            try {
                Invoke-WebRequest -UseBasicParsing "$url/SHA256SUMS" -OutFile $sums
            } catch {
                throw "install: could not download the checksum of $name"
            }
        }

        $expected = Get-Content $sums | ForEach-Object {
            $hash, $file = $_ -split '\s+\*?', 2
            if ($file -eq $name) { $hash }
        }
        if (-not $expected) { throw "install: the release has no checksum for $name" }
        $actual = (Get-FileHash -Algorithm SHA256 (Join-Path $work $name)).Hash
        if ($actual -ne $expected) {
            throw 'install: the checksum does not match, so nothing was installed'
        }

        New-Item -ItemType Directory -Force -Path $folder | Out-Null
        $target = Join-Path $folder 'dalal.exe'
        Copy-Item -Force (Join-Path $work $name) $target
    } finally {
        Remove-Item -Recurse -Force $work
    }

    Write-Host "Installed $target"
    if (($env:Path -split ';') -contains $folder) {
        Write-Host 'Next: dalal configure'
    } else {
        Write-Host "Add $folder to your Path in Windows settings, then run: dalal configure"
    }
}

# Called last, so that a partly downloaded script does nothing.
Install-Dalal
