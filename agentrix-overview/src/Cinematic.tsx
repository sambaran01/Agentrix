import React from "react";
import { AbsoluteFill, Audio, Composition, interpolate, Sequence, staticFile, useCurrentFrame, useVideoConfig } from "remotion";

const teal = "#19d3b6";
const ink = "#e6edf3";
const muted = "#89a0b4";
const violet = "#8b5cf6";
const danger = "#ef5a65";

const clamp = (f: number, a: number, b: number) => interpolate(f, [a, b], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });
const easeOut = (x: number) => 1 - Math.pow(1 - x, 3);

const World: React.FC<{ children: React.ReactNode; drift?: number }> = ({ children, drift = 1 }) => {
  const f = useCurrentFrame();
  return <AbsoluteFill style={{ background: "radial-gradient(ellipse at 51% 48%, #13253a 0%, #0a0f16 55%, #05080d 100%)", color: ink, fontFamily: "Inter, Segoe UI, Arial, sans-serif", overflow: "hidden" }}>
    <AbsoluteFill style={{ opacity: 0.11, backgroundImage: "linear-gradient(#57708a55 1px,transparent 1px),linear-gradient(90deg,#57708a55 1px,transparent 1px)", backgroundSize: "70px 70px", translate: `${-f * 0.12 * drift}px ${-f * 0.06 * drift}px` }} />
    <AbsoluteFill style={{ opacity: 0.1, backgroundImage: "repeating-linear-gradient(0deg,transparent 0px,transparent 3px,#ffffff12 4px)" }} />
    {children}
  </AbsoluteFill>;
};

const Label: React.FC<{ children: React.ReactNode; x: number; y: number; color?: string; size?: number }> = ({ children, x, y, color = muted, size = 25 }) =>
  <div style={{ position: "absolute", left: x, top: y, color, fontFamily: "Consolas, monospace", fontSize: size, letterSpacing: 3, fontWeight: 700 }}>{children}</div>;

const Headline: React.FC<{ lines: string[]; top?: number; align?: "left" | "center"; glow?: boolean }> = ({ lines, top = 700, align = "left", glow = false }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const a = easeOut(clamp(f, 0.3 * fps, 1.4 * fps));
  return <div style={{ position: "absolute", top, left: align === "center" ? 0 : 125, width: align === "center" ? "100%" : 1650, textAlign: align, opacity: a, translate: `0 ${(1 - a) * 60}px`, fontSize: 88, lineHeight: 1.02, fontWeight: 800, letterSpacing: -4, color: ink, textShadow: glow ? `0 0 45px ${teal}88` : undefined }}>{lines.map((line, i) => <div key={line} style={{ color: i === lines.length - 1 && lines.length > 1 ? teal : ink }}>{line}</div>)}</div>;
};

type Point = { x: number; y: number; label: string };
const graph: Point[] = [
  { x: 960, y: 340, label: "AGENT" }, { x: 530, y: 200, label: "MODEL" }, { x: 1390, y: 220, label: "TOOL" },
  { x: 340, y: 480, label: "CONTEXT" }, { x: 1570, y: 510, label: "WORKFLOW" }, { x: 690, y: 565, label: "STATE" }, { x: 1220, y: 600, label: "APPROVAL" },
];
const edges = [[0, 1], [0, 2], [0, 3], [0, 4], [0, 5], [0, 6], [1, 3], [2, 4], [5, 6]];

const Graph: React.FC<{ broken?: boolean; controlled?: boolean; scale?: number }> = ({ broken = false, controlled = false, scale = 1 }) => {
  const f = useCurrentFrame();
  const pulse = (f * 0.006) % 1;
  return <svg width="1920" height="1080" viewBox="0 0 1920 1080" style={{ position: "absolute", inset: 0, scale, filter: `drop-shadow(0 0 12px ${controlled ? teal : violet}55)` }}>
    {edges.map(([a, b], i) => {
      const p = graph[a], q = graph[b];
      const active = clamp(f, i * 5, i * 5 + 22);
      const fracture = broken && i % 3 === 1;
      return <g key={i} opacity={active * (fracture ? 0.26 : 0.8)}>
        <line x1={p.x} y1={p.y} x2={q.x} y2={q.y} stroke={fracture ? danger : controlled ? teal : "#5f83ab"} strokeWidth={controlled ? 3 : 2} strokeDasharray={fracture ? "15 16" : undefined} />
        {!fracture && <circle cx={p.x + (q.x - p.x) * ((pulse + i * 0.19) % 1)} cy={p.y + (q.y - p.y) * ((pulse + i * 0.19) % 1)} r="5" fill={teal} />}
      </g>;
    })}
    {graph.map((p, i) => {
      const a = clamp(f, i * 6, i * 6 + 20);
      const bad = broken && (i === 2 || i === 4);
      return <g key={p.label} opacity={a}>
        <circle cx={p.x} cy={p.y} r={i === 0 ? 39 : 28} fill="#0f1d2a" stroke={bad ? danger : controlled ? teal : "#76a9ce"} strokeWidth="3" />
        <circle cx={p.x} cy={p.y} r={i === 0 ? 12 : 7} fill={bad ? danger : teal} opacity={0.7 + 0.3 * Math.sin(f * 0.1 + i)} />
        <text x={p.x} y={p.y + (i === 0 ? 72 : 58)} fill={bad ? danger : muted} textAnchor="middle" fontSize="20" fontFamily="Consolas, monospace" letterSpacing="3">{p.label}</text>
      </g>;
    })}
  </svg>;
};

