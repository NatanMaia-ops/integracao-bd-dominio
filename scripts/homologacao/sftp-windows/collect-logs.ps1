
Set-StrictMode -Version Latest
function Invoke-CapturedProcess {
 param([string]$FileName,[string]$Arguments,[int]$TimeoutMs=10000)
 if(-not [IO.Path]::IsPathRooted($FileName) -or -not (Test-Path -LiteralPath $FileName -PathType Leaf)){throw 'Collector executable path invalid'}
 $psi=New-Object Diagnostics.ProcessStartInfo
 $psi.FileName=$FileName
 $psi.Arguments=$Arguments
 $psi.UseShellExecute=$false
 $psi.CreateNoWindow=$true
 $psi.RedirectStandardOutput=$true
 $psi.RedirectStandardError=$true
 $psi.StandardOutputEncoding=New-Object Text.UTF8Encoding($false)
 $psi.StandardErrorEncoding=New-Object Text.UTF8Encoding($false)
 $process=New-Object Diagnostics.Process
 $process.StartInfo=$psi
 try {
  if(-not $process.Start()){throw 'Collector process did not start'}
  $outTask=$process.StandardOutput.ReadToEndAsync()
  $errTask=$process.StandardError.ReadToEndAsync()
  $timedOut=-not $process.WaitForExit($TimeoutMs)
  if($timedOut){$process.Kill();$process.WaitForExit()}
  [pscustomobject]@{
   ExitCode=$process.ExitCode
   TimedOut=$timedOut
   Stdout=$outTask.GetAwaiter().GetResult()
   Stderr=$errTask.GetAwaiter().GetResult()
  }
 } finally {$process.Dispose()}
}
function Get-SftpLogCapture {
 param([string]$DockerPath,[string]$Since='')
 if($Since -ne '' -and $Since -notmatch '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$'){throw 'Collector Since must be UTC RFC3339'}
 $arguments='--context desktop-linux logs --timestamps --tail 200'
 if($Since -ne ''){$arguments+=' --since '+$Since}
 $arguments+=' mvp05b16-win-native-r01-sftp'
 $capture=Invoke-CapturedProcess $DockerPath $arguments
 $capture|Add-Member -NotePropertyName Since -NotePropertyValue $Since
 return $capture
}
function Test-SftpLogCapture {
 param($Capture,[ValidateSet('Current','Historical')][string]$Mode='Current')
 foreach($field in @('ExitCode','TimedOut','Stdout','Stderr','Since')){
  if($null -eq $Capture -or $null -eq $Capture.PSObject.Properties[$field]){throw "Collector.$field missing"}
 }
 if($Capture.Stdout -isnot [string] -or $Capture.Stderr -isnot [string] -or $Capture.TimedOut -isnot [bool] -or $Capture.ExitCode -isnot [int]){throw 'Collector field type invalid'}
 $stamp='^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z '
 $ready=$false;$critical=$false;$terminated=$false;$unknown=$false
 foreach($stream in @($Capture.Stdout,$Capture.Stderr)){
  foreach($raw in ($stream -split "\r?\n")){
   $line=$raw -replace $stamp,''
   if([string]::IsNullOrWhiteSpace($line)){continue}
   if($line -cmatch '^Server listening on 0\.0\.0\.0 port 2222\.$'){$ready=$true;continue}
   if($line -cmatch '^Received signal (?:1|2|15); terminating\.$'){$terminated=$true;continue}
   if($line -match '(?i)(?:^|\s)(?:fatal|error):|Cannot bind any address|Bind to port .* failed|Could not load host key|no hostkeys available|Missing privilege separation directory|Bad configuration option'){$critical=$true}
   # Unknown output is not silently accepted as benign.
   $unknown=$true
  }
 }
 $reason=if($Capture.TimedOut){'CollectorTimeout'}
 elseif($Capture.ExitCode -ne 0){'DockerExitCode'}
 elseif($Mode -eq 'Historical'){'HistoricalLogsCannotProveCurrentReadiness'}
 elseif($critical){'CriticalSshLog'}
 elseif($unknown){'UnrecognizedLogOutput'}
 elseif(-not $ready){'ListenerMessageMissing'}
 elseif($Mode -eq 'Current' -and [string]::IsNullOrWhiteSpace($Capture.Since)){'CurrentStartScopeMissing'}
 elseif($Mode -eq 'Current' -and $terminated){'TerminationObserved'}
 else{'None'}
 [pscustomobject]@{
  Result=if($reason -eq 'None'){'PASS'}else{'NO-GO'}
  Mode=$Mode
  Reason=$reason
  DockerExitCode=$Capture.ExitCode
  ListenerObserved=$ready
  CriticalObserved=$critical
  TerminationObserved=$terminated
  UnknownOutput=$unknown
  StdoutLength=$Capture.Stdout.Length
  StderrLength=$Capture.Stderr.Length
 }
}
