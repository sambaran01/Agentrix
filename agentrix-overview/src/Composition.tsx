import { AbsoluteFill, Composition, interpolate, Sequence, useCurrentFrame, useVideoConfig } from "remotion";

const scenes = [
  ["INTRODUCING AGENTRIX", "Ship agents with evidence.", "A local-first platform for testing, simulating, and understanding AI agents.", "TEST  •  SIMULATE  •  OBSERVE"],
  ["WHAT IT DOES", "Find failure before users do.", "Run scenarios, inject faults, inspect traces, and compare outcomes against clear expectations.", "SCENARIOS  •  FAULTS  •  TRACES"],
  ["BEST AT", "Replay the hard moments.", "Record real behavior. Replay it offline. Catch regressions without guessing what changed.", "RECORD  •  REPLAY  •  REGRESS"],
  ["BUILT FOR RELIABILITY", "Workflows that recover.", "Durable execution tracks attempts, approvals, retries, and recovery across workers.", "DURABLE  •  BOUNDED  •  AUDITABLE"],
  ["UNDER THE HOOD", "A serious backend stack.", "Python SDK and agent workers. Rust control plane. PostgreSQL as source of truth. Redis Streams for coordination.", "PYTHON  •  RUST  •  POSTGRESQL  •  REDIS"],
  ["QUALITY, GROUNDED", "See why an answer holds up.", "BGE embeddings, pgvector retrieval, citations, and case-level evaluation make RAG behavior inspectable.", "BGE  •  PGVECTOR  •  EVALUATION"],
];

const Scene: React.FC<{ index: number }> = ({ index }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const s = scenes[index];
  const enter = interpolate(f, [0, 0.8 * fps], [0, 1], { extrapolateRight: "clamp" });
  const leave = interpolate(f, [8.8 * fps, 10 * fps], [1, 0], { extrapolateLeft: "clamp" });
  return <AbsoluteFill style={{ padding: "110px 120px", color: "#f2f6ff", fontFamily: "Arial, sans-serif", opacity: Math.min(enter, leave) }}>
    <div style={{ position: "absolute", right: -120, top: -180, width: 720, height: 720, borderRadius: "50%", border: "2px solid #64e6dc33", boxShadow: "0 0 170px #6798ff44", scale: 1 + f / 1600 }} />
    <div style={{ color: "#64e6dc", fontSize: 25, letterSpacing: 8, fontWeight: 700, marginBottom: 35 }}>{s[0]}</div>
    <div style={{ fontSize: 94, fontWeight: 800, letterSpacing: -5, lineHeight: 1.02, maxWidth: 1420, translate: `0 ${(1 - enter) * 40}px` }}>{s[1]}</div>
    <div style={{ fontSize: 39, lineHeight: 1.3, color: "#a9bbd4", maxWidth: 1160, marginTop: 48 }}>{s[2]}</div>
    <div style={{ marginTop: 65, color: "#64e6dc", fontSize: 24, letterSpacing: 3 }}>{s[3]}</div>
    <div style={{ position: "absolute", bottom: 70, left: 120, color: "#a9bbd4", fontSize: 25 }}>AGENTRIX // AI AGENT RELIABILITY</div>
    <div style={{ position: "absolute", bottom: 70, right: 120, color: "#a9bbd4", fontSize: 25 }}>{String(index + 1).padStart(2, "0")} / 06</div>
  </AbsoluteFill>;
};

const AgentrixVideo: React.FC = () => {
  const { fps } = useVideoConfig();
  return <AbsoluteFill style={{ background: "radial-gradient(circle at 75% 40%, #152f4c 0%, #08111d 62%)" }}>
    {scenes.map((_, i) => <Sequence key={i} from={i * 10 * fps} durationInFrames={10 * fps} premountFor={fps}><Scene index={i} /></Sequence>)}
  </AbsoluteFill>;
};

export const MyComposition: React.FC = () => <Composition id="AgentrixOverview" component={AgentrixVideo} durationInFrames={1800} fps={30} width={1920} height={1080} />;
