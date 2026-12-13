import { expect, request } from '@playwright/test';
import type { FullConfig } from '@playwright/test';

// Seed the isolated demo archive before workers start. The UI test can then
// generate its first closing report without competing for the research lock.
export default async function prepareArchive(config: FullConfig) {
  const api = await request.newContext({ baseURL: config.projects[0].use.baseURL });
  try {
    const report = await api.post('/api/v1/research/run', { data: { period: 'weekly' } });
    await expect(report).toBeOK();
  } finally {
    await api.dispose();
  }
}
