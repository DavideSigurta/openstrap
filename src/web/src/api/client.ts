import type {
  AuthLogoutResponse,
  AuthMeResponse,
  AuthSessionResponse,
  BaselinesListResponse,
  CoachBriefResponse,
  DailyMetricsListResponse,
  DeleteManualWorkoutResponse,
  DevicesListResponse,
  ExportDownloadParams,
  ExportDownloadResult,
  ExportFormat,
  ExportKind,
  HrIntradayResponse,
  LabSimulateRequest,
  LabSimulateResponse,
  ManualWorkoutRequest,
  ManualWorkoutResponse,
  SleepDetailResponse,
  UserProfileHistoryResponse,
  UserProfileRequest,
  UserProfileResponse,
  WorkoutHrPreviewResponse,
  WorkoutSeriesResponse,
  WorkoutsListResponse,
} from './types';

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

type UnauthorizedHandler = () => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'DELETE';
  body?: unknown;
  signal?: AbortSignal;
  suppressUnauthorizedEvent?: boolean;
}

function buildUrl(path: string, params?: Record<string, string | number | boolean | null | undefined>): string {
  if (!params) return path;
  const qs = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val !== undefined && val !== null && val !== '') {
      qs.set(key, String(val));
    }
  }
  const query = qs.toString();
  return query ? `${path}?${query}` : path;
}

async function executeFetch(
  path: string,
  options: RequestOptions & { accept?: string } = {},
): Promise<Response> {
  const {
    method = 'GET',
    body,
    signal,
    suppressUnauthorizedEvent = false,
    accept = 'application/json',
  } = options;
  const headers: Record<string, string> = {
    Accept: accept,
  };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }

  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw err;
    }
    throw new ApiError(0, 'Unable to reach the server.');
  }

  if (response.status === 401) {
    if (!suppressUnauthorizedEvent && unauthorizedHandler) {
      unauthorizedHandler();
    }
    const detail = await readErrorDetail(response, 'Unauthenticated session.');
    throw new ApiError(401, detail);
  }

  if (!response.ok) {
    const detail = await readErrorDetail(response, `Server error (${response.status}).`);
    throw new ApiError(response.status, detail);
  }

  return response;
}

async function requestJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await executeFetch(path, { ...options, accept: 'application/json' });
  return (await response.json()) as T;
}

async function requestText(
  path: string,
  accept: string,
  options: RequestOptions = {},
): Promise<string> {
  const response = await executeFetch(path, { ...options, accept });
  return await response.text();
}

function parseContentDispositionFilename(header: string | null, fallback: string): string {
  if (!header) return fallback;

  const utf8Match = /filename\*\s*=\s*UTF-8''([^;\s]+)/i.exec(header);
  if (utf8Match?.[1]) {
    try {
      const decoded = decodeURIComponent(utf8Match[1]).replace(/[/\\]/g, '_').trim();
      if (decoded) return decoded;
    } catch {
      // Ignore malformed URI percent-encoding
    }
  }

  const quotedMatch = /filename\s*=\s*"([^"]+)"/i.exec(header);
  if (quotedMatch?.[1]) {
    const cleaned = quotedMatch[1].replace(/[/\\]/g, '_').trim();
    if (cleaned) return cleaned;
  }

  const bareMatch = /filename\s*=\s*([^;\s]+)/i.exec(header);
  if (bareMatch?.[1]) {
    const cleaned = bareMatch[1].replace(/[/\\"]/g, '_').trim();
    if (cleaned) return cleaned;
  }

  return fallback;
}

async function readErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const data = (await response.json()) as { detail?: unknown };
    if (typeof data.detail === 'string' && data.detail.trim()) {
      return data.detail;
    }
    if (Array.isArray(data.detail) && data.detail.length > 0) {
      const first = data.detail[0] as { msg?: unknown };
      if (typeof first?.msg === 'string' && first.msg.trim()) {
        return first.msg;
      }
    }
  } catch {
    // Non-JSON error body
  }
  return fallback;
}

