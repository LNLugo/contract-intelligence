# Phase 10: trace store for source-to-answer records (ADR-0035)
#   pwsh ./infra/10-trace-store.ps1                       # container and write role
#   pwsh ./infra/10-trace-store.ps1 -RetentionDays 30     # also add an UNLOCKED immutability policy
#
# Run BEFORE infra/09-container-app.ps1: the API withholds every answer it cannot record.
# The container sits in the same data lake, but the API gets access to this container only.
# While a retention policy is active, records cannot be changed or deleted, including by you. The
# policy stays unlocked, so it can still be removed. Locking is a separate, permanent step that this
# script never takes.
param([ValidateRange(0, 3650)][int]$RetentionDays = 0)
. "$PSScriptRoot/guard.ps1"   # Cloud Shell only: stops before any az command
. "$PSScriptRoot/config.ps1"
Assert-ResourceSubscription

Write-Host "`n== Container $TRACES in $SA" -ForegroundColor Cyan
$found = (Invoke-Az storage fs exists -n $TRACES --account-name $SA --auth-mode login --query exists -o tsv | Out-String).Trim()
if ($found -ne "true") { Invoke-Az storage fs create -n $TRACES --account-name $SA --auth-mode login -o none | Out-Null; Write-Host "  + $TRACES" }
else { Write-Host "  = $TRACES" }

Write-Host "`n== Write access for the API's runtime identity, this container only" -ForegroundColor Cyan
$principal = (Invoke-Az identity show -n "id-ci-api-run-2416" -g $RG --query principalId -o tsv | Out-String).Trim()
$saId = (Invoke-Az storage account show -n $SA -g $RG --query id -o tsv | Out-String).Trim()
$new = Grant-RoleToPrincipal $principal "Storage Blob Data Contributor" "$saId/blobServices/default/containers/$TRACES"
if ($new) { Write-Host "  waiting 90 s for the role to take effect..."; Start-Sleep -Seconds 90 }

if ($RetentionDays -gt 0) {
    Write-Host "`n== Immutability policy, $RetentionDays days, unlocked" -ForegroundColor Cyan
    Invoke-Az storage container immutability-policy create --account-name $SA -g $RG -c $TRACES --period $RetentionDays -o none | Out-Null
    Invoke-Az storage container immutability-policy show --account-name $SA -g $RG -c $TRACES --query "{days:immutabilityPeriodSinceCreationInDays, state:state}" -o table
} else {
    Write-Host "`nNo retention policy: records can still be changed or deleted by anyone with write access." -ForegroundColor Yellow
}
Write-Host "`nNext: pwsh ./infra/09-container-app.ps1"
