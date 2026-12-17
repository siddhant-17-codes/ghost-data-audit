# Interview preparation: Ghost Data Audit

Use this guide to prepare your own explanation. Adjust statements about decisions and authorship to match what you personally did; the repository records Claude Code as a development tool. These are discussion prompts, not claims to memorize.

## A 60-second explanation

> I built a hackathon prototype that audits whether a reported customer deletion is reflected across the evidence provided. The interesting failure is that the primary account can be gone while a search entry, replica, backup or data flow can still expose or recreate the data. The pipeline resolves current and historical identifiers, links evidence, evaluates the state at a specific audit time, applies retention and deletion rules, and produces an ordered remediation and verification plan. It uses an LLM to interpret request intent and transcribe visual evidence; deterministic code handles linking, state and policy decisions. On 32 public samples used during development, the local evaluator reported 95.7% step F1 and 56.3% exact-sequence accuracy. It is a prototype with known gaps, including two output-contract violations on the unlabelled full set.

## Questions to practice

**What is the problem and who benefits?** A privacy or operations team needs to audit whether a deletion propagated across systems and whether data can return. This is a simulated challenge dataset, not a deployed system used by a customer.

**Is this an AI agent?** It is a hybrid audit pipeline. The submitted default uses model calls for intent and vision, and deterministic code for the main decisions. A bounded tool-using investigator exists but is disabled because it abstained in all 97 cases it reached. Do not imply a fully autonomous agent performs deletions.

**Why not have an LLM produce the entire answer?** Resource identifiers, citations, policy and step order must stay grounded. The design limits model roles and keeps the decision logic inspectable. This reduces reliance on free-form generation but does not remove extraction errors or prove correctness.

**Walk through a concrete case.** Use the synthetic [worked example](WALKTHROUGH.md#worked-example-a-plan-you-can-run): an absent account, present search entry, active flow and retained security log. Explain why the output is `INCOMPLETE`, why the flow is disabled before the record is deleted, and why the log stays.

**What was a wrong turn?** Nearest-in-time account matching caused incorrect links when jobs interleaved. Sample step F1 fell from 0.9106 to 0.8822, so that experiment was reverted. The replacement pruning rule improved the same samples, but a time window was tuned on them; its generalization remains unproven.

**Why F1 and exact sequence?** F1 measures matched steps while exact sequence is stricter: the status and every ordered step must match. The final recorded sample results were 95.7% and 56.3%, respectively. The difference shows that strong step overlap still leaves complete cases wrong.

**What would you improve for production?** Use independently labelled holdout cases, human review for uncertainty and missing evidence, evaluate visual extraction drift, enforce conservative handling of unknown states, and validate the applicable policy with domain experts. Add connectors and actual remediation only with a separate safety and authorization design.

**How was AI used during development?** The project was built with Claude Code. Explain honestly what the tool generated and what you personally specified, checked, changed or understood. Use the code and experiment reports to verify a detail before taking credit for it.

## Practice route

1. Explain the problem without mentioning an LLM.
2. Draw the input → evidence → identity → state → policy → plan flow.
3. Run the planner demo and explain each finding and action.
4. Explain a failed experiment and its measured result.
5. Volunteer two limitations: sample tuning and the two invalid full-set outputs are good examples.
6. Read [`WALKTHROUGH.md`](WALKTHROUGH.md), [`pipeline.py`](../code/pipeline.py), and [`evaluation_report.md`](../code/evaluation/evaluation_report.md) before expanding on a claim.
