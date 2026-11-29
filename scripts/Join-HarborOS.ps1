[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('iso', 'update', 'both')]
    [string]$Kind,
    [string]$PartsDirectory = $PSScriptRoot,
    [string]$OutputDirectory = (Get-Location).Path
)
$ErrorActionPreference = 'Stop'
$partsRoot = [IO.Path]::GetFullPath($PartsDirectory)
$outputRoot = [IO.Path]::GetFullPath($OutputDirectory)
$manifest = Get-Content -LiteralPath (Join-Path $partsRoot 'HarborOS-parts.json') -Raw | ConvertFrom-Json
if ($manifest.schema_version -ne 1 -or $manifest.system_version -cnotmatch '^26\.04\.0-[0-9]{8}-[0-9]{6}$') {
    throw 'Invalid HarborOS parts manifest'
}
[void][IO.Directory]::CreateDirectory($outputRoot)
$version = $manifest.system_version
$names = @{ iso = "TrueNAS-SCALE-$version-HarborOS.iso"; update = "TrueNAS-SCALE-$version.update" }
$kinds = if ($Kind -eq 'both') { @('iso', 'update') } else { @($Kind) }
foreach ($item in $kinds) {
    $row = $manifest.artifacts.$item
    $name = $names[$item]
    if ($row.name -cne $name -or $row.sha256 -cnotmatch '^[0-9a-f]{64}$' -or [long]$row.bytes -le 0) {
        throw 'Invalid artifact identity'
    }
    $count = @($row.parts).Count
    if ($count -lt 1 -or $count -gt 9999) { throw 'Invalid part count' }
    $target = Join-Path $outputRoot $name
    if (Test-Path -LiteralPath $target) { throw "Destination exists: $target" }
    $partial = Join-Path $outputRoot ([IO.Path]::GetRandomFileName() + '.partial')
    $outStream = [IO.File]::Open($partial, 'CreateNew', 'Write', 'None')
    try {
        for ($i = 0; $i -lt $count; $i++) {
            $part = $row.parts[$i]
            $partName = '{0}.part{1:D4}-of-{2:D4}' -f $name, ($i + 1), $count
            if ($part.name -cne $partName -or [long]$part.bytes -le 0 -or [long]$part.bytes -gt 1GB) {
                throw 'Invalid part name or length'
            }
            $path = Join-Path $partsRoot $partName
            $file = Get-Item -LiteralPath $path
            if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $file.Length -ne $part.bytes) {
                throw "Unexpected part: $partName"
            }
            $src = $file.OpenRead()
            try {
                if ((Get-FileHash -InputStream $src -Algorithm SHA256).Hash -ne $part.sha256) {
                    throw "Part checksum mismatch: $partName"
                }
                $src.Position = 0
                $src.CopyTo($outStream, 4194304)
            } finally {
                $src.Dispose()
            }
        }
        $outStream.Dispose()
        if ((Get-Item -LiteralPath $partial).Length -ne $row.bytes -or
            (Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $row.sha256) {
            throw "Whole artifact checksum mismatch: $name"
        }
        [IO.File]::Move($partial, $target)
        Write-Output "$($row.sha256)  $target"
    } finally {
        $outStream.Dispose()
        if ([IO.File]::Exists($partial)) { [IO.File]::Delete($partial) }
    }
}
