"""Verify the isolated Windows helper's safety seed using the real application.

No claim is made that these Linux checks execute PowerShell 5.1 or its EXE.
"""
import base64
from contextlib import closing
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from main import App


SCRIPT = Path(__file__).resolve().parents[1] / "tools/Invoke-PackImportAcceptance.ps1"
POWERSHELL = (os.environ.get("BLOCKHARBOR_TEST_POWERSHELL")
              or shutil.which("powershell.exe") or shutil.which("pwsh"))


def safety_seed():
    source = SCRIPT.read_text(encoding="utf-8-sig")
    encoded = re.findall(r"\$seedBase64 = '([A-Za-z0-9+/=]+)'", source)
    if len(encoded) != 1:
        raise AssertionError("The helper must contain exactly one safety seed")
    data = gzip.decompress(base64.b64decode(encoded[0], validate=True))
    digest = re.search(r"\$digest -cne '([a-f0-9]{64})'", source).group(1)
    if len(data) != 12288 or hashlib.sha256(data).hexdigest() != digest:
        raise AssertionError("Safety seed does not match its bounded length/hash")
    return data


class PackImportAcceptanceSeedTests(unittest.TestCase):
    def test_settings_only_database_with_explicit_safe_defaults(self):
        self.assertTrue(SCRIPT.read_bytes().startswith(b"\xef\xbb\xbf"), "Cyrillic requires a BOM in Windows PowerShell 5.1")
        with tempfile.TemporaryDirectory(prefix="bh-acceptance-seed-") as temporary:
            database = Path(temporary) / "settings.sqlite3"
            database.write_bytes(safety_seed())
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [("settings",)])
                self.assertEqual(dict(db.execute("SELECT key, value FROM settings")), {
                    "autoUpdate": "0", "checkUpdatesOnStart": "0", "steamAutoStart": "0",
                    "mode": "local", "nickname": "BHImportTest", "memory": "4096", "starterPending": "0",
                })

    def test_real_app_does_not_create_starter_or_start_optional_services(self):
        with tempfile.TemporaryDirectory(prefix="bh-acceptance-app-") as temporary:
            root = Path(temporary)
            (root / "settings.sqlite3").write_bytes(safety_seed())
            app = App(root)
            try:
                app.initialize_first_run()
                self.assertEqual(app.store.all(), [])
                self.assertEqual(app.store.get("mode"), "local")
                self.assertFalse(app.updates.automatic_enabled())
                with patch("main.friends.start_background") as steam, patch.object(app.updates, "_spawn") as worker:
                    app.start_steam()
                    app.updates.start_auto()
                    steam.assert_not_called()
                    worker.assert_not_called()
            finally:
                app.close()


