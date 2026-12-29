# Builds EchoKiosk.apk without Gradle: javac -> d8 -> aapt2 -> zipalign -> apksigner.
# Requirements: JDK 17+, Android SDK build-tools (aapt2, aapt, d8, zipalign, apksigner)
# and a platform android.jar. Set ANDROID_HOME or edit the paths below.
param(
    [string]$AndroidHome = $env:ANDROID_HOME,
    [string]$JavaHome = $env:JAVA_HOME,
    [string]$BuildTools = "34.0.0",
    [string]$Platform = "android-31",
    [string]$OutApk = "$PSScriptRoot\EchoKiosk.apk"
)
$ErrorActionPreference = "Stop"
$src = Join-Path $PSScriptRoot "src"
$build = Join-Path $PSScriptRoot "build"
$classes = Join-Path $build "classes"
$dex = Join-Path $build "dex"
$keystore = Join-Path $PSScriptRoot "debug.keystore"

if (-not $AndroidHome) { throw "ANDROID_HOME is not set" }
$androidJar = Join-Path $AndroidHome "platforms\$Platform\android.jar"
$bt = Join-Path $AndroidHome "build-tools\$BuildTools"
$javac = if ($JavaHome) { Join-Path $JavaHome "bin\javac.exe" } else { "javac" }
$keytool = if ($JavaHome) { Join-Path $JavaHome "bin\keytool.exe" } else { "keytool" }

Remove-Item $build -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $classes, $dex | Out-Null

# 1) compile
$javaFiles = Get-ChildItem (Join-Path $src "com\echo\kiosk") -Filter *.java | ForEach-Object { $_.FullName }
& $javac --release 11 -Xlint:-options -classpath $androidJar -d $classes $javaFiles
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

# 2) dex
$classFiles = Get-ChildItem (Join-Path $classes "com\echo\kiosk") -Filter *.class | ForEach-Object { $_.FullName }
& (Join-Path $bt "d8.bat") --min-api 24 --lib $androidJar --output $dex $classFiles
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

# 3) link manifest (no res/ — system theme + system icon only)
$unsigned = Join-Path $build "unsigned.apk"
& (Join-Path $bt "aapt2.exe") link -o $unsigned -I $androidJar --manifest (Join-Path $PSScriptRoot "AndroidManifest.xml")
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed" }

# 4) add classes.dex
Push-Location $dex
& (Join-Path $bt "aapt.exe") add $unsigned classes.dex | Out-Null
Pop-Location

# 5) align + sign (debug keystore, created on first build)
& (Join-Path $bt "zipalign.exe") -f -p 4 $unsigned (Join-Path $build "aligned.apk")
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }
if (-not (Test-Path $keystore)) {
    & $keytool -genkeypair -keystore $keystore -alias androiddebugkey -storepass android -keypass android `
        -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Echo Kiosk Debug,O=Android,C=US"
    if ($LASTEXITCODE -ne 0) { throw "keytool failed" }
}
& (Join-Path $bt "apksigner.bat") sign --ks $keystore --ks-pass pass:android --key-pass pass:android `
    --out $OutApk (Join-Path $build "aligned.apk")
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }
Write-Output "built: $OutApk"
