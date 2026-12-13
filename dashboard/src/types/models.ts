/** 화면과 쿼리에서 사용하는 애플리케이션 모델이다. */
export type Session = {
  username: string;
  csrf: string;
};

export type Equipment = {
  equipment: string;
  online: boolean;
  activity: string | null;
  lastSeen: string | null;
  lastCompleted: string | null;
  pending: number;
  retrying: number;
  failed: number;
  initialFailures: number;
  localPending: number | null;
  localRetrying: number | null;
  localFailures: number | null;
};

export type FileItem = {
  id: number;
  equipment: string;
  path: string;
  activeVersionId: number | null;
  lastSequence: number;
  sourceState: 'present' | 'deleted' | 'unknown';
};

export type Version = {
  id: number;
  sha256: string;
  createdAt: string;
  available: boolean;
};

export type FileEvent = {
  kind: string;
  createdAt: string;
  versionId: number | null;
  sequence?: number;
  jobId?: string;
  requestId?: string;
};

export type Detail = {
  file: FileItem;
  versions: Version[];
  events: FileEvent[];
};

export type RollbackResult = {
  requestId: string;
  versionId: number;
  activeVersionId: number;
};
