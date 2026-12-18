# SmartCI architecture

**Design status** — Proposed system for GitHub Actions. No production deployment or performance results are assumed.

SmartCI selects, orders and distributes tests across parallel runners for each pull request (PR). Its primary objective is to surface critical regressions early while preserving required checks and controlling compute cost. A regression is a change that breaks previously working behavior.

**Scope** — From a PR update through the final CI check and offline learning. GitHub Actions supplies the execution environment. Repository owners control merge rules. Application deployment and infrastructure provisioning are outside this design.

## 1. System overview

The architecture has three parts. Planning determines which checks are required and how much parallel capacity to request. Runtime scheduling decides what each available worker should run next. Offline training improves the predictors and the reinforcement learning policy using human feedback (RLHF).

```mermaid
flowchart TD
    PR["PR opened or updated"] --> P["GitHub Actions planning job"]
    P --> API["FastAPI planning endpoint"]
    API --> F["Extract PR and test features"]
    CFG["Repository policy and test inventory"] --> S["Safety and dependency analysis"]
    F --> S
    F --> M["Predict regression risk, duration and resources"]
    H[("CI history")] --> M
    S --> D["RLHF policy proposes a plan"]
    M --> D
    D --> V{"Required checks and limits satisfied?"}
    V -->|Yes| A["Approved execution plan"]
    V -->|No| B["Expand or use full suite"]
    B --> A
    A --> G["GitHub Actions worker matrix"]
    A --> Q["Priority scheduler"]
    G --> W["Parallel test workers"]
    Q -->|Assign eligible groups| W
    W -->|Live test results| C["Runtime failure controller"]
    C -->|Update priorities or halt dispatch| Q
    C -->|Critical failure| X["Fail PR check and request cancellation"]
    C -->|Work complete| Z["Verify results and publish final check"]
    C --> H
    H --> L["Offline prediction and RLHF training"]
    U["Developer choices and overrides"] --> L
    L -.->|Updated predictors| M
    L -.->|Updated policy| D
```

The diagram uses **workers that request work from a priority queue** to illustrate adaptive scheduling. This is a proposed implementation choice. A fixed matrix can run predefined groups in parallel, but the order of its rows cannot guarantee which test starts next. A simpler staged alternative appears in section 9.

## 2. Responsibilities and boundaries

| Component | Inputs | Responsibility and output |
|---|---|---|
| GitHub integration | Repository, PR, commit and workflow attempt | Start planning, launch workers and display the PR check |
| Feature extractor | Diff, dependency information, PR stage and history as of the commit | Build the context available at decision time |
| Safety engine | Trusted policy, test inventory and changed modules | Identify mandatory and affected tests, permitted runner pools and fallback conditions |
| Predictors | PR context, test history and runner profiles | Estimate regression likelihood, duration, memory demand and uncertainty |
| RLHF policy | Eligible tests, predictions, budget and current execution state | Propose optional tests, runner mix and the next test groups |
| Scheduler | Validated plan, dependencies, pending work and available workers | Assign compatible groups, update priority and stop dispatch when required |
| Runtime controller | Test events and trusted failure rules | Classify outcomes, preserve evidence and decide whether to continue or stop |
| Result aggregator | Required checks, actual results and coverage measurements | Publish an auditable decision for the tested commit |
| Offline training | Historical outcomes and developer preferences | Train and evaluate model versions independently of live CI |

The learned policy can optimize only within repository-defined limits. It cannot waive mandatory checks, downgrade a critical failure or authorize a merge.

## 3. Planning and execution

1. The planning job identifies the repository, base and head commits, workflow run and attempt. It sends the PR context to `POST /api/v1/plan`.
2. The backend maps changed code to the tests that exercise it. For example, a change to authentication can affect checkout through payment authorization. Traverse reverse dependencies and supplement them with observed test coverage.
3. The safety engine combines always-required tests, affected checks required by policy and release-specific requirements. Unknown dependencies or uncertain predictions trigger broader testing.
4. Predictors estimate which tests could reveal regressions and how long they may take on each eligible runner type. Track infrastructure failures and flaky results separately.
5. The policy proposes optional tests and a worker pool. Validate the plan against required checks, dependencies, runner compatibility and resource limits. If even the fallback cannot run, report the run as incomplete.
6. GitHub Actions starts worker jobs from the approved matrix. Each worker prepares the same tested revision and requests an eligible group when it becomes available.
7. Workers emit test results during execution. The controller updates the run state immediately. The scheduler can revise pending assignments after each result.
8. On completion, reconcile required tests, measured coverage and the highest recorded severity before publishing the PR check.

**Scheduling limits.** GitHub controls when a matching runner becomes available. The matrix defines the requested worker types and concurrency cap. In this design, the scheduler can redistribute pending work among active compatible workers. A new runner type requires another job. Changing a queue entry cannot resize a running machine.

### Two-runner example

