import type { Session } from '@/types/models';
import type {
  SessionDto,
  EquipmentDto,
  FileDto,
  FileDetailDto,
  RollbackRequestDto,
  RollbackResponseDto,
} from './dto';
import { mapSession, mapEquipment, mapFile, mapFileDetail, mapRollbackResult } from './mapper';

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(status: number, message: string, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
    credentials: 'same-origin',
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok)
    throw new ApiError(response.status, data.error || '서버에 요청하지 못했습니다.', data.code);
  return data as T;
}

async function getSession(): Promise<Session | null> {
  try {
    return mapSession(await request<SessionDto>('/session/'));
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

export const dashboardApi = {
  session: getSession,

  login: async (username: string, password: string) =>
    mapSession(
      await request<SessionDto>('/session/', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      }),
    ),

  logout: (csrf: string) =>
    request('/session/', {
      method: 'DELETE',
      headers: { 'X-CSRF-Token': csrf },
    }),

  equipment: async () => {
    const data = await request<{ equipment: EquipmentDto[] }>('/dashboard/equipment/');
    return { equipment: data.equipment.map(mapEquipment) };
  },

  files: async (equipment: string) => {
    const data = await request<{ files: FileDto[] }>(
      `/files/?equipment=${encodeURIComponent(equipment)}`,
    );
    return { files: data.files.map(mapFile) };
  },

  file: async (id: number) => mapFileDetail(await request<FileDetailDto>(`/files/${id}/`)),

  rollback: async (
    id: number,
    version: number,
    csrf: string,
    requestId: string,
    expectedActiveVersionId: number | null,
  ) => {
    const payload: RollbackRequestDto = {
      request_id: requestId,
      version_id: version,
      expected_active_version_id: expectedActiveVersionId,
    };
    const data = await request<RollbackResponseDto>(`/files/${id}/rollbacks/`, {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrf },
      body: JSON.stringify(payload),
    });
    return mapRollbackResult(data);
  },
};
