import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { operatorApi, OperatorApiError } from "@/lib/operator-api";
import { ApprovalDetailPage, ApprovalHistoryPage, ApprovalQueuePage, ApprovalsLayout } from "./approvals-pages";

const token = `agx_op_v1_${"b".repeat(64)}`;

function renderApprovals(path = "/approvals") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/approvals" element={<ApprovalsLayout />}>
          <Route index element={<ApprovalQueuePage />} />
          <Route path="history" element={<ApprovalHistoryPage />} />
          <Route path=":approvalId" element={<ApprovalDetailPage />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

afterEach(() => vi.restoreAllMocks());

describe("approval operator credential experience", () => {
  it("keeps the credential in view memory, never writes browser storage, and clears it after a rejected credential", async () => {
    const localSet = vi.spyOn(window.localStorage, "setItem");
    const sessionSet = vi.spyOn(window.sessionStorage, "setItem");
    const list = vi.spyOn(operatorApi, "listPending").mockRejectedValue(
      new OperatorApiError(401, "operator_unauthorized"),
    );
    renderApprovals();

    const field = screen.getByLabelText("Local operator credential");
    fireEvent.change(field, { target: { value: token } });
    await userEvent.click(screen.getByRole("button", { name: "Unlock approvals" }));

    await waitFor(() => expect(list).toHaveBeenCalledTimes(1));
    await screen.findByText(/credential was rejected or has been rotated/i);
    expect(screen.getByLabelText("Local operator credential")).toHaveValue("");
    expect(document.body).not.toHaveTextContent(token);
    expect(window.location.href).not.toContain(token);
    expect(localSet).not.toHaveBeenCalled();
    expect(sessionSet).not.toHaveBeenCalled();
  });

  it("shows decision, dispatch, completion, and effect as separate persisted facts", async () => {
    vi.spyOn(operatorApi, "getApproval").mockResolvedValue({
      approval: {
        id: "approval-1", workflow_run_id: "workflow-1", workflow_name: "Refund run",
        step_id: "step-1", step_name: "Refund invoice", handler_id: "payment.refund",
        policy_id: "sensitive-payments", policy_version: 2, status: "APPROVED", version: 2,
        expires_at: "2026-10-26T10:10:00Z", created_at: "2026-10-26T10:00:00Z",
        updated_at: "2026-10-26T10:01:00Z", decision_id: "decision-1",
        decision_action: "APPROVE", actor_credential_id: "credential-1", decided_at: "2026-10-26T10:01:00Z",
      },
      policy: {
        schema_version: 1, policy_id: "sensitive-payments", version: 2,
        default_decision: "DENY", rules: [{ handler_id: "payment.refund", decision: "REQUIRE_APPROVAL" }],
      },
      events: [], workflow_status: "RUNNING", step_status: "RETRY_WAIT", handler_dispatched: false,
      handler_ever_dispatched: true,
      external_operation_status: "UNKNOWN", decision_reason: "Exact rule for payment.refund requires approval.",
    });
    vi.spyOn(operatorApi, "listHistory").mockResolvedValue({ items: [], limit: 50, offset: 0 });
    vi.spyOn(operatorApi, "listPending").mockResolvedValue({
      items: [{
        id: "approval-1", workflow_run_id: "workflow-1", workflow_name: "Refund run",
        step_id: "step-1", step_name: "Refund invoice", handler_id: "payment.refund",
        policy_id: "sensitive-payments", policy_version: 2, status: "PENDING", version: 1,
        expires_at: "2026-10-26T10:10:00Z", created_at: "2026-10-26T10:00:00Z",
        updated_at: "2026-10-26T10:00:00Z", decision_id: null, decision_action: null,
        actor_credential_id: null, decided_at: null,
      }], limit: 50, offset: 0,
    });
    renderApprovals();

    fireEvent.change(screen.getByLabelText("Local operator credential"), { target: { value: token } });
    await userEvent.click(screen.getByRole("button", { name: "Unlock approvals" }));
    await userEvent.click(await screen.findByRole("link", { name: "Refund invoice" }));

    expect(await screen.findByRole("heading", { name: "Refund invoice" })).toBeInTheDocument();
    expect(screen.getByText(/^Recorded /)).toBeInTheDocument();
    expect(screen.getByText("An earlier attempt started")).toBeInTheDocument();
    expect(screen.getByText("Step status: RETRY WAIT")).toBeInTheDocument();
    expect(screen.getByText("The external outcome is unresolved")).toBeInTheDocument();
    expect(screen.getByText(/Exact rule for payment\.refund requires approval/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve this operation" })).toBeDisabled();
  });

  it("lists persisted decision history with a bounded status filter", async () => {
    vi.spyOn(operatorApi, "listApprovals").mockResolvedValue({
      items: [{
        id: "approval-2", workflow_run_id: "workflow-2", workflow_name: "Refund run 2",
        step_id: "step-2", step_name: "Refund invoice 2", handler_id: "payment.refund",
        policy_id: "sensitive-payments", policy_version: 2, status: "REJECTED", version: 2,
        expires_at: "2026-10-26T10:10:00Z", created_at: "2026-10-26T10:00:00Z",
        updated_at: "2026-10-26T10:01:00Z", decision_id: "decision-2",
        decision_action: "REJECT", actor_credential_id: "credential-2", decided_at: "2026-10-26T10:01:00Z",
      }], limit: 50, offset: 0,
    });
    renderApprovals("/approvals/history");

    fireEvent.change(screen.getByLabelText("Local operator credential"), { target: { value: token } });
    await userEvent.click(screen.getByRole("button", { name: "Unlock approvals" }));

    expect(await screen.findByRole("heading", { name: "Approval history" })).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Refund invoice 2" })).toHaveAttribute("href", "/approvals/approval-2");
    expect(screen.getByText("REJECT")).toBeInTheDocument();
    expect(screen.getByText("by credential-2")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Status" })).toHaveValue("ALL");
    expect(operatorApi.listApprovals).toHaveBeenCalledWith(token, "ALL", 50, 0, expect.any(AbortSignal));
  });
});
