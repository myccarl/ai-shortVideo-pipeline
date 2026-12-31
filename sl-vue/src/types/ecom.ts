import { tx } from "@/i18n";
import type { GenerationQueueStatus } from "./web";
// E-commerce product videos (backend: api/ecom_api.py, services/ecom/web_jobs.py)

export type EcomJobStatus = "queued" | "running" | "done" | "failed" | "pending" | "interrupted" | "waiting";

export const ECOM_STATUS_CLASSES: Record<EcomJobStatus, string> = {
  queued: "bg-sky-50 text-sky-700 border-sky-200",
  running: "bg-amber-50 text-amber-700 border-amber-200",
  done: "bg-emerald-50 text-emerald-700 border-emerald-200",
  failed: "bg-rose-50 text-rose-700 border-rose-200",
  pending: "bg-violet-50 text-violet-700 border-violet-200",
  interrupted: "bg-orange-50 text-orange-700 border-orange-200",
  waiting: "bg-neutral-900 text-white border-neutral-900",
};

export function ecomStatusClass(status: string): string {
  return ECOM_STATUS_CLASSES[status as EcomJobStatus] ?? "bg-neutral-100 text-neutral-600 border-neutral-200";
}

export function isEcomJobActive(status: string): boolean {
  return status === "queued" || status === "running";
}

/** 卖点价格卡：成片结尾的 5 秒动效 */
export interface OfferCard {
  name: string;
  points: { key: string; text: string }[];
  price: string;
  note: string;
  cta: string;
}

export interface OfferCardState {
  spec: OfferCard;
  status: "waiting" | "rendering" | "done" | "failed";
  error: string;
  /** the video being served ends with a card (after a failed change: still the previous one) */
  applied: boolean;
  updated_at: string;
}

/** an editable copy, always with three point rows */
export function editableCard(from?: Partial<OfferCard> | null): OfferCard {
  return {
    name: from?.name ?? "",
    points: [0, 1, 2].map((i) => ({ key: from?.points?.[i]?.key ?? "", text: from?.points?.[i]?.text ?? "" })),
    price: (from?.price ?? "").replace(/^[¥￥]\s*|\s*元$/g, ""),
    note: from?.note ?? "",
    cta: from?.cta ?? "",
  };
}

export function isCardReady(card: OfferCard): boolean {
  return card.points.some((p) => p.key.trim()) && /^\d{1,6}(\.\d{1,2})?$/.test(card.price.trim());
}

export interface EcomProvider {
  name: string;
  label: string;
  available: boolean;
  price_verified: boolean;
  cost_cny_per_sec: number;
  fake?: boolean;
  notes?: string;
}

export interface EcomOptions {
  video_providers: EcomProvider[];
  default_video_provider: string;
  categories: { value: string; label: string }[];
  default_budget_cny: number;
  max_budget_cny: number;
  max_images: number;
  fake_mode: boolean;
  /** unavailable: why this server cannot draw price cards; empty when it can */
  offer_card?: { unavailable: string; seconds: number };
  /** 引导模式：默认上限，以及每个模型 15 / 30 秒的大概花费 */
  guided?: { budget_cny: number; estimates: Record<string, Record<string, GuidedEstimate>> };
}

export interface EcomImagePayload {
  filename: string;
  data_base64: string;
}

export interface CreateEcomJobPayload {
  title: string;
  details: string;
  price: string;
  price_note: string;
  cta: string;
  category: string;
  provider: string | null;
  budget_cny: number | null;
  images: EcomImagePayload[];
  /** 商品库：images 为空时用这个商品存好的图 */
  product_id?: string | null;
  /** 品牌包：成片后自动加 logo 和片尾 */
  brand_kit_id?: string | null;
  /** 结尾接卖点价格卡 */
  offer_card?: OfferCard | null;
  /** 先报价、确认后才开拍；镜头有问题停下来问 */
  guided?: boolean;
  target_sec?: number;
}

export interface GuidedEstimate {
  ai_seconds: number;
  ai: number;
  other: number;
  total: number;
}

export type ShotSource = "ai" | "local" | "footage";

export interface GuidedShot {
  index: number;
  role: string;
  type: string;
  part: string;
  narration: string;
  onscreen_text: string;
  image_index: number;
  start: number;
  seconds: number;
  source: ShotSource;
  /** AI 拍一次的价格；null 表示这一镜只能在本机做 */
  ai_price: number | null;
  step: "waiting" | "filming" | "done" | "needs" | "decided";
  needs: "" | "mismatch" | "failed" | "budget";
  needs_note: string;
  score: number | null;
  takes: { take: number; selected: boolean; url: string }[];
  clip_url: string;
  frame_url: string;
  /** 拍好的画面有多长；null 表示本机做的，会跟着台词变 */
  clip_seconds?: number | null;
}

