import { describe, expect, it } from 'vitest';
import { effectiveColor, utcLabelFromMin, withAlpha } from './viewUtils';

describe('订阅镜像显示辅助（纯函数）', () => {
  it('镜像事件优先用本地颜色，缺省用日历颜色', () => {
    expect(effectiveColor({ isMirror: true, localColor: '#ff8800', calendarColor: '#0d9488' })).toBe('#ff8800');
    expect(effectiveColor({ isMirror: true, localColor: null, calendarColor: '#0d9488' })).toBe('#0d9488');
    expect(effectiveColor({ isMirror: true, localColor: '', calendarColor: '#0d9488' })).toBe('#0d9488');
  });

  it('本地事件始终用日历颜色（本地颜色不作用于非镜像）', () => {
    expect(effectiveColor({ isMirror: false, localColor: '#ff8800', calendarColor: '#4f6ef7' })).toBe('#4f6ef7');
    expect(effectiveColor({ calendarColor: '#4f6ef7' })).toBe('#4f6ef7');
  });

  it('UTC 分钟标签严格按 epoch 2026-01-01T00:00Z 计算，不读浏览器时区', () => {
    expect(utcLabelFromMin(0)).toBe('2026-01-01T00:00Z');
    expect(utcLabelFromMin(60)).toBe('2026-01-01T01:00Z');
    expect(utcLabelFromMin(1350)).toBe('2026-01-01T22:30Z');
    expect(utcLabelFromMin(-60)).toBe('2025-12-31T23:00Z');
    expect(utcLabelFromMin(1410)).toBe('2026-01-01T23:30Z');
    expect(utcLabelFromMin(1440)).toBe('2026-01-02T00:00Z');
  });

  it('withAlpha 仅对标准 #rrggbb 附加 alpha', () => {
    expect(withAlpha('#ff8800', '26')).toBe('#ff880026');
    expect(withAlpha('nothex', '26')).toBe('nothex');
  });
});
