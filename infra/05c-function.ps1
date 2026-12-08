# Phase 5c: Event Grid -> storage queue -> Flex Consumption Function -> pipeline (ADR-0017, ADR-0018)
# Run in Cloud Shell from the repo root: pwsh ./infra/05c-function.ps1   (safe to re-run)
# Takes about 10 minutes: role propagation waits and a remote Python build.

param([switch]$SkipDeploy)
. "$PSScriptRoot/guard.ps1"   # Cloud Shell only: stops before any az command
. "$PSScriptRoot/config.ps1"
$PyVersion = "3.12"     # if Flex rejects it in this region, change to "3.11" and re-run
$Repo = Split-Path $PSScriptRoot -Parent

Write-Host "`n== Resource providers" -ForegroundColor Cyan
foreach ($ns in "Microsoft.Web", "Microsoft.EventGrid", "Microsoft.Insights", "Microsoft.OperationalInsights") {
    az provider register -n $ns --wait -o none
}
Write-Host "Registered"

# 1. Plumbing storage account: deployment package, ingest queue, host state
Write-Host "`n== Function storage $FNSA" -ForegroundColor Cyan
$exists = az storage account list -g $RG --query "[?name=='$FNSA'].name" -o tsv
if ([string]::IsNullOrEmpty($exists)) {
    # Shared keys stay on until the Function is configured for identity, then are switched off (step 6)
    az storage account create -n $FNSA -g $RG -l $LOC --sku Standard_LRS --kind StorageV2 `
        --min-tls-version TLS1_2 --allow-blob-public-access false -o none
    Write-Host "Created"
} else { Write-Host "Already exists" }
$fnsaId = az storage account show -n $FNSA -g $RG --query id -o tsv
$lakeId = az storage account show -n $SA -g $RG --query id -o tsv

Grant-Role "Storage Blob Data Contributor" $fnsaId
Grant-Role "Storage Queue Data Contributor" $fnsaId
foreach ($q in "ingest", "ingest-poison") {
    az storage queue create -n $q --account-name $FNSA --auth-mode login -o none
}
az storage container create -n app-package --account-name $FNSA --auth-mode login -o none
Write-Host "Queues ingest, ingest-poison and container app-package ready"

# 2. Function app on Flex Consumption with a system-assigned identity
Write-Host "`n== Function app $FN (Flex Consumption, Python $PyVersion)" -ForegroundColor Cyan
$exists = az functionapp list -g $RG --query "[?name=='$FN'].name" -o tsv
if ([string]::IsNullOrEmpty($exists)) {
    az functionapp create -g $RG -n $FN --storage-account $FNSA --flexconsumption-location $LOC `
        --runtime python --runtime-version $PyVersion --instance-memory 2048 `
        --deployment-storage-name $FNSA --deployment-storage-container-name app-package `
        --deployment-storage-auth-type SystemAssignedIdentity -o none
    Write-Host "Created"
} else { Write-Host "Already exists" }
$fnPrincipal = az functionapp identity show -g $RG -n $FN --query principalId -o tsv
if ([string]::IsNullOrEmpty($fnPrincipal)) {
    $fnPrincipal = az functionapp identity assign -g $RG -n $FN --query principalId -o tsv
}
Write-Host "Function identity: $fnPrincipal"

# 3. Least-privilege roles for the Function identity
Write-Host "`n== Function identity roles" -ForegroundColor Cyan
$new = $false
$new = (Grant-RoleToPrincipal $fnPrincipal "Storage Blob Data Owner" $fnsaId) -or $new
$new = (Grant-RoleToPrincipal $fnPrincipal "Storage Queue Data Contributor" $fnsaId) -or $new
$new = (Grant-RoleToPrincipal $fnPrincipal "Storage Blob Data Contributor" $lakeId) -or $new
$new = (Grant-RoleToPrincipal $fnPrincipal "Cognitive Services User" (az cognitiveservices account show -n $DI -g $RG --query id -o tsv)) -or $new
$new = (Grant-RoleToPrincipal $fnPrincipal "Cognitive Services OpenAI User" (az cognitiveservices account show -n $AOAI -g $RG --query id -o tsv)) -or $new
$new = (Grant-RoleToPrincipal $fnPrincipal "Search Index Data Contributor" (az search service show -n $SRCH -g $RG --query id -o tsv)) -or $new

# 4. App settings: identity-based connections only, no connection strings
Write-Host "`n== App settings" -ForegroundColor Cyan
az functionapp config appsettings set -g $RG -n $FN -o none --settings `
    "AzureWebJobsStorage__accountName=$FNSA" `
    "IngestQueue__queueServiceUri=https://$FNSA.queue.core.windows.net" `
    "AOAI=$AOAI" "SA=$SA" "DI=$DI" "SRCH=$SRCH" "INDEX=$INDEX" "EMBED_DIMS=$EMBED_DIMS" "EMBED_TPM=150000"
az functionapp config appsettings delete -g $RG -n $FN --setting-names AzureWebJobsStorage -o none 2>$null
Write-Host "Identity-based settings applied; AzureWebJobsStorage connection string removed"

if ($new) { Write-Host "Waiting 120 s for new role assignments..."; Start-Sleep -Seconds 120 }

# 5. Deploy the code: same pipeline library as the batch script, remote build on Azure
if (-not $SkipDeploy) {
Write-Host "`n== Deploy" -ForegroundColor Cyan
# Stage only what the Function needs (Compress-Archive flattens individual files, so copy into a tree first)
$src   = Join-Path $Repo "ingestion"
$stage = Join-Path ([IO.Path]::GetTempPath()) "ingestion-stage"
$pkg   = Join-Path ([IO.Path]::GetTempPath()) "ingestion.zip"
Remove-Item $stage, $pkg -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Path (Join-Path $stage "pipeline") -Force | Out-Null
Copy-Item (Join-Path $src "function_app.py"), (Join-Path $src "host.json"), (Join-Path $src "requirements.txt") $stage
Copy-Item (Join-Path $src "pipeline/*.py") (Join-Path $stage "pipeline")
Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $pkg
Write-Host "Package: $((Get-ChildItem $stage -Recurse -File).Count) files"
az functionapp deployment source config-zip -g $RG -n $FN --src $pkg --build-remote true -o none
Start-Sleep -Seconds 20
$fns = az functionapp function list -g $RG -n $FN --query "[].name" -o tsv
Write-Host "Functions deployed: $fns   (expect $FN/ingest and $FN/reconcile_access)"
} else { Write-Host "`n== Deploy skipped (-SkipDeploy)" -ForegroundColor Cyan }

# 6. Now that the Function uses its identity, switch shared keys off on the plumbing account
Write-Host "`n== Disable shared keys on $FNSA" -ForegroundColor Cyan
az storage account update -n $FNSA -g $RG --allow-shared-key-access false -o none
Write-Host "Shared key access: $(az storage account show -n $FNSA -g $RG --query allowSharedKeyAccess -o tsv)"

# 7. Event Grid system topic on the data lake, with its own identity for delivery and dead-lettering.
#    The CLI in Cloud Shell lacks identity-delivery options for system topics, so steps 7 and 8 call
#    the Resource Manager API directly (az rest). This is also what the phase 14 Bicep will declare.
$EgApi = "2022-06-15"
Write-Host "`n== Event Grid system topic $EGT" -ForegroundColor Cyan
$topic = az eventgrid system-topic list -g $RG --query "[?source=='$lakeId'].name | [0]" -o tsv
if ([string]::IsNullOrEmpty($topic)) {
    az eventgrid system-topic create -g $RG -n $EGT -l $LOC --topic-type microsoft.storage.storageaccounts `
        --source $lakeId -o none
    $topic = $EGT
    Write-Host "Created"
} else { Write-Host "Using existing topic $topic" }
$topicId = az eventgrid system-topic show -g $RG -n $topic --query id -o tsv
$topicUrl = "https://management.azure.com$($topicId)?api-version=$EgApi"

function Invoke-Arm($Method, $Url, $BodyObject) {
    $tmp = New-TemporaryFile
    $BodyObject | ConvertTo-Json -Depth 20 | Set-Content $tmp
    $out = az rest --method $Method --url $Url --body "@$tmp" --headers "Content-Type=application/json" 2>&1
    Remove-Item $tmp
    if ($LASTEXITCODE -ne 0) { throw "$Method $Url failed: $out" }
    return $out
}

$topicPrincipal = az rest --method get --url $topicUrl --query identity.principalId -o tsv
if ([string]::IsNullOrEmpty($topicPrincipal)) {
    Invoke-Arm "patch" $topicUrl @{ identity = @{ type = "SystemAssigned" } } | Out-Null
    for ($i = 0; $i -lt 12 -and [string]::IsNullOrEmpty($topicPrincipal); $i++) {
        Start-Sleep -Seconds 5
        $topicPrincipal = az rest --method get --url $topicUrl --query identity.principalId -o tsv
    }
}
if ([string]::IsNullOrEmpty($topicPrincipal)) { throw "System topic identity was not created" }
Write-Host "Topic identity: $topicPrincipal"
$new = $false
$new = (Grant-RoleToPrincipal $topicPrincipal "Storage Queue Data Message Sender" $fnsaId) -or $new
$new = (Grant-RoleToPrincipal $topicPrincipal "Storage Blob Data Contributor" $lakeId) -or $new
if ($new) { Write-Host "Waiting 120 s for topic role assignments..."; Start-Sleep -Seconds 120 }

# 8. Two subscriptions, both for PDFs under contracts-raw/inbox/ only, delivered to the same queue and
#    dead-lettered with the topic's identity (no keys, no SAS):
#      ingest-inbox  real blob writes  -> index the contract
#      delete-inbox  file deletions    -> remove its chunks, settle its versions (ADR-0033)
#    A directory deleted in one call raises one DirectoryDeleted event, not one per file; the reconcile
#    catches those, which is why it stays as the safety net.
function Set-InboxSubscription($Name, $EventType, $Apis) {
    Write-Host "`n== Event subscription $Name" -ForegroundColor Cyan
    $sub = @{
        properties = @{
            deliveryWithResourceIdentity = @{
                identity    = @{ type = "SystemAssigned" }
                destination = @{ endpointType = "StorageQueue"
                                 properties = @{ resourceId = $fnsaId; queueName = "ingest"; queueMessageTimeToLiveInSeconds = 604800 } }
            }
            filter = @{
                includedEventTypes = @($EventType)
                subjectBeginsWith  = "/blobServices/default/containers/contracts-raw/blobs/inbox/"
                subjectEndsWith    = ".pdf"
                advancedFilters    = @(@{ operatorType = "StringIn"; key = "data.api"; values = $Apis })
            }
            retryPolicy = @{ maxDeliveryAttempts = 10; eventTimeToLiveInMinutes = 1440 }
            deadLetterWithResourceIdentity = @{
                identity              = @{ type = "SystemAssigned" }
                deadLetterDestination = @{ endpointType = "StorageBlob"
                                           properties = @{ resourceId = $lakeId; blobContainerName = "deadletter" } }
            }
            eventDeliverySchema = "EventGridSchema"
        }
    }
    $subUrl = "https://management.azure.com$topicId/eventSubscriptions/$($Name)?api-version=$EgApi"
    Invoke-Arm "put" $subUrl $sub | Out-Null
    for ($i = 0; $i -lt 12; $i++) {
        $state = az rest --method get --url $subUrl --query properties.provisioningState -o tsv
        if ($state -in "Succeeded", "Failed") { break }
        Start-Sleep -Seconds 5
    }
    Write-Host "Subscription $Name state: $state   (expect Succeeded)"
}
Set-InboxSubscription "ingest-inbox" "Microsoft.Storage.BlobCreated" @("PutBlob", "PutBlockList", "FlushWithClose")
Set-InboxSubscription "delete-inbox" "Microsoft.Storage.BlobDeleted" @("DeleteBlob", "DeleteFile")

# 9. Verify: every role each identity should hold, read back from Azure rather than assumed
Write-Host "`n== Verify role assignments" -ForegroundColor Cyan
foreach ($p in @(@{ name = "Function"; id = $fnPrincipal }, @{ name = "Event Grid topic"; id = $topicPrincipal })) {
    Write-Host "$($p.name):"
    az role assignment list --assignee $p.id --all `
        --query "[].{role:roleDefinitionName, scope:scope}" -o table
}

Write-Host "`nReady. Test from the laptop with: python ingestion/upload_to_inbox.py <pdf> --type <type> --groups grp-legal" -ForegroundColor Green
