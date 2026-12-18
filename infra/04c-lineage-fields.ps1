# Adds the three lineage fields to the live index without rebuilding it (ADR-0035).
# Run in Azure Cloud Shell (PowerShell), THEN set LINEAGE_FIELDS=true on the ingestion Function.
# Existing chunks keep null until their contract is ingested again: the chunking settings used for
# them were not recorded, and filling in today's settings would be a guess. Safe to rerun.
# The read-modify-write runs in Python: a PowerShell round trip (Invoke-RestMethod objects back to
# JSON) altered the definition enough that the service rejected it with a bare "An error has occurred".
$ErrorActionPreference = "Stop"
. "$PSScriptRoot/guard.ps1"   # Cloud Shell only: stops before any az command
. "$PSScriptRoot/config.ps1"

$env:CI_SEARCH_URL = "https://$SRCH.search.windows.net/indexes/$($INDEX)?api-version=2024-07-01"
@'
import json, os, subprocess, urllib.error, urllib.request
tok = subprocess.check_output(["az", "account", "get-access-token", "--resource", "https://search.azure.com",
                               "--query", "accessToken", "-o", "tsv"], text=True).strip()
url = os.environ["CI_SEARCH_URL"]
h = {"Authorization": "Bearer " + tok, "Content-Type": "application/json"}
idx = json.load(urllib.request.urlopen(urllib.request.Request(url, headers=h)))
have = {f["name"] for f in idx["fields"]}
new = [f for f in [
    {"name": "text_sha256", "type": "Edm.String", "filterable": True, "retrievable": True, "searchable": False},
    {"name": "chunking_version", "type": "Edm.String", "filterable": True, "retrievable": True, "searchable": False},
    {"name": "embedding_version", "type": "Edm.String", "filterable": True, "retrievable": True, "searchable": False}] if f["name"] not in have]
if not new:
    print("Index already has the lineage fields: nothing to do")
    raise SystemExit
idx["fields"] += new
for k in ("@odata.context", "@odata.etag"):
    idx.pop(k, None)
try:
    urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(idx).encode(), headers=h, method="PUT"))
    print("Added:", ", ".join(f["name"] for f in new))
except urllib.error.HTTPError as e:
    raise SystemExit(f"HTTP {e.code}: {e.read().decode()[:800]}")
'@ | python3 -
