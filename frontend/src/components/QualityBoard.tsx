import { useState } from 'react';
import { ApiError, api, errorText } from '../api/client';
import { useAsyncData } from '../hooks/useAsyncData';
import { useElapsedSeconds } from '../hooks/useElapsedSeconds';
import type { PushToast } from '../hooks/useToasts';
import type {
  AssetMetrics,
  DialogueMetrics,
  EvalReport,
  InteractiveMetrics,
  MetricsOverview,
  StoryMetrics,
  TraceOut,
  TrainingDatasetReport,
} from '../types';
import { TRACE_KIND_LABELS } from '../types';
import { clip, fmtDate, fmtMs, num, pct } from '../utils';
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  MeterRow,
  Segmented,
  Spinner,
} from './ui';

export interface QualityBoardProps {
  push: PushToast;
}

const TRACE_FILTERS = [
  { value: '', label: '全部' },
  { value: 'story', label: '故事' },
  { value: 'character', label: '角色' },
  { value: 'dialogue', label: '对话' },
  { value: 'interactive', label: '互动页' },
  { value: 'eval', label: '评测' },
] as const;

type TraceFilter = (typeof TRACE_FILTERS)[number]['value'];

const STATUS_TONE: Record<string, 'green' | 'rose' | 'amber'> = {
  ok: 'green',
  error: 'rose',
  running: 'amber',
};

function metricValue(value: unknown): string {
  if (typeof value === 'number') {
    if (Number.isInteger(value)) return num(value);
    if (value >= 0 && value <= 1) return pct(value, 1);
    return String(Number(value.toFixed(3)));
  }
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (value === null || value === undefined) return '—';
  return String(value);
}

function StoryGroup({ metrics }: { metrics: StoryMetrics }) {
  return (
    <div className="metric-group">
      <div className="metric-group__head">
        <h3>
          <span aria-hidden="true">📖</span> 故事生成
        </h3>
        <Badge tone="gray">{metrics.runs} 次运行</Badge>
      </div>
      <div className="metric-group__body">
        <MeterRow label="完成率" value={pct(metrics.completion_rate)} percent={metrics.completion_rate} />
        <MeterRow label="平均耗时" value={fmtMs(metrics.avg_latency_ms)} />
        <MeterRow label="生成页数" value={num(metrics.pages_generated)} />
        <MeterRow label="页预审率" value={pct(metrics.page_review_rate)} percent={metrics.page_review_rate} />
        <MeterRow label="教师编辑率" value={pct(metrics.edit_rate)} percent={metrics.edit_rate} />
        <MeterRow label="改写 / 续写" value={`${num(metrics.rewrite_count)} / ${num(metrics.continue_count)}`} />
      </div>
    </div>
  );
}

function DialogueGroup({ metrics }: { metrics: DialogueMetrics }) {
  return (
    <div className="metric-group">
      <div className="metric-group__head">
        <h3>
          <span aria-hidden="true">🎭</span> 角色对话
        </h3>
        <Badge tone="gray">{metrics.sessions} 个会话</Badge>
      </div>
      <div className="metric-group__body">
        <MeterRow label="完成率" value={pct(metrics.completion_rate)} percent={metrics.completion_rate} />
        <MeterRow label="平均忠实度" value={pct(metrics.faithfulness_avg)} percent={metrics.faithfulness_avg} />
        <MeterRow label="角色跳脱率" value={pct(metrics.off_character_rate)} percent={metrics.off_character_rate} />
        <MeterRow label="消息数" value={num(metrics.messages)} />
        <MeterRow label="平均延迟" value={fmtMs(metrics.avg_latency_ms)} />
      </div>
    </div>
  );
}

