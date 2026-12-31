import { tx } from "@/i18n";
import client from "./client";
import { authHeaders } from "./webApi";
import type {
  ApprovePlanPayload,
  BrandKit,
  BrandKitInput,
  CreateEcomJobPayload,
  EcomProduct,
  ProductPayload,
  EcomImagePayload,
  EcomJobDetail,
  EcomJobSummary,
  EcomOptions,
  OfferCard,
  RewriteLinesPayload,
  ShotDecisionPayload,
} from "@/types/ecom";

const BASE = "/api/v1/web/ecom";

export function fileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error(tx("读取图片失败")));
    reader.readAsDataURL(file);
  });
}

export async function filesToPayload(files: File[]): Promise<EcomImagePayload[]> {
  return Promise.all(files.map(async (f) => ({ filename: f.name, data_base64: await fileToDataUrl(f) })));
}

export async function fetchEcomOptions(): Promise<EcomOptions> {
  return (await client.get<EcomOptions>(`${BASE}/options`, { headers: authHeaders() })).data;
}

export async function listEcomJobs(): Promise<EcomJobSummary[]> {
  return (await client.get<{ jobs: EcomJobSummary[] }>(`${BASE}/jobs`, { headers: authHeaders() })).data.jobs;
}

export async function fetchEcomJob(jobId: string): Promise<EcomJobDetail> {
  return (
    await client.get<EcomJobDetail>(`${BASE}/jobs/${encodeURIComponent(jobId)}`, { headers: authHeaders() })
  ).data;
}

export async function createEcomJob(payload: CreateEcomJobPayload): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs`, payload, { headers: authHeaders(), timeout: 120_000 })
  ).data;
}

export async function resumeEcomJob(jobId: string): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs/${encodeURIComponent(jobId)}/resume`, null, {
      headers: authHeaders(),
    })
  ).data;
}

const opts = () => ({ headers: authHeaders() });
const enc = encodeURIComponent;

export async function applyJobBrand(jobId: string, brandKitId: string | null): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/brand`, { brand_kit_id: brandKitId }, {
      headers: authHeaders(),
      timeout: 180_000,
    })
  ).data;
}

/** null 表示去掉价格卡；改卡在后台渲染，之后轮询作业详情 */
export async function setJobOfferCard(jobId: string, card: OfferCard | null): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/offer-card`, { offer_card: card }, {
      headers: authHeaders(),
      timeout: 180_000,
    })
  ).data;
}

export async function draftOfferPoints(title: string, details: string): Promise<Pick<OfferCard, "name" | "points">> {
  return (await client.post(`${BASE}/offer-points`, { title, details }, { headers: authHeaders(), timeout: 60_000 })).data;
}

export async function saveJobAsProduct(jobId: string): Promise<EcomProduct> {
  return (await client.post<EcomProduct>(`${BASE}/jobs/${enc(jobId)}/save-product`, null, opts())).data;
}

// ── 引导模式 ──

/** 确认报价：只有这一步会开始拍摄 */
export async function approveEcomPlan(jobId: string, payload: ApprovePlanPayload): Promise<EcomJobDetail> {
  return (await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/plan`, payload, { headers: authHeaders(), timeout: 60_000 })).data;
}

export async function decideEcomShot(jobId: string, index: number, payload: ShotDecisionPayload): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/shots/${index}/decision`, payload, { headers: authHeaders(), timeout: 60_000 })
  ).data;
}

/** 收片后改台词：重新配音和合成，不重拍 */
export async function rewriteEcomLines(jobId: string, payload: RewriteLinesPayload): Promise<EcomJobDetail> {
  return (await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/lines`, payload, { headers: authHeaders(), timeout: 60_000 })).data;
}

export async function uploadEcomFootage(jobId: string, index: number, file: File): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/shots/${index}/footage`, file, {
      headers: { ...authHeaders(), "Content-Type": "application/octet-stream" },
      timeout: 600_000,
    })
  ).data;
}

export async function continueEcomJob(jobId: string): Promise<EcomJobDetail> {
  return (await client.post<EcomJobDetail>(`${BASE}/jobs/${enc(jobId)}/continue`, null, { headers: authHeaders(), timeout: 60_000 })).data;
}

/** 给客户的审片文件：一个自带片子的 HTML */
export const ecomReviewFileUrl = (jobId: string) => `${BASE}/jobs/${enc(jobId)}/review-file`;

// ── 商品库 ──

export async function listProducts(): Promise<EcomProduct[]> {
  return (await client.get<{ products: EcomProduct[] }>(`${BASE}/products`, opts())).data.products;
}

export async function createProduct(payload: ProductPayload): Promise<EcomProduct> {
  return (await client.post<EcomProduct>(`${BASE}/products`, payload, { headers: authHeaders(), timeout: 120_000 }))
    .data;
}

export async function updateProduct(id: string, payload: Partial<ProductPayload>): Promise<EcomProduct> {
  return (
    await client.patch<EcomProduct>(`${BASE}/products/${enc(id)}`, payload, { headers: authHeaders(), timeout: 120_000 })
  ).data;
}

export async function deleteProduct(id: string): Promise<void> {
  await client.delete(`${BASE}/products/${enc(id)}`, opts());
}

// ── 品牌包 ──

export async function listBrandKits(): Promise<{
  brand_kits: BrandKit[];
  logo_positions: { value: string; label: string }[];
}> {
  return (await client.get(`${BASE}/brand-kits`, opts())).data;
}

export async function createBrandKit(input: BrandKitInput): Promise<BrandKit> {
  return (await client.post<BrandKit>(`${BASE}/brand-kits`, input, opts())).data;
}

export async function updateBrandKit(id: string, input: BrandKitInput): Promise<BrandKit> {
  return (await client.patch<BrandKit>(`${BASE}/brand-kits/${enc(id)}`, input, opts())).data;
}

export async function deleteBrandKit(id: string): Promise<void> {
  await client.delete(`${BASE}/brand-kits/${enc(id)}`, opts());
}

export async function uploadBrandLogo(id: string, file: File): Promise<BrandKit> {
  return (
    await client.post<BrandKit>(
      `${BASE}/brand-kits/${enc(id)}/logo`,
      { filename: file.name, data_base64: await fileToDataUrl(file) },
      { headers: authHeaders(), timeout: 60_000 },
    )
  ).data;
}
