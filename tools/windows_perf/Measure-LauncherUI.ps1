#requires -Version 5.1
<#
Measures the actual EXE without modifying its payload or using HTTP readiness as
proof of a responsive page. Run through Invoke-BlockHarborBenchmark.ps1.

The UI Automation provider runs in a separate, prestarted MTA process. An
unresponsive provider has a deadline and cannot stall the supervising process.
Only this sample's descendant windows receive input or a graceful WM_CLOSE.
No process is killed by name; a game is never started by an API shortcut.
#>
[CmdletBinding()]
param(
    [string]$Exe,
    [string]$CaseRoot,
    [string]$DataRoot,
    [string]$LocalRoot,
    [string]$ReportPath,
    [string]$Nonce,
    [ValidateSet('startup-cold', 'startup-warm', 'play-installed', 'play-first-prepare')]
    [string]$Scenario = 'startup-cold',
    [ValidateRange(20, 7200)]
    [int]$TimeoutSeconds = 180,
    [switch]$ProbePreparationResponsiveness,
    [switch]$UiWorker
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)

function Get-SafeProbeError($Record) {
    # Exception messages, source text and command arguments can contain paths or
    # credentials. Retain only bounded type/identifier metadata and a line number.
    $typeName = [string]$Record.Exception.GetType().FullName
    if ($typeName -cnotmatch '^[A-Za-z0-9._+`]{1,160}$') { $typeName = 'unclassified' }
    $errorId = [string]$Record.FullyQualifiedErrorId
    if ($errorId -cnotmatch '^[A-Za-z0-9._,+:-]{1,160}$') { $errorId = 'unclassified' }
    $categoryName = [string]$Record.CategoryInfo.Category
    if ($categoryName -cnotmatch '^[A-Za-z]{1,64}$') { $categoryName = 'NotSpecified' }
    $lineNumber = 0
    if ($null -ne $Record.InvocationInfo) { $lineNumber = [Math]::Max(0, [int]$Record.InvocationInfo.ScriptLineNumber) }
    return @{exception_type=$typeName; error_id=$errorId; category=$categoryName; script_line=$lineNumber}
}

# No input or process-control operations are available in the UIA worker.
if ($UiWorker) {
    try {
        [Console]::InputEncoding = $utf8
        [Console]::OutputEncoding = $utf8
        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes
        Add-Type -AssemblyName WindowsBase
        [Console]::Out.WriteLine('{"ready":true}')
        while ($null -ne ($line = [Console]::In.ReadLine())) {
            if ($line.Length -gt 2048) { throw 'worker-request-too-large' }
            try {
                $request = $line | ConvertFrom-Json
                if ($request.op -notin @('home', 'settings', 'play', 'steam-compatibility')) { throw 'invalid-worker-operation' }
                $element = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$request.hwnd)
                if ($null -eq $element -or $element.Current.ProcessId -ne [int]$request.pid) {
                    throw 'uia-owner-mismatch'
                }
                $textName = if ($request.op -eq 'settings') { 'Запуск Minecraft' } elseif ($request.op -eq 'steam-compatibility') { 'Игра без подключения через Steam' } else { 'Игровая панель' }
                $buttonName = if ($request.op -eq 'home') { 'Настройки' } elseif ($request.op -eq 'settings') { 'Главная' } elseif ($request.op -eq 'steam-compatibility') { 'Продолжить без Steam' } else { 'Играть' }
                $textCondition = [System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@(
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, $textName),
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::IsOffscreenProperty, $false)
                ))
                $text = $element.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $textCondition)
                $buttonCondition = [System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@(
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, $buttonName),
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button),
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::IsEnabledProperty, $true),
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::IsOffscreenProperty, $false)
                ))
                $buttons = $element.FindAll([System.Windows.Automation.TreeScope]::Descendants, $buttonCondition)
                $preparationCondition = [System.Windows.Automation.AndCondition]::new([System.Windows.Automation.Condition[]]@(
                    [System.Windows.Automation.OrCondition]::new([System.Windows.Automation.Condition[]]@(
                        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, 'Подготовка сборки'),
                        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty, 'Загрузка файлов')
                    )),
                    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::IsOffscreenProperty, $false)
                ))
                $preparation = $element.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $preparationCondition)
                $answer = @{ok = $true; found = $false; button_count = $buttons.Count; preparing = ($null -ne $preparation)}
                if ($null -ne $text -and $buttons.Count -eq 1) {
                    $bounds = $buttons.Item(0).Current.BoundingRectangle
                    if (-not $bounds.IsEmpty -and $bounds.Width -ge 8 -and $bounds.Height -ge 8) {
                        $answer.found = $true
                        $answer.x = $bounds.Left + $bounds.Width / 2
                        $answer.y = $bounds.Top + $bounds.Height / 2
                    }
                }
                [Console]::Out.WriteLine(($answer | ConvertTo-Json -Compress))
            } catch [System.Windows.Automation.ElementNotAvailableException] {
                [Console]::Out.WriteLine('{"ok":true,"found":false,"button_count":0,"preparing":false}')
            } catch {
                [Console]::Out.WriteLine((@{ok=$false; reason='uia-provider-unavailable';
                    diagnostic=(Get-SafeProbeError $_)} | ConvertTo-Json -Depth 4 -Compress))
            }
        }
        exit 0
    } catch {
        [Console]::Out.WriteLine((@{ready=$false; reason='uia-worker-unavailable';
            diagnostic=(Get-SafeProbeError $_)} | ConvertTo-Json -Depth 4 -Compress))
        exit 2
    }
}

