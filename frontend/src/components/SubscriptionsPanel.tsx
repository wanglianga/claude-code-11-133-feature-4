import { useEffect, useState } from 'react';
import {
  ApiClientError,
  api,
  type AnnotationInfo,
  type SourceInfo,
  type SubscriptionInfo,
  type SubscriptionStats,
} from '../api/client';

interface Props {
  onClose: () => void;
  onChanged: () => void;
  notify: (text: string, kind?: 'info' | 'success' | 'error') => void;
}

const SUB_COLORS = ['#0d9488', '#4f6ef7', '#db2777', '#16a34a', '#d97706', '#7c3aed'];

/**
 * 订阅管理面板：订阅新源（选协议）、同步（快照对账 / 增量游标）、强制重建、
 * 取消订阅、查看对账字节/访问指标、处理「失去来源」的私密备注。
 */
export default function SubscriptionsPanel(p: Props) {
  const [sources, setSources] = useState<SourceInfo[]>([]);
  const [subs, setSubs] = useState<SubscriptionInfo[]>([]);
  const [orphans, setOrphans] = useState<AnnotationInfo[]>([]);
  const [stats, setStats] = useState<Record<number, SubscriptionStats>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [newSource, setNewSource] = useState('');
  const [protocol, setProtocol] = useState<'snapshot' | 'incremental'>('snapshot');
  const [color, setColor] = useState(SUB_COLORS[0]);

  async function refresh() {
    try {
      const [s, u, o] = await Promise.all([
        api.sources(),
        api.subscriptions(),
        api.annotations('orphaned'),
      ]);
      setSources(s.sources);
      setSubs(u.subscriptions);
      setOrphans(o.annotations);
    } catch (e) {
      setError((e as ApiClientError).message || '加载订阅失败');
    }
  }

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function subscribe() {
    if (!newSource) return;
    setBusy('subscribe');
    setError('');
    try {
      await api.subscribe(newSource, protocol, color);
      p.notify(`已订阅「${newSource}」并完成初始同步（${protocol} 协议）`, 'success');
      setNewSource('');
      await refresh();
      p.onChanged();
    } catch (e) {
      setError((e as ApiClientError).message || '订阅失败');
    } finally {
      setBusy(null);
    }
  }

  async function sync(id: number, mode: 'snapshot' | 'incremental') {
    setBusy(`sync-${id}-${mode}`);
    setError('');
    try {
      const r = await api.syncSubscription(id, { mode });
      const st = r.stats ?? {};
      p.notify(
        `同步完成（${r.rebuilt_after_expiry ? '游标过期→安全重建' : mode}）：` +
          `新建 ${st.created ?? 0} · 更新 ${st.updated ?? 0} · 移除 ${st.removed ?? 0}` +
          ` · 旧修订忽略 ${st.stale_skipped ?? 0}`,
        'success',
      );
      await refresh();
      p.onChanged();
    } catch (e) {
      const ae = e as ApiClientError;
      setError(ae.message || '同步失败');
      if (ae.status === 410) p.notify('增量游标已过期：需改用完整清单重建', 'error');
    } finally {
      setBusy(null);
    }
  }

  async function rebuild(id: number) {
    if (!window.confirm('强制完整重建：清空镜像后按完整清单重灌（保留私密备注并会按源事件号挂回）。继续？')) return;
    setBusy(`rebuild-${id}`);
    setError('');
    try {
      const r = await api.rebuildSubscription(id);
      p.notify(`完整重建完成：镜像 ${r.listed_total ?? '?'} 项，旧修订忽略 ${r.stats?.stale_skipped ?? 0}`, 'success');
      await refresh();
      p.onChanged();
    } catch (e) {
      setError((e as ApiClientError).message || '重建失败');
    } finally {
      setBusy(null);
    }
  }

  async function cancel(id: number) {
    if (!window.confirm('取消订阅：移除可见镜像，但保留你已登记的私密备注（转为「失去来源」）。继续？')) return;
    setBusy(`cancel-${id}`);
    setError('');
    try {
      const r = await api.cancelSubscription(id);
      p.notify(`已取消订阅：移除 ${r.removed_mirrors} 条镜像，保留私密备注 ${r.retained_notes} 条`, 'success');
      await refresh();
      p.onChanged();
    } catch (e) {
      setError((e as ApiClientError).message || '取消失败');
    } finally {
      setBusy(null);
    }
  }

  async function resub(id: number) {
    setBusy(`resub-${id}`);
    try {
      await api.resubscribe(id);
      p.notify('已重新激活订阅，存活的同源事件号会把旧私密备注重新挂回', 'success');
      await refresh();
      p.onChanged();
    } catch (e) {
      setError((e as ApiClientError).message || '重新订阅失败');
    } finally {
      setBusy(null);
    }
  }

  async function loadStats(id: number) {
    setBusy(`stats-${id}`);
    try {
      const s = await api.subscriptionStats(id, 50);
      setStats((m) => ({ ...m, [id]: s }));
    } catch (e) {
      setError((e as ApiClientError).message || '指标加载失败');
    } finally {
      setBusy(null);
    }
  }

  async function purgeOrphan(srcId: string, evNo: number) {
    if (!window.confirm('清除这条失去来源的私密备注？此操作不可撤销。')) return;
    try {
      await api.clearAnnotation(srcId, evNo);
      p.notify('已清除失去来源的备注', 'success');
      await refresh();
    } catch (e) {
      setError((e as ApiClientError).message || '清除失败');
    }
  }

  const subscribed = new Set(subs.filter((s) => s.is_active).map((s) => s.source_id));

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && p.onClose()}>
      <div className="modal subs-modal" role="dialog" aria-modal="true">
        <div className="modal-head">
          <h3>📡 只读日历订阅</h3>
          <span style={{ color: 'var(--text-3)', fontSize: 12 }}>源身份 + 源事件号 为键；镜像只读</span>
          <span style={{ flex: 1 }} />
          <button className="modal-close" onClick={p.onClose} aria-label="关闭">✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="conflict-banner">{error}</div>}

          <div className="subs-section">
            <h4>可订阅的源</h4>
            <div className="subscribe-row">
              <select value={newSource} onChange={(e) => setNewSource(e.target.value)}>
                <option value="">选择源…</option>
                {sources
                  .filter((s) => !subscribed.has(s.source_id))
                  .map((s) => (
                    <option key={s.source_id} value={s.source_id}>
                      {s.source_id} · {s.name}（{s.event_count} 项，快照 #{s.snapshot_id}）
                    </option>
                  ))}
              </select>
              <select value={protocol} onChange={(e) => setProtocol(e.target.value as 'snapshot' | 'incremental')}>
                <option value="snapshot">主协议 · 完整清单对账</option>
                <option value="incremental">替代 · 连续变更游标</option>
              </select>
              <div className="color-swatches">
                {SUB_COLORS.map((c) => (
                  <button
                    key={c}
                    className={`swatch ${color === c ? 'active' : ''}`}
                    style={{ background: c }}
                    aria-label={`颜色 ${c}`}
                    onClick={() => setColor(c)}
                  />
                ))}
              </div>
              <button className="btn sm" onClick={subscribe} disabled={!newSource || busy === 'subscribe'}>
                {busy === 'subscribe' ? <span className="spinner" /> : null} 订阅
              </button>
            </div>
          </div>

          <div className="subs-section">
            <h4>我的订阅</h4>
            {subs.length === 0 && <div className="empty-note">还没有订阅任何源。选择上方的源并订阅即可。</div>}
            {subs.map((s) => {
              const st = stats[s.id];
              return (
                <div key={s.id} className={`sub-card ${s.is_active ? '' : 'inactive'}`}>
                  <div className="sub-card-head">
                    <span className="cal-dot" style={{ background: s.color }} />
                    <b>{s.source_name}</b>
                    <code className="sub-src">{s.source_id}</code>
                    {s.is_active ? (
                      <span className="badge ok">生效中</span>
                    ) : (
                      <span className="badge off">已取消</span>
                    )}
                    <span className="badge proto">{s.protocol === 'incremental' ? '增量游标' : '快照对账'}</span>
                    <span style={{ flex: 1 }} />
                    <span className="sub-metric">镜像 {s.mirror_count ?? 0} · 孤儿备注 {s.orphaned_note_count ?? 0}</span>
                  </div>
                  <div className="sub-card-meta">
                    代数 gen{s.generation} · 游标 {s.cursor} · 快照 #{s.snapshot_id}
                    {s.last_sync_mode ? ` · 上次同步 ${s.last_sync_mode}` : ''}
                    {s.listing_hash ? ` · 清单指纹 ${s.listing_hash.slice(0, 12)}…` : ''}
                  </div>
                  {s.is_active && (
                    <div className="sub-card-actions">
                      <button className="btn sm ghost" onClick={() => sync(s.id, 'snapshot')} disabled={busy === `sync-${s.id}-snapshot`}>
                        完整清单同步
                      </button>
                      <button className="btn sm ghost" onClick={() => sync(s.id, 'incremental')} disabled={busy === `sync-${s.id}-incremental`}>
                        增量拉取
                      </button>
                      <button className="btn sm ghost" onClick={() => rebuild(s.id)} disabled={busy === `rebuild-${s.id}`}>
                        强制重建
                      </button>
                      <button className="btn sm ghost" onClick={() => loadStats(s.id)} disabled={busy === `stats-${s.id}`}>
                        字节/访问指标
                      </button>
                      <button className="btn sm danger" onClick={() => cancel(s.id)} disabled={busy === `cancel-${s.id}`}>
                        取消订阅
                      </button>
                    </div>
                  )}
                  {!s.is_active && (
                    <div className="sub-card-actions">
                      <button className="btn sm" onClick={() => resub(s.id)} disabled={busy === `resub-${s.id}`}>
                        重新订阅（备注按源号挂回）
                      </button>
                    </div>
                  )}
                  {st && (
                    <div className="stats-box">
                      <div>
                        完整清单：<b>{st.full_listing_bytes.toLocaleString()}</b> 字节 / <b>{st.full_listing_requests}</b> 次请求
                        （钉住快照 #{st.snapshot_id}，{st.source_total} 项全传）
                      </div>
                      <div>
                        增量（自游标 {st.cursor}）：<b>{st.incremental_bytes.toLocaleString()}</b> 字节 / <b>{st.incremental_requests}</b> 次请求
                        （{st.pending_changes} 条变更，远省于全量）
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {orphans.length > 0 && (
            <div className="subs-section">
              <h4>失去来源的私密备注（{orphans.length}）</h4>
              <div className="empty-note">
                这些备注对应的源事件已被删除或订阅已取消。备注内容仍为你保留；可在此清除处理。
              </div>
              {orphans.map((a) => (
                <div key={a.id} className="orphan-row">
                  <div>
                    <b>{a.last_title ?? `源事件 #${a.source_event_no}`}</b>
                    <span className="sub-metric"> · 源 {a.source_id} · 源事件号 {a.source_event_no}</span>
                    {a.note && <div className="orphan-note">🔖 {a.note}</div>}
                  </div>
                  <button className="btn sm ghost" onClick={() => purgeOrphan(a.source_id, a.source_event_no)}>
                    清除
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
        <div className="modal-foot">
          <button className="btn ghost" onClick={p.onClose}>关闭</button>
        </div>
      </div>
    </div>
  );
}
