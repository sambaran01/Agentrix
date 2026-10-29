# Release dependency security findings

Date: 2026-10-28. Baseline Git revision: `25d1b031e45238ebd5297d0273ac4ac907765809`.
This review used the existing dirty working tree without changing the M9 work.
No advisory was suppressed. These findings concern the Python and Rust dependency
locks; they do not certify application security or hosted CI.

## Python: Chroma removed from supported installation and execution

Before remediation, `uv audit --locked` resolved 140 packages and reported eight
records for `chromadb==1.5.9`, representing four distinct advisories. Each had
no fix version. PyPI still listed 1.5.9 as its latest release when checked:

| Advisory | Published issue | Relevant path |
| --- | --- | --- |
| [PYSEC-2026-311](https://osv.dev/vulnerability/PYSEC-2026-311) | Pre-authentication code injection | Chroma Python server collection creation with remote-code loading |
| [PYSEC-2026-3813](https://osv.dev/vulnerability/PYSEC-2026-3813) | Cross-tenant access by authenticated users | Chroma Python server collection authorization |
| [PYSEC-2026-3814](https://osv.dev/vulnerability/PYSEC-2026-3814) | Authenticated code injection | Chroma Python server collection update with remote-code loading |
| [PYSEC-2026-3815](https://osv.dev/vulnerability/PYSEC-2026-3815) | SimpleRBAC permission scope bypass | Chroma Python server authorization |

Agentrix's documented default Chroma path created an in-process ephemeral
collection and did not start the affected HTTP server. The optional package
could nevertheless be installed through `agentrix[chroma]` or `agentrix[rag]`,
and the adapter accepted a caller-supplied Chroma client. The server paths were
not exercised by the intended local fixture flow, but retaining the package
would keep known vulnerable code in the supported dependency profile. We did
not classify the findings as harmless or suppress them.

The `chroma` extra and Chroma dependency in the `rag` extra were removed.
`ChromaRetriever` remains importable for a clear migration error, but its
constructor and `from_documents` fail before importing or calling Chroma,
including when the caller supplies a collection or client. Existing callers
must migrate to `agentrix[qdrant]` or `agentrix[pgvector]`; the `rag` extra now
installs those two vector integrations. Existing Chroma collections need
application-specific export and reindexing with the replacement store. The
removed extra must not be described as a working compatibility alias.

After remediation, `uv lock --check` passed and a fresh online
`uv audit --locked` resolved 100 packages and reported **no known
vulnerabilities or adverse project statuses in 98 audited packages**. This is a
point-in-time known-advisory result for the lockfile, not evidence that manually
installed Chroma or unrelated environments are safe.

## Rust: RSA remains in the lockfile but is inactive

The refreshed online `cargo audit` loaded 1,380 RustSec advisories and failed
on [RUSTSEC-2023-0071](https://rustsec.org/advisories/RUSTSEC-2023-0071.html):
`rsa==0.9.10`, a timing side channel in private-key operations. RustSec lists
no patched release. `Cargo.lock` includes the crate through
`sqlx 0.8.6 -> sqlx-mysql 0.8.6 -> rsa 0.9.10`. Agentrix declares SQLx with
`default-features = false` and only PostgreSQL, Tokio/Rustls, migration, macro,
and data-type features. `cargo tree --locked --workspace --all-targets -i rsa`
and the same query for `sqlx-mysql` each printed `nothing to print`; neither
package is in an active workspace build path. Agentrix does not use MySQL or RSA
private-key operations.

This is an **unresolved lockfile advisory with no currently reachable Agentrix
code path**. Cargo retains optional SQLx driver dependencies in the lock even
when their features are disabled; `cargo update --workspace --offline` and
`cargo generate-lockfile --offline` did not remove them. SQLx 0.9 raises its
minimum supported Rust version to 1.94, beyond Agentrix's declared 1.85, and
its optional MySQL driver still refers to an RSA release candidate affected by
the advisory. A SQLx upgrade or database-layer rewrite solely to silence the
lockfile audit would create a larger compatibility change without a patched RSA
implementation. No Rust manifest or lockfile change was made. Reassess when a
compatible upstream dependency removes the vulnerable package; the full
lockfile audit remains red and must be reported as such.

## Reproduction and local checks

Run from the repository root:

```powershell
uv lock --check
uv audit --locked
uv run --no-sync pytest -q tests/test_vectordb_integrations.py tests/test_vector_profiles.py
cargo tree --locked --workspace --all-targets -i rsa
cargo tree --locked --workspace --all-targets -i sqlx-mysql
cargo audit
```

The initial focused vector run passed **14 passed, 1 skipped**. Independent
verification with the supported extras and a live disposable pgvector DSN then
passed **15 tests** without skips. The Python lockfile audit passed as described above.
The Rust lockfile audit failed on the RSA advisory. No advisory ignore list was
added. Broader regression and packaging evidence belongs in the consolidated
release acceptance report.
