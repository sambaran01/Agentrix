# Release packaging and developer experience acceptance

**Date:** 2026-10-28  
**Repository revision:** `25d1b031e45238ebd5297d0273ac4ac907765809`  
**Working tree:** dirty before and during this audit; existing initiative work was preserved. No commit or push was made.

This report covers Python SDK packaging and clean installs, license metadata and
distribution contents, and the source-checkout simulation/record/replay
quickstart. It does not certify the full release gates. The current dependency
security state is in [release security findings](RELEASE_SECURITY_FINDINGS.md).

## Result

- Python wheel and source distribution built successfully from the locked
  workspace. Both install in clean Python 3.12 environments, report version
  `0.1.0`, expose the `agentrix` console script, and pass `uv pip check`.
- The core wheel, the safe optional extras profile, and the standalone Bedrock
  extra all resolved and installed. Chroma was absent from the safe extras
  environment. No AWS request, live model call, or model download was made.
- The installed wheel ran the documented safe and unsafe refund scenarios. The
  unsafe recording replayed all 3 interactions without recommitting its two
  historical effects, and regression reported `MATCH`.
- The repository and package metadata use Apache-2.0. The root license text is
  present in the Python wheel and sdist and in each Rust crate package list.
  No copyright owner was invented; the standard Apache appendix template
  placeholders remain unchanged.
- The frontend package metadata is marked `private` and `Apache-2.0`. npm
  installation was performed by the root frontend acceptance task. The Vite
  production build copied the generated production dependency notice to
  `web/dist/THIRD_PARTY_NOTICES.txt`; its SHA-256 matches the source file.

These checks establish local packaging behavior only. They do not establish
hosted CI, registry publication, or overall release readiness. The Rust RSA
lockfile advisory remains unresolved; see the linked security findings.

## Python package build and install

Environment: Windows, Python **3.12.10**, uv **0.13.5**. All build outputs,
virtual environments, and the populated package cache were isolated under
`target/release-*`.

| Check | Evidence |
| --- | --- |
| Locked dependency resolution | `uv lock --check --cache-dir target/release-uv-cache` passed with 100 resolved packages. |
| Wheel and sdist | `uv build --all-packages --out-dir target/release-packaging --cache-dir target/release-uv-cache` built `agentrix-0.1.0-py3-none-any.whl` and `agentrix-0.1.0.tar.gz`. |
| Clean core wheel install | Fresh `target/release-envs/core`; 15 packages installed, `uv pip check` passed, `agentrix --help` passed, import path was inside the environment, and metadata reported `0.1.0` / `Apache-2.0`. |
| Clean all-safe-extras install | Fresh `target/release-envs/all-safe`; 88 packages installed and `uv pip check` passed. This included `rag`, `qdrant`, `pgvector`, and `bedrock`; `chromadb` was not installed. |
| Standalone Bedrock extra | Fresh `target/release-envs/bedrock`; 22 packages installed, `uv pip check` passed, `boto3` and Agentrix imported, and CLI help was available. No AWS call was made. |
| Clean sdist install | Fresh `target/release-envs/sdist`; the sdist built and installed, 15 packages passed `uv pip check`, import/version/license metadata matched the wheel, and CLI help passed. |
| Frontend production package | Root acceptance ran `npm ci` (278 packages), typecheck, lint, 248 tests across 30 files, and the production build. `npm audit --omit=dev` reported 0 vulnerabilities. Vite copied the public third-party notice to `dist/` byte-for-byte. |

Wheel metadata contains `License-Expression: Apache-2.0` and the `agentrix`
console entry point. The wheel includes
`agentrix-0.1.0.dist-info/licenses/LICENSE`; the source archive includes
`agentrix-0.1.0/LICENSE`. The SHA-256 hash of each packaged license is
`1eb85fc97224598dad1852b5d6483bbcf0aa8608790dcc657a5a2a761ae9c8c6`, matching
the repository root `LICENSE` and the SDK-local copy.

### Reproduction commands

