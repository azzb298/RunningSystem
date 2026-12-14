import { request } from "./api";
export type Features = { plans: boolean; personal_plans?: boolean; assistant: boolean; fortune: boolean; pet: boolean; school_header: boolean; plan_generation?: boolean; run_feedback?: boolean; daily_fortune?: boolean };
export const BASE_FEATURES: Features = { plans: false, assistant: false, fortune: false, pet: false, school_header: false, plan_generation: false, run_feedback: false, daily_fortune: false };
// S10 core daily fortune is core-only and opt-in; the legacy fortune gate is unchanged.
export function dailyFortune(f: Features): boolean { return f.daily_fortune === true; }
export function planGeneration(f: Features): boolean { return f.plan_generation === true; }
export function runFeedback(f: Features): boolean { return f.run_feedback === true || f.assistant === true; }
export async function features(): Promise<Features> {
  // Fail closed/offline into the free-running UI; never restore future modules
  // from stale local state. Active run recovery is independent of this request.
  try {
    const r = await request<{ features: Features }>("GET", "/capabilities");
    return { ...BASE_FEATURES, ...r.features };
  } catch { return { ...BASE_FEATURES }; }
}
