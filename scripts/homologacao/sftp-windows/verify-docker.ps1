
Set-StrictMode -Version Latest
function Read-Field($Object,[string]$Field,[string]$Path) {
 if($null -eq $Object){throw "$Path : required parent missing"}
 $property=$Object.PSObject.Properties[$Field]
 if($null -eq $property){throw "$Path : required property missing"}
 return ,$property.Value
}
function Fail-Field([string]$Field,$Expected,$Observed) {
 $e=ConvertTo-Json -InputObject $Expected -Compress -Depth 4
 $o=ConvertTo-Json -InputObject $Observed -Compress -Depth 4
 throw "$Field : expected=$e observed=$o"
}
function Equal-Field([string]$Field,$Expected,$Observed) {
 if($null -eq $Expected){if($null -ne $Observed){Fail-Field $Field $Expected $Observed};return}
 if($Expected -is [bool]){if($Observed -isnot [bool] -or $Expected -ne $Observed){Fail-Field $Field $Expected $Observed};return}
 if($Expected -is [string]){if($Observed -isnot [string] -or $Expected -cne $Observed){Fail-Field $Field $Expected $Observed};return}
 $integerTypes=@([sbyte],[byte],[int16],[uint16],[int32],[uint32],[int64],[uint64])
 if($integerTypes -notcontains $Expected.GetType() -or $null -eq $Observed -or $integerTypes -notcontains $Observed.GetType()){
  Fail-Field $Field $Expected $Observed
 }
 # Decimal represents every Int64/UInt64 value exactly, without overflow.
 if([decimal]$Expected -ne [decimal]$Observed){Fail-Field $Field $Expected $Observed}
}
function List-Values($Value,[string]$Field='Collection') {
 if($null -ne $Value){foreach($item in $Value){if($null -eq $item){throw "$Field : null entry rejected"};$item}}
}
function Sequence-Fields([string]$Field,$Expected,$Observed,[switch]$Unordered) {
 $e=@(List-Values $Expected "$Field.Expected");$o=@(List-Values $Observed $Field)
 if($Unordered){$e=@($e|Sort-Object -CaseSensitive);$o=@($o|Sort-Object -CaseSensitive)}
 Equal-Field "$Field.Count" $e.Count $o.Count
 for($j=0;$j -lt $e.Count;$j++){Equal-Field "$Field[$j]" $e[$j] $o[$j]}
}
function Property-Names($Object,[string]$Field) {
 if($null -eq $Object){return}
 if($Object -isnot [System.Management.Automation.PSCustomObject]){throw "$Field : expected JSON object"}
 @($Object.PSObject.Properties | ForEach-Object { $_.Name })
}
function Check-Ports([string]$Field,$Ports,[string]$Mode) {
 if($Mode -eq 'exited'){
  if($null -eq $Ports){return}
  $keys=@(Property-Names $Ports $Field)
  foreach($key in $keys){
   if($key -cnotin @('22/tcp','2222/tcp')){Fail-Field "$Field.Keys" @('22/tcp','2222/tcp') $keys}
   $entries=Read-Field $Ports $key "$Field.$key"
   if($null -eq $entries){continue}
   if($entries -isnot [array]){Fail-Field "$Field.$key" 'null or empty array' $entries}
   Equal-Field "$Field.$key.Count" 0 $entries.Count
  }
  return
 }
 Sequence-Fields "$Field.Keys" @('2222/tcp') @(Property-Names $Ports) -Unordered
 $entries=Read-Field $Ports '2222/tcp' "$Field.2222/tcp"
 if($entries -isnot [array]){Fail-Field "$Field.2222/tcp" 'one-element array' $entries}
 Equal-Field "$Field.2222/tcp.Count" 1 $entries.Count
 Equal-Field "$Field.HostIp" '127.0.0.1' (Read-Field $entries[0] 'HostIp' "$Field.HostIp")
 Equal-Field "$Field.HostPort" '2222' (Read-Field $entries[0] 'HostPort' "$Field.HostPort")
}
function Verify-Sftp($Inspect,$Network,$WindowsListeners,[ValidateSet('exited','running')][string]$Mode='exited') {
 $p='mvp05b16-win-native-r01'
 Equal-Field 'Id' '1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1' (Read-Field $Inspect 'Id' 'Id')
 Equal-Field 'Name' "/$p-sftp" (Read-Field $Inspect 'Name' 'Name')
 Equal-Field 'Image' 'sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c' (Read-Field $Inspect 'Image' 'Image')
 $h=Read-Field $Inspect 'HostConfig' 'HostConfig';$c=Read-Field $Inspect 'Config' 'Config';$s=Read-Field $Inspect 'State' 'State';$ns=Read-Field $Inspect 'NetworkSettings' 'NetworkSettings'
 $expected=@{ReadonlyRootfs=$true;Privileged=$false;PublishAllPorts=$false;NetworkMode="$p-net";IpcMode='none';PidMode='';UTSMode='';UsernsMode='';CgroupnsMode='private';Runtime='runc';AutoRemove=$false;Memory=268435456;MemorySwap=268435456;NanoCpus=1000000000;PidsLimit=32}
 foreach($f in $expected.Keys){Equal-Field "HostConfig.$f" $expected[$f] (Read-Field $h $f "HostConfig.$f")}
 $caps=@(List-Values (Read-Field $h 'CapAdd' 'HostConfig.CapAdd') 'HostConfig.CapAdd'|ForEach-Object {if($_ -isnot [string]){throw 'HostConfig.CapAdd : non-string'};$_ -creplace '^CAP_',''})
 Sequence-Fields 'HostConfig.CapAdd' @('SETUID','SETGID','SYS_CHROOT') $caps -Unordered
 Sequence-Fields 'HostConfig.CapDrop' @('ALL') (Read-Field $h 'CapDrop' 'HostConfig.CapDrop') -Unordered
 Sequence-Fields 'HostConfig.GroupAdd' @('10003') (Read-Field $h 'GroupAdd' 'HostConfig.GroupAdd') -Unordered
 Sequence-Fields 'HostConfig.SecurityOpt' @('no-new-privileges:true') (Read-Field $h 'SecurityOpt' 'HostConfig.SecurityOpt') -Unordered
 foreach($f in @('Binds','VolumesFrom','Devices','DeviceRequests','DeviceCgroupRules','Links','ExtraHosts','Dns','DnsOptions','DnsSearch')){Sequence-Fields "HostConfig.$f" @() (Read-Field $h $f "HostConfig.$f")}
 $rp=Read-Field $h 'RestartPolicy' 'RestartPolicy'
 Equal-Field 'RestartPolicy.Name' 'no' (Read-Field $rp 'Name' 'RestartPolicy.Name')
 Equal-Field 'RestartPolicy.MaximumRetryCount' 0 (Read-Field $rp 'MaximumRetryCount' 'RestartPolicy.MaximumRetryCount')
 Equal-Field 'Config.User' '0:0' (Read-Field $c 'User' 'Config.User')
 Sequence-Fields 'Config.Entrypoint' @('/usr/sbin/sshd','-D','-e','-f','/etc/ibd-sftp/sshd_config') (Read-Field $c 'Entrypoint' 'Config.Entrypoint')
 Sequence-Fields 'Config.Cmd' @() (Read-Field $c 'Cmd' 'Config.Cmd')
 $lab=Read-Field $c 'Labels' 'Config.Labels';Equal-Field 'Config.Labels.ibd.lab' $p (Read-Field $lab 'ibd.lab' 'Config.Labels.ibd.lab')
 $hc=Read-Field $c 'Healthcheck' 'Healthcheck';Sequence-Fields 'Healthcheck.Test' @('NONE') (Read-Field $hc 'Test' 'Healthcheck.Test')
 $log=Read-Field $h 'LogConfig' 'LogConfig';Equal-Field 'LogConfig.Type' 'local' (Read-Field $log 'Type' 'LogConfig.Type')
 $opts=Read-Field $log 'Config' 'LogConfig.Config';Sequence-Fields 'LogConfig.Keys' @('max-file','max-size') @(Property-Names $opts 'LogConfig.Config') -Unordered
 Equal-Field 'LogConfig.max-size' '10m' (Read-Field $opts 'max-size' 'LogConfig.max-size');Equal-Field 'LogConfig.max-file' '2' (Read-Field $opts 'max-file' 'LogConfig.max-file')
 $tmp=Read-Field $h 'Tmpfs' 'Tmpfs';Sequence-Fields 'Tmpfs.Paths' @('/run/sshd') @(Property-Names $tmp 'Tmpfs') -Unordered
 $tmpOptions=Read-Field $tmp '/run/sshd' 'Tmpfs./run/sshd';if($tmpOptions -isnot [string]){throw 'Tmpfs options : non-string'}
 Sequence-Fields 'Tmpfs.Options' @('rw','nosuid','nodev','noexec','size=1m','uid=0','gid=0','mode=0755') @($tmpOptions.Split(',')) -Unordered
 $ul=@(List-Values (Read-Field $h 'Ulimits' 'Ulimits') 'Ulimits');Equal-Field 'Ulimits.Count' 1 $ul.Count
 Equal-Field 'Ulimits.Name' 'core' (Read-Field $ul[0] 'Name' 'Ulimits.Name');Equal-Field 'Ulimits.Soft' 0 (Read-Field $ul[0] 'Soft' 'Ulimits.Soft');Equal-Field 'Ulimits.Hard' 0 (Read-Field $ul[0] 'Hard' 'Ulimits.Hard')
 Check-Ports 'HostConfig.PortBindings' (Read-Field $h 'PortBindings' 'HostConfig.PortBindings') 'running'
 $expectedMounts=@{'/etc/ibd-sftp/hostkeys'=@("$p-keys",$true,'hostkeys');'/etc/ibd-sftp/authorized_keys'=@("$p-keys",$true,'authorized_keys');'/srv/sftp/inbox'=@("$p-inbox",$false,'')}
 $hm=@(List-Values (Read-Field $h 'Mounts' 'HostConfig.Mounts') 'HostConfig.Mounts')
 Sequence-Fields 'HostConfig.Mounts.Targets' @($expectedMounts.Keys) @($hm|ForEach-Object {Read-Field $_ 'Target' 'Mount.Target'}) -Unordered
 foreach($m in $hm){
  $t=Read-Field $m 'Target' 'Mount.Target';$e=$expectedMounts[$t]
  Equal-Field "Mount[$t].Type" 'volume' (Read-Field $m 'Type' "Mount[$t].Type")
  Equal-Field "Mount[$t].Source" $e[0] (Read-Field $m 'Source' "Mount[$t].Source")
  $ro=$m.PSObject.Properties['ReadOnly'];$rv=if($null -eq $ro){$false}else{$ro.Value};Equal-Field "Mount[$t].ReadOnly" $e[1] $rv
  $vo=Read-Field $m 'VolumeOptions' "Mount[$t].VolumeOptions";Equal-Field "Mount[$t].NoCopy" $true (Read-Field $vo 'NoCopy' "Mount[$t].NoCopy")
  $sp=$vo.PSObject.Properties['Subpath'];$sv=if($null -eq $sp){''}else{$sp.Value};Equal-Field "Mount[$t].Subpath" $e[2] $sv
 }
 $em=@(List-Values (Read-Field $Inspect 'Mounts' 'Mounts') 'Mounts')
 Sequence-Fields 'Mounts.Destinations' @($expectedMounts.Keys) @($em|ForEach-Object {Read-Field $_ 'Destination' 'Mount.Destination'}) -Unordered
 foreach($m in $em){$t=Read-Field $m 'Destination' 'Mount.Destination';$e=$expectedMounts[$t];Equal-Field "EffectiveMount[$t].Type" 'volume' (Read-Field $m 'Type' "EffectiveMount[$t].Type");Equal-Field "EffectiveMount[$t].Name" $e[0] (Read-Field $m 'Name' "EffectiveMount[$t].Name");Equal-Field "EffectiveMount[$t].RW" (-not $e[1]) (Read-Field $m 'RW' "EffectiveMount[$t].RW")}
 Equal-Field 'Network.Id' '53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b' (Read-Field $Network 'Id' 'Network.Id')
 Equal-Field 'Network.Name' "$p-net" (Read-Field $Network 'Name' 'Network.Name');Equal-Field 'Network.Driver' 'bridge' (Read-Field $Network 'Driver' 'Network.Driver');Equal-Field 'Network.Internal' $false (Read-Field $Network 'Internal' 'Network.Internal')
 $networks=Read-Field $ns 'Networks' 'NetworkSettings.Networks';Sequence-Fields 'NetworkSettings.Networks' @("$p-net") @(Property-Names $networks 'NetworkSettings.Networks') -Unordered
 Equal-Field 'State.Status' $Mode (Read-Field $s 'Status' 'State.Status');Equal-Field 'State.Running' ($Mode -eq 'running') (Read-Field $s 'Running' 'State.Running')
 foreach($f in @('OOMKilled','Restarting','Paused','Dead')){Equal-Field "State.$f" $false (Read-Field $s $f "State.$f")}
 Equal-Field 'State.Error' '' (Read-Field $s 'Error' 'State.Error');Equal-Field 'RestartCount' 0 (Read-Field $Inspect 'RestartCount' 'RestartCount')
 $effectivePorts=Read-Field $ns 'Ports' 'NetworkSettings.Ports';Check-Ports 'NetworkSettings.Ports' $effectivePorts $Mode
 $listeners=@(List-Values $WindowsListeners 'Windows.Listeners')
 if($Mode -eq 'exited'){Equal-Field 'State.Pid' 0 (Read-Field $s 'Pid' 'State.Pid');Equal-Field 'Windows.Listeners.Count' 0 $listeners.Count}
 else {if((Read-Field $s 'Pid' 'State.Pid') -le 0){throw 'State.Pid : expected positive PID'};Equal-Field 'Windows.Listeners.Count' 1 $listeners.Count;Equal-Field 'Windows.LocalAddress' '127.0.0.1' (Read-Field $listeners[0] 'LocalAddress' 'Windows.LocalAddress');Equal-Field 'Windows.LocalPort' 2222 (Read-Field $listeners[0] 'LocalPort' 'Windows.LocalPort')}
}
