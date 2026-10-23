# Glossary

| Term | Definition |
|---|---|
| Agent | Developer-provided callable/workflow that chooses actions, possibly with an LLM |
| Adapter | Integration layer exposing an agent to Agentrix with declared capabilities |
| Scenario | Versioned input, initial state, fault schedule, and assertions |
| Run | One isolated scenario execution |
| Workflow | Multi-step process, durable when managed by the M3 coordinator |
| Step | Logical unit of workflow work |
| Tool invocation | Agent's request to call a tool |
| Attempt | A dispatch try, possibly repeated for one logical action |
| Committed effect | Tool/provider-side accepted mutation; independent of caller response |
| Response | Value/error delivered to caller; may be absent after commit |
| Acknowledgment | Runtime's persisted recognition of a completed attempt |
| Idempotency key | Identifier enabling a cooperating provider to deduplicate effects |
| Checkpoint | Persisted state from which execution can resume |
| Lease | Time-bounded worker claim on a task |
| Fencing token | Monotonic claim token used to reject stale workers |
| Fault injection | Controlled introduction of timeouts, errors, or crashes |
| Timeout after commit | Effect occurred but caller received no success confirmation |
| Recorded replay | Re-execution using captured outputs, with no hidden live calls |
| Fresh execution | New model/tool calls; not deterministic by default |
| Evaluation | Assertion or scoring of a run |
| Regression | Newly degraded behavior relative to an explicit baseline |
| Approval checkpoint | Persisted state requiring authorized decision before sensitive action |
| Event | Versioned ordered record of meaningful execution occurrence |
| Trace | Correlated observability data; not necessarily authoritative state |
| Source of truth | Authoritative durable state (PostgreSQL in M3) |
| Control plane | Rust coordinator/API that owns durable workflow lifecycle and scheduling from M3 |
| Execution plane | Python SDK, agent integrations, and workers that execute agent steps |
| Coordination plane | Redis Streams delivery/wakeup hints beginning in M6; never authoritative |
| Worker protocol | Versioned HTTP/JSON boundary between the Rust coordinator and Python workers |
