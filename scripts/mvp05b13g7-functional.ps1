#requires -Version 5.1
[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$Wheel='C:\Users\natan\AppData\Local\Temp\ibd-wheel-08692030252b4ec99ab4b0f427bf053b\integracao_bd_dominio-0.1.0-py3-none-any.whl'
$Expected='E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED'
$Image='python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e'
$docker=(Get-Command docker.exe -ErrorAction Stop).Source
function Docker([string[]]$Arguments){
    $result=@(& $script:docker @Arguments 2>&1)
    if($LASTEXITCODE -ne 0){throw ($result -join [Environment]::NewLine)}
    $result -join [Environment]::NewLine
}
function Assert-ImageFields([string]$Id,[string]$Platform,[string]$VolumesJson){
    $approvedId='sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e'
    if($Id -cnotmatch '^sha256:[0-9a-f]{64}$' -or $Id -cne $approvedId){throw 'Unexpected image ID'}
    if($Platform -cne 'linux/amd64'){throw 'Unexpected image platform'}
    if([string]::IsNullOrWhiteSpace($VolumesJson)){throw 'Explicit volume inspection missing'}
    $explicit=ConvertFrom-Json -InputObject $VolumesJson -ErrorAction Stop
    if($VolumesJson.Trim() -cne 'null'){
        if($explicit -isnot [System.Management.Automation.PSCustomObject] -or @($explicit.PSObject.Properties).Count -ne 0){throw 'Image volumes declared or malformed response'}
    }
}
function Read-SingleDockerInspection([string]$Json){
    if([string]::IsNullOrWhiteSpace($Json) -or -not $Json.Trim().StartsWith('[')){throw 'Expected Docker inspection JSON array'}
    # Assign directly: PS5.1 ConvertFrom-Json emits the JSON array as one item.
    $records=ConvertFrom-Json -InputObject $Json -ErrorAction Stop
    if($records -isnot [array] -or $records.Count -ne 1 -or
       $records[0] -isnot [System.Management.Automation.PSCustomObject]){throw 'Expected exactly one inspection object'}
    return $records[0]
}
function Collect-ContainerResult([string]$ContainerId,[string]$EvidenceRoot){
    try{
        Docker @('cp',($ContainerId+':/work/result.json'),($EvidenceRoot+'\result.json')) | Out-Null
        $report=Get-Content -LiteralPath ($EvidenceRoot+'\result.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        return [pscustomobject]@{Report=$report;CollectionError=$null}
    }catch{
        $message=$_.Exception.Message
        try{[IO.File]::WriteAllText(($EvidenceRoot+'\collection-error.txt'),$message,[Text.UTF8Encoding]::new($false))}
        catch{Write-Warning 'Could not save collection error; original execution logs remain authoritative.'}
        return [pscustomobject]@{Report=$null;CollectionError=$message}
    }
}
if((Get-FileHash -LiteralPath $Wheel -Algorithm SHA256).Hash -cne $Expected){throw 'NO-GO: wheel SHA-256 mismatch'}
if((Docker @('info','--format','{{.OSType}}')).Trim() -cne 'linux'){throw 'Linux Engine required'}
$imageId=(Docker @('image','inspect','--format','{{.Id}}',$Image)).Trim()
$imagePlatform=(Docker @('image','inspect','--format','{{.Os}}/{{.Architecture}}',$Image)).Trim()
$imageVolumesJson=Docker @('image','inspect','--format','{{json .Config.Volumes}}',$Image)
Assert-ImageFields $imageId $imagePlatform $imageVolumesJson
$run=[guid]::NewGuid().ToString('N')
$root=Join-Path $env:TEMP ('ibd-g7-functional-'+$run)
if(Test-Path -LiteralPath $root){throw 'Evidence directory already exists'}
[void][IO.Directory]::CreateDirectory($root)
$name='ibd-g7-functional-'+$run
$probe=@'
"""Synthetic installed-wheel checks; never imports application entry points."""
import datetime as dt
import hashlib
import importlib
import importlib.metadata as md
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
import venv

EXPECTED = 'e870db5c030073436a67fab5b649e9a8a39a3f28600d5571f70bb1ca6c4c71ed'
WHEEL = Path('/wheel/integracao_bd_dominio-0.1.0-py3-none-any.whl')

def check_work_mount(text):
    mounts = [line.split() for line in text.splitlines()
              if len(line.split()) > 6 and line.split()[4] == '/work']
    if len(mounts) != 1:
        raise ValueError('Expected one effective /work mount')
    fields = mounts[0]
    separator = fields.index('-')
    flags = set(fields[5].split(',')) | set(fields[separator + 3].split(','))
    if fields[separator + 1] != 'tmpfs' or not {'rw', 'nosuid', 'nodev'} <= flags:
        raise ValueError('Unexpected /work filesystem or protections')
    if 'noexec' in flags or 'ro' in flags:
        raise PermissionError(13, 'Work mount must allow writing and execution', '/work')

def capture_error(result, exc, stage):
    result.update(overall='FAIL', failed_stage=stage, error_type=type(exc).__name__,
                  error_errno=getattr(exc, 'errno', None),
                  error_path=str(getattr(exc, 'filename', None)),
                  error_message=str(exc))

def publish_result(result, path):
    try:
        path.write_text(json.dumps(result, indent=2))
    except Exception as report_error:
        # Preserve the original failure even if the report filesystem fails.
        result['report_error_type'] = type(report_error).__name__
        result['report_error_message'] = str(report_error)
        result['overall'] = 'FAIL'
    print(json.dumps(result, indent=2), flush=True)

if '--tests' not in sys.argv:
    result = {'installation': 'NOT_RUN', 'imports': 'NOT_RUN', 'tests': 'NOT_RUN'}
    stage = 'work_mount'
    try:
        check_work_mount(Path('/proc/self/mountinfo').read_text())
        stage = 'wheel_read_and_hash'
        if hashlib.sha256(WHEEL.read_bytes()).hexdigest() != EXPECTED:
            raise ValueError('Wheel integrity mismatch inside container')
        stage = 'venv_creation_and_ensurepip'
        venv.EnvBuilder(with_pip=True).create('/work/venv')
        python = '/work/venv/bin/python'
        stage = 'venv_executable_check'
        subprocess.run([python, '-I', '-B', '--version'], check=True)
        stage = 'requirements_write'
        req = Path('/work/requirements.txt')
        req.write_text('integracao-bd-dominio==0.1.0 --hash=sha256:' + EXPECTED + '\n')
        stage = 'wheel_installation'
        subprocess.run([python, '-I', '-B', '-m', 'pip', '--isolated', 'install',
                        '--no-index', '--no-deps', '--require-hashes',
                        '--find-links=/wheel', '-r', str(req)], check=True)
        result['installation'] = 'PASS_WITHOUT_RUNTIME_DEPENDENCIES'
        stage = 'imports_and_functional_tests'
        child = subprocess.run([python, '-I', '-B', '/probe/probe.py', '--tests'],
                               capture_output=True, text=True)
        print(child.stderr, end='', file=sys.stderr)
        if child.stdout:
            detail = json.loads(child.stdout)
            result.update(detail)
        if child.returncode:
            raise ValueError('Import or synthetic functional checks failed')
        result['overall'] = 'PASS_LIMITED_NOT_PRODUCTION_APPROVAL'
    except Exception as exc:
        capture_error(result, exc, stage)
    finally:
        publish_result(result, Path('/work/result.json'))
    sys.exit(0 if result['overall'].startswith('PASS') else 1)

# Read only stdlib plus the five inspected modules. Block accidental operational I/O.
def audit(event, args):
    if event.startswith(('socket.', 'subprocess.', 'sqlite3.')) or event == 'os.system':
        raise RuntimeError('Forbidden operational event')
sys.addaudithook(audit)
result = {'imports': 'FAIL', 'tests': 'NOT_RUN', 'modules': []}
try:
    if md.version('integracao-bd-dominio') != '0.1.0':
        raise ValueError('Installed metadata mismatch')
    result['declared_dependencies_not_installed'] = md.requires('integracao-bd-dominio')
    modules = {}
    for name in ('employee_status', 'report_rules', 'aso_types', 'limits', 'provenance'):
        module = importlib.import_module('integracao_bd_dominio.' + name)
        if not Path(module.__file__).resolve().is_relative_to('/work/venv'):
            raise ValueError('Module imported outside isolated venv')
        modules[name] = module
        result['modules'].append(name)
    result['imports'] = 'PASS'
    es, rr, at, limits, pv = (modules[n] for n in (
        'employee_status', 'report_rules', 'aso_types', 'limits', 'provenance'))

    class Functional(unittest.TestCase):
        def test_employee_states(self):
            for code, state in [(1, 'trabalhando'), (8, 'desligado'),
                                (9, 'ferias'), (18, 'afastado'), (999, 'desconhecida')]:
                with self.subTest(code=code):
                    self.assertEqual(es.classify_state({'current_status_count': 1,
                                                       'current_status_code': code}).value, state)
        def test_employee_ambiguity(self):
            for count in (None, 0, 2):
                self.assertEqual(es.classify_state({'current_status_count': count,
                                                   'current_status_code': 1}).value, 'desconhecida')
        def test_vacation_projection(self):
            self.assertEqual(es.snapshot_status({'current_status_count': 1,
                                                'current_status_code': 9}), 'desconhecida')
        def test_aso_eligibility(self):
            for state, eligible in [('ativo', True), ('afastado', True),
                                    ('desligado', False), ('desconhecida', False), (None, False)]:
                self.assertEqual(rr.eligible_for_operational_aso(state), eligible)
            with self.assertRaises(ValueError):
                rr.eligible_for_operational_aso('unmapped')
        def test_aso_dates(self):
            today = dt.date(2026, 11, 24)
            for offset, expected in [(-1, 'vencido'), (0, 'pr\u00f3ximo do vencimento'),
                                     (30, 'pr\u00f3ximo do vencimento'), (31, 'no prazo')]:
                self.assertEqual(rr.aso_status({'functional_status': 'ativo',
                    'expiration': today + dt.timedelta(days=offset)}, today), expected)
            self.assertEqual(rr.aso_status({'functional_status': 'ativo',
                'expiration': None}, today), 'informa\u00e7\u00e3o ausente')
        def test_typed_roundtrip(self):
            values = [0, 7, '7', '07', '', None, '<&/"']
            keys = [at.type_key(v) for v in values]
            self.assertEqual(len(keys), len(set(keys)))
            for v, key in zip(values, keys):
                self.assertEqual(at.parse_type_key(key), at.type_identity(v))
        def test_typed_invalid(self):
            with self.assertRaises(at.ASOTypeFilterError):
                at.parse_type_key('["v1","int","07"]')
            with self.assertRaises(at.ASOTypeFilterError):
                at.resolve_type_filter([{'type': 7}, {'type': '7'}], legacy='7')
        def test_limits(self):
            self.assertEqual(limits.data_limits().pdf_rows, 2000)
            os.environ['IBD_MAX_PDF_ROWS'] = '0'
            try:
                with self.assertRaises(ValueError):
                    limits.data_limits()
            finally:
                del os.environ['IBD_MAX_PDF_ROWS']
        def test_demo_provenance(self):
            now = dt.datetime(2026, 11, 24, tzinfo=dt.UTC)
            meta = pv.resolve_metadata(pv.SourceKind.BUILTIN_DEMO, None, None, now=now)
            self.assertEqual(meta.provenance, pv.Provenance.SYNTHETIC_DECLARED)
        def test_stored_provenance(self):
            now = dt.datetime(2026, 11, 24, tzinfo=dt.UTC)
            snap = pv.SnapshotMetadata('00000000-0000-4000-8000-000000000001', 1, now, now)
            meta = pv.resolve_metadata(pv.SourceKind.SQLITE, snap, None, now=now)
            self.assertEqual(meta.provenance, pv.Provenance.UNCONFIRMED)
            self.assertEqual(meta.freshness, pv.Freshness.CURRENT)
        def test_stale_and_absent(self):
            now = dt.datetime(2026, 11, 24, tzinfo=dt.UTC)
            old = now - dt.timedelta(days=3)
            snap = pv.SnapshotMetadata('00000000-0000-4000-8000-000000000001', 1, old, now)
            self.assertEqual(pv.resolve_metadata(pv.SourceKind.SQLITE, snap, None,
                                                now=now).freshness, pv.Freshness.STALE)
            self.assertEqual(pv.resolve_metadata(pv.SourceKind.SQLITE, None, None,
                                                now=now).freshness, pv.Freshness.NO_DATA)

    outcome = unittest.TextTestRunner(stream=sys.stderr, verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(Functional))
    result.update(tests='PASS' if outcome.wasSuccessful() else 'FAIL',
                  tests_run=outcome.testsRun, failures=len(outcome.failures),
                  errors=len(outcome.errors), skipped=len(outcome.skipped))
except Exception as exc:
    result['error_type'] = type(exc).__name__
print(json.dumps(result))
sys.exit(0 if result['imports'] == 'PASS' and result['tests'] == 'PASS' else 1)
'@
[IO.File]::WriteAllText(($root+'\probe.py'),$probe,[Text.UTF8Encoding]::new($false))
$created=$false
try{
    $argsDocker=@('create','--pull=never','--platform','linux/amd64','--name',$name,
        '--network','none','--read-only','--user','1000:1000','--cap-drop','ALL',
        '--security-opt','no-new-privileges:true','--ipc','none','--restart','no',
        '--no-healthcheck','--memory','256m','--memory-swap','256m','--cpus','1','--pids-limit','32',
        '--ulimit','core=0','--log-driver','local','--log-opt','max-size=10m','--log-opt','max-file=2',
        '--tmpfs','/work:rw,exec,nosuid,nodev,size=128m,uid=1000,gid=1000,mode=0700',
        '--mount',('type=bind,source='+$Wheel+',target=/wheel/'+(Split-Path $Wheel -Leaf)+',readonly'),
        '--mount',('type=bind,source='+$root+'\probe.py,target=/probe/probe.py,readonly'),
        '--env','HOME=/work','--env','TMPDIR=/work','--env','PYTHONDONTWRITEBYTECODE=1',
        '--env','PIP_CONFIG_FILE=/dev/null','--entrypoint','python',$Image,'-I','-B','/probe/probe.py')
    $cid=(Docker $argsDocker).Trim();$created=$true
    $inspection=Docker @('inspect',$cid)
    [IO.File]::WriteAllText(($root+'\inspect-created.json'),$inspection)
    $c=Read-SingleDockerInspection $inspection
    if($c.State.Status -ne 'created' -or $c.Image -cne $imageId -or
       $c.HostConfig.NetworkMode -ne 'none' -or -not $c.HostConfig.ReadonlyRootfs -or
       $c.HostConfig.Privileged -or $c.Config.User -ne '1000:1000' -or
       'ALL' -notin $c.HostConfig.CapDrop -or 'no-new-privileges:true' -notin $c.HostConfig.SecurityOpt -or
       $c.Mounts.Count -ne 2 -or @($c.Mounts|Where-Object { $_.RW -or $_.Type -ne 'bind' }).Count){throw 'Container isolation mismatch'}
    # PowerShell 5.1 can treat native stderr (including successful unittest
    # progress) as an error record. Preserve both streams and judge exit codes.
    $previousPreference=$ErrorActionPreference
    try{
        $ErrorActionPreference='Continue'
        & $docker start --attach $cid 1> ($root+'\execution.stdout.log') 2> ($root+'\execution.stderr.log')
        $startCode=$LASTEXITCODE
    }finally{$ErrorActionPreference=$previousPreference}
    $final=Docker @('inspect',$cid)
    [IO.File]::WriteAllText(($root+'\inspect-final.json'),$final)
    $state=Read-SingleDockerInspection $final
    if($state.State.Status -ne 'exited'){throw 'Container not exited; preserve and inspect manually'}
    $collected=Collect-ContainerResult $cid $root
    if($startCode -ne 0 -or $state.State.ExitCode -ne 0 -or $state.State.OOMKilled){
        throw "Functional execution failed: start=$startCode exit=$($state.State.ExitCode) OOMKilled=$($state.State.OOMKilled). Original stdout/stderr and inspect-final.json preserved in $root. Report collection is a separate diagnostic."
    }
    if($null -ne $collected.CollectionError -or $null -eq $collected.Report){throw 'Execution ended but result collection failed; see original logs and collection-error.txt'}
    $result=$collected.Report
    if($result.overall -ne 'PASS_LIMITED_NOT_PRODUCTION_APPROVAL'){throw 'Functional validation failed; see preserved evidence'}
    if((Get-FileHash -LiteralPath $Wheel -Algorithm SHA256).Hash -cne $Expected){throw 'Wheel changed'}
    Write-Output ('PASS: installation; imports; '+$result.tests_run+' functional tests')
}catch{
    [Console]::Error.WriteLine('FAIL/NO-GO: '+$_.Exception.Message)
    throw
}finally{
    Write-Output "EVIDENCE=$root"
    if($created){Write-Output "CONTAINER_PRESERVED=$name"}
    Write-Output 'No automatic cleanup or retry. Full application dependencies/PDF/web remain untested.'
}
