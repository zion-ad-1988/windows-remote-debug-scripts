<#
.SYNOPSIS
维持蓝牙连接稳定，防止蓝牙驱动/适配器/设备掉线
.DESCRIPTION
1. 禁用蓝牙适配器注册表省电参数、BTHPORT 全局选择性挂起及 WMI MSPower_DeviceEnable（允许系统关闭此设备以节约电源）
2. 检测并提示电源计划中的 USB 选择性暂停状态（不静默篡改全局电源方案）
3. 监控关键蓝牙系统服务（bthserv / BTAGService / BthAvctpSvc），异常时带冷却拉起并校验真实状态
4. 监控在位蓝牙适配器与无线电（Radio）开关状态，适配器报错时带冷却重置
5. 仅针对在位（-PresentOnly）的 BTHENUM / BTHLE / BTHLEDEVICE 异常节点带冷却重置重连，避开幽灵设备与正常休眠设备
6. 定期统计已连接蓝牙设备数量（按 MAC 去重），支持单实例互斥、文件日志轮转与 -Once 自检
#>

param(
    [switch]$Elevated,   # 由自动提权或 GUI 操控台内部传入，避免重复提权
    [switch]$NoElevate,  # 显式跳过自动提权
    [switch]$Once        # 自检模式：执行初始化与一轮检测后退出
)

# ========== 配置项 ==========
$CheckInterval = 5                # 主检测间隔（秒）
$PowerCheckInterval = 300         # 电源策略巡检间隔（秒）
$DeviceStatsInterval = 30         # 设备连接统计刷新间隔（秒）
$AutoReconnect = $true            # 是否自动重置异常状态的在位蓝牙设备节点
$AutoResetAdapter = $true         # 蓝牙适配器处于错误状态时是否自动重置
$AutoEnableRadio = $false         # 蓝牙无线电开关关闭时是否自动开启（默认仅告警，避免违背手动关闭意图）
$ReenableDisabledDevices = $false # 是否强行启用处于 CM_PROB_DISABLED 的节点（默认跳过，尊重手动禁用）
$TargetDeviceName = ""            # 指定设备名（空则监控所有在位配对蓝牙设备）
$ReconnectCooldownSeconds = 60    # 单个设备节点重置冷却时间（秒）
$AdapterResetCooldownSeconds = 120 # 蓝牙适配器重置冷却时间（秒）
$ServiceRetryCooldownSeconds = 30 # 单个服务重启/拉起失败后的冷却时间（秒）
$MonitoredServices = @('bthserv', 'BTAGService', 'BthAvctpSvc')

$LogDir = Join-Path ($(if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { $env:TEMP })) 'NexusFieldDeck'
$LogFile = Join-Path $LogDir 'bluetooth.log'
$LogMaxBytes = 1MB
# ============================

