import { LEVEL_INFO } from "../format.js";

export default function StatusBadge({ level, large = false }) {
  const info = LEVEL_INFO[level] || LEVEL_INFO.unknown;
  return (
    <span className={`badge badge-${level || "unknown"}${large ? " badge-large" : ""}`}>
      <span aria-hidden="true" className="badge-icon">{info.icon}</span>
      {info.label}
    </span>
  );
}
