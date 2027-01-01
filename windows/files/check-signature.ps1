# Stop unless Windows trusts the file's signature and the named publisher made it.
param(
    [Parameter(Mandatory)] [string] $Path,
    [Parameter(Mandatory)] [string] $Publisher
)

$ErrorActionPreference = 'Stop'
$signature = Get-AuthenticodeSignature -LiteralPath $Path
if ($signature.Status -ne 'Valid') {
    throw "$Path is refused: the signature is $($signature.Status)"
}
if (-not $signature.SignerCertificate) {
    throw "$Path is refused: the signature has no certificate"
}
$signer = $signature.SignerCertificate.GetNameInfo('SimpleName', $false)
if ($signer -cne $Publisher) {
    throw "$Path is refused: signed by '$signer', expected '$Publisher'"
}
"signed by $signer"
