import { Navigate, Outlet, Route, Routes } from "react-router-dom";
import ProtectedRoute, { GuestOnly } from "./auth/ProtectedRoute.jsx";
import AppLayout from "./layouts/AppLayout.jsx";
import Audit from "./pages/admin/Audit.jsx";
import Hosts from "./pages/admin/Hosts.jsx";
import Websites from "./pages/app/Websites.jsx";
import System from "./pages/admin/System.jsx";
import Thresholds from "./pages/admin/Thresholds.jsx";
import Users from "./pages/admin/Users.jsx";
import AlertsPage from "./pages/app/AlertsPage.jsx";
import Overview from "./pages/app/Overview.jsx";
import MyServers from "./pages/app/MyServers.jsx";
import Rules from "./pages/app/Rules.jsx";
import Settings from "./pages/app/Settings.jsx";
import ForgotPassword from "./pages/ForgotPassword.jsx";
import ResetPassword from "./pages/ResetPassword.jsx";
import Landing from "./pages/Landing.jsx";
import Login from "./pages/Login.jsx";
import NotFound from "./pages/NotFound.jsx";
import Signup from "./pages/Signup.jsx";

export default function App() {
  return (
    <Routes>
      {/* Public */}
      <Route path="/" element={<Landing />} />
      <Route path="/login" element={<GuestOnly><Login /></GuestOnly>} />
      <Route path="/signup" element={<GuestOnly><Signup /></GuestOnly>} />
      <Route path="/forgot-password" element={<GuestOnly><ForgotPassword /></GuestOnly>} />
      <Route path="/reset-password" element={<ResetPassword />} />

      {/* Signed-in users */}
      <Route element={<ProtectedRoute><AppLayout /></ProtectedRoute>}>
        <Route path="/app" element={<Overview />} />
        <Route path="/app/alerts" element={<AlertsPage />} />
        <Route path="/app/websites" element={<Websites />} />
        <Route path="/app/rules" element={<Rules />} />
        <Route path="/app/servers" element={<MyServers />} />
        <Route path="/app/settings" element={<Settings />} />

        {/* Administrators only */}
        <Route path="/admin" element={<ProtectedRoute adminOnly><Outlet /></ProtectedRoute>}>
          <Route index element={<Navigate to="/admin/users" replace />} />
          <Route path="users" element={<Users />} />
          <Route path="hosts" element={<Hosts />} />
          <Route path="thresholds" element={<Thresholds />} />
          <Route path="audit" element={<Audit />} />
          <Route path="system" element={<System />} />
        </Route>
      </Route>

      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