A PR changes report downloads. The planner prioritizes access control and starts the related integration tests in parallel. Times are illustrative.

| Elapsed | Worker A | Worker B | Controller decision |
|---|---|---|---|
| 0 s | Starts authorization tests | Starts report integration tests | Dispatch both groups |
| 18 s | Still running | Filename assertion fails | Record low-impact issue and continue |
| 42 s | Still running | Cross-account isolation assertion fails | Record critical failure, halt dispatch and fail the PR check |
| After 42 s | Cancellation requested | Stops further tests | Retain evidence and reconcile unfinished work |

The integration test exposed the critical issue first. SmartCI presents that failure at the top of the PR summary even though the filename issue arrived earlier. Priority influences start order. Parallel execution cannot guarantee discovery order.

## 4. Risk and failure handling

**Before execution**, prioritize mandatory critical checks and satisfy prerequisites. Within a priority tier, compare estimated regression probability, impact, duration and runner availability. A useful baseline is estimated failure probability multiplied by impact and divided by expected runtime. Use numeric impact weights only when the team has defined a meaningful scale.

**During execution**, use the failed assertion and its evidence to determine the response. A timeout while setting up an authorization test leaves the required check unresolved. It does not establish that unauthorized access occurred.

| Observed outcome | Example | Execution action | Merge decision |
|---|---|---|---|
| P0 critical | Another user's report is returned | Persist evidence, stop dispatch, request cancellation | Block |
| P1 high | Financial totals are incorrect | Report immediately and run related diagnostics | Block |
| P2 medium | A required export cannot complete | Continue independent tests | Apply repository policy |
| P3 low | Filename differs from expected format | Record and continue | Warn only if policy permits |
| Infrastructure error | Worker loses connectivity | Retry within limits or reassign | Block until required results are available |
| Unclassified failure | Unknown failed assertion | Preserve details and surface for review | Keep required check unresolved |

These are example classifications. Each repository defines business impact and which assertions trigger a stop.

```mermaid
sequenceDiagram
    participant W as Worker
    participant C as SmartCI controller
    participant DB as Run store
    participant GH as GitHub
    W->>C: Report failed assertion
    C->>DB: Validate event and record outcome
    alt Critical failure
        C->>DB: Mark blocked and halt new assignments
        C->>GH: Publish failed SmartCI check with evidence
        C->>GH: Request cancellation of this test run
        GH-->>W: Deliver cancellation signal
        C->>DB: Reconcile unfinished work
    else Noncritical failure
        C->>DB: Preserve issue and update pending priorities
        W->>C: Request next group
        C-->>W: Assign eligible work
    end
```

Cancellation is asynchronous. Scope it to the affected test workflow attempt and keep the failed check independent of the cancelled jobs. A later success or cancellation event must never overwrite a recorded critical failure. Cancelled and unstarted tests have unknown outcomes.

## 5. Proposed API contract

These routes describe the integration boundary. They are illustrative and have not been deployed.

| Method and route | Caller | Purpose |
|---|---|---|
| `POST /api/v1/plan` | Planning job | Create or retrieve the plan for this revision and attempt |
| `POST /api/v1/claims` | Worker | Request a compatible test group or receive wait, stop or complete |
| `POST /api/v1/events` | Test adapter | Report a test result immediately, including assertion identity |
| `POST /api/v1/results` | Worker | Submit final group counts, coverage, timings and evidence references |
| `POST /api/v1/feedback` | GitHub integration | Capture proposed and chosen plans, context and stated reasons |

### Example plan response

```json
{
  "plan_id": "plan-142-1",
  "run_id": 128342,
  "run_attempt": 1,
  "policy_version": "repo-7",
  "model_version": "policy-3",
  "max_parallel": 2,
  "matrix": {
    "include": [
      {"worker": "A", "runner": "ubuntu-latest"},
      {"worker": "B", "runner": "ubuntu-latest"}
    ]
  },
  "required_groups": ["authorization", "report-integration"],
  "optional_groups": ["report-layout"],
  "reasons": ["Report access logic changed", "Authorization is mandatory"]
}
```

### Example live event

```json
{
  "event_id": "evt-142-1-B-17",
  "plan_id": "plan-142-1",
  "run_attempt": 1,
  "worker": "B",
  "group": "report-integration",
  "test_id": "test_report_access",
  "assertion_id": "cross_account_isolation",
  "outcome": "failed",
  "elapsed_ms": 42000
}
```

The controller resolves severity from the trusted policy associated with the plan. The worker supplies evidence. The server resolves the affected repository and workflow from its own run record.

## 6. Data and learning

