import { useEffect, useState } from 'react';
import { ApiClientError, api, type AnnotationInfo, type Slice } from '../api/client';
import { utcLabelFromMin as utcLabel } from '../calendar/viewUtils';
import { minToHHMM } from '../utils/date';

interface Props {
  slice: Slice;
  subscriptionId: number | null;
  onClose: () => void;
  onSaved: () => void;
  notify: (text: string, kind?: 'info' | 'success' | 'error') => void;
}

const LOCAL_COLORS = ['#ff8800', '#0ea5e9', '#7c3aed', '#e5484d', '#16a34a', '#d97706', '#db2777', '#0d9488'];

/**
 * 只读镜像详情抽屉：展示源事件状态，允许登记「本地颜色」与「私密备注」。
 * 镜像时间/标题来自源，用户不能直接编辑；可登记本地颜色与私密备注。
 */
export default function MirrorDrawer(p: Props) {
  const s = p.slice;
  const [localColor, setLocalColor] = useState<string | null>(s.local_color ?? null);
  const [note, setNote] = useState<string>(s.private_note ?? '');
  const [existing, setExisting] = useState<AnnotationInfo | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  // 读取当前备注归属状态（attached / orphaned）
  useEffect(() => {
    if (s.source_id == null || s.source_event_no == null) return;
    api
      .annotations(undefined, s.source_id)
      .then((r) => {
        const found = r.annotations.find((a) => a.source_event_no === s.source_event_no) ?? null;
        setExisting(found);
        if (found) {
          setLocalColor(found.color);
          setNote(found.note);
        }
      })
      .catch(() => undefined);
  }, [s.source_id, s.source_event_no]);

  async function save() {
    if (s.source_id == null || s.source_event_no == null) return;
    setBusy(true);
    setError('');
    try {
      const r = await api.putAnnotation(s.source_id, s.source_event_no, {
        color: localColor,
        note,
      });
      setExisting(r.annotation);
      p.notify('本地颜色与私密备注已保存（仅自己可见，不同步到源）', 'success');
      p.onSaved();
    } catch (e) {
      setError((e as ApiClientError).message || '保存失败');
    } finally {
      setBusy(false);
    }
  }

  async function clearNote() {
    if (s.source_id == null || s.source_event_no == null) return;
    if (!window.confirm('清除该源事件的全部本地颜色与私密备注？')) return;
    setBusy(true);
    try {
      await api.clearAnnotation(s.source_id, s.source_event_no);
      setExisting(null);
      setLocalColor(null);
      setNote('');
      p.notify('本地备注已清除', 'success');
      p.onSaved();
    } catch (e) {
      setError((e as ApiClientError).message || '清除失败');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && p.onClose()}>
      <div className="modal mirror-modal" role="dialog" aria-modal="true">
        <div className="modal-head">
          <h3>🔒 订阅镜像（只读）</h3>
          <button className="modal-close" onClick={p.onClose} aria-label="关闭">✕</button>
        </div>
        <div className="modal-body">
          {error && <div className="conflict-banner">{error}</div>}
          <div className="mirror-meta">
            <div className="mirror-title">{s.title}</div>
            <div className="mirror-line">
              <span>源身份 <code>{s.source_id}</code></span>
              <span>源事件号 <code>{s.source_event_no}</code></span>
              <span>源修订 <code>r{s.revision}</code></span>
            </div>
            <div className="mirror-line">
              <span>UTC <code>{utcLabel(s.start_utc_min)} → {utcLabel(s.end_utc_min)}</code></span>
              <span>显示日 {s.date} {minToHHMM(s.start_local_min)}–{minToHHMM(s.end_local_min)}</span>
            </div>
            <div className="resolve-note warn">
              该事件来自只读订阅源，时间与标题由合作方决定，{`不能在本地直接编辑/删除`}；
              源端删除后这里会消失。你只能给它登记<b>本地颜色</b>与<b>私密备注</b>
              （键为「源身份 + 源事件号」，源删除后备注保留为「失去来源」）。
            </div>
          </div>

          <div className="form-grid" style={{ marginTop: 12 }}>
            <div className="field full">
              <label>本地颜色（仅影响我在本次订阅中的显示）</label>
              <div className="color-swatches">
                <button
                  type="button"
                  className={`swatch ${localColor === null ? 'active' : ''}`}
                  style={{ background: 'transparent', border: '1px dashed var(--border-strong)' }}
                  title="不设自定义颜色"
                  onClick={() => setLocalColor(null)}
                />
                {LOCAL_COLORS.map((c) => (
                  <button
                    key={c}
                    type="button"
                    className={`swatch ${localColor === c ? 'active' : ''}`}
                    style={{ background: c }}
                    aria-label={`本地颜色 ${c}`}
                    onClick={() => setLocalColor(c)}
                  />
                ))}
              </div>
            </div>
            <div className="field full">
              <label>私密备注（仅自己可见，不同步到源）</label>
              <textarea
                rows={4}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="例如：参会人名单、需要提前准备的合同……"
                maxLength={10000}
              />
            </div>
            {existing && (
              <div className="field full">
                <div className={`resolve-note ${existing.status === 'orphaned' ? 'err' : 'ok'}`}>
                  {existing.status === 'orphaned'
                    ? '该备注当前处于「失去来源」：对应源事件已被删除或订阅已取消，备注仍为你保留。'
                    : '该备注已挂在「源身份 + 源事件号」上，与可见镜像同步。'}
                </div>
              </div>
            )}
          </div>
        </div>
        <div className="modal-foot">
          <button className="btn danger" onClick={clearNote} disabled={busy || !existing} style={{ marginRight: 'auto' }}>
            清除本地备注
          </button>
          <button className="btn ghost" onClick={p.onClose} disabled={busy}>关闭</button>
          <button className="btn" onClick={save} disabled={busy || s.source_event_no == null}>
            {busy ? <span className="spinner" /> : null} 保存本地颜色/备注
          </button>
        </div>
      </div>
    </div>
  );
}
