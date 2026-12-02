import { useCallback, useEffect, useRef, useState } from 'react';

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ||
  process.env.NEXT_PUBLIC_API_URL ||
  'http://localhost:8000';

interface ServiceItem {
  service_name: string;
  base_url: string;
  status: string;
  circuit_state?: string | null;
  current_replicas: number;
  min_replicas: number;
  max_replicas: number;
  cpu_limit_millicores: number;
  memory_limit_mb: number;
  scaling_policy: 'dry_run' | 'auto_scale' | string;
}

interface ResourceSnapshot {
  cpu_pct: number;
  memory_pct: number;
  active_connections: number;
  rps: number;
  queue_depth: number;
}

interface ServiceMetrics {
  total_requests?: number;
  avg_latency_ms?: number;
  p95_latency_ms?: number;
  rps?: number;
  error_count?: number;
  error_rate?: number;
  latest_resources?: ResourceSnapshot | null;
}

interface Incident {
  incident_id: string;
  service_name: string;
  reason: string;
  metric_value: number;
  threshold: number;
}

interface AgentStepEvent {
  stage: string;
  diagnosis_summary?: string;
  headroom?: {
    recommended_strategy: string;
    recommended_replicas: number;
    recommended_cpu_millicores: number;
    recommended_memory_mb: number;
    cpu_headroom_pct: number;
    memory_headroom_pct: number;
  };
  decision?: {
    strategy: string;
    target_replicas: number;
    cpu_millicores: number;
    memory_mb: number;
    rationale: string;
  };
  guardrail_result?: {
    approved: boolean;
    reason: string;
    adjustments: string[];
  };
  plan?: AgentPlan;
}

interface AgentPlan {
  incident_id: string;
  service_name: string;
  diagnosis_summary: string;
  decision: {
    strategy: string;
    target_replicas: number;
    cpu_millicores: number;
    memory_mb: number;
    rationale: string;
  };
  guardrail_result: {
    approved: boolean;
    reason: string;
    target_replicas: number;
    cpu_millicores: number;
    memory_mb: number;
    adjustments: string[];
  };
}

interface ScalingAudit {
  action_id: string;
  service_name: string;
  strategy: string;
  previous_replicas: number;
  target_replicas: number;
  previous_cpu_millicores: number;
  target_cpu_millicores: number;
  previous_memory_mb: number;
  target_memory_mb: number;
  applied: boolean;
  dry_run: boolean;
  message: string;
}

const SIMULATION_MODES: Array<{ mode: string; label: string; color: string }> = [
  { mode: 'healthy', label: 'Healthy (20ms)', color: '#0284c7' },
  { mode: 'slow', label: 'Slow (450ms)', color: '#d97706' },
  { mode: 'timeout', label: 'Timeout (600ms)', color: '#dc2626' },
  { mode: 'error', label: '503 Error', color: '#7c3aed' },
  { mode: 'traffic_spike', label: 'Traffic Spike', color: '#ea580c' },
  { mode: 'cpu_saturation', label: 'CPU Saturation', color: '#b91c1c' },
  { mode: 'memory_leak', label: 'Memory Leak', color: '#9333ea' },
  { mode: 'downstream_down', label: 'Downstream Down', color: '#475569' },
];

