# Autorizar YouTube para cacharrear-idiomas (se hace UNA vez, en un PC con Windows).
# Saca las 4 claves de YouTube que necesita el repo y te las va dejando de una en una en el portapapeles
# para pegarlas en GitHub (Settings > Secrets and variables > Actions > New repository secret):
#   YT_CLIENT_ID y YT_CLIENT_SECRET   el cliente OAuth de Google Cloud (del JSON de Descargas, o pegados a mano)
#   YT_REFRESH_TOKEN_PRINCIPAL        solo VER el canal (youtube.readonly): buscar vídeos nuevos y leerlos
#   YT_REFRESH_TOKEN_IDIOMAS          EDITAR (youtube.force-ssl): subir títulos, descripciones y subtítulos
#                                     traducidos. En GitHub solo lo ve el paso «Publicar en YouTube».
# Son dos autorizaciones seguidas en el navegador, las dos con la cuenta del canal Cacharrear con Juan.
# Nada se guarda en disco y al acabar se vacía el portapapeles. Los tokens de directo-a-shorts siguen valiendo.
$ErrorActionPreference = 'Stop'
$canalEsperado = 'UC6efY3r4Oiy0ns4ZEAVw4_A'   # Cacharrear con Juan
$repo = 'https://github.com/cacharrearconjuan/cacharrear-idiomas/settings/secrets/actions/new'
# PowerShell 5.1 en algunos equipos no usa TLS 1.2 por defecto, y Google lo exige
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

Write-Host ''
Write-Host '== Autorizar YouTube para cacharrear-idiomas ==' -ForegroundColor Cyan
# Si en Descargas (o en esta carpeta) está el JSON que da Google Cloud («Descargar JSON» del cliente o de un
# secreto nuevo), se usa ese y no hay que pegar nada.
$clientId = $null; $clientSecret = $null
$json = @(Get-ChildItem -Path (Join-Path $env:USERPROFILE 'Downloads'), $PSScriptRoot, (Split-Path $PSScriptRoot) `
          -Filter 'client_secret*.json' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
foreach ($f in $json) {
  try {
    $c = Get-Content -Raw -Encoding UTF8 $f.FullName | ConvertFrom-Json
    $d = if ($c.installed) { $c.installed } else { $c.web }
    if ($d.client_id -and $d.client_secret) {
      $clientId = $d.client_id; $clientSecret = $d.client_secret
      Write-Host "Uso el archivo $($f.Name) que hay en $($f.DirectoryName)." -ForegroundColor Green
      break
    }
  } catch { }
}
if (-not $clientId) {
  Write-Host 'No encuentro el JSON del cliente en Descargas. En Google Cloud > Google Auth Platform > Clientes >'
  Write-Host 'tu cliente: copia el ID y, si el secreto no se ve, «Añadir secreto» (no desactives el antiguo).'
}
while (-not $clientId) {
  $leido = ((Read-Host 'Pega el ID de cliente (acaba en .apps.googleusercontent.com)') -replace '\s', '')
  if ($leido -match '^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$') { $clientId = $leido; break }
  if ($leido -like 'GOCSPX-*') { Write-Host 'Eso es el SECRETO, no el ID. Pega primero el ID de cliente.' -ForegroundColor Red }
  else { Write-Host "Eso no es un ID de cliente (tiene $($leido.Length) caracteres). Cópialo con el botón de copiar de Google Cloud." -ForegroundColor Red }
}
while (-not $clientSecret) {
  $clientSecret = ((Read-Host 'Pega el secreto del cliente (empieza por GOCSPX-)') -replace '\s', '')
  if ($clientSecret -like 'GOCSPX-*') { break }
  $clientSecret = $null
  Write-Host 'Eso no es el secreto: tiene que empezar por GOCSPX-.' -ForegroundColor Red
}
Write-Host "ID de cliente: $clientId" -ForegroundColor DarkGray

function Base64Url([byte[]]$b) { [Convert]::ToBase64String($b).TrimEnd('=').Replace('+', '-').Replace('/', '_') }

# Una autorización en el navegador → token de refresco (comprueba permisos y canal)
function Autorizar([string]$scope, [string[]]$necesarios, [string]$que) {
  $aleatorio = New-Object byte[] 32
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($aleatorio)
  $verifier = Base64Url $aleatorio
  $challenge = Base64Url ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes($verifier)))
  $state = [guid]::NewGuid().ToString('N')
  $puerto = Get-Random -Minimum 49200 -Maximum 64900
  # Escucha la vuelta de Google en este PC (si 127.0.0.1 da «acceso denegado», localhost)
  $listener = $null
  foreach ($anfitrion in @('127.0.0.1', 'localhost')) {
    $redirect = "http://${anfitrion}:$puerto/"
    $listener = New-Object System.Net.HttpListener
    $listener.Prefixes.Add($redirect)
    try { $listener.Start(); break } catch [System.Net.HttpListenerException] { $listener = $null }
  }
  if (-not $listener) { throw 'No se pudo abrir el puerto local para la respuesta de Google.' }
  $url = 'https://accounts.google.com/o/oauth2/v2/auth' +
    '?client_id=' + [uri]::EscapeDataString($clientId) +
    '&redirect_uri=' + [uri]::EscapeDataString($redirect) +
    '&response_type=code&access_type=offline&prompt=select_account%20consent' +
    '&scope=' + [uri]::EscapeDataString($scope) +
    '&code_challenge=' + $challenge + '&code_challenge_method=S256&state=' + $state
  Write-Host ''
  Write-Host "Autorización: $que" -ForegroundColor Cyan
  Write-Host 'Se abre el navegador. ELIGE la cuenta del canal Cacharrear con Juan y acepta (deja marcadas las casillas).' -ForegroundColor Yellow
  Write-Host 'Si sale «Google no ha verificado esta aplicación»: Configuración avanzada > Ir a ... (no seguro).'
  Start-Process $url
  $ctx = $listener.GetContext()
  $consulta = @{}
  foreach ($par in $ctx.Request.Url.Query.TrimStart('?').Split('&')) {
    if ($par -match '^([^=]+)=(.*)$') { $consulta[$Matches[1]] = [uri]::UnescapeDataString($Matches[2].Replace('+', ' ')) }
  }
  $html = '<html><head><meta charset="utf-8"></head><body style="font-family:sans-serif;padding:40px">' +
          '<h2>Listo. Cierra esta pestaña y vuelve a la ventana de PowerShell.</h2></body></html>'
  $bytes = [Text.Encoding]::UTF8.GetBytes($html)
  $ctx.Response.ContentType = 'text/html; charset=utf-8'
  $ctx.Response.OutputStream.Write($bytes, 0, $bytes.Length)
  $ctx.Response.Close()
  $listener.Stop()
  if ($consulta['state'] -ne $state) { throw 'Respuesta inesperada (state distinto). Vuelve a empezar.' }
  if (-not $consulta['code']) { throw ('Google no dio permiso: ' + $consulta['error']) }
  $tok = Invoke-RestMethod -Method Post -Uri 'https://oauth2.googleapis.com/token' -Body @{
    code = $consulta['code']; client_id = $clientId; client_secret = $clientSecret
    redirect_uri = $redirect; grant_type = 'authorization_code'; code_verifier = $verifier
  }
  if (-not $tok.refresh_token) {
    throw 'Google no devolvió token de refresco. Quita el acceso de la app en myaccount.google.com/permissions y repite.'
  }
  foreach ($permiso in $necesarios) {
    if (-not ("$($tok.scope)" -match [regex]::Escape($permiso))) {
      throw "Falta el permiso $permiso. Repite y deja marcadas TODAS las casillas al aceptar."
    }
  }
  $r = Invoke-RestMethod -Uri 'https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true' `
    -Headers @{ Authorization = 'Bearer ' + $tok.access_token }
  $id = $r.items[0].id
  if ($id -ne $canalEsperado) {
    Write-Host "OJO: has autorizado el canal «$($r.items[0].snippet.title)» ($id), que NO es Cacharrear con Juan." -ForegroundColor Red
    Write-Host 'Repite y, al entrar, elige la cuenta o el canal de Cacharrear con Juan.' -ForegroundColor Red
    exit 1
  }
  Write-Host "Canal autorizado: $($r.items[0].snippet.title)" -ForegroundColor Green
  return $tok.refresh_token
}

