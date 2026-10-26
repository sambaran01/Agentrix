import type { RouteObject } from "react-router-dom";
import type { ConsoleNavigationItem } from "@/app/console-app";
import { ApprovalDetailPage, ApprovalHistoryPage, ApprovalQueuePage, ApprovalsLayout } from "./approvals-pages";

export const approvalRoutes: RouteObject[] = [
  {
    path: "/approvals",
    element: <ApprovalsLayout />,
    children: [
      { index: true, element: <ApprovalQueuePage /> },
      { path: "history", element: <ApprovalHistoryPage /> },
      { path: ":approvalId", element: <ApprovalDetailPage /> },
    ],
  },
];

export const approvalNavigation: ConsoleNavigationItem[] = [
  { label: "Approvals", to: "/approvals", section: "Execution" },
  { label: "Approval history", to: "/approvals/history", section: "Execution" },
];