@unittest.skipUnless(POWERSHELL, "PowerShell is unavailable; set BLOCKHARBOR_TEST_POWERSHELL")
class PackImportAcceptanceProtocolTests(unittest.TestCase):
    """Run the actual helper's case selection and receipt writer, without an EXE.

    A portable PowerShell can verify this protocol on Linux. It does not verify
    Windows path/process APIs, WebView, PowerShell 5.1 or Minecraft acceptance.
    """

    def run_powershell(self, body):
        prefix = r"""
param([string]$SourcePath, [string]$FixtureRoot)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($SourcePath, [Text.Encoding]::UTF8)
$tokens = $null
$parseErrors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw 'Acceptance helper has parse errors' }
foreach ($functionName in @('Get-CaseAvailability', 'Save-Receipt')) {
    $nodes = @($ast.FindAll({
        param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $functionName
    }, $true))
    if ($nodes.Count -ne 1) { throw 'Missing unique acceptance function' }
    Invoke-Expression $nodes[0].Extent.Text
}
$cases = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $node.Left.VariablePath.UserPath -eq 'bhCases'
}, $true))
if ($cases.Count -ne 1) { throw 'Missing unique actual case list' }
Invoke-Expression $cases[0].Extent.Text
$bhRoot = $FixtureRoot
$bhUtf8 = New-Object Text.UTF8Encoding($false)
function In-TestRoot([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($bhRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::Ordinal)) {
        throw 'Receipt fixture escaped its temporary root'
    }
    return $full
}
"""
        with tempfile.TemporaryDirectory(prefix="bh-acceptance-protocol-") as temporary:
            # Python can receive an 8.3 TEMP path on Windows while PowerShell
            # expands it. Give both sides the same canonical fixture root.
            root = Path(temporary).resolve()
            script = root / "acceptance-protocol.ps1"
            script.write_text(prefix + body, encoding="utf-8-sig")
            result = subprocess.run(
                [POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-SourcePath", str(SCRIPT), "-FixtureRoot", str(root)],
                capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return json.loads(result.stdout.lstrip("\ufeff"))

    def test_no_key_preview_is_observable_but_does_not_confirm_import_or_menu(self):
        value = self.run_powershell(r"""
$bhCfKey = $false
$formats = @('blockharbor', 'modrinth', 'curseforge')
$observed = @($bhCases | Where-Object { $_.format -eq 'curseforge' } | ForEach-Object {
    $availability = Get-CaseAvailability $_ $bhCfKey $formats
    @{id=$_.id; ask=$availability.ask; status=$availability.status; reason=$availability.reason}
})
$initializers = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $node.Left.VariablePath.UserPath -eq 'bhReceipt' -and
    $node.Right.Extent.Text.StartsWith('[ordered]@{')
}, $true))
if ($initializers.Count -ne 1) { throw 'Missing unique actual receipt initializer' }
$bhExeHash = 'a' * 64
$ExpectedSha256 = ''
$bhInputs = @()
Invoke-Expression $initializers[0].Extent.Text
foreach ($record in $bhReceipt['checks']) {
    if ($record.id -notin @('curseforge_import', 'curseforge_menu')) {
        $record.status='PASS'; $record.reason='operator-observation'
    }
}
Save-Receipt
$first = [IO.File]::ReadAllText((Join-Path $bhRoot 'receipt.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
# Exercise the actual replacement path as a subsequent answer would do.
$bhReceipt['checks'][0].status='FAIL'
Save-Receipt
$second = [IO.File]::ReadAllText((Join-Path $bhRoot 'receipt.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
@{availability=$observed; after_preview_pass=$first; after_failure=$second} | ConvertTo-Json -Depth 12 -Compress
""")
        availability = {case["id"]: case for case in value["availability"]}
        self.assertEqual(set(availability), {
            "curseforge_preview_without_key", "curseforge_import", "curseforge_menu",
        })
        self.assertTrue(availability["curseforge_preview_without_key"]["ask"])
        self.assertEqual(availability["curseforge_preview_without_key"]["status"], "NOT_RUN")
        for name in ("curseforge_import", "curseforge_menu"):
            self.assertFalse(availability[name]["ask"])
            self.assertEqual(availability[name]["status"], "BLOCKED")
        receipt = value["after_preview_pass"]
        self.assertEqual(receipt["overall"], "BLOCKED")
        self.assertEqual(set(receipt["unconfirmed"]), {"curseforge_import", "curseforge_menu"})
        self.assertEqual({case["id"]: case["status"] for case in receipt["checks"]}[
            "curseforge_preview_without_key"], "PASS")
        self.assertEqual(value["after_failure"]["overall"], "FAIL")

    def test_preview_without_key_stays_not_run_when_key_or_fixture_prevents_that_scenario(self):
        value = self.run_powershell(r"""
$preview = @($bhCases | Where-Object { $_.id -eq 'curseforge_preview_without_key' })
$import = @($bhCases | Where-Object { $_.id -eq 'curseforge_import' })
if ($preview.Count -ne 1 -or $import.Count -ne 1) { throw 'Missing distinct CurseForge cases' }
@{
    configured=(Get-CaseAvailability $preview[0] $true @('curseforge'));
    missing_fixture=(Get-CaseAvailability $preview[0] $false @('modrinth'));
    configured_import=(Get-CaseAvailability $import[0] $true @('curseforge'));
    configured_import_without_fixture=(Get-CaseAvailability $import[0] $true @('modrinth'))
} | ConvertTo-Json -Depth 6 -Compress
""")
        for name, reason in (("configured", "curseforge-key-configured"),
                             ("missing_fixture", "format-fixture-not-supplied"),
                             ("configured_import_without_fixture", "format-fixture-not-supplied")):
            self.assertFalse(value[name]["ask"])
            self.assertEqual(value[name]["status"], "NOT_RUN")
            self.assertEqual(value[name]["reason"], reason)
        self.assertTrue(value["configured_import"]["ask"])
        self.assertEqual(value["configured_import"]["status"], "NOT_RUN")
        self.assertFalse(value["configured"]["applicable"])
        self.assertTrue(value["missing_fixture"]["applicable"])
        self.assertTrue(value["configured_import_without_fixture"]["applicable"])

    def test_configured_key_excludes_only_the_opposite_mode_from_overall_receipt(self):
        value = self.run_powershell(r"""
$bhCfKey = $true
$formats = @('blockharbor', 'modrinth', 'curseforge')
$initializers = @($ast.FindAll({
    param($node)
    $node -is [Management.Automation.Language.AssignmentStatementAst] -and
    $node.Left -is [Management.Automation.Language.VariableExpressionAst] -and
    $node.Left.VariablePath.UserPath -eq 'bhReceipt' -and
    $node.Right.Extent.Text.StartsWith('[ordered]@{')
}, $true))
if ($initializers.Count -ne 1) { throw 'Missing unique actual receipt initializer' }
$bhExeHash = 'b' * 64
$ExpectedSha256 = ''
$bhInputs = @()
Invoke-Expression $initializers[0].Extent.Text
foreach ($record in $bhReceipt['checks']) {
    if ($record.applicable) { $record.status='PASS'; $record.reason='operator-observation' }
}
Save-Receipt
[IO.File]::ReadAllText((Join-Path $bhRoot 'receipt.json'), [Text.Encoding]::UTF8)
""")
        self.assertEqual(value["overall"], "MANUAL_PASS")
        self.assertEqual(value["unconfirmed"], [])
        self.assertEqual(value["not_applicable"], ["curseforge_preview_without_key"])
        records = {case["id"]: case for case in value["checks"]}
        preview = records["curseforge_preview_without_key"]
        self.assertEqual(preview["status"], "NOT_RUN")
        self.assertFalse(preview["applicable"])
        self.assertEqual(preview["reason"], "curseforge-key-configured")
        for name in ("curseforge_import", "curseforge_menu"):
            self.assertEqual(records[name]["status"], "PASS")
            self.assertTrue(records[name]["applicable"])


if __name__ == "__main__":
    unittest.main()