export interface RewriteLinesPayload {
  lines: { index: number; narration: string }[];
  budget_cny: number | null;
}

export interface GuidedPlan {
  voice_cny_per_char?: number;
  /** 成片只是在本机重新配音、合成，没有镜头要拍 */
  remixing?: boolean;
  stage: "script" | "quote" | "shoot" | "done";
  shots: GuidedShot[];
  seconds: number;
  spent: number;
  to_spend: number;
  budget: number;
  max_budget: number;
  can_continue: boolean;
  requoted?: boolean;
  target_sec?: number;
}

export interface ApprovePlanPayload {
  shots: { index: number; source: ShotSource; narration: string | null }[];
  /** 确认时看到的总价；之后若更贵会再问一次 */
  total_cny: number;
  budget_cny: number | null;
}

export interface ShotDecisionPayload {
  action: "retake" | "local" | "use";
  take?: number;
  budget_cny?: number | null;
}

export const FOOTAGE_ACCEPT = "video/mp4,video/quicktime";
export const clock = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

const FEE_KEY = "ecom_client_fee";
/** 客户付的钱只记在这台电脑的浏览器里 */
export function clientFee(next?: number): number {
  try {
    if (next !== undefined) localStorage.setItem(FEE_KEY, String(next));
    return Math.max(0, Number(localStorage.getItem(FEE_KEY)) || 0);
  } catch {
    return next ?? 0;
  }
}

export interface EcomCostItem {
  kind: string;
  amount: number;
  note?: string;
}

export interface EcomCost {
  total?: number;
  budget?: number;
  by_kind?: Record<string, number>;
  items?: EcomCostItem[];
}

export interface EcomStage {
  key: string;
  label: string;
  done: boolean;
  detail: string;
}

export interface EcomShot {
  index: number;
  role: string;
  type: string;
  part?: string;
  narration: string;
  consistency?: number | null;
  attempts?: number;
  fallback?: string | boolean | null;
}

export interface EcomJobSummary {
  job_id: string;
  source: "web" | "cli";
  status: EcomJobStatus;
  status_label: string;
  queue?: GenerationQueueStatus | null;
  resumable: boolean;
  title: string;
  created_at: string;
  updated_at: string;
  cover_url: string;
  duration_sec: number | null;
  cost: EcomCost;
  percent: number;
}

export interface EcomJobDetail extends Omit<EcomJobSummary, "percent"> {
  voice_pending?: boolean;
  error: string;
  spec: Record<string, unknown>;
  progress: { stages: EcomStage[]; percent: number; current: string };
  playbook: string;
  compliance_flags: string[];
  claims_removed: unknown[];
  asset_warnings: string[];
  video_problems: string[];
  shots: EcomShot[];
  guided?: GuidedPlan | null;
  video_url: string;
  download_url: string;
  /** set when the video carries a brand or a price card: the plain original */
  original_video_url?: string;
  branded?: { kit_id: string; kit_name: string; applied_at: string } | null;
  offer_card?: OfferCardState | null;
  image_urls: string[];
}

export interface EcomProduct {
  id: string;
  title: string;
  details: string;
  price: string;
  price_note: string;
  cta: string;
  category: string;
  selling_points: string[];
  appearance: string;
  source_job_id: string | null;
  image_count: number;
  image_urls: string[];
  created_at: string;
  updated_at: string;
}

export interface ProductPayload {
  title: string;
  details: string;
  price: string;
  price_note: string;
  cta: string;
  category: string;
  images: EcomImagePayload[];
}

export type LogoPosition = "top_left" | "top_right" | "bottom_left" | "bottom_right";

export interface BrandKit {
  id: string;
  name: string;
  logo_position: LogoPosition;
  logo_scale: number;
  logo_opacity: number;
  color: string;
  slogan: string;
  end_card: boolean;
  end_card_sec: number;
  is_default: boolean;
  has_logo: boolean;
  logo_url: string;
  preview_url: string;
  created_at: string;
  updated_at: string;
}

export type BrandKitInput = Partial<
  Pick<
    BrandKit,
    "name" | "logo_position" | "logo_scale" | "logo_opacity" | "color" | "slogan" | "end_card" | "end_card_sec" | "is_default"
  >
>;

export const SHOT_ROLE_LABELS: Record<string, string> = {
  hook: tx("开场钩子"),
  pain: tx("痛点"),
  selling_point: tx("卖点"),
  proof: tx("佐证"),
  cta: tx("引导下单"),
};

export const shotName = (s: Pick<GuidedShot, "onscreen_text" | "role">) => s.onscreen_text || SHOT_ROLE_LABELS[s.role] || s.role;
