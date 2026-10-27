# Multi-provider CI, packaging, and dependency audit

Date: 2026-10-27. Scope: the existing dirty multi-provider worktree; no commit,
push, deployment, credential-value inspection, or provider network calls.

## Changes

- CI now runs an import-isolation regression before optional extras are installed.
  The subprocess blocks provider, framework, HTTP, and vector SDK imports and
  constructs all five model adapters plus Gemini embeddings without those SDKs.
- The provider-extra profile checks actual SDK imports before running the four new
  offline provider/embedding suites. The existing broader Python suite remains.
- Clean core-wheel acceptance now checks the new exported adapters and absent
  Gemini/Anthropic SDKs. The existing extras-wheel smoke includes all new extras.
- Frontend CI now audits its lockfile after typecheck, lint, tests, and build.
- Rust CI retains formatting, Clippy, tests, build, PostgreSQL/Redis and Python
  interoperability acceptance. The lockfile audit follows acceptance and no
  longer suppresses RUSTSEC-2023-0071. Python's unsuppressed locked audit remains.
- The Python quality job does not install a Rust toolchain. All four existing CI
  jobs are retained. No provider credentials are introduced into CI.

## Executed evidence

| Check | Observed result |
| --- | --- |
| `.venv/Scripts/python.exe -m pytest -q tests/test_multi_provider_imports.py tests/test_langgraph_optional.py tests/test_gemini_provider.py tests/test_gemini_embeddings.py tests/test_anthropic_provider.py tests/test_openrouter_provider.py` | 68 passed, one Pydantic schema-field warning, 2.43 s |
| `.venv/Scripts/ruff.exe check tests/test_multi_provider_imports.py` | Passed |
| `.venv/Scripts/ruff.exe format --check tests/test_multi_provider_imports.py` | Passed |
| PyYAML parse of `.github/workflows/ci.yml` and expected four-job assertion | Passed; not a hosted Actions execution |
| `uv build --package agentrix --out-dir .agentrix/multi-provider-ci-audit/dist` | Built wheel and source distribution |
| Fresh core-wheel install; `uv pip check`; new adapter/embedding imports and construction; absent SDK assertions; installed `agentrix --help` | Passed, 15 installed packages |
| Fresh wheel install with `openai,gemini,anthropic,openrouter,ollama`; `uv pip check`; actual SDK imports and lazy adapter construction | Passed, 43 installed packages |
| `uv audit --locked` | Failed, exit 1: eight Chroma findings, four distinct IDs, 134 packages audited |
| `npm.cmd audit --package-lock-only --json` in `web` | Passed: zero vulnerabilities, 303 dependencies |
| `cargo audit --json` | Failed, exit 1: RUSTSEC-2023-0071 in locked `rsa` 0.9.10, no patched versions |
| `cargo tree --locked --offline --workspace --all-targets -i rsa` | No active dependency path printed |

The package smoke environments are isolated under
`.agentrix/multi-provider-ci-audit/{core,extras}`; shared project environments were
not synchronized or modified by this audit. Wheel dependencies were resolved
from declared package constraints as a consumer install, not the workspace lock.
The initial restricted audit attempts failed on network/cache access and were
rerun successfully with approved access. The initial sandboxed provider suite
hung; it was stopped and the equivalent unsandboxed offline suite passed.

## Security findings and remaining gates

**Release-security remains blocked.** Locked `chromadb==1.5.9` produces four
distinct advisory IDs: PYSEC-2026-311, PYSEC-2026-3813, PYSEC-2026-3814, and
PYSEC-2026-3815, each duplicated by the audit output. The tool reports no fixed
versions. Chroma is excluded from the tested CI extras profile, but still exists
in the lockfile. Optional packaging and reduced exposure do not remediate it.
The [OSV record for PYSEC-2026-311](https://osv.dev/vulnerability/PYSEC-2026-311)
confirms that 1.5.9 is affected by its code-injection advisory.

**The complete Rust lockfile audit also fails.**
[RUSTSEC-2023-0071](https://rustsec.org/advisories/RUSTSEC-2023-0071.html)
describes an RSA timing side channel and currently lists no patched version.
The active workspace dependency tree printed no RSA path, consistent with the
existing disabled optional SQLx MySQL explanation. This is evidence of reduced
current build exposure, not a clean lockfile audit or permission to suppress it.

No new provider-specific advisory was reported by the executed Python lockfile
audit. This is point-in-time advisory evidence, not proof of provider security.
No API secret value was inspected, and all inference tests were mocked/offline.

Full Rust/Python/frontend acceptance belongs to the integrating task. Hosted CI,
live provider behavior, and production readiness are not established here.
