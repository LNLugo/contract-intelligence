# Adds the two version fields to the live index without rebuilding it (ADR-0032).
# Run in Azure Cloud Shell (PowerShell) BEFORE deploying code that writes contract_id or filters
# on superseded. Adding fields is allowed on an existing Azure AI Search index; existing chunks
# get null, which the retrieval filter treats as current. Safe to rerun.
$ErrorActionPreference = "Stop"
. "$PSScriptRoot/guard.ps1"   # Cloud Shell only: stops before any az command
. "$PSScriptRoot/config.ps1"
$SearchApi = "2024-07-01"

$searchToken = az account get-access-token --resource https://search.azure.com --query accessToken -o tsv
$sh  = @{ Authorization = "Bearer $searchToken" }
$sep = "https://$SRCH.search.windows.net"

$index = Invoke-RestMethod -Method Get -Uri "$sep/indexes/$($INDEX)?api-version=$SearchApi" -Headers $sh
$have  = @($index.fields | ForEach-Object { $_.name })
$add = @(
    @{ name = "contract_id"; type = "Edm.String";  filterable = $true; retrievable = $true; searchable = $false }
    @{ name = "superseded";  type = "Edm.Boolean"; filterable = $true; retrievable = $true }
) | Where-Object { $have -notcontains $_.name }

if (-not $add) { Write-Host "Index $INDEX already has contract_id and superseded: nothing to do"; return }
$index.fields = @($index.fields) + $add
$index.PSObject.Properties.Remove("@odata.context")
$index.PSObject.Properties.Remove("@odata.etag")
Invoke-RestMethod -Method Put -Uri "$sep/indexes/$($INDEX)?api-version=$SearchApi" -Headers $sh `
    -ContentType "application/json" -Body ($index | ConvertTo-Json -Depth 20) | Out-Null
$after = (Invoke-RestMethod -Method Get -Uri "$sep/indexes/$($INDEX)?api-version=$SearchApi" -Headers $sh).fields |
    Where-Object { @("contract_id", "superseded") -contains $_.name } | Select-Object name, type, filterable
$after | Format-Table
Write-Host "Added: $(@($add | ForEach-Object { $_.name }) -join ', ')"
