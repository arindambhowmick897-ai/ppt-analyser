# Deploying to Azure Container Apps (Azure for Students, no card)

One container serves both the website and the API. It runs on **Azure Container Apps**, scales to zero
when nobody is using it, and pulls its image from **Azure Container Registry** (ACR) in the same region.
The image is built **in Azure** with `az acr build`: no Docker on the laptop and no GitHub repo needed.

```
laptop ──az acr build──► ACR Tasks builds the image ──► pptanalyzer.azurecr.io/ppt-analyzer
   (uploads ~1.1 GB:                                           │ pulled on each cold start
    code + taste model + fine-tuned coach)                     ▼
visitor ──► https://ppt-analyzer.<id>.centralindia.azurecontainerapps.io  (website + API, scales 0 → 1)
```

Live resources (all in resource group `ppt-analyzer`, region `centralindia`):

| Resource | Name | Notes |
| --- | --- | --- |
| Container registry | `pptanalyzer` (Standard) | Free for the first 12 months on Azure for Students |
| Container Apps environment | `ppt-analyzer-env` | No Log Analytics (it bills per log line) |
| Container app | `ppt-analyzer` | 2 vCPU / 4 GiB, min 0 / max 1 replicas |
| Storage account | `pptanalyzermodels` (private, LRS) | Holds the fine-tuned coach GGUF for builds |
| Budget | `ppt-analyzer-10usd` | $10/month; emails the subscription owner at 50%, 100% and forecast 100% |

## What it costs

| Item | Cost |
| --- | --- |
| Container Apps | Free monthly allowance: 180,000 vCPU-s, 360,000 GiB-s, 2M requests. At 2 vCPU / 4 GiB that is ~25 hours awake a month. |
| ACR Standard | Free for 12 months (Azure for Students "free services"), then ~$20/month: **see "Month 11" below.** |
| ACR build (`az acr build`) | Billed per second of build time, about $0.10 per build from the credit. |
| Blob storage (coach, ~1 GB) | About $0.02/month; 5 GB free for 12 months. |
| Image pulls | Free (registry and app are in the same region). |

Billing covers the **whole time a replica is awake**, including the cooldown after the last request
(set to 120 s below). Never set `--min-replicas 1`: an always-on replica uses the free allowance in about
a day. Azure for Students hard-stops at $100 of credit, so a mistake cannot bill a card, but it could use
up the credit; the budget alert is there to catch that.

**Cold start:** after an idle period the first visitor waits while Azure pulls the ~3 GB image and loads
the models: expect 30–90 s. The site shows "Waking the server" meanwhile.

## Commands used (PowerShell, one line each)

### 1. Sign in and prepare the subscription (once)

```powershell
az login
```

```powershell
az provider register --namespace Microsoft.App --wait
```

```powershell
az provider register --namespace Microsoft.ContainerRegistry --wait
```

```powershell
az extension add --name containerapp --upgrade
```

The subscription's policy allows only `malaysiawest`, `uaenorth`, `centralindia`, `eastasia` and
`indiasouthcentral`.

### 2. Resource group, registry, environment (once)

```powershell
az group create --name ppt-analyzer --location centralindia
```

```powershell
az acr create --name pptanalyzer --resource-group ppt-analyzer --location centralindia --sku Standard --admin-enabled false
```

```powershell
az containerapp env create --name ppt-analyzer-env --resource-group ppt-analyzer --location centralindia --logs-destination none
```

### 3. Put the fine-tuned coach in Blob storage (once, or when the coach changes)

`az acr build` gives its upload only **one hour**. Over a ~3 Mbit/s home connection the 986 MB coach
does not make it, so the coach lives in a private storage account and the build downloads it inside
Azure. Storage costs about $0.02/month (Azure for Students includes 5 GB of blob storage for 12 months).

```powershell
az provider register --namespace Microsoft.Storage --wait
```

```powershell
az storage account create --name pptanalyzermodels --resource-group ppt-analyzer --location centralindia --sku Standard_LRS --kind StorageV2 --allow-blob-public-access false --min-tls-version TLS1_2
```

```powershell
az storage container create --name models --account-name pptanalyzermodels --auth-mode key
```

This upload has no time limit (about 45–60 minutes here). Run it from the main checkout:

```powershell
az storage blob upload --account-name pptanalyzermodels --auth-mode key --container-name models --name coach-qwen2.5-1.5b-q4_k_m.gguf --file models/coach-qwen2.5-1.5b-q4_k_m.gguf --max-connections 4 --overwrite
```

### 4. Build the image in Azure (every release)

Make a read-only link to the coach that expires in 3 hours. The link ends up in the image history,
so it must be short-lived. Set the expiry a few hours ahead of now, in UTC:

