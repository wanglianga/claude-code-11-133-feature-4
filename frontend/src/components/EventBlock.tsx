import type { LayoutAssignment, Slice } from '../api/client';
import { minToHHMM } from '../utils/date';
import { PX_PER_MIN, effectiveColor, withAlpha } from '../calendar/viewUtils';

interface Props {
  slice: Slice;
  assignment: LayoutAssignment;
  color: string;
  conflict: boolean;
  sourceDragging: boolean;
  onMovePointerDown: (e: React.PointerEvent<HTMLDivElement>) => void;
  onResizePointerDown: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerMove: (e: React.PointerEvent<HTMLDivElement>) => void;
  onPointerUp: (e: React.PointerEvent<HTMLDivElement>) => void;
}

export default function EventBlock(p: Props) {
  const { slice: s, assignment: a } = p;
  const height = Math.max(22, (a.end - a.start) * PX_PER_MIN);
  const leftPct = (a.col / a.cols) * 100;
  const widthPct = 100 / a.cols;
  const endLabel = s.end_local_min >= 1440 ? '24:00' : minToHHMM(s.end_local_min);
  const startLabel = minToHHMM(s.start_local_min);
  const isMirror = Boolean(s.is_mirror);
  // 镜像事件用「本地颜色」优先；用户可为源事件登记自己的颜色
  const color = effectiveColor({ isMirror, localColor: s.local_color, calendarColor: p.color });

  const title = isMirror
    ? `${s.title}\n${s.date} ${startLabel}–${endLabel}（显示区本地）\nUTC ${s.start_utc_min}–${s.end_utc_min} 分钟坐标 · 源 r${s.revision}\n🔒 订阅镜像（只读，源身份 ${s.source_id ?? '?'} · 源事件号 ${s.source_event_no ?? '?'}）${
        s.has_private_note ? '\n🔖 含本地私密备注' : ''
      }${s.local_color ? `\n🎨 本地颜色 ${s.local_color}` : ''}`
    : `${s.title}\n${s.date} ${startLabel}–${endLabel}（显示区本地）\nUTC ${s.start_utc_min}–${s.end_utc_min} 分钟坐标 · 修订 r${s.revision}${p.conflict ? '\n⚠ 与其他日程存在 UTC 交叠冲突' : ''}`;

  return (
    <div
      data-event-block={s.event_uid}
      data-mirror={isMirror ? '1' : undefined}
      className={`event-block ${p.conflict ? 'conflict' : ''} ${p.sourceDragging ? 'dragging-source' : ''} ${isMirror ? 'mirror' : ''}`}
      style={{
        top: `${a.start * PX_PER_MIN}px`,
        height: `${height}px`,
        left: `calc(${leftPct}% + 3px)`,
        width: `calc(${widthPct}% - 6px)`,
        background: withAlpha(color, '26'),
        borderLeftColor: color,
      }}
      title={title}
      onPointerDown={isMirror ? undefined : p.onMovePointerDown}
      onPointerMove={isMirror ? undefined : p.onPointerMove}
      onPointerUp={isMirror ? undefined : p.onPointerUp}
    >
      {isMirror && <span className="eb-mirror-tag" title="只读订阅镜像">🔒 订阅</span>}
      {p.conflict && <span className="eb-conflict-tag">⚠ 冲突</span>}
      {isMirror && s.has_private_note && (
        <span className="eb-note-tag" title={s.private_note || '本地私密备注'}>
          🔖
        </span>
      )}
      <div className="eb-title">{s.title}</div>
      <div className="eb-time">
        {startLabel}–{endLabel} · {s.calendar_name}
      </div>
      {!isMirror && (
        <div
          className="eb-resize"
          title="拖动调整结束时间（重新反解并核正时长）"
          onPointerDown={p.onResizePointerDown}
        />
      )}
    </div>
  );
}
