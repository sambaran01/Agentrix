# RC1 licensing and packaging audit

**Date:** 2026-10-28  
**Repository revision:** `25d1b031e45238ebd5297d0273ac4ac907765809`  
**Worktree:** pre-existing dirty changes were preserved. This report adds no changes to package manifests, lockfiles, license files, or frontend sources. Build artifacts and generated inventories are under ignored `target/rc1packagebuild/`.

This is a packaging and provenance audit, not legal advice or authorization to publish. It does not establish copyright ownership, license compatibility, or stable-release approval.

## Findings

| Area | Current evidence | Disposition |
| --- | --- | --- |
| Agentrix license text | Root `LICENSE`, Python SDK `LICENSE`, and all four crate `LICENSE` copies have SHA-256 `1eb85fc97224598dad1852b5d6483bbcf0aa8608790dcc657a5a2a761ae9c8c6`. The standard Apache appendix still contains `Copyright [yyyy] [name of copyright owner]`. | Text is aligned; owner and year remain intentionally unspecified pending authorization. |
| Python metadata and artifacts | Python package metadata says Apache-2.0 and `license-files = ["LICENSE"]`. Fresh wheel and sdist both contain the byte-identical root license. Wheel metadata declares `License-Expression: Apache-2.0` and the `agentrix` CLI entry point. | Fresh build and clean core/sdist installation passed. |
| Rust crate metadata and package lists | Workspace declares Apache-2.0; all four crate packages inherit it. `cargo package --list --locked --allow-dirty -p <crate>` lists `LICENSE` for each crate. Cargo warns that description, documentation, homepage, and repository fields are absent. | Metadata and source package contents are aligned. Crates.io publication readiness is not assessed. |
| Frontend metadata and notices | `web/package.json` declares `private: true` and Apache-2.0. An isolated run of the existing generator validated 51 locked production packages against installed versions and license metadata, found exact license text for all, and produced 32 distinct text groups. Generated output SHA-256 `8f99c9ef7fd128b6edc63250ea283014245642293c3e33cc086e8015bef21445` matches `web/public/THIRD_PARTY_NOTICES.txt` byte-for-byte. Existing `web/dist/THIRD_PARTY_NOTICES.txt`, when present, has the same hash. | Notice generator and public notice are aligned with the currently installed production tree. npm reinstall, CI checks, and frontend build were not run in this workstream. |
| Rust binary dependency notices | Current `Cargo.lock` metadata and `cargo tree --locked --workspace -e normal,build` resolve 196 registry packages for the default Windows normal/build dependency graph. All have Cargo license expressions; exact cached registry license/notice texts were found recursively and copied into an isolated candidate bundle (346 text files, 24 distinct expressions). | A candidate inventory is in `target/rc1packagebuild/rust-binary-notices/`. No Rust binary was compiled, so this is not evidence that a shipped binary embeds or installs the notices. Review the candidate before binary distribution. |
| Model provenance | The semantic RAG report pins Qdrant's `bge-small-en-v1.5-onnx-Q` repository revision `aa8f8b060edb00e03bfdd08813a2949946c8ba55`, model file `model_optimized.onnx`, and its SHA-256. The local snapshot contains no license file. The official [Qdrant model page](https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q) and [BAAI source model page](https://huggingface.co/BAAI/bge-small-en-v1.5) report MIT. | MIT is the reported model license, based on current upstream metadata; Agentrix does not vendor this model in the Python distributions. If distributing the model, bundle its exact license text and provenance with the pinned artifact. |
| Evaluation dataset provenance | `scenarios/rag/semantic-retrieval-v1.json` is a small hand-authored support-policy fixture in the repository. It has no source URLs, dataset license field, or rights-holder attribution. | Its origins and permission to redistribute under the project license are not established by repository evidence. Obtain the owner’s provenance and license decision. |

### Copyright and license owner decisions

Before an external source or binary release, the authorized rights holder must:

1. Confirm authority to publish the Agentrix source under the existing Apache-2.0 license. Supply a project-specific copyright holder/year notice if the rights holder requires or desires one; otherwise confirm that no additional project notice is intended. The standard Apache appendix is an example, not the project's copyright notice, and its example placeholders should not be filled with an invented identity. Align exact package copies only if the authorized license/notice decision changes them.
2. Confirm the source and redistribution rights for the semantic evaluation dataset, including whether it is wholly original synthetic material or derived from another source. Provide attribution and the applicable license if it is derived.
3. Decide whether release artifacts will bundle the BGE model. If so, include the exact model license text for the pinned revision and record the repository, revision, model hash, and license source beside the bundled model.
4. Review the Rust third-party notice candidate and the optional Python dependency license obligations for the intended distribution form. The optional `pgvector` profile includes `psycopg` and `psycopg-binary` metadata declaring `LGPL-3.0-only`; this audit does not determine compatibility or combined-environment redistribution obligations.

No owner identity, contributor ownership, or legal approval was inferred or added.

## Fresh packaging verification

