import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../auth/AuthContext.jsx";
import GoogleButton from "../components/GoogleButton.jsx";
import AuthLayout from "./AuthLayout.jsx";

// Messages for ?error=... set by the Google sign-in callback.
const GOOGLE_ERRORS = {
  google_not_configured: "Sign in with Google isn't set up on this server yet.",
  google_cancelled: "Google sign-in was cancelled.",
  google_state: "Your Google sign-in session expired. Please try again.",
  google_failed: "Google sign-in failed. Please try again.",
  google_unverified: "Your Google account's email address isn't verified.",
  signup_disabled: "New accounts are disabled. Ask an administrator to create one for you.",
  account_disabled: "This account has been disabled by an administrator.",
};

export default function Login() {
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState(GOOGLE_ERRORS[params.get("error")] || null);
  const [busy, setBusy] = useState(false);
  const [googleOn, setGoogleOn] = useState(false);

  useEffect(() => {
    api.providers().then((p) => setGoogleOn(Boolean(p.google))).catch(() => setGoogleOn(false));
  }, []);
  const next = location.state?.from || "/app";

  async function submit(e) {
    e.preventDefault();
    setError(null);
    if (!email.trim() || !password) {
      setError("Enter your email and password.");
      return;
    }
    setBusy(true);
    try {
      await login(email.trim(), password);
      navigate(next, { replace: true });
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <AuthLayout
      title="Welcome back"
      subtitle="Sign in to your CloudPulse account."
      footer={<>New to CloudPulse? <Link to="/signup">Create an account</Link></>}
    >
      {error && <div className="alert alert-error" role="alert">{error}</div>}
      <GoogleButton next={next} />
      <form className="form" onSubmit={submit} noValidate>
        <label className="field">
          <span>Email</span>
          <input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)}
                 placeholder="you@example.com" autoFocus />
        </label>
        <label className="field">
          <span className="label-row">Password <Link to="/forgot-password" className="small">Forgot password?</Link></span>
          <div className="input-with-action">
            <input type={showPassword ? "text" : "password"} autoComplete="current-password" value={password}
                   onChange={(e) => setPassword(e.target.value)} placeholder="Your password" />
            <button type="button" className="input-action" onClick={() => setShowPassword((s) => !s)}>
              {showPassword ? "Hide" : "Show"}
            </button>
          </div>
        </label>
        <button type="submit" className="btn btn-primary btn-block" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      {googleOn && <p className="muted small center">Signed up with Google? Use “Continue with Google” instead.</p>}
      <p className="muted small center"><Link to="/">← Back to home</Link></p>
    </AuthLayout>
  );
}
