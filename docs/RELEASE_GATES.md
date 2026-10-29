# RC1 release gates

As of 2026-10-28; baseline HEAD `25d1b031e45238ebd5297d0273ac4ac907765809`
with preserved uncommitted work. This is a current-state matrix, not release approval.

| Blocker | Severity / reachability | Remediation | Verification required | Residual risk | Release impact |
| --- | --- | --- | --- | --- | --- |
| RUSTSEC-2023-0071, rsa 0.9.10 | Advisory medium; optional SQLx MySQL lock entry, final release compiler closure excludes it | No documented patched version or safe compatible removal found; no suppression | Fresh audit failed on one finding; 200 release package IDs exclude RSA/MySQL; Rust/process regressions passed | Feature changes could activate it; scanner remains red | Unresolved full-lock release-policy gate |
| Generation-groundedness | High evidence gap; no previously installed generation model | Inventory caches; use existing model or propose bounded local download; finish harness independently | Real repeated embedding→pgvector→generation→citation/support/abstention trials | Small dataset and judge fallibility; retrieval is not grounding | Complete RAG quality gate open |
| Distribution licensing | Medium release gate; Apache metadata aligned, third-party redistribution review incomplete | Inspect exact license files/artifacts, Rust notices, model/dataset provenance; ask only exact owner decisions | Clean wheel/sdist/provider install, notices hashes and inventory | Metadata inventory is not rights-holder/legal authorization | External publication conditional on unresolved decisions |
| Security contact and privacy/retention policy | Owner decision; affects public reporting/artifact handling | Owner provides private reporting channel and approves retention/privacy scope | Documentation matches real local trust boundaries and storage behavior | Local unencrypted artifacts may contain sensitive content | Public release gate open; no invented contact/policy |
| Current regression/installation/browser evidence | Local technical verification gate | Fresh supported profiles, actual disposable stack and concrete fixes completed | Python 1045 plus two separately run gated cases; Rust 228 plus 16 process cases; frontend 248; optimized stack, installs/replay and optional OTLP passed | Windows memory-bounded build profile; unavailable live generation | Feasible local gate verified; see exact counts/attempts in RC1 report |
| Coordinator Host/DNS-rebinding boundary | Medium; untrusted browser authority reached loopback API before RC1 | Reject nonlocal/duplicate/malformed authorities before handlers | Red/green boundary tests; fresh live Host rejection HTTP 400 | Trusted local processes remain inside the boundary | Fixed; fresh full-stack compatibility passed |
| Cross-site body-free cancellation | Medium; browser POST mutation reachable when workflow UUID known | Reject present nonlocal/opaque/duplicate Origin on unsafe methods | Negative tests and live HTTP 403 with workflow/steps unchanged | Missing Origin remains supported for trusted nonbrowser clients; no M7 credential bypass demonstrated | Fixed; fresh M7/Studio browser run passed |

Hosted CI, paid API calls, cloud deployment and publication are excluded from this
initiative. Live Bedrock remains unapproved. No automatic model download is authorized.
