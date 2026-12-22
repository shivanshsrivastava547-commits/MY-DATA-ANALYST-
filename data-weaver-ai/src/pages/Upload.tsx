import { useState, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { Upload, Database, FileSpreadsheet, Loader2, Check, AlertCircle } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { useToast } from '@/hooks/use-toast';
import { Navbar } from '@/components/layout/Navbar';
import { uploadFiles, updateRelationships } from '@/api/upload';
import type { MultiUploadResponse, TableInfo, TableRelationship } from '@/api/upload';
import { Checkbox } from '@/components/ui/checkbox';
import { startAnalysis } from '@/api/analyze';
import { getJobStatus } from '@/api/status';
import { backend } from '@/api/backend';
import { getUserId } from '@/lib/sessionUtils';
import { useAuth } from '@/hooks/useAuth';

const VALID_EXTENSIONS = ['.csv', '.xlsx', '.xls', '.zip'];
const VALID_MIME_TYPES = [
  'text/csv',
  'application/vnd.ms-excel',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  'application/zip',
  'application/x-zip-compressed',
];
const MAX_FILE_SIZE_MB = 50;
const FOLDER_INPUT_PROPS = {
  webkitdirectory: '',
  directory: '',
} as unknown as React.InputHTMLAttributes<HTMLInputElement>;

const relationshipKey = (
  rel: Pick<TableRelationship, 'from_table' | 'from_column' | 'to_table' | 'to_column'>
) => `${rel.from_table}.${rel.from_column}->${rel.to_table}.${rel.to_column}`;

interface PendingReview {
  jobId: string;
  tables: TableInfo[];
  relationships: TableRelationship[];
  sourceName: string;
}

export default function UploadPage() {
  const [isDragging, setIsDragging] = useState(false);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [pendingReview, setPendingReview] = useState<PendingReview | null>(null);
  const [relationshipChoices, setRelationshipChoices] = useState<Record<string, boolean>>({});
  const [manualRel, setManualRel] = useState({
    from_table: '',
    from_column: '',
    to_table: '',
    to_column: '',
  });
  const [isUploading, setIsUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [dbType, setDbType] = useState('postgresql');
  const [connectionString, setConnectionString] = useState('');
  const [isConnecting, setIsConnecting] = useState(false);
  const [tables, setTables] = useState<string[]>([]);
  const [selectedTable, setSelectedTable] = useState<string>('');
  const { toast } = useToast();
  const navigate = useNavigate();
  const { user } = useAuth();

  const isValidFile = useCallback((file: File) => {
    const lower = file.name.toLowerCase();
    const isSupported =
      VALID_MIME_TYPES.includes(file.type) || VALID_EXTENSIONS.some((ext) => lower.endsWith(ext));
    if (!isSupported) return false;
    if (file.size > MAX_FILE_SIZE_MB * 1024 * 1024) {
      toast({
        title: 'File too large',
        description: `Maximum file size is ${MAX_FILE_SIZE_MB} MB. ${file.name} is ${(file.size / 1024 / 1024).toFixed(1)} MB.`,
        variant: 'destructive',
      });
      return false;
    }
    return true;
  }, [toast]);

  const selectFiles = useCallback((incoming: FileList | File[] | null) => {
    const list = Array.from(incoming ?? []).filter(
      (file) => !file.name.startsWith('.') && isValidFile(file)
    );
    if (!list.length) {
      toast({
        title: 'Invalid file type',
        description: 'Please upload CSV, Excel, or ZIP files.',
        variant: 'destructive',
      });
      return;
    }
    setSelectedFiles(list);
    setPendingReview(null);
  }, [isValidFile, toast]);

  const handleDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(true);
  }, []);

  const handleDragLeave = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
  }, []);

  const handleDrop = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    selectFiles(e.dataTransfer.files);
  }, [selectFiles]);

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    selectFiles(e.target.files);
    e.target.value = '';
  };

  const startAnalysisForJob = async (jobId: string, sourceName: string) => {
    const scopedUserId = getUserId(user?.id, user?.email ?? null);
    const analysisRes = await startAnalysis(jobId, scopedUserId);
    setUploadProgress(100);
    toast({
      title: 'File uploaded successfully!',
      description: 'Starting analysis...',
    });
    navigate(`/analysis/${analysisRes.analysis_id}`, {
      state: {
        sourceName,
        jobId,
      },
    });
  };

  const handleUpload = async () => {
    if (!selectedFiles.length) return;

    const sourceName =
      selectedFiles.length === 1
        ? selectedFiles[0].name
        : `${selectedFiles[0].name} +${selectedFiles.length - 1} more`;
    setIsUploading(true);
    setUploadProgress(0);
    setPendingReview(null);

    const progressInterval = setInterval(() => {
      setUploadProgress((prev) => Math.min(prev + 5, 90));
    }, 300);

    try {
      // Step 1: upload file(s) to backend
      const uploadRes = await uploadFiles(selectedFiles);
      const jobId = uploadRes.job_id;

      // Step 2: poll job status until files are parsed
      let attempts = 0;
      let jobDone = false;
      while (attempts < 120 && !jobDone) { // up to ~60s
        const status = await getJobStatus(jobId);
        setUploadProgress(status.progress);

        if (status.status === 'completed') {
          jobDone = true;
          break;
        }
        if (status.status === 'failed') {
          throw new Error('File processing failed');
        }

        await new Promise((resolve) => setTimeout(resolve, 500));
        attempts += 1;
      }

      if (!jobDone) {
        throw new Error('File processing timed out');
      }

      // Multi-table uploads pause here so the user can confirm inferred links.
      const multi = uploadRes as Partial<MultiUploadResponse>;
      if (multi.relationships && multi.relationships.length > 0) {
        clearInterval(progressInterval);
        setUploadProgress(100);
        setRelationshipChoices(
          Object.fromEntries(
            multi.relationships.map((rel) => [relationshipKey(rel), rel.confirmed !== false])
          )
        );
        setPendingReview({
          jobId,
          tables: multi.tables ?? [],
          relationships: multi.relationships,
          sourceName,
        });
        toast({
          title: 'Tables uploaded',
          description: 'Review the detected table relationships to continue.',
        });
        return;
      }

      await startAnalysisForJob(jobId, sourceName);
    } catch (error) {
      clearInterval(progressInterval);
      toast({
        title: 'Upload failed',
        description: error instanceof Error ? error.message : 'An error occurred',
        variant: 'destructive',
      });
    } finally {
      clearInterval(progressInterval);
      setIsUploading(false);
    }
  };

  const handleConfirmRelationships = async () => {
    if (!pendingReview) return;
    setIsUploading(true);
    try {
      await updateRelationships(
        pendingReview.jobId,
        pendingReview.relationships.map((rel) => ({
          from_table: rel.from_table,
          from_column: rel.from_column,
          to_table: rel.to_table,
          to_column: rel.to_column,
          confirmed: relationshipChoices[relationshipKey(rel)] ?? true,
        }))
      );
      await startAnalysisForJob(pendingReview.jobId, pendingReview.sourceName);
    } catch (error) {
      toast({
        title: 'Could not start analysis',
        description: error instanceof Error ? error.message : 'An error occurred',
        variant: 'destructive',
      });
    } finally {
      setIsUploading(false);
    }
  };

  const addManualRelationship = () => {
    if (!pendingReview) return;
    const { from_table, from_column, to_table, to_column } = manualRel;
    if (!from_table || !from_column || !to_table || !to_column) {
      toast({
        title: 'Incomplete relationship',
        description: 'Choose both tables and both columns for the custom link.',
        variant: 'destructive',
      });
      return;
    }
    if (from_table === to_table) {
      toast({
        title: 'Invalid relationship',
        description: 'Self-referencing links are not supported.',
        variant: 'destructive',
      });
      return;
    }
    const nextRel: TableRelationship = {
      from_table,
      from_column,
      to_table,
      to_column,
      confidence: 1,
      reason: 'Added manually',
      confirmed: true,
    };
    const key = relationshipKey(nextRel);
    if (pendingReview.relationships.some((rel) => relationshipKey(rel) === key)) {
      setRelationshipChoices((prev) => ({ ...prev, [key]: true }));
      toast({ title: 'Relationship already exists', description: 'It has been marked as accepted.' });
      return;
    }
    setPendingReview({
      ...pendingReview,
      relationships: [...pendingReview.relationships, nextRel],
    });
    setRelationshipChoices((prev) => ({ ...prev, [key]: true }));
    setManualRel({ from_table: '', from_column: '', to_table: '', to_column: '' });
  };

  const handleDatabaseConnect = async () => {
    if (!connectionString) return;

    setIsConnecting(true);

    try {
      const res = await backend.post('/connect-db', {
        connection_string: connectionString,
        db_type: dbType,
      });

      const tablesList = (res.data?.tables as string[]) || [];
      setTables(tablesList);
      toast({
        title: 'Connected successfully!',
        description: tablesList.length ? `Found ${tablesList.length} tables` : (res.data?.message || 'Connection validated.'),
      });
    } catch (error) {
      toast({
        title: 'Connection failed',
        description: error instanceof Error ? error.message : 'An error occurred',
        variant: 'destructive',
      });
    } finally {
      setIsConnecting(false);
    }
  };

  return (
    <div className="min-h-screen bg-background">
      <Navbar />
      <main className="container py-12">
        <div className="max-w-3xl mx-auto">
          <div className="text-center mb-10">
            <h1 className="text-3xl font-bold mb-2">Upload Your Data</h1>
            <p className="text-muted-foreground">
              Upload a file or connect to a database to start your analysis
            </p>
          </div>

          <Tabs defaultValue="file" className="space-y-6">
            <TabsList className="grid w-full grid-cols-2">
              <TabsTrigger value="file" className="flex items-center gap-2">
                <FileSpreadsheet className="h-4 w-4" />
                File Upload
              </TabsTrigger>
              <TabsTrigger value="database" className="flex items-center gap-2">
                <Database className="h-4 w-4" />
                Database
              </TabsTrigger>
            </TabsList>

            <TabsContent value="file">
              <Card>
                <CardHeader>
                  <CardTitle>Upload CSV, Excel, or ZIP Files</CardTitle>
                  <CardDescription>
                    Drag and drop one or more files, browse a folder, or upload a .zip archive.
                    Supports .csv, .xlsx, .xls, and .zip formats.
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-6">
                  {/* Drop zone */}
                  <div
                    onDragOver={handleDragOver}
                    onDragLeave={handleDragLeave}
                    onDrop={handleDrop}
                    className={`
                      relative rounded-xl border-2 border-dashed p-12 transition-all duration-200 text-center
                      ${isDragging ? 'border-primary bg-primary/5' : 'border-border hover:border-primary/50'}
                      ${selectedFiles.length > 0 ? 'border-success bg-success/5' : ''}
                    `}
                  >
                    {selectedFiles.length > 0 ? (
                      <div className="space-y-4">
                        <div className="mx-auto flex h-16 w-16 items-center justify-center rounded-full bg-success/10">
                          <Check className="h-8 w-8 text-success" />
                        </div>
                        <div>
                          <p className="font-medium">
                            {selectedFiles.length === 1
                              ? selectedFiles[0].name
                              : `${selectedFiles.length} files selected`}
                          </p>
                          {selectedFiles.length > 1 ? (
                            <ul className="text-sm text-muted-foreground mt-1 max-h-24 overflow-y-auto">
                              {selectedFiles.map((file, index) => (
                                <li key={`${file.name}-${index}`}>
                                  {file.name} · {(file.size / 1024 / 1024).toFixed(2)} MB
                                </li>
                              ))}
                            </ul>
                          ) : (
                            <p className="text-sm text-muted-foreground">
                              {(selectedFiles[0].size / 1024 / 1024).toFixed(2)} MB
                            </p>
                          )}
                        </div>
                        <Button
                          variant="outline"
                          onClick={() => {
                            setSelectedFiles([]);
                            setPendingReview(null);
                          }}
                        >
                          Choose Different Files
                        </Button>
                      </div>
                    ) : (
                      <>
                        <div className="mx-auto flex h-16 w-16 items-center justify-center rounded-full bg-muted">
                          <Upload className="h-8 w-8 text-muted-foreground" />
                        </div>
                        <div className="mt-4">
                          <p className="font-medium">
                            {isDragging ? 'Drop your files here' : 'Drag and drop your files here'}
                          </p>
                          <p className="text-sm text-muted-foreground mt-1">or</p>
                        </div>
                        <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
                          <Button variant="outline" asChild>
                            <label>
                              Browse Files
                              <input
                                type="file"
                                className="sr-only"
                                accept=".csv,.xlsx,.xls,.zip"
                                multiple
                                onChange={handleFileSelect}
                              />
                            </label>
                          </Button>
                          <Button variant="outline" asChild>
                            <label>
                              Browse Folder
                              <input
                                type="file"
                                className="sr-only"
                                multiple
                                onChange={handleFileSelect}
                                {...FOLDER_INPUT_PROPS}
                              />
                            </label>
                          </Button>
                        </div>
                      </>
                    )}
                  </div>

                  {/* Progress bar */}
                  {isUploading && (
                    <div className="space-y-2">
                      <div className="flex justify-between text-sm">
                        <span>Uploading...</span>
                        <span>{uploadProgress}%</span>
                      </div>
                      <div className="h-2 rounded-full bg-muted overflow-hidden">
                        <div
                          className="h-full gradient-primary transition-all duration-300"
                          style={{ width: `${uploadProgress}%` }}
                        />
                      </div>
                    </div>
                  )}

                  {!pendingReview && (
                    <Button
                      className="w-full gradient-primary"
                      size="lg"
                      disabled={!selectedFiles.length || isUploading}
                      onClick={handleUpload}
                    >
                      {isUploading ? (
                        <>
                          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                          Uploading...
                        </>
                      ) : (
                        'Start Analysis'
                      )}
                    </Button>
                  )}

                  {pendingReview && (
                    <div className="space-y-4 rounded-xl border p-4 text-left">
                      <div>
                        <h3 className="font-medium">Confirm table relationships</h3>
                        <p className="text-sm text-muted-foreground">
                          {pendingReview.tables.length} tables detected:{' '}
                          {pendingReview.tables.map((table) => table.name).join(', ')}. Keep the
                          inferred foreign-key links you want the analysis to use.
                        </p>
                      </div>
                      <div className="space-y-2">
                        {pendingReview.relationships.map((rel) => {
                          const key = relationshipKey(rel);
                          const accepted = relationshipChoices[key] ?? true;
                          return (
                            <div key={key} className="flex items-start justify-between gap-2 rounded-md border border-border/50 p-2 text-sm">
                              <label className="flex flex-1 cursor-pointer items-start gap-2">
                                <Checkbox
                                  checked={accepted}
                                  onCheckedChange={(checked) =>
                                    setRelationshipChoices((prev) => ({
                                      ...prev,
                                      [key]: checked === true,
                                    }))
                                  }
                                />
                                <span>
                                  <span className="font-mono">
                                    {rel.from_table}.{rel.from_column}
                                  </span>
                                  {' -> '}
                                  <span className="font-mono">
                                    {rel.to_table}.{rel.to_column}
                                  </span>
                                  <span className="text-muted-foreground">
                                    {' '}({rel.reason === 'Added manually' ? 'manual' : `${Math.round(rel.confidence * 100)}% match`})
                                  </span>
                                </span>
                              </label>
                              <Button
                                type="button"
                                size="sm"
                                variant={accepted ? 'outline' : 'destructive'}
                                onClick={() =>
                                  setRelationshipChoices((prev) => ({ ...prev, [key]: !accepted }))
                                }
                              >
                                {accepted ? 'Reject' : 'Accept'}
                              </Button>
                            </div>
                          );
                        })}
                      </div>

                      <div className="rounded-lg border border-dashed p-3 space-y-2">
                        <p className="text-sm font-medium">Add custom relationship</p>
                        <div className="grid grid-cols-2 gap-2">
                          <Select
                            value={manualRel.from_table}
                            onValueChange={(value) => setManualRel((prev) => ({
                              ...prev, from_table: value, from_column: '',
                            }))}
                          >
                            <SelectTrigger><SelectValue placeholder="From table" /></SelectTrigger>
                            <SelectContent>
                              {pendingReview.tables.map((table) => (
                                <SelectItem key={table.name} value={table.name}>{table.name}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <Select
                            value={manualRel.from_column}
                            onValueChange={(value) => setManualRel((prev) => ({ ...prev, from_column: value }))}
                            disabled={!manualRel.from_table}
                          >
                            <SelectTrigger><SelectValue placeholder="From column" /></SelectTrigger>
                            <SelectContent>
                              {(pendingReview.tables.find((table) => table.name === manualRel.from_table)?.columns || []).map((column) => (
                                <SelectItem key={column} value={column}>{column}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <Select
                            value={manualRel.to_table}
                            onValueChange={(value) => setManualRel((prev) => ({
                              ...prev, to_table: value, to_column: '',
                            }))}
                          >
                            <SelectTrigger><SelectValue placeholder="To table" /></SelectTrigger>
                            <SelectContent>
                              {pendingReview.tables.map((table) => (
                                <SelectItem key={table.name} value={table.name}>{table.name}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                          <Select
                            value={manualRel.to_column}
                            onValueChange={(value) => setManualRel((prev) => ({ ...prev, to_column: value }))}
                            disabled={!manualRel.to_table}
                          >
                            <SelectTrigger><SelectValue placeholder="To column" /></SelectTrigger>
                            <SelectContent>
                              {(pendingReview.tables.find((table) => table.name === manualRel.to_table)?.columns || []).map((column) => (
                                <SelectItem key={column} value={column}>{column}</SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                        <Button type="button" variant="outline" size="sm" onClick={addManualRelationship}>
                          Add relationship
                        </Button>
                      </div>
                      <Button
                        className="w-full gradient-primary"
                        size="lg"
                        disabled={isUploading}
                        onClick={handleConfirmRelationships}
                      >
                        {isUploading ? (
                          <>
                            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                            Starting...
                          </>
                        ) : (
                          'Confirm & Start Analysis'
                        )}
                      </Button>
                    </div>
                  )}
                </CardContent>
              </Card>
            </TabsContent>

            <TabsContent value="database">
              <Card>
                <CardHeader>
                  <CardTitle>Connect to Database</CardTitle>
                  <CardDescription>
                    Connect to your MySQL, PostgreSQL, or other databases.
                  </CardDescription>
                </CardHeader>
                <CardContent className="space-y-6">
                  <div className="space-y-4">
                    <div className="space-y-2">
                      <Label>Database Type</Label>
                      <Select value={dbType} onValueChange={setDbType}>
                        <SelectTrigger>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="postgresql">PostgreSQL</SelectItem>
                          <SelectItem value="mysql">MySQL</SelectItem>
                          <SelectItem value="sqlite">SQLite</SelectItem>
                          <SelectItem value="mssql">Microsoft SQL Server</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>

                    <div className="space-y-2">
                      <Label>Connection String</Label>
                      <Input
                        placeholder={`${dbType}://user:password@host:port/database`}
                        value={connectionString}
                        onChange={(e) => setConnectionString(e.target.value)}
                      />
                      <p className="text-xs text-muted-foreground flex items-center gap-1">
                        <AlertCircle className="h-3 w-3" />
                        Your connection string is sent securely to the analysis backend.
                      </p>
                    </div>
                  </div>

                  <Button
                    className="w-full gradient-primary"
                    size="lg"
                    disabled={!connectionString || isConnecting}
                    onClick={handleDatabaseConnect}
                  >
                    {isConnecting ? (
                      <>
                        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                        Connecting...
                      </>
                    ) : (
                      'Connect & Analyze'
                    )}
                  </Button>

                  {/* Tables list and selection */}
                  {tables.length > 0 && (
                    <div className="space-y-4">
                      <div className="space-y-2">
                        <Label>Select Table</Label>
                        <Select value={selectedTable} onValueChange={setSelectedTable}>
                          <SelectTrigger>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {tables.map((t) => (
                              <SelectItem key={t} value={t}>{t}</SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                      </div>

                      <Button
                        variant="outline"
                        disabled={!selectedTable}
                        onClick={async () => {
                          try {
                            const res = await backend.post('/connect-db/load-table', {
                              connection_string: connectionString,
                              db_type: dbType,
                              table: selectedTable,
                              limit: 10000,
                            });
                            const jobId = res.data?.job_id;
                            if (!jobId) throw new Error('No job_id returned');
                            const scopedUserId = getUserId(user?.id, user?.email ?? null);
                            const analyzeRes = await backend.post('/analyze', {
                              job_id: jobId,
                              user_id: scopedUserId,
                            });
                            const analysisId = analyzeRes.data?.analysis_id;
                            if (!analysisId) throw new Error('No analysis_id returned');
                            navigate(`/analysis/${analysisId}`);
                          } catch (error) {
                            toast({
                              title: 'Failed to analyze table',
                              description: error instanceof Error ? error.message : 'An error occurred',
                              variant: 'destructive',
                            });
                          }
                        }}
                      >
                        Analyze Selected Table
                      </Button>
                    </div>
                  )}
                </CardContent>
              </Card>
            </TabsContent>
          </Tabs>
        </div>
      </main>
    </div>
  );
}
