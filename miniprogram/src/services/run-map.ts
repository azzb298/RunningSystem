import { Coordinate, Point, RunEvent } from "./types";
import { distance } from "./meter";

export type MapVenue = {
  name?: string;
  is_demo?: boolean;
  entrance?: Coordinate;
  boundary?: Coordinate[];
};
export const MAP_POINT_LIMIT = 2000;
export type RouteLine = {
  points: Coordinate[];
  color: string;
  width: number;
  arrowLine: boolean;
};
function valid(p: Coordinate) {
  return Number.isFinite(p.latitude) && Number.isFinite(p.longitude) &&
    Math.abs(p.latitude) <= 90 && Math.abs(p.longitude) <= 180;
}

/** Display only: never changes the journal, recorded distance or campus decision. */
export function runMap(points: Point[], events: RunEvent[], venue?: MapVenue) {
  const boundary = (venue?.boundary || []).filter(valid);
  const entrance = venue?.entrance && valid(venue.entrance) ? venue.entrance : undefined;
  const lines: RouteLine[] = [];
  let segment: Coordinate[] = [], previous: Point | undefined;
  let latest: Point | undefined;
  const breaks = events.map((e) => Date.parse(e.occurred_at)).filter(Number.isFinite);
  const flush = () => {
    if (segment.length > 1)
      lines.push({ points: segment, color: "#167d3e", width: 5, arrowLine: true });
    segment = [];
  };
  for (const p of points.slice(-MAP_POINT_LIMIT)) {
    const at = Date.parse(p.collected_at);
    if (!valid(p) || !Number.isFinite(at) || !Number.isFinite(p.accuracy) || p.accuracy < 0 || p.accuracy > 30) {
      flush();
      previous = undefined;
      continue;
    }
    if (previous) {
      const before = Date.parse(previous.collected_at), dt = at - before;
      if (dt <= 0) { flush(); previous = undefined; continue; }
      if (dt > 15000 || p.seq !== previous.seq + 1 || breaks.some((t) => t > before && t <= at)) {
        flush();
      } else if (distance(previous, p) / (dt / 1000) > 10) {
        // A GPS jump must not turn into a straight line across the map.
        flush();
        previous = undefined;
        continue;
      }
    }
    const coordinate = { latitude: p.latitude, longitude: p.longitude };
    segment.push(coordinate);
    previous = latest = p;
  }
  flush();
  const extent: Coordinate[] = [...boundary];
  for (const line of lines) extent.push(...line.points);
  if (entrance) extent.push(entrance);
  if (latest) extent.push({ latitude: latest.latitude, longitude: latest.longitude });
  const center = latest || entrance || (boundary.length ? {
    latitude: (Math.min(...boundary.map((p) => p.latitude)) + Math.max(...boundary.map((p) => p.latitude))) / 2,
    longitude: (Math.min(...boundary.map((p) => p.longitude)) + Math.max(...boundary.map((p) => p.longitude))) / 2,
  } : undefined);
  return { boundary, entrance, lines, latest, center, extent, truncated: points.length > MAP_POINT_LIMIT };
}
