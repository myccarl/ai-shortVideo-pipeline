import { locale, tx } from "@/i18n";

// Localize only the duration appended by the importer. The scene description is authored text.
export const sceneLabel = (summary: string, withDuration = false) =>
  summary.replace(/（([0-9.]+) 秒）$/, (_, seconds) => withDuration ? tx("（{0}）", [tx("{0} 秒", [seconds])]) : "");

const dateLocale = () => ({ zh: "zh-CN", en: "en-GB", ru: "ru-RU" })[locale];
const TZ_SUFFIX_RE = /(?:Z|[+-]\d{2}:?\d{2})$/i;

export function parseIsoDate(iso: string | null | undefined): Date | null {
  if (!iso || typeof iso !== "string") return null;
  const trimmed = iso.trim();
  if (!trimmed) return null;

  const normalized = trimmed.replace(" ", "T");
  const candidate = TZ_SUFFIX_RE.test(normalized) ? normalized : `${normalized}Z`;
  const parsed = new Date(candidate);
  if (Number.isNaN(parsed.getTime())) {
    const fallback = new Date(trimmed);
    return Number.isNaN(fallback.getTime()) ? null : fallback;
  }
  return parsed;
}

export function formatTime(
  iso: string | null | undefined,
  options: { includeDate?: boolean } = {},
): string {
  const date = parseIsoDate(iso);
  if (!date) return "";
  if (options.includeDate) {
    return date.toLocaleString(dateLocale(), { hour12: false });
  }
  return date.toLocaleTimeString(dateLocale(), { hour12: false });
}
