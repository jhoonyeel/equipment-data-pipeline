import { queryOptions } from '@tanstack/react-query';
import { dashboardApi } from './dashboard';

export const queryKeys = {
  equipment: ['equipment'] as const,
  files: {
    all: ['files'] as const,
    byEquipment: (equipment: string) => ['files', equipment] as const,
  },
  file: (id: number) => ['file', id] as const,
};

export const dashboardQueries = {
  equipment: () =>
    queryOptions({
      queryKey: queryKeys.equipment,
      queryFn: dashboardApi.equipment,
      refetchInterval: 10000,
    }),
  files: (equipment: string) =>
    queryOptions({
      queryKey: queryKeys.files.byEquipment(equipment),
      queryFn: () => dashboardApi.files(equipment),
      refetchInterval: 10000,
    }),
  file: (id: number) =>
    queryOptions({
      queryKey: queryKeys.file(id),
      queryFn: () => dashboardApi.file(id),
      refetchInterval: 10000,
    }),
};
