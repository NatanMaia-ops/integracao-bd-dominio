#requires -Version 5.1
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$Bundle='C:\Users\natan\AppData\Local\Temp\ibd-g8-dependencies-579f075785ab4fa0b3bb5547c375f49b'
$Wheel='C:\Users\natan\AppData\Local\Temp\ibd-wheel-08692030252b4ec99ab4b0f427bf053b\integracao_bd_dominio-0.1.0-py3-none-any.whl'
$WheelHash='E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED'
$InventoryHash='33CAE7CA2AC86B4828B6B997015F9CA72BC995CC2C67B0E287CEB5BE566CD897'
$FontHash='7DA195A74C55BEF988D0D48F9508BD5D849425C1770DBA5D7BFC6CE9ED848954'
$Image='python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e'
function Hash([string]$Path){(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant()}
function Check([string]$Path,[string]$Expected){if((Hash $Path) -cne $Expected.ToUpperInvariant()){throw "Hash mismatch: $Path"}}
function Assert-DependencySet([string]$Directory,$Entries){
    if(@($Entries).Count -ne 28){throw 'Expected exactly 28 dependencies'}
    $allowed=@{}
    foreach($e in $Entries){
        if($e.filename -notmatch '^[A-Za-z0-9_.+-]+\.whl$' -or $allowed.ContainsKey($e.filename)){throw 'Invalid or duplicate wheel name'}
        $allowed[$e.filename]=$true
        $p=Join-Path $Directory $e.filename
        $item=Get-Item -LiteralPath $p -Force
        if($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Dependency must be a regular file'}
        Check $p $e.sha256
        if((Get-Item -LiteralPath $p).Length -ne $e.size){throw 'Dependency size mismatch'}
    }
    $actual=@(Get-ChildItem -LiteralPath $Directory -Force)
    if($actual.Count -ne 28){throw 'Dependency directory is not closed'}
    foreach($f in $actual){if($f.PSIsContainer -or ($f.Attributes -band [IO.FileAttributes]::ReparsePoint) -or -not $allowed.ContainsKey($f.Name)){throw 'Unexpected dependency entry'}}
}
function Docker([string[]]$Arguments){
    $old=$ErrorActionPreference
    try{$ErrorActionPreference='Continue';$lines=@(& $script:DockerExe @Arguments 2>&1);$code=$LASTEXITCODE}finally{$ErrorActionPreference=$old}
    if($code -ne 0){throw ('Docker failed: '+($lines -join [Environment]::NewLine))}
    ($lines | ForEach-Object {$_.ToString()}) -join [Environment]::NewLine
}
function Inspect-One([string]$Json){
    $r=ConvertFrom-Json -InputObject $Json
    if($r -isnot [array] -or $r.Count -ne 1){throw 'Unexpected inspect response'}
    $r[0]
}
function Read-ResultMarker([string]$Logs){
    $markers=@($Logs -split '\r?\n' | Where-Object {$_.StartsWith('IBD_G8_RESULT=')})
    if($markers.Count -ne 1){throw 'Missing/duplicate structured result; preserve logs'}
    $markers[0].Substring('IBD_G8_RESULT='.Length) | ConvertFrom-Json
}
function Assert-ContainerConfig($c,[string]$ImageId,$Mounts){
    if($c.State.Status -cne 'created' -or $c.Image -cne $ImageId -or $c.Config.User -cne '1000:1000' -or
       $c.HostConfig.NetworkMode -cne 'none' -or -not $c.HostConfig.ReadonlyRootfs -or $c.HostConfig.Privileged -or
       'ALL' -notin $c.HostConfig.CapDrop -or 'no-new-privileges:true' -notin $c.HostConfig.SecurityOpt -or
       $c.HostConfig.IpcMode -cne 'none' -or $c.HostConfig.RestartPolicy.Name -cne 'no' -or
       $c.HostConfig.Memory -ne 536870912 -or $c.HostConfig.MemorySwap -ne 536870912 -or
       $c.HostConfig.NanoCpus -ne 1000000000 -or $c.HostConfig.PidsLimit -ne 64 -or
       @($c.Mounts).Count -ne 7 -or @($Mounts).Count -ne 7){throw 'Container isolation mismatch'}
    $tmpfs=$c.HostConfig.Tmpfs.PSObject.Properties['/work']
    if($null -eq $tmpfs -or $tmpfs.Value -cne 'rw,exec,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700'){throw 'Unexpected work tmpfs'}
    foreach($m in $Mounts){
        $actual=@($c.Mounts|Where-Object Destination -ceq $m[1])
        if($actual.Count -ne 1 -or $actual[0].RW -or $actual[0].Type -cne 'bind' -or $actual[0].Source -ine $m[0]){throw 'Unexpected mount source/destination/access'}
    }
}
function Assert-FinalResult($State,[string]$WaitExit,$Result){
    if($WaitExit -cne '0' -or $State.State.ExitCode -ne 0 -or $State.State.Status -cne 'exited' -or
       $State.State.OOMKilled -or $State.RestartCount -ne 0){throw 'Container execution failed; preserve original logs and final inspection'}
    foreach($field in @('pytest_exit_code','collected','passed','failed','errors','skipped')){
        $value=$Result.$field
        if(($value -isnot [int] -and $value -isnot [long]) -or $value -lt 0){throw 'Invalid numeric result field'}
    }
    if($Result.overall -cne 'PASS_OFFLINE_NOT_PRODUCTION' -or $Result.installation -cne 'PASS_SUBSET_DEPENDENCIES' -or
       $Result.tests -cne 'PASS' -or $Result.pytest_exit_code -ne 0 -or $Result.collected -ne 271 -or
       $Result.passed -ne $Result.collected -or $Result.failed -ne 0 -or $Result.errors -ne 0 -or $Result.skipped -ne 0){throw 'Incomplete or failed integrated validation'}
}
# Validate only the approved input artifacts. Never install anything on host.
foreach($p in @($Bundle,($Bundle+'\wheels'),($Bundle+'\font'),$Wheel,($Bundle+'\inventory-final.json'),($Bundle+'\font\DejaVuSans.ttf'),($Bundle+'\font\LICENSE.txt'))){
    if((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Input reparse point'}
}
Check $Wheel $WheelHash
Check ($Bundle+'\inventory-final.json') $InventoryHash
Check ($Bundle+'\font\DejaVuSans.ttf') $FontHash
$inv=Get-Content ($Bundle+'\inventory-final.json') -Raw -Encoding UTF8|ConvertFrom-Json
Assert-DependencySet ($Bundle+'\wheels') $inv.wheels
Check ($Bundle+'\font\LICENSE.txt') $inv.font.license_sha256
$DockerExe=(Get-Command docker.exe -ErrorAction Stop).Source
if((Docker @('info','--format','{{.OSType}}')).Trim() -cne 'linux'){throw 'Linux Engine required'}
$imageId=(Docker @('image','inspect','--format','{{.Id}}',$Image)).Trim()
if($imageId -cnotmatch '^sha256:[0-9a-f]{64}$' -or (Docker @('image','inspect','--format','{{.Os}}/{{.Architecture}}',$Image)).Trim() -cne 'linux/amd64'){throw 'Unexpected image identity/platform'}
$volumes=(Docker @('image','inspect','--format','{{json .Config.Volumes}}',$Image)).Trim()
if($volumes -cnotin @('null','{}')){throw 'Image declares volumes or invalid response'}
$run=[guid]::NewGuid().ToString('N');$name='ibd-g8-integrated-'+$run
$root=Join-Path $env:TEMP $name
if(Test-Path -LiteralPath $root){throw 'Evidence directory exists'}
[void][IO.Directory]::CreateDirectory($root)
$testsRoot=$root+'\tests';[void][IO.Directory]::CreateDirectory($testsRoot)
$testFiles=@('test_web.py','test_web_filters.py','test_pdf.py','test_aso_eligibility.py','test_aso_types.py')
$repo=Split-Path -Parent $PSScriptRoot
$testInventory=@()
foreach($f in $testFiles){
    $source=Join-Path ($repo+'\tests') $f
    if((Get-Item -LiteralPath $source -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Test source reparse point'}
    $hash=Hash $source
    Copy-Item -LiteralPath $source -Destination ($testsRoot+'\'+$f)
    Check ($testsRoot+'\'+$f) $hash;Check $source $hash
    $testInventory+=@{name=$f;sha256=$hash}
}
$utf8=[Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText(($testsRoot+'\inventory.json'),($testInventory|ConvertTo-Json),$utf8)
$testPin=(Hash ($testsRoot+'\inventory.json')).ToLowerInvariant()
$requirements=($inv.wheels|Sort-Object name|ForEach-Object { $_.name+'=='+$_.version+' --hash=sha256:'+ $_.sha256 }) -join [Environment]::NewLine
[IO.File]::WriteAllText(($root+'\requirements.txt'),($requirements+[Environment]::NewLine),$utf8)
$runner=@'
import hashlib,importlib.metadata as md,json,os,re,subprocess,sys,venv
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit, unquote, parse_qs
INV_HASH='33cae7ca2ac86b4828b6b997015f9ca72bc995cc2c67b0e287ceb5be566cd897'
WHEEL_HASH='e870db5c030073436a67fab5b649e9a8a39a3f28600d5571f70bb1ca6c4c71ed'
FONT_HASH='7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954'
TESTS=['test_web.py','test_web_filters.py','test_pdf.py','test_aso_eligibility.py','test_aso_types.py']
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def verify_test_inventory(root,pin,names):
    root=Path(root)
    if not isinstance(pin,str) or re.fullmatch(r'[0-9a-fA-F]{64}',pin) is None:
        raise ValueError('Invalid test inventory pin format')
    raw=(root/'inventory.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pin.lower():
        raise ValueError('Test inventory pin mismatch')
    tests=json.loads(raw.decode('utf-8'))
    if not isinstance(tests,list) or len(tests)!=5 or {e['name'] for e in tests}!=set(names):
        raise ValueError('Test set mismatch')
    if set(p.name for p in root.iterdir())!=set(names)|{'inventory.json'}:
        raise ValueError('Unexpected test directory entry')
    for e in tests:
        p=root/e['name']
        if p.is_symlink() or not p.is_file() or re.fullmatch(r'[0-9a-fA-F]{64}',e['sha256']) is None or sha(p)!=e['sha256'].lower():
            raise ValueError('Test source changed')
def marker(logs,prefix):
    lines=[s[len(prefix):] for s in logs.splitlines() if s.startswith(prefix)]
    if len(lines)!=1:raise ValueError('Missing/duplicate test result')
    return json.loads(lines[0])
def check_work(text):
    rows=[s.split() for s in text.splitlines() if len(s.split())>6 and s.split()[4]=='/work']
    if len(rows)!=1:raise ValueError('Missing work mount')
    r=rows[0];sep=r.index('-');flags=set(r[5].split(','))|set(r[sep+3].split(','))
    if r[sep+1]!='tmpfs' or not {'rw','nosuid','nodev'}<=flags or flags&{'noexec','ro'}:raise ValueError('Work mount must allow execution, retaining protections')
def sqlite_test_path(value):
    # Only filesystem paths beneath the synthetic pytest directory, including
    # the application's exact readonly SQLite URI contract. No remote authority.
    raw=os.fspath(value)
    if not isinstance(raw,str) or not raw or '\\' in raw or '\x00' in raw:
        raise RuntimeError('Invalid synthetic SQLite path')
    path=raw
    if raw.startswith('file:'):
        uri=urlsplit(raw)
        if uri.netloc or uri.fragment or uri.scheme!='file' or parse_qs(uri.query,keep_blank_values=True)!= {'mode':['ro']}:
            raise RuntimeError('Unapproved SQLite URI')
        path=unquote(uri.path,errors='strict')
    if '\\' in path or '\x00' in path or not path.startswith('/work/pytest/') or '..' in PurePosixPath(path).parts:
        raise RuntimeError('SQLite outside synthetic tmpfs')
    resolved=Path(path).resolve()
    if not resolved.is_relative_to('/work/pytest') or resolved==Path('/work/pytest'):
        raise RuntimeError('SQLite path escapes synthetic directory')
    return path
def passing_summary(summary,exit_code):
    fields=('collected','passed','failed','errors','skipped')
    if any(type(summary.get(k)) is not int or summary[k]<0 for k in fields):
        raise ValueError('Invalid pytest counts')
    return (exit_code==0 and summary.get('tests')=='PASS' and summary['collected']==271
            and summary['passed']==summary['collected'] and not any(summary[k] for k in ('failed','errors','skipped')))
if '--pytest' not in sys.argv:
    result={'installation':'NOT_RUN','tests':'NOT_RUN','overall':'FAIL'};stage='input_validation'
    try:
        check_work(Path('/proc/self/mountinfo').read_text())
        if sha('/pins/dependencies.json')!=INV_HASH:raise ValueError('Dependency inventory pin mismatch')
        inv=json.loads(Path('/pins/dependencies.json').read_text())
        expected={e['filename']:e for e in inv['wheels']}
        if len(expected)!=28 or set(p.name for p in Path('/wheels').iterdir())!=set(expected):raise ValueError('Wheel set mismatch')
        for n,e in expected.items():
            p=Path('/wheels')/n
            if not p.is_file() or p.is_symlink() or sha(p)!=e['sha256'] or p.stat().st_size!=e['size']:raise ValueError('Dependency mismatch')
        wheel=Path('/artifact/integracao_bd_dominio-0.1.0-py3-none-any.whl')
        if sha(wheel)!=WHEEL_HASH or sha('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')!=FONT_HASH:raise ValueError('Wheel/font mismatch')
        verify_test_inventory('/tests',os.environ['IBD_TEST_PIN'],TESTS)
        wanted={e['name']+'=='+e['version']+' --hash=sha256:'+e['sha256'] for e in inv['wheels']}
        if set(Path('/pins/requirements.txt').read_text().splitlines())!=wanted:raise ValueError('Requirements mismatch')
        stage='venv';venv.EnvBuilder(with_pip=True).create('/work/venv');py='/work/venv/bin/python'
        stage='dependencies'
        subprocess.run([py,'-I','-B','-m','pip','--isolated','install','--no-index','--no-deps','--require-hashes','--find-links=/wheels','-r','/pins/requirements.txt'],check=True)
        stage='project_installation'
        Path('/work/project.txt').write_text('integracao-bd-dominio @ '+wheel.as_uri()+' --hash=sha256:'+WHEEL_HASH+'\n')
        subprocess.run([py,'-I','-B','-m','pip','--isolated','install','--no-index','--no-deps','--require-hashes','-r','/work/project.txt'],check=True)
        result['installation']='PASS_SUBSET_DEPENDENCIES';stage='pytest'
        result['tests']='STARTED'
        child=subprocess.run([py,'-I','-B','/probe/runner.py','--pytest'],capture_output=True,text=True,encoding='utf-8',errors='backslashreplace')
        print(child.stdout,end='',flush=True);print(child.stderr,end='',file=sys.stderr,flush=True)
        result['pytest_exit_code']=child.returncode
        result['tests']='FAIL'
        summary=marker(child.stdout,'IBD_G8_TESTS=')
        if passing_summary(summary,child.returncode):
            result['overall']='PASS_OFFLINE_NOT_PRODUCTION'
        result.update({k:summary[k] for k in ('tests','collected','passed','failed','errors','skipped')})
    except Exception as exc:
        result.update(failed_stage=stage,error_type=type(exc).__name__,error_message=str(exc))
    finally:
        print('\nIBD_G8_RESULT='+json.dumps(result,ensure_ascii=True),flush=True)
    sys.exit(0 if result['overall']=='PASS_OFFLINE_NOT_PRODUCTION' else 1)

# Explicit in-memory ASGI only. Asyncio's local AF_UNIX socketpair is allowed.
def audit(event,args):
    if event=='socket.__new__' and args[1] in (2,10):raise RuntimeError('INET socket forbidden')
    if event in ('socket.connect','socket.bind','socket.getaddrinfo','socket.gethostbyname','socket.gethostbyaddr'):raise RuntimeError('Network operation forbidden')
    if event.startswith('subprocess.') or event=='os.system':raise RuntimeError('Subprocess forbidden during tests')
    if event=='sqlite3.connect':sqlite_test_path(args[0])
sys.addaudithook(audit)
import pytest
import integracao_bd_dominio
if not Path(integracao_bd_dominio.__file__).resolve().is_relative_to('/work/venv'):raise ValueError('Package imported outside venv')
if md.version('integracao-bd-dominio')!='0.1.0':raise ValueError('Installed project version mismatch')
class Results:
    def pytest_sessionfinish(self,session,exitstatus):
        stats=session.config.pluginmanager.get_plugin('terminalreporter').stats
        result={'tests':'PASS' if int(exitstatus)==0 else 'FAIL','collected':session.testscollected,
                'passed':len(stats.get('passed',[])),'failed':len(stats.get('failed',[])),
                'errors':len(stats.get('error',[])),'skipped':len(stats.get('skipped',[]))}
        print('\nIBD_G8_TESTS='+json.dumps(result,ensure_ascii=True),flush=True)
sys.exit(pytest.main(['-s','-c','/dev/null','--rootdir=/tests','--noconftest','-p','no:cacheprovider',
                     '--basetemp=/work/pytest','-v',*[str(Path('/tests')/t) for t in TESTS]],plugins=[Results()]))
'@
[IO.File]::WriteAllText(($root+'\runner.py'),$runner,$utf8)
$nameCreated=$false
try{
    $argsDocker=@('create','--pull=never','--platform','linux/amd64','--name',$name,
        '--network','none','--read-only','--user','1000:1000','--cap-drop','ALL','--security-opt','no-new-privileges:true',
        '--ipc','none','--restart','no','--no-healthcheck','--memory','512m','--memory-swap','512m','--cpus','1','--pids-limit','64',
        '--ulimit','core=0','--log-driver','local','--log-opt','max-size=10m','--log-opt','max-file=2',
        '--tmpfs','/work:rw,exec,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700',
        '--env','HOME=/work','--env','TMPDIR=/work','--env','PYTHONDONTWRITEBYTECODE=1','--env','PYTEST_DISABLE_PLUGIN_AUTOLOAD=1',
        '--env','PIP_CONFIG_FILE=/dev/null','--env','IBD_WEB_ENV=development','--env','IBD_WEB_DATA_MODE=demo',
        '--env',('IBD_TEST_PIN='+$testPin))
    $mounts=@(
        @(($Bundle+'\wheels'),'/wheels'),
        @($Wheel,'/artifact/integracao_bd_dominio-0.1.0-py3-none-any.whl'),
        @($testsRoot,'/tests'),
        @(($Bundle+'\font'),'/usr/share/fonts/truetype/dejavu'),
        @(($Bundle+'\inventory-final.json'),'/pins/dependencies.json'),
        @(($root+'\requirements.txt'),'/pins/requirements.txt'),
        @(($root+'\runner.py'),'/probe/runner.py'))
    foreach($m in $mounts){$argsDocker+=@('--mount',('type=bind,source='+$m[0]+',target='+$m[1]+',readonly'))}
    $argsDocker+=@('--entrypoint','python',$Image,'-I','-B','/probe/runner.py')
    $cid=(Docker $argsDocker).Trim();$nameCreated=$true
    $created=Docker @('inspect',$cid);[IO.File]::WriteAllText(($root+'\inspect-created.json'),$created,$utf8)
    $c=Inspect-One $created
    $portsJson=(Docker @('inspect','--format','{{json .HostConfig.PortBindings}}',$cid)).Trim()
    if($portsJson -cnotin @('null','{}')){throw 'Published ports or malformed port inspection'}
    $capAddJson=(Docker @('inspect','--format','{{json .HostConfig.CapAdd}}',$cid)).Trim()
    if($capAddJson -cnotin @('null','[]')){throw 'Additional capabilities declared'}
    Assert-ContainerConfig $c $imageId $mounts
    Docker @('start',$cid) | Out-Null
    $exit=(Docker @('wait',$cid)).Trim()
    $logs=Docker @('logs',$cid);[IO.File]::WriteAllText(($root+'\execution.log'),$logs,$utf8)
    $final=Docker @('inspect',$cid);[IO.File]::WriteAllText(($root+'\inspect-final.json'),$final,$utf8)
    $state=Inspect-One $final
    $result=Read-ResultMarker $logs
    [IO.File]::WriteAllText(($root+'\result.json'),($result|ConvertTo-Json -Depth 8),$utf8)
    Assert-FinalResult $state $exit $result
    Write-Output ('PASS: '+$result.passed+' tests; skips='+$result.skipped+'; container exit=0')
}catch{
    $originalError=$_
    try{[IO.File]::WriteAllText(($root+'\host-error.txt'),$originalError.ToString(),$utf8)}catch{[Console]::Error.WriteLine('Could not write host-error.txt; original error follows.')}
    if($nameCreated){
        try{[IO.File]::WriteAllText(($root+'\failure-inspect.json'),(Docker @('inspect',$cid)),$utf8)}catch{}
        try{[IO.File]::WriteAllText(($root+'\failure-logs.txt'),(Docker @('logs',$cid)),$utf8)}catch{}
    }
    throw $originalError
}finally{
    Write-Output "EVIDENCE=$root"
    if($nameCreated){Write-Output "CONTAINER_PRESERVED=$name"}
    Write-Output 'No cleanup, automatic retry, docker cp or production approval.'
}
