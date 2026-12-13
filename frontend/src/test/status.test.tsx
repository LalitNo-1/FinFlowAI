import { render, screen } from "@testing-library/react";
import { CaseStatusBadge, ExecStatusBadge, RiskBadge, RiskScore } from "@/components/status";

describe("status components", () => {
  it("labels AWAITING_APPROVAL as awaiting human review", () => {
    render(<CaseStatusBadge status="AWAITING_APPROVAL" />);
    expect(screen.getByText("Awaiting review")).toBeInTheDocument();
  });
  it("renders risk level as text, never colour alone", () => {
    render(<RiskBadge level="CRITICAL" />);
    expect(screen.getByText("CRITICAL")).toBeInTheDocument();
  });
  it("renders the numeric score alongside the bar", () => {
    render(<RiskScore score={80} level="HIGH" />);
    expect(screen.getByText("80")).toBeInTheDocument();
  });
  it("shows blocked executions", () => {
    render(<ExecStatusBadge status="BLOCKED" />);
    expect(screen.getByText("Blocked")).toBeInTheDocument();
  });
});
