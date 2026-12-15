import { useCallback, useEffect, useState } from "react";
import { api } from "./api.js";

const time = (t) => new Date(t * 1000).toLocaleTimeString();
const label = (s) => s.replaceAll("_", " ");

function Login({ onLogin, error }) {
  const [value, setValue] = useState("");
  return (
    <form className="login" onSubmit={(e) => { e.preventDefault(); onLogin(value.trim()); }}>
      <h1>KubeSentinel</h1>
      <label htmlFor="token">Operator token</label>
      <input id="token" type="password" value={value} autoFocus
             onChange={(e) => setValue(e.target.value)} />
      <button type="submit">Sign in</button>
      {error && <p className="error">{error}</p>}
    </form>
  );
}

function Approval({ incident, token, refresh }) {
  const [name, setName] = useState("");
  const [error, setError] = useState("");

  async function decide(approved) {
    try {
      await api(`/api/incidents/${incident.id}/decision`, token, {
        method: "POST", body: JSON.stringify({ approved, by: name.trim() }),
      });
      refresh();
    } catch (e) {
      setError(e.message);
    }
  }

  if (incident.decision) return <p>Decision recorded. Waiting for the controller.</p>;
  return (
    <div className="approval">
      <p><strong>Approval needed:</strong> {label(incident.approval.action)} on {incident.key}</p>
      <input placeholder="Your name" value={name} onChange={(e) => setName(e.target.value)} />
      <button disabled={!name.trim()} onClick={() => decide(true)}>Approve</button>
      <button className="secondary" disabled={!name.trim()} onClick={() => decide(false)}>Reject</button>
      {error && <p className="error">{error}</p>}
    </div>
  );
}

function Incident({ incident, token, refresh }) {
  const [open, setOpen] = useState(false);
  const { evidence } = incident;
  return (
    <article className="card">
      <button className="summary" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={`badge ${incident.status}`}>{label(incident.status)}</span>
        <span className="title">{incident.key}: {label(incident.category)}</span>
        <span className="muted">{incident.severity} severity, {time(incident.created_at)}</span>
      </button>
      <p className="muted">{incident.summary}</p>
      {incident.status === "awaiting_approval" &&
        <Approval incident={incident} token={token} refresh={refresh} />}
      {open && (
        <div>
          <h4>Timeline</h4>
          <ol>
            {incident.timeline.map((e, i) => (
              <li key={i}><time>{time(e.at)}</time> {e.message}</li>
            ))}
          </ol>
          <h4>Evidence from {evidence.pod} (revision {evidence.revision})</h4>
          {Object.entries(evidence.metrics).map(([k, v]) => <p key={k}>{label(k)}: {v}</p>)}
          <h5>Logs</h5>
          <pre>{evidence.logs || "No logs captured"}</pre>
          <h5>Events</h5>
          <pre>{evidence.events.join("\n") || "No events captured"}</pre>
        </div>
      )}
    </article>
  );
}

export default function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem("ks-token") || "");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [cluster, incidents] = await Promise.all([
        api("/api/cluster", token), api("/api/incidents", token),
      ]);
      setData({ cluster, incidents });
      setError("");
    } catch (e) {
      setError(e.message);
      if (e.status === 401) {
        sessionStorage.removeItem("ks-token");
        setToken("");
      }
    }
  }, [token]);

  useEffect(() => {
    if (!token) return undefined;
    refresh();
    const id = setInterval(refresh, 3000);
    return () => clearInterval(id);
  }, [token, refresh]);

  if (!token) {
    return <Login error={error} onLogin={(t) => { sessionStorage.setItem("ks-token", t); setToken(t); }} />;
  }
  if (!data) return <main><p>{error || "Loading..."}</p></main>;

  const { cluster, incidents } = data;
  const stale = Date.now() / 1000 - cluster.at > 60;
  const count = (status) => incidents.filter((i) => i.status === status).length;

  return (
    <main>
      <header>
        <h1>KubeSentinel</h1>
        <span className={stale ? "badge escalated" : "badge resolved"}>
          {stale ? "controller not reporting" : cluster.dry_run ? "dry run" : "controller live"}
        </span>
      </header>
      {error && <p className="error">{error}</p>}

      <section className="stats">
        <div className="card"><b>{cluster.deployments.filter((d) => d.healthy).length}/{cluster.deployments.length}</b>healthy deployments</div>
        <div className="card"><b>{count("awaiting_approval")}</b>awaiting approval</div>
        <div className="card"><b>{count("escalated")}</b>escalated</div>
        <div className="card"><b>{count("resolved")}</b>resolved</div>
      </section>

      <h2>Cluster health</h2>
      <div className="card scroll">
        <table>
          <thead><tr><th>Deployment</th><th>Ready</th><th>Restarts</th><th>Image</th><th>State</th></tr></thead>
          <tbody>
            {cluster.deployments.map((d) => (
              <tr key={`${d.namespace}/${d.name}`}>
                <td>{d.namespace}/{d.name}</td>
                <td>{d.available}/{d.desired}</td>
                <td>{d.restarts}</td>
                <td><code>{d.image.split("/").pop()}</code></td>
                <td><span className={`badge ${d.healthy ? "resolved" : "escalated"}`}>{d.healthy ? "healthy" : "unhealthy"}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2>Incidents</h2>
      {incidents.length === 0 && <p className="muted">No incidents yet. Inject a failure to see one.</p>}
      {incidents.map((i) => <Incident key={i.id} incident={i} token={token} refresh={refresh} />)}
    </main>
  );
}
