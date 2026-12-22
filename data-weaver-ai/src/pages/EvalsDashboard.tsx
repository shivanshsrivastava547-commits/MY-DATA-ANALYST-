import { useCallback, useEffect, useState } from "react";
import { BarChart3, Clock, Loader2, RefreshCw, TrendingDown, TrendingUp } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Navbar } from "@/components/layout/Navbar";
import { listEvalRuns, EvalRunSummary } from "@/api/evals";

function pct(score?: number): number {
  return Math.max(0, Math.min(100, Math.round((score || 0) * 1000) / 10));
}

function formatDate(value?: string): string {
  if (!value) return "-";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export default function EvalsDashboard() {
  const [runs, setRuns] = useState<EvalRunSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [resultsDir, setResultsDir] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await listEvalRuns(30);
      setRuns(data.runs);
      setResultsDir(data.results_dir);
      setSelectedId((prev) => prev || data.runs[0]?.run_id || "");
    } catch (err) {
      const message = (err as { response?: { data?: { detail?: string } }; message?: string })?.response?.data?.detail
        || (err as Error)?.message || "Could not load eval results";
      setError(message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const selected = runs.find((run) => run.run_id === selectedId) || runs[0];

  return (
    <div className="min-h-screen bg-background">
      <Navbar />
      <main className="container py-8">
        <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <div>
            <h1 className="text-3xl font-bold flex items-center gap-2">
              <BarChart3 className="h-7 w-7 text-primary" /> Eval Results
            </h1>
            <p className="text-muted-foreground mt-1">
              Harbor &amp; Hearth benchmark scores per section from stored eval runs.
            </p>
          </div>
          <Button variant="outline" onClick={load} disabled={loading}>
            {loading ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-2 h-4 w-4" />}
            Refresh
          </Button>
        </div>

        {error && (
          <div className="mb-4 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive">
            {error}
          </div>
        )}

        {loading && runs.length === 0 ? (
          <div className="flex items-center justify-center py-20 text-muted-foreground">
            <Loader2 className="mr-2 h-5 w-5 animate-spin" /> Loading eval runs...
          </div>
        ) : runs.length === 0 ? (
          <Card>
            <CardHeader>
              <CardTitle>No eval runs found</CardTitle>
              <CardDescription>
                Run the headless benchmark with <code className="rounded bg-muted px-1 py-0.5">python -m evals --tag baseline</code> to populate this dashboard.
              </CardDescription>
            </CardHeader>
            <CardContent className="text-sm text-muted-foreground">
              Results directory: <span className="font-mono">{resultsDir || "evals/results"}</span>
            </CardContent>
          </Card>
        ) : (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-[300px_1fr]">
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Recent runs</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 max-h-[620px] overflow-y-auto">
                {runs.map((run) => (
                  <button
                    key={run.run_id}
                    onClick={() => setSelectedId(run.run_id)}
                    className={`w-full rounded-lg border p-3 text-left transition-colors ${
                      selected?.run_id === run.run_id
                        ? "border-primary bg-primary/5"
                        : "border-border/60 hover:border-primary/40 hover:bg-muted/30"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">{run.tag || run.run_id}</span>
                      <Badge variant={run.overall?.score >= 0.9 ? "default" : "secondary"}>
                        {pct(run.overall?.score).toFixed(1)}%
                      </Badge>
                    </div>
                    <div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                      <Clock className="h-3 w-3" /> {formatDate(run.created_at)}
                    </div>
                    <div className="mt-1 truncate font-mono text-[11px] text-muted-foreground">
                      {run.versions?.model || "unknown model"}
                    </div>
                  </button>
                ))}
              </CardContent>
            </Card>

            {selected && (
              <div className="space-y-6">
                <Card>
                  <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                    <div>
                      <CardTitle>{selected.tag || selected.run_id}</CardTitle>
                      <CardDescription className="font-mono text-xs mt-1">{selected.run_id}</CardDescription>
                    </div>
                    <div className="text-right">
                      <div className="text-3xl font-bold">{pct(selected.overall?.score).toFixed(1)}%</div>
                      <div className="text-xs text-muted-foreground">
                        {selected.overall?.passed} / {selected.overall?.total} tasks passed
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    <Progress value={pct(selected.overall?.score)} className="h-2" />
                    <div className="flex flex-wrap gap-2 text-xs">
                      <Badge variant="outline">model: {selected.versions?.model || "-"}</Badge>
                      <Badge variant="outline">prompt: {selected.versions?.prompt_version || "-"}</Badge>
                      <Badge variant="outline">rules: {selected.versions?.ruleset || "-"}</Badge>
                      <Badge variant="outline">code: {selected.versions?.code_version || "-"}</Badge>
                    </div>
                    {selected.comparison && (
                      <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-muted/30 p-3 text-sm">
                        <span>vs {selected.comparison.baseline_run_id || "baseline"}:</span>
                        <span className={`inline-flex items-center gap-1 font-medium ${
                          (selected.comparison.delta || 0) >= 0 ? "text-success" : "text-destructive"
                        }`}>
                          {(selected.comparison.delta || 0) >= 0
                            ? <TrendingUp className="h-4 w-4" />
                            : <TrendingDown className="h-4 w-4" />}
                          {((selected.comparison.delta || 0) * 100).toFixed(2)} pts
                        </span>
                        <Badge variant="outline">{selected.comparison.improvements} improved</Badge>
                        <Badge variant="outline">{selected.comparison.regressions} regressed</Badge>
                      </div>
                    )}
                  </CardContent>
                </Card>

                <Card>
                  <CardHeader>
                    <CardTitle className="text-base">Score by section</CardTitle>
                    <CardDescription>Pass rate of benchmark checks per report section.</CardDescription>
                  </CardHeader>
                  <CardContent className="grid grid-cols-1 gap-4 md:grid-cols-2">
                    {Object.entries(selected.by_section || {}).map(([section, stats]) => (
                      <div key={section} className="rounded-lg border p-4">
                        <div className="mb-2 flex items-center justify-between">
                          <span className="font-medium capitalize">{section}</span>
                          <span className="text-sm font-semibold">{pct(stats.score).toFixed(1)}%</span>
                        </div>
                        <Progress value={pct(stats.score)} className="h-2" />
                        <div className="mt-2 text-xs text-muted-foreground">
                          {stats.passed} / {stats.total} passed
                        </div>
                      </div>
                    ))}
                  </CardContent>
                </Card>

                <Card>
                  <CardHeader>
                    <CardTitle className="text-base">By check kind</CardTitle>
                  </CardHeader>
                  <CardContent>
                    <table className="w-full text-sm">
                      <thead>
                        <tr className="border-b text-left text-muted-foreground">
                          <th className="p-2 font-medium">Kind</th>
                          <th className="p-2 font-medium text-right">Passed</th>
                          <th className="p-2 font-medium text-right">Total</th>
                          <th className="p-2 font-medium text-right">Score</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.entries(selected.by_kind || {}).map(([kind, stats]) => (
                          <tr key={kind} className="border-b last:border-0">
                            <td className="p-2 font-mono text-xs">{kind}</td>
                            <td className="p-2 text-right">{stats.passed}</td>
                            <td className="p-2 text-right">{stats.total}</td>
                            <td className="p-2 text-right font-medium">{pct(stats.score).toFixed(1)}%</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </CardContent>
                </Card>
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  );
}