# 设置控制台与管道输出编码为 UTF-8
try {
    [System.Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {}

# ========== 管理员权限判断与按需自动提权 ==========
$isAdmin = $false
try {
    $isAdmin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch {}

$isRedirected = $false
try {
    $isRedirected = [Console]::IsOutputRedirected -or [Console]::IsInputRedirected
} catch {}

if (-not $isAdmin -and -not $Elevated -and -not $NoElevate -and -not $Once) {
    if ($isRedirected) {
        # GUI 面板降级运行（重定向管道）时不脱离进程弹 UAC，避免面板刚启动就退出
        Write-Host "[权限] 当前以标准用户运行（重定向输出模式，跳过脱离式提权），特权修复功能将受限" -ForegroundColor Yellow
    }
    else {
        $scriptPath = $PSCommandPath
        if (-not $scriptPath) { $scriptPath = $MyInvocation.MyCommand.Path }
        if (-not $scriptPath) { $scriptPath = $MyInvocation.MyCommand.Definition }
        if (-not $scriptPath -or -not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
            Write-Host "无法确定脚本自身路径，请右键以管理员身份运行 bluetooth.bat" -ForegroundColor Red
            exit 1
        }

        $shellExe = (Get-Process -Id $PID).Path
        if (-not $shellExe) { $shellExe = 'powershell.exe' }

        try {
            Write-Host "当前会话非管理员，正在请求管理员身份..." -ForegroundColor Yellow
            Start-Process -FilePath $shellExe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -Elevated"
            exit 0
        }
        catch {
            Write-Host "自动提权失败: $_" -ForegroundColor Red
            Write-Host "继续以当前权限尝试运行（电源管理/服务启动/设备重置功能可能受限）..." -ForegroundColor Yellow
        }
    }
}
# ==================================================

# ========== 运行状态与冷却记录 ==========
$script:lastStatusWidth = 0
$script:statusActive = $false
$script:lastRepairAttempt = @{}
$script:lastServiceAttempt = @{}
$script:lastWarnState = @{}
$script:radioApiState = 'uninitialized'
$script:radioAsTask = $null
$script:lastRadioState = 'Unknown'
$script:lastConnectedSummary = '-'
$script:lastPowerCheckAt = [DateTime]::MinValue
$script:lastStatsCheckAt = [DateTime]::MinValue
$script:powerWarnedNonAdmin = $false
$script:reconnectWarnedNonAdmin = $false
$script:serviceWarnedNonAdmin = $false
$script:adapterWarnedNonAdmin = $false
$script:mutex = $null
$script:mutexOwned = $false
# =======================================

function Write-FileLog([string]$msg, [string]$level = 'INFO') {
    if (-not $LogFile) { return }
    try {
        if (-not (Test-Path -LiteralPath $LogDir -PathType Container)) {
            New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
        }
        if ((Test-Path -LiteralPath $LogFile -PathType Leaf) -and ((Get-Item -LiteralPath $LogFile).Length -gt $LogMaxBytes)) {
            $backup = "$LogFile.1"
            if (Test-Path -LiteralPath $backup -PathType Leaf) {
                Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
            }
            Move-Item -LiteralPath $LogFile -Destination $backup -Force -ErrorAction SilentlyContinue
        }
        $ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        $line = "$ts $level [$PID] $msg"
        [System.IO.File]::AppendAllText($LogFile, $line + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
    } catch {}
}

function Get-DisplayWidth([string]$text) {
    if (-not $text) { return 0 }
    $width = 0
    foreach ($ch in $text.ToCharArray()) {
        if ([int][char]$ch -gt 127) { $width += 2 } else { $width += 1 }
    }
    return $width
}

function Clear-StatusLine {
    try {
        if ($script:statusActive) {
            $clearWidth = [Math]::Max($script:lastStatusWidth + 4, 80)
            Write-Host -NoNewline ("`r" + (' ' * $clearWidth) + "`r")
            $script:statusActive = $false
            $script:lastStatusWidth = 0
        }
    } catch {}
}

function Update-Status([string]$msg) {
    try {
        $width = Get-DisplayWidth $msg
        $padLen = 0
        if ($script:lastStatusWidth -gt $width) {
            $padLen = $script:lastStatusWidth - $width
        }
        Write-Host -NoNewline ("`r" + $msg + (' ' * $padLen))
        $script:lastStatusWidth = $width
        $script:statusActive = $true
    } catch {
        Write-Host -NoNewline "`r$msg"
    }
}

function Log-Message([string]$msg, [string]$color = 'White', [string]$level = 'INFO') {
    try {
        Clear-StatusLine
        Write-Host $msg -ForegroundColor $color
    } catch {
        Write-Host $msg -ForegroundColor $color
    }
    Write-FileLog $msg $level
}

function Log-TransitionWarning([string]$key, [string]$state, [string]$msg, [string]$color = 'Yellow', [string]$level = 'WARN') {
    if ($script:lastWarnState[$key] -eq $state) { return }
    $script:lastWarnState[$key] = $state
    if ($msg) {
        Log-Message $msg $color $level
    }
}

function Clear-TransitionState([string]$key, [string]$recoveredMsg = '') {
    if ($script:lastWarnState.ContainsKey($key)) {
        $script:lastWarnState.Remove($key)
        if ($recoveredMsg) {
            Log-Message $recoveredMsg 'Green' 'INFO'
        }
    }
}

function Test-CooldownElapsed([hashtable]$map, [string]$key, [int]$seconds) {
    if (-not $map.ContainsKey($key)) { return $true }
    $elapsed = ((Get-Date) - $map[$key]).TotalSeconds
    return ($elapsed -ge $seconds)
}

function Set-CooldownNow([hashtable]$map, [string]$key) {
    $map[$key] = Get-Date
}

function Set-DwordIfNeeded([string]$path, [string]$name, [int]$targetValue, [string]$label, [switch]$Quiet) {
    if (-not (Test-Path -LiteralPath $path)) { return $false }

    $current = $null
    try {
        $prop = Get-ItemProperty -LiteralPath $path -Name $name -ErrorAction SilentlyContinue
        if ($null -ne $prop -and $null -ne $prop.$name) {
            $current = [int]$prop.$name
        }
    } catch {}

    if ($current -eq $targetValue) {
        if (-not $Quiet) {
            Log-Message "[电源管理] $label 已处于目标值 ($name=$targetValue)" 'Gray' 'INFO'
        }
        return $true
    }

    if (-not $isAdmin) {
        if (-not $script:powerWarnedNonAdmin) {
            Log-Message "[电源管理] 缺少管理员权限，无法修改 $label (${name}: $current -> $targetValue)" 'Yellow' 'WARN'
            $script:powerWarnedNonAdmin = $true
        }
        return $false
    }

    try {
        Set-ItemProperty -LiteralPath $path -Name $name -Value $targetValue -Type DWord -Force -ErrorAction Stop | Out-Null
        Log-Message "[电源管理] 已设置 $label (${name}: $current -> $targetValue)" 'Green' 'INFO'
        return $true
    }
    catch {
        Log-Message "[电源管理] 设置 $label ($name) 失败: $_" 'Yellow' 'WARN'
        return $false
    }
}

function Get-PresentBluetoothSnapshot {
    $all = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue)
    $adapters = @($all | Where-Object { $_.Class -eq 'Bluetooth' -and $_.InstanceId -match '^(USB|PCI)\\' })
    $nodes = @($all | Where-Object { $_.InstanceId -match '^(BTHENUM|BTHLE|BTHLEDEVICE)\\' })
    $devNodes = @($nodes | Where-Object { $_.InstanceId -match '^(BTHENUM|BTHLE)\\DEV_' })
    return @{
        Adapters = $adapters
        Nodes    = $nodes
        DevNodes = $devNodes
    }
}

function Get-PhysicalDeviceKey([string]$instanceId) {
    if ($instanceId -match 'DEV_([0-9A-Fa-f]{12})') {
        return $matches[1].ToUpperInvariant()
    }
    return $instanceId.ToUpperInvariant()
}

function Get-BaseInstanceName([string]$wmiInstanceName) {
    if (-not $wmiInstanceName) { return '' }
    return ($wmiInstanceName -replace '_\d+$', '').ToUpperInvariant()
}

function Test-PowerPlanUsbSuspend {
    try {
        $output = & powercfg.exe /q SCHEME_CURRENT 2a737441-1930-4402-8d77-b2bebba308a3 48e6b7a6-50f5-4782-a5d4-53bb8f07e226 2>$null
        if (-not $output) { return }
        $hexValues = @()
        foreach ($line in $output) {
            if ($line -match '0x([0-9A-Fa-f]{8})') {
                $hexValues += [Convert]::ToInt32($matches[1], 16)
            }
        }
        if ($hexValues.Count -ge 2) {
            $ac = $hexValues[0]
            $dc = $hexValues[1]
            if ($ac -eq 1) {
                Log-Message "[电源计划] 当前电源方案交流(AC)模式已启用「USB 选择性暂停」，可能导致 USB 蓝牙断连" 'Yellow' 'WARN'
            }
            if ($dc -eq 1) {
                Log-Message "[电源计划] 当前电源方案直流(DC)模式已启用「USB 选择性暂停」（仅使用电池时可能影响 USB 蓝牙）" 'Yellow' 'INFO'
            }
            if ($ac -eq 0 -and $dc -eq 0) {
                Log-Message "[电源计划] 当前电源方案 USB 选择性暂停（AC/DC）均已禁用" 'Gray' 'INFO'
            }
        }
    } catch {}
}

#region 1. 禁用蓝牙适配器与相关设备省电（含 WMI MSPower_DeviceEnable）
function Disable-BluetoothPowerManagement {
    param(
        [hashtable]$Snapshot = $null,
        [switch]$Quiet
    )

    try {
        if (-not $Snapshot) {
            $Snapshot = Get-PresentBluetoothSnapshot
        }
        $btAdapters = @($Snapshot.Adapters | Where-Object { $_.Status -eq 'OK' })
        if ($btAdapters.Count -eq 0) {
            if (-not $Quiet) {
                Log-Message "[电源管理] 未找到正常在位的蓝牙适配器" 'Yellow' 'WARN'
            }
            return $false
        }

        $targetNames = @{}
        $nameLabels = @{}

        foreach ($adapter in $btAdapters) {
            $idKey = $adapter.InstanceId.ToUpperInvariant()
            $targetNames[$idKey] = $true
            $nameLabels[$idKey] = $adapter.FriendlyName

            $devicePath = "HKLM:\SYSTEM\CurrentControlSet\Enum\$($adapter.InstanceId)\Device Parameters"
            if (Test-Path -LiteralPath $devicePath) {
                [void](Set-DwordIfNeeded -Path $devicePath -Name 'DeviceSelectiveSuspended' -TargetValue 0 -Label $adapter.FriendlyName -Quiet:$Quiet)
                [void](Set-DwordIfNeeded -Path $devicePath -Name 'SelectiveSuspendEnabled' -TargetValue 0 -Label $adapter.FriendlyName -Quiet:$Quiet)
                [void](Set-DwordIfNeeded -Path $devicePath -Name 'EnhancedPowerManagementEnabled' -TargetValue 0 -Label $adapter.FriendlyName -Quiet:$Quiet)
            }

            # 同步纳入蓝牙适配器直连的父 USB Hub
            try {
                $parentProp = Get-PnpDeviceProperty -InstanceId $adapter.InstanceId -KeyName 'DEVPKEY_Device_Parent' -ErrorAction SilentlyContinue
                $parentId = if ($parentProp) { [string]$parentProp.Data } else { '' }
                if ($parentId -and $parentId -match '^USB\\ROOT_HUB|^USB\\VID_') {
                    $parentKey = $parentId.ToUpperInvariant()
                    $targetNames[$parentKey] = $true
                    if (-not $nameLabels.ContainsKey($parentKey)) {
                        $nameLabels[$parentKey] = "父级 USB 集线器 ($parentId)"
                    }
                }
            } catch {}
        }

        # 纳入在位的 BLE HID/外设节点（如蓝牙低功耗键盘）
        foreach ($node in @($Snapshot.Nodes | Where-Object { $_.InstanceId -match '^BTHLEDEVICE\\' -and $_.Status -eq 'OK' })) {
            $nodeKey = $node.InstanceId.ToUpperInvariant()
            $targetNames[$nodeKey] = $true
            $nameLabels[$nodeKey] = if ($node.FriendlyName) { $node.FriendlyName } else { $node.InstanceId }
        }

        $globalPath = 'HKLM:\SYSTEM\CurrentControlSet\Services\BTHPORT\Parameters'
        if (Test-Path -LiteralPath $globalPath) {
            [void](Set-DwordIfNeeded -Path $globalPath -Name 'DisableSelectiveSuspend' -TargetValue 1 -Label 'BTHPORT 全局挂起' -Quiet:$Quiet)
        }

        # 关键补充：关闭设备管理器「允许计算机关闭此设备以节约电源」（WMI MSPower_DeviceEnable）
        try {
            $powerEntries = @(Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -ErrorAction Stop)
            foreach ($entry in $powerEntries) {
                $baseKey = Get-BaseInstanceName $entry.InstanceName
                if (-not $targetNames.ContainsKey($baseKey)) { continue }

                $label = $nameLabels[$baseKey]
                if (-not $entry.Enable) {
                    if (-not $Quiet) {
                        Log-Message "[电源管理] 已关闭「允许系统关闭设备省电」: $label" 'Gray' 'INFO'
                    }
                    continue
                }

                if (-not $isAdmin) {
                    Log-TransitionWarning "mspower-noadmin-$baseKey" 'need-admin' "[电源管理] 检测到「允许系统关闭设备省电」仍开启: $label（需要管理员权限关闭）" 'Yellow' 'WARN'
                    continue
                }

                try {
                    Set-CimInstance -InputObject $entry -Property @{ Enable = $false } -ErrorAction Stop | Out-Null
                    Clear-TransitionState "mspower-noadmin-$baseKey"
                    Log-Message "[电源管理] 已关闭「允许系统关闭设备省电」: $label" 'Green' 'INFO'
                }
                catch {
                    Log-TransitionWarning "mspower-err-$baseKey" "$_" "[电源管理] 关闭「允许系统关闭设备省电」失败 ($label): $_" 'Yellow' 'WARN'
                }
            }
        }
        catch {
            if (-not $Quiet) {
                Log-Message "[电源管理] 读取 MSPower_DeviceEnable 失败: $_" 'Yellow' 'WARN'
            }
        }

        $script:lastPowerCheckAt = Get-Date
        return $true
    }
    catch {
        Log-Message "[电源管理] 执行电源管理检查失败: $_" 'Yellow' 'WARN'
        return $false
    }
}
#endregion

#region 2. 监控蓝牙关键服务
function Test-BluetoothServices {
    $healthy = 0
    $total = $MonitoredServices.Count

    foreach ($svcName in $MonitoredServices) {
        $service = Get-Service -Name $svcName -ErrorAction SilentlyContinue
        if (-not $service) {
            Log-TransitionWarning "svc-missing-$svcName" 'missing' "[服务] 未找到蓝牙服务 ($svcName)" 'Yellow' 'WARN'
            continue
        }
        Clear-TransitionState "svc-missing-$svcName"

        if ($service.Status -eq 'Running') {
            $healthy++
            Clear-TransitionState "svc-$svcName" "[服务] $svcName 已恢复运行"
            continue
        }

        if ($service.StartType -eq 'Disabled') {
            Log-TransitionWarning "svc-$svcName" 'disabled' "[服务] $svcName 已被设为禁用 (Disabled)，跳过自动拉起" 'Yellow' 'WARN'
            continue
        }

        if (-not $isAdmin) {
            if (-not $script:serviceWarnedNonAdmin) {
                Log-Message "[服务] $svcName 当前状态: $($service.Status)，缺少管理员权限无法自动拉起" 'Yellow' 'WARN'
                $script:serviceWarnedNonAdmin = $true
            }
            continue
        }

        if (-not (Test-CooldownElapsed $script:lastServiceAttempt $svcName $ServiceRetryCooldownSeconds)) {
            continue
        }
        Set-CooldownNow $script:lastServiceAttempt $svcName

        $actionText = if ($service.Status -eq 'Stopped') { '启动' } else { '重启' }
        Log-Message "[服务] $svcName 状态异常: $($service.Status)，正在$actionText..." 'Yellow' 'WARN'
        try {
            if ($service.Status -eq 'Stopped') {
                Start-Service -Name $svcName -ErrorAction Stop
            }
            else {
                Restart-Service -Name $svcName -Force -ErrorAction Stop
            }
            Start-Sleep -Seconds 2
            $service.Refresh()
            if ($service.Status -eq 'Running') {
                $healthy++
                Clear-TransitionState "svc-$svcName"
                Log-Message "[服务] $svcName 已成功恢复为 Running" 'Green' 'INFO'
            }
            else {
                Log-TransitionWarning "svc-$svcName" "$($service.Status)" "[服务] $svcName ${actionText}后状态仍为 $($service.Status)" 'Red' 'ERROR'
            }
        }
        catch {
            Log-TransitionWarning "svc-$svcName" "err:$_" "[服务] $actionText $svcName 失败: $_" 'Red' 'ERROR'
        }
    }

    return @{
        Healthy = $healthy
        Total   = $total
        AllOk   = ($healthy -eq $total)
    }
}
#endregion

#region 3. 蓝牙无线电（Radio）状态检测
function Initialize-RadioApi {
    if ($script:radioApiState -ne 'uninitialized') {
        return ($script:radioApiState -eq 'ready')
    }
    try {
        Add-Type -AssemblyName System.Runtime.WindowsRuntime -ErrorAction Stop
        [void][Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime]
        [void][Windows.Devices.Radios.RadioState, Windows.System.Devices, ContentType = WindowsRuntime]
        [void][Windows.Devices.Radios.RadioAccessStatus, Windows.System.Devices, ContentType = WindowsRuntime]
        $script:radioAsTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
            $_.Name -eq 'AsTask' -and
            $_.GetParameters().Count -eq 1 -and
            $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
        })[0]
        if ($null -eq $script:radioAsTask) {
            $script:radioApiState = 'unavailable'
            return $false
        }
        $script:radioApiState = 'ready'
        return $true
    }
    catch {
        $script:radioApiState = 'unavailable'
        return $false
    }
}

function Test-BluetoothRadio {
    if (-not (Initialize-RadioApi)) {
        return 'Unknown'
    }
    try {
        $getTask = $script:radioAsTask.MakeGenericMethod([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]).Invoke($null, @([Windows.Devices.Radios.Radio]::GetRadiosAsync()))
        if (-not $getTask.Wait(3000)) {
            return 'Timeout'
        }
        $btRadios = @($getTask.Result | Where-Object { $_.Kind -eq 'Bluetooth' })
        if ($btRadios.Count -eq 0) {
            Log-TransitionWarning 'radio-missing' 'missing' '[无线电] 未检测到蓝牙无线电开关' 'Yellow' 'WARN'
            return 'None'
        }
        Clear-TransitionState 'radio-missing'

        $states = @()
        foreach ($radio in $btRadios) {
            $state = [string]$radio.State
            if ($state -eq 'Off') {
                if ($AutoEnableRadio) {
                    if (Test-CooldownElapsed $script:lastRepairAttempt "radio:$($radio.Name)" $AdapterResetCooldownSeconds) {
                        Set-CooldownNow $script:lastRepairAttempt "radio:$($radio.Name)"
                        Log-Message "[无线电] $($radio.Name) 当前为关闭状态，尝试自动开启..." 'Yellow' 'WARN'
                        try {
                            $setTask = $script:radioAsTask.MakeGenericMethod([Windows.Devices.Radios.RadioAccessStatus]).Invoke($null, @($radio.SetStateAsync([Windows.Devices.Radios.RadioState]::On)))
                            if ($setTask.Wait(5000)) {
                                $state = [string]$radio.State
                                Log-Message "[无线电] $($radio.Name) 开启请求结果: $($setTask.Result)，当前状态: $state" 'Green' 'INFO'
                            }
                            else {
                                Log-Message "[无线电] $($radio.Name) 开启请求超时" 'Red' 'ERROR'
                            }
                        }
                        catch {
                            Log-Message "[无线电] $($radio.Name) 开启失败: $_" 'Red' 'ERROR'
                        }
                    }
                }
                else {
                    Log-TransitionWarning "radio-$($radio.Name)" 'Off' "[无线电] $($radio.Name) 当前处于关闭状态 (Off)，请在系统设置中开启（或将脚本中 `$AutoEnableRadio 设为 `$true）" 'Yellow' 'WARN'
                }
            }
            elseif ($state -eq 'On') {
                Clear-TransitionState "radio-$($radio.Name)" "[无线电] $($radio.Name) 已恢复开启 (On)"
            }
            $states += $state
        }

        if ($states -contains 'Off') { return 'Off' }
        if ($states -contains 'On') { return 'On' }
        return ($states -join ',')
    }
    catch {
        return 'Unknown'
    }
}
#endregion

#region 4. 适配器健康检测与在位设备节点修复
function Reset-PnpNodeWithVerify([string]$instanceId, [string]$label, [string]$tag) {
    try {
        Disable-PnpDevice -InstanceId $instanceId -Confirm:$false -ErrorAction Stop
        Start-Sleep -Seconds 2
        Enable-PnpDevice -InstanceId $instanceId -Confirm:$false -ErrorAction Stop
        Start-Sleep -Seconds 3

        $recheck = Get-PnpDevice -InstanceId $instanceId -ErrorAction SilentlyContinue
        if ($recheck -and $recheck.Status -eq 'OK') {
            Log-Message "[$tag] $label 已恢复正常 (OK)" 'Green' 'INFO'
            return $true
        }
        $afterStatus = if ($recheck) { "$($recheck.Status)/$($recheck.Problem)" } else { '节点不存在' }
        Log-Message "[$tag] $label 重置后仍异常 ($afterStatus)" 'Red' 'ERROR'
        return $false
    }
    catch {
        Log-Message "[$tag] $label 重置失败: $_" 'Red' 'ERROR'
        return $false
    }
}

function Test-BluetoothAdapters {
    param([hashtable]$Snapshot)

    $adapters = @($Snapshot.Adapters)
    if ($adapters.Count -eq 0) {
        Log-TransitionWarning 'adapter-missing' 'missing' '[适配器] 未检测到任何在位的蓝牙适配器（请检查 USB 接口或硬件开关）' 'Red' 'ERROR'
        return 'MISSING'
    }
    Clear-TransitionState 'adapter-missing' '[适配器] 已重新检测到蓝牙适配器'

    $okCount = 0
    foreach ($adapter in $adapters) {
        $id = $adapter.InstanceId
        $name = if ($adapter.FriendlyName) { $adapter.FriendlyName } else { $id }
        $problem = [string]$adapter.Problem

        if ($adapter.Status -eq 'OK') {
            $okCount++
            Clear-TransitionState "adapter-$id" "[适配器] $name 已恢复正常 (OK)"
            continue
        }

        if ($problem -eq 'CM_PROB_DISABLED' -and -not $ReenableDisabledDevices) {
            Log-TransitionWarning "adapter-$id" 'disabled' "[适配器] $name 处于手动禁用状态 ($problem)，跳过自动重置" 'Yellow' 'WARN'
            continue
        }

        if (-not $AutoResetAdapter) {
            Log-TransitionWarning "adapter-$id" "$($adapter.Status):$problem" "[适配器] $name 状态异常 ($($adapter.Status)/$problem)" 'Red' 'ERROR'
            continue
        }

        if (-not $isAdmin) {
            if (-not $script:adapterWarnedNonAdmin) {
                Log-Message "[适配器] $name 状态异常 ($($adapter.Status)/$problem)，缺少管理员权限无法自动重置" 'Yellow' 'WARN'
                $script:adapterWarnedNonAdmin = $true
            }
            continue
        }

        if (-not (Test-CooldownElapsed $script:lastRepairAttempt "adapter:$id" $AdapterResetCooldownSeconds)) {
            continue
        }
        Set-CooldownNow $script:lastRepairAttempt "adapter:$id"
        Log-Message "[适配器] $name 状态异常 ($($adapter.Status)/$problem)，尝试重置适配器..." 'Yellow' 'WARN'
        if (Reset-PnpNodeWithVerify -InstanceId $id -Label $name -Tag '适配器') {
            $okCount++
            Clear-TransitionState "adapter-$id"
        }
    }

    if ($okCount -eq $adapters.Count) { return 'OK' }
    if ($okCount -gt 0) { return "$okCount/$($adapters.Count)" }
    return 'ERR'
}

function Update-ConnectedDeviceStats {
    param(
        [hashtable]$Snapshot,
        [switch]$Force
    )

    if (-not $Force -and ((Get-Date) - $script:lastStatsCheckAt).TotalSeconds -lt $DeviceStatsInterval) {
        return
    }
    $script:lastStatsCheckAt = Get-Date

    $devNodes = @($Snapshot.DevNodes)
    if ($devNodes.Count -eq 0) {
        $script:lastConnectedSummary = '0/0'
        return
    }

    $physical = @{}
    foreach ($dev in $devNodes) {
        if ($TargetDeviceName -and $dev.FriendlyName -notmatch [regex]::Escape($TargetDeviceName)) {
            continue
        }
        $key = Get-PhysicalDeviceKey $dev.InstanceId
        if (-not $physical.ContainsKey($key)) {
            $physical[$key] = $false
        }
        if ($physical[$key]) { continue }
        try {
            $prop = Get-PnpDeviceProperty -InstanceId $dev.InstanceId -KeyName '{83DA6326-97A6-4088-9453-A1923F573B29} 15' -ErrorAction SilentlyContinue
            if ($prop -and $prop.Data -eq $true) {
                $physical[$key] = $true
            }
        } catch {}
    }

    $total = $physical.Count
    $connected = @($physical.Values | Where-Object { $_ -eq $true }).Count
    $script:lastConnectedSummary = "$connected/$total"
}

function Repair-BluetoothConnections {
    param([hashtable]$Snapshot)

    if (-not $AutoReconnect) { return }

    try {
        # 关键修复：去掉原脚本的 -Status OK，改用 -PresentOnly，既让异常处理可达，又避开历史幽灵设备
        $nodes = @($Snapshot.Nodes)
        if ($nodes.Count -eq 0) { return }

        # 优先处理主设备节点（DEV_），再处理子服务节点
        $ordered = @($nodes | Sort-Object @{ Expression = { if ($_.InstanceId -match '^(BTHENUM|BTHLE)\\DEV_') { 0 } else { 1 } } })

        foreach ($device in $ordered) {
            $id = $device.InstanceId
            $name = if ($device.FriendlyName) { $device.FriendlyName } else { $id }
            $status = [string]$device.Status
            $problem = [string]$device.Problem

            if ($TargetDeviceName -and $name -notmatch [regex]::Escape($TargetDeviceName)) {
                continue
            }

            if ($status -eq 'OK') {
                Clear-TransitionState "dev-$id" "[设备] $name 已恢复正常 (OK)"
                continue
            }

            # 幽灵节点跳过（双重保险）
            if ($problem -eq 'CM_PROB_PHANTOM' -or -not $device.Present) {
                continue
            }

            if ($problem -eq 'CM_PROB_DISABLED' -and -not $ReenableDisabledDevices) {
                Log-TransitionWarning "dev-$id" 'disabled' "[设备] $name 处于手动禁用状态 ($problem)，跳过自动重连" 'Yellow' 'WARN'
                continue
            }

            if (-not $isAdmin) {
                if (-not $script:reconnectWarnedNonAdmin) {
                    Log-Message "[设备] $name 状态异常 ($status/$problem)，缺少管理员权限无法自动重置" 'Yellow' 'WARN'
                    $script:reconnectWarnedNonAdmin = $true
                }
                continue
            }

            if (-not (Test-CooldownElapsed $script:lastRepairAttempt "dev:$id" $ReconnectCooldownSeconds)) {
                continue
            }
            Set-CooldownNow $script:lastRepairAttempt "dev:$id"

            Log-Message "[设备] $name 连接/驱动异常 ($status/$problem)，尝试重置重连..." 'Yellow' 'WARN'
            if (Reset-PnpNodeWithVerify -InstanceId $id -Label $name -Tag '设备') {
                Clear-TransitionState "dev-$id"
            }
        }
    }
    catch {
        Log-Message "[设备] 检测蓝牙设备失败: $_" 'Yellow' 'WARN'
    }
}
#endregion

# ========== 单实例互斥锁（-Once 自检不占锁） ==========
if (-not $Once) {
    try {
        $script:mutex = New-Object System.Threading.Mutex($false, 'Local\NexusFieldDeck.BluetoothKeepAlive')
        try {
            $script:mutexOwned = $script:mutex.WaitOne(3000)
        }
        catch [System.Threading.AbandonedMutexException] {
            # 上一实例被强杀时遗留的放弃锁，直接接管
            $script:mutexOwned = $true
        }
        if (-not $script:mutexOwned) {
            Write-Host "[提示] 已有另一个蓝牙连接保活脚本实例正在运行，本实例自动退出。" -ForegroundColor Yellow
            exit 0
        }
    }
    catch {
        # 互斥锁创建异常不阻塞保活主流程
        $script:mutex = $null
        $script:mutexOwned = $false
    }
}

try {
    Write-Host "========================================" -ForegroundColor Cyan
    Write-Host "  蓝牙连接保活脚本已启动" -ForegroundColor Cyan
    Write-Host "  权限: $(if ($isAdmin) { '管理员' } else { '标准用户（受限）' }) | 间隔: ${CheckInterval}s" -ForegroundColor Gray
    Write-Host "  监控服务: $($MonitoredServices -join ', ')" -ForegroundColor Gray
    if ($TargetDeviceName) {
        Write-Host "  限定设备: $TargetDeviceName" -ForegroundColor Gray
    }
    Write-Host "  日志: $LogFile" -ForegroundColor Gray
    Write-Host "========================================" -ForegroundColor Cyan
    Write-Host ""
    Write-FileLog "蓝牙连接保活脚本启动 isAdmin=$isAdmin once=$Once interval=${CheckInterval}s"

    # ========== 初始化执行 ==========
    $initSnap = Get-PresentBluetoothSnapshot
    $null = Disable-BluetoothPowerManagement -Snapshot $initSnap
    Test-PowerPlanUsbSuspend
    $svcState = Test-BluetoothServices
    $adapterState = Test-BluetoothAdapters -Snapshot $initSnap
    $radioState = if ($svcState.AllOk -and $adapterState -ne 'MISSING') { Test-BluetoothRadio } else { 'Unknown' }
    $script:lastRadioState = $radioState
    Update-ConnectedDeviceStats -Snapshot $initSnap -Force
    Repair-BluetoothConnections -Snapshot $initSnap

    if ($Once) {
        $timestamp = Get-Date -Format 'HH:mm:ss'
        $summary = "[$timestamp] 自检完成 | 适配器:$adapterState | 服务:$($svcState.Healthy)/$($svcState.Total) | 无线电:$radioState | 已连接:$($script:lastConnectedSummary)"
        Log-Message $summary 'Cyan' 'INFO'
        exit 0
    }

    Write-Host ""
    Write-Host "开始循环监控，按 Ctrl+C 退出..." -ForegroundColor DarkYellow
    Write-Host ""

    # ========== 主循环 ==========
    $checkCount = 0
    while ($true) {
        $checkCount++
        $timestamp = Get-Date -Format 'HH:mm:ss'

        $svcState = Test-BluetoothServices
        $snapshot = Get-PresentBluetoothSnapshot
        $adapterState = Test-BluetoothAdapters -Snapshot $snapshot

        if ($svcState.AllOk -and $adapterState -ne 'MISSING') {
            $script:lastRadioState = Test-BluetoothRadio
        }
        else {
            $script:lastRadioState = 'Unknown'
        }

        if (((Get-Date) - $script:lastPowerCheckAt).TotalSeconds -ge $PowerCheckInterval) {
            $null = Disable-BluetoothPowerManagement -Snapshot $snapshot -Quiet
        }

        Repair-BluetoothConnections -Snapshot $snapshot
        Update-ConnectedDeviceStats -Snapshot $snapshot

        for ($remaining = $CheckInterval; $remaining -ge 1; $remaining--) {
            Update-Status "[$timestamp] #$checkCount 适配器:$adapterState 服务:$($svcState.Healthy)/$($svcState.Total) 无线电:$($script:lastRadioState) 已连接:$($script:lastConnectedSummary) (${remaining}s)"
            Start-Sleep -Seconds 1
        }
    }
}
finally {
    Clear-StatusLine
    Write-FileLog "蓝牙连接保活脚本退出"
    if ($script:mutex -and $script:mutexOwned) {
        try { $script:mutex.ReleaseMutex() } catch {}
    }
    if ($script:mutex) {
        try { $script:mutex.Dispose() } catch {}
    }
}
