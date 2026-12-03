"""Execute the real PowerShell UI control statements with harmless adapters.

These checks cover runtime variable binding and the report protocol. They do
not pretend to execute Win32, UI Automation, or Windows performance acceptance.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tools.windows_perf.report import validate_sample


SOURCE = Path(__file__).resolve().parents[1] / "tools/windows_perf/Measure-LauncherUI.ps1"
RUNNER = SOURCE.with_name("Invoke-BlockHarborBenchmark.ps1")
POWERSHELL = (os.environ.get("BLOCKHARBOR_TEST_POWERSHELL")
              or shutil.which("powershell.exe") or shutil.which("pwsh"))
PREFIX = r"""
param([string]$SourcePath, [string]$FixtureRoot, [string]$PythonExecutable)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($SourcePath, [Text.Encoding]::UTF8)
$tokens = $null
$parseErrors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw 'UI source has parse errors' }
"""
CHILD_FUNCTIONS = r"""
foreach ($functionName in @('Assert-PlainPath', 'Assert-InSuite', 'Quote-Argument', 'Invoke-Child')) {
    $nodes = @($ast.FindAll({
        param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $functionName
    }, $true))
    if ($nodes.Count -ne 1) { throw 'Missing unique runner function' }
    Invoke-Expression $nodes[0].Extent.Text
}
$SuiteRoot = Join-Path $FixtureRoot 'suite'
$caseRoot = Join-Path $SuiteRoot 'case'
$null = [IO.Directory]::CreateDirectory($caseRoot)
$Nonce = 'a' * 32
$Utf8 = New-Object Text.UTF8Encoding($false)
$warningTexts = New-Object 'Collections.Generic.List[string]'
"""


@unittest.skipUnless(POWERSHELL, "PowerShell is unavailable; set BLOCKHARBOR_TEST_POWERSHELL")
class WindowsPerfUIRuntimeTests(unittest.TestCase):
    def run_powershell(self, body, *, source=SOURCE, fixtures=None):
        with tempfile.TemporaryDirectory() as temp:
            # Resolve Windows 8.3 TEMP aliases before the actual runner applies
            # its unchanged containment checks to PowerShell-generated paths.
            root = Path(temp).resolve()
            script = root / "ui-runtime-contract.ps1"
            script.write_text(PREFIX + body, encoding="utf-8-sig")
            for name, content in (fixtures or {}).items():
                (root / name).write_text(content, encoding="utf-8")
            result = subprocess.run(
                [POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-SourcePath", str(source),
                 "-FixtureRoot", str(root), "-PythonExecutable", sys.executable],
                capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return json.loads(result.stdout.lstrip("\ufeff"))

    def test_real_startup_click_block_executes_without_rebinding_automatic_home(self):
        value = self.run_powershell(r"""
$starts = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $node.Left.VariablePath.UserPath -ne 'null' -and $node.Right.Extent.Text -eq "Wait-UI 'home'"
}, $true))
$ends = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left.Extent.Text -eq '$report.metrics.click_roundtrip_ms'
}, $true))
if ($starts.Count -ne 1 -or $ends.Count -ne 1) { throw 'Cannot isolate the actual startup click block' }
$body = $source.Substring($starts[0].Extent.StartOffset, $ends[0].Extent.EndOffset - $starts[0].Extent.StartOffset)
$calls = New-Object 'Collections.Generic.List[string]'
$homeBefore = $HOME
$timer = [Diagnostics.Stopwatch]::StartNew()
$report = @{metrics=@{home_observed_ms=$null; first_click_accepted_ms=$null; home_responsive_ms=$null; click_roundtrip_ms=$null}}
function Wait-UI([string]$Operation) { $calls.Add('wait:' + $Operation); return @{operation=$Operation} }
function Click-UI($Target) { $calls.Add('click:' + $Target.operation); return $true }
function Elapsed-Ms { return [Math]::Round($timer.Elapsed.TotalMilliseconds, 3) }
Invoke-Expression $body
@{calls=@($calls.ToArray()); home_unchanged=($HOME -ceq $homeBefore); metrics=$report.metrics} | ConvertTo-Json -Depth 6 -Compress
""")
        self.assertEqual(value["calls"], ["wait:home", "click:home", "wait:settings", "click:settings", "wait:home"])
        self.assertTrue(value["home_unchanged"])
        self.assertTrue(all(number is not None and number >= 0 for number in value["metrics"].values()))

    def test_actual_ui_report_initializer_matches_reporter_metric_protocol(self):
        value = self.run_powershell(r"""
