// src/api/upload.ts
import { backend } from "@/api/backend";

export interface UploadResponse {
  job_id: string;
  message: string;
}

export interface TableInfo {
  name: string;
  filename: string | null;
  rows: number;
  columns: string[];
  primary: boolean;
  file_size?: number | null;
}

export interface TableRelationship {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  confidence: number;
  reason: string;
  confirmed: boolean | null;
}

export interface MultiUploadResponse extends UploadResponse {
  tables: TableInfo[];
  relationships: TableRelationship[];
}

export type RelationshipDecision = Pick<
  TableRelationship,
  "from_table" | "from_column" | "to_table" | "to_column"
> & { confirmed: boolean };

const SINGLE_TABLE_EXTENSIONS = [".csv", ".xlsx", ".xls"];

export async function uploadFile(file: File): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append("file", file);

  const res = await backend.post("/upload", formData, {
    headers: {
      "Content-Type": "multipart/form-data",
    },
  });

  return res.data;
}

// Single plain tables keep using the legacy /upload endpoint; multiple files,
// folders and .zip archives go through the multi-table endpoint.
export async function uploadFiles(
  files: File[]
): Promise<UploadResponse | MultiUploadResponse> {
  if (
    files.length === 1 &&
    SINGLE_TABLE_EXTENSIONS.some((ext) => files[0].name.toLowerCase().endsWith(ext))
  ) {
    return uploadFile(files[0]);
  }

  const formData = new FormData();
  files.forEach((file) => {
    formData.append("files", file, file.webkitRelativePath || file.name);
  });

  const res = await backend.post("/upload/multi", formData, {
    headers: {
      "Content-Type": "multipart/form-data",
    },
  });

  return res.data;
}

export async function updateRelationships(
  jobId: string,
  relationships: RelationshipDecision[]
): Promise<MultiUploadResponse> {
  const res = await backend.put(`/upload/jobs/${jobId}/relationships`, {
    relationships,
  });
  return res.data;
}
