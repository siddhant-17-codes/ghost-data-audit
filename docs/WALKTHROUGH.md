# Understanding the deletion audit

This guide follows the submitted prototype. The examples below are illustrative: they explain the rules and are not measured competition cases. For a runnable planner example see [`examples/planner_demo.py`](../examples/planner_demo.py).

## The problem: a clean dashboard can be wrong

An account service reports that a user was deleted. A replica might still contain the profile; a search index may hold an older email; and a synchronization or restore could recreate a record. Some audit records may need to remain. The task is to inspect supplied evidence at a particular `audit_at` time and decide whether the required treatment was completed across systems.

The outcome is a **plan**, not an operation on real services. The prototype reads challenge files and writes a CSV. It does not connect to production databases, carry out deletions, or guarantee legal compliance.

```mermaid
flowchart LR
  A["Deletion requested"] --> B["Primary says deleted"]
  B --> C{"Copies or<br/>recreation paths?"}
  C -->|"Index or replica remains"| D["INCOMPLETE"]
  C -->|"Required states supported"| E["COMPLETE"]
  D --> F["Findings → action plan → checks"]
  E --> G["Evidence-backed checks"]
  H["Not a deletion request"] --> I["NOT_APPLICABLE"]
```

The diagram describes the intended contract. The implementation can lack evidence, so its result should not be interpreted as proof that an actual system is compliant. In particular, unknown states do not necessarily produce a violation and two recorded cases have incomplete verification.

## Follow a request through the code

1. **Read and classify.** `main.py` loads request rows. The intent gate in `intent.py` classifies request text; a non-deletion becomes `NOT_APPLICABLE` with no steps. If the gate fails, it defaults to treating the request as a deletion for auditing. `--no-llm` applies that fallback to every request.
2. **Build observations.** `evidence/` parses structured and textual files into an observation schema. Images and PDFs go through a model transcription, which is then parsed into observations. The submitted results depended on manually reviewed cached transcriptions.
3. **Resolve identity.** `identity.py` uses the identity snapshot and audit history to find relevant identifiers, including historical emails. `linking.py` associates observations with resources using identifier and other grounded links. Account candidate pruning is an additional heuristic, tuned on sample data.
4. **Determine state at the cutoff.** `state.py` filters observations by time, compares copies and seeks evidence of absence when appropriate. A workflow result is a claim rather than proof by itself. A less-treated replica can outweigh a clean primary.
5. **Apply policy and build a plan.** `policy.py` maps record types and supplied rules to the required action. `planner.py` creates findings, remediation and verification, then sorts them according to the challenge contract. Retention matters: deleting everything would be wrong.
6. **Write and check.** `output.py` writes ordered CSV rows; `contract.py` checks the step format. A plan is a recommendation, not confirmation that remediation happened.

```mermaid
flowchart TD
  R["Request text and email"] --> I{"Intent gate"}
  I -->|"Not deletion"| N["NOT_APPLICABLE · no steps"]
  I -->|"Deletion or fallback"| ID["Resolve current and historical identifiers"]
  E["SQL · JSON · logs · text"] --> P["Parse observations"]
  V["Images · PDFs"] --> L["LLM transcription"] --> P
  P --> IX["Evidence index"]
  ID --> LINK["Link resources"]
  IX --> LINK
  LINK --> ST["State at audit_at · compare copies"]
  ST --> PO["Policy rules"]
  PO --> PL["Findings → remediation → verification"]
  PL --> O["Status and ordered CSV steps"]
```

## Worked example: a plan you can run

The following fictional states are already resolved. They are inputs to the planner; the demo does **not** run intent classification, identity resolution or evidence parsing.

| Resource | Observed state | Policy / implication |
|---|---|---|
| Account | Absent | Verify it remains absent |
| Search entry | Present | Delete it and verify absence |
| Data flow | Active | Disable it before deleting the search entry |
| Security audit record | Present | Retain it and verify it remains present |

Run `python examples/planner_demo.py`. The actual planner returns `INCOMPLETE` and eight steps: two findings, two remediation steps and four verification steps. Each finding cites illustrative evidence; future remediation and verification steps have empty citations. The operation sort puts disabling the flow before deleting the search entry. The demo uses the same [`plan_case`](../code/planner.py) and [`Policy`](../code/policy.py) as the project, with synthetic inputs.

## Where the model ends and code begins

| Responsibility | LLM | Code |
|---|---|---|
| Understand the request | Classifies intent | Validates the response and handles failure |
| Read visual evidence | Transcribes screenshots and PDFs | Parses and validates the resulting observations |
| Link records, determine state and policy | Not delegated to the default model path | Builds links, selects states, applies rules and orders steps |
| Resolve difficult candidate ambiguity | Optional investigator was tested | Off by default: it abstained on all 97 cases reached |

A model transcription can still miss information, and a validated schema cannot guarantee that content is correct. The recorded fresh vision run missed an identifier; the submitted run used reviewed cached transcriptions. Deterministic downstream code therefore makes decisions repeatable only for the same inputs and model outputs, not automatically correct.

## How to read the result numbers

The evaluator compares a predicted step to a gold step using phase, system, resource, operation, state and evidence. **Precision** asks what fraction of predicted steps matched; **recall** asks what fraction of expected steps were found. F1 balances them. Exact sequence also requires the status and the entire ordered step list to match.

On 32 public samples the recorded run had 179 matched steps out of 181 predicted and 193 expected: F1 0.9573. Eighteen of 32 cases matched exactly. Development and one matching window were tuned on those samples, so they are not an independent evaluation. The 518 challenge requests have no published labels in this project; producing 518 rows measures coverage, not accuracy. Two rows violate the output contract because they are `COMPLETE` without the required verification steps.

## Starting points in code

- [`main.py`](../code/main.py): command line, flags and dataset inputs.
- [`pipeline.py`](../code/pipeline.py): the path through identity, linking, state and planning.
- [`evidence/schema.py`](../code/evidence/schema.py): the shared observation model.
- [`state.py`](../code/state.py): timing, replicas and absence evidence.
- [`policy.py`](../code/policy.py), [`planner.py`](../code/planner.py): policy and step assembly.
- [`tests/test_core.py`](../code/tests/test_core.py): synthetic examples for identity, state and planning.
- [`evaluation_report.md`](../code/evaluation/evaluation_report.md): recorded experiments, sample metrics and known limitations.