function AssetGroup({ metrics }: { metrics: AssetMetrics }) {
  return (
    <div className="metric-group">
      <div className="metric-group__head">
        <h3>
          <span aria-hidden="true">🖼️</span> 角色素材
        </h3>
        <Badge tone="gray">{metrics.characters} 个角色</Badge>
      </div>
      <div className="metric-group__body">
        <MeterRow label="生图成功率" value={pct(metrics.image_success_rate)} percent={metrics.image_success_rate} />
        <MeterRow label="生图数量" value={num(metrics.image_generated)} />
        <MeterRow label="抠图成功率" value={pct(metrics.cutout_success_rate)} percent={metrics.cutout_success_rate} />
        <MeterRow label="抠图数量" value={num(metrics.cutout_count)} />
        <MeterRow label="平均生成耗时" value={fmtMs(metrics.avg_generation_ms)} />
      </div>
    </div>
  );
}

function InteractiveGroup({ metrics }: { metrics: InteractiveMetrics }) {
  return (
    <div className="metric-group">
      <div className="metric-group__head">
        <h3>
          <span aria-hidden="true">🎮</span> 互动页
        </h3>
        <Badge tone="gray">{metrics.generated} 个生成</Badge>
      </div>
      <div className="metric-group__body">
        <MeterRow label="生成成功率" value={pct(metrics.generation_success_rate)} percent={metrics.generation_success_rate} />
        <MeterRow label="已通过" value={num(metrics.approved)} />
        <MeterRow label="已插入绘本" value={num(metrics.inserted)} />
      </div>
    </div>
  );
}

