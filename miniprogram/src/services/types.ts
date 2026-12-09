export type Point = {
  seq: number;
  collected_at: string;
  latitude: number;
  longitude: number;
  accuracy: number;
  speed_mps?: number | null;
};
export type RunEvent = {
  seq: number;
  event_id: string;
  occurred_at: string;
  kind: "pause" | "resume" | "hide" | "show" | "location_gap";
};
export type Coordinate = { latitude: number; longitude: number };
export type LapConfig = {
  checkpoints: Array<Coordinate & { radius_m: number }>;
  direction: "forward" | "reverse";
  debounce_seconds: number;
};
export type Target = {
  distance_m?: number | null;
  duration_s?: number | null;
  min_pace_s_per_km?: number | null;
  max_pace_s_per_km?: number | null;
};
export type ServerRun = {
  id: string;
  client_uuid?: string;
  state: string;
  mode: string;
  venue_id: string | null;
  started_at: string;
  ended_at: string | null;
  snapshot: {
    rules?: Target & { min_distance_m: number; min_laps: number };
    target?: Target;
    venue?: {
      is_demo: boolean;
      lap_config: LapConfig | null;
      boundary?: Coordinate[];
    };
    recording_source?: string;
  };
  statistics: {
    effective_distance_m: number;
    recorded_distance_m: number;
    elapsed_s: number;
    moving_s: number;
    average_pace_s_per_km: number | null;
    calories_kcal: number | null;
    lap_count: number | null;
    quality_flags: string[];
    processed_segments?: number[][];
    splits: Array<{
      kilometre: number;
      pace_s_per_km: number | null;
      quality: string;
    }>;
  } | null;
  validity?: { status: "valid" | "invalid" | "unassessed"; reasons: string[]; source: string };
  extensions?: { eligible: boolean; school_task: string | { status: string; credited?: boolean }; personal_plan: string | { status: string; reasons: string[] }; pet_reward: string | { kind: string; amount?: number; pet_id?: string | null; prototype?: boolean } };
  decision: { status: string; credited: boolean; reasons: string[] } | null;
};
export type StartRequest = {
  client_uuid: string;
  mode: "free" | "custom" | "campus";
  started_at: string;
  venue_id?: string;
  user_plan_id?: string;
  personal_plan_item_id?: string;
  personal_schedule_version?: number;
  plan_version_id?: string;
  cached_target?: Target;
  recording_source: "foreground" | "replay";
};
export type Finish = {
  ended_at: string;
  last_point_seq: number;
  last_event_seq: number;
};
export type Meta = {
  id: string;
  userId: string;
  request: StartRequest;
  target: Target;
  lapConfig?: LapConfig;
  remoteId?: string;
  ackPoint: number;
  ackEvent: number;
  synced: boolean;
  discarded?: boolean;
  updatedAt: string;
  server?: ServerRun;
  notice?: string;
  restored?: boolean;
};
export type Entry =
  | { type: "point"; value: Point }
  | { type: "event"; value: RunEvent }
  | { type: "end"; value: Finish };
export function uuid(): string {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const n = Math.floor(Math.random() * 16);
    return (c === "x" ? n : (n & 3) | 8).toString(16);
  });
}
