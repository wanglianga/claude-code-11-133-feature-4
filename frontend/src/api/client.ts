/** 后端 API 客户端：token 管理、operation_id 注入、统一错误。 */

export const TOKEN_KEY = 'ftc_token_v1';
export const USER_KEY = 'ftc_user_v1';
export const ZONE_KEY = 'ftc_zone_v1';
export const VIEW_KEY = 'ftc_view_v1';

export interface UserInfo {
  id: number;
  username: string;
  display_name: string;
}

export interface CalendarInfo {
  id: number;
  owner_id: number;
  name: string;
  color: string;
  is_visible: boolean;
  created_at?: string | null;
}
export interface EventInfo {
  id: number;
  uid: string;
  calendar_id: number;
  title: string;
  description: string;
  created_zone_id: string;
  start_utc_min: number;
  end_utc_min: number;
  duration_min: number;
  revision: number;
  seed_key?: string | null;
  // 订阅镜像标记
  origin?: 'local' | 'mirror';
  subscription_id?: number | null;
  source_id?: string | null;
  source_event_no?: number | null;
  is_mirror?: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface Candidate {
  utc_min: number;
  offset_min: number;
  segment_index: number;
  utc_label: string;
  local_label: string;
}

export interface OffsetTable {
  schema: string;
  epoch_utc: string;
  zones: Array<{
    id: string;
    name: string;
    description?: string;
    segments: Array<{ start_utc_min: number; end_utc_min: number; offset_min: number }>;
  }>;
}

export interface GeometryPiece {
  start_utc_min: number;
  end_utc_min: number;
  start_local_min: number;
  end_local_min: number;
  offset_min: number;
}

export interface Slice {
  key: string;
  event_uid: string;
  event_no: number;
  calendar_id: number;
  calendar_name: string;
  color: string;
  title: string;
  description: string;
  created_zone_id: string;
  revision: number;
  date: string;
  start_utc_min: number;
  end_utc_min: number;
  start_local_min: number;
  end_local_min: number;
  layout_start: number;
  layout_end: number;
  geometry: GeometryPiece[];
  // 订阅镜像标记（本地事件为 local / 无）
  origin?: 'local' | 'mirror';
  is_mirror?: boolean;
  source_id?: string | null;
  source_event_no?: number | null;
  local_color?: string | null;
  private_note?: string;
  has_private_note?: boolean;
}

export interface Anomaly {
  kind: 'gap' | 'fold';
  start_min: number;
  end_min: number;
  segments?: number[];
  candidates?: Candidate[];
}

export interface LayoutAssignment {
  key: string;
  event_uid: string;
  event_no: number;
  group_id: number;
  col: number;
  cols: number;
  start: number;
  end: number;
}

export interface LayoutGroup {
  group_id: number;
  item_keys: string[];
  event_uids: string[];
  max_columns: number;
  range_start: number;
  range_end: number;
}

export interface DayPayload {
  date: string;
  anomalies: Anomaly[];
  slices: Slice[];
  layout: {
    items: Array<Record<string, unknown>>;
    groups: LayoutGroup[];
    assignments: Record<string, LayoutAssignment>;
  };
  layout_problems: string[];
}

export interface GridResponse {
  zone: { id: string; name: string };
  start_date: string;
  days: number;
  end_date: string;
  table_epoch_utc: string;
  days_payload: DayPayload[];
  events: EventInfo[];
  conflict_pairs: Array<{ event_uid_a: string; event_uid_b: string }>;
}

export interface LocalTimeInput {
  date: string;
  minute_of_day: number;
  choice?: 'earlier' | 'later' | number | null;
}

export interface EventCreateBody {
  calendar_id: number;
  title: string;
  description?: string;
  created_zone_id: string;
  start: LocalTimeInput;
  end: LocalTimeInput;
  operation_id?: string;
}

export interface EventUpdateBody {
  title?: string;
  description?: string;
  calendar_id?: number;
  created_zone_id?: string;
  start?: LocalTimeInput;
  end?: LocalTimeInput;
  start_utc_min?: number;
  end_utc_min?: number;
  expected_revision?: number;
  operation_id?: string;
}

export interface MutationResult {
  event: EventInfo;
  conflicts?: EventInfo[];
  conflict_count?: number;
  operation_id?: string;
}

// ---- 只读日历订阅 ----
export interface SourceInfo {
  source_id: string;
  name: string;
  snapshot_id: number;
  event_count: number;
  latest_seq: number;
  retained_from: number;
}

export interface SubscriptionInfo {
  id: number;
  owner_id: number;
  source_id: string;
  source_name: string;
  calendar_id: number | null;
  protocol: 'snapshot' | 'incremental';
  color: string;
  is_active: boolean;
  generation: number;
  cursor: number;
  snapshot_id: number;
  listing_hash: string | null;
  last_sync_at: string | null;
  last_sync_mode: string | null;
  mirror_count?: number | null;
  orphaned_note_count?: number | null;
  created_at?: string | null;
}

export interface MirrorItem {
  event: {
    uid: string;
    title: string;
    start_utc_min: number;
    end_utc_min: number;
    revision: number;
    source_event_no: number;
    source_id: string;
    origin: 'mirror';
    is_mirror: true;
  };
  local_color: string | null;
  private_note: string;
  annotation_status: 'attached' | 'orphaned' | null;
}

export interface MirrorView {
  subscription: SubscriptionInfo;
  items: MirrorItem[];
  orphaned_annotations: AnnotationInfo[];
}

export interface AnnotationInfo {
  id: number;
  source_id: string;
  source_event_no: number;
  color: string | null;
  note: string;
  status: 'attached' | 'orphaned';
  last_title: string | null;
  last_start_utc_min: number | null;
  last_end_utc_min: number | null;
  updated_at: string | null;
}

export interface SyncResult {
  mode: string;
  snapshot_id?: number;
  listing_hash?: string;
  cursor_after?: number;
  rebuilt_after_expiry?: boolean;
  stats?: Record<string, number>;
  pages?: number;
  listed_total?: number;
  subscription?: SubscriptionInfo;
}

export interface SubscriptionStats {
  subscription_id: number;
  source_id: string;
  mirror_count: number;
  snapshot_id: number;
  source_total: number;
  cursor: number;
  latest_seq: number;
  full_listing_bytes: number;
  full_listing_requests: number;
  incremental_bytes: number;
  incremental_requests: number;
  pending_changes: number;
}

export class ApiClientError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    const d = detail as { message?: string; error?: string } | null;
    super(d?.message || `请求失败 (${status})`);
    this.name = 'ApiClientError';
    this.status = status;
    this.detail = detail;
  }
  get errorCode(): string | undefined {
    return (this.detail as { error?: string } | null)?.error;
  }
}