function EvalReportView({ report }: { report: EvalReport }) {
  const caseKeys = report.cases.length > 0 ? Object.keys(report.cases[0]).slice(0, 6) : [];
  return (
    <div className="eval-report">
      <div className="eval-report__head">
        <div>
          <strong>{report.run_id}</strong>
          <p>
            数据集 {report.dataset || '—'} · provider {report.provider || '—'} · {fmtDate(report.created_at)}
          </p>
        </div>
        <Badge tone="green">{report.metrics.length} 项指标</Badge>
      </div>
      {report.metrics.length === 0 ? (
        <p className="muted">该报告没有指标数据</p>
      ) : (
        <div className="eval-metrics">
          {report.metrics.map((metric) => (
            <div key={metric.name} className="eval-metric" title={metric.detail}>
              <span>{metric.name}</span>
              <strong>{metricValue(metric.value)}</strong>
              {metric.detail ? <small>{clip(metric.detail, 40)}</small> : null}
            </div>
          ))}
        </div>
      )}
      {report.cases.length > 0 ? (
        <div className="eval-cases">
          <h4>评测样例（{report.cases.length}）</h4>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  {caseKeys.map((key) => (
                    <th key={key}>{key}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {report.cases.slice(0, 8).map((row, index) => (
                  <tr key={index}>
                    {caseKeys.map((key) => (
                      <td key={key}>{clip(metricValue(row[key]), 48)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** 质量看板：四组指标 + 追踪列表 + 最近评测报告 / 运行评测 + 微调数据集构建。 */
export function QualityBoard({ push }: QualityBoardProps) {
  const overview = useAsyncData<MetricsOverview>((signal) => api.metricsOverview(signal), []);
  const [traceFilter, setTraceFilter] = useState<TraceFilter>('');
  const traces = useAsyncData<TraceOut[]>(
    (signal) => api.listTraces({ kind: traceFilter || undefined, limit: 80 }, signal),
    [traceFilter],
  );
  const evalLatest = useAsyncData<EvalReport | null>(
    async (signal) => {
      try {
        return await api.evalLatest(signal);
      } catch (caught) {
        // 还没有评测报告时后端返回 404，此时展示空态而不是错误。
        if (caught instanceof ApiError && caught.status === 404) return null;
        throw caught;
      }
    },
    [],
  );
  const [runningEval, setRunningEval] = useState(false);
  const [evalResult, setEvalResult] = useState<EvalReport | null>(null);
  const evalElapsed = useElapsedSeconds(runningEval);
  const [building, setBuilding] = useState(false);
  const buildElapsed = useElapsedSeconds(building);
  const [dataset, setDataset] = useState<TrainingDatasetReport | null>(null);

  const runEval = async () => {
    setRunningEval(true);
    try {
      const report = await api.evalRun({});
      setEvalResult(report);
      push(`评测完成：${report.metrics.length} 项指标（${report.dataset || 'golden'}）`, 'success');
      evalLatest.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setRunningEval(false);
    }
  };

  const buildDataset = async () => {
    setBuilding(true);
    try {
      const report = await api.buildTrainingDataset({});
      setDataset(report);
      push(
        `微调数据集已构建：${num(report.cases)} 条样本（长尾 ${num(report.long_tail_cases)} 条）`,
        'success',
      );
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setBuilding(false);
    }
  };

  const report = evalResult ?? evalLatest.data;

  return (
    <div className="workspace-page quality-board">
      <header className="studio-head">
        <div>
          <span className="eyebrow">质量看板</span>
          <h1>生成质量、运行追踪与评测闭环</h1>
          <p>链路指标来自本地 span store（可选镜像 Langfuse）；评测与微调数据让系统越用越懂绘本。</p>
        </div>
        <div className="studio-head__right">
          <button
            type="button"
            className="btn btn--sm"
            onClick={() => {
              overview.reload();
              traces.reload();
              evalLatest.reload();
            }}
          >
            ↻ 刷新全部
          </button>
          <button type="button" className="btn btn--sm btn--primary" onClick={runEval} disabled={runningEval}>
            {runningEval ? <Spinner label={`评测中 ${evalElapsed}s`} /> : '▶ 运行评测'}
          </button>
          <button type="button" className="btn btn--sm" onClick={buildDataset} disabled={building}>
            {building ? <Spinner label={`构建中 ${buildElapsed}s`} /> : '🧪 构建微调数据集'}
          </button>
        </div>
      </header>

      <section className="panel">
        <header className="side-panel__head">
          <h2>
            <span aria-hidden="true">📊</span> 指标总览
          </h2>
          <div className="overview-badges">
            {overview.data ? (
              <>
                <Badge tone={overview.data.degraded ? 'amber' : 'green'}>
                  {overview.data.degraded ? '已降级离线示例' : overview.data.provider || '真实模型'}
                </Badge>
                <Badge tone="gray">{fmtDate(overview.data.generated_at)}</Badge>
              </>
            ) : null}
            {overview.loading ? <Spinner label="刷新指标…" /> : null}
          </div>
        </header>
        {overview.loading && !overview.data ? (
          <LoadingBlock label="加载指标…" rows={4} />
        ) : overview.error && !overview.data ? (
          <ErrorBlock message={overview.error} onRetry={overview.reload} />
        ) : overview.data ? (
          <div className="metric-grid">
            <StoryGroup metrics={overview.data.story} />
            <DialogueGroup metrics={overview.data.dialogue} />
            <AssetGroup metrics={overview.data.assets} />
            <InteractiveGroup metrics={overview.data.interactive} />
          </div>
        ) : null}
      </section>

      <div className="quality-columns">
        <section className="panel">
          <header className="side-panel__head">
            <h2>
              <span aria-hidden="true">🧵</span> 运行追踪
            </h2>
            <div className="trace-head__right">
              <Segmented
                options={TRACE_FILTERS.map((item) => ({ value: item.value, label: item.label }))}
                value={traceFilter}
                onChange={setTraceFilter}
                ariaLabel="追踪类型筛选"
              />
              <button type="button" className="btn btn--sm btn--ghost" onClick={traces.reload}>
                ↻
              </button>
            </div>
          </header>
          {traces.loading && !traces.data ? (
            <LoadingBlock label="加载追踪…" rows={4} />
          ) : traces.error ? (
            <ErrorBlock message={traces.error} onRetry={traces.reload} compact />
          ) : (traces.data ?? []).length === 0 ? (
            <EmptyState
              icon="🧵"
              title="暂无追踪记录"
              description="生成故事、抽取角色、对话与互动页都会记录 span；先在工作台跑一次生成吧。"
            />
          ) : (
            <div className="table-wrap trace-table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>链路</th>
                    <th>类型</th>
                    <th>状态</th>
                    <th>耗时</th>
                    <th>provider</th>
                    <th>降级</th>
                    <th>book</th>
                  </tr>
                </thead>
                <tbody>
                  {(traces.data ?? []).map((trace) => (
                    <tr key={trace.trace_id}>
                      <td className="mono">{fmtDate(trace.created_at)}</td>
                      <td title={trace.trace_id}>{trace.name}</td>
                      <td>
                        <Badge tone="blue">{TRACE_KIND_LABELS[trace.kind] ?? trace.kind}</Badge>
                      </td>
                      <td>
                        <Badge tone={STATUS_TONE[trace.status] ?? 'gray'}>{trace.status}</Badge>
                      </td>
                      <td className="mono">{fmtMs(trace.latency_ms)}</td>
                      <td className="mono">{trace.provider || '—'}</td>
                      <td>{trace.degraded ? <Badge tone="amber">degraded</Badge> : '—'}</td>
                      <td className="mono">{trace.book_id || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel">
          <header className="side-panel__head">
            <h2>
              <span aria-hidden="true">🧪</span> 最近评测
            </h2>
            <div className="trace-head__right">
              {evalResult ? <Badge tone="green">本次运行结果</Badge> : null}
              <button type="button" className="btn btn--sm btn--ghost" onClick={evalLatest.reload}>
                ↻
              </button>
            </div>
          </header>
          {evalLatest.loading && !report ? (
            <LoadingBlock label="加载评测报告…" rows={3} />
          ) : !report ? (
            <EmptyState
              icon="🧪"
              title="还没有评测报告"
              description="点右上角「运行评测」跑一次 golden 数据集，这里会展示逐项指标与评测样例。"
            >
              <button type="button" className="btn btn--primary" onClick={runEval} disabled={runningEval}>
                {runningEval ? <Spinner label="评测中…" /> : '▶ 运行评测'}
              </button>
            </EmptyState>
          ) : (
            <EvalReportView report={report} />
          )}
        </section>
      </div>

      <section className="panel">
        <header className="side-panel__head">
          <h2>
            <span aria-hidden="true">🧫</span> 微调数据集
          </h2>
          {dataset ? <Badge tone="green">{num(dataset.cases)} 条样本</Badge> : <Badge tone="gray">未构建</Badge>}
        </header>
        {!dataset ? (
          <EmptyState
            icon="🧫"
            title="构建 LoRA 长尾数据集"
            description="把教师编辑、预审退回、改写与长尾角色样本整理成微调数据，覆盖漏角色 / 角色合并等难例。"
          >
            <button type="button" className="btn btn--primary" onClick={buildDataset} disabled={building}>
              {building ? <Spinner label={`构建中 ${buildElapsed}s`} /> : '🧪 构建微调数据集'}
            </button>
          </EmptyState>
        ) : (
          <div className="dataset-report">
            <div className="dataset-report__stats">
              <div>
                <span>样本数</span>
                <strong>{num(dataset.cases)}</strong>
              </div>
              <div>
                <span>长尾样本</span>
                <strong>{num(dataset.long_tail_cases)}</strong>
              </div>
              <div className="dataset-report__path">
                <span>输出路径</span>
                <strong title={dataset.path}>{clip(dataset.path, 60)}</strong>
              </div>
            </div>
            {dataset.labels.length > 0 ? (
              <div className="chip-row">
                <span className="chip-row__label">标签</span>
                {dataset.labels.map((label) => (
                  <span key={label} className="chip">
                    {label}
                  </span>
                ))}
              </div>
            ) : null}
            {dataset.notes.length > 0 ? (
              <ul className="dataset-report__notes">
                {dataset.notes.map((note, index) => (
                  <li key={index}>{note}</li>
                ))}
              </ul>
            ) : null}
          </div>
        )}
      </section>
    </div>
  );
}