Run from the repository root. The optional profile below intentionally omits
Chroma; `agentrix[chroma]` is no longer available.

```powershell
uv lock --check --cache-dir target/release-uv-cache
uv build --all-packages --out-dir target/release-packaging --cache-dir target/release-uv-cache

uv venv target/release-envs/core --python 3.12 --cache-dir target/release-uv-cache
uv pip install --cache-dir target/release-uv-cache --python target/release-envs/core/Scripts/python.exe target/release-packaging/agentrix-0.1.0-py3-none-any.whl
uv pip check --cache-dir target/release-uv-cache --python target/release-envs/core/Scripts/python.exe
target/release-envs/core/Scripts/agentrix.exe --help

uv venv target/release-envs/all-safe --python 3.12 --cache-dir target/release-uv-cache
uv pip install --cache-dir target/release-uv-cache --python target/release-envs/all-safe/Scripts/python.exe "target/release-packaging/agentrix-0.1.0-py3-none-any.whl[durable,worker,otel,langchain,langgraph,openai,gemini,anthropic,openrouter,ollama,bedrock,qdrant,pgvector,rag,studio]"
uv pip check --cache-dir target/release-uv-cache --python target/release-envs/all-safe/Scripts/python.exe

uv venv target/release-envs/bedrock --python 3.12 --cache-dir target/release-uv-cache
uv pip install --cache-dir target/release-uv-cache --python target/release-envs/bedrock/Scripts/python.exe "target/release-packaging/agentrix-0.1.0-py3-none-any.whl[bedrock]"
uv pip check --cache-dir target/release-uv-cache --python target/release-envs/bedrock/Scripts/python.exe

uv venv target/release-envs/sdist --python 3.12 --cache-dir target/release-uv-cache
uv pip install --cache-dir target/release-uv-cache --python target/release-envs/sdist/Scripts/python.exe target/release-packaging/agentrix-0.1.0.tar.gz
uv pip check --cache-dir target/release-uv-cache --python target/release-envs/sdist/Scripts/python.exe
```

## Installed CLI simulation, recording, and replay

The wheel intentionally does not include repository scenario YAML files. The
README says to run those examples from a source checkout. For this audit, the
unsafe and safe refund YAML files were copied into
`target/release-smoke/scenarios/examples/`, then the installed wheel was invoked
from that isolated directory.

- `agentrix validate scenarios/examples/refund-safe.yaml` succeeded.
- The safe simulation exited `0`, passed both assertions, and committed one
  refund effect.
- The unsafe simulation exited `1`, failed the one-effect bound, and recorded
  two committed effects. `agentrix report` read the persisted run evidence.
- `agentrix replay <recording-id>` returned `REPLAYED`, consumed **3/3**
  interactions, and reported the two effects as historical; replay committed no
  new effects.
- `agentrix regress <recording-id>` returned `MATCH` for managed interactions
  and agent output. Assertions and final state were `UNAVAILABLE`, as expected
  for this replay contract.

On this Windows sandbox, the scenario command needed local asyncio self-pipe
access. The command was run with local execution approval in its isolated target
directory; it made no network calls.

## License and distribution audit

- The root `LICENSE` states Apache License 2.0 and contains the standard
  appendix template. Its `[yyyy] [name of copyright owner]` placeholders are
  template text, not ownership attribution; they were not filled in.
- `packages/python-sdk/pyproject.toml` declares `license = "Apache-2.0"` and
  packages a byte-identical `LICENSE` file. The wheel and sdist contents were
  inspected directly.
- The Cargo workspace declares `license = "Apache-2.0"`; each crate inherits
  it and contains a byte-identical `LICENSE`. `cargo metadata --locked
  --no-deps` reports the SPDX expression for all four crates, and
  `cargo package --list --locked --allow-dirty -p <crate>` lists `LICENSE` for
  `agentrix-core`, `agentrix-coordinator`, `agentrix-protocol`, and
  `agentrix-worker`.
