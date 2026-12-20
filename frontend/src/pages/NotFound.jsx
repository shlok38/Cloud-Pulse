import { Link } from "react-router-dom";
import Logo from "../components/Logo.jsx";

export default function NotFound() {
  return (
    <div className="center-screen not-found">
      <Logo />
      <h1>Page not found</h1>
      <p className="muted">The page you are looking for doesn't exist.</p>
      <Link to="/" className="btn btn-primary">Go home</Link>
    </div>
  );
}
