import { backend } from "@/api/backend";

export interface RulesetSummary {
  name: string;
  version: string;
  description?: string;
}

export interface RulesetDetail {
  name: string;
  version: string;
  rules_file: string;
  rules: Record<string, unknown>;
}

export async function listRulesets(): Promise<RulesetSummary[]> {
  const res = await backend.get("/metrics/rulesets");
  return (res.data?.rulesets ?? []) as RulesetSummary[];
}

export async function getRuleset(name: string): Promise<RulesetDetail> {
  const res = await backend.get(`/metrics/rulesets/${encodeURIComponent(name)}`);
  return res.data as RulesetDetail;
}

export async function saveRuleset(
  name: string,
  rules: Record<string, unknown>
): Promise<RulesetDetail> {
  const res = await backend.put(`/metrics/rulesets/${encodeURIComponent(name)}`, { rules });
  return res.data as RulesetDetail;
}