export default function Dashboard() {
  const [services, setServices] = useState<ServiceItem[]>([]);
  const [selectedService, setSelectedService] = useState<string>('order-service');
  const [metrics, setMetrics] = useState<ServiceMetrics>({});
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [audits, setAudits] = useState<ScalingAudit[]>([]);
  const [agentSteps, setAgentSteps] = useState<AgentStepEvent[]>([]);
  const [agentPlan, setAgentPlan] = useState<AgentPlan | null>(null);
  const [streamingIncident, setStreamingIncident] = useState<string | null>(null);
  const [scalingMessage, setScalingMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [newSvcName, setNewSvcName] = useState<string>('');
  const [newSvcUrl, setNewSvcUrl] = useState<string>('http://localhost:8080');
  const eventSourceRef = useRef<EventSource | null>(null);

  const fetchDashboardData = useCallback(async () => {
    try {
      const [sRes, mRes, iRes, aRes] = await Promise.all([
        fetch(`${API_BASE}/api/v1/services`),
        fetch(`${API_BASE}/api/v1/services/${selectedService}/metrics`),
        fetch(`${API_BASE}/api/v1/incidents?service=${selectedService}`),
        fetch(`${API_BASE}/api/v1/scaling/audit?service=${selectedService}`),
      ]);
      if (sRes.ok) {
        const svcList: ServiceItem[] = await sRes.json();
        setServices(svcList);
      }
      if (mRes.ok) setMetrics(await mRes.json());
      if (iRes.ok) setIncidents(await iRes.json());
      if (aRes.ok) setAudits(await aRes.json());
    } catch (err) {
      console.error('Control plane unreachable:', err);
    }
  }, [selectedService]);

  useEffect(() => {
    fetchDashboardData();
    const timer = setInterval(fetchDashboardData, 2000);
    return () => clearInterval(timer);
  }, [fetchDashboardData]);

  useEffect(() => {
    return () => {
      eventSourceRef.current?.close();
    };
  }, []);

  const triggerSimulation = async (mode: string) => {
    setLoading(true);
    try {
      await fetch(`${API_BASE}/api/v1/services/${selectedService}/simulate?mode=${mode}`, {
        method: 'POST',
      });
      await fetchDashboardData();
    } finally {
      setLoading(false);
    }
  };

  const registerService = async () => {
    if (!newSvcName.trim()) return;
    const res = await fetch(`${API_BASE}/api/v1/services`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        service_name: newSvcName.trim(),
        base_url: newSvcUrl.trim() || 'simulated://service',
      }),
    });
    if (res.ok) {
      setSelectedService(newSvcName.trim());
      setNewSvcName('');
      await fetchDashboardData();
    }
  };

  const togglePolicy = async (svc: ServiceItem) => {
    const nextPolicy = svc.scaling_policy === 'auto_scale' ? 'dry_run' : 'auto_scale';
    await fetch(`${API_BASE}/api/v1/services/${svc.service_name}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scaling_policy: nextPolicy }),
    });
    await fetchDashboardData();
  };

  const startAgentStream = (incidentId: string) => {
    eventSourceRef.current?.close();
    setAgentSteps([]);
    setAgentPlan(null);
    setScalingMessage(null);
    setStreamingIncident(incidentId);

    const es = new EventSource(`${API_BASE}/api/v1/agent/stream/${incidentId}`);
    eventSourceRef.current = es;

    const handleEvent = (raw: MessageEvent) => {
      const parsed: AgentStepEvent = JSON.parse(raw.data);
      setAgentSteps((prev) => [...prev, parsed]);
      if (parsed.plan) {
        setAgentPlan(parsed.plan);
        setStreamingIncident(null);
        es.close();
      }
    };

    es.addEventListener('step', handleEvent as EventListener);
    es.addEventListener('plan', handleEvent as EventListener);
    es.onerror = () => {
      setStreamingIncident(null);
      es.close();
    };
  };

  const executeScaling = async (approve: boolean) => {
    if (!agentPlan) return;
    const res = await fetch(`${API_BASE}/api/v1/scaling/execute`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        service_name: agentPlan.service_name,
        strategy: agentPlan.decision.strategy,
        target_replicas: agentPlan.guardrail_result.target_replicas,
        cpu_millicores: agentPlan.guardrail_result.cpu_millicores,
        memory_mb: agentPlan.guardrail_result.memory_mb,
        incident_id: agentPlan.incident_id,
        approve,
      }),
    });
    const body = await res.json();
    if (res.ok) {
      setScalingMessage(body.message);
      await fetchDashboardData();
    } else {
      setScalingMessage(body.detail || 'Scaling rejected by guardrail');
    }
  };

  const activeResources = metrics.latest_resources;

  return (
    <div style={pageStyle}>
      <header style={headerStyle}>
        <h1 style={{ fontSize: 24, margin: 0 }}>
          AI-Assisted Cascade Prevention &amp; Auto-Scaling Console
        </h1>
        <p style={{ margin: '4px 0 0', color: '#64748b', fontSize: 14 }}>
          Multi-service health matrix, resource telemetry, LangGraph SSE reasoning, and guarded
          scaling execution.
        </p>
      </header>

      {/* Multi-Service Health Matrix */}
      <section style={sectionCardStyle}>
        <div style={sectionHeaderRow}>
          <h2 style={sectionTitle}>Multi-Service Health Matrix</h2>
          <div style={{ display: 'flex', gap: 8 }}>
            <input
              placeholder="New service name"
              value={newSvcName}
              onChange={(e) => setNewSvcName(e.target.value)}
              style={inputStyle}
            />
            <input
              placeholder="Base URL"
              value={newSvcUrl}
              onChange={(e) => setNewSvcUrl(e.target.value)}
              style={inputStyle}
            />
            <button onClick={registerService} style={btnStyle('#0f172a')}>
              Register
            </button>
          </div>
        </div>

        <table style={tableStyle}>
          <thead>
            <tr style={theadRowStyle}>
              <th style={thStyle}>Service</th>
              <th style={thStyle}>Status</th>
              <th style={thStyle}>Circuit</th>
              <th style={thStyle}>Replicas</th>
              <th style={thStyle}>CPU / RAM</th>
              <th style={thStyle}>Policy</th>
            </tr>
          </thead>
          <tbody>
            {services.map((svc) => {
              const isSelected = svc.service_name === selectedService;
              return (
                <tr
                  key={svc.service_name}
                  onClick={() => setSelectedService(svc.service_name)}
                  style={{
                    borderBottom: '1px solid #e2e8f0',
                    backgroundColor: isSelected ? '#eff6ff' : '#ffffff',
                    cursor: 'pointer',
                  }}
                >
                  <td style={{ ...tdStyle, fontWeight: isSelected ? 700 : 500 }}>
                    {svc.service_name}
                  </td>
                  <td style={tdStyle}>
                    <StatusBadge value={svc.status} />
                  </td>
                  <td style={tdStyle}>
                    <StatusBadge value={svc.circuit_state || 'CLOSED'} />
                  </td>
                  <td style={tdStyle}>
                    {svc.current_replicas} / {svc.max_replicas}
                  </td>
                  <td style={tdStyle}>
                    {svc.cpu_limit_millicores}m / {svc.memory_limit_mb}Mi
                  </td>
                  <td style={tdStyle}>
                    <button
                      onClick={(e) => {
                        e.stopPropagation();
                        togglePolicy(svc);
                      }}
                      style={pillBtnStyle(svc.scaling_policy === 'auto_scale')}
                    >
                      {svc.scaling_policy}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      {/* Simulation Controls for Selected Service */}
      <section style={sectionCardStyle}>
        <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 10 }}>
          Simulation Controls ({selectedService})
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {SIMULATION_MODES.map((item) => (
            <button
              key={item.mode}
              disabled={loading}
              onClick={() => triggerSimulation(item.mode)}
              style={btnStyle(item.color)}
            >
              {item.label}
            </button>
          ))}
        </div>
      </section>

      {/* Resource & Latency Cards */}
      <div style={gridStyle}>
        <MetricCard label="Total Requests" value={metrics.total_requests ?? 0} />
        <MetricCard
          label="P95 Latency"
          value={`${metrics.p95_latency_ms ?? 0} ms`}
          warn={(metrics.p95_latency_ms ?? 0) > 300}
        />
        <MetricCard label="Observed RPS" value={activeResources?.rps ?? metrics.rps ?? 0} />
        <MetricCard
          label="Error Rate"
          value={`${metrics.error_rate ?? 0}%`}
          warn={(metrics.error_rate ?? 0) > 20}
        />
        <MetricCard
          label="CPU Utilization"
          value={`${activeResources?.cpu_pct ?? 0}%`}
          warn={(activeResources?.cpu_pct ?? 0) >= 80}
        />
        <MetricCard
          label="Memory Utilization"
          value={`${activeResources?.memory_pct ?? 0}%`}
          warn={(activeResources?.memory_pct ?? 0) >= 85}
        />
        <MetricCard
          label="Queue Depth"
          value={activeResources?.queue_depth ?? 0}
          warn={(activeResources?.queue_depth ?? 0) >= 20}
        />
        <MetricCard label="Active Conns" value={activeResources?.active_connections ?? 0} />
      </div>

      {/* Incident Ledger */}
      <section style={sectionCardStyle}>
        <h2 style={sectionTitle}>Incident Ledger ({selectedService})</h2>
        <table style={tableStyle}>
          <thead>
            <tr style={theadRowStyle}>
              <th style={thStyle}>Incident ID</th>
              <th style={thStyle}>Reason</th>
              <th style={thStyle}>Observed / Threshold</th>
              <th style={thStyle}>AI Agent</th>
            </tr>
          </thead>
          <tbody>
            {incidents.map((inc) => (
              <tr key={inc.incident_id} style={{ borderBottom: '1px solid #e2e8f0' }}>
                <td style={{ ...tdStyle, fontFamily: 'monospace' }}>{inc.incident_id}</td>
                <td style={tdStyle}>{inc.reason}</td>
                <td style={tdStyle}>
                  {inc.metric_value} / {inc.threshold}
                </td>
                <td style={tdStyle}>
                  <button
                    onClick={() => startAgentStream(inc.incident_id)}
                    style={btnStyle('#2563eb')}
                  >
                    {streamingIncident === inc.incident_id ? 'Streaming...' : 'Analyze (SSE)'}
                  </button>
                </td>
              </tr>
            ))}
            {incidents.length === 0 && (
              <tr>
                <td colSpan={4} style={{ padding: 14, textAlign: 'center', color: '#94a3b8' }}>
                  No incidents detected for {selectedService}.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </section>

      {/* Live SSE LangChain Agent Reasoning & Recommendation Card */}
      {(agentSteps.length > 0 || agentPlan) && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, marginBottom: 24 }}>
          <section style={sectionCardStyle}>
            <h3 style={sectionTitle}>Live LangGraph Agent Reasoning (SSE)</h3>
            <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13, lineHeight: 1.6 }}>
              {agentSteps.map((step, idx) => (
                <li key={`${step.stage}-${idx}`}>
                  <strong>{step.stage}</strong>
                  {step.diagnosis_summary ? `: ${step.diagnosis_summary}` : ''}
                  {step.decision ? `: ${step.decision.strategy} scaling` : ''}
                  {step.guardrail_result ? ` (${step.guardrail_result.reason})` : ''}
                </li>
              ))}
            </ul>
          </section>

          {agentPlan && (
            <section
              style={{
                ...sectionCardStyle,
                backgroundColor: '#eff6ff',
                borderColor: '#93c5fd',
              }}
            >
              <h3 style={{ ...sectionTitle, color: '#1e3a8a' }}>
                Horizontal vs. Vertical Recommendation
              </h3>
              <p style={{ margin: '0 0 8px', fontSize: 13 }}>
                <strong>Strategy:</strong> {agentPlan.decision.strategy.toUpperCase()}
              </p>
              <p style={{ margin: '0 0 8px', fontSize: 13 }}>
                <strong>Targets:</strong> {agentPlan.guardrail_result.target_replicas} replicas |{' '}
                {agentPlan.guardrail_result.cpu_millicores}m CPU |{' '}
                {agentPlan.guardrail_result.memory_mb}Mi RAM
              </p>
              <p style={{ margin: '0 0 12px', fontSize: 13 }}>{agentPlan.decision.rationale}</p>
              <div style={{ display: 'flex', gap: 8 }}>
                <button onClick={() => executeScaling(false)} style={btnStyle('#475569')}>
                  Dry-Run Preview
                </button>
                <button onClick={() => executeScaling(true)} style={btnStyle('#059669')}>
                  Approve &amp; Apply Scaling
                </button>
              </div>
              {scalingMessage && (
                <p style={{ margin: '10px 0 0', fontSize: 12, color: '#0f172a', fontWeight: 600 }}>
                  {scalingMessage}
                </p>
              )}
            </section>
          )}
        </div>
      )}

      {/* Scaling Audit Log */}
      <section style={sectionCardStyle}>
        <h2 style={sectionTitle}>Scaling Audit Log</h2>
        <table style={tableStyle}>
          <thead>
            <tr style={theadRowStyle}>
              <th style={thStyle}>Action</th>
              <th style={thStyle}>Strategy</th>
              <th style={thStyle}>Replicas</th>
              <th style={thStyle}>Mode</th>
              <th style={thStyle}>Details</th>
            </tr>
          </thead>
          <tbody>
            {audits.map((a) => (
              <tr key={a.action_id} style={{ borderBottom: '1px solid #e2e8f0' }}>
                <td style={{ ...tdStyle, fontFamily: 'monospace' }}>{a.action_id}</td>
                <td style={tdStyle}>{a.strategy}</td>
                <td style={tdStyle}>
                  {a.previous_replicas} -&gt; {a.target_replicas}
                </td>
                <td style={tdStyle}>{a.applied ? 'APPLIED' : 'DRY-RUN'}</td>
                <td style={tdStyle}>{a.message}</td>
              </tr>
            ))}
            {audits.length === 0 && (
              <tr>
                <td colSpan={5} style={{ padding: 14, textAlign: 'center', color: '#94a3b8' }}>
                  No scaling actions recorded yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}

function MetricCard({ label, value, warn }: { label: string; value: string | number; warn?: boolean }) {
  return (
    <div
      style={{
        border: '1px solid #e2e8f0',
        padding: 14,
        borderRadius: 8,
        background: warn ? '#fef2f2' : '#ffffff',
      }}
    >
      <div style={{ fontSize: 12, color: '#64748b' }}>{label}</div>
      <div style={{ fontSize: 20, fontWeight: 700, marginTop: 4, color: warn ? '#dc2626' : '#0f172a' }}>
        {value}
      </div>
    </div>
  );
}

function StatusBadge({ value }: { value: string }) {
  const upper = value.toUpperCase();
  const bad = upper === 'UNHEALTHY' || upper === 'OPEN';
  const warn = upper === 'DEGRADED' || upper === 'HALF_OPEN';
  const bg = bad ? '#fee2e2' : warn ? '#fef3c7' : '#dcfce7';
  const fg = bad ? '#991b1b' : warn ? '#92400e' : '#166534';
  return (
    <span
      style={{
        backgroundColor: bg,
        color: fg,
        padding: '2px 8px',
        borderRadius: 12,
        fontSize: 12,
        fontWeight: 600,
      }}
    >
      {value}
    </span>
  );
}

const pageStyle = {
  fontFamily: 'system-ui, sans-serif',
  maxWidth: 1120,
  margin: '32px auto',
  padding: '0 20px',
  color: '#0f172a',
};

const headerStyle = {
  marginBottom: 20,
  borderBottom: '1px solid #e2e8f0',
  paddingBottom: 14,
};

const sectionCardStyle = {
  background: '#ffffff',
  border: '1px solid #e2e8f0',
  borderRadius: 8,
  padding: 16,
  marginBottom: 20,
};

const sectionHeaderRow = {
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: 'center',
  flexWrap: 'wrap' as const,
  gap: 12,
  marginBottom: 12,
};

const sectionTitle = { fontSize: 16, margin: '0 0 10px' };
const gridStyle = {
  display: 'grid',
  gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
  gap: 12,
  marginBottom: 20,
};
const tableStyle = { width: '100%', borderCollapse: 'collapse' as const, fontSize: 13 };
const theadRowStyle = { background: '#f8fafc', borderBottom: '2px solid #cbd5e1', textAlign: 'left' as const };
const thStyle = { padding: 8 };
const tdStyle = { padding: 8 };
const inputStyle = {
  border: '1px solid #cbd5e1',
  borderRadius: 6,
  padding: '6px 10px',
  fontSize: 13,
};

const btnStyle = (bg: string) => ({
  backgroundColor: bg,
  color: '#ffffff',
  border: 'none',
  padding: '7px 12px',
  borderRadius: 6,
  cursor: 'pointer' as const,
  fontSize: 12,
  fontWeight: 600,
});

const pillBtnStyle = (autoScale: boolean) => ({
  backgroundColor: autoScale ? '#dcfce7' : '#f1f5f9',
  color: autoScale ? '#166534' : '#334155',
  border: '1px solid #cbd5e1',
  padding: '3px 8px',
  borderRadius: 12,
  cursor: 'pointer' as const,
  fontSize: 12,
  fontWeight: 600,
});
