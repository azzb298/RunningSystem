import { Journal } from "./journal";
import { ServerRun } from "./types";
export interface ApiPort {
  request<T>(
    method: string,
    path: string,
    data?: unknown,
    key?: string,
  ): Promise<T>;
}
export class SyncService {
  private pending?: Promise<void>;
  constructor(
    private journal: Journal,
    private api: ApiPort,
  ) {}
  sync(): Promise<void> {
    if (!this.pending)
      this.pending = this.perform().finally(() => {
        this.pending = undefined;
      });
    return this.pending;
  }
  private async perform() {
    const j = this.journal;
    j.flush();
    if (j.meta.synced) return;
    if (!j.meta.remoteId) {
      const run = await this.api.request<ServerRun>(
        "POST",
        "/runs",
        j.meta.request,
        `begin:${j.meta.id}`,
      );
      j.saveMeta({ remoteId: run.id, server: run });
    }
    const path = `/runs/${j.meta.remoteId}`;
    const end = j.ending();
    if (end) {
      // A crash can leave all acknowledgements behind a server that already
      // finished. Validate the same finish intent before attempting any append.
      const remote = await this.api.request<ServerRun>("GET", path);
      if (remote.state === "completed") {
        const result = await this.api.request<{ run: ServerRun }>(
          "POST",
          path + "/finish",
          end,
          `finish:${j.meta.id}`,
        );
        j.saveMeta({
          synced: true,
          server: result.run,
          ackPoint: end.last_point_seq,
          ackEvent: end.last_event_seq,
          notice: "已与服务端终态对账，本地原始分块保留。",
        });
        return;
      }
      if (remote.state === "abandoned")
        throw new Error(
          "服务端已放弃此记录，请查看本地保留数据后关闭待处理记录",
        );
    }
    for (const type of ["point", "event"] as const) {
      const all = type === "point" ? j.points() : j.events(),
        key = type === "point" ? "ackPoint" : "ackEvent";
      const rows = all.filter((p) => p.seq > j.meta[key]);
      for (let i = 0; i < rows.length; i += 100) {
        const batch = rows.slice(i, i + 100);
        let response: { accepted_seqs: number[] } | undefined;
        for (let attempt = 0; attempt < 2; attempt++) {
          try {
            response = await this.api.request(
              "POST",
              `${path}/${type === "point" ? "points" : "events"}:batch`,
              { [type === "point" ? "points" : "events"]: batch },
            );
            break;
          } catch (error) {
            if (attempt === 1) throw error;
          }
        }
        if (
          !response ||
          batch.some((p) => !response!.accepted_seqs.includes(p.seq))
        )
          throw new Error("服务端未确认整批数据，本地记录保留");
        j.saveMeta({ [key]: batch[batch.length - 1].seq });
      }
    }
    if (end) {
      const result = await this.api.request<{
        run: ServerRun;
        missing_points: { missing_count: number };
        missing_events: { missing_count: number };
      }>("POST", path + "/finish", end, `finish:${j.meta.id}`);
      if (result.run.state === "awaiting_upload") {
        // Server gaps can require resending earlier data after a lost acknowledgement.
        j.saveMeta({
          ackPoint: 0,
          ackEvent: 0,
          server: result.run,
          notice: "服务端仍缺少部分数据，已保留全部本地分块，可重试同步。",
        });
        throw new Error("待补传，尚未计入");
      }
      if (result.run.state !== "completed")
        throw new Error("服务端尚未达到终态，本地记录保留");
      j.saveMeta({
        synced: true,
        server: result.run,
        notice: "服务端已保存，校园计入以返回判定为准。",
      });
    }
  }
}
