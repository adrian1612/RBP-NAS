export type Drive = {
  name: string | null; path: string | null; size_bytes: number | null;
  filesystem: string | null; label: string | null; uuid: string | null;
  mountpoints: string[]; transport: string | null; removable: boolean;
  read_only: boolean; model: string | null; serial: string | null;
  status: "mounted" | "unmounted" | "protected" | string;
};
export type Registration = {
  uuid: string; name: string; filesystem: string | null;
  label: string | null; model: string | null; created_at: string;
  share_enabled?: boolean; share_name?: string;
};
