param([string]$GatewayKey = $env:GATEWAY_API_KEY)

$ErrorActionPreference = 'Stop'
if (!$GatewayKey) {
    $keyFile = Join-Path $env:LOCALAPPDATA 'llm-gateway\demo-key.xml'
    if (!(Test-Path -LiteralPath $keyFile)) {
        throw 'Set GATEWAY_API_KEY to an active gateway key before starting the demo.'
    }
    $GatewayKey = [Net.NetworkCredential]::new('', (Import-Clixml $keyFile)).Password
}

Push-Location (Join-Path $PSScriptRoot '..')
$name = 'gateway-demo-' + [guid]::NewGuid().ToString('N')
try {
    docker compose run --no-deps -d --name $name -p '127.0.0.1::8000' `
        -e PROVIDER_ORDER=ollama,ollama_backup -e OLLAMA_BASE_URL=http://127.0.0.1:1 `
        -e OLLAMA_BACKUP_URL=http://ollama-backup:11434 -e REDIS_URL=redis://redis:6379/14 gateway
    if ($LASTEXITCODE) { throw 'Docker could not start the demo gateway.' }
    $address = (docker port $name 8000/tcp).Trim()
    $deadline = (Get-Date).AddSeconds(30)
    do {
        try {
            Invoke-RestMethod "http://$address/health" -TimeoutSec 2 | Out-Null
            break
        } catch {
            if ((Get-Date) -ge $deadline) { throw 'The demo gateway did not become ready.' }
            Start-Sleep -Milliseconds 500
        }
    } while ($true)

    $reply = Invoke-RestMethod "http://$address/v1/chat/completions" -Method Post `
        -Headers @{Authorization="Bearer $GatewayKey"} -ContentType application/json `
        -Body '{"messages":[{"role":"user","content":"What is two plus three?"}],"max_tokens":20}'
    if (!$reply.gateway.fallback_used -or $reply.gateway.provider -ne 'ollama_backup') {
        throw 'The response did not confirm that the backup served this request.'
    }
    $reply.choices[0].message.content
    $reply.gateway | Select-Object provider, fallback_used, attempts, latency_ms
} finally {
    docker rm -f $name 2>$null | Out-Null
    Pop-Location
}
