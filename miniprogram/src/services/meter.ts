import { Coordinate, LapConfig, Point, RunEvent } from "./types";
export function distance(a: Coordinate, b: Coordinate): number {
  const r = Math.PI / 180,
    la = a.latitude * r,
    lb = b.latitude * r,
    dl = (b.latitude - a.latitude) * r,
    dx = (b.longitude - a.longitude) * r;
  return (
    12742017.6 *
    Math.asin(
      Math.min(
        1,
        Math.sqrt(
          Math.sin(dl / 2) ** 2 +
            Math.cos(la) * Math.cos(lb) * Math.sin(dx / 2) ** 2,
        ),
      ),
    )
  );
}
export function liveStats(
  points: Point[],
  events: RunEvent[],
  start: string,
  now: number,
  config?: LapConfig,
) {
  const time = (s: string) => Date.parse(s),
    begin = time(start);
  let pausedAt: number | undefined,
    hiddenAt: number | undefined,
    paused = 0,
    anchor: Point | undefined,
    previous: Point | undefined,
    total = 0,
    laps = 0,
    zone: number | undefined,
    first: number | undefined,
    last: number | undefined,
    steps = 0,
    lastEntry = -Infinity;
  const intervals: Array<[number, number]> = [],
    pauseIntervals: Array<[number, number]> = [];
  for (const e of events) {
    const t = time(e.occurred_at);
    if (e.kind === "pause") pausedAt = t;
    else if (e.kind === "resume" && pausedAt !== undefined) {
      paused += t - pausedAt;
      pauseIntervals.push([pausedAt, t]);
      intervals.push([pausedAt, t]);
      pausedAt = undefined;
    } else if (e.kind === "hide") hiddenAt = t;
    else if (e.kind === "show" && hiddenAt !== undefined) {
      intervals.push([hiddenAt, t]);
      hiddenAt = undefined;
    }
  }
  if (pausedAt !== undefined) {
    paused += Math.max(0, now - pausedAt);
    intervals.push([pausedAt, now + 1]);
    pauseIntervals.push([pausedAt, now]);
  }
  if (hiddenAt !== undefined) intervals.push([hiddenAt, now + 1]);
  const reset = () => {
    zone = first = last = undefined;
    steps = 0;
    lastEntry = -Infinity;
  };
  const segments: Array<{ at: number; seconds: number; distance: number }> = [];
  let quality = true;
  const splits: Array<{ kilometre: number; pace_s_per_km: number }> = [];
  let nextKM = 1000,
    lastClock = 0;
  const clock = (t: number) =>
    (t -
      begin -
      pauseIntervals.reduce(
        (s, [a, b]) => s + Math.max(0, Math.min(t, b) - a),
        0,
      )) /
    1000;
  for (const p of points) {
    const t = time(p.collected_at),
      prevT = previous ? time(previous.collected_at) : t;
    const broken =
      !!previous &&
      (p.seq !== previous.seq + 1 || t <= prevT || t - prevT > 15000);
    const boundary = events.some(
      (e) => time(e.occurred_at) > prevT && time(e.occurred_at) <= t,
    );
    if (boundary) {
      anchor = undefined;
      reset();
    }
    if (
      broken ||
      p.accuracy > 30 ||
      intervals.some(([a, b]) => a <= t && t < b)
    ) {
      anchor = undefined;
      reset();
      if (broken || p.accuracy > 30) quality = false;
      previous = p;
      continue;
    }
    let accepted = true;
    if (anchor) {
      const dt = (t - time(anchor.collected_at)) / 1000,
        d = distance(anchor, p);
      if (dt > 15) anchor = p;
      else if (dt > 0 && d / dt > 10) {
        quality = false;
        anchor = undefined;
        reset();
        accepted = false;
      } else if (
        d >=
        Math.max(3, Math.min(10, Math.max(p.accuracy, anchor.accuracy) / 2))
      ) {
        const a = clock(time(anchor.collected_at)),
          b = clock(t);
        while (total + d >= nextKM) {
          const c = a + ((b - a) * (nextKM - total)) / d;
          splits.push({
            kilometre: nextKM / 1000,
            pace_s_per_km: c - lastClock,
          });
          lastClock = c;
          nextKM += 1000;
        }
        total += d;
        segments.push({ at: t, seconds: dt, distance: d });
        anchor = p;
      }
    } else anchor = p;
    if (config && accepted) {
      const zones = config.checkpoints;
      if (
        zone !== undefined &&
        distance(p, zones[zone]) <= zones[zone].radius_m * 1.3
      ) {
        previous = p;
        continue;
      }
      zone = undefined;
      const found = zones.findIndex((z) => distance(p, z) <= z.radius_m);
      if (found >= 0 && t - lastEntry >= config.debounce_seconds * 1000) {
        zone = found;
        lastEntry = t;
        if (first === undefined) {
          first = last = found;
        } else if (last !== found) {
          const direction = config.direction === "forward" ? 1 : -1;
          if (found !== (last! + direction + 4) % 4) {
            first = last = found;
            steps = 0;
            quality = false;
          } else {
            last = found;
            steps++;
            if (steps === 4 && found === first) {
              laps++;
              steps = 0;
            }
          }
        }
      }
    }
    previous = p;
  }
  const lastPoint = points[points.length - 1],
    fresh =
      !!lastPoint &&
      now - time(lastPoint.collected_at) <= 15000 &&
      now >= time(lastPoint.collected_at);
  const recent = segments.filter((s) => s.at >= now - 30000),
    d = recent.reduce((a, s) => a + s.distance, 0),
    seconds = recent.reduce((a, s) => a + s.seconds, 0);
  return {
    distance_m: total,
    elapsed_s: Math.max(0, (now - begin) / 1000),
    moving_s: Math.max(0, (now - begin - paused) / 1000),
    lap_count: config ? laps : null,
    pace_s_per_km: fresh && quality && d > 0 ? (seconds * 1000) / d : null,
    qualityOk: quality && fresh,
    splits,
    latestAt: lastPoint ? time(lastPoint.collected_at) : undefined,
  };
}
