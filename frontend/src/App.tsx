import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import type { ReactNode } from "react";
import { useAuth } from "@/hooks/useAuth";
import { AppLayout } from "@/layouts/AppLayout";
import LoginPage from "@/pages/LoginPage";
import OverviewPage from "@/pages/OverviewPage";
import AlertsPage from "@/pages/AlertsPage";
import CasesPage from "@/pages/CasesPage";
import CaseDetailPage from "@/pages/CaseDetailPage";
import AgentsPage from "@/pages/AgentsPage";
import AuditPage from "@/pages/AuditPage";
import ConnectorsPage from "@/pages/ConnectorsPage";
import SignUpPage from "@/pages/SignUpPage";
import UsersPage from "@/pages/UsersPage";
import PoliciesPage from "@/pages/PoliciesPage";

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <div className="flex h-full items-center justify-center text-sm text-ink-muted">Loading…</div>;
  if (!user) return <Navigate to="/login" state={{ from: loc.pathname }} replace />;
  return <>{children}</>;
}

function RequirePerm({ perm, children }: { perm: string; children: ReactNode }) {
  const { can } = useAuth();
  if (!can(perm)) return <div className="rounded-md border border-border bg-surface p-6 text-sm text-ink-muted">Your role does not have access to this page.</div>;
  return <>{children}</>;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/signup" element={<SignUpPage />} />
      <Route element={<RequireAuth><AppLayout /></RequireAuth>}>
        <Route index element={<OverviewPage />} />
        <Route path="alerts" element={<AlertsPage />} />
        <Route path="cases" element={<CasesPage />} />
        <Route path="cases/:caseId" element={<CaseDetailPage />} />
        <Route path="agents" element={<AgentsPage />} />
        <Route path="audit" element={<RequirePerm perm="view_audit"><AuditPage /></RequirePerm>} />
        <Route path="policies" element={<RequirePerm perm="view_policy"><PoliciesPage /></RequirePerm>} />
        <Route path="users" element={<RequirePerm perm="manage_users"><UsersPage /></RequirePerm>} />
        <Route path="connectors" element={<ConnectorsPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
