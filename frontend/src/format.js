export const METRIC_LABELS = {
  cpu_percent: "CPU usage",
  memory_percent: "Memory usage",
  disk_percent: "Disk usage (/)",
  network_bytes_per_sec: "Network throughput",
  website_down: "Website down",
};

export const METRIC_ORDER = ["cpu_percent", "memory_percent", "disk_percent", "network_bytes_per_sec"];

export function formatValue(value, unit) {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  if (unit === "percent") return `${value.toFixed(1)} %`;
  if (unit === "bytes_per_second") return formatBytesPerSec(value);
  if (unit === "status") return value > 0 ? `HTTP ${value}` : "no response";
  return String(value);
}

export function formatBytesPerSec(v) {
  const units = ["B/s", "KB/s", "MB/s", "GB/s"];
  let i = 0;
  let n = v;
  while (n >= 1000 && i < units.length - 1) {
    n /= 1000;
    i += 1;
  }
  return `${n.toFixed(n < 10 && i > 0 ? 2 : 1)} ${units[i]}`;
}

export function unitLabel(unit) {
  return unit === "percent" ? "%" : unit === "bytes_per_second" ? "bytes/s" : unit;
}

export function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleTimeString();
}

export function formatDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "—" : d.toLocaleString();
}

// Status words + icons so health is never communicated by color alone.
export const LEVEL_INFO = {
  ok: { label: "OK", icon: "✓" },
  healthy: { label: "Healthy", icon: "✓" },
  warning: { label: "Warning", icon: "!" },
  critical: { label: "Critical", icon: "✕" },
  unknown: { label: "Unknown", icon: "?" },
};
