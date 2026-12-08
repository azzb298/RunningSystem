import { request } from "./api";

export type PetStage = "egg" | "youth" | "adult" | "archived" | "expired";
export type Pet = {
  id: string; stage: PetStage; energy: number; energy_target?: number;
  progress?: number; stage_started_at: string; archived_at: string | null;
  earliest_transition_at?: string; deadline_at?: string; expires_at?: string;
  in_grace?: boolean; rules: { prototype: boolean; version: string };
};
export type PetState = { prototype: boolean; as_of: string; current: Pet | null };
export type PetEvent = {
  id: string; kind: string; pet_id: string;
  payload: { amount?: number }; created_at: string;
};
export type PetPage<T> = { items: T[]; next_offset: number | null };
export const getPetState = () => request<PetState>("GET", "/me/pet-state");
export const getPetEvents = () => request<PetPage<PetEvent>>("GET", "/me/pet-events?limit=20");
export const getPetCollection = (offset = 0) => request<PetPage<Pet>>("GET", `/me/pet-collection?limit=20&offset=${offset}`);

export function petView(pet: Pet | null, asOf: string) {
  const stage = pet?.stage || "empty";
  const title = { empty: "等待一颗鸡蛋", egg: "鸡蛋期", youth: "青年期", adult: "成年期", archived: "已归档", expired: "本轮已结束" }[stage];
  const energyLabel = stage === "egg" ? "孵化能量" : stage === "adult" ? "归档能量" : "成长能量";
  const percent = Math.round(Math.max(0, Math.min(1, pet?.progress || 0)) * 100);
  const remaining = pet?.expires_at ? Math.max(0, Math.ceil((Date.parse(pet.expires_at) - Date.parse(asOf)) / 86400000)) : 0;
  return {
    stage, title, energyLabel, percent,
    subtitle: pet ? `${energyLabel} ${percent}%` : "跑步有机会获得鸡蛋",
    energyText: pet ? `${pet.energy} / ${pet.energy_target ?? "—"}` : "",
    timeText: pet ? (pet.in_grace ? `超时保留中，距消失不足 ${remaining} 天` : `距本阶段消失期限约 ${remaining} 天`) : "开始一段新的陪伴",
    deadlineText: formatPetDate(pet?.deadline_at),
    earliestText: formatPetDate(pet?.earliest_transition_at),
    image: stage === "youth" ? "/assets/pets/youth.png" : stage === "adult" || stage === "archived" ? "/assets/pets/adult.png" : "",
    warning: !!pet?.in_grace,
  };
}
export function formatPetDate(value?: string | null) {
  if (!value) return "—";
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? "—" : `${time.getMonth() + 1}月${time.getDate()}日 ${String(time.getHours()).padStart(2, "0")}:${String(time.getMinutes()).padStart(2, "0")}`;
}
export function eventText(event: PetEvent) {
  return ({ egg: "获得一颗鸡蛋，新的陪伴开始了", energy: `本次跑步增加 ${event.payload.amount || 0} 能量`, youth: "小鸡孵化了，进入青年期", adult: "小鸡长大了，进入成年期", archived: "养成完成，已收录图鉴", expired: "本轮养成已结束，图鉴会保留" } as Record<string, string>)[event.kind] || "养成状态已更新";
}
