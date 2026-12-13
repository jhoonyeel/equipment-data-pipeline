import type {
  Detail,
  Equipment,
  FileEvent,
  FileItem,
  RollbackResult,
  Session,
  Version,
} from '@/types/models';
import type {
  EquipmentDto,
  FileDetailDto,
  FileDto,
  FileEventDto,
  RollbackResponseDto,
  SessionDto,
  VersionDto,
} from './dto';

export const mapSession = (dto: SessionDto): Session => ({
  username: dto.username,
  csrf: dto.csrf,
});

export const mapEquipment = (dto: EquipmentDto): Equipment => ({
  equipment: dto.equipment,
  online: dto.online,
  activity: dto.activity,
  lastSeen: dto.last_seen,
  lastCompleted: dto.last_completed,
  pending: dto.pending,
  retrying: dto.retrying,
  failed: dto.failed,
  initialFailures: dto.initial_failures,
  localPending: dto.local_pending,
  localRetrying: dto.local_retrying,
  localFailures: dto.local_failures,
});

export const mapFile = (dto: FileDto): FileItem => ({
  id: dto.id,
  equipment: dto.equipment,
  path: dto.path,
  activeVersionId: dto.active_version_id,
  lastSequence: dto.last_sequence,
  sourceState: dto.source_state,
});

export const mapVersion = (dto: VersionDto): Version => ({
  id: dto.id,
  sha256: dto.sha256,
  createdAt: dto.created_at,
  available: dto.available,
});

export const mapFileEvent = (dto: FileEventDto): FileEvent => ({
  kind: dto.kind,
  createdAt: dto.created_at,
  versionId: dto.version_id,
  ...(dto.sequence !== undefined && { sequence: dto.sequence }),
  ...(dto.job_id !== undefined && { jobId: dto.job_id }),
  ...(dto.request_id !== undefined && { requestId: dto.request_id }),
});

export const mapFileDetail = (dto: FileDetailDto): Detail => ({
  file: mapFile(dto.file),
  versions: dto.versions.map(mapVersion),
  events: dto.events.map(mapFileEvent),
});

export const mapRollbackResult = (dto: RollbackResponseDto): RollbackResult => ({
  requestId: dto.request_id,
  versionId: dto.version_id,
  activeVersionId: dto.active_version_id,
});
