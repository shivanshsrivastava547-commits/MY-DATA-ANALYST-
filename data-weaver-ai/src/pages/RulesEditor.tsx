import { useEffect, useState } from "react";
import { Braces, Check, Loader2, RotateCcw, Save } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { Navbar } from "@/components/layout/Navbar";
import { useToast } from "@/hooks/use-toast";
import { getRuleset, listRulesets, saveRuleset, RulesetDetail, RulesetSummary } from "@/api/rules";

function errorMessage(error: unknown, fallback: string): string {
  const err = error as { response?: { data?: { detail?: string } }; message?: string };
  return err?.response?.data?.detail || err?.message || fallback;
}

export default function RulesEditor() {
  const { toast } = useToast();
  const [rulesets, setRulesets] = useState<RulesetSummary[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [detail, setDetail] = useState<RulesetDetail | null>(null);
  const [text, setText] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadList = async () => {
    try {
      const list = await listRulesets();
      setRulesets(list);
      if (!selected && list.length > 0) {
        setSelected(list[0].name);
      }
    } catch (err) {
      setError(errorMessage(err, "Could not load rulesets"));
    }
  };

  const loadRuleset = async (name: string) => {
    if (!name) return;
    setLoading(true);
    setError(null);
    setSavedAt(null);
    try {
      const data = await getRuleset(name);
      setDetail(data);
      setText(JSON.stringify(data.rules, null, 2));
    } catch (err) {
      setError(errorMessage(err, "Could not load ruleset"));
      setDetail(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadList();
  }, []);

  useEffect(() => {
    if (selected) loadRuleset(selected);
  }, [selected]);

  const handleSave = async () => {
    if (!detail) return;
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(text);
    } catch (err) {
      toast({
        title: "Invalid JSON",
        description: errorMessage(err, "Fix the JSON syntax before saving."),
        variant: "destructive",
      });
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const saved = await saveRuleset(selected || detail.rules_file.replace(/\.(yaml|yml|json)$/i, ""), parsed);
      setDetail(saved);
      setText(JSON.stringify(saved.rules, null, 2));
      setSavedAt(new Date().toLocaleTimeString());
      toast({ title: "Ruleset saved", description: `${saved.name}@${saved.version} (${saved.rules_file})` });
      await loadList();
    } catch (err) {
      setError(errorMessage(err, "Could not save ruleset"));
      toast({
        title: "Save failed",
        description: errorMessage(err, "Could not save ruleset"),
        variant: "destructive",
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="min-h-screen bg-background">
      <Navbar />
      <main className="container py-8">
        <div className="mb-6">
          <h1 className="text-3xl font-bold flex items-center gap-2">
            <Braces className="h-7 w-7 text-primary" /> Rules Editor
          </h1>
          <p className="text-muted-foreground mt-1">
            Edit declarative metric rulesets. Rules are validated before saving and apply to future metric runs.
          </p>
        </div>

        <Card>
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle>Metric ruleset</CardTitle>
              <CardDescription>
                Choose a ruleset, edit its JSON, and save. Required sections must remain present.
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Select value={selected} onValueChange={setSelected}>
                <SelectTrigger className="w-[220px]">
                  <SelectValue placeholder="Select ruleset" />
                </SelectTrigger>
                <SelectContent>
                  {rulesets.map((item) => (
                    <SelectItem key={item.name} value={item.name}>
                      {item.name} ({item.version})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button variant="outline" size="sm" onClick={() => setText(detail ? JSON.stringify(detail.rules, null, 2) : "")}>
                <RotateCcw className="mr-1 h-4 w-4" /> Reset
              </Button>
              <Button size="sm" onClick={handleSave} disabled={saving || !detail || loading}>
                {saving ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Save className="mr-1 h-4 w-4" />}
                Save
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            {detail && (
              <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
                <Badge variant="outline">{detail.rules_file}</Badge>
                <Badge variant="outline">{detail.name}@{detail.version}</Badge>
                {savedAt && (
                  <span className="inline-flex items-center gap-1 text-success">
                    <Check className="h-3 w-3" /> Saved {savedAt}
                  </span>
                )}
              </div>
            )}
            {error && (
              <div className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive">
                {error}
              </div>
            )}
            {loading ? (
              <div className="flex h-[520px] items-center justify-center text-muted-foreground">
                <Loader2 className="mr-2 h-5 w-5 animate-spin" /> Loading rules...
              </div>
            ) : (
              <Textarea
                value={text}
                onChange={(event) => setText(event.target.value)}
                spellCheck={false}
                className="h-[540px] font-mono text-xs leading-5"
                placeholder="Select a ruleset to load its JSON..."
              />
            )}
          </CardContent>
        </Card>
      </main>
    </div>
  );
}