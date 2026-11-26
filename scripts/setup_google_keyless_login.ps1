param(
    [string]$Repo = "QuinnDavids/uspire-data-engine",
    [string]$ServiceAccountName = "uspire-engine-ci"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$projectLine = Get-Content (Join-Path $root ".env") | Where-Object { $_ -match '^GCP_PROJECT=' } | Select-Object -First 1
if (-not $projectLine) { throw "GCP_PROJECT is not in .env" }
$project = ($projectLine -split '=', 2)[1].Trim().Trim('"')
$sa = "$ServiceAccountName@$project.iam.gserviceaccount.com"

function Invoke-Gcloud {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & gcloud @args
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { throw "gcloud $($args -join ' ') failed (exit code $code)" }
}

function Test-Gcloud {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & gcloud @args 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $previous
    }
}

Write-Host "Project: $project   Repo allowed in: $Repo   Service account: $sa"

Invoke-Gcloud services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com --project $project

if (-not (Test-Gcloud iam workload-identity-pools describe github --location=global --project $project)) {
    Invoke-Gcloud iam workload-identity-pools create github --location=global --project $project --display-name="GitHub Actions"
}

if (-not (Test-Gcloud iam workload-identity-pools providers describe github-actions --location=global --workload-identity-pool=github --project $project)) {
    Invoke-Gcloud iam workload-identity-pools providers create-oidc github-actions `
        --location=global --workload-identity-pool=github --project $project `
        --issuer-uri="https://token.actions.githubusercontent.com" `
        --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" `
        --attribute-condition="assertion.repository=='$Repo'"
}

$number = (& gcloud projects describe $project --format="value(projectNumber)").Trim()
Invoke-Gcloud iam service-accounts add-iam-policy-binding $sa --project $project `
    --role="roles/iam.workloadIdentityUser" `
    --member="principalSet://iam.googleapis.com/projects/$number/locations/global/workloadIdentityPools/github/attribute.repository/$Repo" | Out-Null

foreach ($role in "roles/bigquery.dataEditor", "roles/bigquery.jobUser") {
    Invoke-Gcloud projects add-iam-policy-binding $project --member="serviceAccount:$sa" --role=$role --condition=None | Out-Null
}

$provider = "projects/$number/locations/global/workloadIdentityPools/github/providers/github-actions"
Write-Host ""
Write-Host "Done. Only the repository $Repo can sign in as $sa."
Write-Host "GitHub secrets to set:"
Write-Host "  GCP_SERVICE_ACCOUNT = $sa"
Write-Host "  GCP_WIF_PROVIDER    = $provider"
