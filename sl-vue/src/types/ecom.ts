import { tx } from "@/i18n";
import type { GenerationQueueStatus } from "./web";
// E-commerce product videos (backend: api/ecom_api.py, services/ecom/web_jobs.py)

export type EcomJobStatus = "queued" | "running" | "done" | "failed" | "pending" | "interrupted";

export const ECOM_STATUS_CLASSES: Record<EcomJobStatus, string> = {
  queued: "bg-sky-50 text-sky-700 border-sky-200",
  running: "bg-amber-50 text-amber-700 border-amber-200",
  done: "bg-emerald-50 text-emerald-700 border-emerald-200",
  failed: "bg-rose-50 text-rose-700 border-rose-200",
  pending: "bg-violet-50 text-violet-700 border-violet-200",
  interrupted: "bg-orange-50 text-orange-700 border-orange-200",
};

export function ecomStatusClass(status: string): string {
  return ECOM_STATUS_CLASSES[status as EcomJobStatus] ?? "bg-neutral-100 text-neutral-600 border-neutral-200";
}

export function isEcomJobActive(status: string): boolean {
  return status === "queued" || status === "running";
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
  error: string;
  spec: Record<string, unknown>;
  progress: { stages: EcomStage[]; percent: number; current: string };
  playbook: string;
  compliance_flags: string[];
  claims_removed: unknown[];
  asset_warnings: string[];
  video_problems: string[];
  shots: EcomShot[];
  video_url: string;
  download_url: string;
  /** set when the video is branded: the unbranded original */
  original_video_url?: string;
  branded?: { kit_id: string; kit_name: string; applied_at: string } | null;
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