$nodes = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $node.Left.VariablePath.UserPath -eq 'report'
}, $true))
if ($nodes.Count -ne 1) { throw 'Expected one actual report initializer' }
$Scenario = 'startup-cold'
$ProbePreparationResponsiveness = $false
Invoke-Expression $nodes[0].Extent.Text
$report['variant'] = 'baseline'
$report['repetition'] = 1
$report['comparison_key'] = $null
$report | ConvertTo-Json -Depth 10 -Compress
""")
        checked = validate_sample(value)
        self.assertIn("play_click_from_process_ms", checked["metrics"])
        self.assertNotIn("play_click_ms_from_process", value["metrics"])
        self.assertTrue(all(number is None for number in checked["metrics"].values()))

    def test_error_diagnostic_excludes_exception_text_targets_and_unbounded_identifiers(self):
        value = self.run_powershell(r"""
$functions = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-SafeProbeError'
}, $true))
if ($functions.Count -ne 1) { throw 'Expected one actual bounded diagnostic function' }
Invoke-Expression $functions[0].Extent.Text
$secret = 'C:\private\account --accessToken=do-not-export'
$exception = [InvalidOperationException]::new($secret)
$record = [Management.Automation.ErrorRecord]::new($exception, ($secret * 30), [Management.Automation.ErrorCategory]::InvalidOperation, $secret)
Get-SafeProbeError $record | ConvertTo-Json -Compress
""")
        self.assertEqual(set(value), {"exception_type", "error_id", "category", "script_line"})
        self.assertEqual(value["exception_type"], "System.InvalidOperationException")
        self.assertEqual(value["error_id"], "unclassified")
        self.assertEqual(value["category"], "InvalidOperation")
        self.assertEqual(value["script_line"], 0)
        self.assertNotIn("private", json.dumps(value))
        self.assertNotIn("accessToken", json.dumps(value))

    def test_actual_child_runner_keeps_exit_pipeline_environment_and_local_stderr_bounded(self):
        value = self.run_powershell(CHILD_FUNCTIONS + r"""
