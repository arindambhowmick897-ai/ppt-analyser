# Deploying to Azure Container Apps (free, no card)

One container serves both the website and the API. It runs on **Azure Container Apps** (Azure for
Students subscription), scales to zero when nobody is using it, and pulls its image from
**GitHub Container Registry** (ghcr.io), which is free. Azure Container Registry is not used, because
it has no free tier.

```
GitHub push ──► GitHub Actions: test ─► build image ─► push to ghcr.io ─► az containerapp update
                                                                             │
visitor ──► https://<app>.<region>.azurecontainerapps.io  (website + API, scales 0 → 1)
```

## What it costs

These figures are the monthly free allowance of the Consumption plan, as of 2026. Check the Azure
pricing page before relying on them.

| Allowance | At 2 vCPU / 4 GiB |
| --- | --- |
| 180,000 vCPU-seconds | 25 hours awake |
| 360,000 GiB-seconds | 25 hours awake |
| 2 million requests | far more than needed |

Billing covers **the whole time a replica is awake**. After the last request it stays up for a
cooldown period (300 s by default) before scaling to zero. One visit therefore costs at least about
5 minutes, which puts the free tier at roughly **300 visits a month**. Several analyses during one visit
share the same window. To stretch it further:

- Lower the cooldown period to 60–120 s (step 6 below).
- Set a budget alert in the portal: Cost Management → Budgets, for example $5 a month with an alert at
  50%. Azure for Students hard-stops at $100 of credit, so a mistake cannot bill you, but it could use up
  the credit.

Never set `--min-replicas 1`. An always-on replica uses the free allowance in about a day.

**Cold start:** after an idle period the first visitor waits while Azure pulls the image (about 3 GB)
and the app loads its models. Expect **30–90 seconds**. The site shows "Waking the server up" while this
happens.

## One-time setup

Run these in PowerShell. Each command is a single line, so it pastes cleanly.

### 1. Push the code to GitHub

The workflow in `.github/workflows/deploy.yml` runs the tests, builds the image and pushes it to
`ghcr.io/arindambhowmick897-ai/ppt-analyzer`. Until step 7 is done, it stops after the build.
Check the **Actions** tab until the run is green, which takes 15–25 minutes the first time.

### 2. Install the Azure CLI and sign in

```powershell
winget install --id Microsoft.AzureCLI --exact
```

Open a new terminal, then:

```powershell
az login
```

```powershell
az account show --query "{name:name, id:id}" -o table
```

The name should say *Azure for Students*.

### 3. Register the providers and add the CLI extension

```powershell
az provider register --namespace Microsoft.App --wait
```

```powershell
az extension add --name containerapp --upgrade
```

### 4. Create a resource group and environment

Azure for Students only allows a few regions. `centralindia` is closest; if it is refused, the error
message lists the allowed ones.

```powershell
az group create --name ppt-analyzer --location centralindia
```

`--logs-destination none` skips Log Analytics, which charges for every log line it ingests.

```powershell
az containerapp env create --name ppt-analyzer-env --resource-group ppt-analyzer --location centralindia --logs-destination none
```

### 5. Let Azure pull the private image

While the repository is private, the image is private too. Create a GitHub token that can read packages:
GitHub → Settings → Developer settings → Personal access tokens → **Tokens (classic)** → scope
`read:packages` only, expiry 1 year. Then create the app, pasting your token where indicated:

```powershell
az containerapp create --name ppt-analyzer --resource-group ppt-analyzer --environment ppt-analyzer-env --image ghcr.io/arindambhowmick897-ai/ppt-analyzer:latest --registry-server ghcr.io --registry-username arindambhowmick897-ai --registry-password <YOUR_READ_PACKAGES_TOKEN> --target-port 8000 --ingress external --cpu 2 --memory 4Gi --min-replicas 0 --max-replicas 1
```

`--max-replicas 1` caps the cost: requests queue behind each other instead of starting a second copy.
Print the site address:

```powershell
az containerapp show --name ppt-analyzer --resource-group ppt-analyzer --query properties.configuration.ingress.fqdn -o tsv
```

### 6. Shorten the scale-to-zero cooldown (optional, saves the free allowance)

In the portal, open the container app → **Application** → **Scale** and set the cooldown period to
**120 seconds**. Scaling is configured in the portal here because CLI support for this setting varies
between versions.

### 7. Let GitHub Actions deploy each new version

Create a service principal that can update only this resource group. Replace `<SUBSCRIPTION_ID>` with
the id from step 2:

```powershell
az ad sp create-for-rbac --name ppt-analyzer-ci --role contributor --scopes /subscriptions/<SUBSCRIPTION_ID>/resourceGroups/ppt-analyzer --json-auth
```

Then go to GitHub → repository → Settings → **Secrets and variables → Actions**:

- **Secret** `AZURE_CREDENTIALS`: the whole JSON output of the command above.
- **Variable** `AZURE_CONTAINERAPP`: `ppt-analyzer`
- **Variable** `AZURE_RESOURCE_GROUP`: `ppt-analyzer`

From now on, every push to `main` that changes the app is tested, built and deployed automatically.

## Optional: a separate static front end

The container already serves the website. If you would rather host `web/` on Azure Static Web Apps or
Cloudflare Pages:

1. Set `window.PPT_API_BASE` in `web/config.js` to the container app URL.
2. Allow that site to call the API:

```powershell
az containerapp update --name ppt-analyzer --resource-group ppt-analyzer --set-env-vars ALLOWED_ORIGINS=https://<your-site>
```

## Going public

When you flip the repository to public before the LinkedIn post, also make the package public
(GitHub → your profile → Packages → ppt-analyzer → Package settings → Change visibility). You can then
remove the registry token from the container app.
