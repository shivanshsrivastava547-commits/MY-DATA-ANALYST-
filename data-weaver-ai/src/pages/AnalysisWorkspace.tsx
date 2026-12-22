import { useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useParams } from 'react-router-dom';
import { 
  BarChart3, 
  Brain, 
  Download, 
  FileText,
  Lightbulb, 
  Loader2,
  Table2,
  TrendingUp,
  AlertTriangle,
  CheckCircle2,
  XCircle
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Badge } from '@/components/ui/badge';
import { Progress } from '@/components/ui/progress';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Navbar } from '@/components/layout/Navbar';
import { useToast } from '@/hooks/use-toast';
import { getAnalysisStatus } from '@/api/status';
import { generateCharts, getCharts } from '@/api/charts';
import { generateInsights, getInsights } from "@/api/insights";
import { getAnalysisResults, approveCleaning, chatWithAnalysis, CleaningStep, ChatMessage, CodeResult } from '@/api/analyze';
import { MessageCircle, Send } from 'lucide-react';
import { getDataPreview } from '@/api/preview';
import { exportPythonCode } from '@/api/export';
import { DqFindingsPanel } from '@/components/dq/DqFindingsPanel';


import Plot from 'react-plotly.js';


interface EDAResult {
  row_count: number;
  column_count: number;
  columns: string[];
  dtypes: Record<string, string>;
  preprocessing?: {
    original_rows: number;
    original_total_missing_cells?: number;
    duplicates_found?: number;
    duplicates_removed: number;
    rows_with_missing_removed: number;
    cleaned_rows: number;
    data_quality_score: number;
    cleaning_steps?: Array<{
      action: string;
      column?: string;
      reason: string;
      affected?: string;
    }>;
  };
  missing_values: Record<string, number>;
  missing_percentage: Record<string, number>;
  numeric_columns: string[];
  numeric_stats: Record<string, {
    mean: number;
    median: number;
    std: number;
    min: number;
    max: number;
    q25: number;
    q75: number;
    skewness: number;
    kurtosis: number;
  }>;
  categorical_columns: string[];
  categorical_stats?: Record<string, any>;
  correlation?: Record<string, Record<string, number>>;
  data_quality?: {
    completeness: number;
    uniqueness: number;
    consistency_score: number;
  };
  outlier_analysis?: Record<string, {
    lower_bound: number;
    upper_bound: number;
    low_count: number;
    high_count: number;
    low_examples: number[];
    high_examples: number[];
    total: number;
    percentage: number;
    assessment?: string;
  }>;
}

interface AnalysisMeta {
  id: string;
  name: string;
  source_type: string;
  source_name: string | null;
  status: string;
}

interface ChartPayload {
  id?: string;
  type: string;
  title: string;
  column?: string;
  figure?: string;
  data?: string;
}

interface InsightPayload {
  insights: string | string[];
  key_findings?: string[];
}

interface JobStatus {
  job_id?: string;
  status: 'pending' | 'processing' | 'completed' | 'failed' | 'cleaning_review';
  progress: number;
  message?: string;
}

interface DataPreview {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  total_rows: number;
}

// Pull a readable message out of an axios/API error.
function getErrorMessage(error: unknown, fallback: string): string {
  const err = error as { response?: { data?: { detail?: unknown } }; message?: string };
  const detail = err?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: string };
    if (first?.msg) return first.msg;
  }
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

// Helper to safely parse EDA results from database JSON
function parseEDAResult(data: unknown): EDAResult | null {
  if (!data || typeof data !== 'object') return null;
  const obj = data as Record<string, unknown>;
  
  // Check for new EDA structure
  if (obj.row_count && obj.column_count && obj.columns && obj.dtypes) {
    const result = data as EDAResult;
    
    // Calculate missing percentage if not provided
    if (!result.missing_percentage) {
      result.missing_percentage = {};
      for (const col of result.columns) {
        const missingCount = result.missing_values[col] || 0;
        result.missing_percentage[col] = (missingCount / result.row_count) * 100;
      }
    }
    
    return result;
  }
  return null;
}