$env:JAVA_HOME = 'parent-java-fixture'
$env:PYTHONPATH = 'parent-python-fixture'
$environmentBefore = [Environment]::GetEnvironmentVariables()
$helper = Join-Path $FixtureRoot 'benign helper.py'
$observedPath = Join-Path $caseRoot 'observed.json'
$values = @(Invoke-Child $PythonExecutable @('-B', $helper, $observedPath) $caseRoot -AllowFailure 3>&1 | ForEach-Object {
    if ($_ -is [Management.Automation.WarningRecord]) { $warningTexts.Add($_.Message) } else { $_ }
})
$child = [IO.File]::ReadAllText($observedPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
$allOwned = $true
foreach ($entry in $child.environment.PSObject.Properties) {
    if (-not $entry.Value.StartsWith($SuiteRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { $allOwned = $false }
}
$persisted = @([IO.Directory]::GetFiles($SuiteRoot, '*', [IO.SearchOption]::AllDirectories))
$environmentAfter = [Environment]::GetEnvironmentVariables()
$environmentUnchanged = $environmentBefore.Count -eq $environmentAfter.Count
foreach ($key in $environmentBefore.Keys) {
    if ($environmentBefore[$key] -cne $environmentAfter[$key]) { $environmentUnchanged = $false }
}
@{values=$values; value_is_int=($values.Count -eq 1 -and $values[0] -is [int]); warnings=@($warningTexts.ToArray());
  parent_unchanged=$environmentUnchanged;
  child_paths_owned=$allOwned; child_java=$child.java_home; child_python=$child.python_path;
  persisted_files=@($persisted | ForEach-Object {[IO.Path]::GetFileName($_)})} | ConvertTo-Json -Depth 6 -Compress
""", source=RUNNER, fixtures={"benign helper.py": """
import json, os, pathlib, sys
names = ('LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR','GOCACHE','GOMODCACHE','GOTMPDIR')
pathlib.Path(sys.argv[1]).write_text(json.dumps({'environment': {name:os.environ[name] for name in names},
    'java_home':os.environ.get('JAVA_HOME'), 'python_path':os.environ.get('PYTHONPATH')}), encoding='utf-8')
sys.stderr.write('not-persisted-prefix-' + 'x' * 5000 + '-local-stderr-tail\\n')
raise SystemExit(7)
"""})
        self.assertEqual(value["values"], [7])
        self.assertTrue(value["value_is_int"])
        self.assertTrue(value["parent_unchanged"])
        self.assertTrue(value["child_paths_owned"])
        self.assertIsNone(value["child_java"])
        self.assertIsNone(value["child_python"])
        self.assertEqual(value["persisted_files"], ["observed.json"])
        self.assertEqual(len(value["warnings"]), 1)
        self.assertLessEqual(len(value["warnings"][0]), 4030)
        self.assertTrue(value["warnings"][0].endswith("-local-stderr-tail"))
        self.assertNotIn("not-persisted-prefix", value["warnings"][0])

    def test_child_runner_returns_before_owned_descendant_closes_inherited_stderr(self):
        value = self.run_powershell(CHILD_FUNCTIONS + r"""
$helper = Join-Path $FixtureRoot 'retained-pipe.py'
$stopPath = Join-Path $caseRoot 'release-child'
$donePath = Join-Path $caseRoot 'child-done'
$watch = [Diagnostics.Stopwatch]::StartNew()
try {
    $values = @(Invoke-Child $PythonExecutable @('-B', $helper, 'parent', $caseRoot) $caseRoot -AllowFailure 3>&1 | ForEach-Object {
        if ($_ -is [Management.Automation.WarningRecord]) { $warningTexts.Add($_.Message) } else { $_ }
    })
    $elapsed = $watch.Elapsed.TotalMilliseconds
    $retainedAtReturn = (Test-Path -LiteralPath (Join-Path $caseRoot 'child-ready')) -and -not (Test-Path -LiteralPath $donePath)
} finally {
    # This file releases only the benign descendant created by this fixture.
    # Its own hard deadline is a fallback; no process is killed by PID or name.
    [IO.File]::WriteAllText($stopPath, 'release', $Utf8)
    $cleanup = [Diagnostics.Stopwatch]::StartNew()
    while ((Test-Path -LiteralPath (Join-Path $caseRoot 'child-ready')) -and -not (Test-Path -LiteralPath $donePath) -and $cleanup.Elapsed.TotalSeconds -lt 5) {
        Start-Sleep -Milliseconds 25
    }
}
@{values=$values; elapsed_ms=$elapsed; child_still_retained_pipe=$retainedAtReturn;
  warnings=@($warningTexts.ToArray()); child_finished=(Test-Path -LiteralPath $donePath)} | ConvertTo-Json -Depth 6 -Compress
""", source=RUNNER, fixtures={"retained-pipe.py": """
import pathlib, subprocess, sys, time
root = pathlib.Path(sys.argv[2])
if sys.argv[1] == 'child':
    (root/'child-ready').write_text('ready')
    deadline=time.monotonic()+10
    while not (root/'release-child').exists() and time.monotonic()<deadline:
        time.sleep(0.02)
    (root/'child-done').write_text('done')
else:
    subprocess.Popen([sys.executable, '-B', __file__, 'child', str(root)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=None)
    deadline=time.monotonic()+3
    while not (root/'child-ready').exists() and time.monotonic()<deadline:
        time.sleep(0.01)
    if not (root/'child-ready').exists(): raise SystemExit(8)
    sys.stderr.write('parent exited; owned child still holds stderr\\n')
    raise SystemExit(7)
"""})
        self.assertEqual(value["values"], [7])
        self.assertTrue(value["child_still_retained_pipe"])
        self.assertLess(value["elapsed_ms"], 5000)
        self.assertTrue(value["child_finished"])
        self.assertTrue(any("error stream closed" in warning for warning in value["warnings"]))


if __name__ == "__main__":
    unittest.main()
