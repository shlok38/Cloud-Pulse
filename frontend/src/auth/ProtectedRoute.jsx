import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "./AuthContext.jsx";

export function FullPageLoader() {
  return (
    <div className="center-screen">
      <div className="spinner" aria-label="Loading" />
    </div>
  );
}

// Signed-out visitors go to /login (and come back afterwards). Non-admins can't open admin pages.
export default function ProtectedRoute({ adminOnly = false, children }) {
  const { user, ready } = useAuth();
  const location = useLocation();
  if (!ready) return <FullPageLoader />;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (adminOnly && user.role !== "admin") return <Navigate to="/app" replace />;
  return children;
}

// For /login and /signup: signed-in users go straight to the app.
export function GuestOnly({ children }) {
  const { user, ready } = useAuth();
  if (!ready) return <FullPageLoader />;
  if (user) return <Navigate to="/app" replace />;
  return children;
}