- `web/package.json` declares `"private": true` and `"license": "Apache-2.0"`.
  The locked frontend production dependency tree is inventoried below. The
  generated notice is under `web/public/THIRD_PARTY_NOTICES.txt`; Vite should
  copy it to the build root. The verified `web/dist/THIRD_PARTY_NOTICES.txt`
  hash is `8f99c9ef7fd128b6edc63250ea283014245642293c3e33cc086e8015bef21445`,
  identical to the public source file.
- The wheel and sdist do not vendor third-party dependency source. Dependencies
  are separately installed distributions and carry their own metadata/notices;
  this audit did not inventory every transitive dependency license. No root
  `NOTICE`, `COPYING`, or third-party notice file was found.
- Cargo package listing emits a non-license warning that description,
  documentation, homepage, and repository metadata are absent. The workspace
  crates were not published, and crates.io publication readiness was not
  assessed.

### Third-party dependency license inventory

The ignored inventory at
`target/release-packaging/third-party-license-inventory.json` records each
installed Python distribution in the safe-extras environment, each locked npm
production package and its exact license-file hashes, and each package in the
active Rust normal/build dependency tree for the Windows target.

| Ecosystem/profile | Packages | Missing license metadata | Missing license text files | Copyleft indicators |
| --- | ---: | ---: | ---: | --- |
| Python safe extras wheel environment | 88 | 0 | 0 | `psycopg` and `psycopg-binary` declare `LGPL-3.0-only` |
| npm locked production tree | 51 | 0 | 0 | None flagged from declared fields |
| Rust active normal/build dependency tree | 200 | 0 | Not collected from registry crates | None flagged from Cargo expressions |

For Python, 35 of 88 distributions use legacy `License` or classifier fields
instead of `License-Expression`; their license metadata and installed license
files were present, but the fields are not normalized. The two LGPL-3.0-only
packages come from the optional pgvector profile; their license text files are
in their installed distribution metadata. The Agentrix wheel does not vendor
those dependency files. Get legal review before bundling or redistributing a
combined environment; this inventory does not decide compatibility or
obligations.

The npm production lock tree contains 51 packages with declared metadata across
MIT, ISC, BSD-3-Clause, and MIT AND ISC. The packages supplied 32 distinct
license texts. `victory-vendor` has no root license file; its installed package
contains 13 vendored D3 license files, all included in the generated notice.
No production package lacked a license text in its package tree. The
reproducible generator validates installed versions against the lock, checks
license metadata, and fails if it cannot find license text:

```powershell
python scripts/generate_web_third_party_notices.py
```

The notice lists all package names, versions, and declared licenses, then
includes the exact package-provided license texts grouped by SHA-256. It does
not add copyright notices or paraphrase license terms. Vite serves it as
`/THIRD_PARTY_NOTICES.txt` in the production output.

The Rust tree has 200 active normal/build packages and 24 distinct license
expressions. Cargo metadata reported a license for every package. This audit
did not collect third-party registry license texts into a compiled Rust binary
distribution. If binaries are distributed, include applicable notices from
the active dependency tree and review their terms before release.

No copyright owner, contributor ownership, or broader legal intent was
asserted. If a named rights-holder notice is required for external publication,
the authorized rights holder must provide it.

## Documentation findings and remaining checks

The README now identifies Apache-2.0, explains that scenario examples require
a source checkout, points to this acceptance evidence, and removes the obsolete
`agentrix[chroma]` quickstart. The `rag` aggregate now documents Qdrant and
pgvector. A dated status note was added to
[multi-provider acceptance](MULTI_PROVIDER_ACCEPTANCE.md); its historical
2026-10-27 results remain labeled as historical. The known Rust RSA lockfile
advisory remains a release-security blocker even though it is in the inactive
optional SQLx MySQL path.

Not run in this packaging subtask: hosted CI, Rust workspace build/tests, full
repository Python suite, live Bedrock/provider calls, and registry
publication. These are tracked by the broader release-hardening acceptance
work; local package success does not replace those gates.