const Problem: React.FC = () => {
  const f = useCurrentFrame();
  const fracture = f > 145;
  return <World drift={1.6}>
    <Graph broken={fracture} scale={1 + f / 1800} />
    <Label x={125} y={100} color={teal}>01 / INITIATE</Label>
    {f > 80 && f < 160 && <Headline lines={["Agents are powerful."]} top={760} />}
    {f >= 160 && <><AbsoluteFill style={{ background: danger, opacity: interpolate(f, [160, 162, 169], [0, 0.22, 0], { extrapolateRight: "clamp" }) }} /><Headline lines={["Until they fail."]} top={760} /></>}
    {fracture && <><Label x={1275} y={360} color={danger}>TOOL TIMEOUT</Label><Label x={210} y={625} color={danger}>RETRY → DUPLICATE?</Label></>}
  </World>;
};

const Reveal: React.FC = () => {
  const f = useCurrentFrame();
  const p = easeOut(clamp(f, 4, 75));
  return <World drift={0.4}>
    <Graph controlled scale={interpolate(p, [0, 1], [1.35, 0.8])} />
    <AbsoluteFill style={{ background: "radial-gradient(ellipse at center,#08121dcc 0%,#08121d44 40%,transparent 75%)" }} />
    <div style={{ position: "absolute", left: 0, top: 337, width: "100%", textAlign: "center", opacity: p, scale: 0.75 + p * 0.25 }}>
      <svg width="120" height="120" viewBox="0 0 120 120"><path d="M60 7 L109 99 H85 L60 52 L35 99 H11 Z" fill="none" stroke={teal} strokeWidth="7" strokeLinejoin="round" /><path d="M38 82 H82" stroke={teal} strokeWidth="7" /></svg>
      <div style={{ fontSize: 118, fontWeight: 850, letterSpacing: 16, textShadow: `0 0 65px ${teal}66` }}>AGENTRIX</div>
      <div style={{ fontSize: 34, color: muted, letterSpacing: 5, marginTop: 19 }}>BUILD AGENTS. BREAK THEM. TRUST THEM.</div>
    </div>
    <Label x={125} y={100} color={teal}>02 / CONTROL SYSTEM ONLINE</Label>
  </World>;
};

const Faults: React.FC = () => {
  const f = useCurrentFrame();
  const faults = ["NETWORK TIMEOUT", "TOOL FAILURE", "WORKER CRASH", "RETRY", "POLICY DENIAL"];
  const active = Math.min(4, Math.floor(f / 55));
  return <World>
    <Label x={125} y={92} color={teal}>03 / SIMULATION CHAMBER</Label>
    <svg width="1920" height="1080" style={{ position: "absolute" }}><path d="M145 450 H1720" stroke="#40647a" strokeWidth="5" /><path d={`M145 450 H${145 + Math.min(1, f / 230) * 1575}`} stroke={teal} strokeWidth="6" /><circle cx={145 + Math.min(1, f / 230) * 1575} cy="450" r="15" fill={teal} /></svg>
    {faults.map((x, i) => <div key={x} style={{ position: "absolute", left: 130 + i * 335, top: 340 + (i % 2) * 60, width: 265, padding: "30px 16px", border: `2px solid ${i === active ? danger : i < active ? teal : "#456071"}`, background: "#111d2be8", color: i === active ? danger : i < active ? teal : muted, fontFamily: "Consolas, monospace", fontSize: 20, textAlign: "center", letterSpacing: 1, boxShadow: i === active ? `0 0 30px ${danger}55` : undefined }}>{x}<div style={{ fontSize: 16, marginTop: 12 }}>{i < active ? "OBSERVED" : i === active ? "INJECTING" : "ARMED"}</div></div>)}
    <Headline lines={["Simulate the failures.", "Before production finds them."]} top={740} />
  </World>;
};

