# Ghost Data Audit

**A deletion-audit pipeline that traces customer data across systems and proposes evidence-backed remediation.** Built for HackerRank Orchestrate, October 2026, by Siddhant Thakur with Claude Code.

A deleted account can leave copies in databases, exports, logs or backups. A synchronization job or restore can bring data back. This challenge asked participants to audit fictional deletion requests against evidence from multiple systems and determine what still needs attention.

The pipeline generates findings, ordered remediation actions and verification checks. It **does not execute deletions** or operate on live systems. This is a hackathon solution, not a production privacy-compliance tool.

## At a glance

- Reconstructs current and historical identifiers and links evidence across SQL snapshots, JSON, logs, text, images and PDFs.
- Uses an LLM for request intent and visual transcription; deterministic Python code applies evidence, timing and policy rules and assembles the result.
- Produced an output row for each of 518 challenge requests. A local validator found two cases that did not meet the output contract.
- On 32 public samples, the project evaluator reported **95.7% step F1**, **100% status accuracy**, and **56.3% exact-sequence accuracy**. These samples informed development and tuning, so these are not independent test results.

## How it works

```mermaid
flowchart LR
    A["Requests and evidence"] --> B["Parse and index evidence"]
    A --> C["LLM: request intent and visual transcription"]
    C --> B
    B --> D["Resolve identities and link resources"]
    D --> E["Reconstruct state at audit time"]
    E --> F["Apply deletion and retention policies"]
    F --> G["Findings → remediation → verification"]
    G --> H["CSV output"]
```

For example, a profile may be absent from the primary database but present in a replica, or an active restore may recreate it. The pipeline checks the evidence available at the audit cutoff, identifies the relevant records and flows, applies the supplied policy, and proposes steps in the required order. Findings refer to source evidence; proposed actions describe future work.

## Engineering decisions

- **Keep decisions traceable.** The model classifies intent and transcribes screenshots or PDFs; code decides resource state, policy treatment, status and step order. Model responses are schema-validated.
- **Match identifiers carefully.** Historical identifiers and exact links matter when records contain near-miss names or emails. The system records how resources were linked.
- **Treat time and replicas explicitly.** Evidence captured after the audit cutoff is excluded; a cleaner primary does not hide a less-treated replica.
- **Measure discarded ideas.** A nearest-in-time account matcher reduced sample step F1 from 0.9106 to 0.8822 and was reverted. An optional LLM investigator abstained in all 97 cases it reached and remains off by default.

## Evaluation and limits

| Measure | Local result | Scope |
|---|---:|---|
| Status accuracy | 32/32 (100%) | Public samples used in development |
| Step precision / recall | 179/181 (98.9%) / 179/193 (92.8%) | Same 32 samples |
| Step F1 | 95.7% | Same 32 samples |
| Exact status and ordered steps | 18/32 (56.3%) | Same 32 samples |
| Full request output | 518 rows; 2 contract violations | Unlabelled challenge requests, not an accuracy measurement |

The account matching window was tuned using sample answers; scores are therefore optimistic. Two full-set cases were marked complete without the required verification steps because the pipeline could not link a resource. Reviewed cached visual transcriptions supported the recorded run; fresh model reads can differ. The project does not establish real-world accuracy, legal compliance or production readiness. Details and experiments are in [the evaluation report](code/evaluation/evaluation_report.md).

## Code map

| Path | Purpose |
|---|---|
| `code/main.py`, `code/pipeline.py` | CLI and orchestration |
| `code/evidence/`, `code/identity.py`, `code/linking.py` | Parsing, indexing, identity resolution and evidence linking |
| `code/state.py`, `code/policy.py`, `code/planner.py` | State reconstruction, rules and ordered plans |
| `code/intent.py`, `code/llm.py`, `code/investigator.py` | Model integration and optional investigator |
| `code/evaluation/`, `code/tests/` | Evaluation code, recorded reports and tests |

## Running and reproduction

The dataset belongs to the challenge and is not bundled here. Obtain `dataset/` from the [official HackerRank starter repository](https://github.com/interviewstreet/hackerrank-orchestrate-october26) and place it beside `code/`. The original evaluated run also used reviewed model-response caches, which are not distributed here. Fresh model reads can differ and require an Anthropic API key and may incur charges; consequently the recorded result is not exactly reproducible from this checkout alone.

Create an environment with Python 3.13 and install the dependencies:

```bash
python -m venv .venv
# Activate .venv: Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r code/requirements.txt
python -m pytest code/tests -q
```

The standalone tests run without the dataset; dataset-dependent tests are skipped when it is absent. With the dataset installed, `python code/main.py --no-llm` runs the rules-only configuration and writes `output.csv`. This mode treats every request as a deletion and skips visual extraction; it does **not** reproduce the reported score. The full model-assisted pipeline needs `ANTHROPIC_API_KEY` in the environment. The original full run wrote 518 rows but exited with a validation error for the two cases described above.

## Project status

This is a competition prototype built with Claude Code. The challenge dataset and problem were supplied by HackerRank; the dataset is available from its [starter repository](https://github.com/interviewstreet/hackerrank-orchestrate-october26). Model caches, generated outputs and session logs are excluded. Evaluation reports describe the original submission and can reference artifacts not included here.
