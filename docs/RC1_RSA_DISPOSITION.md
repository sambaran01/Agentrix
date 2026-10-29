# RC1 RSA advisory disposition

Assessed: 2026-10-28. Baseline HEAD:
`25d1b031e45238ebd5297d0273ac4ac907765809`, with the existing dirty working tree.
This is an additional assessment; [the earlier security report](RELEASE_SECURITY_FINDINGS.md)
retains its historical evidence. No manifest, dependency lock, cryptographic
implementation, advisory ignore list, or product contract was changed by this
workstream.

**Disposition: unresolved lockfile vulnerability; absent from the assessed
release binaries.** The full Rust dependency audit is still red. Local testing
can continue, but this report does not grant stable-v1 release-security approval.

## Advisory and available fixes

[RUSTSEC-2023-0071](https://rustsec.org/advisories/RUSTSEC-2023-0071.html), alias
CVE-2023-49092, concerns timing leakage from RSA private-key operations and
possible key recovery. RustSec rates it CVSS 3.1 **5.9 / medium**. Its current
machine-readable record has empty patched and unaffected version lists. Thus
there is no RustSec-documented patched release to select. The online advisory
was last modified 2026-09-14; its note explicitly identifies 0.9.10 and
0.10.0-rc.18 as affected. A fresh crates.io query found newer prerelease
0.10.0-rc.19, published 2026-10-06; its existence does not establish a fix.
The advisory's empty patched list still applies.

The checked lock contains `rsa 0.9.10`, checksum
`b8573f03f5883dcaebdfcf4725caa1ecb9c15b2ef50c43a07b816e06799bb12d`, through:

```text
agentrix-coordinator -> sqlx 0.8.6 -> sqlx-mysql 0.8.6 -> rsa 0.9.10
                         optional MySQL driver, disabled in Agentrix
```

SQLx's local registry manifest marks `sqlx-mysql` optional, and that driver's
manifest depends on `rsa = "0.9"`. Agentrix sets `default-features = false`
and enables only chrono, JSON, macros, migrations, PostgreSQL, Tokio/Rustls,
and UUID features. The coordinator uses PostgreSQL; the Rust worker does not
depend on SQLx.

## Fresh verification and binary inclusion

Online `cargo audit --db target/rc1-rsa/advisory-db --json` exited **1**:

- 316 lockfile dependencies; **one vulnerability**, `rsa 0.9.10` /
  RUSTSEC-2023-0071; no informational warnings and no ignored advisories.
- 1,380 advisories; database revision
  `99670cfc0bc574433034b75876a4b791ccaa2efb`, updated
  `2026-10-27T11:02:42+01:00`.
- Raw result: `target/rc1-rsa/cargo-audit.json`. Initial sandbox attempts could
  not lock the user advisory directory or fetch the database; the successful
  online retry used the task-owned directory and supersedes those attempts.

Both inverse `cargo tree` queries for `rsa` and `sqlx-mysql` exited **0** with
`nothing to print`, using the default workspace profile and also
`--workspace --target all --all-features`. The latter includes every
Agentrix-defined optional feature, including telemetry and test support. It
does not enable every possible upstream SQLx feature. Forward normal/build
trees for coordinator and worker were also captured. No active dependency
path to either crate was found in these profiles.

`cargo build --locked --workspace --release --message-format=json` exited **0**
in 33.33 seconds, including a package-cache wait, on Windows x86-64 with
Cargo/rustc 1.99.0. Cargo emitted 349 `compiler-artifact` events representing
200 unique package IDs, with neither `rsa` nor `sqlx-mysql`. The SQLx package
IDs were sqlx, sqlx-core, sqlx-postgres, sqlx-macros and sqlx-macros-core, all
0.8.6. The final `build-finished` event reported success.

This compiler-produced inventory, combined with the active dependency trees,
establishes that the RSA crate is not included through the assessed Rust
package build/link closure. This is stronger than searching executable
strings, which was not used as proof. It is not a claim that no other
dependency implements RSA or that the binaries are free of vulnerabilities.
`cargo metadata` includes optional lock-resolution nodes and is deliberately
not used to infer compilation from mere package presence.

The assessed default-feature executable identities were:

| Binary | Bytes | SHA-256 |
| --- | ---: | --- |
| `agentrix-coordinator.exe` | 12,184,576 | `9D8B4805DBB833A70833837325561B6734D63E1CC93188F34E47DC7F158A1544` |
| `agentrix-worker.exe` | 7,017,984 | `529D42D257C6F6CCF75CC2DA6E5825CFAB20149B79D595081E3F02493E2FABA0` |

These identify the build at this workstream's checkpoint, **before the parallel
coordinator Host/Origin hardening change**. They must not be presented as the
final RC1 artifact identities. The consolidated RC1 report must record the
post-change release build and its new hashes; dependency changes require a
new closure check as well. Raw messages and the derived summary are preserved
in `target/rc1-rsa/release-build.jsonl` and `release-build-summary.json`.

`cargo fmt --all -- --check` and
`cargo clippy --locked --workspace --all-targets -- -D warnings` both exited
**0** at this checkpoint. Clippy reported filesystem hard-link fallback
warnings, without code lint failures. Workspace tests and real process tests
are serialized with the other RC1 workstreams; their current results belong
in the consolidated report, not in a claim based on earlier acceptance runs.
Rust 1.85 was not executed; this work does not verify the declared minimum
supported toolchain.

## Removal and replacement assessment

1. **Compatible patch:** crates.io's newest SQLx 0.8 release remains 0.8.6;
   its latest stable overall is 0.9.0. No compatible SQLx patch or
   RustSec-documented patched RSA release was found.
2. **Remove an unused optional feature:** MySQL is already disabled. A fresh
   isolated SQLx-only manifest with the exact PostgreSQL feature set,
   resolver 3 and Rust 1.85 regenerated its lock successfully offline and
   still included `sqlx-mysql` and `rsa`. Evidence is under
   `target/rc1-rsa/resolution-probe/`; no application lock regeneration or
   manual lock pruning was performed. The repository lock SHA-256 remained
   `E24B91B1930A34404260723363823C7F9E6AC28C82E81518D0415553F411896F`.
3. **Upgrade the driver layer:** official SQLx 0.9.0 manifests require
   Rust 1.94.0, above Agentrix's declared 1.85, and still declare optional
   RSA 0.10.0-rc.18 in their MySQL dependency chain. They introduce a
   `mysql-rsa` switch, but optional dependencies still enter lock resolution.
   This is a compatibility migration without a documented patched RSA
   implementation, not an evidenced RC1 security fix.
4. **Replace SQLx or its facade:** direct driver/macro integration, vendoring,
   or a different database library would change the supported database layer
   and its API/migration dependency boundary. None is a drop-in verified fix
   for this release. Rewriting durability-critical storage solely to turn an
   inactive lock audit green is not justified. No cryptographic workaround,
   fake package, suppression, or risky substitution was introduced.

Primary upstream evidence:
[SQLx 0.9.0 workspace manifest](https://github.com/launchbadge/sqlx/blob/v0.9.0/Cargo.toml),
[SQLx 0.9.0 MySQL manifest](https://github.com/launchbadge/sqlx/blob/v0.9.0/sqlx-mysql/Cargo.toml),
[RSA release metadata](https://crates.io/api/v1/crates/rsa),
[SQLx release metadata](https://crates.io/api/v1/crates/sqlx).
The two registry responses are preserved as `target/rc1-rsa/*-registry.json`.

## Release-blocker matrix row and reassessment triggers

| Blocker | Severity | Reachability | Remediation | Verification | Residual risk | Release impact |
| --- | --- | --- | --- | --- | --- | --- |
| RUSTSEC-2023-0071 / locked `rsa 0.9.10` | Upstream medium, CVSS 5.9; unresolved dependency-security gate | Optional SQLx MySQL lock chain only; absent from default and all Agentrix feature trees, and from the assessed release compiler-artifact closure | Await documented patched/removal-compatible upstream release; keep MySQL unsupported; no ignore | Fresh online Cargo audit exit 1, exactly one finding; inverse trees empty; release build exit 0 with neither package in 200 package IDs; fmt/Clippy exit 0 | Source/lock scanners remain red; custom SQLx feature activation or a changed dependency graph invalidates the absence result | Local RC1 testing is feasible; no clean Rust-audit or stable-v1 security approval claim; owner must explicitly decide whether a disclosed inactive advisory is acceptable for any public RC distribution |

Reassess before any distribution, on a new RSA/SQLx release, or by
**2026-11-28**, whichever comes first. Enabling `sqlx/mysql`, adding a direct
`sqlx-mysql`/`rsa` dependency, changing SQLx defaults, adding a Cargo feature
that forwards MySQL, changing targets/dependencies, or introducing RSA
private-key operations requires a fresh audit, feature-closure analysis and
release artifact inventory. A downstream custom feature build is outside
this assessment. Even if future MySQL code uses only public-key operations,
that does not establish safety for every path of an advisory-affected crate.

## Reproduction

Run from the repository root; do not overlap Cargo compilation and Windows
process tests using the same executable paths:

```powershell
cargo audit --db target/rc1-rsa/advisory-db --json
cargo tree --locked --workspace --target all -i rsa
cargo tree --locked --workspace --target all -i sqlx-mysql
cargo tree --locked --workspace --target all --all-features -i rsa
cargo tree --locked --workspace --target all --all-features -i sqlx-mysql
cargo tree --locked -p agentrix-coordinator --edges normal,build
cargo tree --locked -p agentrix-worker --edges normal,build
cargo build --locked --workspace --release --message-format=json
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
```

The audit's expected current exit is 1. Retain the JSON output rather than
converting this advisory into a passing audit. Package IDs in a successful
Cargo `compiler-artifact` stream, including cached (`fresh`) artifacts, must
be inspected alongside the release features and executable hashes.
