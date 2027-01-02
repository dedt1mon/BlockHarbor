# Windows UI Automation against the installed launcher, without a debug port.
# The workflow provides a dedicated desktop with only synthetic profiles.
using namespace System.Windows.Automation
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:BH_RUNNER -ne 'github-hosted') {
    throw 'Only run on a disposable GitHub-hosted desktop'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ScrollTest {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, int x, int y, int delta, UIntPtr extra);
}
'@
$window = $null
for ($i=0; $i -lt 100; $i++) {
    $app = Get-Process -Name BlockHarbor -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $env:BH_TEST_EXE -and $_.MainWindowTitle -eq 'BlockHarbor 4.2.0' } | Select-Object -First 1
    if ($app) {
        [void][ScrollTest]::SetForegroundWindow($app.MainWindowHandle)
        $window = [AutomationElement]::FromHandle($app.MainWindowHandle)
        if ($window) { break }
    }
    Start-Sleep -Milliseconds 250
}
if (!$window) { throw 'Installed BlockHarbor window did not appear' }
$button = [PropertyCondition]::new([AutomationElement]::ControlTypeProperty,[ControlType]::Button)
function Get-LauncherButtons {
    $window.FindAll([TreeScope]::Descendants, $button)
}
function Find-LauncherButton([string]$pattern) {
    for ($i=0; $i -lt 45; $i++) {
        $buttons = @(Get-LauncherButtons)
        foreach ($node in $buttons) {
            $info = $node.Current
            if ($info.Name -match $pattern -and $info.IsEnabled -and !$info.IsOffscreen) {
                return $node
            }
        }
        Start-Sleep -Milliseconds 250
    }
    Write-Host "Available buttons:" (($buttons | Select-Object -First 32 | ForEach-Object { $_.Current.Name }) -join ' | ')
    throw "Button missing or inactive: $pattern"
}
function Invoke-LauncherButton([string]$pattern) {
    $node = Find-LauncherButton $pattern
    Write-Host 'Opening' $node.Current.Name
    # aria-pressed buttons expose TogglePattern rather than InvokePattern.
    $toggle = $null
    if ($node.TryGetCurrentPattern([TogglePattern]::Pattern, [ref]$toggle)) {
        $toggle.Toggle()
    } else {
        $node.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
    }
    Start-Sleep -Milliseconds 450
}
function Test-ButtonCenter($node) {
    $rect = $node.Current.BoundingRectangle
    if ($rect.IsEmpty -or $node.Current.IsOffscreen) { return $false }
    $point = [System.Windows.Point]::new($rect.X+$rect.Width/2, $rect.Y+$rect.Height/2)
    $hit = [AutomationElement]::FromPoint($point)
    while ($hit) {
        if ([Automation]::Compare($hit,$node)) { return $true }
        $hit = [TreeWalker]::ControlViewWalker.GetParent($hit)
    }
    return $false
}
Invoke-LauncherButton '^(Сборки|Instances)$'
Invoke-LauncherButton '^(Настройки|Settings) · Сборка 1$'
Invoke-LauncherButton '^(Выбрать все|Select all)$'
$toolbar = @(
    Find-LauncherButton '^(Выбрано|selected) 41$'
    Find-LauncherButton '^(Выключить|Disable)$'
    Find-LauncherButton '^(Удалить|Delete)$'
)
# WebView2 virtualizes distant rows (content-visibility:auto). Re-query the
# accessibility tree at each scroll position and collect all 40 fixture names.
$seen = [System.Collections.Generic.HashSet[string]]::new()
function Get-ModViewport {
    $visible = @()
    foreach ($item in (Get-LauncherButtons)) {
        $info = $item.Current
        if (!($info.Name -match ' (sample\d+|m)\.jar$')) { continue }
        $file = $Matches[1]
        if ($file -ne 'm') { [void]$seen.Add($file) }
        $box = $info.BoundingRectangle
        $center = $box.Y + $box.Height / 2
        if (!$info.IsOffscreen -and !$box.IsEmpty -and $center -gt $barBottom -and $center -lt $rect.Bottom) {
            $visible += [pscustomobject]@{ File = $file; Y = $box.Y; Node = $item }
        }
    }
    if (!$visible.Count) { throw 'No mods visible in the viewport' }
    return $visible
}
function Get-ToolbarState {
    foreach ($node in $toolbar) {
        $info = $node.Current
        if (!$info.IsEnabled -or !(Test-ButtonCenter $node)) { throw "Obscured or inactive: $($info.Name)" }
        "$($info.Name) $($info.BoundingRectangle)"
    }
}
$expected = (Get-ToolbarState) -join ' | '
Write-Host 'Selected toolbar:' $expected
$rect = $window.Current.BoundingRectangle
$barBottom = $toolbar[0].Current.BoundingRectangle.Bottom
$top = @(Get-ModViewport)[0]
if ($top.File -ne 'm' -or !(Test-ButtonCenter $top.Node)) { throw 'First mod must be visible initially' }
if (![ScrollTest]::SetCursorPos($rect.X+$rect.Width/2, ($barBottom+$rect.Bottom)/2)) {
    throw 'Unable to position mouse on the mod list'
}
Start-Sleep -Milliseconds 250
function Move-ModList([int]$ticks) {
    [ScrollTest]::mouse_event(0x0800, 0, 0, 120*$ticks, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 650
    $now = (Get-ToolbarState) -join ' | '
    $view = @(Get-ModViewport)
    Write-Host "Wheel $ticks - $now - viewport:" ($view.File -join ',') "seen:" $seen.Count
    if ($now -cne $expected) { throw 'Selected count or toolbar geometry changed' }
    return $view
}
$middle = @(Move-ModList -2)
if ($middle[0].File -eq $top.File -and $middle[0].Y -ge $top.Y) { throw 'Mod list did not move' }
if ($middle[-1].File -eq 'sample9') { throw 'Skipped intermediate scroll position' }
for ($i=0; $i -lt 20 -and $seen.Count -lt 40; $i++) {
    $null = Move-ModList -4
}
$end = @(Move-ModList -120)
# The launcher sorts filenames lexicographically: sample9 follows sample39 and sample8.
if ($seen.Count -ne 40 -or $end[-1].File -ne 'sample9' -or !(Test-ButtonCenter $end[-1].Node)) {
    throw 'Did not reach all 40 mod fixtures and the last row'
}
$back = @(Move-ModList 120)
if ($back[0].File -ne $top.File -or $back[0].Y -ne $top.Y -or !(Test-ButtonCenter $back[0].Node)) {
    throw 'Did not return to first mod'
}
Write-Host 'PASS installed 4.2.0 WebView2, 41 files selected, toolbar positions invariant at middle, end and top'