$lectura = Autorizar 'https://www.googleapis.com/auth/youtube.readonly' @('youtube.readonly') '1 de 2, solo VER el canal'
$edicion = Autorizar 'https://www.googleapis.com/auth/youtube.force-ssl' @('youtube.force-ssl') '2 de 2, EDITAR (títulos, descripciones y subtítulos)'

# De una en una al portapapeles, para pegarlas en GitHub
$claves = [ordered]@{
  'YT_CLIENT_ID' = $clientId
  'YT_CLIENT_SECRET' = $clientSecret
  'YT_REFRESH_TOKEN_PRINCIPAL' = $lectura
  'YT_REFRESH_TOKEN_IDIOMAS' = $edicion
}
Write-Host ''
Write-Host 'Ahora se abre GitHub (nuevo secreto de cacharrear-idiomas). Para cada una:' -ForegroundColor Cyan
Write-Host '  Name = el nombre que sale aquí  ·  Secret = Ctrl+V  ·  Add secret  ·  vuelve a «New repository secret»'
Start-Process $repo
foreach ($nombre in $claves.Keys) {
  Set-Clipboard -Value $claves[$nombre]
  Write-Host ''
  Write-Host "Copiado en el portapapeles: $nombre" -ForegroundColor Green
  Read-Host 'Pégalo en GitHub con ese nombre y pulsa Enter aquí para el siguiente'
}
Set-Clipboard -Value ' '
Write-Host ''
Write-Host 'Hecho: las 4 claves de YouTube. El portapapeles queda vacío. No pegues ninguna en un chat.' -ForegroundColor Green
