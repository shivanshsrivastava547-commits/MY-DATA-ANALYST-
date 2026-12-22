import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, RefreshCw, Sparkles, XCircle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ScrollArea } from "@/components/ui/scroll-area";
import { useToast } from "@/hooks/use-toast";
import {
  DqDecision,
  DqExplanation,
  DqIssue,
  DqReport,
  explainJobDq,
  getJobDq,
  saveDqDecisions,
} from "@/api/dq";

const severityClass: Record<string, string> = {
  high: "bg-destructive/10 text-destructive border-destructive/30",
  medium: "bg-warning/10 text-warning border-warning/30",
  low: "bg-muted text-muted-foreground border-border",
};

function errorMessage(error: unknown, fallback: string): string {
  const err = error as { response?: { data?: { detail?: string } }; message?: string };
  return err?.response?.data?.detail || err?.message || fallback;
}

export function DqFindingsPanel({ jobId }: { jobId?: string | null }) {
  const { toast } = useToast();
  const [report, setReport] = useState<DqReport | null>(null);
  const [explanation, setExplanation] = useState<DqExplanation | null>(null);
  const [decisions, setDecisions] = useState<Record<string, DqDecision>>({});
  const [loading, setLoading] = useState(false);
  const [explaining, setExplaining] = useState(false);
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!jobId) return;
    setLoading(true);
    setError(null);
    try {
      const data = await getJobDq(jobId);
      setReport(data.report);
      setExplanation(data.explanation || null);
      setDecisions(data.decisions || {});
    } catch (err) {
      setError(errorMessage(err, "Could not load data quality findings"));
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    load();
  }, [load]);

  const setDecision = async (index: number, decision: DqDecision) => {
    if (!jobId) return;
    const key = String(index);
    const next = { ...decisions, [key]: decision };
    setDecisions(next);
    setSavingKey(key);
    try {
      const saved = await saveDqDecisions(jobId, next);
      setDecisions(saved);
    } catch (err) {
      setDecisions(decisions);
      toast({
        title: "Could not save decision",
        description: errorMessage(err, "Please try again."),
        variant: "destructive",
      });
    } finally {
      setSavingKey(null);
    }
  };

  const explain = async () => {
    if (!jobId) return;
    setExplaining(true);
    try {
      const result = await explainJobDq(jobId);
      setExplanation(result || null);
    } catch (err) {
      toast({
        title: "Explanation unavailable",
        description: errorMessage(err, "Configure an LLM provider to explain findings."),
        variant: "destructive",
      });
    } finally {
      setExplaining(false);
    }
  };

  if (!jobId) {
    return (
      <Card>
        <CardContent className="py-10 text-center text-muted-foreground">
          Data quality findings are available for jobs that have an uploaded dataset.
        </CardContent>
      </Card>
    );
  }

  const bySeverity = report?.summary?.by_severity || {};
  const accepted = Object.values(decisions).filter((value) => value === "accepted").length;
  const rejected = Object.values(decisions).filter((value) => value === "rejected").length;
  const explanationText =
    typeof explanation?.content === "string"
      ? explanation.content
      : explanation?.content?.summary || "";
  const fixes =
    typeof explanation?.content === "object" && explanation?.content
      ? explanation.content.priority_fixes || []
      : [];

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-warning" />
              Data Quality Findings
            </CardTitle>
            <CardDescription>
              Deterministic profiler findings for this job. Accept or reject each issue to record your review.
            </CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={load} disabled={loading}>
              {loading ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-1 h-4 w-4" />}
              Refresh
            </Button>
            <Button size="sm" onClick={explain} disabled={explaining || !report}>
              {explaining ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Sparkles className="mr-1 h-4 w-4" />}
              Explain with AI
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {error && (
            <div className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive">
              {error}
            </div>
          )}
          {report && (
            <div className="flex flex-wrap gap-2">
              <Badge variant="outline">{report.summary.issues} findings</Badge>
              <Badge variant="outline">{report.summary.tables} tables profiled</Badge>
              <Badge className={severityClass.high}>{bySeverity.high || 0} high</Badge>
              <Badge className={severityClass.medium}>{bySeverity.medium || 0} medium</Badge>
              <Badge className={severityClass.low}>{bySeverity.low || 0} low</Badge>
              <Badge className="bg-success/10 text-success border-success/30">{accepted} accepted</Badge>
              <Badge className="bg-destructive/10 text-destructive border-destructive/30">{rejected} rejected</Badge>
            </div>
          )}
          {explanationText && (
            <div className="rounded-lg border border-primary/20 bg-primary/5 p-4">
              <div className="mb-1 flex items-center gap-2 text-sm font-semibold">
                <Sparkles className="h-4 w-4 text-primary" /> AI explanation
                {explanation?.model && <Badge variant="outline">{explanation.model}</Badge>}
              </div>
              <p className="text-sm text-muted-foreground whitespace-pre-line">{explanationText}</p>
              {fixes.length > 0 && (
                <ul className="mt-2 list-disc pl-5 text-sm text-muted-foreground">
                  {fixes.map((fix, index) => <li key={index}>{fix}</li>)}
                </ul>
              )}
            </div>
          )}
          {loading && !report ? (
            <div className="flex items-center justify-center py-10 text-muted-foreground">
              <Loader2 className="mr-2 h-5 w-5 animate-spin" /> Loading findings...
            </div>
          ) : report ? (
            <ScrollArea className="h-[520px] rounded-lg border">
              <table className="w-full min-w-[900px] text-sm">
                <thead className="sticky top-0 bg-muted/90 backdrop-blur">
                  <tr className="border-b text-left">
                    <th className="p-3 font-medium">Severity</th>
                    <th className="p-3 font-medium">Table</th>
                    <th className="p-3 font-medium">Issue</th>
                    <th className="p-3 font-medium">Column</th>
                    <th className="p-3 font-medium text-right">Count</th>
                    <th className="p-3 font-medium text-right">% rows</th>
                    <th className="p-3 font-medium">Suggested fix</th>
                    <th className="p-3 font-medium">Decision</th>
                  </tr>
                </thead>
                <tbody>
                  {report.issues.map((issue: DqIssue, index: number) => {
                    const decision = decisions[String(index)] || "pending";
                    const saving = savingKey === String(index);
                    return (
                      <tr key={`${issue.table}-${issue.issue}-${issue.column}-${index}`} className="border-b align-top hover:bg-muted/20">
                        <td className="p-3">
                          <Badge className={severityClass[issue.severity] || severityClass.low}>{issue.severity}</Badge>
                        </td>
                        <td className="p-3 font-mono text-xs">{issue.table}</td>
                        <td className="p-3">{issue.issue.replace(/_/g, " ")}</td>
                        <td className="p-3 font-mono text-xs">{issue.column || "-"}</td>
                        <td className="p-3 text-right">{issue.count.toLocaleString()}</td>
                        <td className="p-3 text-right">{issue.pct_of_rows}%</td>
                        <td className="p-3 max-w-[260px] text-xs text-muted-foreground">{issue.suggested_fix}</td>
                        <td className="p-3">
                          <div className="flex min-w-[150px] items-center gap-1">
                            <Button
                              size="sm"
                              variant={decision === "accepted" ? "default" : "outline"}
                              disabled={saving}
                              onClick={() => setDecision(index, "accepted")}
                              title="Accept finding"
                            >
                              <CheckCircle2 className="mr-1 h-3 w-3" /> Accept
                            </Button>
                            <Button
                              size="sm"
                              variant={decision === "rejected" ? "destructive" : "outline"}
                              disabled={saving}
                              onClick={() => setDecision(index, "rejected")}
                              title="Reject finding"
                            >
                              <XCircle className="mr-1 h-3 w-3" /> Reject
                            </Button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                  {report.issues.length === 0 && (
                    <tr>
                      <td colSpan={8} className="p-8 text-center text-muted-foreground">
                        No data quality issues were detected.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </ScrollArea>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}