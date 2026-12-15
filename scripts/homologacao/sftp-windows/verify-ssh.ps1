Set-StrictMode -Version Latest

$script:SftpExpectedSshdSettings = [ordered]@{
    port = '2222'
    addressfamily = 'inet'
    pubkeyauthentication = 'yes'
    authenticationmethods = 'publickey'
    passwordauthentication = 'no'
    kbdinteractiveauthentication = 'no'
    permitrootlogin = 'no'
    allowusers = 'ibd-sftp-lab'
    authorizedkeysfile = '/etc/ibd-sftp/authorized_keys/%u'
    permittty = 'no'
    disableforwarding = 'yes'
    allowtcpforwarding = 'no'
    allowstreamlocalforwarding = 'no'
    allowagentforwarding = 'no'
    x11forwarding = 'no'
    permittunnel = 'no'
    chrootdirectory = '/srv/sftp'
    forcecommand = 'internal-sftp -d /inbox -u 0027'
    subsystem = 'sftp internal-sftp'
}

function Get-SftpExpectedSshSettings {
    $copy = [ordered]@{}
    foreach ($name in $script:SftpExpectedSshdSettings.Keys) {
        $copy[$name] = $script:SftpExpectedSshdSettings[$name]
    }
    return $copy
}

function Compare-SshdSettings {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$Output,
        [System.Collections.IDictionary]$Expected = $script:SftpExpectedSshdSettings
    )

    $actual = @{}
    $malformed = New-Object System.Collections.ArrayList
    $lineNumber = 0
    foreach ($line in ($Output -split "\r?\n")) {
        $lineNumber++
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $match = [regex]::Match($line, '^\s*(?<name>\S+)\s+(?<value>.*?)\s*$')
        if (-not $match.Success) {
            [void]$malformed.Add($lineNumber)
            continue
        }
        $name = $match.Groups['name'].Value.ToLowerInvariant()
        if (-not $actual.ContainsKey($name)) {
            $actual[$name] = New-Object System.Collections.ArrayList
        }
        [void]$actual[$name].Add($match.Groups['value'].Value)
    }

    $rows = New-Object System.Collections.ArrayList
    foreach ($name in $Expected.Keys) {
        $key = ([string]$name).ToLowerInvariant()
        $expectedValue = [string]$Expected[$name]
        if (-not $actual.ContainsKey($key)) {
            [void]$rows.Add([pscustomobject]@{
                Property=[string]$name; Expected=$expectedValue; Observed='<missing>'
                Reason='MissingProperty'; Status='FAIL'
            })
            continue
        }
        if ($actual[$key].Count -ne 1) {
            [void]$rows.Add([pscustomobject]@{
                Property=[string]$name; Expected=$expectedValue
                Observed=('<duplicate count={0}>' -f $actual[$key].Count)
                Reason='DuplicateProperty'; Status='FAIL'
            })
            continue
        }
        $observed = [string]$actual[$key][0]
        if ($observed -cne $expectedValue) {
            [void]$rows.Add([pscustomobject]@{
                Property=[string]$name; Expected=$expectedValue; Observed=$observed
                Reason='ValueMismatch'; Status='FAIL'
            })
            continue
        }
        [void]$rows.Add([pscustomobject]@{
            Property=[string]$name; Expected=$expectedValue; Observed=$observed
            Reason='Matched'; Status='PASS'
        })
    }

    $status = 'PASS'
    if (@($rows | Where-Object { $_.Status -eq 'FAIL' }).Count -gt 0) {
        $status = 'FAIL'
    } elseif ($malformed.Count -gt 0) {
        $status = 'INCONCLUSIVE'
    }

    [pscustomobject]@{
        Status=$status
        Properties=@($rows.ToArray())
        MalformedLineNumbers=@($malformed.ToArray())
        ExpectedCount=$Expected.Count
        ParsedExpectedCount=@($rows.ToArray()).Count
    }
}

