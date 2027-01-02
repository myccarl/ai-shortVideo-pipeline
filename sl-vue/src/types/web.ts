import { tx } from "@/i18n";
export type WebProjectStatus =
  | "scripting"
  | "planned"
  | "storyboard_ready"
  | "generating"
  | "reviewing"
  | "postprod"
  | "completed"
  | "cancelled"
  | "failed"
  | "interrupted";

export interface StyleOption {
  value: string;
  label: string;
  description: string;
  aspect_ratio?: string;
}

export interface CharacterOption {
  value: string;
  label: string;
  description: string;
  has_ref?: boolean;
  /** true: read-only example from characters.yaml; false: created by the user */
  builtin?: boolean;
}

export interface SkillOption {
  value: string;
  label: string;
  description: string;
  default_style?: string;
  default_intensity?: string;
}

export interface ModeOption {
  value: "vertical" | "creative" | "reference" | "baogai" | "rewrite";
  label: string;
}

/** Round 2：视频模型能力（后端 layers/L3_visual/providers/registry.py） */
export interface VideoProviderOption {
  name: string;
  label: string;
  model: string;
  durations: number[];
  min_duration: number;
  max_duration: number;
  max_ref_images: number;
  native_audio: "none" | "optional" | "always";
  multi_shot: boolean;
  scene?: {
    documented: boolean;
    adapter: "offline_only";
    price_verified: boolean;
    purchasable: boolean;
    reason: string;
  };
  camera_control: boolean;
  /** 能先拍便宜的样片，再由样片出高清正片；不支持的模型没有这一项 */
  drafts?: { draft_cny_per_sec: number; final_cny_per_sec: number };
  verified: boolean;
  price_verified: boolean;
  doc_url: string;
  notes: string;
  experimental: boolean;
  /** true：不就近改时长、不裁参考图，规格不支持就报错（如 Fliq Seedance 2.5） */
  strict_spec: boolean;
  fake: boolean;
  cost_cny_per_sec: number;
  available: boolean;
}

export interface WebOptionsResponse {
  experiment_insights_enabled?: boolean;
  styles: StyleOption[];
  characters: CharacterOption[];
  skills: SkillOption[];
  modes: ModeOption[];
  video_providers: VideoProviderOption[];
  default_video_provider: string;
  narration_chars_per_sec: number;
  budget_cny: number;
  /** 镜头参数的可选项（景别 / 角度构图 / 运镜） */
  shot_params?: ShotParamOptions;
}

/** 分镜旁白字数上限：5s/10s 保持 40/82 字，其余按每秒字数线性（与后端 get_shot_narration_char_limit 一致） */
export function shotNarrationLimit(durationSec: number, charsPerSec = 8.2): number {
  if (durationSec === 5) return 40;
  if (durationSec === 10) return 82;
  return Math.max(1, Math.floor(durationSec * charsPerSec + 1e-6));
}

export interface WebProjectSummary {
  id: string;
  title: string;
  theme: string;
  mode: string;
  status: WebProjectStatus;
  conversation_id: string;
  storyboard_id: string | null;
  last_video_id: string | null;
  cover_asset_id: string;
  cover_url: string;
  oneclick_cover?: string;
  error: string;
  /** set while the project waits for, or holds, a slot in the shared generation queue */
  queue?: GenerationQueueStatus | null;
  created_at: string;
  updated_at: string;
}

export interface GenerationQueueStatus {
  state: "waiting" | "running";
  /** runs waiting ahead of this one */
  ahead: number;
  running: number;
  capacity: number;
}

/** "排队中 · 前面 2 个" while waiting for a generation slot, else "". */
export function queueLabel(queue: GenerationQueueStatus | null | undefined): string {
  if (!queue || queue.state !== "waiting") return "";
  return queue.ahead > 0 ? tx("排队中 · 前面 {0} 个", [queue.ahead]) : tx("排队中 · 下一个就是你");
}