| Record | Information to retain |
|---|---|
| Repository policy | Versioned test identifiers, critical assertions, dependencies, coverage rules and runner limits |
| Run | Repository, PR, tested commit, workflow ID, attempt and lifecycle state |
| Plan | Features available at planning time, eligible and selected groups, reasons, model versions and requested capacity |
| Assignment | Group, worker, attempt, queue delay, start and finish times |
| Test event | Unique event ID, assertion, outcome, classification, duration and evidence reference |
| Feedback | Proposed plan, chosen alternative, context, reason and confidence in the inferred preference |
| Regression | Confirmed defect, affected revision, discovery date and evidence that a test could detect it |

### Offline RLHF loop

```mermaid
flowchart TD
    A["Completed runs and full-suite audits"] --> B["Test outcomes and durations"]
    B --> C["Train regression and runtime predictors"]
    D["Overrides and explicit comparisons"] --> E["Filter ambiguous preferences"]
    E --> F["Train reward model"]
    F --> G["Optimize scheduling policy"]
    A --> G
    C --> H["Evaluate on later PRs"]
    G --> H
    H --> I{"Meets safety and performance criteria?"}
    I -->|Yes| J["Promote version for future runs"]
    I -->|No| K["Retain previous version"]
```

- **State** includes the PR context, eligible and completed tests, failures observed so far, remaining budget and available workers.
- **Actions** include selecting optional groups, requesting initial runner capacity and assigning the next eligible group to a free worker.
- **Human feedback** includes reasoned overrides and explicit comparisons between feasible plans. A rerun may indicate flakiness. Silence gives weak evidence of approval.
- **Reward model** estimates which feasible plan the team prefers in a given context. Reinforcement learning uses this signal to optimize sequential decisions.
- **Technical outcomes** measure correctness, latency and resource use independently. Link delayed bugs only when evidence supports attribution.

Early cancellation hides later outcomes. Train on observed results and use complete audit runs to evaluate missed failures. Keep the original chronological order of PRs in training and evaluation.

## 7. Suggested production improvements

The following measures are recommendations for production rollout. Their implementation and validation remain open.

| Failure mode | Proposed control | Verification |
|---|---|---|
| Planning API unavailable | Keep a trusted conventional CI fallback in the workflow | Disable the API and verify required tests still run |
| Concurrent claims or a lost worker | Use atomic claims, expiring leases and attempt IDs | Race two workers and reject a stale completion |
| Duplicate or delayed events | Deduplicate by event ID and preserve terminal failures | Replay a P0 event followed by an older success |
| Cancellation races | Stop dispatch atomically, persist the failure and retry failed notifications | Interrupt the controller during cancellation and recover |
| Wrong revision or repository | Bind identity and permissions to repository, commit, run and attempt | Reject results from a superseded attempt |
| Missing required results | Reconcile actual results against the trusted inventory | Cancel a mandatory job and verify merge stays blocked |
| Untrusted plan data | Allow only approved suite IDs and runner labels, isolate PR execution and protect policy configuration | Reject unauthorized commands, labels and policy changes |
| Poor model update | Version models, compare in shadow mode and retain rollback | Restore a previous version and reproduce its plan |

Start with one repository and a full-suite baseline. Run the model in shadow mode, then enable ordering and worker allocation. Allow optional test omission only after the team sets acceptance thresholds and validates missed-regression risk.

## 8. Evaluation and research question

**Does learning developer preferences improve the time to detect critical failures and compute efficiency over a severity-aware rule-based scheduler under the same safety constraints?**

Compare full-suite parallel CI, deterministic severity-based scheduling, predictive scheduling, fixed-reward RL and RLHF. Keep the same runner capacity, mandatory checks and cancellation rules. Compare fixed-reward RL with RLHF using the same state, actions and training budget to isolate preference learning.

| Measure | Definition |
|---|---|
| Time to first critical failure | From PR trigger to the first verified critical result, including queue and setup time |
| Critical PR recall | Fraction of known critical-fault PRs detected, using full-suite audits as the reference |
| Validation latency | Median and 95th percentile time to the final PR decision |
| Compute cost | Sum of measured billable usage across runner types, including setup and retries |
| Cancellation latency | Time from critical detection until the last affected job stops |
| Preference agreement | Fraction of held-out developer comparisons ranked correctly |
| Safety violations | Count of successful checks with missing mandatory evidence |

Report missed critical failures separately so a scheduler cannot appear faster by missing difficult cases. Historical replay can compare ordering where complete outcomes exist. Measure queue delays, runner speedups and cancellation overhead in live trials. This design makes no claim of proven novelty or measured improvement.

## 9. Alternatives for later evaluation

| Alternative | When to consider it |
|---|---|
| Staged GitHub Actions jobs | Priority tiers are sufficient and waiting between stages is acceptable |
| Supervised preference ranking | Developers can compare plans and most decisions occur once per PR |
| Contextual bandit | Each PR presents a small set of safe plans with limited effects on future decisions |
| Constrained scheduling optimizer | Durations, dependencies, capacity and costs dominate the problem |

RLHF remains the primary design. Its strongest justification is the ability to revise pending assignments as failures, worker availability and developer preferences change.
