/** Data Server HTTP 응답과 요청의 필드 이름을 그대로 표현한다. */
export type EquipmentDto = {
  equipment: string;
  online: boolean;
  activity: string | null;
  last_seen: string | null;
  last_completed: string | null;
  pending: number;
  retrying: number;
  failed: number;
  initial_failures: number;
  local_pending: number | null;
  local_retrying: number | null;
  local_failures: number | null;
};

export type FileDto = {
  id: number;
  equipment: string;
  path: string;
  active_version_id: number | null;
  last_sequence: number;
  state_token: string;
  source_state: 'present' | 'deleted' | 'unknown';
};

export type VersionDto = {
  id: number;
  sha256: string;
  created_at: string;
  available: boolean;
};

export type FileEventDto = {
  kind: string;
  created_at: string;
  version_id: number | null;
  sequence?: number;
  job_id?: string;
  request_id?: string;
};

export type FileDetailDto = {
  file: FileDto;
  versions: VersionDto[];
  events: FileEventDto[];
};

export type RollbackRequestDto = {
  request_id: string;
  version_id: number;
  expected_active_version_id: number | null;
  expected_state_token: string | null;
  confirm_only: boolean;
};
export type RollbackResponseDto = {
  request_id: string;
  version_id: number;
  active_version_id: number;
};
