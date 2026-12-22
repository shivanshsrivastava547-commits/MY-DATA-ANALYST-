import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Download, FileText, Loader2, Search } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Navbar } from "@/components/layout/Navbar";
import { useToast } from "@/hooks/use-toast";
import {
  AnalystReport,
  ReportBlock,
  downloadReportMarkdown,
  downloadReportPdf,
  fetchReportChart,
  getReport,
} from "@/api/reports";

function formatCell(value: unknown, column: { fmt?: string; null_text?: string }, row?: Record<string, unknown>): string {
  if (value === null || value === undefined) return column.null_text || "-";
  const fmt = (column.fmt === "int" && row?._fmt === "pct") ? "pct" : (column.fmt || "text");
  if (fmt === "text") return String(value);
  const number = Number(value);
  if (Number.isNaN(number)) return String(value);
  switch (fmt) {
    case "int":
      return Math.round(number).toLocaleString();
    case "num1":
      return number.toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    case "num2":
      return number.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    case "usd0":
      return `$${Math.round(number).toLocaleString()}`;
    case "usd2":
      return `$${number.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    case "pct":
      return `${number.toFixed(1)}%`;
    case "ratio":
      return `${number.toFixed(2)}x`;
    case "payback":
      return `${Math.round(number)} mo`;
    case "hours":
      return `${number.toFixed(1)} h`;
    default:
      return String(value);
  }
}

function errorMessage(error: unknown, fallback: string): string {
  const err = error as { response?: { data?: { detail?: string } }; message?: string };
  return err?.response?.data?.detail || err?.message || fallback;
}

function ReportBlockView({
  block,
  chartUrls,
}: {
  block: ReportBlock;
  chartUrls: Record<string, string>;
}) {
  if (block.type === "paragraph") {
    return <p className="text-sm leading-6 text-muted-foreground">{block.text}</p>;
  }
  if (block.type === "bullets") {
    return (
      <ul className="list-disc space-y-1 pl-5 text-sm leading-6 text-muted-foreground">
        {(block.items || []).map((item, index) => <li key={index}>{item}</li>)}
      </ul>
    );
  }
  if (block.type === "table") {
    const columns = block.columns || [];
    const rows = block.rows || [];
    return (
      <div className="space-y-2">
        {block.title && <h4 className="text-sm font-semibold">{block.title}</h4>}
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-sm">
            <thead className="bg-muted/70">
              <tr>
                {columns.map((column) => (
                  <th key={column.key} className="p-2 text-left font-medium">{column.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rowIndex) => (
                <tr key={rowIndex} className="border-t hover:bg-muted/20">
                  {columns.map((column) => (
                    <td key={column.key} className="p-2 align-top">
                      {formatCell(row[column.key], column, row)}
                    </td>
                  ))}
                </tr>
              ))}
              {rows.length === 0 && (
                <tr>
                  <td colSpan={Math.max(1, columns.length)} className="p-4 text-center text-muted-foreground">
                    No rows
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    );
  }
  if (block.type === "chart") {
    const url = block.id ? chartUrls[block.id] : undefined;
    return (
      <div className="space-y-2">
        {block.title && <h4 className="text-sm font-semibold">{block.title}</h4>}
        {url ? (
          <img src={url} alt={block.title || block.id || "chart"} className="w-full rounded-lg border bg-white" />
        ) : (
          <div className="flex h-40 items-center justify-center rounded-lg border bg-muted/30 text-xs text-muted-foreground">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" /> Loading chart...
          </div>
        )}
      </div>
    );
  }
  return null;
}

export default function ReportPreview() {
  const { toast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const [jobId, setJobId] = useState(searchParams.get("job") || "");
  const [report, setReport] = useState<AnalystReport | null>(null);
  const [chartUrls, setChartUrls] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const chartIds = useMemo(() => {
    if (!report) return [];
    return report.sections.flatMap((section) =>
      section.blocks.filter((block) => block.type === "chart" && block.id).map((block) => block.id as string)
    );
  }, [report]);

  const loadReport = async (id: string) => {
    const trimmed = id.trim();
    if (!trimmed) return;
    setLoading(true);
    setError(null);
    try {
      const data = await getReport(trimmed);
      setReport(data);
      setSearchParams({ job: trimmed });
    } catch (err) {
      setReport(null);
      setError(errorMessage(err, "Could not load report for this job"));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    const initial = searchParams.get("job");
    if (initial) loadReport(initial);
  }, []);

  useEffect(() => {
    if (!report || !jobId.trim() || chartIds.length === 0) return;
    let cancelled = false;
    const created: string[] = [];
    (async () => {
      for (const chartId of chartIds) {
        try {
          const blob = await fetchReportChart(jobId.trim(), chartId);
          if (cancelled) break;
          const url = URL.createObjectURL(blob);
          created.push(url);
          setChartUrls((prev) => ({ ...prev, [chartId]: url }));
        } catch {
          // leave placeholder for failed chart
        }
      }
    })();
    return () => {
      cancelled = true;
      created.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [report, jobId, chartIds]);

  const download = async (format: "pdf" | "md") => {
    const id = jobId.trim();
    if (!id) return;
    setDownloading(format);
    try {
      if (format === "pdf") await downloadReportPdf(id);
      else await downloadReportMarkdown(id);
    } catch (err) {
      toast({
        title: "Download failed",
        description: errorMessage(err, "Could not export report"),
        variant: "destructive",
      });
    } finally {
      setDownloading(null);
    }
  };

  return (
    <div className="min-h-screen bg-background">
      <Navbar />
      <main className="container py-8">
        <div className="mb-6">
          <h1 className="text-3xl font-bold flex items-center gap-2">
            <FileText className="h-7 w-7 text-primary" /> Report Preview
          </h1>
          <p className="text-muted-foreground mt-1">
            Preview the structured analyst report and export it as Markdown or PDF.
          </p>
        </div>

        <Card className="mb-6">
          <CardContent className="p-4">
            <div className="flex flex-col gap-2 sm:flex-row">
              <Input
                value={jobId}
                onChange={(event) => setJobId(event.target.value)}
                placeholder="Enter job id (for example from an uploaded dataset)"
                onKeyDown={(event) => { if (event.key === "Enter") loadReport(jobId); }}
              />
              <Button onClick={() => loadReport(jobId)} disabled={loading || !jobId.trim()}>
                {loading ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Search className="mr-2 h-4 w-4" />}
                Load Report
              </Button>
              <Button variant="outline" onClick={() => download("md")} disabled={!report || downloading === "md"}>
                {downloading === "md" ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Download className="mr-2 h-4 w-4" />}
                Markdown
              </Button>
              <Button variant="outline" onClick={() => download("pdf")} disabled={!report || downloading === "pdf"}>
                {downloading === "pdf" ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Download className="mr-2 h-4 w-4" />}
                PDF
              </Button>
            </div>
            {error && (
              <div className="mt-3 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive">
                {error}
              </div>
            )}
          </CardContent>
        </Card>

        {report ? (
          <div className="space-y-6">
            <div>
              <h2 className="text-2xl font-bold">{report.title}</h2>
              <div className="mt-2 flex flex-wrap gap-2">
                {report.ruleset?.version && <Badge variant="outline">Ruleset: {String(report.ruleset.version)}</Badge>}
                {report.dataset?.table_count !== undefined && (
                  <Badge variant="outline">Tables: {String(report.dataset.table_count)}</Badge>
                )}
                {report.generated_at && <Badge variant="outline">Generated: {new Date(report.generated_at).toLocaleString()}</Badge>}
              </div>
            </div>

            {report.sections.map((section) => (
              <Card key={section.id}>
                <CardHeader>
                  <CardTitle>{section.number}. {section.title}</CardTitle>
                  <CardDescription>Section preview from the structured analyst report.</CardDescription>
                </CardHeader>
                <CardContent className="space-y-5">
                  {section.blocks.map((block, index) => (
                    <ReportBlockView key={block.id || `${section.id}-${index}`} block={block} chartUrls={chartUrls} />
                  ))}
                </CardContent>
              </Card>
            ))}
          </div>
        ) : (
          !loading && (
            <Card>
              <CardContent className="py-12 text-center text-muted-foreground">
                <FileText className="mx-auto mb-4 h-12 w-12 opacity-40" />
                Enter a job id to preview its analyst report.
              </CardContent>
            </Card>
          )
        )}
      </main>
    </div>
  );
}