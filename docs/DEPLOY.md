# Deploying to Azure Container Apps (Azure for Students, no card)

One container serves both the website and the API. It runs on **Azure Container Apps**, scales to zero
when nobody is using it, and pulls its image from **GitHub Container Registry** (ghcr.io, free). The
image is built by **GitHub Actions** on GitHub's free runners: no Docker on the laptop.

```
git push ──► GitHub Actions: tests ─► fetch models from Azure Blob ─► build ─► ghcr.io/arindambhowmick897-ai/ppt-analyzer
                                                                                     │ pulled on each cold start
visitor ──► https://ppt-analyzer.<id>.centralindia.azurecontainerapps.io  ◄──────────┘  (website + API, scales 0 → 1)
```

### Why not build in Azure?

`az acr build` (ACR Tasks) is **blocked on Azure for Students** subscriptions: it fails with
`TasksOperationsNotAllowed`, and Microsoft only lifts that through a support request. Azure Container
Registry also has no free tier after the first 12 months. GitHub builds and stores the image for free.

### Where the models come from

The taste model (`models/taste/taste_int8.onnx`, 89 MB) and the fine-tuned coach
(`models/coach-qwen2.5-1.5b-q4_k_m.gguf`, 986 MB) are gitignored. They live in a **private Azure Blob
container**, and the workflow downloads them with a read-only token (`MODELS_SAS` secret). The embedder is
downloaded from Hugging Face during the build. All three are baked into the image, so nothing is
fetched at runtime.

The Dockerfile compiles llama-cpp-python itself (a first build stage, adding a few minutes), because the
upstream prebuilt Linux CPU wheels are linked against musl and cannot load on the Debian image. The last
build step loads the embedder and the coach as the runtime user, so a model that cannot load fails the
build instead of silently putting the live site on its fallbacks. After a deploy, `/health` should show
`"embedder_loaded": true`.

## Live resources

All in resource group `ppt-analyzer`, region `centralindia`. The subscription's policy only allows
`malaysiawest`, `uaenorth`, `centralindia`, `eastasia` and `indiasouthcentral`.

| Resource | Name | Notes |
| --- | --- | --- |
| Storage account | `pptanalyzermodels` (private, LRS) | Container `models`: `taste/taste_int8.onnx`, `coach-qwen2.5-1.5b-q4_k_m.gguf` |
| Container Apps environment | `ppt-analyzer-env` | No Log Analytics (it bills per log line) |
| Container app | `ppt-analyzer` | 2 vCPU / 4 GiB, min 0 / max 1 replicas |
| Budget | `ppt-analyzer-10usd` | $10/month; emails the subscription owner at 50%, 100% and forecast 100% |

## What it costs

| Item | Cost |
| --- | --- |
| Container Apps | Free monthly allowance: 180,000 vCPU-s, 360,000 GiB-s, 2M requests. At 2 vCPU / 4 GiB that is ~25 hours awake a month. |
| Blob storage (~1.1 GB) | About $0.02/month; 5 GB free for 12 months on Azure for Students. |
| GitHub Actions + ghcr.io | Free (private repos: 2,000 Actions minutes/month; a build takes ~15–25 min). |

