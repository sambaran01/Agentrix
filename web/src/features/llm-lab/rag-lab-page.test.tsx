import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { studioApi } from "@/lib/studio-api";
import { RagLabPage } from "./rag-lab-page";

vi.mock("@/lib/studio-api", () => ({ studioApi: {
  listRagCollections: vi.fn(), createRagCollection: vi.fn(), listRagDocuments: vi.fn(), uploadRagDocument: vi.fn(),
  listPersistentRagRuns: vi.fn(), listProviders: vi.fn(), searchRagCollection: vi.fn(), createPersistentRagRun: vi.fn(), getPersistentRagRun: vi.fn(),
} }));

const collection = { collection_id: "collection-1", name: "Handbook", description: null, embedding_provider: "fixture", embedding_model_id: "hash-v1", embedding_dimensions: 8, status: "READY" as const, created_at: "2026-11-03T00:00:00Z" };
const provider = { provider_id: "fixture", adapter: "local fixture", model_ids: ["echo-v1"], tool_calls: false, model_listing: true, supports_seed: true, configured: true, secret_configured: false, live_calls_enabled: true, health_status: "available" as const };

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter><RagLabPage /></MemoryRouter></QueryClientProvider>);
}

describe("persistent RAG lab", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(studioApi.listRagCollections).mockResolvedValue({ items: [collection] });
    vi.mocked(studioApi.listRagDocuments).mockResolvedValue({ items: [] });
    vi.mocked(studioApi.listPersistentRagRuns).mockResolvedValue({ items: [] });
    vi.mocked(studioApi.listProviders).mockResolvedValue({ items: [provider] });
  });

  it("uploads, searches persisted chunks, generates an answer, and loads saved history", async () => {
    const user = userEvent.setup();
    vi.mocked(studioApi.uploadRagDocument).mockResolvedValue({ document_id: "doc-1", collection_id: "collection-1", filename: "policy.md", mime_type: "text/markdown", file_size: 32, content_sha256: "b".repeat(64), status: "QUEUED", chunk_count: 0, ingestion_job_id: "job-1", created_at: "2026-11-03T00:00:00Z" });
    vi.mocked(studioApi.searchRagCollection).mockResolvedValue({ collection_id: "collection-1", query: "return days", latency_ms: 3, items: [{ chunk_id: "chunk-1", document_id: "doc-1", filename: "policy.md", content: "Returns are accepted within 30 days.", start_char: 0, end_char: 38, score: 0.92 }] });
    vi.mocked(studioApi.createPersistentRagRun).mockResolvedValue({ run_id: "run-1", collection_id: "collection-1", question: "return days", status: "COMPLETED", answer: "Returns are accepted within 30 days.", citations: [{ chunk_id: "chunk-1", document_id: "doc-1", filename: "policy.md", start_char: 0, end_char: 38 }], retrieved_chunks: [], retrieval_latency_ms: 3, generation_latency_ms: 8, usage: null, provider_id: "fixture", model_id: "echo-v1", created_at: "2026-11-03T00:00:00Z" });
    renderPage();

    const upload = await screen.findByLabelText(/Upload TXT/);
    await user.upload(upload, new File(["Returns are accepted within 30 days."], "policy.md", { type: "text/markdown" }));
    await user.click(screen.getByRole("button", { name: "Upload and index" }));
    expect(studioApi.uploadRagDocument).toHaveBeenCalledWith("collection-1", expect.any(File));

    await user.type(screen.getByLabelText("Question"), "return days");
    await user.click(screen.getByRole("button", { name: "Search pgvector" }));
    expect(await screen.findByText("Returns are accepted within 30 days.")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Answer model"), "fixture/echo-v1");
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Generate and save answer" }));
    expect(await screen.findByText(/Persisted answer/)).toBeInTheDocument();
    expect(screen.getByText(/run-1/)).toBeInTheDocument();
    expect(screen.getAllByText("policy.md")).toHaveLength(2);
  });
});