All new files are isolated under `target/rc1packagebuild/`; the existing `target/release-*` evidence and the main virtual environment were not modified.

| Check | Result |
| --- | --- |
| `uv lock --check --cache-dir target/release-uv-cache` | Passed; 100 packages resolved. |
| `uv build --all-packages --out-dir target/rc1packagebuild/dist --cache-dir target/release-uv-cache` | Passed; built `agentrix-0.1.0-py3-none-any.whl` and `agentrix-0.1.0.tar.gz`. |
| Fresh core wheel environment `target/rc1packagebuild/envs/core` | Offline install passed from the existing uv cache; `uv pip check` passed (15 packages), installed `agentrix --help` passed, import resolved inside the isolated environment. |
| Fresh sdist environment `target/rc1packagebuild/envs/sdist` | Offline install passed; `uv pip check` passed (15 packages), installed CLI help passed. |
| Fresh Bedrock provider environment `target/rc1packagebuild/envs/provider-clean` | Offline `agentrix[bedrock]` install passed; `uv pip check` passed (22 packages), installed CLI help passed. No AWS request was made. |
| Installed wheel scenario/replay smoke | `refund-unsafe.yaml` validated and ran from the installed core wheel; it intentionally failed its one-effect assertion after recording two committed effects. Recording was complete. Strict replay consumed 3/3 interactions and recommitted no effects; regression returned `MATCH` for interactions and agent output. Assertions/final state were unavailable during replay as documented. |
| Wheel/sdist license contents | Both artifacts contain a license whose SHA-256 matches the six repository copies above. Wheel metadata contains Apache-2.0 and the expected CLI entry point. |

The first online install attempt could not resolve `pypi.org` because network DNS was unavailable. The same clean installs then succeeded offline from the pre-existing uv cache. This is an environment limitation, not a claim that the packages were downloaded afresh.

Exact reproduction commands:

```powershell
uv lock --check --cache-dir target/release-uv-cache
uv build --all-packages --out-dir target/rc1packagebuild/dist --cache-dir target/release-uv-cache

uv venv target/rc1packagebuild/envs/core --python 3.12 --cache-dir target/release-uv-cache
uv pip install --offline --cache-dir target/release-uv-cache --python target/rc1packagebuild/envs/core/Scripts/python.exe target/rc1packagebuild/dist/agentrix-0.1.0-py3-none-any.whl
uv pip check --offline --cache-dir target/release-uv-cache --python target/rc1packagebuild/envs/core/Scripts/python.exe
target/rc1packagebuild/envs/core/Scripts/agentrix.exe --help

uv venv target/rc1packagebuild/envs/provider-clean --python 3.12 --cache-dir target/release-uv-cache
uv pip install --offline --cache-dir target/release-uv-cache --python target/rc1packagebuild/envs/provider-clean/Scripts/python.exe 'target/rc1packagebuild/dist/agentrix-0.1.0-py3-none-any.whl[bedrock]'
uv pip check --offline --cache-dir target/release-uv-cache --python target/rc1packagebuild/envs/provider-clean/Scripts/python.exe

uv venv target/rc1packagebuild/envs/sdist --python 3.12 --cache-dir target/release-uv-cache
uv pip install --offline --cache-dir target/release-uv-cache --python target/rc1packagebuild/envs/sdist/Scripts/python.exe target/rc1packagebuild/dist/agentrix-0.1.0.tar.gz
uv pip check --offline --cache-dir target/release-uv-cache --python target/rc1packagebuild/envs/sdist/Scripts/python.exe
```

For the installed-wheel replay smoke, use the `target/rc1packagebuild/smoke/` working directory, copy in `scenarios/examples/refund-unsafe.yaml`, then run:

```powershell
$cli = (Resolve-Path ..\envs\core\Scripts\agentrix.exe).Path
& $cli test scenarios/examples/refund-unsafe.yaml --record
$recordingId = '<printed-recording-id>'
& $cli replay $recordingId
& $cli regress $recordingId
```

## Dependency and MSRV notes

`cargo metadata --locked --format-version 1 --all-features` reports 316 locked package records; 234 declare `rust_version`. Matching the 196 active normal/build registry package name/version pairs from the notice inventory against that metadata yields 145 with declared `rust_version`, all at or below 1.85, and 51 without one. The repository workspace declares `rust-version = "1.85"`; the installed toolchain is Rust/Cargo 1.99.0. No 1.85 toolchain was installed or used, and no Rust compile occurred in this packaging workstream, so actual compiler compatibility with the declared MSRV remains unverified. Metadata alone cannot prove a crate builds on 1.85.

Not run in this workstream: Rust compilation/tests, npm reinstall or frontend checks, hosted CI, publication, full dependency-license legal review, and any network-backed model/provider operation. The separate historical packaging acceptance report inventories 88 Python packages, 51 npm production packages, and 200 Rust packages under its prior graph definition; the current isolated runtime binary-notice graph intentionally excludes test-only targets and has 196 registry packages.