export interface WebPlanClip {
  clip_no: number;
  duration_sec: number;
  scene_summary: string;
  narration_segment: string;
}

export interface WebPlan {
  choice: number;
  angle: string;
  total_duration_sec: number;
  clip_count: number;
  quality: string;
  quality_reason: string;
  narration_summary: string;
  estimated_cost_cny: number;
  clips: WebPlanClip[];
}

/** 为什么要重做：接不上上一镜 / 旧商品图 / 场景道具有更新 / 旧定妆照 / 画面描述改了 / 成片 / 配音 / 字幕 */
export type RefreshReason = "chain" | "subject" | "material" | "character" | "script" | "final" | "voice" | "captions";

/** 成片之后改文案（不花钱）；更新清单报出要重做的部分 */
export interface EditScriptPayload {
  narration?: string;
  visual_prompt?: string;
}

export interface RefreshPlan {
  plan_id: string;
  total_cny: number;
  items: Array<{
    kind: "reshoot" | "recompose";
    index?: number;
    reasons: RefreshReason[];
    cost_cny: number;
  }>;
}

/** 样片出正片的清单：shots = 可出的镜头，items = 按勾选算出的收费项 */
export type FinalSkipReason = "made" | "expired" | "changed" | "unavailable";
/** 重拍镜头里几秒的报价 */
export interface PartPlan {
  plan_id: string;
  version: number;
  duration_sec: number;
  start_sec: number;
  end_sec: number;
  length_sec: number;
  to_end: boolean;
  /** 能一直拍到结尾的长度 / 能放在镜头中间的长度 */
  tail_lengths: number[];
  middle_lengths: number[];
  provider: string;
  provider_label: string;
  /** 不是这个镜头原来用的模型 */
  other_model: boolean;
  cost_cny: number;
}

export interface FinalPlan {
  plan_id: string;
  total_cny: number;
  shots: Array<{ index: number; version: number; cost_cny: number; selected: boolean }>;
  items: Array<{ kind: "finish" | "recompose"; index?: number; cost_cny: number }>;
  skipped: Array<{ index: number; reason: FinalSkipReason }>;
}

export interface TakeQuote {
  quality?: string;
  quote_id: string;
  action: "regenerate" | "reshoot";
  source: "picked" | "chain" | "fresh";
  picked: number;
  chained_from: number | null;
  candidates: number;
  retries_per_take: number;
  max_video_calls: number;
  model: string;
  image_cny: number;
  video_cny: number;
  review_cny: number;
  retry_cny: number;
  compose_cny: number;
  later_compose_cny: number;
  spent_cny: number;
  reserved_cny: number;
  total_cny: number;
  project_remaining_cny: number | null;
  workspace_remaining_cny: number | null;
  affordable: boolean;
}

export interface TakeBatch {
  batch_id: string;
  request_id: string;
  status: string;
  quote: TakeQuote;
  versions?: { slot: number; n: number }[];
  failed?: number[];
  settled_cny?: number;
  released_cny?: number;
  billing_status?: string;
  receipts: TakeStep[];
}

export interface TakeStep {
  id: string; slot: number; retry: number; kind: string; state: string;
  amount_cny: number; actual_cny: number | null; simulated?: boolean; task_id?: string;
  /** 管理员核对供应商账单后的结论，amount_cny 是当时占用的金额 */
  confirmed?: { result: ChargeResult; amount_cny: number; at: string; by?: string };
  /** 去哪家供应商对账（供应商/模型），只给管理员 */
  billed_by?: string;
}

export type ChargeResult = "charged" | "refunded";

export interface TakeConfirmation {
  blind?: boolean;
  extra_max_cny?: number;
  quote_id?: string;
  max_cost_cny?: number;
  request_id?: string;
  retries_per_take?: number;
  rechain?: boolean;
  /** 这一批拍样片还是普通版；不传 = 按镜头原来的设置 */
  draft?: boolean;
}

