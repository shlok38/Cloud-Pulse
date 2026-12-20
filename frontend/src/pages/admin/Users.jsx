import { useState } from "react";
import { api } from "../../api.js";
import { useAuth } from "../../auth/AuthContext.jsx";
import { formatDateTime } from "../../format.js";
import { useLoader, usePolling } from "../../hooks.js";

export default function Users() {
  const { user: me } = useAuth();
  const [users, loadUsers] = useLoader(() => api.users(), []);
  const [query, setQuery] = useState("");
  const [message, setMessage] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [confirmId, setConfirmId] = useState(null);
  usePolling([loadUsers], 30000);

  async function run(id, fn, success) {
    setBusyId(id);
    setMessage(null);
    try {
      await fn();
      setMessage({ type: "ok", text: success });
      await loadUsers();
    } catch (err) {
      setMessage({ type: "error", text: err.message });
    } finally {
      setBusyId(null);
      setConfirmId(null);
    }
  }

  const list = (users.data?.users || []).filter((u) =>
    `${u.full_name} ${u.email}`.toLowerCase().includes(query.trim().toLowerCase())
  );
  const total = users.data?.users?.length || 0;
  const admins = (users.data?.users || []).filter((u) => u.role === "admin").length;
  const disabled = (users.data?.users || []).filter((u) => !u.is_active).length;

  return (
    <div className="page-stack">
      <div className="stat-row">
        <div className="stat card"><span className="stat-label">Total users</span><strong>{total}</strong></div>
        <div className="stat card"><span className="stat-label">Administrators</span><strong>{admins}</strong></div>
        <div className="stat card"><span className="stat-label">Disabled</span><strong>{disabled}</strong></div>
      </div>

      <section className="card">
        <div className="section-head">
          <h2>All users</h2>
          <input className="search" type="search" placeholder="Search name or email…" value={query}
                 onChange={(e) => setQuery(e.target.value)} aria-label="Search users" />
        </div>
        {message && <div className={`alert ${message.type === "ok" ? "alert-ok" : "alert-error"}`}>{message.text}</div>}
        {users.error && <p className="error">Could not load users: {users.error}</p>}
        {users.loading && !users.data && <p className="muted">Loading users…</p>}
        {users.data && list.length === 0 && <p className="muted">No users match “{query}”.</p>}
        {list.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Email</th>
                  <th>Role</th>
                  <th>Status</th>
                  <th>Joined</th>
                  <th>Last sign-in</th>
                  <th aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {list.map((u) => {
                  const self = u.id === me?.id;
                  const busy = busyId === u.id;
                  return (
                    <tr key={u.id}>
                      <td><strong>{u.full_name}</strong>{self && <span className="you-tag">You</span>}</td>
                      <td>{u.email}</td>
                      <td>
                        <select value={u.role} disabled={self || busy} aria-label={`Role for ${u.email}`}
                                onChange={(e) => run(u.id, () => api.updateUser(u.id, { role: e.target.value }),
                                                     `${u.email} is now ${e.target.value === "admin" ? "an admin" : "a user"}.`)}>
                          <option value="user">User</option>
                          <option value="admin">Admin</option>
                        </select>
                      </td>
                      <td>
                        <span className={`pill ${u.is_active ? "pill-ok" : "pill-off"}`}>
                          {u.is_active ? "Active" : "Disabled"}
                        </span>
                      </td>
                      <td>{formatDateTime(u.created_at)}</td>
                      <td>{u.last_login_at ? formatDateTime(u.last_login_at) : <span className="muted">Never</span>}</td>
                      <td className="row-actions">
                        {!self && (
                          <>
                            <button type="button" className="btn btn-secondary btn-sm" disabled={busy}
                                    onClick={() => run(u.id, () => api.updateUser(u.id, { is_active: !u.is_active }),
                                                       `${u.email} ${u.is_active ? "disabled" : "enabled"}.`)}>
                              {u.is_active ? "Disable" : "Enable"}
                            </button>
                            {confirmId === u.id ? (
                              <>
                                <button type="button" className="btn btn-danger btn-sm" disabled={busy}
                                        onClick={() => run(u.id, () => api.deleteUser(u.id), `${u.email} deleted.`)}>
                                  Confirm delete
                                </button>
                                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setConfirmId(null)}>
                                  Cancel
                                </button>
                              </>
                            ) : (
                              <button type="button" className="btn btn-ghost btn-sm danger-text" disabled={busy}
                                      onClick={() => setConfirmId(u.id)}>
                                Delete
                              </button>
                            )}
                          </>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <p className="muted small">
          You can't change your own role, disable or delete yourself, or remove the last active administrator.
          Role changes take effect immediately.
        </p>
      </section>
    </div>
  );
}
