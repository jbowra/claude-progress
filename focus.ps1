# Bring the terminal window (and, in Windows Terminal, the tab) of one Claude session to the front.
# Session name comes in through CLAUDE_TAB so no quoting is needed.
param([int]$SessionPid)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Namespace Native -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindow(System.IntPtr h, int cmd);
[DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr h);
'@
$id = $SessionPid
for ($i = 0; $i -lt 10 -and $id; $i++) {
    $owner = Get-Process -Id $id -ErrorAction SilentlyContinue
    if ($owner -and $owner.MainWindowHandle -ne 0) { break }
    $id = (Get-CimInstance Win32_Process -Filter "ProcessId=$id" -Property ParentProcessId).ParentProcessId
}
if (-not $owner -or $owner.MainWindowHandle -eq 0) { exit 1 }
$window = $owner.MainWindowHandle
$auto = [Windows.Automation.AutomationElement]
# One Windows Terminal process can own several windows, so look through all of them.
$mine = New-Object Windows.Automation.PropertyCondition($auto::ProcessIdProperty, $owner.Id)
$isTab = New-Object Windows.Automation.PropertyCondition($auto::ControlTypeProperty, [Windows.Automation.ControlType]::TabItem)
if ($owner.ProcessName -eq 'WindowsTerminal') {
    :search foreach ($w in $auto::RootElement.FindAll('Children', $mine)) {
        foreach ($tab in $w.FindAll('Descendants', $isTab)) {
            if ($env:CLAUDE_TAB -and $tab.Current.Name.EndsWith($env:CLAUDE_TAB)) {
                $tab.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
                $window = [IntPtr]$w.Current.NativeWindowHandle
                break search
            }
        }
    }
}
if ([Native.Win]::IsIconic($window)) { [void][Native.Win]::ShowWindow($window, 9) }
if (-not [Native.Win]::SetForegroundWindow($window)) { exit 2 }
