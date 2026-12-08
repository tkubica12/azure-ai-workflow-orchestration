# Rescue the order: two ways to orchestrate AI on Azure

A small, visual learning lab comparing **Azure Logic Apps Automation (public preview)**
with **the Durable Task SDK + Azure Durable Task Scheduler (DTS)**.
All business data is fictional. This is not a production reference architecture.

**Read:** [Azure-hosted interactive learning page](https://red-pond-01e604603.4.azurestaticapps.net/).
Editable source: [`docs/index.html`](docs/index.html).
Offline, single-file copy: [`docs/index.standalone.html`](docs/index.standalone.html).
Read view only; no generated PDF files.

## What actually ran

| Scenario | DTS instance | Automation run | Observed outcome |
|---|---|---|---|
| Happy | `dts-happy-a08f4897` | `automation-happy-8739f604` | Both reserve 200 units for $2,100 |
| Transient supplier failure | `dts-retry-bcb29bb4` | `automation-retry-41c90e01` | Both: B succeeds on attempt 2; A called once |
| Approval | `dts-approval-4789dd07` | `automation-approval-a96646ba` | Both pause, then reserve once for $2,240; DTS also survives a verified worker kill/restart |
| Stock changes during approval | `dts-stale-851d4da1` | `automation-stale-46d748f4` | Both fail revalidation; zero reservations |

[`evidence/`](evidence/) contains real scheduler history, generated adapter source,
Sandbox IDs, activity traces and before/during/after recovery snapshots.
The recovery worker was absent for 12.1 seconds. The adapter executed once across replay.
These are functional demonstrations, not comparative performance measurements.
Additional setup experiments may appear in the portals; the table identifies the
selected runs rather than claiming an exhaustive success rate.

The actual Automation preview workflow is published and its native run status is
captured alongside target state. Real product screenshots are under `docs/media/`;
diagrams remain explicitly illustrative. No classic Logic App is substituted.
The portal's editor can remain in Draft mode while monitoring a published HTTP-triggered
run; native run IDs link the screenshots to recorded service evidence.
The page also includes a 15.1-second recorded browser walkthrough of the completed
DTS recovery history: genuine low-resolution Chrome filmstrip frames with original
timing, not a recording of the worker crash. The raw trace is not published.

## The six steps

Interpret the request with AI; request two supplier offers in parallel; ask AI for
a Python adapter and **actually execute it in an ACA Sandbox**; calculate in integer
cents; pause for approval above 8%; revalidate and reserve in a synthetic ERP.

`demo.py` contains shared tools and fixtures, **not an orchestrator**.
`dts.py` owns the independent Python orchestration. `automation.workflow.json` owns
the independent visual workflow. `server.py` is a tiny authenticated tools API.
Both use the same model, prompts, contracts and isolated per-run synthetic data.

AI proposes; deterministic code enforces the boundary. Activities are at least once.
The target deduplicates `run:reserve` in one SQLite transaction. Approval is bound to
the exact proposal hash. Recorded quotes are not reservations or fresh availability.

## Run a short demo session

Python 3.13, Azure CLI, and an operator already authorized for the demo subscription
are required. The selected subscription is explicit in the scripts; no shared Azure
CLI default is changed.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install --index-url https://packagefeedproxy.microsoft.io/pypi/simple/ -r requirements.txt
# If needed: az login --use-device-code
.\.venv\Scripts\python manage.py start
.\.venv\Scripts\python manage.py run happy
.\.venv\Scripts\python manage.py run approval
.\.venv\Scripts\python manage.py status <run-id>
.\.venv\Scripts\python manage.py approve <run-id>
.\.venv\Scripts\python manage.py capture <run-id>
.\.venv\Scripts\python manage.py stop
```

`python exercise.py` runs the real retry, approval/crash/restart and stale-stock cases.
It is a live cloud exercise and incurs usage. `python -m unittest -q test_demo`
checks boundary, approval, deduplication and stale-stock behavior locally without Azure.

The operator needs **Durable Task Data Contributor** on the demo task hub,
**Container Apps SandboxGroup Data Owner** on the sandbox group, and model inference
permission on the existing Foundry account. Provisioning also requires resource
creation access. `python manage.py provision` deploys `infra.bicep`; grant data roles
explicitly at the narrow resource scope before running.
Publishing the website uses the Static Web Apps deployment token. Keep it private.
This subscription enforces private Storage networking, so the teaching page uses
purpose-built Static Web Apps rather than exempting or weakening that policy.

The host uses **expiring Entra delegation** for a short demonstration, not a
service-principal secret or permanent cloud login. `manage.py start` obtains tokens
from the local Azure CLI, places them in the host Sandbox with mode `0600`, and saves
only host location and a random tools key under ignored `.local/`.
Never commit that directory, tokens, an Automation trigger URL, or private logs.
Generated-code sandboxes receive no credentials and deny HTTP egress.

Processes exit after 25 minutes. The Sandbox also has an idle-suspend policy, but
outbound gRPC is not an on-demand wake mechanism. **Always run `manage.py stop`.**
This freezes compute; disk storage can remain billable. Starting a new session
creates new synthetic state. Capture evidence before stopping.

### Automation preview

The actual preview resource type is `Microsoft.Logic/automationProjects`, API
`2026-04-01-preview`, not `Microsoft.Logic/workflows`.
The portal calls its top level an Environment; the ARM resource retains the
`automationProjects` name.

With the dedicated environment/app created and the tools host healthy, run:

```powershell
.\.venv\Scripts\python manage.py deploy-automation
.\.venv\Scripts\python manage.py run happy --engine automation
```

The command saves the draft, publishes the independent definition and parameters,
validates the deployed workflow, verifies its source, and saves the trigger privately.
It uses the actual Automation data plane at `auto.swedencentral.logic.azure.com`,
API `2026-04-01-preview`, with an ordinary Azure CLI delegated token for
`api://de712aed-bfe7-4949-9833-aacfebd5fd5b/.default`. The audience and request shapes
were identified in the publicly served portal client, not from browser tokens.
This preview API contract may change.

For code-view editing, `automation.workflow.json` includes the native
`definition` / `kind: Stateful` wrapper. Template import instead expects an
AutoTemplate manifest; this file is not that manifest.
The observed runtime rejects `SecureString` parameters and did not evaluate an
`appsetting()` reference in the parameters file. This short-lived lab stores its
random tools key in the authenticated app's private String parameter, never in the
repository or public HTML. App owners can read it; this is not a production secret-store
pattern. Do not capture the parameters panel. HTTP inputs are marked secure so the
key is not displayed in execution inputs. Stopping the temporary host ends its use.
The loop polls the same proposal-bound approval
record every five seconds, up to 20 minutes; DTS uses a durable external event instead.

To override the privately saved trigger, set `AUTOMATION_TRIGGER_URL`.
The workflow returns 202 and continues asynchronously. `manage.py approve` writes
the approval record; for DTS it also raises the external event. `manage.py capture`
includes the real Automation run status without publishing signed input/output URLs.

## Resources, costs and cleanup

Runtime region: **Sweden Central**; Static Web Apps Free: **West Europe**.
Dedicated resource group: **`rg-workflow-rescue-demo`**.
Authorized total budget: **USD 300**. This is not an enforced spending cap.

| Resource | Billing/lifecycle |
|---|---|
| `rescue-nvxesfbeo32du`, task hub `rescue` | DTS **Consumption**; no dedicated capacity; dispatched-action billing |
| Sandbox group `rescue` | Max 3 sandboxes; 1 vCPU / 2 GiB; the observed Python host has a 20 GiB disk; generated-code sandboxes deleted after execution |
| Host Sandbox | API + worker explicitly stopped after evidence capture; one stopped 20 GiB disk retained for inspection |
| Static Web App `rescue-learning-nvxesfbeo32du` | Free plan, public read-only HTML; no paid web compute |
| Automation `rescue-learning` / `rescue-app` | Actual preview resources provisioned; retail environment management $0.0546/hour, active core execution $0.000104/second |
| Existing `tomaskubica-foundry-resource` | Shared existing model `foundry-showcase-guardrail` (gpt-5.4-mini); only demo inference usage is attributable here |

**Planning allowance, not a measured bill:** reserve $25 for this small batch of runs
and $10/month for retained sandbox storage, with no compute deliberately left running.
The retained Automation environment's recurring charge is additional, as detailed below.
Automation retail rates were retrieved for Sweden Central, not inferred from classic
Logic Apps. Two environment-hours plus 20 active execution minutes illustrate $0.234
before AI, sandbox, connector and retention charges; this is a planning example,
not measured usage. Do not retain an unused paid preview environment indefinitely.
Verify Cost Management after usage
has posted. The $300 authorization must not be interpreted as permission for
unbounded recurring spend.

**Current retention decision:** the user explicitly chose to retain the Automation
environment/app/workflow for inspection and reuse. Its environment-management meter
continues at about **$1.31/day, or $39.31 per 30 days**, even when the temporary tools
host is stopped. This is separate from execution, AI and storage charges.
To resume: `python manage.py start`, then `python manage.py deploy-automation`,
then the desired `run ... --engine automation`. Deployment refreshes its private
tools address/key; a newly started host has a fresh synthetic dataset.
The cleanup command below ends retained-resource charges when no longer needed.

The public Retail Prices API queried on 8 December 2026 lists Sandbox hot storage at
**$0.12/GiB-month** and cold storage at **$0.023/GiB-month** in Sweden Central.
A retained 20 GiB disk is therefore $2.40/month hot or $0.46/month cold before other
meters, tax or discounts. The API also returns Standard ACA CPU/RAM meters; this lab
does not assume those establish every Sandbox compute charge. Actual billed cost
can lag and is not reported as zero.
Two 8 December 2026 month-to-date Cost Management queries scoped to this resource
group returned no posted rows. It is not a measured zero-dollar bill.

```powershell
# Stop compute, retain history and site:
.\.venv\Scripts\python manage.py stop

# Delete only this demo's Azure resources, including the public learning site:
az group delete --name rg-workflow-rescue-demo --subscription 673af34d-6b28-41dc-bc7b-f507418045e6 --yes --no-wait
```

The existing Foundry account is outside the demo group and is **not** deleted.
Deleting the host also deletes its local synthetic ERP database; repository evidence
is the durable teaching record. No stock, customer, supplier or production ERP is touched.

## Edit the learning page

Four chapters, seven cards. The canonical `html-docs` runtime provides theme/accent
controls, accessible tabs/reveals and independent print appearance. Text remains
available offline with JavaScript disabled. The recovery slider changes only a
local explanatory diagram, not live infrastructure.
The publish command requires Azure Static Web Apps CLI 2.1.0 from your approved npm
registry. Only the single exported HTML file is uploaded.

```powershell
node docs\assets\sync-head.js --check docs\index.html
node docs\assets\bundle.js docs\index.html
node docs\assets\validate.js docs\index.html
node docs\assets\validate.js docs\index.standalone.html

# Publish only the offline file (as the default index), not private session data:
New-Item -ItemType Directory -Force .local\site | Out-Null
Copy-Item docs\index.standalone.html .local\site\index.html
$env:SWA_CLI_DEPLOYMENT_TOKEN = az staticwebapp secrets list --name rescue-learning-nvxesfbeo32du --resource-group rg-workflow-rescue-demo --subscription 673af34d-6b28-41dc-bc7b-f507418045e6 --query properties.apiKey -o tsv
try {
  swa deploy .local\site --env production --no-use-keychain
} finally {
  Remove-Item Env:\SWA_CLI_DEPLOYMENT_TOKEN
}
```

The bundled runtime is MIT-licensed; see `docs/LICENSE`. The notice travels in the
standalone HTML. Public documentation links and the evidence manifest are embedded
in the final card. No internal M365 material or generated product screenshots are used.