export default function AnalysisWorkspace() {
  const { id } = useParams<{ id: string }>();
  const location = useLocation();
  const locationState = location.state as { sourceName?: string; jobId?: string } | undefined;
  const [jobId, setJobId] = useState<string | undefined>(locationState?.jobId);
  const [analysis, setAnalysis] = useState<AnalysisMeta | null>(null);
  const [edaResults, setEdaResults] = useState<EDAResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [processingStatus, setProcessingStatus] = useState<JobStatus | null>(null);
  const [charts, setCharts] = useState<ChartPayload[]>([]);
  const [insights, setInsights] = useState<InsightPayload | null>(null);
  const [activeAgents, setActiveAgents] = useState<string[]>([]);
  const [dataPreview, setDataPreview] = useState<DataPreview | null>(null);
  const [firstLook, setFirstLook] = useState<string | null>(null);
  const [cleaningProposal, setCleaningProposal] = useState<CleaningStep[] | null>(null);
  const [checkedSteps, setCheckedSteps] = useState<Set<number>>(new Set());
  const [submittingCleaning, setSubmittingCleaning] = useState(false);
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [chatInput, setChatInput] = useState('');
  const [chatLoading, setChatLoading] = useState(false);
  const { toast } = useToast();

  const keyFindings = useMemo(() => {
    if (insights?.key_findings?.length) return insights.key_findings;
    if (Array.isArray(insights?.insights)) {
      const lines = insights.insights
        .map((line) => String(line).trim())
        .filter((line) => line);
      return lines.slice(0, 8);
    }
    if (typeof insights?.insights === 'string') {
      const lines = insights.insights
        .split('\n')
        .map((line) => line.trim())
        .filter((line) => line);
      return lines.slice(0, 8);
    }
    return [];
  }, [insights]);

  const insightText = useMemo(() => {
    if (Array.isArray(insights?.insights)) return insights.insights.join('\n');
    if (typeof insights?.insights === 'string') return insights.insights;
    return '';
  }, [insights]);

  const memoryUsageLabel = useMemo(() => {
    if (!edaResults) return '';
    // For new structure, calculate memory dynamically
    return `${edaResults.column_count} columns × ${edaResults.row_count} rows`;
  }, [edaResults]);

  useEffect(() => {
    if (!id) return;

    const meta: AnalysisMeta = {
      id,
      name: locationState?.sourceName || `Analysis ${id.slice(0, 8)}`,
      source_type: 'file',
      source_name: locationState?.sourceName || 'Uploaded file',
      status: 'pending',
    };
    setAnalysis(meta);
    setLoading(true);

    let pollTimer: ReturnType<typeof setInterval> | null = null;
    let pollFailures = 0;

    const startPolling = () => {
      pollTimer = setInterval(async () => {
        try {
          const status = await getAnalysisStatus(id);
          pollFailures = 0;
          setProcessingStatus(status);
          setAnalysis((prev) => prev ? { ...prev, status: status.status } : prev);

          if (status.status === 'completed') {
            if (pollTimer) clearInterval(pollTimer);
            await fetchResults();
            await ensureCharts();
            await ensureInsights();
            await fetchResults();
            await fetchPreview();
            setActiveAgents([]);
            setLoading(false);
          } else if (status.status === 'cleaning_review') {
            if (pollTimer) clearInterval(pollTimer);
            const result = await getAnalysisResults(id);
            if (result?.cleaning_proposal?.length) {
              setCleaningProposal(result.cleaning_proposal);
              setCheckedSteps(new Set(result.cleaning_proposal.map((_, i) => i)));
            }
            setActiveAgents([]);
            setLoading(false);
          } else {
            setActiveAgents(['EDA Agent']);
          }
        } catch (error) {
          // Tolerate a few transient failures (e.g. briefly locked file or
          // network blip) before giving up on polling.
          pollFailures += 1;
          if (pollFailures < 5) return;
          setActiveAgents([]);
          if (pollTimer) clearInterval(pollTimer);
          toast({
            title: 'Error',
            description: getErrorMessage(error, 'Failed to poll analysis status'),
            variant: 'destructive',
          });
          setLoading(false);
        }
      }, 1200);
    };

    // initial fetch
    (async () => {
      try {
        const status = await getAnalysisStatus(id);
        setProcessingStatus(status);
        setAnalysis((prev) => prev ? { ...prev, status: status.status } : prev);

        if (status.status === 'completed') {
          await fetchResults();
          await ensureCharts();
          await ensureInsights();
          await fetchResults();
          await fetchPreview();
          setActiveAgents([]);
          setLoading(false);
        } else if (status.status === 'cleaning_review') {
          const result = await getAnalysisResults(id);
          if (result?.cleaning_proposal?.length) {
            setCleaningProposal(result.cleaning_proposal);
            setCheckedSteps(new Set(result.cleaning_proposal.map((_, i) => i)));
          }
          setActiveAgents([]);
          setLoading(false);
        } else {
          startPolling();
          setLoading(false);
        }
      } catch (error) {
        toast({
          title: 'Error loading analysis',
          description: getErrorMessage(error, 'An error occurred'),
          variant: 'destructive',
        });
        setLoading(false);
      }
    })();

    return () => {
      if (pollTimer) clearInterval(pollTimer);
    };
  }, [id, locationState?.sourceName, toast]);

  const fetchResults = async () => {
    const result = await getAnalysisResults(id!);
    if (result?.job_id) {
      setJobId(result.job_id);
    }
    if (result?.eda) {
      const parsed = parseEDAResult(result.eda);
      if (parsed) {
        setEdaResults(parsed);
      }
    }
    if (result?.first_look) {
      setFirstLook(result.first_look);
    }
  };

  const normalizeInsightsPayload = (res: any): InsightPayload => ({
    insights:
      Array.isArray(res?.insights) || typeof res?.insights === 'string'
        ? res.insights
        : res?.insights
          ? String(res.insights)
          : '',
    key_findings: Array.isArray(res?.key_findings) ? res.key_findings : undefined,
  });

  const ensureCharts = async () => {
    try {
      const res = await getCharts(id!);
      if (res?.charts?.length) {
        setCharts(res.charts as ChartPayload[]);
        return;
      }
    } catch (error) {
     
    }

    setActiveAgents((prev) => Array.from(new Set([...prev, 'Visualization Agent'])));
    await generateCharts(id!);
    const res = await getCharts(id!);
    setCharts(res.charts as ChartPayload[]);
  };

  const ensureInsights = async () => {
    try {
      const res = await getInsights(id!);
      if (res?.insights !== undefined) {
        setInsights(normalizeInsightsPayload(res));
        return;
      }
    } catch (error) {
      // generate below
    }

    setActiveAgents((prev) => Array.from(new Set([...prev, 'Insight Agent'])));
    await generateInsights(id!);
    const res = await getInsights(id!);
    if (res?.insights !== undefined) {
      setInsights(normalizeInsightsPayload(res));
    }
  };

  const fetchPreview = async () => {
    try {
      const preview = await getDataPreview(id!);
      setDataPreview(preview);
    } catch (error) {
      // optional: silent if preview not available
    }
  };

  const handleApproveCleaning = async () => {
    if (!id || !cleaningProposal) return;
    setSubmittingCleaning(true);
    setAnalysis((prev) => prev ? { ...prev, status: 'processing' } : prev);
    setProcessingStatus({ status: 'processing', progress: 20, message: 'Applying your approved cleaning steps...' });
    setActiveAgents(['EDA Agent']);

    try {
      const approved = cleaningProposal.filter((_, i) => checkedSteps.has(i));
      const res = await approveCleaning(id, approved);

      // The pipeline can pause more than once (e.g. cleaning plan → outlier
      // treatment). Keep showing the review card for the next round.
      let nextProposal = res?.status === 'cleaning_review' ? res.cleaning_proposal : null;
      if (!nextProposal && res?.status === 'cleaning_review') {
        const result = await getAnalysisResults(id);
        nextProposal = result?.cleaning_proposal || null;
      }
      if (res?.status === 'cleaning_review' && nextProposal?.length) {
        await fetchResults();
        setCleaningProposal(nextProposal);
        setCheckedSteps(new Set(nextProposal.map((_, i) => i)));
        setProcessingStatus({ status: 'cleaning_review', progress: 0, message: res.message });
        setAnalysis((prev) => prev ? { ...prev, status: 'cleaning_review' } : prev);
        setActiveAgents([]);
        return;
      }

      setCleaningProposal(null);
      await fetchResults();
      await ensureCharts();
      await ensureInsights();
      await fetchResults();
      await fetchPreview();
      setActiveAgents([]);
      setAnalysis((prev) => prev ? { ...prev, status: 'completed' } : prev);
    } catch (error) {
      toast({
        title: 'Cleaning failed',
        description: getErrorMessage(error, 'Failed to apply cleaning steps'),
        variant: 'destructive',
      });
    } finally {
      setSubmittingCleaning(false);
    }
  };

  const toggleStep = (index: number) => {
    setCheckedSteps((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  const sendChatMessage = async (text: string) => {
    if (!id || !text.trim() || chatLoading) return;
    const userMsg: ChatMessage = { role: 'user', content: text.trim() };
    const updatedHistory = [...chatMessages, userMsg];
    setChatMessages(updatedHistory);
    setChatInput('');
    setChatLoading(true);
    try {
      const historyForApi = chatMessages.map(({ role, content }) => ({ role, content }));
      const res = await chatWithAnalysis(id, userMsg.content, historyForApi);
      setChatMessages([...updatedHistory, { role: 'assistant', content: res.reply, code_results: res.code_results }]);
    } catch (error) {
      setChatMessages([...updatedHistory, { role: 'assistant', content: getErrorMessage(error, 'Sorry, I had trouble processing that. Please try again.') }]);
    } finally {
      setChatLoading(false);
    }
  };

  const handleChatSend = () => sendChatMessage(chatInput);

  const parsePlotFigure = (figure?: string) => {
    if (!figure) return { data: [], layout: {} };
    try {
      const parsed = JSON.parse(figure);
      return {
        data: parsed.data || [],
        layout: parsed.layout || {},
      };
    } catch (error) {
      return { data: [], layout: {} };
    }
  };

  const handleExportCode = async () => {
    if (!id) return;
    
    try {
      await exportPythonCode(id);
      toast({
        title: 'Success',
        description: 'Python code downloaded successfully!',
      });
    } catch (error) {
      toast({
        title: 'Export Failed',
        description: error instanceof Error ? error.message : 'Failed to export code',
        variant: 'destructive',
      });
    }
  };

  const getCurrentMissingValuesTotal = (): number => {
    if (!edaResults?.missing_values) return 0;
    return Object.values(edaResults.missing_values).reduce((a, b) => a + b, 0);
  };

  const getOriginalMissingValuesTotal = (): number | null => {
    if (edaResults?.preprocessing?.original_total_missing_cells !== undefined) {
      return edaResults.preprocessing.original_total_missing_cells;
    }
    return null;
  };

  const getRemovedMissingValuesTotal = (): number | null => {
    const original = getOriginalMissingValuesTotal();
    if (original === null) return null;
    return Math.max(original - getCurrentMissingValuesTotal(), 0);
  };

  const getDuplicatesRemovedTotal = (): number => {
    if (!edaResults?.preprocessing?.duplicates_removed) return 0;
    return Math.max(edaResults.preprocessing.duplicates_removed, 0);
  };

  const getRowsRemovedForMissingTotal = (): number => {
    if (!edaResults?.preprocessing?.rows_with_missing_removed) return 0;
    return Math.max(edaResults.preprocessing.rows_with_missing_removed, 0);
  };

  const isLegacyPreprocessingResult = (): boolean => {
    const originalMissing = getOriginalMissingValuesTotal();
    if (!edaResults?.preprocessing || originalMissing === null) return false;
    return (
      originalMissing > 0 &&
      getCurrentMissingValuesTotal() > 0 &&
      getRowsRemovedForMissingTotal() === 0
    );
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-background">
        <Navbar />
        <div className="flex items-center justify-center h-[calc(100vh-64px)]">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
        </div>
      </div>
    );
  }

  if (!analysis) {
    return (
      <div className="min-h-screen bg-background">
        <Navbar />
        <div className="container py-12 text-center">
          <AlertTriangle className="h-12 w-12 mx-auto text-destructive mb-4" />
          <h1 className="text-2xl font-bold">Analysis not found</h1>
        </div>
      </div>
    );
  }

  const isProcessing = analysis.status === 'pending' || analysis.status === 'processing';

  return (
    <div className="min-h-screen bg-background">
      <Navbar />
      <main className="container py-8">
        {/* Header */}
        <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-8">
          <div>
            <h1 className="text-3xl font-bold">{analysis.name}</h1>
            <p className="text-muted-foreground">
              {analysis.source_type === 'file' ? 'File Analysis' : 'Database Analysis'} • {analysis.source_name}
            </p>
          </div>
          <div className="flex gap-2">
            {jobId && (
              <Button variant="outline" asChild>
                <Link to={`/reports?job=${jobId}`}>
                  <FileText className="mr-2 h-4 w-4" />
                  Report Preview
                </Link>
              </Button>
            )}
            <Button variant="outline" onClick={() => handleExportCode()}>
              <Download className="mr-2 h-4 w-4" />
              Export Python
            </Button>
          </div>
        </div>

        {/* Processing Status */}
        {isProcessing && processingStatus && (
          <Card className="mb-8">
            <CardContent className="p-6">
              <div className="flex items-center gap-4 mb-4">
                <Loader2 className="h-5 w-5 animate-spin text-primary" />
                <span className="font-medium">{processingStatus.message || 'Processing...'}</span>
              </div>
              <Progress value={processingStatus.progress} className="h-2" />
              <div className="flex gap-2 mt-4">
                {activeAgents.map((agent) => (
                  <Badge key={agent} className="gradient-primary text-primary-foreground">
                    <Brain className="mr-1 h-3 w-3" />
                    {agent}
                  </Badge>
                ))}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Cleaning Review */}
        {cleaningProposal && analysis.status !== 'completed' && (
          <Card className={`mb-8 ${
            cleaningProposal[0]?.category === 'outlier' ? 'border-orange-500/30 bg-orange-500/5'
            : cleaningProposal[0]?.category === 'type_fix' ? 'border-purple-500/30 bg-purple-500/5'
            : cleaningProposal[0]?.category === 'category_fix' ? 'border-emerald-500/30 bg-emerald-500/5'
            : cleaningProposal[0]?.category === 'date_fix' ? 'border-cyan-500/30 bg-cyan-500/5'
            : 'border-blue-500/30 bg-blue-500/5'
          }`}>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                {cleaningProposal[0]?.category === 'outlier' ? (
                  <AlertTriangle className="h-5 w-5 text-orange-400" />
                ) : (
                  <Brain className={`h-5 w-5 ${
                    cleaningProposal[0]?.category === 'type_fix' ? 'text-purple-400'
                    : cleaningProposal[0]?.category === 'category_fix' ? 'text-emerald-400'
                    : cleaningProposal[0]?.category === 'date_fix' ? 'text-cyan-400'
                    : 'text-blue-400'
                  }`} />
                )}
                {cleaningProposal[0]?.category === 'outlier' ? 'Review Outlier Treatment'
                  : cleaningProposal[0]?.category === 'type_fix' ? 'Review Column Type Fixes'
                  : cleaningProposal[0]?.category === 'category_fix' ? 'Review Category Standardization'
                  : cleaningProposal[0]?.category === 'date_fix' ? 'Review Date Column Conversions'
                  : 'Review Cleaning Proposal'}
              </CardTitle>
              <CardDescription>
                {cleaningProposal[0]?.category === 'outlier'
                  ? 'The AI assessed the outliers in your data. Review each recommendation — uncheck any you want to skip.'
                  : cleaningProposal[0]?.category === 'type_fix'
                  ? 'Some columns look numeric but are stored as text. Review which ones to convert — unconvertible values will become missing.'
                  : cleaningProposal[0]?.category === 'category_fix'
                  ? 'The AI found values that mean the same thing but are written differently. Review the merge mappings — uncheck any you disagree with.'
                  : cleaningProposal[0]?.category === 'date_fix'
                  ? 'Some columns contain dates stored as text. Review which ones to convert — unparseable values will become missing.'
                  : 'The AI analyzed your data and suggests these cleaning steps. Review each one — uncheck any you want to skip.'}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              {cleaningProposal.map((step, i) => (
                <div
                  key={i}
                  onClick={() => toggleStep(i)}
                  className={`flex items-start gap-3 p-4 rounded-lg border cursor-pointer transition-colors ${
                    checkedSteps.has(i)
                      ? 'bg-green-50 dark:bg-green-950/20 border-green-300 dark:border-green-700'
                      : 'bg-muted/30 border-border opacity-60'
                  }`}
                >
                  <div className="mt-0.5 shrink-0">
                    {checkedSteps.has(i) ? (
                      <CheckCircle2 className="h-5 w-5 text-green-600" />
                    ) : (
                      <XCircle className="h-5 w-5 text-muted-foreground" />
                    )}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 mb-1">
                      <Badge variant="outline">{step.action.replace(/_/g, ' ')}</Badge>
                      {step.column && (
                        <span className="font-mono text-sm font-medium">{step.column}</span>
                      )}
                    </div>
                    <p className="text-sm text-muted-foreground">{step.reason}</p>
                    {step.missing_count !== undefined && (
                      <p className="text-xs text-muted-foreground/70 mt-1">
                        {step.missing_count} missing values ({step.missing_pct}% of {step.total_rows} rows)
                      </p>
                    )}
                    {step.duplicate_count !== undefined && (
                      <p className="text-xs text-muted-foreground/70 mt-1">
                        {step.duplicate_count} duplicate rows found
                      </p>
                    )}
                    {step.outlier_count !== undefined && (
                      <p className="text-xs text-muted-foreground/70 mt-1">
                        {step.outlier_count} outliers ({step.outlier_pct}%) outside [{step.lower_bound?.toLocaleString()} – {step.upper_bound?.toLocaleString()}]
                      </p>
                    )}
                    {step.assessment && (
                      <p className="text-xs text-muted-foreground/70 mt-1 italic">
                        {step.assessment}
                      </p>
                    )}
                    {step.success_rate !== undefined && (
                      <p className="text-xs text-muted-foreground/70 mt-1">
                        {step.success_rate}% convertible{step.strip_chars ? ` (strip "${step.strip_chars}")` : ''} — {step.will_become_null} of {step.total_values} values will become missing
                      </p>
                    )}
                    {step.samples && !step.merge_groups && (
                      <p className="text-xs font-mono text-muted-foreground/60 mt-1">
                        e.g. {step.samples.slice(0, 4).join(', ')}
                      </p>
                    )}
                    {step.merge_groups && (
                      <div className="mt-2 space-y-1">
                        {Object.entries(step.merge_groups).map(([target, sources]) => (
                          <p key={target} className="text-xs text-muted-foreground/70">
                            <span className="font-medium text-foreground">{target}</span>
                            {' ← '}
                            <span className="font-mono">{(sources as string[]).join(', ')}</span>
                          </p>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              ))}

              <div className="flex items-center justify-between pt-4 border-t">
                <p className="text-sm text-muted-foreground">
                  {checkedSteps.size} of {cleaningProposal.length} steps selected
                </p>
                <Button
                  onClick={handleApproveCleaning}
                  disabled={submittingCleaning}
                >
                  {submittingCleaning ? (
                    <>
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                      Applying...
                    </>
                  ) : (
                    <>
                      <CheckCircle2 className="mr-2 h-4 w-4" />
                      Apply {checkedSteps.size} Step{checkedSteps.size !== 1 ? 's' : ''}
                    </>
                  )}
                </Button>
              </div>
            </CardContent>
          </Card>
        )}

        {/* Main Content */}
        <Tabs defaultValue="overview" className="space-y-6">
          <TabsList>
            <TabsTrigger value="overview">Overview</TabsTrigger>
            <TabsTrigger value="charts">Visualizations</TabsTrigger>
            <TabsTrigger value="insights">AI Insights</TabsTrigger>
            <TabsTrigger value="data">Data Preview</TabsTrigger>
            <TabsTrigger value="dq">Data Quality</TabsTrigger>
            <TabsTrigger value="chat">
              <MessageCircle className="mr-1 h-4 w-4" />
              Chat
            </TabsTrigger>
          </TabsList>

          <TabsContent value="overview" className="space-y-6">
            {firstLook && (
              <Card className="border-blue-500/30 bg-blue-500/5">
                <CardContent className="p-6">
                  <div className="flex items-center gap-2 mb-3">
                    <Brain className="h-5 w-5 text-blue-400" />
                    <h3 className="font-semibold text-lg">First Look</h3>
                  </div>
                  <div className="text-sm text-muted-foreground whitespace-pre-line leading-relaxed">
                    {firstLook}
                  </div>
                </CardContent>
              </Card>
            )}
            {edaResults && (
              <>
                {/* Summary Stats */}
                <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                  <Card>
                    <CardContent className="p-6">
                      <div className="flex items-center gap-4">
                        <div className="flex h-10 w-10 items-center justify-center rounded-lg gradient-primary text-primary-foreground">
                          <Table2 className="h-5 w-5" />
                        </div>
                        <div>
                          <p className="text-sm text-muted-foreground">Rows</p>
                          <p className="text-2xl font-bold">{edaResults.row_count.toLocaleString()}</p>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                  <Card>
                    <CardContent className="p-6">
                      <div className="flex items-center gap-4">
                        <div className="flex h-10 w-10 items-center justify-center rounded-lg gradient-secondary text-primary-foreground">
                          <BarChart3 className="h-5 w-5" />
                        </div>
                        <div>
                          <p className="text-sm text-muted-foreground">Columns</p>
                          <p className="text-2xl font-bold">{edaResults.column_count}</p>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                  <Card>
                    <CardContent className="p-6">
                      <div className="flex items-center gap-4">
                        <div className="flex h-10 w-10 items-center justify-center rounded-lg gradient-accent text-primary-foreground">
                          <TrendingUp className="h-5 w-5" />
                        </div>
                        <div>
                          <p className="text-sm text-muted-foreground">Missing Cells (After)</p>
                          <p className="text-2xl font-bold">{getCurrentMissingValuesTotal().toLocaleString()}</p>
                          <p className="text-xs text-muted-foreground mt-1">
                            Removed: {getRemovedMissingValuesTotal() !== null
                              ? getRemovedMissingValuesTotal()!.toLocaleString()
                              : '—'}
                          </p>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                  <Card>
                    <CardContent className="p-6">
                      <div className="flex items-center gap-4">
                        <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-muted">
                          <Brain className="h-5 w-5 text-foreground" />
                        </div>
                        <div>
                          <p className="text-sm text-muted-foreground">Memory</p>
                          <p className="text-2xl font-bold">{memoryUsageLabel || '—'}</p>
                        </div>
                      </div>
                    </CardContent>
                  </Card>
                </div>

                {/* Preprocessing Summary */}
                {edaResults.preprocessing && (
                  <Card>
                    <CardHeader>
                      <CardTitle>Data Preprocessing Summary</CardTitle>
                      <CardDescription>Before and after data cleaning comparison</CardDescription>
                    </CardHeader>
                    <CardContent>
                      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                        {/* BEFORE Preprocessing */}
                        <div>
                          <div className="mb-4 pb-4 border-b">
                            <h3 className="text-sm font-bold text-red-600 uppercase tracking-wider">Before Cleaning</h3>
                          </div>
                          <div className="space-y-2">
                            <div className="flex justify-between items-center p-3 bg-red-50 dark:bg-red-950/30 rounded-lg border border-red-200 dark:border-red-800">
                              <span className="font-medium">Total Rows</span>
                              <span className="font-bold text-red-700 dark:text-red-400">{edaResults.preprocessing.original_rows.toLocaleString()}</span>
                            </div>
                            <div className="flex justify-between items-center p-3 bg-muted/50 rounded-lg">
                              <span className="font-medium">Duplicates Found</span>
                              <span className="font-bold text-orange-600">
                                {edaResults.preprocessing.duplicates_found !== undefined
                                  ? edaResults.preprocessing.duplicates_found.toLocaleString()
                                  : '—'}
                              </span>
                            </div>
                            <div className="flex justify-between items-center p-3 bg-muted/50 rounded-lg">
                              <span className="font-medium">Cells with Missing Values</span>
                              <span className="font-bold text-orange-600">
                                {getOriginalMissingValuesTotal() !== null
                                  ? getOriginalMissingValuesTotal()!.toLocaleString()
                                  : '—'}
                              </span>
                            </div>
                          </div>
                        </div>

                        {/* AFTER Preprocessing */}
                        <div>
                          <div className="mb-4 pb-4 border-b">
                            <h3 className="text-sm font-bold text-green-600 uppercase tracking-wider">After Cleaning</h3>
                          </div>
                          <div className="space-y-2">
                            <div className="flex justify-between items-center p-3 bg-green-50 dark:bg-green-950/30 rounded-lg border border-green-200 dark:border-green-800">
                              <span className="font-medium">Final Rows</span>
                              <span className="font-bold text-green-700 dark:text-green-400">{edaResults.preprocessing.cleaned_rows.toLocaleString()}</span>
                            </div>
                            <div className="flex justify-between items-center p-3 bg-muted/50 rounded-lg">
                              <span className="font-medium">Duplicates Removed</span>
                              <span className="font-bold text-orange-500">
                                {getDuplicatesRemovedTotal() > 0
                                  ? `-${getDuplicatesRemovedTotal().toLocaleString()}`
                                  : '0'}
                              </span>
                            </div>
                            <div className="flex justify-between items-center p-3 bg-muted/50 rounded-lg">
                              <span className="font-medium">Rows Removed (Any Missing Value)</span>
                              <span className="font-bold text-orange-500">
                                {getRowsRemovedForMissingTotal() > 0
                                  ? `-${getRowsRemovedForMissingTotal().toLocaleString()}`
                                  : '0'}
                              </span>
                            </div>
                            <div className="flex justify-between items-center p-3 bg-muted/50 rounded-lg">
                              <span className="font-medium">Current Missing Cells</span>
                              <span className={`font-bold ${getCurrentMissingValuesTotal() === 0 ? 'text-green-700 dark:text-green-400' : 'text-orange-600'}`}>
                                {getCurrentMissingValuesTotal().toLocaleString()}
                              </span>
                            </div>
                            <div className="flex justify-between items-center p-3 bg-muted/50 rounded-lg">
                              <span className="font-medium">Missing Cells Removed</span>
                              <span className="font-bold text-green-700 dark:text-green-400">
                                {getRemovedMissingValuesTotal() !== null
                                  ? getRemovedMissingValuesTotal()!.toLocaleString()
                                  : '—'}
                              </span>
                            </div>
                            {getCurrentMissingValuesTotal() === 0 && (
                              <div className="p-3 rounded-lg border border-green-200 dark:border-green-800 bg-green-50 dark:bg-green-950/30 text-sm text-green-700 dark:text-green-300">
                                No missing values remain after preprocessing.
                              </div>
                            )}
                            {isLegacyPreprocessingResult() && (
                              <div className="p-3 rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/30 text-sm text-amber-800 dark:text-amber-200">
                                This analysis appears to be from an older preprocessing run. Please run a new analysis to apply the latest missing-value cleanup.
                              </div>
                            )}
                          </div>
                        </div>
                      </div>

                      {/* Quality Metrics */}
                      <div className="mt-6 pt-6 border-t grid grid-cols-1 md:grid-cols-3 gap-4">
                        <div>
                          <p className="text-xs text-muted-foreground uppercase tracking-wider font-bold mb-2">Data Retention</p>
                          <div className="flex items-center gap-3">
                            <div className="flex-1">
                              <Progress 
                                value={(edaResults.preprocessing.cleaned_rows / edaResults.preprocessing.original_rows) * 100} 
                                className="h-2"
                              />
                            </div>
                            <span className="font-bold text-lg">
                              {((edaResults.preprocessing.cleaned_rows / edaResults.preprocessing.original_rows) * 100).toFixed(1)}%
                            </span>
                          </div>
                        </div>
                        <div>
                          <p className="text-xs text-muted-foreground uppercase tracking-wider font-bold mb-2">Data Quality Score</p>
                          <div className="flex items-center gap-3">
                            <div className="flex-1">
                              <Progress 
                                value={edaResults.preprocessing.data_quality_score} 
                                className="h-2"
                              />
                            </div>
                            <span className="font-bold text-lg">
                              {edaResults.preprocessing.data_quality_score.toFixed(1)}%
                            </span>
                          </div>
                        </div>
                        <div>
                          <p className="text-xs text-muted-foreground uppercase tracking-wider font-bold mb-2">Rows Removed</p>
                          <div className="bg-orange-50 dark:bg-orange-950/30 p-3 rounded-lg border border-orange-200 dark:border-orange-800">
                            <span className="font-bold text-lg text-orange-700 dark:text-orange-400">
                              {(edaResults.preprocessing.duplicates_removed + edaResults.preprocessing.rows_with_missing_removed).toLocaleString()}
                            </span>
                          </div>
                        </div>
                      </div>

                      {/* AI Cleaning Decisions */}
                      {edaResults.preprocessing.cleaning_steps && edaResults.preprocessing.cleaning_steps.length > 0 && (
                        <div className="mt-6 pt-6 border-t">
                          <div className="flex items-center gap-2 mb-3">
                            <Brain className="h-4 w-4 text-blue-400" />
                            <h3 className="text-sm font-bold uppercase tracking-wider">Cleaning Decisions</h3>
                          </div>
                          <div className="space-y-2">
                            {edaResults.preprocessing.cleaning_steps.map((step, i) => (
                              <div key={i} className="flex items-start gap-3 p-3 bg-muted/30 rounded-lg text-sm">
                                <Badge variant="outline" className="shrink-0 mt-0.5">
                                  {step.action.replace(/_/g, ' ')}
                                </Badge>
                                <div className="flex-1 min-w-0">
                                  {step.column && (
                                    <span className="font-mono font-medium text-foreground">{step.column}</span>
                                  )}
                                  {step.column && <span className="text-muted-foreground"> — </span>}
                                  <span className="text-muted-foreground">{step.reason}</span>
                                  {step.affected && (
                                    <span className="block text-xs text-muted-foreground/70 mt-1">{step.affected}</span>
                                  )}
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </CardContent>
                  </Card>
                )}

                {/* Outlier Analysis */}
                {edaResults.outlier_analysis && Object.keys(edaResults.outlier_analysis).length > 0 && (
                  <Card className="border-orange-500/30">
                    <CardHeader>
                      <CardTitle className="flex items-center gap-2">
                        <AlertTriangle className="h-5 w-5 text-orange-400" />
                        Outlier Analysis
                      </CardTitle>
                      <CardDescription>Statistically unusual values detected via IQR method — review before acting</CardDescription>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      {Object.entries(edaResults.outlier_analysis).map(([col, info]) => (
                        <div key={col} className="p-4 bg-muted/30 rounded-lg space-y-2">
                          <div className="flex items-center justify-between">
                            <span className="font-mono font-medium">{col}</span>
                            <Badge variant="outline" className="text-orange-600 border-orange-400">
                              {info.total} outlier{info.total !== 1 ? 's' : ''} ({info.percentage}%)
                            </Badge>
                          </div>
                          <div className="text-xs text-muted-foreground">
                            Normal range: {info.lower_bound.toLocaleString()} – {info.upper_bound.toLocaleString()}
                            {info.low_count > 0 && (
                              <span className="ml-3">Low: {info.low_examples.slice(0, 3).join(', ')}</span>
                            )}
                            {info.high_count > 0 && (
                              <span className="ml-3">High: {info.high_examples.slice(0, 3).join(', ')}</span>
                            )}
                          </div>
                          {info.assessment && (
                            <div className="text-sm text-muted-foreground italic border-l-2 border-blue-400 pl-3">
                              {info.assessment}
                            </div>
                          )}
                        </div>
                      ))}
                    </CardContent>
                  </Card>
                )}

                {/* Column Info */}
                <Card>
                  <CardHeader>
                    <CardTitle>Column Information</CardTitle>
                    <CardDescription>Data types and statistics for each column</CardDescription>
                  </CardHeader>
                  <CardContent>
                    <div className="overflow-x-auto">
                      <table className="w-full">
                        <thead>
                          <tr className="border-b">
                            <th className="text-left p-3 font-medium">Column</th>
                            <th className="text-left p-3 font-medium">Type</th>
                            <th className="text-right p-3 font-medium">Missing</th>
                            <th className="text-right p-3 font-medium">Missing %</th>
                          </tr>
                        </thead>
                        <tbody>
                          {edaResults.columns.map((colName) => (
                            <tr key={colName} className="border-b border-border/50 hover:bg-muted/30">
                              <td className="p-3 font-medium">{colName}</td>
                              <td className="p-3">
                                <Badge variant="outline">{edaResults.dtypes[colName]}</Badge>
                              </td>
                              <td className="p-3 text-right">{(edaResults.missing_values[colName] || 0).toLocaleString()}</td>
                              <td className="p-3 text-right">{(edaResults.missing_percentage[colName] || 0).toFixed(2)}%</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </CardContent>
                </Card>
              </>
            )}
          </TabsContent>

          <TabsContent value="charts" className="space-y-6">
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 w-full">
              {charts.length > 0 ? (
                charts.map((chart, idx) => {
                  const fig = parsePlotFigure(chart.figure || chart.data);
                  return (
                    <Card key={`${chart.title}-${idx}`} className="w-full overflow-hidden flex flex-col">
                      <CardHeader>
                        <CardTitle className="text-lg">{chart.title}</CardTitle>
                      </CardHeader>
                      <CardContent className="w-full overflow-hidden flex-1">
                        <div className="w-full h-full overflow-hidden">
                          <Plot
                            data={fig.data}
                            layout={{
                              autosize: true,
                              height: 380,
                              width: undefined,
                              margin: { l: 60, r: 30, t: 40, b: 60 },
                              paper_bgcolor: 'transparent',
                              plot_bgcolor: 'transparent',
                              xaxis: { automargin: true },
                              yaxis: { automargin: true },
                              ...fig.layout,
                            }}
                            style={{ width: '100%', height: '100%' }}
                            config={{ responsive: true, displayModeBar: true }}
                          />
                      </div>
                      </CardContent>
                    </Card>
                  );
                })
              ) : (
                <Card>
                  <CardContent className="py-12 text-center">
                    <BarChart3 className="h-12 w-12 mx-auto text-muted-foreground mb-4" />
                    <p className="text-muted-foreground">Charts will appear once generation completes.</p>
                  </CardContent>
                </Card>
              )}
            </div>
          </TabsContent>

          <TabsContent value="insights">
            {insights ? (
              <div className="space-y-6 w-full">
                {/* Enhanced AI Analysis Summary Card */}
                <Card className="w-full overflow-hidden shadow-xl border-0">
                  <div className="bg-gradient-to-r from-primary via-primary/80 to-primary/60 p-8 text-white relative overflow-hidden">
                    <div className="absolute inset-0 opacity-10">
                      <div className="absolute top-0 right-0 w-40 h-40 rounded-full blur-3xl bg-white/20"></div>
                    </div>
                    <div className="relative z-10">
                      <div className="flex items-center gap-3 mb-3">
                        <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-white/20 backdrop-blur">
                          <Brain className="h-6 w-6 text-white" />
                        </div>
                        <div>
                          <h2 className="text-2xl font-bold">AI Analysis Summary</h2>
                          <p className="text-sm text-white/70">Intelligent insights from the AI</p>
                        </div>
                      </div>
                    </div>
                  </div>

                  <CardContent className="p-8">
                    <div className="space-y-6">
                      {/* Parse and format the insight text into sections */}
                      {insightText.split('\n\n').map((section, idx) => {
                        const lines = section.split('\n').filter(l => l.trim());
                        const firstLine = lines[0];
                        
                        // Check if it looks like a header
                        const isHeader = firstLine && (
                          firstLine.includes(':') || 
                          firstLine.includes('**') ||
                          firstLine.length < 80
                        );

                        if (lines.length === 0) return null;

                        return (
                          <div key={idx} className="group">
                            {isHeader && (
                              <div className="flex items-start gap-3 mb-3">
                                <div className="w-1 h-full bg-gradient-to-b from-primary to-primary/40 rounded-full min-h-16"></div>
                                <div className="flex-1">
                                  <h3 className="text-lg font-bold text-foreground group-hover:text-primary transition-colors">
                                    {firstLine.replace(/\*\*/g, '').replace(':', '').trim()}
                                  </h3>
                                  {lines.length > 1 && (
                                    <p className="text-sm text-foreground/70 leading-7 mt-2">
                                      {lines.slice(1).join('\n')}
                                    </p>
                                  )}
                                </div>
                              </div>
                            )}
                            {!isHeader && (
                              <div className="bg-muted/40 border-l-4 border-primary/50 rounded-r-lg p-4 hover:bg-muted/60 transition-colors">
                                <p className="text-sm leading-7 text-foreground/80">
                                  {section}
                                </p>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </CardContent>
                </Card>

                {/* Key Findings Grid */}
                {keyFindings.length > 0 && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="md:col-span-2">
                      <h3 className="text-lg font-bold flex items-center gap-2 mb-4">
                        <Lightbulb className="h-5 w-5 text-warning" />
                        Key Findings
                      </h3>
                    </div>
                    {keyFindings.map((finding, i) => (
                      <Card key={i} className="overflow-hidden border-l-4 border-l-warning hover:shadow-lg transition-all">
                        <CardContent className="p-5">
                          <div className="flex items-start gap-3">
                            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full gradient-primary text-xs font-bold text-white shadow-md">
                              {i + 1}
                            </div>
                            <div className="flex-1 min-w-0">
                              <p className="text-sm leading-6 text-foreground/80 font-medium break-words">
                                {finding}
                              </p>
                            </div>
                          </div>
                        </CardContent>
                      </Card>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <Card>
                <CardContent className="py-12 text-center">
                  <Brain className="h-12 w-12 mx-auto text-muted-foreground mb-4" />
                  <p className="text-muted-foreground">
                    {isProcessing ? 'AI is analyzing your data...' : 'No insights available yet.'}
                  </p>
                </CardContent>
              </Card>
            )}
          </TabsContent>

          <TabsContent value="data">
            <Card>
              <CardHeader>
                <CardTitle>Data Preview</CardTitle>
                <CardDescription>First 100 rows of your dataset</CardDescription>
              </CardHeader>
              <CardContent>
                {dataPreview ? (
                  <ScrollArea className="h-[400px]">
                    <div className="min-w-full">
                      <table className="w-full text-sm">
                        <thead>
                          <tr className="border-b">
                            {dataPreview.columns.map((col) => (
                              <th key={col} className="text-left p-2 font-medium">{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {dataPreview.rows.map((row, idx) => (
                            <tr key={idx} className="border-b border-border/60 hover:bg-muted/30">
                              {dataPreview.columns.map((col) => (
                                <td key={col} className="p-2 align-top">
                                  {String(row[col] ?? '')}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </ScrollArea>
                ) : (
                  <ScrollArea className="h-[200px]">
                    <div className="text-center text-muted-foreground py-8">
                      <Table2 className="h-12 w-12 mx-auto mb-4 opacity-50" />
                      <p>Data preview will load once analysis is ready.</p>
                    </div>
                  </ScrollArea>
                )}
              </CardContent>
            </Card>
          </TabsContent>

          <TabsContent value="dq">
            <DqFindingsPanel jobId={jobId} />
          </TabsContent>

          <TabsContent value="chat">
            <Card className="h-[600px] flex flex-col">
              <CardHeader className="pb-3">
                <CardTitle className="flex items-center gap-2">
                  <MessageCircle className="h-5 w-5 text-primary" />
                  Ask About Your Data
                </CardTitle>
                <CardDescription>Chat with the AI about your analysis — ask questions, request explanations, or explore your data further.</CardDescription>
              </CardHeader>
              <CardContent className="flex-1 flex flex-col min-h-0">
                <ScrollArea className="flex-1 pr-4 mb-4">
                  {chatMessages.length === 0 ? (
                    <div className="text-center text-muted-foreground py-12">
                      <Brain className="h-12 w-12 mx-auto mb-4 opacity-50" />
                      <p className="font-medium mb-2">Start a conversation</p>
                      <p className="text-sm">Try asking:</p>
                      <div className="mt-3 space-y-2">
                        {['What are the key patterns in this data?', 'Which columns are most correlated and why?', 'What should I investigate next?'].map((q) => (
                          <button
                            key={q}
                            onClick={() => { setChatInput(q); }}
                            className="block mx-auto text-sm text-primary hover:underline"
                          >
                            "{q}"
                          </button>
                        ))}
                      </div>
                    </div>
                  ) : (
                    <div className="space-y-4">
                      {chatMessages.map((msg, i) => {
                        const cleaned = msg.content.replace(/```python\n[\s\S]*?```/g, '').trim();
                        const optionMatches = cleaned.match(/\[(\d)\]\s+(.+)/g);
                        const options = optionMatches?.map(m => {
                          const match = m.match(/\[(\d)\]\s+(.+)/);
                          return match ? { num: match[1], text: match[2] } : null;
                        }).filter(Boolean) as { num: string; text: string }[] | undefined;
                        const textWithoutOptions = options?.length ? cleaned.replace(/\[\d\]\s+.+/g, '').trim() : cleaned;
                        const isLastAssistant = msg.role === 'assistant' && i === chatMessages.length - 1;

                        return (
                        <div key={i} className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                          <div className={`max-w-[80%] rounded-lg p-3 text-sm ${
                            msg.role === 'user'
                              ? 'bg-primary text-primary-foreground'
                              : 'bg-muted'
                          }`}>
                            <div className="whitespace-pre-line">{textWithoutOptions}</div>
                            {options?.length && isLastAssistant ? (
                              <div className="mt-3 grid grid-cols-1 gap-2">
                                {options.map((opt) => (
                                  <button
                                    key={opt.num}
                                    onClick={() => sendChatMessage(opt.text)}
                                    disabled={chatLoading}
                                    className="text-left px-3 py-2 rounded-md border border-primary/30 bg-background hover:bg-primary/10 text-sm transition-colors"
                                  >
                                    <span className="font-medium text-primary mr-2">[{opt.num}]</span>
                                    {opt.text}
                                  </button>
                                ))}
                              </div>
                            ) : options?.length ? (
                              <div className="mt-2 text-xs text-muted-foreground/70">
                                {options.map((opt) => <div key={opt.num}>[{opt.num}] {opt.text}</div>)}
                              </div>
                            ) : null}
                            {msg.code_results?.map((cr, j) => (
                              <div key={j} className="mt-3 border-t pt-3">
                                {cr.type === 'table' && cr.columns && cr.rows && (
                                  <div className="overflow-x-auto">
                                    <table className="w-full text-xs">
                                      <thead>
                                        <tr className="border-b">
                                          {cr.columns.map((col: string) => (
                                            <th key={col} className="text-left p-1 font-medium">{col}</th>
                                          ))}
                                        </tr>
                                      </thead>
                                      <tbody>
                                        {cr.rows.map((row: unknown[], ri: number) => (
                                          <tr key={ri} className="border-b border-border/40">
                                            {row.map((val: unknown, ci: number) => (
                                              <td key={ci} className="p-1">{String(val ?? '')}</td>
                                            ))}
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </div>
                                )}
                                {cr.type === 'number' && (
                                  <div className="text-lg font-bold text-primary">{Number(cr.value).toLocaleString()}</div>
                                )}
                                {cr.type === 'text' && (
                                  <div className="text-xs whitespace-pre-line">{String(cr.value)}</div>
                                )}
                                {cr.type === 'error' && (
                                  <div className="text-xs text-red-500">Error: {String(cr.value)}</div>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                        );
                      })}
                      {chatLoading && (
                        <div className="flex justify-start">
                          <div className="bg-muted rounded-lg p-3">
                            <Loader2 className="h-4 w-4 animate-spin" />
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </ScrollArea>
                <div className="flex gap-2">
                  <input
                    type="text"
                    value={chatInput}
                    onChange={(e) => setChatInput(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleChatSend(); } }}
                    placeholder="Ask anything about your data..."
                    className="flex-1 rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    disabled={chatLoading}
                  />
                  <Button onClick={handleChatSend} disabled={chatLoading || !chatInput.trim()} size="icon">
                    <Send className="h-4 w-4" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          </TabsContent>
        </Tabs>
      </main>
    </div>
  );
}
