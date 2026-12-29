import type { CaptionTimes, Cue, Cut, FramePair } from "@/api/commercial";

export function spans(times: CaptionTimes | undefined, section: Cut, cue: Cue): FramePair[] {
  return times?.[section.shot_id + "." + cue.id] ?? [[cue.start_frame, cue.end_frame]];
}

export function clip(ranges: FramePair[], cut: Cut): FramePair[] {
  return ranges.map(([a, b]): FramePair => [Math.max(a, cut.start_frame), Math.min(b, cut.end_frame)])
    .filter(([a, b]) => a < b);
}

// A new picture cut can divide an old subtitle. Keep the other side untouched.
export function replaceInside(ranges: FramePair[], cut: Cut, replacement: FramePair[]): FramePair[] {
  const pieces = [
    ...ranges.map(([a, b]): FramePair => [a, Math.min(b, cut.start_frame)]),
    ...replacement,
    ...ranges.map(([a, b]): FramePair => [Math.max(a, cut.end_frame), b]),
  ];
  const result: FramePair[] = [];
  for (const [a, b] of pieces) {
    if (a >= b) continue;
    const last = result[result.length-1];
    if (last && last[1] === a) last[1] = b;
    else result.push([a, b]);
  }
  return result;
}

export function sameTimes(a: FramePair[], b: FramePair[]) {
  return a.length === b.length && a.every(([lo, hi], i) => lo === b[i][0] && hi === b[i][1]);
}
