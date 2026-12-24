export interface Box { x: number; y: number; w: number; h: number }

/** 装下所有节点、四周留白、长宽比等于小地图的那块画布 */
export function mapFrame(boxes: Box[], ratio: number): Box {
  if (!boxes.length) return { x: 0, y: 0, w: ratio, h: 1 };
  const x0 = Math.min(...boxes.map((b) => b.x));
  const y0 = Math.min(...boxes.map((b) => b.y));
  const x1 = Math.max(...boxes.map((b) => b.x + b.w));
  const y1 = Math.max(...boxes.map((b) => b.y + b.h));
  const pad = Math.max(x1 - x0, y1 - y0) * 0.06;
  const w = Math.max(x1 - x0 + pad * 2, (y1 - y0 + pad * 2) * ratio);
  const h = w / ratio;
  return { x: (x0 + x1 - w) / 2, y: (y0 + y1 - h) / 2, w, h };
}
