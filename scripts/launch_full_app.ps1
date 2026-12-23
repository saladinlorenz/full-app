$ErrorActionPreference = "SilentlyContinue"

$appRoot = "E:\my full app"
$python = "C:\Users\saladin\AppData\Local\Programs\Python\Python312\python.exe"
$url = "http://127.0.0.1:8000/"

function Test-Gateway {
  try {
    $response = Invoke-WebRequest -Uri "${url}healthz" -TimeoutSec 2
    return $response.StatusCode -ge 200 -and $response.StatusCode -lt 500
  } catch {
    return $false
  }
}

if (-not (Test-Gateway)) {
  Start-Process -FilePath $python `
    -ArgumentList @("$appRoot\launcher.py", "start", "--only", "gateway", "--no-supervisor") `
    -WorkingDirectory $appRoot `
    -WindowStyle Hidden

  for ($attempt = 0; $attempt -lt 30; $attempt++) {
    Start-Sleep -Milliseconds 500
    if (Test-Gateway) { break }
  }
}

Start-Process $url