export function newOperationId(): string {
  const rnd =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID().replace(/-/g, '')
      : `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
  return `op-${rnd}`;
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}
export function saveAuth(token: string, user: UserInfo): void {
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(USER_KEY, JSON.stringify(user));
}
export function loadUser(): UserInfo | null {
  try {
    const raw = localStorage.getItem(USER_KEY);
    return raw ? (JSON.parse(raw) as UserInfo) : null;
  } catch {
    return null;
  }
}
export function clearAuth(): void {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

async function request<T>(method: string, path: string, body?: unknown, operationId?: string): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (operationId) headers['X-Operation-Id'] = operationId;
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (networkErr) {
    throw new ApiClientError(0, { error: 'NETWORK_ERROR', message: `网络请求失败：${(networkErr as Error).message}` });
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    // 令牌失效：清理本地会话并通知 App 回到登录页（登录/注册接口的 401 除外）
    if (res.status === 401 && !path.startsWith('/auth/')) {
      clearAuth();
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new Event('ftc:unauthorized'));
      }
    }
    throw new ApiClientError(res.status, data?.detail ?? data);
  }
  return data as T;
}

export const api = {
  register: (username: string, displayName: string, password: string) =>
    request<{ token: string; user: UserInfo }>('POST', '/auth/register', {
      username,
      display_name: displayName,
      password,
    }),
  login: (username: string, password: string) =>
    request<{ token: string; user: UserInfo }>('POST', '/auth/login', { username, password }),
  me: () => request<UserInfo>('GET', '/auth/me'),
  logout: () => request<{ ok: boolean }>('POST', '/auth/logout'),

  table: () => request<OffsetTable>('GET', '/tz/table'),
  resolveLocal: (zoneId: string, date: string, minuteOfDay: number) =>
    request<{ count: number; status: string; solutions: Candidate[] }>('POST', '/tz/resolve-local', {
      zone_id: zoneId,
      date,
      minute_of_day: minuteOfDay,
    }),

  calendars: () => request<{ calendars: CalendarInfo[] }>('GET', '/calendars'),
  createCalendar: (name: string, color: string) =>
    request<{ calendar: CalendarInfo }>('POST', '/calendars', { name, color }),
  updateCalendar: (id: number, patch: Partial<Pick<CalendarInfo, 'name' | 'color' | 'is_visible'>>) =>
    request<{ calendar: CalendarInfo }>('PATCH', `/calendars/${id}`, patch),
  deleteCalendar: (id: number) => request<{ ok: boolean }>('DELETE', `/calendars/${id}`),

  events: (params?: Record<string, number>) => {
    const qs = params ? '?' + new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)])).toString() : '';
    return request<{ events: EventInfo[] }>('GET', `/events${qs}`);
  },
  event: (uid: string) => request<{ event: EventInfo; conflicts: EventInfo[] }>('GET', `/events/${uid}`),
  createEvent: (body: EventCreateBody, opId?: string) =>
    request<MutationResult>('POST', '/events', body, opId ?? body.operation_id),
  updateEvent: (uid: string, body: EventUpdateBody, opId?: string) =>
    request<MutationResult>('PATCH', `/events/${uid}`, body, opId ?? body.operation_id),
  moveEvent: (uid: string, body: { start_utc_min: number; duration_min?: number; expected_revision?: number; operation_id?: string }, opId?: string) =>
    request<MutationResult>('POST', `/events/${uid}/move`, body, opId ?? body.operation_id),
  deleteEvent: (uid: string, operationId?: string, expectedRevision?: number) =>
    request<{ ok: boolean; deleted_uid: string; operation_id: string }>(
      'DELETE',
      `/events/${uid}${expectedRevision !== undefined ? `?expected_revision=${expectedRevision}` : ''}`,
      undefined,
      operationId,
    ),
  operation: (opId: string) =>
    request<{ operation_id: string; kind: string; status_code: number; completed: boolean; response: unknown }>(
      'GET',
      `/operations/${encodeURIComponent(opId)}`,
    ),

  grid: (zoneId: string, startDate: string, days: number, calendarId?: number | null) => {
    const p = new URLSearchParams({ zone_id: zoneId, start_date: startDate, days: String(days) });
    if (calendarId != null) p.set('calendar_id', String(calendarId));
    return request<GridResponse>('GET', `/calendar/grid?${p.toString()}`);
  },
  dayLayout: (zoneId: string, date: string, calendarId?: number | null) => {
    const p = new URLSearchParams({ zone_id: zoneId, date });
    if (calendarId != null) p.set('calendar_id', String(calendarId));
    return request<{ zone: { id: string; name: string }; day: DayPayload; conflict_pairs: unknown[] }>(
      'GET',
      `/calendar/day-layout?${p.toString()}`,
    );
  },

  // ---- 只读日历订阅 ----
  sources: () => request<{ sources: SourceInfo[] }>('GET', '/sources'),
  subscriptions: () => request<{ subscriptions: SubscriptionInfo[] }>('GET', '/subscriptions'),
  subscribe: (sourceId: string, protocol: 'snapshot' | 'incremental', color?: string) =>
    request<{ subscription: SubscriptionInfo }>('POST', '/subscriptions', {
      source_id: sourceId,
      protocol,
      ...(color ? { color } : {}),
    }),
  syncSubscription: (id: number, body?: { mode?: 'auto' | 'snapshot' | 'incremental'; rebuild_if_expired?: boolean; page_size?: number; expected_generation?: number }) =>
    request<SyncResult>('POST', `/subscriptions/${id}/sync`, body ?? { mode: 'auto' }),
  rebuildSubscription: (id: number) => request<SyncResult>('POST', `/subscriptions/${id}/rebuild`, {}),
  cancelSubscription: (id: number) =>
    request<{ subscription_id: number; generation: number; removed_mirrors: number; orphaned_notes: number; retained_notes: number }>(
      'POST',
      `/subscriptions/${id}/cancel`,
      {},
    ),
  resubscribe: (id: number) => request<{ subscription: SubscriptionInfo }>('POST', `/subscriptions/${id}/resubscribe`, {}),
  mirror: (id: number) => request<MirrorView>('GET', `/subscriptions/${id}/mirror`),
  subscriptionStats: (id: number, pageSize = 50) =>
    request<SubscriptionStats>('GET', `/subscriptions/${id}/stats?page_size=${pageSize}`),
  annotations: (status?: 'attached' | 'orphaned', sourceId?: string) => {
    const p = new URLSearchParams();
    if (status) p.set('status', status);
    if (sourceId) p.set('source_id', sourceId);
    const qs = p.toString();
    return request<{ annotations: AnnotationInfo[] }>('GET', `/annotations${qs ? '?' + qs : ''}`);
  },
  putAnnotation: (sourceId: string, sourceEventNo: number, patch: { color?: string | null; note?: string }) =>
    request<{ annotation: AnnotationInfo }>(
      'PUT',
      `/annotations/${encodeURIComponent(sourceId)}/${sourceEventNo}`,
      patch,
    ),
  clearAnnotation: (sourceId: string, sourceEventNo: number) =>
    request<{ ok: boolean }>(
      'DELETE',
      `/annotations/${encodeURIComponent(sourceId)}/${sourceEventNo}`,
    ),
};
