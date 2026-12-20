import { Link } from "react-router-dom";

export function LogoMark({ size = 28 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="8" fill="var(--brand)" />
      <path
        d="M5 17h5l2.5-6 4 12 3-8 1.8 2H27"
        fill="none"
        stroke="#fff"
        strokeWidth="2.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export default function Logo({ to = "/", size = 28 }) {
  return (
    <Link to={to} className="logo" aria-label="CloudPulse home">
      <LogoMark size={size} />
      <span>CloudPulse</span>
    </Link>
  );
}