const Trace: React.FC = () => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const rewind = f > 150;
  const cursor = rewind ? interpolate(f, [150, 210, 290], [1490, 340, 1490], { extrapolateRight: "clamp" }) : 340 + f * 7.7;
  const rows = ["agent.run", "model.complete", "tool.invoke", "tool.timeout", "workflow.retry", "policy.check"];
  const widths = [1100, 420, 660, 370, 710, 290];
  return <World drift={0.3}>
    <Label x={125} y={90} color={teal}>04 / TRACE 0xA31F</Label>
    <div style={{ position: "absolute", left: 130, top: 215, width: 1650, height: 420, border: "1px solid #355467", background: "#0d1722dd", borderRadius: 16 }} />
    {rows.map((r, i) => <React.Fragment key={r}>
      <Label x={170 + (i % 3) * 28} y={250 + i * 59} size={19}>{r}</Label>
      <div style={{ position: "absolute", left: 495 + i * 74, top: 251 + i * 59, width: widths[i] * clamp(f, i * 13, i * 13 + 36), height: 22, borderRadius: 5, background: i === 3 ? danger : i === 4 ? violet : teal, opacity: 0.65 + 0.25 * Math.sin(f / 12 + i) }} />
    </React.Fragment>)}
    <div style={{ position: "absolute", left: cursor, top: 220, width: 2, height: 410, background: ink, boxShadow: "0 0 28px white" }} />
    <Label x={1500} y={155} color={rewind ? violet : teal}>{rewind ? "STRICT REPLAY" : "RECORDED"}</Label>
    <Headline lines={[rewind ? "Replay the failure." : "Trace every decision."]} top={745} />
    <div style={{ position: "absolute", right: 120, bottom: 75, color: muted, fontFamily: "Consolas, monospace", fontSize: 19 }}>{Math.round(f / fps * 1000)} ms / LOCAL TRACE</div>
  </World>;
};

const Architecture: React.FC = () => {
  const f = useCurrentFrame();
  const nodes = [
    { x: 160, y: 395, name: "PYTHON SDK", sub: "AGENT" }, { x: 575, y: 395, name: "RUST / TOKIO", sub: "COORDINATOR" },
    { x: 1020, y: 185, name: "DURABLE WORKERS", sub: "LEASED TASKS" }, { x: 1020, y: 580, name: "POSTGRESQL", sub: "AUTHORITATIVE STATE" },
    { x: 1485, y: 395, name: "REDIS", sub: "WAKE-UP HINTS" },
  ];
  const links = [[0, 1], [1, 2], [1, 3], [1, 4]];
  const crashed = f > 160 && f < 225;
  return <World drift={0.6}>
    <Label x={125} y={85} color={teal}>05 / EXECUTION PLANE</Label>
    <svg width="1920" height="1080" style={{ position: "absolute" }}>
      {links.map(([a, b], i) => {
        const p = nodes[a], q = nodes[b];
        const x1 = p.x + 275, y1 = p.y + 68, x2 = q.x, y2 = q.y + 68;
        const t = (f * 0.011 + i * 0.22) % 1;
        return <g key={i}><line x1={x1} y1={y1} x2={x2} y2={y2} stroke="#42687c" strokeWidth="3" /><circle cx={x1 + (x2 - x1) * t} cy={y1 + (y2 - y1) * t} r="7" fill={teal} /></g>;
      })}
    </svg>
    {nodes.map((n, i) => <div key={n.name} style={{ position: "absolute", left: n.x, top: n.y, width: 280, height: 136, background: "#101d2b", border: `2px solid ${i === 2 && crashed ? danger : teal}`, borderRadius: 12, padding: "31px 22px", boxSizing: "border-box", boxShadow: `0 0 35px ${i === 2 && crashed ? danger : teal}33`, opacity: clamp(f, i * 15, i * 15 + 25) }}>
      <div style={{ fontFamily: "Consolas, monospace", fontSize: 23, letterSpacing: 1.5, color: i === 2 && crashed ? danger : ink }}>{n.name}</div>
      <div style={{ fontFamily: "Consolas, monospace", fontSize: 17, color: muted, marginTop: 13 }}>{i === 2 && crashed ? "LEASE EXPIRED" : n.sub}</div>
    </div>)}
    {f > 225 && <Label x={1050} y={355} color={teal}>ELIGIBLE WORK RESUMES</Label>}
    <Headline lines={["Built to recover."]} top={810} />
  </World>;
};