function Stop-Measurement([string]$Code) {
    $script:FailureCode = $Code
    throw [System.InvalidOperationException]::new($Code)
}

function Full-Path([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value) -or -not [IO.Path]::IsPathRooted($Value)) {
        Stop-Measurement 'absolute-path-required'
    }
    $normal = [IO.Path]::GetFullPath($Value).TrimEnd([char[]]@('\', '/'))
    # A local benchmark must not silently target a device, UNC share, ADS or
    # a Win32 alias ending in dots/spaces. Those also weaken path ownership.
    if ($normal -cnotmatch '^[A-Za-z]:\\' -or $normal.Substring(2).Contains(':')) {
        Stop-Measurement 'ordinary-local-drive-path-required'
    }
    foreach ($part in $normal.Substring(3).Split([char]'\')) {
        if ([string]::IsNullOrEmpty($part) -or $part -match '[<>"|?*\x00-\x1f]' -or
            $part.EndsWith('.') -or $part.EndsWith(' ') -or
            $part -match '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            Stop-Measurement 'noncanonical-windows-path-refused'
        }
    }
    return $normal
}

function Within([string]$Child, [string]$Parent) {
    return $Child.StartsWith($Parent + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)
}

function No-Reparse([string]$Path) {
    $current = $Path
    while (-not [string]::IsNullOrEmpty($current)) {
        # Get-Item inspects a dangling link itself; Test-Path can hide it by
        # returning false for the missing target. Other I/O errors fail closed.
        $item = $null
        try { $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop }
        catch [System.Management.Automation.ItemNotFoundException] { }
        if ($null -ne $item) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                Stop-Measurement 'reparse-path-refused'
            }
        }
        $parent = [IO.Path]::GetDirectoryName($current)
        if ($parent -eq $current) { break }
        $current = $parent
    }
}

function Read-Ownership([string]$Root, [string]$Kind) {
    $path = Join-Path $Root '.blockharbor-benchmark-root.json'
    No-Reparse $path
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Stop-Measurement 'ownership-marker-missing' }
    if ((Get-Item -LiteralPath $path).Length -gt 16384) { Stop-Measurement 'ownership-marker-too-large' }
    $marker = [IO.File]::ReadAllText($path, $utf8) | ConvertFrom-Json
    if ($marker.format -ne 1 -or $marker.purpose -cne 'blockharbor-windows-performance' -or
        $marker.kind -cne $Kind -or $marker.nonce -cne $Nonce -or
        -not (Full-Path $marker.root).Equals($Root, [StringComparison]::OrdinalIgnoreCase)) {
        Stop-Measurement 'ownership-marker-mismatch'
    }
    return $marker
}

$script:NextStopCheckMs = 0.0
function Check-StopRequest {
    # The supervisor cancels cooperatively. Limit observation overhead while
    # still noticing a request within 250 ms between bounded UIA calls.
    if ($null -ne $timer) {
        if ($timer.Elapsed.TotalMilliseconds -lt $script:NextStopCheckMs) { return }
        $script:NextStopCheckMs = $timer.Elapsed.TotalMilliseconds + 250
    }
    $path = Join-Path $CaseRoot 'stop.request'
    No-Reparse $path
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return }
    $stream = [IO.File]::Open($path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try {
        $buffer = New-Object byte[] 16385
        $total = 0
        while ($total -lt $buffer.Length) {
            $read = $stream.Read($buffer, $total, $buffer.Length - $total)
            if ($read -eq 0) { break }
            $total += $read
        }
    } finally { $stream.Dispose() }
    if ($total -gt 16384) { Stop-Measurement 'stop-request-too-large' }
    $request = $utf8.GetString($buffer, 0, $total) | ConvertFrom-Json
    if ($null -eq $request.PSObject.Properties['nonce'] -or $request.nonce -cne $Nonce) {
        Stop-Measurement 'invalid-stop-request'
    }
    Stop-Measurement 'outer-cancellation-requested'
}

$script:FailureCode = 'preflight-failed'
$safeReport = $false
$launcher = $null
$worker = $null
$owned = $null
$window = $null
$timer = $null
$savedTemp = $null
$report = [ordered]@{
    schema = 1
    scenario = $Scenario
    status = 'unavailable'
    measurement_kind = 'windows-exe-ui'
    method = 'owned-native-click-settings-home-uia-v1'
    confirmation = 'automatic'
    metrics = [ordered]@{
        process_create_return_ms = $null
        window_visible_ms = $null
        window_registered_ms = $null
        home_observed_ms = $null
        first_click_accepted_ms = $null
        home_responsive_ms = $null
        click_roundtrip_ms = $null
        play_click_from_process_ms = $null
        game_window_visible_after_play_ms = $null
        minecraft_menu_ms = $null
        compatibility_warning_observed_after_play_ms = $null
        compatibility_continue_click_after_play_ms = $null
        preparation_navigation_median_ms = $null
        preparation_navigation_min_ms = $null
        preparation_navigation_max_ms = $null
        payload_verification_ms = $null
        payload_extraction_ms = $null
        data_read_ms = $null
        window_creation_ms = $null
    }
    phase_reasons = @{
        payload_verification_ms = 'Published EXE has no timestamped verification span.'
        payload_extraction_ms = 'Published EXE has no timestamped extraction span.'
        data_read_ms = 'Published EXE has no timestamped application data-read span.'
        window_creation_ms = 'A visible HWND is observed; internal creation duration is unavailable.'
    }
    measurement_notes = @(
        'QPC clock starts immediately before Process.Start of the actual EXE.'
        'UIA helper compilation/startup occurs before the measured launch.'
        'Home readiness requires a real Settings click, destination UIA content, a real Home click and Home content.'
        'UIA observation is an upper bound with 50 ms polling and provider overhead; it is not first-paint telemetry.'
        'No process/window/API readiness substitute is accepted for a completed click roundtrip.'
        'Cold means isolated application/cache directories; operating-system caches are not flushed.'
    )
    reasons = @()
    failure_diagnostic = $null
    worker_diagnostic = $null
    preparation_responsiveness = @{requested = [bool]$ProbePreparationResponsiveness; status = 'not-measured'; completed_probes = 0; incomplete_probes = 0; samples_ms = @(); reasons = @()}
    cleanup = @{graceful = $false; remaining_owned_processes = $null}
}

