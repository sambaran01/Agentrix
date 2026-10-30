# M10 Campaign C implementation plan

See [Campaign C plan](../../docs/M10_CAMPAIGN_C_PLAN.md) for methodology,
dataset design, budgets, threat model and acceptance thresholds.

## Ordered implementation

1. Audit existing provider, RAG, comparison, replay, M7 and Studio contracts;
   preserve the dirty working-tree changes present at task start.
2. Add the synthetic versioned 100+ case dataset and deterministic scoring;
   verify category counts, version/hash and development/acceptance split.
3. Extend RAG/retrieval evidence and groundedness checks without replacing the
   existing retrieval or comparison frameworks.
4. Enforce persistent Groq account/model budgets at the provider boundary,
   including daily/minute request and token controls, reservation/reconciliation,
   header cooldown, retry and cancellation behavior.
5. Add explicit batch approval, max-five pilot scheduling, per-case resume, and
   offline/replay/live execution separation.
6. Extend report and Studio evidence for case outcomes, budgets, quota events,
   retrieval, groundedness, adversarial outcomes and replay links.
7. Run all available offline Python, Rust and frontend checks; create an honest
   acceptance report with live work unrun pending approval.
8. Present one concrete first live batch proposal and stop for explicit user
   approval before the first Groq quality-evaluation request.

## Dependencies and safety

Dataset and scoring precede live scheduling; the limiter precedes all live
provider execution; APIs/UI consume the resulting contract. Use only synthetic
documents, synthetic canaries and reversible mock tools. Do not invoke Bedrock,
Ollama, paid inference, hosted CI, commits, pushes or deployment. Do not weaken
M7 execution authorization.
