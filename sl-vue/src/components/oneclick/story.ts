import { locale, tx, type Locale } from "@/i18n";
import { mediaKeys } from "./media";
import { stories } from "./stories";

export { footage, mediaKeys } from "./media";
export const ratios = ["9:16", "16:9", "1:1"] as const;
export interface Shot {
  media: string;
  seconds: number;
  text: string;
  visual: string;
  zoom: number;
  hideText: boolean;
}
export interface Draft {
  title: string;
  ratio: typeof ratios[number];
  locked: boolean;
  cover: number;
  shots: Shot[];
}
export interface Brief {
  mode: "idea" | "copy" | "reference";
  topic: string;
  reference: string;
  locale: Locale;
}
export interface StoryProject extends Brief {
  id: string;
  editable: boolean;
  professional: boolean;
  versions: Draft[];
  writing?: Record<string, {
    model: string;
    cost_cny: number;
    prompt_tokens: number;
    completion_tokens: number;
    source: number | null;
  }>;
}

export function secondsLabel(n: number) {
  return tx("{0} 秒", [Number(n.toFixed(2)).toLocaleString(locale)]);
}

export function duration(shots: Shot[]) {
  return shots.reduce((sum, s) => sum + s.seconds, 0);
}

export function sampleFor(brief: Brief) {
  return brief.mode === "idea" ? stories.find(s => s.topic.includes(brief.topic.trim())) : undefined;
}

// Local cuts use the user's exact words. Reference lines supply relative lengths only.
function segments(text: string, reference: string) {
  const lines = reference.split(/\n+/).filter(line => line.trim());
  if (lines.length < 2) {
    const parts = text.split(/(?<=[。！？!?\n])|(?<=\.)(?=\s)/u);
    return parts.reduce<string[]>((result, part) => {
      if (result.length && (!part.trim() || result.length === 100)) result[result.length - 1] += part;
      else result.push(part);
      return result;
    }, []);
  }
  const chars = Array.from(text);
  const count = Math.min(lines.length, chars.length, 100);
  const total = lines.join("").length;
  let weight = 0, start = 0;
  return lines.slice(0, count).map((line, i) => {
    weight += line.length;
    const cut = Math.round(chars.length * weight / total);
    const end = i === count - 1 ? chars.length : Math.min(chars.length - count + i + 1, Math.max(start + 1, cut));
    const part = chars.slice(start, end).join("");
    start = end;
    return part;
  });
}

export function makeDraft(brief: Brief, ratio: Draft["ratio"], locked: boolean, seconds = 0, variant = 0): Draft {
  const sample = sampleFor(brief)?.variants[variant];
  const lang = { zh: 0, en: 1, ru: 2 }[brief.locale];
  const framing = { zoom: 1, hideText: false };
  const shots = sample
    ? sample.shots.map(s => ({ ...framing, media: s.media, seconds: s.seconds, text: s.text[lang], visual: s.visual[lang] }))
    : segments(brief.topic, brief.reference).map((text, i) => ({
        ...framing, text, visual: "", media: mediaKeys[i % mediaKeys.length],
        seconds: Math.max(3, Math.ceil(text.replace(/\s/g, "").replace(/\p{Script=Han}/gu, "xxx").length / 13)),
      }));
  if (seconds) {
    const scale = seconds / duration(shots);
    let elapsed = 0, last = 0;
    for (const shot of shots) {
      elapsed += shot.seconds;
      const end = Math.round(elapsed * scale * 100);
      shot.seconds = (end - last) / 100;
      last = end;
    }
  }
  const title = sample?.title[lang] ?? Array.from(brief.topic.trim()).slice(0, 36).join("");
  return { title, ratio, locked: brief.mode === "copy" && locked, cover: 0, shots };
}