Billing covers the **whole time a replica is awake**, including the cooldown after the last request
(Azure's default is 300 s; see step 4). Never set `--min-replicas 1`: an always-on replica uses the free allowance in about
a day. Azure for Students hard-stops at $100 of credit, so a mistake cannot bill a card, but it could use
up the credit; the budget alert is there to catch that.

**Cold start:** after an idle period the first visitor waits while Azure pulls the ~3 GB image and loads
the models: expect 30–90 s. The site shows "Waking the server" meanwhile.

## One-time setup (PowerShell, one command per block)

### 1. Azure: sign in, providers, resource group, environment

```powershell
az login
```

```powershell
az provider register --namespace Microsoft.App --wait
```

```powershell
az provider register --namespace Microsoft.Storage --wait
```

```powershell
az extension add --name containerapp --upgrade
```

```powershell
az group create --name ppt-analyzer --location centralindia
```

```powershell
az containerapp env create --name ppt-analyzer-env --resource-group ppt-analyzer --location centralindia --logs-destination none
```

### 2. Azure: private storage for the models

```powershell
az storage account create --name pptanalyzermodels --resource-group ppt-analyzer --location centralindia --sku Standard_LRS --kind StorageV2 --allow-blob-public-access false --min-tls-version TLS1_2
```

```powershell
az storage container create --name models --account-name pptanalyzermodels --auth-mode key
```

Run the two uploads from the main checkout. They have no time limit; on ~3 Mbit/s home upload they
take about an hour and about 5 minutes:

```powershell
az storage blob upload --account-name pptanalyzermodels --auth-mode key --container-name models --name coach-qwen2.5-1.5b-q4_k_m.gguf --file models/coach-qwen2.5-1.5b-q4_k_m.gguf --max-connections 4 --overwrite
```

```powershell
az storage blob upload --account-name pptanalyzermodels --auth-mode key --container-name models --name taste/taste_int8.onnx --file models/taste/taste_int8.onnx --max-connections 4 --overwrite
```

Re-run the matching upload whenever a model is retrained.

### 3. GitHub: private repo, models secret, push

1. On github.com create a **private** repository `ppt-analyser` with no README, license or .gitignore.
2. Make a read-only token for the `models` container, valid for one year, and copy it to the
   clipboard. It never appears on screen:

   ```powershell
   az storage container generate-sas --account-name pptanalyzermodels --auth-mode key --name models --permissions r --expiry 2027-12-01T00:00Z --https-only -o tsv | Set-Clipboard
   ```

   Repository → Settings → **Secrets and variables → Actions** → New repository secret:
   name `MODELS_SAS`, value: paste. Renew it before it expires (same command, new date).
3. Push. The first push asks you to sign in to GitHub in the browser:

   ```powershell
   git remote add origin https://github.com/arindambhowmick897-ai/ppt-analyser.git
   ```

   ```powershell
   git push -u origin main
   ```

The **Actions** tab shows the run: tests, then the image build, about 15–25 minutes the first time. The
image appears under your GitHub profile → **Packages** → `ppt-analyzer`.

### 4. Azure: create the container app

While the repository is private, the image is private too, so Azure needs a token to pull it. On GitHub,
go to Settings → Developer settings → Personal access tokens → **Tokens (classic)**, and create one with
only the `read:packages` scope and a 1-year expiry. Run this yourself, pasting the token in place of the
placeholder:

```powershell
az containerapp create --name ppt-analyzer --resource-group ppt-analyzer --environment ppt-analyzer-env --image ghcr.io/arindambhowmick897-ai/ppt-analyzer:latest --registry-server ghcr.io --registry-username arindambhowmick897-ai --registry-password <READ_PACKAGES_TOKEN> --target-port 8000 --ingress external --cpu 2 --memory 4Gi --min-replicas 0 --max-replicas 1
```

`--max-replicas 1` caps the cost: requests queue instead of starting a second copy.

The scale-to-zero cooldown stays at Azure's default of **300 s**. Lowering it to 120 s would save billed
seconds per visit, but neither CLI route worked here (December 2026):
- `az resource update ... --set properties.template.scale.cooldownPeriod=120` fails with
  `ContainerAppSecretInvalid`, because the stored registry password is not returned to the client.
- A PATCH through the REST API is rejected by API version 2024-03-01, and accepted by 2025-01-01 but
  not applied.

Try the portal (container app → Application → Scale) if you want it.

Print the public address:

```powershell
az containerapp show --name ppt-analyzer --resource-group ppt-analyzer --query properties.configuration.ingress.fqdn -o tsv
```

### 5. Budget alert

Created with the Cost Management REST API (the `az consumption budget` command cannot set alert
recipients). Save this as `budget.json`. It sets $10/month and emails the subscription **Owner** role:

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

## Releasing a new version

Push to `main`. The workflow tests, builds and pushes `ghcr.io/...:latest` and `:<commit sha>`, then its
`deploy` job points the app at the new image and waits until `/health` reports every model loaded. A push
that touches only docs or the README does not run the workflow (see `paths:` in the workflow).

To roll back, or to deploy by hand, point the app at any earlier image:

```powershell
az containerapp update --name ppt-analyzer --resource-group ppt-analyzer --image ghcr.io/arindambhowmick897-ai/ppt-analyzer:<commit sha>
```

### How the automatic deploy logs in (set up once, no password stored)

The deploy job uses GitHub's keyless login (OIDC): Azure trusts GitHub's short-lived token, but only for
workflow runs on `main` of this repository, and the identity can change only the container app.

```powershell
az ad app create --display-name ppt-analyzer-ci --query appId -o tsv
az ad sp create --id <APP_ID>
az ad app federated-credential create --id <APP_ID> --parameters "@fc.json"
az role assignment create --assignee-object-id <SP_OBJECT_ID> --assignee-principal-type ServicePrincipal --role Contributor --scope /subscriptions/<SUBSCRIPTION_ID>/resourceGroups/ppt-analyzer/providers/Microsoft.App/containerapps/ppt-analyzer
```

`fc.json`:

```json
{"name": "github-main", "issuer": "https://token.actions.githubusercontent.com",
 "subject": "repo:arindambhowmick897-ai/ppt-analyser:ref:refs/heads/main", "audiences": ["api://AzureADTokenExchange"]}
```

GitHub may present the subject with the owner and repository IDs instead of names (the login then fails with
`AADSTS700213: No matching federated identity record`). This repository needs both forms, so add a second
credential (`github-main-ids`) whose subject is
`repo:arindambhowmick897-ai@295534706/ppt-analyser@1500985779:ref:refs/heads/main`; the failed run's log
prints the exact subject.

Then add these repository **variables** (GitHub → Settings → Secrets and variables → Actions → Variables);
they are IDs, not secrets: `AZURE_CLIENT_ID` (the app ID), `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`AZURE_CONTAINERAPP=ppt-analyzer` and `AZURE_RESOURCE_GROUP=ppt-analyzer`. Delete `AZURE_CONTAINERAPP` to
switch automatic deploys off. To revoke access entirely: `az ad app delete --id <APP_ID>`.

## Going public (LinkedIn launch)

When you flip the repository to public, also make the package public (GitHub → your profile → Packages →
ppt-analyzer → Package settings → Change visibility). That also publishes the baked-in fine-tuned coach
and taste model, so decide that first. A public package needs no pull token:

```powershell
az containerapp registry remove --name ppt-analyzer --resource-group ppt-analyzer --server ghcr.io
```

## Optional: a separate static front end

The container already serves the website. To host `web/` on Azure Static Web Apps or Cloudflare Pages
instead, set `window.PPT_API_BASE` in `web/config.js` to the container app URL and allow that origin:

```powershell
az containerapp update --name ppt-analyzer --resource-group ppt-analyzer --set-env-vars ALLOWED_ORIGINS=https://<your-site>
```

## Tearing it all down

Deletes the app, the environment and the model storage, and stops all Azure charges:

```powershell
az group delete --name ppt-analyzer
```
