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
        Where-Object { $_.MainWindowTitle -eq 'BlockHarbor 4.0.2' } | Select-Object -First 1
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
    Find-LauncherButton '^(Выбрано|selected) 4[01]$'
    Find-LauncherButton '^(Выключить|Disable)$'
    Find-LauncherButton '^(Удалить|Delete)$'
)
$rows = @(Get-LauncherButtons | Where-Object { $_.Current.Name -match 'sample\d+\.jar$' })
if ($rows.Count -ne 40) {
    Write-Host 'Mod controls:' ((Get-LauncherButtons | ForEach-Object { $_.Current.Name }) -join ' | ')
    throw "Expected 40 mod file controls, got $($rows.Count)"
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
if (!(Test-ButtonCenter $rows[0])) { throw 'First mod must be visible initially' }
$firstY = $rows[0].Current.BoundingRectangle.Y
$rect = $window.Current.BoundingRectangle
$barBottom = $toolbar[0].Current.BoundingRectangle.Bottom
if (![ScrollTest]::SetCursorPos($rect.X+$rect.Width/2, ($barBottom+$rect.Bottom)/2)) {
    throw 'Unable to position mouse on the mod list'
}
Start-Sleep -Milliseconds 250
foreach ($ticks in @(-3, -120, 120)) {
    [ScrollTest]::mouse_event(0x0800, 0, 0, 120*$ticks, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 1000
    $now = (Get-ToolbarState) -join ' | '
    Write-Host "Wheel $ticks - $now"
    Write-Host 'First and last mod:' $rows[0].Current.BoundingRectangle $rows[-1].Current.BoundingRectangle
    if ($now -cne $expected) { throw 'Selected count or toolbar geometry changed' }
    if ($ticks -eq -3) {
        if ((Test-ButtonCenter $rows[0]) -and $rows[0].Current.BoundingRectangle.Y -ge $firstY) {
            throw 'Mod list did not move'
        }
        if (Test-ButtonCenter $rows[-1]) { throw 'Skipped intermediate scroll position' }
    } elseif ($ticks -lt 0) {
        if (!(Test-ButtonCenter $rows[-1]) -or (Test-ButtonCenter $rows[0])) { throw 'Did not reach last mod' }
    } elseif (!(Test-ButtonCenter $rows[0]) -or $rows[0].Current.BoundingRectangle.Y -ne $firstY) {
        throw 'Did not return to first mod'
    }
}
Write-Host 'PASS installed 4.0.2 WebView2, 40 mod fixtures, selection and button positions invariant at middle, end and top'