export const api = {
  authMe(signal?: AbortSignal): Promise<AuthMeResponse> {
    return requestJson<AuthMeResponse>('/v1/auth/me', {
      signal,
      suppressUnauthorizedEvent: true,
    });
  },

  createSession(token: string): Promise<AuthSessionResponse> {
    return requestJson<AuthSessionResponse>('/v1/auth/session', {
      method: 'POST',
      body: { token },
      suppressUnauthorizedEvent: true,
    });
  },

  logout(): Promise<AuthLogoutResponse> {
    return requestJson<AuthLogoutResponse>('/v1/auth/logout', {
      method: 'POST',
      suppressUnauthorizedEvent: true,
    });
  },

  listDevices(signal?: AbortSignal): Promise<DevicesListResponse> {
    return requestJson<DevicesListResponse>('/v1/devices', { signal });
  },

  getDailyMetrics(
    deviceId: string,
    opts: { startDay?: string; endDay?: string; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<DailyMetricsListResponse> {
    const url = buildUrl('/v1/metrics/daily', {
      device_id: deviceId,
      start_day: opts.startDay,
      end_day: opts.endDay,
      limit: opts.limit,
    });
    return requestJson<DailyMetricsListResponse>(url, { signal });
  },

  getBaselines(
    deviceId: string,
    opts: { startDay?: string; endDay?: string; limit?: number; metricId?: string } = {},
    signal?: AbortSignal,
  ): Promise<BaselinesListResponse> {
    const url = buildUrl('/v1/metrics/baselines', {
      device_id: deviceId,
      start_day: opts.startDay,
      end_day: opts.endDay,
      limit: opts.limit,
      metric_id: opts.metricId,
    });
    return requestJson<BaselinesListResponse>(url, { signal });
  },

  getHrIntraday(
    deviceId: string,
    day: string,
    bucketMin = 5,
    signal?: AbortSignal,
    tzOffsetMin?: number | null,
  ): Promise<HrIntradayResponse> {
    const url = buildUrl('/v1/metrics/hr-intraday', {
      device_id: deviceId,
      day,
      bucket_min: bucketMin,
      tz_offset_min: tzOffsetMin,
    });
    return requestJson<HrIntradayResponse>(url, { signal });
  },

  async getSleepDetail(
    deviceId: string,
    opts: { day?: string; startTs?: string; includeNaps?: boolean },
    signal?: AbortSignal,
  ): Promise<SleepDetailResponse | null> {
    const url = buildUrl('/v1/sleep/detail', {
      device_id: deviceId,
      day: opts.day,
      start_ts: opts.startTs,
      include_naps: opts.includeNaps ?? true,
    });
    try {
      return await requestJson<SleepDetailResponse>(url, { signal });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        return null;
      }
      throw err;
    }
  },

  listWorkouts(
    deviceId: string,
    opts: { startDay?: string; endDay?: string; category?: string; tag?: string; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<WorkoutsListResponse> {
    const url = buildUrl('/v1/workouts', {
      device_id: deviceId,
      start_day: opts.startDay,
      end_day: opts.endDay,
      category: opts.category,
      tag: opts.tag,
      limit: opts.limit,
    });
    return requestJson<WorkoutsListResponse>(url, { signal });
  },

  getWorkoutSeries(
    workoutId: string,
    deviceId?: string,
    postWindowS = 180,
    signal?: AbortSignal,
  ): Promise<WorkoutSeriesResponse> {
    const url = buildUrl(`/v1/workouts/${encodeURIComponent(workoutId)}/series`, {
      device_id: deviceId,
      post_window_s: postWindowS,
    });
    return requestJson<WorkoutSeriesResponse>(url, { signal });
  },

  getWorkoutHrPreview(
    deviceId: string,
    startTs: string,
    endTs: string,
    signal?: AbortSignal,
  ): Promise<WorkoutHrPreviewResponse> {
    const url = buildUrl('/v1/workouts/hr-preview', {
      device_id: deviceId,
      start_ts: startTs,
      end_ts: endTs,
    });
    return requestJson<WorkoutHrPreviewResponse>(url, { signal });
  },

  upsertManualWorkout(payload: ManualWorkoutRequest): Promise<ManualWorkoutResponse> {
    return requestJson<ManualWorkoutResponse>('/v1/workouts/manual', {
      method: 'POST',
      body: payload,
    });
  },

  deleteManualWorkout(workoutId: string): Promise<DeleteManualWorkoutResponse> {
    return requestJson<DeleteManualWorkoutResponse>(
      `/v1/workouts/manual/${encodeURIComponent(workoutId)}`,
      { method: 'DELETE' },
    );
  },

  simulateLab(
    payload: LabSimulateRequest,
    signal?: AbortSignal,
  ): Promise<LabSimulateResponse> {
    return requestJson<LabSimulateResponse>('/v1/lab/simulate', {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  getCoachBriefJson(
    deviceId: string,
    days: number,
    signal?: AbortSignal,
  ): Promise<CoachBriefResponse> {
    const url = buildUrl('/v1/coach/brief', {
      device_id: deviceId,
      days,
      format: 'json',
    });
    return requestJson<CoachBriefResponse>(url, { signal });
  },

  getCoachBriefMarkdown(
    deviceId: string,
    days: number,
    signal?: AbortSignal,
  ): Promise<string> {
    const url = buildUrl('/v1/coach/brief', {
      device_id: deviceId,
      days,
      format: 'markdown',
    });
    return requestText(url, 'text/markdown, text/plain', { signal });
  },

  async downloadExport(
    kind: ExportKind,
    format: ExportFormat,
    params: ExportDownloadParams,
    signal?: AbortSignal,
  ): Promise<ExportDownloadResult> {
    const url = buildUrl(`/v1/export/${kind}.${format}`, {
      device_id: params.deviceId,
      start_day: params.startDay,
      end_day: params.endDay,
      category: kind === 'workouts' ? params.category : undefined,
      tag: kind === 'workouts' ? params.tag : undefined,
    });
    const accept = format === 'csv' ? 'text/csv, text/plain' : 'application/json';
    const response = await executeFetch(url, { accept, signal });
    const blob = await response.blob();
    const fallbackName = `openstrap_${kind}_${params.deviceId}.${format}`;
    const filename = parseContentDispositionFilename(
      response.headers.get('Content-Disposition'),
      fallbackName,
    );
    return { blob, filename };
  },

  async getProfile(deviceId: string, signal?: AbortSignal): Promise<UserProfileResponse | null> {
    const url = buildUrl('/v1/profile', { device_id: deviceId });
    try {
      return await requestJson<UserProfileResponse>(url, { signal });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        return null;
      }
      throw err;
    }
  },

  upsertProfile(req: UserProfileRequest): Promise<UserProfileResponse> {
    return requestJson<UserProfileResponse>('/v1/profile', {
      method: 'POST',
      body: req,
    });
  },

  getProfileHistory(
    deviceId: string,
    limit = 50,
    signal?: AbortSignal,
  ): Promise<UserProfileHistoryResponse> {
    const url = buildUrl('/v1/profile/history', { device_id: deviceId, limit });
    return requestJson<UserProfileHistoryResponse>(url, { signal });
  },
};