try {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitProcess) {
        Stop-Measurement 'requires-64-bit-windows-powershell'
    }
    if ($Nonce -cnotmatch '^[0-9a-f]{32}$') { Stop-Measurement 'invalid-ownership-nonce' }
    $Exe = Full-Path $Exe
    $CaseRoot = Full-Path $CaseRoot
    $DataRoot = Full-Path $DataRoot
    $LocalRoot = Full-Path $LocalRoot
    $ReportPath = Full-Path $ReportPath
    foreach ($path in @($Exe, $CaseRoot, $DataRoot, $LocalRoot, $ReportPath)) { No-Reparse $path }
    if (-not (Test-Path -LiteralPath $Exe -PathType Leaf)) { Stop-Measurement 'executable-missing' }
    $case = Read-Ownership $CaseRoot 'case'
    $suiteRoot = Full-Path $case.suiteRoot
    if ($case.caseId -cnotmatch '^[0-9a-f]{32}$' -or -not (Within $CaseRoot $suiteRoot)) {
        Stop-Measurement 'case-outside-owned-suite'
    }
    $null = Read-Ownership $suiteRoot 'suite'
    if (-not (Within $Exe $suiteRoot)) { Stop-Measurement 'executable-outside-owned-suite' }
    foreach ($path in @($DataRoot, $LocalRoot, $ReportPath)) {
        if (-not (Within $path $CaseRoot)) { Stop-Measurement 'sample-path-outside-owned-case' }
    }
    if ($DataRoot.Equals((Join-Path $LocalRoot 'BlockHarbor'), [StringComparison]::OrdinalIgnoreCase)) {
        Stop-Measurement 'data-root-would-enable-real-credential-vault'
    }
    if ($DataRoot.Equals($LocalRoot, [StringComparison]::OrdinalIgnoreCase) -or
        (Within $DataRoot $LocalRoot) -or (Within $LocalRoot $DataRoot)) {
        Stop-Measurement 'data-and-local-roots-must-be-separate'
    }
    if (Test-Path -LiteralPath $ReportPath) { Stop-Measurement 'report-already-exists'
    }
    foreach ($directory in @($DataRoot, $LocalRoot, (Split-Path -Parent $ReportPath))) {
        if (-not (Test-Path -LiteralPath $directory -PathType Container)) {
            Stop-Measurement 'outer-runner-must-create-sample-directories'
        }
    }
    $safeReport = $true
    Check-StopRequest
    $roaming = Join-Path $CaseRoot 'roaming'
    $temporary = Join-Path $CaseRoot 'temporary'
    foreach ($directory in @($roaming, $temporary)) {
        No-Reparse $directory
        $null = [IO.Directory]::CreateDirectory($directory)
    }
    $savedTemp = @{TEMP = $env:TEMP; TMP = $env:TMP; TMPDIR = $env:TMPDIR}
    $env:TEMP = $temporary
    $env:TMP = $temporary
    $env:TMPDIR = $temporary

    # Minimal Win32 observer. Process ownership includes creation times, so a
    # recycled PID or HWND can never receive this sample's input/WM_CLOSE.
    if (-not ('BlockHarborPerf.OwnedNative' -as [type])) {
      Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

namespace BlockHarborPerf {
    public sealed class WindowInfo {
        public long Handle;
        public uint Pid;
        public long Birth;
        public string Kind;
        public string Marker;
    }
    public sealed class OwnedNative {
        [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
        struct Entry {
            public uint Size, Usage, Pid;
            public UIntPtr Heap;
            public uint Module, Threads, Parent;
            public int Priority;
            public uint Flags;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst=260)] public string Name;
        }
        [StructLayout(LayoutKind.Sequential)] struct FileTime { public uint Low, High; }
        [StructLayout(LayoutKind.Sequential)] struct Point { public int X, Y; public Point(int x,int y) { X=x;Y=y; } }
        [StructLayout(LayoutKind.Sequential)] struct Rect { public int Left, Top, Right, Bottom; }
        [StructLayout(LayoutKind.Sequential)] struct Mouse {
            public int X,Y; public uint Data,Flags,Time; public UIntPtr Extra;
        }
        [StructLayout(LayoutKind.Explicit)] struct InputData { [FieldOffset(0)] public Mouse Mouse; }
        [StructLayout(LayoutKind.Sequential)] struct Input { public uint Type; public InputData Data; }
        delegate bool EnumWindow(IntPtr hwnd,IntPtr arg);
        delegate int EnumProperty(IntPtr hwnd,IntPtr name,IntPtr data,IntPtr arg);
        [DllImport("kernel32.dll",SetLastError=true)] static extern IntPtr CreateToolhelp32Snapshot(uint flags,uint pid);
        [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] static extern bool Process32FirstW(IntPtr h,ref Entry e);
        [DllImport("kernel32.dll",CharSet=CharSet.Unicode)] static extern bool Process32NextW(IntPtr h,ref Entry e);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
        [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access,bool inherit,uint pid);
        [DllImport("kernel32.dll")] static extern bool GetProcessTimes(IntPtr h,out FileTime created,out FileTime ended,out FileTime kernel,out FileTime user);
        [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr h,out uint code);
        [DllImport("user32.dll")] static extern bool EnumWindows(EnumWindow visit,IntPtr arg);
        [DllImport("user32.dll")] static extern bool IsWindow(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hwnd);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
        [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassNameW(IntPtr hwnd,StringBuilder value,int length);
        [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int EnumPropsExW(IntPtr hwnd,EnumProperty visit,IntPtr arg);
        [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern IntPtr GetPropW(IntPtr hwnd,string name);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hwnd,out Rect rect);
        [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Point point);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr hwnd,uint flags);
        [DllImport("user32.dll")] static extern uint SendInput(uint count,Input[] inputs,int size);
        [DllImport("user32.dll")] static extern int GetSystemMetrics(int index);
        [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
        [DllImport("user32.dll")] static extern bool PostMessageW(IntPtr hwnd,uint message,IntPtr wparam,IntPtr lparam);
        [DllImport("user32.dll")] static extern IntPtr OpenInputDesktop(uint flags,bool inherit,uint access);
        [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
        [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);
        readonly Dictionary<uint,long> known=new Dictionary<uint,long>();
        readonly uint root;
        readonly long rootBirth;
        public OwnedNative(int pid) {
            root=checked((uint)pid); rootBirth=Birth(root);
            if(rootBirth==0) throw new InvalidOperationException("root-process-unavailable");
            known[root]=rootBirth;
        }
        public static bool Interactive() {
            IntPtr desktop=OpenInputDesktop(0,false,1);
            if(desktop==IntPtr.Zero) return false;
            CloseDesktop(desktop);
            try { SetThreadDpiAwarenessContext(new IntPtr(-4)); } catch(EntryPointNotFoundException) { return false; }
            return GetSystemMetrics(0)>=640 && GetSystemMetrics(1)>=480;
        }
        static long Birth(uint pid) {
            IntPtr h=OpenProcess(0x1000,false,pid);
            if(h==IntPtr.Zero) return 0;
            try {
                uint exit; FileTime c,e,k,u;
                if(!GetExitCodeProcess(h,out exit)||exit!=259||!GetProcessTimes(h,out c,out e,out k,out u)) return 0;
                return ((long)c.High<<32)|c.Low;
            } finally { CloseHandle(h); }
        }
        bool Owned(uint pid) { long b;return known.TryGetValue(pid,out b)&&b!=0&&Birth(pid)==b; }
        public void Refresh() {
            IntPtr h=CreateToolhelp32Snapshot(2,0);
            if(h==new IntPtr(-1)) throw new InvalidOperationException("process-snapshot-unavailable");
            var rows=new List<Entry>();
            try { Entry e=new Entry();e.Size=(uint)Marshal.SizeOf(typeof(Entry));bool next=Process32FirstW(h,ref e);
                while(next){rows.Add(e);next=Process32NextW(h,ref e);} }
            finally {CloseHandle(h);}
            for(int depth=0;depth<32;depth++) {
                bool changed=false;
                foreach(Entry e in rows) {
                    if(known.ContainsKey(e.Pid)||!Owned(e.Parent))continue;
                    long b=Birth(e.Pid),parent=known[e.Parent];
                    if(b>=parent&&b>=rootBirth){known[e.Pid]=b;changed=true;}
                }
                if(!changed)break;
            }
        }
        static string Kind(IntPtr hwnd) { var b=new StringBuilder(128);GetClassNameW(hwnd,b,b.Capacity);return b.ToString(); }
        static string Marker(IntPtr hwnd) {
            string result=null;
            EnumProperty visit=delegate(IntPtr w,IntPtr n,IntPtr d,IntPtr a) {
                if(n.ToInt64()>65535&&d==new IntPtr(1)) {
                    string value=Marshal.PtrToStringUni(n);
                    if(Regex.IsMatch(value??"",@"^BlockHarbor\.frame\.[a-f0-9]{24}$"))result=value;
                }
                return 1;
            };
            EnumPropsExW(hwnd,visit,IntPtr.Zero);return result;
        }
        public WindowInfo[] Windows(bool game) {
            Refresh();var result=new List<WindowInfo>();
            EnumWindow visit=delegate(IntPtr hwnd,IntPtr _) {
                uint pid;GetWindowThreadProcessId(hwnd,out pid);
                if(!Owned(pid)||!IsWindowVisible(hwnd)||IsIconic(hwnd))return true;
                string kind=Kind(hwnd);
                if(game) {
                    if(kind!="GLFW30")return true;
                    try { using(var p=Process.GetProcessById((int)pid)) {
                        if(p.ProcessName!="java"&&p.ProcessName!="javaw")return true;
                    }} catch {return true;}
                } else if(kind!="Chrome_WidgetWin_1"&&kind!="BlockHarborWindow")return true;
                result.Add(new WindowInfo {Handle=hwnd.ToInt64(),Pid=pid,Birth=known[pid],Kind=kind,Marker=Marker(hwnd)});
                return true;
            };
            EnumWindows(visit,IntPtr.Zero);return result.ToArray();
        }
        public bool Valid(WindowInfo w,bool requireMarker) {
            if(w==null)return false;IntPtr hwnd=new IntPtr(w.Handle);uint pid;GetWindowThreadProcessId(hwnd,out pid);
            return IsWindow(hwnd)&&Owned(pid)&&pid==w.Pid&&Birth(pid)==w.Birth&&Kind(hwnd)==w.Kind&&
                (!requireMarker||(!String.IsNullOrEmpty(w.Marker)&&GetPropW(hwnd,w.Marker)==new IntPtr(1)));
        }
        public bool Focus(WindowInfo w) {
            if(!Valid(w,true)||!IsWindowVisible(new IntPtr(w.Handle))||IsIconic(new IntPtr(w.Handle)))return false;
            SetForegroundWindow(new IntPtr(w.Handle));return GetForegroundWindow()==new IntPtr(w.Handle);
        }
        public bool IsForeground(WindowInfo w) {return Valid(w,false)&&GetForegroundWindow()==new IntPtr(w.Handle);}
        public void Click(WindowInfo w,double rawX,double rawY) {
            if(!Valid(w,true)||!IsForeground(w)||Double.IsNaN(rawX)||Double.IsNaN(rawY))throw new InvalidOperationException("input-owner-not-foreground");
            int x=checked((int)Math.Round(rawX)),y=checked((int)Math.Round(rawY));IntPtr hwnd=new IntPtr(w.Handle);Rect r;
            IntPtr hit=WindowFromPoint(new Point(x,y));
            if(!GetWindowRect(hwnd,out r)||x<r.Left||x>=r.Right||y<r.Top||y>=r.Bottom||(hit!=hwnd&&GetAncestor(hit,2)!=hwnd))
                throw new InvalidOperationException("input-target-obscured-or-stale");
            int left=GetSystemMetrics(76),top=GetSystemMetrics(77),width=GetSystemMetrics(78),height=GetSystemMetrics(79);
            if(width<2||height<2||x<left||y<top||x>=left+width||y>=top+height)throw new InvalidOperationException("input-outside-desktop");
            Input[] inputs=new Input[3];
            inputs[0].Data.Mouse.X=(int)Math.Round(65535.0*(x-left)/(width-1));
            inputs[0].Data.Mouse.Y=(int)Math.Round(65535.0*(y-top)/(height-1));
            inputs[0].Data.Mouse.Flags=0x8000|0x4000|0x0001;
            inputs[1].Data.Mouse.Flags=0x0002;inputs[2].Data.Mouse.Flags=0x0004;
            if(SendInput(3,inputs,Marshal.SizeOf(typeof(Input)))!=3)throw new InvalidOperationException("native-input-rejected");
        }
        public static bool F8Down() {return (GetAsyncKeyState(0x77)&0x8000)!=0;}
        public void Close(WindowInfo w,bool requireMarker) {
            if(Valid(w,requireMarker))PostMessageW(new IntPtr(w.Handle),0x0010,IntPtr.Zero,IntPtr.Zero);
        }
        public int LiveCount() {Refresh();int count=0;foreach(var entry in known)if(Owned(entry.Key))count++;return count;}
    }
}
'@
    }

    if (-not [BlockHarborPerf.OwnedNative]::Interactive()) { Stop-Measurement 'interactive-desktop-unavailable' }
    if (-not [Diagnostics.Stopwatch]::IsHighResolution) { Stop-Measurement 'qpc-clock-unavailable' }
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $workerInfo = New-Object System.Diagnostics.ProcessStartInfo
    $workerInfo.FileName = $powershell
    $workerInfo.Arguments = '-NoLogo -NoProfile -NonInteractive -Mta -ExecutionPolicy Bypass -File "' + $PSCommandPath + '" -UiWorker'
    $workerInfo.UseShellExecute = $false
    $workerInfo.CreateNoWindow = $true
    $workerInfo.RedirectStandardInput = $true
    $workerInfo.RedirectStandardOutput = $true
    $workerInfo.RedirectStandardError = $true
    $workerInfo.StandardOutputEncoding = $utf8
    $workerInfo.StandardErrorEncoding = $utf8
    $workerInfo.EnvironmentVariables['LOCALAPPDATA'] = $LocalRoot
    $workerInfo.EnvironmentVariables['APPDATA'] = $roaming
    $workerInfo.EnvironmentVariables['TEMP'] = $temporary
    $workerInfo.EnvironmentVariables['TMP'] = $temporary
    $workerInfo.EnvironmentVariables['TMPDIR'] = $temporary
    $worker = [Diagnostics.Process]::Start($workerInfo)
    $workerErrors = $worker.StandardError.ReadToEndAsync()
    $readyLine = $worker.StandardOutput.ReadLineAsync()
    if (-not $readyLine.Wait(20000) -or [string]::IsNullOrEmpty($readyLine.Result)) {
        Stop-Measurement 'uia-worker-start-timeout'
    }
    $ready = $readyLine.Result | ConvertFrom-Json
    if (-not $ready.ready) {
        if ($null -ne $ready.PSObject.Properties['diagnostic']) { $report.worker_diagnostic = $ready.diagnostic }
        Stop-Measurement 'uia-worker-unavailable'
    }

    function Elapsed-Ms { return [Math]::Round($timer.Elapsed.TotalMilliseconds, 3) }
    function Check-Deadline {
        Check-StopRequest
        if ($timer.Elapsed.TotalSeconds -ge $TimeoutSeconds) { Stop-Measurement 'sample-deadline-exceeded' }
        if ($launcher.HasExited) { Stop-Measurement 'launcher-exited-before-measurement' }
    }
    function Ask-UI([string]$Operation) {
        Check-Deadline
        if (-not $owned.Valid($window, $true)) { Stop-Measurement 'owned-window-identity-changed' }
        if ($worker.HasExited) { Stop-Measurement 'uia-worker-exited' }
        $request = @{op=$Operation; hwnd=$window.Handle; pid=$window.Pid} | ConvertTo-Json -Compress
        $bytes = $utf8.GetBytes($request + [Environment]::NewLine)
        $worker.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
        $worker.StandardInput.BaseStream.Flush()
        $reply = $worker.StandardOutput.ReadLineAsync()
        $remaining = [Math]::Max(1, [Math]::Min(5000, ($TimeoutSeconds - $timer.Elapsed.TotalSeconds) * 1000))
        if (-not $reply.Wait([int]$remaining) -or [string]::IsNullOrEmpty($reply.Result)) {
            Stop-Measurement 'uia-provider-deadline-exceeded'
        }
        $value = $reply.Result | ConvertFrom-Json
        if (-not $value.ok) {
            if ($null -ne $value.PSObject.Properties['diagnostic']) { $report.worker_diagnostic = $value.diagnostic }
            Stop-Measurement 'uia-provider-unavailable'
        }
        if ($value.button_count -gt 1) { Stop-Measurement 'ambiguous-ui-button' }
        return $value
    }
    $script:GameAppeared = $false
    $script:PlayStartedAt = $null
    function Observe-Game {
        $gameWindows = @($owned.Windows($true))
        if ($gameWindows.Count -gt 0) {
            $script:GameAppeared = $true
            if ($null -ne $script:PlayStartedAt -and $null -eq $report.metrics.game_window_visible_after_play_ms) {
                $report.metrics.game_window_visible_after_play_ms = [Math]::Round($timer.Elapsed.TotalMilliseconds - $script:PlayStartedAt, 3)
            }
        }
        return $gameWindows
    }
    function Wait-UI {
        param([string]$Operation, [switch]$BeforeGame, [int]$ProbeSeconds = 0)
        $probeTimer = [Diagnostics.Stopwatch]::StartNew()
        do {
            if ($BeforeGame) {
                $null = Observe-Game
                if ($script:GameAppeared) { return $null }
            }
            if ($ProbeSeconds -gt 0 -and $probeTimer.Elapsed.TotalSeconds -ge $ProbeSeconds) { return $null }
            $value = Ask-UI $Operation
            if ($value.found) { return $value }
            Start-Sleep -Milliseconds 50
        } while ($true)
    }
    function Click-UI {
        param($Target, [switch]$BeforeGame)
        $focusDeadline = [Diagnostics.Stopwatch]::StartNew()
        do {
            if ($BeforeGame) {
                $null = Observe-Game
                if ($script:GameAppeared) { return $false }
            }
            if ($owned.Focus($window)) { break }
            Check-Deadline
            if ($focusDeadline.Elapsed.TotalSeconds -ge 2) { Stop-Measurement 'cannot-focus-owned-window' }
            Start-Sleep -Milliseconds 25
        } while ($true)
        if ($BeforeGame) {
            $null = Observe-Game
            if ($script:GameAppeared) { return $false }
        }
        $owned.Click($window, [double]$Target.x, [double]$Target.y)
        return $true
    }

    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $Exe
    $start.Arguments = '--data "' + $DataRoot + '"'
    $start.WorkingDirectory = $CaseRoot
    $start.UseShellExecute = $false
    $start.EnvironmentVariables['LOCALAPPDATA'] = $LocalRoot
    $start.EnvironmentVariables['APPDATA'] = $roaming
    $start.EnvironmentVariables['TEMP'] = $temporary
    $start.EnvironmentVariables['TMP'] = $temporary
    $start.EnvironmentVariables['TMPDIR'] = $temporary
    foreach ($name in @('PYTHONHOME','PYTHONPATH','PYTHONSTARTUP','VIRTUAL_ENV','CONDA_PREFIX','JAVA_HOME','JDK_HOME',
                       'BLOCKHARBOR_LAUNCHER_EXE','BLOCKHARBOR_BOOTSTRAP_PID','BLOCKHARBOR_BOOTSTRAP_PREPARED','BLOCKHARBOR_NATIVE_DIAGNOSTICS')) {
        $start.EnvironmentVariables.Remove($name)
    }
    Check-StopRequest
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $launcher = [Diagnostics.Process]::Start($start)
    $report.metrics.process_create_return_ms = Elapsed-Ms
    $owned = [BlockHarborPerf.OwnedNative]::new($launcher.Id)
    do {
        Check-Deadline
        $windows = @($owned.Windows($false))
        if ($windows.Count -gt 0 -and $null -eq $report.metrics.window_visible_ms) {
            $report.metrics.window_visible_ms = Elapsed-Ms
        }
        $registered = @($windows | Where-Object { -not [string]::IsNullOrEmpty($_.Marker) })
        if ($registered.Count -gt 1) { Stop-Measurement 'multiple-owned-launcher-windows' }
        if ($registered.Count -eq 1) {
            $window = $registered[0]
            if ($window.Kind -ne 'Chrome_WidgetWin_1') { Stop-Measurement 'classic-shell-unavailable' }
            $report.metrics.window_registered_ms = Elapsed-Ms
            break
        }
        Start-Sleep -Milliseconds 50
    } while ($true)

    $homeTarget = Wait-UI 'home'
    $report.metrics.home_observed_ms = Elapsed-Ms
    $clickStart = $timer.Elapsed.TotalMilliseconds
    $null = Click-UI $homeTarget
    $settings = Wait-UI 'settings'
    $report.metrics.first_click_accepted_ms = Elapsed-Ms
    $null = Click-UI $settings
    $null = Wait-UI 'home'
    $report.metrics.home_responsive_ms = Elapsed-Ms
    $report.metrics.click_roundtrip_ms = [Math]::Round($timer.Elapsed.TotalMilliseconds - $clickStart, 3)

    if ($Scenario -in @('play-installed', 'play-first-prepare')) {
        $report.method = if ($ProbePreparationResponsiveness) { 'native-play-prepare-ui-probes-f8-human-menu-v1' } else { 'native-play-click-owned-game-f8-human-menu-v1' }
        $report.confirmation = 'none'
        $play = Wait-UI 'play'
        Write-Host 'When the actual Minecraft MAIN MENU is visible and responds, press F8 with that game window in the foreground. Do not open a world.'
        $wasDown = [BlockHarborPerf.OwnedNative]::F8Down()
        $playStart = $timer.Elapsed.TotalMilliseconds
        $script:PlayStartedAt = $playStart
        $report.metrics.play_click_from_process_ms = [Math]::Round($playStart, 3)
        $null = Click-UI $play
        $warningSettled = $false
        $nextWarningProbe = 0.0
        $nextPreparationProbe = $playStart + 2000
        $probeStopped = $false
        do {
            Check-Deadline
            $gameWindows = @(Observe-Game)
            # This exact, normal product dialog is acknowledged by a real click.
            # Its title and unique button must both be exposed by the owned UI.
            if (-not $script:GameAppeared -and -not $warningSettled -and $timer.Elapsed.TotalMilliseconds -ge $nextWarningProbe) {
                $warning = Ask-UI 'steam-compatibility'
                if ($warning.found) {
                    $report.metrics.compatibility_warning_observed_after_play_ms = [Math]::Round($timer.Elapsed.TotalMilliseconds - $playStart, 3)
                    $continueAt = $timer.Elapsed.TotalMilliseconds
                    if (Click-UI $warning -BeforeGame) {
                        $report.metrics.compatibility_continue_click_after_play_ms = [Math]::Round($continueAt - $playStart, 3)
                        $warningSettled = $true
                        $report.measurement_notes += 'The normal Steam compatibility dialog was acknowledged by an owned physical Continue without Steam click; this time is included in Play-to-menu.'
                    }
                } elseif ($warning.preparing) { $warningSettled = $true }
                $nextWarningProbe = $timer.Elapsed.TotalMilliseconds + 250
            }
            if ($ProbePreparationResponsiveness -and -not $probeStopped -and -not $script:GameAppeared -and
                $timer.Elapsed.TotalMilliseconds -ge $nextPreparationProbe) {
                try {
                    $preparingHome = Ask-UI 'home'
                    if ($preparingHome.found -and $preparingHome.preparing) {
                        $probeStart = $timer.Elapsed.TotalMilliseconds
                        if (Click-UI $preparingHome -BeforeGame) {
                            $preparingSettings = Wait-UI 'settings' -BeforeGame -ProbeSeconds 8
                            if ($null -ne $preparingSettings -and (Click-UI $preparingSettings -BeforeGame)) {
                                $returnedHome = Wait-UI 'home' -BeforeGame -ProbeSeconds 8
                                if ($null -ne $returnedHome -and $returnedHome.preparing) {
                                    $latency = [Math]::Round($timer.Elapsed.TotalMilliseconds - $probeStart, 3)
                                    $report.preparation_responsiveness.samples_ms += $latency
                                    $report.preparation_responsiveness.completed_probes++
                                    $report.preparation_responsiveness.status = 'observed'
                                } else {
                                    $report.preparation_responsiveness.incomplete_probes++
                                    $report.preparation_responsiveness.reasons += 'navigation-finished-after-preparation-or-could-not-be-observed'
                                    $probeStopped = $true
                                }
                            } else {
                                $report.preparation_responsiveness.incomplete_probes++
                                $report.preparation_responsiveness.reasons += 'navigation-interrupted-by-game-or-uia-observation-deadline'
                                $probeStopped = $true
                            }
                        }
                    }
                } catch {
                    # UIA trouble is not proof that the launcher froze. Keep its
                    # reason separate; the owned game can still be confirmed.
                    $report.preparation_responsiveness.incomplete_probes++
                    $report.preparation_responsiveness.reasons += 'uia-navigation-probe-unavailable'
                    $probeStopped = $true
                    $warningSettled = $true
                    $script:FailureCode = 'preflight-failed'
                }
                $nextPreparationProbe = $timer.Elapsed.TotalMilliseconds + 3000
            }
            $down = [BlockHarborPerf.OwnedNative]::F8Down()
            if ($down -and -not $wasDown) {
                $foregroundGames = @($gameWindows | Where-Object { $owned.IsForeground($_) })
                if ($foregroundGames.Count -eq 1) {
                    $report.metrics.minecraft_menu_ms = [Math]::Round($timer.Elapsed.TotalMilliseconds - $playStart, 3)
                    $report.confirmation = 'human-confirmed'
                    $report.measurement_notes += 'Minecraft menu is manually confirmed with F8 while an owned java/javaw GLFW window is foreground; includes human reaction time.'
                    break
                }
            }
            $wasDown = $down
            Start-Sleep -Milliseconds 50
        } while ($true)
        if ($report.preparation_responsiveness.completed_probes -gt 0) {
            $latencies = @($report.preparation_responsiveness.samples_ms | Sort-Object)
            $middle = [int][Math]::Floor($latencies.Count / 2)
            $report.metrics.preparation_navigation_min_ms = $latencies[0]
            $report.metrics.preparation_navigation_max_ms = $latencies[-1]
            $report.metrics.preparation_navigation_median_ms = if ($latencies.Count % 2) { $latencies[$middle] } else { [Math]::Round(($latencies[$middle - 1] + $latencies[$middle]) / 2, 3) }
        } elseif ($ProbePreparationResponsiveness) {
            $report.preparation_responsiveness.reasons += 'no-complete-navigation-sample-during-visible-preparation'
        }
        if ($ProbePreparationResponsiveness) {
            $report.measurement_notes += 'Optional responsiveness probes require visible preparation progress before and after Settings-to-Home and stop once an owned game window appears. Probes add load; keep this acceptance case separate from unprobed speed comparisons.'
        }
    }
    $report.status = 'passed'
} catch {
    $report.failure_diagnostic = Get-SafeProbeError $_
    if ($null -ne $timer -and $script:FailureCode -eq 'preflight-failed') {
        $report.status = 'failed'
        $report.reasons += 'native-probe-failed'
    } else {
        $report.status = 'unavailable'
        $report.reasons += $script:FailureCode
    }
    $report.confirmation = 'none'
} finally {
    if ($null -ne $owned) {
        try {
            # Graceful requests only. The outer runner must stop on an unresolved
            # sample instead of deleting caches under any remaining process.
            foreach ($gameWindow in @($owned.Windows($true))) { $owned.Close($gameWindow, $false) }
            if ($null -ne $window) { $owned.Close($window, $true) }
            $cleanupTimer = [Diagnostics.Stopwatch]::StartNew()
            while ($owned.LiveCount() -gt 0 -and $cleanupTimer.Elapsed.TotalSeconds -lt 20) {
                Start-Sleep -Milliseconds 100
            }
            $report.cleanup.remaining_owned_processes = $owned.LiveCount()
            $report.cleanup.graceful = $report.cleanup.remaining_owned_processes -eq 0
            if (-not $report.cleanup.graceful) {
                $report.status = 'failed'
                $report.reasons += 'owned-processes-still-running-close-test-windows-before-continuing'
            }
        } catch {
            $report.status = 'failed'
            $report.reasons += 'owned-process-cleanup-could-not-be-confirmed'
        }
    } elseif ($null -eq $launcher) {
        $report.cleanup.graceful = $true
        $report.cleanup.remaining_owned_processes = 0
    } else {
        $report.status = 'failed'
        $report.reasons += 'launcher-started-without-verifiable-process-ownership'
    }
    if ($null -ne $worker) {
        try {
            $worker.StandardInput.Close()
            if (-not $worker.WaitForExit(1000)) {
                # Only the exact helper Process created by this script is killed.
                # The launcher/game are never terminated by this fallback.
                $worker.Kill()
                $null = $worker.WaitForExit(3000)
            }
        } catch { $report.reasons += 'uia-helper-cleanup-unconfirmed'; $report.status = 'failed' }
        $worker.Dispose()
    }
    if ($null -ne $launcher) { $launcher.Dispose() }
    if ($null -ne $savedTemp) {
        $env:TEMP = $savedTemp.TEMP
        $env:TMP = $savedTemp.TMP
        $env:TMPDIR = $savedTemp.TMPDIR
    }
    if ($safeReport) {
        try {
            No-Reparse $ReportPath
            $temporaryReport = $ReportPath + '.tmp-' + [Guid]::NewGuid().ToString('N')
            $stream = [IO.File]::Open($temporaryReport, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
            try {
                $content = $utf8.GetBytes(($report | ConvertTo-Json -Depth 10) + [Environment]::NewLine)
                $stream.Write($content, 0, $content.Length)
            } finally { $stream.Dispose() }
            [IO.File]::Move($temporaryReport, $ReportPath)
        } catch {
            Write-Error 'Could not safely save the UI measurement report.' -ErrorAction Continue
            exit 2
        }
    }
}
if ($report.status -ne 'passed') {
    Write-Host ('UI measurement unavailable/failed: ' + ($report.reasons -join ', '))
    exit 2
}
Write-Host ('UI measurement saved: ' + $Scenario)
exit 0
