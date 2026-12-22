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

export type SystemMetrics = {
  status: "healthy" | "degraded" | "unknown";
  cpu_percent: number | null;
  temperature_c: number | null;
  memory: { total_bytes: number; used_bytes: number; used_percent: number } | null;
  root_disk: { total_bytes: number; used_bytes: number; used_percent: number | null } | null;
  uptime_seconds: number | null;
  load_average: number[] | null;
  power: {
    available: boolean; raw: string | null;
    undervoltage_now: boolean; undervoltage_occurred: boolean;
    throttling_now: boolean; throttling_occurred: boolean;
    frequency_capped_now: boolean; frequency_capped_occurred: boolean;
    soft_temp_limit_now: boolean; soft_temp_limit_occurred: boolean;
  } | null;
  warnings: string[];
};
