import { request } from "./api";
export type Features = { plans: boolean; personal_plans?: boolean; assistant: boolean; fortune: boolean; pet: boolean; school_header: boolean };
export const BASE_FEATURES: Features = { plans: false, assistant: false, fortune: false, pet: false, school_header: false };
export async function features(): Promise<Features> {
  // Fail closed/offline into the free-running UI; never restore future modules
  // from stale local state. Active run recovery is independent of this request.
  try {
    const r = await request<{ features: Features }>("GET", "/capabilities");
    return { ...BASE_FEATURES, ...r.features };
  } catch { return { ...BASE_FEATURES }; }
}
