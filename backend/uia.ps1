# UI Automation 辅助脚本：窗口内控件快照 / 按名称调用控件（供 computer.py 调用）
param(
    [string]$Action = "snapshot",
    [int]$Max = 80,
    [string]$Query = "",
    [string]$Aid = "",
    [string]$Ctl = "",
    [string]$Value = "",
    [long]$Hwnd = 0
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$AU = [System.Windows.Automation.AutomationElement]
if ($Hwnd -gt 0) {
    $root = $AU::FromHandle([IntPtr]$Hwnd)
} else {
    $root = $AU::RootElement
}
if ($root -eq $null) {
    '{"ok":false,"error":"无法获取目标窗口"}' | Write-Output
    exit 0
}
$walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
$WANTED = @("Button", "Edit", "MenuItem", "ListItem", "TreeItem", "TabItem", "CheckBox",
    "RadioButton", "ComboBox", "ComboBoxItem", "Hyperlink", "Document", "Slider", "Spinner",
    "DataItem", "HeaderItem", "SplitButton", "Menu", "MenuBar", "List", "Tree", "Tab",
    "Table", "TreeTable", "Window", "ToolBar", "Text")

function Get-TypeName($el) {
    return ($el.Current.ControlType.ProgrammaticName -replace "ControlType\.", "")
}

function Test-Rect($rect) {
    if ($rect.Width -le 0 -or $rect.Height -le 0) { return $false }
    if ([double]::IsNaN($rect.X) -or [double]::IsInfinity($rect.X)) { return $false }
    if ([double]::IsNaN($rect.Y) -or [double]::IsInfinity($rect.Y)) { return $false }
    if ($rect.X -lt -100000 -or $rect.Y -lt -100000) { return $false }
    return $true
}

function Convert-Item($el, $idx) {
    $c = $el.Current
    $type = Get-TypeName $el
    if ($WANTED -notcontains $type) { return $null }
    $rect = $c.BoundingRectangle
    if (-not (Test-Rect $rect)) { return $null }
    if ($c.IsOffscreen) { return $null }
    $name = ($c.Name -replace "\s+", " ").Trim()
    if (-not $name -and $type -notin @("Button", "Edit", "ComboBox", "Document")) { return $null }
    if ($name.Length -gt 70) { $name = $name.Substring(0, 70) }
    return [ordered]@{
        i = $idx
        t = $type
        n = $name
        a = [string]$c.AutomationId
        r = @([int]$rect.X, [int]$rect.Y, [int]$rect.Width, [int]$rect.Height)
        e = [bool]$c.IsEnabled
    }
}

function Do-Snapshot() {
    $stack = New-Object System.Collections.Stack
    $items = New-Object System.Collections.ArrayList
    $stack.Push([object[]]@($root, 0))
    $visited = 0
    while ($stack.Count -gt 0 -and $items.Count -lt $Max -and $visited -lt 3000) {
        $pair = $stack.Pop()
        $el = $pair[0]
        $d = $pair[1]
        $visited++
        try {
            $item = Convert-Item $el $items.Count
            if ($item -ne $null) { [void]$items.Add($item) }
        } catch { }
        if ($d -lt 10) {
            try {
                $child = $walker.GetFirstChild($el)
                while ($child -ne $null) {
                    $stack.Push([object[]]@($child, ($d + 1)))
                    $child = $walker.GetNextSibling($child)
                }
            } catch { }
        }
    }
    $payload = [ordered]@{
        ok = $true
        count = $items.Count
        window = [string]$root.Current.Name
        focus = ""
        items = @($items.ToArray())
    }
    try { $payload.focus = [string]($AU::FocusedElement.Current.Name) } catch { }
    return $payload
}

function Find-Targets() {
    $exact = New-Object System.Collections.ArrayList
    $fuzzy = New-Object System.Collections.ArrayList
    $stack = New-Object System.Collections.Stack
    $stack.Push([object[]]@($root, 0))
    $visited = 0
    while ($stack.Count -gt 0 -and $exact.Count -lt 5 -and $fuzzy.Count -lt 20 -and $visited -lt 3000) {
        $pair = $stack.Pop()
        $el = $pair[0]
        $d = $pair[1]
        $visited++
        try {
            $c = $el.Current
            $type = Get-TypeName $el
            $typeOk = (-not $Ctl) -or ($type -eq $Ctl)
            if ($typeOk) {
                if ($Aid -and $c.AutomationId -eq $Aid) {
                    [void]$exact.Add($el)
                } elseif ($Query) {
                    $name = ($c.Name -replace "\s+", " ").Trim()
                    if ($name -eq $Query) { [void]$exact.Add($el) }
                    elseif ($name -like "*$Query*") { [void]$fuzzy.Add($el) }
                }
            }
        } catch { }
        if ($d -lt 12) {
            try {
                $child = $walker.GetFirstChild($el)
                while ($child -ne $null) {
                    $stack.Push([object[]]@($child, ($d + 1)))
                    $child = $walker.GetNextSibling($child)
                }
            } catch { }
        }
    }
    if ($exact.Count -gt 0) { return $exact[0] }
    if ($fuzzy.Count -gt 0) { return $fuzzy[0] }
    return $null
}

function Do-Action() {
    $target = Find-Targets
    if ($target -eq $null) {
        return [ordered]@{ ok = $false; error = "目标窗口内未找到匹配的控件" }
    }
    $c = $target.Current
    $rect = $c.BoundingRectangle
    if (-not (Test-Rect $rect)) {
        return [ordered]@{ ok = $false; error = "控件位置不可用（可能已隐藏或最小化）" }
    }
    $result = [ordered]@{
        ok = $true
        action = $Action
        name = ([string]$c.Name).Trim()
        type = Get-TypeName $target
        aid = [string]$c.AutomationId
        rect = @([int]$rect.X, [int]$rect.Y, [int]$rect.Width, [int]$rect.Height)
        center = @([int]($rect.X + $rect.Width / 2), [int]($rect.Y + $rect.Height / 2))
        how = ""
    }
    if ($Action -eq "setvalue") {
        try {
            $vp = $target.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
            $vp.SetValue([string]$Value)
            $result.how = "setvalue"
            return $result
        } catch {
            $result.ok = $false
            $result.error = "控件不支持直接赋值，可点击后用键盘输入"
            return $result
        }
    }
    if ($Action -eq "focus") {
        try { $target.SetFocus(); $result.how = "focus" } catch { $result.how = "need_click" }
        return $result
    }
    try {
        $ip = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $ip.Invoke()
        $result.how = "invoke"
        return $result
    } catch { }
    try {
        $sp = $target.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
        $sp.Select()
        $result.how = "select"
        return $result
    } catch { }
    try { $target.SetFocus() } catch { }
    $result.how = "need_click"
    return $result
}

if ($Action -eq "snapshot") {
    Do-Snapshot | ConvertTo-Json -Compress -Depth 6
} else {
    Do-Action | ConvertTo-Json -Compress -Depth 6
}