export interface WebShotVersion {
  /** draft = 样片；final = 由样片出的正片 */
  tier?: "" | "draft" | "final";
  draft_of?: number | null;
  draft_expires_at?: number | null;
  blind?: boolean;
  slot?: number;
  retries?: number;
  comparison_id?: string | null;
  evaluation?: {
    status: "eligible" | "manual" | "blocked"; total: number | null; reason: string;
    start?: number; middle?: number; end?: number; continuity?: number | null; model?: string;
  } | null;
  inputs?: {
    provider?: string;
    model?: string;
    duration_sec?: number;
    quality?: string;
    shot_params?: Record<string, string>;
    prompt_hash?: string;
    first_frame?: string;
    frame_candidate_id?: string;
    frame_batch_id?: string;
    frame_recommended?: number | null;
    frame_match?: boolean | null;
    ref_count?: number;
  };
  n: number;
  note: string;
  hints: string[];
  cost_cny: number;
  created_at: string;
  /** takes shot together by one multi-candidate regenerate share a batch id ("" = single take) */
  batch?: string;
  /** "chain" = 这一版从上一镜某个版本的结尾画面接着拍 */
  first_frame_source?: string;
  /** 接的是上一镜的第几版 */
  chained_from?: number | null;
  url: string;
}

/** 拍视频之前先出的几张首帧，挑一张再拍（图比视频便宜得多） */
export interface FrameEvaluation {
  status: "eligible" | "blocked" | "manual";
  reasons: string[];
  total: number | null;
  product: number | null;
  products: { title: string; id: string; score: number | null }[];
  match: number | null;
  quality: number | null;
  character: number | null;
  source: "simulated" | "estimate" | "cache";
  rule_version: string;
  model: string;
  estimated_cny: number;
  actual_cny: number | null;
  elapsed_ms: number;
}

export interface WebFrameOption {
  candidate_id?: string | null;
  batch_id?: string | null;
  stale?: boolean;
  evaluation?: FrameEvaluation | null;
  n: number;
  url: string;
  /** 自动打分（和画面描述的贴合度等），仅供参考 */
  score: number | null;
  /** 疑似有文字 / 水印 */
  artifact: boolean;
  note: string;
  cost_cny: number;
  estimated_cny?: number | null;
  actual_cny?: number | null;
  /** 从视频里截的，或由另一张改成的；自动生成的没有 */
  origin?: { type: "grab"; shot: number; version: number; time: number } | { type: "edit"; from: number } | { type: "compose"; refs: PictureRef[] } | null;
}

/** 合成时选的一张图：主角、项目里的商品/场景/道具，或任一镜头的首帧 */
export type PictureRef = { type: "character" } | { type: "subject"; id: string } | { type: "frame"; shot: number; n: number };

export type MaterialKind = "place" | "prop";

/** 工作区素材库里的场景或道具 */
export interface WebMaterial {
  id: string;
  kind: MaterialKind;
  title: string;
  appearance: string;
  image_count: number;
  updated_at: string;
}

/** 没有 id = 新建；shots 不填 = 不改动（刚加进项目时由文案自动匹配） */
export interface MaterialDraft {
  id?: string;
  kind: MaterialKind;
  text?: { title: string; appearance: string };
  files: File[];
  shots?: number[];
}

/** 镜头引用的素材：商品、场景、道具，都冻结了选用时的版本 */
export interface ProductSubject {
  id: string;
  kind: "product" | MaterialKind;
  title: string;
  appearance: string;
  version: string;
  latest_version: string;
  stale: boolean;
}

/** 本片主角：项目冻结了选用时的定妆照，角色库里换了图就提示更新 */
export interface ProjectCharacter {
  key: string;
  title: string;
  description: string;
  /** 只为这条视频设计的角色，不在角色库里 */
  one_off: boolean;
  has_image: boolean;
  version: string;
  latest_version: string;
  stale: boolean;
}