const Evaluation: React.FC = () => {
  const f = useCurrentFrame();
  const tiles = [
    { x: 160, y: 225, name: "RETRIEVAL", value: "BGE → PGVECTOR", color: teal },
    { x: 555, y: 225, name: "GROUNDING", value: "CLAIM / SOURCE", color: violet },
    { x: 950, y: 225, name: "CITATIONS", value: "VERIFY LINKS", color: teal },
    { x: 1345, y: 225, name: "APPROVAL", value: "REQUIRED", color: danger },
  ];
  return <World drift={0.3}>
    <Label x={125} y={90} color={teal}>06 / EVALUATE + AUTHORIZE</Label>
    {tiles.map((t, i) => <div key={t.name} style={{ position: "absolute", left: t.x, top: t.y, width: 340, height: 255, border: "1px solid #355467", borderRadius: 14, background: "#101b29e8", padding: 26, boxSizing: "border-box", opacity: clamp(f, i * 13, i * 13 + 35), translate: `0 ${(1 - clamp(f, i * 13, i * 13 + 35)) * 45}px` }}>
      <div style={{ color: muted, fontFamily: "Consolas, monospace", fontSize: 20, letterSpacing: 2 }}>{t.name}</div>
      <div style={{ height: 3, width: 250 * clamp(f, 35 + i * 15, 100 + i * 15), background: t.color, marginTop: 40, boxShadow: `0 0 20px ${t.color}` }} />
      <div style={{ color: t.color, fontFamily: "Consolas, monospace", fontSize: 21, marginTop: 42 }}>{t.value}</div>
      <div style={{ color: muted, fontSize: 16, marginTop: 17 }}>{i === 3 ? "EXECUTION GATE" : "CASE-LEVEL EVIDENCE"}</div>
    </div>)}
    <div style={{ position: "absolute", left: 165, top: 560, width: 1550, borderBottom: "1px solid #4b6678" }} />
    <Label x={165} y={585} size={19}>PROMPT INJECTION TEST</Label><Label x={955} y={585} color={danger} size={19}>DENIED ACTION → NO EFFECT</Label>
    <Headline lines={["Measure what matters.", "Control what executes."]} top={735} />
  </World>;
};

const Hero: React.FC = () => {
  const f = useCurrentFrame();
  const p = easeOut(clamp(f, 0, 140));
  return <World drift={0.15}>
    <div style={{ opacity: 0.35 * (1 - p * 0.5), scale: interpolate(p, [0, 1], [1.65, 0.88]) }}><Graph controlled /></div>
    <div style={{ position: "absolute", left: 0, top: 337, width: "100%", textAlign: "center", opacity: clamp(f, 70, 145) }}>
      <div style={{ fontSize: 138, fontWeight: 850, letterSpacing: 18, textShadow: `0 0 80px ${teal}88` }}>AGENTRIX</div>
      <div style={{ width: 730, height: 3, background: teal, margin: "13px auto 36px", boxShadow: `0 0 30px ${teal}` }} />
      <div style={{ fontSize: 38, letterSpacing: 4, color: ink }}>BUILD AGENTS. BREAK THEM. TRUST THEM.</div>
      <div style={{ fontSize: 23, color: muted, marginTop: 44, letterSpacing: 3 }}>AGENT ENGINEERING, UNDER CONTROL.</div>
    </div>
  </World>;
};

const CinematicFilm: React.FC = () => {
  const { fps } = useVideoConfig();
  return <AbsoluteFill style={{ background: "#0a0f16" }}>
    <Sequence durationInFrames={7 * fps} premountFor={fps}><Problem /></Sequence>
    <Sequence from={7 * fps} durationInFrames={7 * fps} premountFor={fps}><Reveal /></Sequence>
    <Sequence from={14 * fps} durationInFrames={10 * fps} premountFor={fps}><Faults /></Sequence>
    <Sequence from={24 * fps} durationInFrames={10 * fps} premountFor={fps}><Trace /></Sequence>
    <Sequence from={34 * fps} durationInFrames={10 * fps} premountFor={fps}><Architecture /></Sequence>
    <Sequence from={44 * fps} durationInFrames={8 * fps} premountFor={fps}><Evaluation /></Sequence>
    <Sequence from={52 * fps} durationInFrames={8 * fps} premountFor={fps}><Hero /></Sequence>
    <Audio src={staticFile("cinematic-audio.wav")} volume={0.8} />
  </AbsoluteFill>;
};

export const CinematicComposition: React.FC = () => <Composition id="AgentrixCinematic" component={CinematicFilm} durationInFrames={1800} fps={30} width={1920} height={1080} />;