```powershell
$coach = az storage blob generate-sas --account-name pptanalyzermodels --auth-mode key --container-name models --name coach-qwen2.5-1.5b-q4_k_m.gguf --permissions r --expiry 2026-12-17T20:00Z --https-only --full-uri -o tsv
```

The taste model is gitignored, so build from a checkout that has `models/taste/taste_int8.onnx` (the main
checkout does). `.dockerignore` lets only that model file through (~90 MB upload), and the embedder
and the coach are downloaded inside the build. The build fails if the taste model is missing (pass
`--build-arg REQUIRE_TASTE=0` to build without it). Bump the tag each release:

```powershell
az acr build --registry pptanalyzer --image ppt-analyzer:v1 --image ppt-analyzer:latest --platform linux/amd64 --timeout 7200 --build-arg COACH_URL=$coach --file Dockerfile .
```

The build itself takes about 10–20 minutes.

### 5. Create the container app (once)

`--registry-identity system` gives the app a managed identity with pull rights on the registry, so no
password is stored anywhere.

```powershell
az containerapp create --name ppt-analyzer --resource-group ppt-analyzer --environment ppt-analyzer-env --image pptanalyzer.azurecr.io/ppt-analyzer:v1 --registry-server pptanalyzer.azurecr.io --registry-identity system --target-port 8000 --ingress external --cpu 2 --memory 4Gi --min-replicas 0 --max-replicas 1
```

`--max-replicas 1` caps the cost: requests queue instead of starting a second copy.

Shorten the scale-to-zero cooldown from 300 s to 120 s (fewer billed seconds per visit):

```powershell
az resource update --resource-group ppt-analyzer --name ppt-analyzer --resource-type Microsoft.App/containerApps --set properties.template.scale.cooldownPeriod=120
```

Print the public address:

```powershell
az containerapp show --name ppt-analyzer --resource-group ppt-analyzer --query properties.configuration.ingress.fqdn -o tsv
```

### 6. Release a new version

After step 4 with a new tag:

```powershell
az containerapp update --name ppt-analyzer --resource-group ppt-analyzer --image pptanalyzer.azurecr.io/ppt-analyzer:v2
```

### 7. Budget alert (once)

Created with the Cost Management REST API (the `az consumption budget` command cannot set alert
recipients). `budget.json` sets $10/month and emails the subscription **Owner** role:

```json
{"properties":{"category":"Cost","amount":10,"timeGrain":"Monthly",
 "timePeriod":{"startDate":"2026-12-01T00:00:00Z","endDate":"2028-12-01T00:00:00Z"},
 "notifications":{
  "actual50":{"enabled":true,"operator":"GreaterThanOrEqualTo","threshold":50,"contactRoles":["Owner"],"thresholdType":"Actual"},
  "actual100":{"enabled":true,"operator":"GreaterThanOrEqualTo","threshold":100,"contactRoles":["Owner"],"thresholdType":"Actual"},
  "forecast100":{"enabled":true,"operator":"GreaterThanOrEqualTo","threshold":100,"contactRoles":["Owner"],"thresholdType":"Forecasted"}}}}
```

```powershell
az rest --method put --url "https://management.azure.com/subscriptions/<SUBSCRIPTION_ID>/providers/Microsoft.Consumption/budgets/ppt-analyzer-10usd?api-version=2023-11-01" --body "@budget.json"
```

## Month 11 (before December 2027): leave the free registry tier

The free Standard registry ends 12 months after the subscription started. Before then, either:

- **Downgrade to Basic** (~$5/month from the credit, same registry and image, 10 GB is plenty):

  ```powershell
  az acr update --name pptanalyzer --sku Basic
  ```

- **Or move to GitHub Container Registry ($0)** once the GitHub repo exists: push the code, let
  `.github/workflows/deploy.yml` build to `ghcr.io`, point the app at that image with registry
  credentials (a GitHub token with `read:packages`, or none once the package is public), then delete
  the ACR (`az acr delete --name pptanalyzer`). CI builds ship without the taste model and with the base
  coach unless those files are hosted somewhere the workflow can download them (for example a Hugging
  Face repo and `--build-arg COACH_REPO=...`); decide that before switching.

## Optional: a separate static front end

The container already serves the website. To host `web/` on Azure Static Web Apps or Cloudflare Pages
instead, set `window.PPT_API_BASE` in `web/config.js` to the container app URL and allow that origin:

```powershell
az containerapp update --name ppt-analyzer --resource-group ppt-analyzer --set-env-vars ALLOWED_ORIGINS=https://<your-site>
```

## Tearing it all down

Deletes everything above (the registry, the image, the app) and stops all charges:

```powershell
az group delete --name ppt-analyzer
```