export interface ShotApproval {
  mode: "off" | "observe" | "auto" | "paused";
  extra: number;
  revision: number;
  veto?: boolean;
  chosen?: number;
}

export interface WebShot {
  approval?: Partial<Record<"frame" | "video", ShotApproval>>;
  take_budget_enabled?: boolean;
  frame_suggestion?: number;
  take_batch?: TakeBatch | null;
  take_ranking?: { recommended?: number | null; order?: number[]; tied?: number[] };
  subject_refs?: string[];
  subject_stale?: string[];
  /** 在用的这一版是按角色的旧定妆照拍的 */
  character_stale?: boolean;
  /** Round W2：每次生成都保留的版本（v1 = 初版） */
  versions?: WebShotVersion[];
  current_version?: number;
  index: number;
  clip_no: number;
  clip_id: string;
  narration_segment: string;
  narration_limit: number;
  scene_summary: string;
  /** 分镜写的拍摄地点，同一地点的镜头相同 */
  location?: string;
  image_prompt: string;
  kling_prompt: string;
  duration_sec: number;
  status: string;
  regen_count: number;
  dirty_reason: string;
  editable: boolean;
  /** 已通过的镜头可单独重拍 / 换版本（审核中排在前面的镜头，或成片之后任意镜头） */
  reshootable?: boolean;
  /** 在用的这一版接的是上一镜旧版本的结尾画面（上一镜换过版本），衔接处会跳 */
  chain_stale?: boolean;
  /** 成片之后：可以改旁白和画面描述（不花钱，更新清单里报价重做） */
  script_editable?: boolean;
  /** 在用的这一版是按旧的画面描述拍的 */
  script_stale?: boolean;
  preview_asset_id: string;
  preview_url: string;
  /** first frame image the clip was generated from ("" when not generated yet or chained) */
  first_frame_url?: string;
  /** "fresh" = new image, "chain" = previous clip's last frame, "picked" = 人挑的首帧 */
  first_frame_source?: string;
  selection_tracking?: boolean;
  frame_blind?: boolean;
  frame_options?: WebFrameOption[];
  frame_inputs_stale?: boolean;
  frame_pick_stale?: boolean;
  frame_review_unit_cny?: number;
  frame_ranking?: { recommended: number | null; order: number[]; tied: number[] } | null;
  frame_batch?: {
    batch_id: string;
    status: "generating" | "scoring" | "failed" | "partial" | "done" | "stale";
    failed?: number[];
    spec_error?: string;
    image_estimate_cny?: number;
    image_actual_cny?: number | null;
    review_estimate_cny?: number;
    review_actual_cny?: number | null;
    review_elapsed_ms?: number;
  } | null;
  /** 挑中的首帧编号（0 = 自动） */
  frame_pick?: number;
  /** 挑的这张还没拍进在用的版本，下次重拍从它开始 */
  frame_pick_next?: boolean;
  /** 当前图片模型能按原图修改 */
  frame_editable?: boolean;
  /** 还能出图 / 挑图：还没拍，或正在审核的这一镜 */
  frame_pickable?: boolean;
  /** 每张首帧的单价 */
  frame_unit_cost_cny?: number;
  /** 景别 / 角度构图 / 运镜（没设的项由模型自己决定） */
  shot_params?: ShotParams;
  estimated_cost_cny: number;
}

export interface QualityWarningItem {
  code: string;
  message: string;
  detail?: Record<string, unknown>;
}

export interface WebQualityReport {
  warning_count: number;
  warnings: QualityWarningItem[];
  metrics: Record<string, unknown>;
}

export interface WebFinalVideo {
  video_id: string;
  asset_id: string;
  url: string;
  download_url: string;
  cover_asset_id: string;
  cover_url: string;
  title: string;
  tags: string[];
  quality_score: number | null;
  final_score: number | null;
  pending_score: boolean;
  quality_report?: WebQualityReport | null;
}

