# ACME installation hook. Runs after every issue and renewal.
#
# The ACME client writes PEM files to $Src. DCV reads dcv.pem (the full chain) and dcv.key from
# one folder in the system profile. Copy them there and restart the server.
# https://docs.aws.amazon.com/dcv/latest/adminguide/manage-cert.html
param(
  [string]$Src = 'C:\dcv-cert'
)
# Stop on a failed copy, so the ACME client sees the error.
$ErrorActionPreference = 'Stop'
$dst  = 'C:\Windows\System32\config\systemprofile\AppData\Local\NICE\dcv'
# "-chain.pem" is the full chain. "-chain-only.pem" does not have the certificate itself.
$full = Get-ChildItem "$Src\*-chain.pem" -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch 'chain-only' } | Select-Object -First 1
$key  = Get-ChildItem "$Src\*-key.pem"   -ErrorAction SilentlyContinue | Select-Object -First 1
if ($full -and $key) {
  Copy-Item $full.FullName "$dst\dcv.pem" -Force
  Copy-Item $key.FullName  "$dst\dcv.key" -Force
  Restart-Service dcvserver -Force
  Add-Content C:\dcv-deploy.log ((Get-Date).ToString() + ' deployed cert to DCV, restarted dcvserver')
} else {
  Add-Content C:\dcv-deploy.log ((Get-Date).ToString() + " no chain or key found in $Src")
  exit 1
}