export interface WebProjectEvent {
  id: number;
  project_id: string;
  type: "message" | "file" | "progress" | "status" | string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface WebProjectDetail extends WebProjectSummary {
  scene_graph_enabled?: boolean;
  scene_render_enabled?: boolean;
  scene_studio_enabled?: boolean;
  experiments_enabled?: boolean;
  studio_selection?: {branch_id:string;revision:number;name:string;asset_id:string|null;whole:boolean} | null;
  subjects?: ProductSubject[];
  character?: ProjectCharacter | null;
  /** 多图合成：最多几张、一张多少钱；null = 当前图片模型不支持 */
  frame_compose?: { max_refs: number; cost_cny: number } | null;
  preferences: {
    style_name: string;
    character_key: string;
    skill_id: string;
  };
  plans: WebPlan[];
  selected_choice: number | null;
  shots: WebShot[];
  current_review_index: number | null;
  final_video: WebFinalVideo | null;
  /** 成片之后改过镜头：成片还是旧的，需要重新合成 */
  final_stale?: boolean;
  final_stale_reasons?: string[];
  /** 重新合成成片的预估费用（重新配音 + 成片评审） */
  recompose_cost_cny?: number;
  cost: {
    estimated_total_cny: number;
    spent_cny: number;
    budget_cny?: number;
    over_budget?: boolean;
    price_verified?: boolean;
    /** 前面用掉的比预估多：点「继续」拍下一段之前，项目预占要追加多少 */
    continue_extra_cny?: number;
  };
  video?: VideoProviderOption & {
    ref_images: number;
    /** 开拍前：整片先拍样片还是直接拍 */
    draft_choice?: { enabled: boolean; draft_cny: number; normal_cny: number; normal_resolution: string; final_cny: number };
  };
  events: WebProjectEvent[];
}

export interface ClipCostItem {
  clip_no: number;
  provider: string;
  duration_sec: number;
  video: number;
  first_frames: number;
  tts: number;
  total: number;
}

export interface CostEstimateResponse {
  provider: string;
  clips: ClipCostItem[];
  postprod: number;
  total: number;
  budget: number;
  over_budget: boolean;
  price_verified: boolean;
  spent_cny: number;
  video: VideoProviderOption;
}

export interface CharacterAssetItem {
  id: string;
  character_key: string;
  view: string;
  view_label?: string;
  source: "upload" | "generated" | "yaml" | string;
  enabled: boolean;
  exists?: boolean;
  url?: string;
  created_at?: string | null;
}

export type CharacterKind = "fictional" | "real_person";

export interface CharacterProfileFields {
  identity: { age: string; profession: string; personality: string };
  appearance: { hair: string; face: string; body: string };
  wardrobe: { casual: string; formal: string; winter: string };
  voice: { tts_id: string; pace: string; emotion: string };
  props: { items: string[] };
}

export interface CharacterConsent {
  signer: string;
  scope: string;
  filename: string;
  confirmed_at: string;
}

export interface CharacterInput {
  display_name: string;
  visual_tags: string;
  description: string;
  kind: CharacterKind;
  profile: CharacterProfileFields;
}

export interface CharacterLibraryItem {
  key: string;
  display_name: string;
  description: string;
  visual_tags: string;
  profile: CharacterProfileFields;
  kind: CharacterKind;
  /** read-only example from characters.yaml */
  builtin: boolean;
  source_key?: string | null;
  consent: CharacterConsent | null;
  /** false for a real person whose consent is not on record yet */
  usable: boolean;
  assets: CharacterAssetItem[];
  enabled_count: number;
  db_available: boolean;
}

export interface CharacterLibraryResponse {
  characters: CharacterLibraryItem[];
  views: { value: string; label: string }[];
  kinds: { value: CharacterKind; label: string }[];
  image_cost_cny: number;
}

export interface TurnaroundCandidate {
  view: string;
  candidate: string;
  url?: string;
  error?: string;
}

export interface TurnaroundResponse {
  confirm_required: boolean;
  views?: string[];
  estimated_cost_cny: number;
  candidates?: TurnaroundCandidate[];
}

export interface CreateProjectPayload {
  product_ids?: string[];
  theme: string;
  mode: ModeOption["value"];
  style_name?: string | null;
  character?: string | null;
  skill?: string | null;
  video_provider?: string | null;
}

export interface UpdateShotPayload {
  subject_refs?: string[];
  narration?: string;
  visual_prompt?: string;
  duration_sec?: number;
  /** 景别 / 角度构图 / 运镜；{} = 全部自动 */
  shot_params?: ShotParams;
}

export type ShotParamKey = "size" | "angle" | "move";
export type ShotParams = Partial<Record<ShotParamKey, string>>;
export type ShotParamOptions = Record<ShotParamKey, { value: string; label: string }[]>;

export interface ReshootClipPayload extends TakeConfirmation {
  /** rechain 时可以不填 */
  note?: string;
  /** 只按上一镜新的结尾画面重拍，不改画面描述 */
  rechain?: boolean;
  hints?: string[];
  /** 1–4 takes, each one costs */
  candidates?: number;
}

export interface ReviewClipPayload extends TakeConfirmation {
  presentation_id?: string;
  expected_version?: number;
  action: "continue" | "regenerate" | "cancel";
  note?: string;
  hints?: string[];
  /** regenerate only: how many takes to shoot (1–4), each one costs */
  candidates?: number;
}

export interface ScoreResponse {
  project_id: string;
  score: number;
  memory_written: boolean;
  memory_id: string | null;
  message: string;
}

export const STATUS_LABELS: Record<WebProjectStatus, string> = {
  scripting: tx("写稿中"),
  planned: tx("待选方案"),
  storyboard_ready: tx("分镜就绪"),
  generating: tx("生成中"),
  reviewing: tx("待审核"),
  postprod: tx("后期合成"),
  completed: tx("已完成"),
  cancelled: tx("已取消"),
  failed: tx("失败"),
  interrupted: tx("已中断"),
};

export const STATUS_BADGE_CLASSES: Record<WebProjectStatus, string> = {
  scripting: "bg-sky-50 text-sky-700 border-sky-200",
  planned: "bg-violet-50 text-violet-700 border-violet-200",
  storyboard_ready: "bg-blue-50 text-blue-700 border-blue-200",
  generating: "bg-amber-50 text-amber-700 border-amber-200",
  reviewing: "bg-emerald-50 text-emerald-700 border-emerald-200",
  postprod: "bg-cyan-50 text-cyan-700 border-cyan-200",
  completed: "bg-emerald-50 text-emerald-700 border-emerald-200",
  cancelled: "bg-neutral-100 text-neutral-600 border-neutral-200",
  failed: "bg-rose-50 text-rose-700 border-rose-200",
  interrupted: "bg-orange-50 text-orange-700 border-orange-200",
};

export type ClipStatus =
  | "pending"
  | "in_progress"
  | "waiting_review"
  | "generated"
  | "dirty"
  | "locked"
  | "done"
  | "cancelled"
  | "failed";

export const CLIP_STATUS_LABELS: Record<ClipStatus, string> = {
  pending: tx("待生成"),
  in_progress: tx("生成中"),
  waiting_review: tx("待审核"),
  generated: tx("待审核"),
  dirty: tx("需重审"),
  locked: tx("已通过"),
  done: tx("已通过"),
  cancelled: tx("已取消"),
  failed: tx("失败"),
};

export function formatClipStatus(status: string | null | undefined): string {
  if (!status) return CLIP_STATUS_LABELS.pending;
  return CLIP_STATUS_LABELS[status as ClipStatus] ?? status;
}
